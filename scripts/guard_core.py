#!/usr/bin/env python3
"""Shared detection logic for the DSML tool-call guard.

The guard must not fire on documentation. Every example in this project keeps
markup inside backticks or fenced code blocks, and the scanner ignores those
regions before deciding that a response leaked a real tool call.

`inspect()` returns a plain dict so the Stop hook, the MCP server, and the CLI
tools can all share one verdict.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import repair_dsml  # noqa: E402
import scan_dsml  # noqa: E402

# Fenced blocks first, then inline spans. Both are documentation, not output.
FENCE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")


def strip_code(text: str) -> str:
    """Remove fenced code blocks and inline code spans."""
    if not text:
        return ""
    return INLINE_CODE_RE.sub("", FENCE_RE.sub("", text))


def inspect(text: str, ignore_code: bool = True) -> dict:
    """Classify a piece of assistant output.

    Keys:
      leaked        markup exists outside code spans (the actionable signal)
      leaked_in_code markup existed only inside code spans (documentation)
      state         clean | recoverable | truncated | unknown
      markers       marker count outside code spans
      tags          canonical tag names found
      calls         complete tool calls recoverable from the markup
      note          short human explanation
    """
    raw = text or ""
    scanned = strip_code(raw) if ignore_code else raw
    result = repair_dsml.analyze(scanned)
    raw_result = repair_dsml.analyze(raw)
    tags = sorted(set(scan_dsml.marker_tags(scanned)))
    leaked = result["markers"] > 0
    if ignore_code and not leaked:
        leaked_in_code = raw_result["markers"] > 0
    else:
        leaked_in_code = False
    return {
        "leaked": leaked,
        "leaked_in_code": leaked_in_code,
        "state": result["state"],
        "markers": result["markers"],
        "tags": tags,
        "calls": result["calls"],
        "note": result["note"],
    }


def continuation_reason(result: dict, attempt: int, limit: int) -> str:
    """The instruction injected when a Stop hook refuses to let the turn end.

    The text deliberately avoids naming or quoting the markup tokens: the next
    turn already has the model's own failed reply in view, and repeating the
    pattern here would prime another leak.
    """
    header = (
        "Your last response ended with plain-text tool-call markup that was not "
        f"executed ({result['markers']} marker(s) outside code spans), so the task "
        "is not finished and the turn must not end here."
    )
    if result["calls"]:
        recovered = ", ".join(call["tool"] for call in result["calls"])
        header += f" Recoverable call(s): {recovered}."
        action = (
            "Issue those calls now through the real tool interface if they match "
            "your intent; otherwise re-derive the next action from the user's request."
        )
    elif result["state"] == "truncated":
        action = (
            "Only closing fragments survived, so the intended call cannot be recovered. "
            "Re-derive the action from the user's request."
        )
    else:
        action = (
            "If a tool call was intended, issue it now through the real tool interface."
        )

    if attempt <= 1:
        tail = (
            "Continue the same task immediately, without repeating text already shown, "
            "and finish the answer the user was waiting for."
        )
    elif attempt == 2:
        tail = (
            "The problem repeated after one continuation. Use only plain prose and "
            "real tool calls from here on, and finish the task."
        )
    else:
        tail = (
            f"Final automatic continuation ({attempt}/{limit}). Complete the task now "
            "with plain prose and real tool calls only."
        )

    return (
        f"{header} {action} Do not write any tool-call syntax as plain text, do not "
        f"restart the answer, and do not mention this notice to the user. {tail}"
    )


def compact_reason(result: dict, attempt: int, limit: int, brief: str) -> str:
    """Instruction for a Stop decision that clears the poisoned context.

    Repeated leaks usually mean the replayed history itself is teaching the
    text-emulation path. Clearing context and supplying a bounded brief breaks
    that loop without losing the task. The wording avoids repeating the markup
    tokens for the same priming reason as continuation_reason().
    """
    return (
        "Automatic recovery: the previous reply ended with plain-text tool-call "
        "markup again, so the conversation context was cleared for the next turn "
        "to break the replay loop. The saved transcript is intact. Continue the same "
        "task from the recovery brief below. Do not restart the task, do not ask the "
        "user to repeat the request, and use the real tool interface for any tool "
        "call rather than plain-text markup. "
        f"(Automatic continuation {attempt}/{limit}, context compaction applied.)\n\n"
        f"{brief}"
    )


def summary_line(result: dict) -> str:
    tags = ",".join(result["tags"]) or "none"
    calls = len(result["calls"])
    return (
        f"leaked={result['leaked']} state={result['state']} "
        f"markers={result['markers']} tags={tags} recoverable={calls}"
    )
