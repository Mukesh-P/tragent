"""Shared plumbing for every collector: HTTP with retries, and a result type.

Collectors never raise on a single bad source — one dead RSS feed must not stop
a collection run. They record the failure on the CollectorResult and move on.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx

from ..config import get_settings

_RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}

#: Statuses that mean "we look wrong", not "we asked too often". Retrying the
#: same way is pointless; retrying as a different browser usually works.
_IDENTITY_STATUS = {403, 406}

#: Publishers run bot detection that keys on the User-Agent. A desktop-Mac UA
#: sent from a phone's mobile IP is an obvious mismatch and gets 403'd, which is
#: exactly what happened on Moneycontrol and friends. These are real, current
#: browser strings; we try the next one when a source rejects the first.
_USER_AGENTS = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; motorola edge 60 fusion) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Mobile Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class CollectorResult:
    """What one collector run produced. `errors` is per-source, not fatal."""

    name: str
    fetched: int = 0
    stored: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)

    def error(self, source: str, exc: object) -> None:
        self.errors.append(f"{source}: {exc}")

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "fetched": self.fetched,
            "stored": self.stored,
            "skipped": self.skipped,
            "errors": self.errors,
            "details": self.details,
        }


def _accept_encoding() -> str:
    """Advertise only what we can actually decode.

    Claiming `br` without a brotli codec installed is worse than not claiming
    it: the server compresses, httpx hands back raw brotli bytes, the XML parser
    finds no elements, and the feed silently yields zero articles with a 200 OK.
    That failure mode is invisible — no error, just an empty feed — so the
    encoding list is derived from what is importable, never hard-coded.
    """
    encodings = ["gzip", "deflate"]
    try:
        import brotli  # noqa: F401
        encodings.append("br")
    except ImportError:
        try:
            import brotlicffi  # noqa: F401
            encodings.append("br")
        except ImportError:
            pass
    try:
        import zstandard  # noqa: F401
        encodings.append("zstd")
    except ImportError:
        pass
    return ", ".join(encodings)


_ACCEPT_ENCODING = _accept_encoding()


def browser_headers(user_agent: str | None = None) -> dict[str, str]:
    """The header set a real browser sends.

    A bare User-Agent with nothing else is a giveaway — publishers' bot
    detection looks at the whole set. Sending a coherent one is the difference
    between 200 and 403 on several Indian news sites.
    """
    s = get_settings()
    return {
        "User-Agent": user_agent or s.http_user_agent or _USER_AGENTS[0],
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,"
                  "application/rss+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en-GB;q=0.9,en;q=0.8",
        "Accept-Encoding": _ACCEPT_ENCODING,
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Upgrade-Insecure-Requests": "1",
        "Connection": "keep-alive",
    }


def http_client(**kwargs) -> httpx.Client:
    """A client with browser-like headers and our timeout."""
    s = get_settings()
    headers = browser_headers()
    headers.update(kwargs.pop("headers", {}))
    return httpx.Client(
        timeout=s.http_timeout,
        follow_redirects=True,
        headers=headers,
        **kwargs,
    )


def fetch(client: httpx.Client, url: str, **kwargs) -> httpx.Response:
    """GET with exponential backoff on transient failures. Raises on final give-up.

    A 304 Not Modified is returned to the caller, not raised — it is a success
    meaning "nothing new", which is the normal answer when polling frequently.
    """
    s = get_settings()
    last: Exception | None = None
    for attempt in range(s.http_max_retries):
        try:
            resp = client.get(url, **kwargs)
            if resp.status_code == 304:
                return resp

            # 403/406 means the source doesn't like who we look like. Retrying
            # identically will fail identically, so present as a different
            # browser instead — one attempt per alternative UA.
            if resp.status_code in _IDENTITY_STATUS:
                for user_agent in _USER_AGENTS[1:]:
                    retry_headers = dict(kwargs.get("headers") or {})
                    retry_headers.update(browser_headers(user_agent))
                    retry = client.get(
                        url, **{**kwargs, "headers": retry_headers}
                    )
                    # 304 is a success here too — httpx's raise_for_status
                    # treats every 3xx as an error, so check it first.
                    if retry.status_code == 304:
                        return retry
                    if retry.status_code not in _IDENTITY_STATUS:
                        retry.raise_for_status()
                        return retry
                resp.raise_for_status()  # all identities rejected — report it

            if resp.status_code in _RETRYABLE_STATUS:
                raise httpx.HTTPStatusError(
                    f"retryable status {resp.status_code}",
                    request=resp.request,
                    response=resp,
                )
            resp.raise_for_status()
            return resp
        except (httpx.HTTPError, httpx.TransportError) as exc:
            last = exc
            if attempt < s.http_max_retries - 1:
                time.sleep(0.6 * (2**attempt))
    raise last if last else RuntimeError(f"fetch failed: {url}")


def conditional_headers(etag: str = "", last_modified: str = "") -> dict[str, str]:
    """Headers that let a server answer 304 instead of resending the feed.

    This is the difference between polling every 10 minutes politely and being
    rate-limited off a source. A 304 costs a few hundred bytes; a full feed body
    costs 50-200 KB.
    """
    headers: dict[str, str] = {}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    return headers
