#!/usr/bin/env python3
"""Scan ZCode session logs for DeepSeek DSML tool-call markup that leaked into
assistant text/reasoning instead of being executed as a real tool call.

The failure this detects: a model emits `<|DSML|tool_calls>...</|DSML|tool_calls>`
(or a mangled tail of it) as prose. The harness sees "a complete turn with no
visible output and no tool call", injects "please continue", and the model
repeats — an infinite end_turn loop.

Markup shapes seen in the wild, all covered here:

    <|DSML|tool_calls>   <||DSML||tool_calls>     single / double bar
    <|DSML|Tool loop>    <||DSML||Tool loop>      tool-search loop form
    <|DSML|invoke ...>   <|DSML|tool ...>         invoke / tool
    <|DSML|tool_invoke ...>                       variant spelling
    <|DSML|parameter ...>                         parameters
    <||DSML|| calls>     </||DSML|| parameter>    MANGLED: space inside, tag cut short

That last row is the important one: real leaks are often corrupted, so the
matcher tolerates arbitrary whitespace after the bars and accepts any tag word.
The literal string `DSML` between bar characters has no legitimate use in
prose, so its mere presence in assistant output is the signal.

Two bar characters appear in practice: U+FF5C (fullwidth vertical line) and
ASCII '|'.

Usage:
    python scan_dsml.py                    # scan today (and any dateless files)
    python scan_dsml.py --days 7           # last 7 days
    python scan_dsml.py --file <path>      # one file
    python scan_dsml.py --json             # machine-readable

Exit codes: 0 = no leaks found, 3 = leaks found, 1 = bad arguments/IO.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

# Real leaks are often corrupted: a stray character can land between the angle
# bracket and DSML (observed: `</.｜｜DSML｜｜ parameter>`). So the bars are not
# matched literally — instead we allow up to a few non-word characters on either
# side of the DSML literal. Word characters are excluded, which keeps ordinary
# HTML like `<div>DSML` from matching.
GAP = r"[^\w<>]{0,5}"

MARKER_RE = re.compile(
    r"<(?P<slash>/?)(?P<junk1>" + GAP + r")DSML(?P<junk2>" + GAP + r")"
    r"[ \t]*(?P<tag>[A-Za-z_][A-Za-z0-9_]*)?",
    re.IGNORECASE,
)

# Canonical tags, used only to label findings. A marker whose tag is missing or
# unrecognised still counts — mangled markup is the common real-world case.
CANONICAL_TAGS = {
    "tool_calls",
    "tool_call",
    "tool",
    "tool_invoke",
    "invoke",
    "parameter",
    "tool_loop",
    "calls",
}

ROLE_RE = re.compile(r'"role"\s*:\s*"([a-z]+)"')


def marker_tags(text: str) -> list[str]:
    """Return the DSML tags present in this text (empty list if clean)."""
    tags: list[str] = []
    for match in MARKER_RE.finditer(text):
        tag = (match.group("tag") or "").lower()
        tags.append(tag or "<mangled>")
    return tags


def nearest_role(line: str, index: int) -> str:
    """Best-effort: which `"role": "..."` most recently preceded this offset.

    Log records are one JSON object per line, often a whole conversation dump.
    Walking back to the nearest role marker recovers whose text this was
    without fully parsing an irregular schema.
    """
    head = line[:index]
    roles = ROLE_RE.findall(head)
    return roles[-1] if roles else "?"


def iter_jsonl(path: Path):
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for lineno, raw in enumerate(handle, 1):
            yield lineno, raw


def scan_text_blobs(record: dict):
    """Yield (channel, text) for every string worth scanning in a record."""
    # `error` carries a whole embedded conversation when a turn fails, which is
    # exactly where a leaked-DSML turn ends up — it failed *because* of the leak.
    for key in ("message", "context", "error"):
        value = record.get(key)
        if isinstance(value, str):
            yield key, value
        elif isinstance(value, (dict, list)):
            yield key, json.dumps(value, ensure_ascii=False)

    request = record.get("request")
    if isinstance(request, dict):
        for msg in request.get("messages") or []:
            if isinstance(msg, dict):
                yield from _message_blobs(msg)

    response = record.get("response")
    if isinstance(response, dict):
        yield from _message_blobs(response)
        for choice in response.get("choices") or []:
            if isinstance(choice, dict) and isinstance(choice.get("message"), dict):
                yield from _message_blobs(choice["message"])


def _message_blobs(msg: dict):
    for key in ("content", "reasoning", "reasoning_content", "thinking", "text"):
        value = msg.get(key)
        if isinstance(value, str):
            yield key, value
        elif isinstance(value, list):
            for block in value:
                if isinstance(block, dict):
                    for inner in ("text", "thinking", "content"):
                        if isinstance(block.get(inner), str):
                            yield inner, block[inner]


def scan_file(path: Path, context_chars: int = 100) -> list[dict]:
    findings: list[dict] = []
    for lineno, raw in iter_jsonl(path):
        if "DSML" not in raw and "DSML" not in raw.upper():
            continue

        blobs: list[tuple[str, str]] = []
        record = None
        try:
            record = json.loads(raw)
        except json.JSONDecodeError:
            blobs = [("raw", raw)]
        else:
            if isinstance(record, dict):
                blobs = list(scan_text_blobs(record))
            if not blobs:
                blobs = [("raw", raw)]

        # Severity: a turn that *did* emit a real tool call but left residue
        # behind is cosmetic — the work happened, the user just sees garbage.
        # A turn with residue and no tool call is the fatal variant that stalls.
        tool_calls: int | None = None
        if isinstance(record, dict):
            response = record.get("response")
            if isinstance(response, dict) and "toolCalls" in response:
                calls = response.get("toolCalls")
                tool_calls = len(calls) if isinstance(calls, list) else 0

        for channel, text in blobs:
            tags = marker_tags(text)
            if not tags:
                continue
            match = MARKER_RE.search(text)
            start = max(0, (match.start() if match else 0) - context_chars)
            end = min(len(text), (match.end() if match else 0) + context_chars)

            # Attribute the hit to a role by locating the marker in the raw
            # line and walking back to the nearest "role": "...".
            role = "?"
            if match is not None:
                marker = match.group(0)
                raw_idx = raw.find(marker)
                if raw_idx >= 0:
                    role = nearest_role(raw, raw_idx)
            if tool_calls is None:
                severity = "unknown"
            elif tool_calls > 0:
                severity = "cosmetic"
            else:
                severity = "fatal"

            findings.append(
                {
                    "file": str(path),
                    "line": lineno,
                    "role": role,
                    "channel": channel,
                    "tags": sorted(set(tags)),
                    "count": len(tags),
                    "mangled": any(t in ("<mangled>", "calls") for t in tags),
                    "tool_calls": tool_calls,
                    "severity": severity,
                    "excerpt": text[start:end].replace("\n", "\\n"),
                }
            )
    return findings


def default_log_dir() -> Path:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    return home / ".zcode" / "cli" / "log"


def rollout_dir() -> Path:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    return home / ".zcode" / "cli" / "rollout"


def qoder_projects_dir() -> Path:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    return home / ".qoder" / "projects"


def _recent(item: Path, cutoff: dt.date) -> bool:
    """Filename dates when available, otherwise the file's mtime."""
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", item.name)
    if m:
        try:
            return dt.date(*map(int, m.groups())) >= cutoff
        except ValueError:
            return True
    try:
        return dt.date.fromtimestamp(item.stat().st_mtime) >= cutoff
    except OSError:
        return False


