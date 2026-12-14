#!/usr/bin/env python3
"""Stop hook: detect a DSML leak and make the agent continue instead of stopping.

Qoder calls this script before the main agent ends a response. Input arrives as
JSON on stdin and includes `last_assistant_message`, `transcript_path`,
`session_id`, and `stop_hook_active`.

When the finished response contains DSML tool-call markup outside code spans,
the turn ended without the intended tool call. Exiting 2 with a reason on
stderr rejects the stop, and Qoder feeds that reason back as the next turn, so
the model continues the task instead of truncating.

If the leak repeats, replaying the same poisoned history usually reproduces it.
On the configured attempt the hook instead returns a Stop decision that clears
the conversation context (`decision: block` + `hookSpecificOutput.clearContext`)
and injects a bounded recovery brief, so the next turn continues the task
without the contaminated transcript teaching the wrong format. The saved
transcript is retained.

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
import repair_dsml  # noqa: E402

DEFAULT_LIMIT = 3
DEFAULT_COMPACT_AFTER = 2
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


def compact_after() -> int:
    raw = os.environ.get("DSML_GUARD_COMPACT_AFTER", str(DEFAULT_COMPACT_AFTER))
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_COMPACT_AFTER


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


def transcript_records(path_value) -> list[dict]:
    if not path_value:
        return []
    path = Path(str(path_value))
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > TAIL_BYTES:
                handle.seek(size - TAIL_BYTES)
            tail = handle.read().decode("utf-8", "replace")
    except OSError:
        return []

    records = []
    for line in tail.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _user_text(record) -> str:
    message = record.get("message")
    if isinstance(message, dict) and message.get("role") == "user":
        return _text_from_content(message.get("content"))
    if record.get("role") == "user":
        return _text_from_content(record.get("content"))
    if record.get("type") == "user" and "content" in record:
        return _text_from_content(record.get("content"))
    return ""


def _tool_uses(record) -> list[dict]:
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else record.get("content")
    if not isinstance(content, list):
        return []
    return [block for block in content if isinstance(block, dict) and block.get("type") == "tool_use"]


def _summarize_tool(block: dict) -> str:
    name = str(block.get("name") or "tool")
    payload = block.get("input") if isinstance(block.get("input"), dict) else {}
    parts = []
    for key in ("file_path", "path", "pattern", "command", "query", "url"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(f"{key}={value.strip()[:120]}")
    return f"{name}({', '.join(parts)})" if parts else name


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"[ \t]+\n", "\n", text or "")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def build_recovery_brief(payload: dict, result: dict, message: str) -> str:
    """Summarize enough state for the next turn after context is cleared."""
    records = transcript_records(payload.get("transcript_path"))

    original = ""
    for record in records:
        text = _user_text(record).strip()
        if text:
            original = text
            break
    original = _clip(repair_dsml.scrub_text(original)[0], 800)

    tools = []
    for record in records:
        for block in _tool_uses(record):
            tools.append(_summarize_tool(block))
    tools = tools[-6:]

    progress = _clip(repair_dsml.scrub_text(message)[0], 900)

    lines = ["Recovery brief (context was compacted, transcript saved):"]
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        lines.append(f"Working directory: {cwd.strip()}")
    if original:
        lines.append(f"Original request:\n{original}")
    else:
        lines.append("Original request: not available in the transcript; infer it from the progress below.")
    if tools:
        lines.append("Recent tool activity:")
        lines.extend(f"- {item}" for item in tools)
    if progress:
        lines.append(f"Last visible progress before the leak:\n{progress}")
    if result["calls"]:
        lines.append("Recovered calls from the leaked block:")
        for call in result["calls"]:
            args = ", ".join(f"{key}={value!r}" for key, value in call["args"].items())
            lines.append(f"- {call['tool']}({args})")
    return "\n\n".join(lines)


def write_brief(session_id: str, brief: str) -> None:
    try:
        path = state_dir() / f"stop-{session_key(session_id)}.brief.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(brief, encoding="utf-8")
    except OSError:
        pass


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
    source = "payload"
    if not isinstance(message, str):
        message = ""
    if not message.strip():
        source = "transcript"
        message = last_assistant_from_transcript(payload.get("transcript_path"))
    if not message.strip():
        log("no_text", session=session_id, payload_keys=sorted(payload))
        clear_attempts(session_id)
        return 0

    result = guard_core.inspect(message)
    log(
        "checked",
        session=session_id,
        leaked=result["leaked"],
        markers=result["markers"],
        state=result["state"],
        source=source,
    )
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

    prior_attempt, _ = read_attempts(session_id)
    attempt = bump_attempts(session_id)
    if payload.get("stop_hook_active") is True and prior_attempt == 0:
        # The host says this is a retry, but no attempt was persisted. The state
        # directory is probably unwritable; stop instead of risking a loop.
        log("state_unavailable", session=session_id, attempt=attempt)
        sys.stdout.write(
            json.dumps(
                {
                    "systemMessage": (
                        "Tool-call guard: malformed output repeated but the attempt "
                        "state could not be persisted, so automatic continuation was "
                        "stopped to avoid a loop. Check DSML_GUARD_STATE_DIR or start "
                        "a fresh session."
                    )
                },
                ensure_ascii=False,
            )
        )
        return 0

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
                        "Tool-call guard: malformed output persisted after "
                        f"{limit} automatic continuation(s); stopping to avoid a loop. "
                        "Run `python ~/.agents/skills/dsml-toolcall-guard/scripts/scan_dsml.py --days 1` "
                        "and start a fresh session."
                    )
                },
                ensure_ascii=False,
            )
        )
        return 0

    compact_at = compact_after()
    if compact_at and attempt == compact_at:
        brief = build_recovery_brief(payload, result, message)
        write_brief(session_id, brief)
        log(
            "auto_compact",
            session=session_id,
            attempt=attempt,
            state=result["state"],
            markers=result["markers"],
            tags=result["tags"],
            recovered=[call["tool"] for call in result["calls"]],
        )
        sys.stdout.write(
            json.dumps(
                {
                    "decision": "block",
                    "reason": guard_core.compact_reason(result, attempt, limit, brief),
                    "hookSpecificOutput": {"hookEventName": "Stop", "clearContext": True},
                },
                ensure_ascii=False,
            )
        )
        sys.stdout.flush()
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
