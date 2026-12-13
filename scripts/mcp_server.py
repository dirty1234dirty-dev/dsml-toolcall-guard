#!/usr/bin/env python3
"""Stdio MCP server exposing the DSML guard as tools.

The server does not push anything into a conversation by itself: MCP is
request/response. Automatic continuation is the Stop hook's job. These tools
let an agent check a suspicious response, recover the intended calls, scrub a
poisoned transcript, or scan recent logs without shelling out.

Protocol: JSON-RPC 2.0 over stdin/stdout, MCP revisions 2024-11-05 and later.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import guard_core  # noqa: E402
import repair_dsml  # noqa: E402
import scan_dsml  # noqa: E402

SERVER_NAME = "dsml-guard"
SERVER_VERSION = "1.2.0"

TOOLS = [
    {
        "name": "guard_check",
        "description": (
            "Check whether a piece of assistant output contains leaked DSML tool-call "
            "markup outside code spans. Use when a reply may have stopped mid-sentence, "
            "a Continue produced no visible output, or a tool call seems to have vanished."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "The assistant text to inspect."},
                "ignore_code": {
                    "type": "boolean",
                    "description": "Ignore fenced blocks and inline code (default true).",
                    "default": True,
                },
            },
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "guard_recover",
        "description": (
            "Parse complete DSML tool-call blocks and return the calls the model intended "
            "to make, so they can be replayed through the real tool channel."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "guard_scrub",
        "description": (
            "Remove leaked DSML markup from text so a poisoned transcript or prompt stops "
            "re-teaching the wrong format. Returns the cleaned text."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "guard_scan",
        "description": (
            "Scan recent Qoder/ZCode session logs for assistant-authored DSML leaks and "
            "report findings with severity."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 30, "default": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "guard_status",
        "description": (
            "Report whether the Stop hook and this MCP server are registered, the "
            "auto-compaction threshold, and recent continuation or compaction events."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
]


def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or Path.home())


def _settings_path() -> Path:
    return _home() / ".qoder" / "settings.json"


def tool_check(args: dict) -> dict:
    text = args.get("text")
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    ignore_code = bool(args.get("ignore_code", True))
    return guard_core.inspect(text, ignore_code=ignore_code)


def tool_recover(args: dict) -> dict:
    text = args.get("text")
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    result = repair_dsml.analyze(text)
    return {
        "state": result["state"],
        "markers": result["markers"],
        "calls": result["calls"],
        "note": result["note"],
    }


def tool_scrub(args: dict) -> dict:
    text = args.get("text")
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    cleaned, removed = repair_dsml.scrub_text(text)
    return {"removed": removed, "text": cleaned}


def tool_scan(args: dict) -> dict:
    days = int(args.get("days", 1))
    limit = int(args.get("limit", 20))
    files = scan_dsml.collect_files(SimpleNamespace(file=None, days=days))
    findings = []
    for path in files:
        findings.extend(scan_dsml.scan_file(path))
    findings = [f for f in findings if f["role"] in ("assistant", "?", "raw")]
    return {
        "files_scanned": len(files),
        "findings_total": len(findings),
        "findings": findings[:limit],
    }


def tool_status(args: dict) -> dict:
    settings = _settings_path()
    data = {}
    error = None
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except OSError as exc:
        error = f"cannot read {settings}: {exc}"
    except json.JSONDecodeError as exc:
        error = f"invalid JSON in {settings}: {exc}"

    hook_found = False
    hooks = data.get("hooks") if isinstance(data, dict) else None
    if isinstance(hooks, dict):
        for groups in hooks.values():
            if not isinstance(groups, list):
                continue
            for group in groups:
                if not isinstance(group, dict):
                    continue
                for entry in group.get("hooks") or []:
                    if isinstance(entry, dict):
                        blob = json.dumps(entry)
                        if "dsml_stop_guard.py" in blob:
                            hook_found = True

    mcp = data.get("mcpServers") if isinstance(data, dict) else None
    mcp_found = isinstance(mcp, dict) and SERVER_NAME in mcp

    log_file = _home() / ".qoder" / "logs" / "dsml-guard.log"
    recent = []
    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-50:]
        for line in lines:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if item.get("event") in ("auto_continue", "auto_compact", "cap_reached", "error"):
                recent.append(item)
    except OSError:
        pass

    try:
        compact_at = max(0, int(os.environ.get("DSML_GUARD_COMPACT_AFTER", "2")))
    except ValueError:
        compact_at = 2

    return {
        "settings": str(settings),
        "settings_error": error,
        "stop_hook_registered": hook_found,
        "mcp_registered": mcp_found,
        "compact_after": compact_at,
        "auto_compaction": compact_at > 0,
        "recent_events": recent[-10:],
        "server_version": SERVER_VERSION,
    }


TOOL_HANDLERS = {
    "guard_check": tool_check,
    "guard_recover": tool_recover,
    "guard_scrub": tool_scrub,
    "guard_scan": tool_scan,
    "guard_status": tool_status,
}


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def result(request_id, payload: dict) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "result": payload})


def error(request_id, code: int, message: str) -> None:
    send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def handle(request: dict) -> None:
    method = request.get("method")
    request_id = request.get("id")
    params = request.get("params") or {}

    if method == "initialize":
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        version = requested if isinstance(requested, str) and requested else "2024-11-05"
        result(
            request_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        )
        return

    if method in ("notifications/initialized", "notifications/cancelled"):
        return

    if method == "ping":
        result(request_id, {})
        return

    if method == "tools/list":
        result(request_id, {"tools": TOOLS})
        return

    if method == "tools/call":
        name = params.get("name") if isinstance(params, dict) else None
        arguments = params.get("arguments") if isinstance(params, dict) else None
        if not isinstance(arguments, dict):
            arguments = {}
        handler = TOOL_HANDLERS.get(name)
        if handler is None:
            error(request_id, -32602, f"unknown tool: {name}")
            return
        try:
            payload = handler(arguments)
        except (ValueError, TypeError) as exc:
            result(
                request_id,
                {
                    "content": [{"type": "text", "text": f"error: {exc}"}],
                    "isError": True,
                },
            )
            return
        except Exception as exc:  # noqa: BLE001 - report, never crash the server
            result(
                request_id,
                {
                    "content": [{"type": "text", "text": f"internal error: {exc}"}],
                    "isError": True,
                },
            )
            return
        result(
            request_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, indent=2, ensure_ascii=False),
                    }
                ],
                "isError": False,
            },
        )
        return

    error(request_id, -32601, f"method not found: {method}")


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            error(None, -32700, "parse error")
            continue
        if isinstance(message, list):
            for item in message:
                if isinstance(item, dict):
                    handle(item)
            continue
        if isinstance(message, dict):
            handle(message)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