def collect_files(args) -> list[Path]:
    if args.file:
        return [Path(args.file)]
    files: list[Path] = []
    cutoff = dt.date.today() - dt.timedelta(days=args.days)
    for directory in (default_log_dir(), rollout_dir()):
        if not directory.is_dir():
            continue
        for item in directory.glob("*.jsonl"):
            if _recent(item, cutoff):
                files.append(item)

    projects = qoder_projects_dir()
    if projects.is_dir():
        # Qoder stores one <session-id>.jsonl per project, with no date in the
        # name, so mtime decides.
        for item in projects.glob("*/*.jsonl"):
            if _recent(item, cutoff):
                files.append(item)
    return sorted(set(files))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Find DeepSeek DSML tool-call markup leaked into assistant text.",
    )
    parser.add_argument("--file", help="scan a single .jsonl file")
    parser.add_argument("--days", type=int, default=1, help="how many days back (default 1)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument("--limit", type=int, default=20, help="max findings to print")
    parser.add_argument(
        "--all-roles",
        action="store_true",
        help="also report hits attributed to the user (default: assistant only)",
    )
    args = parser.parse_args(argv)

    files = collect_files(args)
    if not files:
        print("no log files found", file=sys.stderr)
        return 1

    all_findings: list[dict] = []
    for path in files:
        all_findings.extend(scan_file(path))

    if not args.all_roles:
        all_findings = [f for f in all_findings if f["role"] in ("assistant", "?", "raw")]

    if args.json:
        print(
            json.dumps(
                {"files_scanned": len(files), "findings": all_findings},
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(f"scanned {len(files)} file(s)")
        if not all_findings:
            print("no DSML leaks in assistant output")
        else:
            total = sum(f["count"] for f in all_findings)
            mangled = sum(1 for f in all_findings if f["mangled"])
            fatal = sum(1 for f in all_findings if f.get("severity") == "fatal")
            cosmetic = sum(1 for f in all_findings if f.get("severity") == "cosmetic")
            print(
                f"LEAKS: {len(all_findings)} location(s), {total} marker(s), "
                f"{mangled} mangled, {fatal} fatal, {cosmetic} cosmetic"
            )
            for item in all_findings[: args.limit]:
                name = Path(item["file"]).name
                flag = " [MANGLED]" if item["mangled"] else ""
                sev = item.get("severity", "unknown")
                print(
                    f"  {name}:{item['line']}  role={item['role']} channel={item['channel']} "
                    f"severity={sev} tags={','.join(item['tags'])}{flag}"
                )
                print(f"    ...{item['excerpt'][:200]}")
            if len(all_findings) > args.limit:
                print(f"  ... and {len(all_findings) - args.limit} more")

    return 3 if all_findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
