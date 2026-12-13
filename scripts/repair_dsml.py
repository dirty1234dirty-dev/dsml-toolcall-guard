#!/usr/bin/env python3
"""Recover tool calls from DeepSeek DSML markup that leaked into assistant text.

Two jobs:

1. `repair` — parse a leaked block and print the tool calls the model *meant*
   to make, as JSON the caller can act on. This is what lets a run recover
   instead of asking the user to press Continue.

2. `scrub` — strip DSML markup from a text file so a poisoned transcript stops
   re-infecting every later request.

What can and cannot be recovered
--------------------------------
A *complete* block carries the tool name and its parameters, so it can be
replayed exactly:

    <|DSML|tool_calls>
    <|DSML|invoke name="Bash">
    <|DSML|parameter name="command" string="true">ls -la</|DSML|parameter>
    </|DSML|invoke>
    </|DSML|tool_calls>

A *truncated tail* — only `</|DSML|parameter></|DSML|invoke></|DSML|tool_calls>`
with no header — cannot be reconstructed by anyone. The tool name and inputs
were consumed upstream. Report it as unrecoverable rather than inventing a call;
guessing here would run the wrong command.

Accepted spelling variations (both bar widths, single/double bars, `invoke` /
`tool` / `tool_invoke`, mangled whitespace):

    <｜DSML｜...>    <｜｜DSML｜｜...>    <|DSML|...>    <||DSML||...>
    <｜｜DSML｜｜ calls>           (mangled: tag truncated after a space)

Usage
-----
    python repair_dsml.py repair --file leaked.txt          # human summary
    python repair_dsml.py repair --file leaked.txt --json   # machine-readable
    python repair_dsml.py scrub  --file poisoned.jsonl --in-place
    echo '<|DSML|tool_calls>...' | python repair_dsml.py repair

Exit codes: 0 = recovered at least one call, 3 = markup found but nothing
recoverable, 4 = no markup at all, 1 = IO/usage error.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

BAR = r"[\uff5c|]{1,2}"
# Real leaks arrive corrupted: a stray character can sit between the angle
# bracket and DSML (observed: "</.||DSML|| parameter>"). Word characters are
# excluded from the gap so ordinary HTML like "<div>DSML" cannot match.
GAP = r"[^\w<>]{0,5}"
# Leaked markup is usually read out of a JSON log, so its quotes arrive
# backslash-escaped (name=\"Bash\"). Accept either form.
Q = r'\\?["\']'
UNESCAPE_RE = re.compile(r"\\(u[0-9a-fA-F]{4}|.)")


def _unescape(text: str) -> str:
    """Undo one level of JSON string escaping, when present."""

    def replace(match: re.Match[str]) -> str:
        seq = match.group(1)
        if seq.startswith("u") and len(seq) == 5:
            try:
                return chr(int(seq[1:], 16))
            except ValueError:
                return match.group(0)
        return {"n": "\n", "t": "\t", "r": "\r"}.get(seq, seq)

    return UNESCAPE_RE.sub(replace, text)


# A complete tool block: <invoke name="X"> ... </invoke>, tolerating
# invoke/tool/tool_invoke and both bar widths.
TOOL_BLOCK_RE = re.compile(
    rf"<{GAP}DSML{GAP}[ \t]*(?:tool_?)?(?:invoke|tool)[ \t]+name={Q}([^\"'\\]+){Q}[^>]*>"
    rf"([\s\S]*?)"
    rf"</{GAP}DSML{GAP}[ \t]*(?:tool_?)?(?:invoke|tool)>",
    re.IGNORECASE,
)

PARAM_RE = re.compile(
    rf"<{GAP}DSML{GAP}[ \t]*parameter[ \t]+name={Q}([^\"'\\]+){Q}"
    rf"(?:[ \t]+string={Q}(true|false){Q})?[^>]*>"
    rf"([\s\S]*?)"
    rf"</{GAP}DSML{GAP}[ \t]*parameter>",
    re.IGNORECASE,
)

# Any DSML marker at all — used to decide "is this text poisoned".
ANY_MARKER_RE = re.compile(
    rf"</?{GAP}DSML{GAP}[ \t]*(?:[A-Za-z_][A-Za-z0-9_]*)?",
    re.IGNORECASE,
)

# A trailing fragment: closing tags with no matching opener before them.
TRAILING_FRAGMENT_RE = re.compile(
    rf"(?:</{GAP}DSML{GAP}[ \t]*parameter>\s*)?"
    rf"(?:</{GAP}DSML{GAP}[ \t]*(?:tool_?)?(?:invoke|tool)>\s*)?"
    rf"</{GAP}DSML{GAP}[ \t]*(?:tool_calls|calls)>\s*$",
    re.IGNORECASE,
)


def _coerce(value: str, is_string: bool):
    """Parameters carry `string="true|false"`; non-strings are JSON values."""
    text = value.strip()
    if is_string:
        return value
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def parse_calls(text: str) -> list[dict]:
    """Extract complete tool calls from leaked markup."""
    calls: list[dict] = []
    for block in TOOL_BLOCK_RE.finditer(text):
        tool_name = _unescape(block.group(1)).strip()
        body = block.group(2)
        args: dict[str, object] = {}
        for param in PARAM_RE.finditer(body):
            name = _unescape(param.group(1))
            is_string = (param.group(2) or "true").lower() != "false"
            args[name] = _coerce(_unescape(param.group(3)), is_string)
        calls.append({"tool": tool_name, "args": args})
    return calls


def analyze(text: str) -> dict:
    """Classify what kind of leak this text holds."""
    marker_matches = list(ANY_MARKER_RE.finditer(text))
    calls = parse_calls(text)

    # A fragment is text that carries closing tags but no opening tag. Anything
    # else with markup and no parseable block is genuinely ambiguous.
    openers = 0
    closers = 0
    for match in marker_matches:
        chunk = match.group(0)
        if "</" in chunk:
            closers += 1
        elif "DSML" in chunk:
            openers += 1
    fragment_only = not calls and closers > 0 and openers == 0

    if not marker_matches:
        state = "clean"
    elif calls:
        state = "recoverable"
    elif fragment_only:
        state = "truncated"
    else:
        state = "unknown"

    return {
        "state": state,
        "markers": len(marker_matches),
        "calls": calls,
        "note": {
            "clean": "no DSML markup",
            "recoverable": "complete block(s) parsed; replay these tool calls",
            "truncated": (
                "only closing tags survived — the tool name and inputs were consumed "
                "upstream and cannot be recovered; re-issue the call from intent"
            ),
            "unknown": "markup present but no complete invoke block and no clear tail",
        }[state],
    }


def scrub_text(text: str) -> tuple[str, int]:
    """Remove DSML markup. Returns (cleaned, removed_count)."""
    removed = len(ANY_MARKER_RE.findall(text))
    if not removed:
        return text, 0

    cleaned = TOOL_BLOCK_RE.sub("", text)
    # Remaining orphan markers (openers, closers, mangled tails).
    cleaned = re.sub(rf"</?{GAP}DSML{GAP}[ \t]*[A-Za-z_][A-Za-z0-9_]*[^>]*>", "", cleaned, flags=re.I)
    cleaned = TRAILING_FRAGMENT_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned, removed


def read_input(args) -> tuple[str, Path | None]:
    if args.file:
        path = Path(args.file)
        return path.read_text(encoding="utf-8", errors="replace"), path
    return sys.stdin.read(), None


def cmd_repair(args) -> int:
    text, _ = read_input(args)
    result = analyze(text)

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(f"state: {result['state']} ({result['markers']} marker(s))")
        print(f"note : {result['note']}")
        for idx, call in enumerate(result["calls"], 1):
            print(f"\n[{idx}] {call['tool']}")
            for key, value in call["args"].items():
                rendered = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                preview = rendered if len(str(rendered)) <= 200 else str(rendered)[:200] + "..."
                print(f"    {key} = {preview}")

    if result["state"] == "recoverable":
        return 0
    if result["state"] == "clean":
        return 4
    return 3


def cmd_scrub(args) -> int:
    text, path = read_input(args)
    cleaned, removed = scrub_text(text)

    if args.in_place:
        if path is None:
            print("error: --in-place needs --file", file=sys.stderr)
            return 1
        if removed:
            backup = path.with_suffix(path.suffix + ".dsml-bak")
            backup.write_text(text, encoding="utf-8")
            path.write_text(cleaned, encoding="utf-8")
            if not args.quiet:
                print(f"scrubbed {removed} marker(s); backup at {backup}", file=sys.stderr)
        elif not args.quiet:
            print("nothing to scrub", file=sys.stderr)
    else:
        sys.stdout.write(cleaned)
        if not args.quiet:
            print(f"\n[scrubbed {removed} marker(s)]", file=sys.stderr)

    return 0 if removed else 4


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Recover or scrub DeepSeek DSML markup that leaked into assistant text.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    repair = sub.add_parser("repair", help="parse leaked markup into real tool calls")
    repair.add_argument("--file", help="read from a file instead of stdin")
    repair.add_argument("--json", action="store_true", help="machine-readable output")
    repair.set_defaults(func=cmd_repair)

    scrub = sub.add_parser("scrub", help="strip DSML markup from text")
    scrub.add_argument("--file", help="read from a file instead of stdin")
    scrub.add_argument("--in-place", action="store_true", help="rewrite the file, keep a .dsml-bak")
    scrub.add_argument("--quiet", action="store_true", help="no stderr notes")
    scrub.set_defaults(func=cmd_scrub)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
