#!/usr/bin/env python3
"""UserPromptSubmit hook: re-state the DSML ban on every turn.

A skill only fires when the model recognizes the situation, and the failure
mode here is the model not recognizing it. This hook puts the rule into context
unconditionally.

Qoder wraps event-specific output in `hookSpecificOutput` and requires
`hookEventName`; a bare object is discarded. Exit code is always 0 — this hook
informs, it never blocks. The Stop hook is the part that enforces continuation.
"""

from __future__ import annotations

import json
import sys

REMINDER = (
    "DSML guard: never output tool-call markup as text. No DSML tokens in any form, "
    "single or double bars included. To use a tool, call the tool. If a call fails, "
    "retry it as a real tool call with a corrected argument, or explain the failure; "
    "never describe the markup instead. A leaked block yields a turn with no visible "
    "output. The Stop hook auto-continues on the first leak and clears the poisoned "
    "context on a repeat leak, injecting a recovery brief. Do not repeat the leak, "
    "do not restart the answer, and do not ask the user to restate the request."
)


def main() -> int:
    try:
        payload = {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": REMINDER,
            }
        }
        sys.stdout.write(json.dumps(payload, ensure_ascii=False))
        sys.stdout.flush()
    except Exception:  # noqa: BLE001 - a hook must never break the turn
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
