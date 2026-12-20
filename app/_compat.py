"""Tiny shared helpers that would otherwise create import cycles."""

from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    """Naive UTC — matches how timestamps are stored in SQLite."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
