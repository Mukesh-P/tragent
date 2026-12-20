#!/usr/bin/env python
"""Ask the agent a question (needs ANTHROPIC_API_KEY).

    .venv/bin/python scripts/ask.py "What does rising crude do to Indian OMCs?"
    .venv/bin/python scripts/ask.py --brief
    .venv/bin/python scripts/ask.py --effort max "Where is the best asymmetry?"
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.agent.prompts import DAILY_BRIEF  # noqa: E402
from app.agent.runner import AgentUnavailable, ask  # noqa: E402
from app.database import init_db  # noqa: E402


def _check() -> int:
    """Pre-flight: is the key valid, is the model reachable, what will it cost?"""
    from app.agent.runner import preflight

    print("\n  Checking the agent setup...\n")
    try:
        report = preflight()
    except AgentUnavailable as exc:
        print(f"  ✗ {exc}\n")
        print("  Get a key at https://console.anthropic.com/settings/keys")
        print("  then put it in .env:  ANTHROPIC_API_KEY=sk-ant-...\n")
        return 2

    print(f"  model            {report['model']}")
    print(f"  effort           {report['effort']}")
    print(f"  tools            {report['tools']}")
    if report.get("fixed_prefix_tokens"):
        print(f"  fixed prefix     {report['fixed_prefix_tokens']:,} tokens "
              f"(system prompt + tool schemas, cached after turn 1)")

    if not report.get("ok"):
        error = str(report.get("error", ""))
        print(f"\n  ✗ API call failed\n")
        # Distinguish the three failures that look alike but need different
        # fixes: no money, wrong key, wrong model.
        if "credit balance" in error.lower() or "billing" in error.lower():
            print("  The key is VALID — it authenticated. The account just has "
                  "no credit.")
            print("  Add credit at https://console.anthropic.com/settings/billing")
            print("  ($5 covers a lot of testing at low effort.)\n")
        elif "401" in error or "authentication" in error.lower():
            print("  Authentication failed — the key in .env is wrong, revoked, "
                  "or truncated.")
            print("  Check it at https://console.anthropic.com/settings/keys\n")
        elif "404" in error or "not_found" in error.lower():
            print(f"  Model '{report['model']}' isn't available to this key.")
            print("  Check ANTHROPIC_MODEL in .env.\n")
        else:
            print(f"  {error}\n")
        return 1

    print(f"\n  ✓ API reachable — model replied {report['reply']!r}")
    print(f"    this check used {report['usage']['input_tokens']} in / "
          f"{report['usage']['output_tokens']} out tokens")
    if report.get("estimated_cost_per_brief_usd"):
        print(f"\n  Estimated cost per brief: "
              f"~${report['estimated_cost_per_brief_usd']}")
        print(f"  {report['cost_note']}")

    print("\n  Ready. Try the cheapest real run first:")
    print("    .venv/bin/python scripts/ask.py --effort low "
          "\"Which driver is moving most right now, and why?\"\n")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask Tragent")
    parser.add_argument("question", nargs="*", help="your question")
    parser.add_argument("--brief", action="store_true",
                        help="run the standard daily brief instead")
    parser.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"],
                        help="reasoning depth (default from .env)")
    parser.add_argument("--show-thinking", action="store_true")
    parser.add_argument("--check", action="store_true",
                        help="verify the API key and price a run, without "
                             "running one (costs a fraction of a cent)")
    args = parser.parse_args()

    init_db()

    if args.check:
        return _check()

    question = DAILY_BRIEF if args.brief else " ".join(args.question).strip()
    if not question:
        parser.error("give a question, or use --brief")
    try:
        result = ask(question, effort=args.effort)
    except AgentUnavailable as exc:
        print(f"\n  {exc}\n")
        print("  Everything else still works without a key:")
        print("    .venv/bin/python scripts/report.py\n")
        return 2
    except RuntimeError as exc:
        print(f"\n  Agent failed: {exc}\n")
        return 1

    if args.show_thinking and result.thinking:
        print("\n─── reasoning ─────────────────────────────────────────────")
        print(result.thinking)

    print("\n" + result.answer + "\n")
    print("─" * 74)
    tools_used = ", ".join(
        sorted({c["tool"] for c in result.tool_calls})
    ) or "none"
    print(f"  {len(result.tool_calls)} tool calls ({tools_used})")
    usage = result.usage
    print(
        f"  tokens in={usage.get('input_tokens', 0):,} "
        f"out={usage.get('output_tokens', 0):,} "
        f"cached={usage.get('cache_read_input_tokens', 0):,} · "
        f"run #{result.run_id}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
