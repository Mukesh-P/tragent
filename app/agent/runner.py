"""The agentic loop: Claude + Tragent's tools, with the transcript persisted.

Uses the SDK tool runner rather than a hand-written loop, plus explicit
`pause_turn` handling — the web-search server tool can pause a long turn, and
the Python runner exits rather than resuming, which would silently truncate an
answer. The restart pattern below picks the turn back up.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from anthropic import Anthropic, APIStatusError

from .._compat import utcnow
from ..config import get_settings
from ..database import session_scope
from ..models import AgentTurn, AnalysisRun
from .prompts import SYSTEM_PROMPT, build_task_prompt
from .tools import TOOLS

MAX_PAUSE_RESTARTS = 5


class AgentUnavailable(RuntimeError):
    """No API key configured — the deterministic layers still work."""


@dataclass
class AgentResult:
    answer: str
    thinking: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    run_id: int | None = None
    stop_reason: str = ""
    model: str = ""

    def as_dict(self) -> dict:
        return {
            "answer": self.answer,
            "thinking": self.thinking,
            "tool_calls": self.tool_calls,
            "usage": self.usage,
            "run_id": self.run_id,
            "stop_reason": self.stop_reason,
            "model": self.model,
        }


def _client() -> Anthropic:
    settings = get_settings()
    if not settings.anthropic_api_key:
        raise AgentUnavailable(
            "ANTHROPIC_API_KEY is not set. Collection and quantitative analysis "
            "work without it; the agent layer needs it. Add the key to .env."
        )
    return Anthropic(api_key=settings.anthropic_api_key)


def preflight() -> dict:
    """Verify credentials and price the setup *before* running a real query.

    A full brief makes a dozen tool calls at high effort. Discovering a bad key
    or an inaccessible model at call eleven wastes both time and money, so this
    does the cheapest possible round trip first — and uses `count_tokens`
    (free) to report what each run will actually cost.
    """
    settings = get_settings()
    client = _client()

    tool_schemas = []
    for tool in TOOLS:
        schema = getattr(tool, "to_dict", None)
        tool_schemas.append(schema() if callable(schema) else tool)

    report: dict = {
        "model": settings.anthropic_model,
        "effort": settings.agent_effort,
        "tools": len(TOOLS),
        "max_iterations": settings.agent_max_iterations,
    }

    # ── Free: how big is the fixed prefix we send on every turn? ──────
    try:
        counted = client.beta.messages.count_tokens(
            model=settings.anthropic_model,
            system=[{"type": "text", "text": SYSTEM_PROMPT}],
            tools=tool_schemas,
            messages=[{"role": "user", "content": "test"}],
        )
        report["fixed_prefix_tokens"] = counted.input_tokens
    except Exception as exc:  # noqa: BLE001 — informational only
        report["fixed_prefix_tokens"] = None
        report["count_tokens_error"] = str(exc)[:200]

    # ── Cheapest possible live call: proves auth and model access ─────
    try:
        response = client.messages.create(
            model=settings.anthropic_model,
            max_tokens=16,
            messages=[{"role": "user", "content": "Reply with the word: ready"}],
        )
        text = next(
            (b.text for b in response.content if getattr(b, "type", "") == "text"),
            "",
        )
        report["ok"] = True
        report["reply"] = text.strip()[:40]
        report["usage"] = {
            "input_tokens": response.usage.input_tokens,
            "output_tokens": response.usage.output_tokens,
        }
    except APIStatusError as exc:
        report["ok"] = False
        report["error"] = f"HTTP {exc.status_code}: {exc.message}"
        return report
    except Exception as exc:  # noqa: BLE001
        report["ok"] = False
        report["error"] = str(exc)[:300]
        return report

    # Rough per-run estimate. The fixed prefix is cached after the first turn,
    # so later turns cost ~10% of it; tool results and thinking dominate.
    prefix = report.get("fixed_prefix_tokens") or 0
    if prefix:
        turns = 8  # a typical brief
        input_cost = (prefix + prefix * 0.1 * (turns - 1) + 12_000) / 1e6 * 5.0
        output_cost = 6_000 / 1e6 * 25.0
        report["estimated_cost_per_brief_usd"] = round(input_cost + output_cost, 3)
        report["cost_note"] = (
            "Rough: assumes ~8 turns, prompt caching on the system prompt, and "
            "Claude Opus 5 list pricing ($5/$25 per MTok). Lower `AGENT_EFFORT` "
            "to cut it substantially."
        )
    return report


def _extract(message) -> tuple[str, str, list[dict]]:
    """Pull text, thinking and tool calls out of one assistant message."""
    text_parts, thinking_parts, calls = [], [], []
    for block in message.content:
        kind = getattr(block, "type", "")
        if kind == "text":
            text_parts.append(block.text)
        elif kind == "thinking":
            thought = getattr(block, "thinking", "") or ""
            if thought:
                thinking_parts.append(thought)
        elif kind == "tool_use":
            calls.append({"tool": block.name, "input": block.input})
    return "\n".join(text_parts), "\n".join(thinking_parts), calls


def ask(
    question: str,
    context: str = "",
    effort: str | None = None,
    persist: bool = True,
) -> AgentResult:
    """Run one agent turn to completion and return its answer."""
    settings = get_settings()
    client = _client()
    effort = effort or settings.agent_effort

    messages: list[dict] = [
        {"role": "user", "content": build_task_prompt(question, context)}
    ]

    answer_parts: list[str] = []
    thinking_parts: list[str] = []
    tool_calls: list[dict] = []
    usage = {"input_tokens": 0, "output_tokens": 0,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    stop_reason = ""
    restarts = 0

    while True:
        runner = client.beta.messages.tool_runner(
            model=settings.anthropic_model,
            max_tokens=16000,
            # The system prompt is stable across every run — cache it so a long
            # agent session pays for it once rather than on every tool round trip.
            system=[
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            thinking={"type": "adaptive", "display": "summarized"},
            output_config={"effort": effort},
            tools=TOOLS,
            messages=messages,
            max_iterations=settings.agent_max_iterations,
        )

        last = None
        try:
            for message in runner:
                last = message
                text, thought, calls = _extract(message)
                if text:
                    answer_parts.append(text)
                if thought:
                    thinking_parts.append(thought)
                tool_calls.extend(calls)

                for field_name in usage:
                    usage[field_name] += getattr(message.usage, field_name, 0) or 0

                # Mirror history so a paused turn can be resumed — the runner
                # keeps its own copy and does not expose it.
                messages.append({"role": "assistant", "content": message.content})
                tool_response = runner.generate_tool_call_response()
                if tool_response is not None:
                    messages.append(tool_response)
        except APIStatusError as exc:
            raise RuntimeError(
                f"Claude API error {exc.status_code}: {exc.message}"
            ) from exc

        stop_reason = getattr(last, "stop_reason", "") if last else ""
        if last is None or stop_reason != "pause_turn":
            break

        restarts += 1
        if restarts > MAX_PAUSE_RESTARTS:
            answer_parts.append(
                "\n\n_(Turn still paused after the restart limit — "
                "the answer above may be incomplete.)_"
            )
            break

    result = AgentResult(
        answer="\n\n".join(p for p in answer_parts if p.strip()),
        thinking="\n\n".join(thinking_parts),
        tool_calls=tool_calls,
        usage=usage,
        stop_reason=stop_reason,
        model=settings.anthropic_model,
    )

    if persist:
        result.run_id = _persist(question, result)
    return result


def _persist(question: str, result: AgentResult) -> int:
    with session_scope() as db:
        run = AnalysisRun(
            started_at=utcnow(), finished_at=utcnow(), mode="agent",
            question=question, narrative=result.answer,
            summary=result.answer[:1000], usage=result.usage,
        )
        db.add(run)
        db.flush()
        for i, call in enumerate(result.tool_calls):
            db.add(
                AgentTurn(
                    run_id=run.id, seq=i, tool=call["tool"],
                    tool_input=call["input"],
                )
            )
        db.flush()
        return run.id
