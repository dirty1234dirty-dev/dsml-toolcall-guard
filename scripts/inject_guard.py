#!/usr/bin/env python3
"""Retired UserPromptSubmit hook: intentionally silent.

Earlier versions echoed a per-turn reminder that named the forbidden markup
forms. Repeating those tokens in every prompt primed the exact output it was
meant to prevent. The guard now relies on the Stop hook alone. This script
stays as a silent no-op so a stale registration in an old settings file cannot
inject priming text or break a turn.
"""

from __future__ import annotations

import sys


def main() -> int:
    return 0


if __name__ == "__main__":
    sys.exit(main())
