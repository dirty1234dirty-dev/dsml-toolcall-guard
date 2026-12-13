#!/usr/bin/env python3
"""Stop hook: detect a DSML leak and make the agent continue instead of stopping.

Qoder calls this script before the main agent ends a response. Input arrives as
JSON on stdin and includes `last_assistant_message`, `transcript_path`,
`session_id`, and `stop_hook_active`.

When the finished response contains DSML tool-call markup outside code spans,
the turn ended without the intended tool call. Exiting 2 with a reason on
stderr rejects the stop, and Qoder feeds that reason back as the next turn, so
the model continues the task instead of truncating.

A per-session cap prevents an infinite loop when the upstream keeps leaking.
The hook exits 0 on clean text, which is the common case.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import guard_core  # noqa: E402

DEFAULT_LIMIT = 3
WINDOW_SECONDS = 30 * 60
TAIL_BYTES = 512 * 1024


def state_dir() -> Path:
    override = os.environ.get("DSML_GUARD_STATE_DIR")
    if override:
        return Path(override)
    return Path(os.environ.get("USERPROFILE") or Path.home()) / ".qoder" / "state" / "dsml-guard"


def log_path() -> Path:
    override = os.environ.get("DSML_GUARD_LOG")
    if override:
        return Path(override)
    return Path(os.environ.get("USERPROFILE") or Path.home()) / ".qoder" / "logs" / "dsml-guard.log"


def log(event: str, **fields) -> None:
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **fields}
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        pass


def session_key(session_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", session_id or "unknown")
    return cleaned[:80] or "unknown"


def state_file(session_id: str) -> Path:
    return state_dir() / f"stop-{session_key(session_id)}.json"


def read_attempts(session_id: str) -> tuple[int, float]:
    path = state_file(session_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0, 0.0
    count = int(data.get("count", 0) or 0)
    first = float(data.get("first", 0) or 0)
    if first and time.time() - first > WINDOW_SECONDS:
        return 0, 0.0
    return count, first


def bump_attempts(session_id: str) -> int:
    count, first = read_attempts(session_id)
    count += 1
    path = state_file(session_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"count": count, "first": first or time.time(), "last": time.time()}),
            encoding="utf-8",
        )
    except OSError:
        pass
    return count


def clear_attempts(session_id: str) -> None:
    try:
        state_file(session_id).unlink(missing_ok=True)
    except OSError:
        pass


def _text_from_content(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                for key in ("text", "thinking", "content"):
                    value = block.get(key)
                    if isinstance(value, str):
                        parts.append(value)
                    elif isinstance(value, list):
                        parts.append(_text_from_content(value))
        return "\n".join(part for part in parts if part)
    if isinstance(content, dict):
        return _text_from_content(content.get("content") or content.get("text"))
    return ""


def _assistant_text(record) -> str:
    if not isinstance(record, dict):
        return ""
    message = record.get("message")
    if isinstance(message, dict):
        role = message.get("role")
        if role in (None, "assistant"):
            text = _text_from_content(message.get("content"))
            if text:
                return text
    if record.get("role") == "assistant":
        return _text_from_content(record.get("content"))
    if record.get("type") == "assistant" and "content" in record:
        return _text_from_content(record.get("content"))
    return ""


def last_assistant_from_transcript(path_value) -> str:
    """Fallback when the hook payload has no last_assistant_message."""
    if not path_value:
        return ""
    path = Path(str(path_value))
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > TAIL_BYTES:
                handle.seek(size - TAIL_BYTES)
            tail = handle.read().decode("utf-8", "replace")
    except OSError:
        return ""

    found = ""
    for line in tail.splitlines():
        line = line.strip()
        if not line or "assistant" not in line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        text = _assistant_text(record)
        if text:
            found = text
    return found


def main() -> int:
    try:
        raw = sys.stdin.read()
    except OSError:
        return 0
    if not raw.strip():
        return 0
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 0
    if not isinstance(payload, dict):
        return 0

    session_id = str(payload.get("session_id") or "unknown")
    message = payload.get("last_assistant_message")
    if not isinstance(message, str):
        message = ""
    if not message.strip():
        message = last_assistant_from_transcript(payload.get("transcript_path"))
    if not message.strip():
        clear_attempts(session_id)
        return 0

    result = guard_core.inspect(message)
    if not result["leaked"]:
        clear_attempts(session_id)
        if result["leaked_in_code"]:
            log("documentation", session=session_id, markers=result["markers"])
        return 0

    limit = DEFAULT_LIMIT
    try:
        limit = max(1, int(os.environ.get("DSML_GUARD_MAX_CONTINUATIONS", DEFAULT_LIMIT)))
    except ValueError:
        pass

    attempt = bump_attempts(session_id)
    if attempt > limit:
        log(
            "cap_reached",
            session=session_id,
            attempt=attempt,
            state=result["state"],
            markers=result["markers"],
        )
        sys.stdout.write(
            json.dumps(
                {
                    "systemMessage": (
                        "DSML guard: the leak persisted after "
                        f"{limit} automatic continuation(s); stopping to avoid a loop. "
                        "Run `python ~/.agents/skills/dsml-toolcall-guard/scripts/scan_dsml.py --days 1` "
                        "and start a fresh session."
                    )
                },
                ensure_ascii=False,
            )
        )
        return 0

    reason = guard_core.continuation_reason(result, attempt, limit)
    log(
        "auto_continue",
        session=session_id,
        attempt=attempt,
        state=result["state"],
        markers=result["markers"],
        tags=result["tags"],
        recovered=[call["tool"] for call in result["calls"]],
    )
    sys.stderr.write(reason)
    sys.stderr.flush()
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - a hook must never break the session
        log("error", error=repr(exc))
        sys.exit(0)
