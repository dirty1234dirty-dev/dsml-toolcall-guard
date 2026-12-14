#!/usr/bin/env python3
"""Install or remove the DSML guard's Stop hook and MCP server.

Usage:
    python scripts/install.py install [--client qoder|zcode|all] [--settings PATH]
    python scripts/install.py uninstall [--client qoder|zcode|all] [--settings PATH]
    python scripts/install.py status [--client qoder|zcode|all] [--settings PATH]

Qoder stores user hooks in ~/.qoder/settings.json; ZCode stores them in
~/.zcode/cli/config.json under hooks.events. Both receive the Stop hook and the
MCP server. The installer never registers a UserPromptSubmit reminder: echoing
the forbidden markup names in every prompt primed the very leak it was meant to
prevent. Any legacy reminder hook found in the config is removed.

Existing content is preserved; a timestamped backup is written before every
change. The installer uses the current Python interpreter so the hooks do not
depend on PATH.
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
HOOK_NAME = "dsml-stop-guard"
LEGACY_PROMPT_HOOK_NAME = "dsml-user-prompt"
MCP_NAME = "dsml-guard"
MCP_TOOLS = ["guard_check", "guard_recover", "guard_scrub", "guard_scan", "guard_status"]
STOP_SCRIPT = "dsml_stop_guard.py"
LEGACY_PROMPT_SCRIPT = "inject_guard.py"
MCP_SCRIPT = "mcp_server.py"
CLIENTS = ("qoder", "zcode")


def default_settings(client: str) -> Path:
    home = Path.home()
    if client == "zcode":
        return home / ".zcode" / "cli" / "config.json"
    return home / ".qoder" / "settings.json"


def detect_client(path: Path) -> str:
    marker = str(path).replace("\\", "/").lower()
    if "/.zcode/" in marker:
        return "zcode"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        hooks = data.get("hooks") if isinstance(data, dict) else None
        if isinstance(hooks, dict) and isinstance(hooks.get("events"), dict):
            return "zcode"
    return "qoder"


def load(path: Path) -> dict:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"settings root is not an object: {path}")
    return data


def backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time_ns() % 1_000_000):06d}"
    target = path.with_name(f"{path.name}.dsml-bak-{stamp}")
    shutil.copy2(path, target)
    return target


def hook_events(data: dict, client: str, create: bool) -> dict:
    hooks = data.get("hooks")
    if client == "zcode":
        if create:
            if not isinstance(hooks, dict):
                hooks = data["hooks"] = {}
            events = hooks.get("events")
            if not isinstance(events, dict):
                events = hooks["events"] = {}
            return events
        if isinstance(hooks, dict) and isinstance(hooks.get("events"), dict):
            return hooks["events"]
        return {}
    if create:
        if not isinstance(hooks, dict):
            hooks = data["hooks"] = {}
        return hooks
    return hooks if isinstance(hooks, dict) else {}


def cleanup_hooks(data: dict, client: str, events: dict) -> None:
    if client == "zcode":
        hooks = data.get("hooks")
        if isinstance(hooks, dict) and not events and isinstance(hooks.get("events"), dict):
            hooks.pop("events", None)
            if not hooks:
                data.pop("hooks", None)
        return
    if not events and isinstance(data.get("hooks"), dict) and not data["hooks"]:
        data.pop("hooks", None)


def mcp_store(data: dict, client: str, create: bool) -> dict:
    if client == "zcode":
        root = data.get("mcp")
        if create:
            if not isinstance(root, dict):
                root = data["mcp"] = {}
            servers = root.get("servers")
            if not isinstance(servers, dict):
                servers = root["servers"] = {}
            return servers
        if isinstance(root, dict) and isinstance(root.get("servers"), dict):
            return root["servers"]
        return {}
    root = data.get("mcpServers")
    if create:
        if not isinstance(root, dict):
            root = data["mcpServers"] = {}
        return root
    return root if isinstance(root, dict) else {}


def entry_blob(entry: dict) -> str:
    parts = []
    for key in ("name", "command"):
        value = entry.get(key)
        if isinstance(value, str):
            parts.append(value)
    args = entry.get("args")
    if isinstance(args, list):
        parts.extend(str(item) for item in args)
    elif isinstance(args, str):
        parts.append(args)
    return " ".join(parts)


def entry_uses(entry: dict, script: str) -> bool:
    return script.lower() in entry_blob(entry).lower()


def is_stop_hook(entry: dict) -> bool:
    return entry.get("name") == HOOK_NAME or entry_uses(entry, STOP_SCRIPT)


def is_legacy_prompt_hook(entry: dict) -> bool:
    return entry.get("name") == LEGACY_PROMPT_HOOK_NAME or entry_uses(entry, LEGACY_PROMPT_SCRIPT)


def remove_matches(events: dict, predicate) -> bool:
    changed = False
    for event in list(events):
        groups = events.get(event)
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for group in groups:
            if not isinstance(group, dict):
                kept_groups.append(group)
                continue
            entries = group.get("hooks")
            if not isinstance(entries, list):
                kept_groups.append(group)
                continue
            kept = [entry for entry in entries if not (isinstance(entry, dict) and predicate(entry))]
            if len(kept) != len(entries):
                changed = True
                group["hooks"] = kept
            if kept:
                kept_groups.append(group)
        if len(kept_groups) != len(groups):
            changed = True
            events[event] = kept_groups
        if not kept_groups:
            del events[event]
    return changed


def find_matches(events: dict, predicate) -> list[dict]:
    found = []
    for groups in events.values():
        if not isinstance(groups, list):
            continue
        for group in groups:
            if not isinstance(group, dict):
                continue
            for entry in group.get("hooks") or []:
                if isinstance(entry, dict) and predicate(entry):
                    found.append(entry)
    return found


def stop_entry(client: str) -> dict:
    script = SCRIPTS / STOP_SCRIPT
    if client == "zcode":
        return {
            "type": "process",
            "command": sys.executable,
            "args": [str(script)],
            "timeoutMs": 10000,
            "statusMessage": "Checking for malformed tool-call text",
        }
    return {
        "type": "command",
        "command": sys.executable,
        "args": [str(script)],
        "name": HOOK_NAME,
        "timeout": 10,
    }


def add_hook(events: dict, event: str, entry: dict) -> None:
    groups = events.get(event)
    if not isinstance(groups, list):
        groups = events[event] = []
    groups.append({"hooks": [entry]})


def sync_mcp(data: dict, client: str) -> None:
    servers = mcp_store(data, client, create=True)
    script = str(SCRIPTS / MCP_SCRIPT)
    if client == "zcode":
        existing = servers.get(MCP_NAME)
        if isinstance(existing, dict):
            updated = dict(existing)
            updated["type"] = "stdio"
            updated["command"] = sys.executable
            updated["args"] = [script]
            if updated != existing:
                servers[MCP_NAME] = updated
        else:
            servers[MCP_NAME] = {"type": "stdio", "command": sys.executable, "args": [script]}
        return
    desired = {
        "command": sys.executable,
        "args": [script],
        "description": "DSML leak detection, recovery and transcript scrubbing",
        "alwaysAllow": MCP_TOOLS,
    }
    if servers.get(MCP_NAME) != desired:
        servers[MCP_NAME] = desired


def remove_mcp(data: dict, client: str) -> bool:
    servers = mcp_store(data, client, create=False)
    if MCP_NAME not in servers:
        return False
    del servers[MCP_NAME]
    if client == "zcode":
        root = data.get("mcp")
        if isinstance(root, dict) and not servers:
            root.pop("servers", None)
            if not root:
                data.pop("mcp", None)
    elif not servers and isinstance(data.get("mcpServers"), dict) and not data["mcpServers"]:
        data.pop("mcpServers", None)
    return True


def install(path: Path, client: str) -> int:
    data = load(path)
    original = copy.deepcopy(data)
    events = hook_events(data, client, create=True)

    remove_matches(events, lambda entry: is_stop_hook(entry) or is_legacy_prompt_hook(entry))
    add_hook(events, "Stop", stop_entry(client))
    sync_mcp(data, client)

    if data == original:
        print(f"already installed: {path}")
        return 0

    path.parent.mkdir(parents=True, exist_ok=True)
    previous = backup(path)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    name = "Qoder" if client == "qoder" else "ZCode"
    print(f"installed into {path} ({name})")
    if previous:
        print(f"backup: {previous}")
    print(f"Restart {name} or start a new session so the hooks and MCP server load.")
    return 0


def uninstall(path: Path, client: str) -> int:
    data = load(path)
    original = copy.deepcopy(data)
    events = hook_events(data, client, create=False)
    remove_matches(events, lambda entry: is_stop_hook(entry) or is_legacy_prompt_hook(entry))
    cleanup_hooks(data, client, events)
    remove_mcp(data, client)

    if data == original:
        print(f"nothing to remove in {path}")
        return 0

    previous = backup(path)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"removed from {path}")
    if previous:
        print(f"backup: {previous}")
    return 0


def status(path: Path, client: str) -> int:
    data = load(path) if path.exists() else {}
    events = hook_events(data, client, create=False)
    stop_found = bool(find_matches(events, is_stop_hook))
    prompt_found = bool(find_matches(events, is_legacy_prompt_hook))
    servers = mcp_store(data, client, create=False)
    mcp_entry = servers.get(MCP_NAME)
    mcp_found = MCP_NAME in servers
    mcp_enabled = True
    if isinstance(mcp_entry, dict) and "enabled" in mcp_entry:
        mcp_enabled = bool(mcp_entry.get("enabled"))
    report = {
        "client": client,
        "settings": str(path),
        "settings_exists": path.exists(),
        "stop_hook": stop_found,
        "prompt_hook": prompt_found,
        "mcp_server": mcp_found,
        "mcp_enabled": mcp_enabled,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if stop_found and not prompt_found and mcp_found else 1


def resolve_targets(args) -> list[tuple[str, Path]]:
    if args.client == "all":
        if args.settings:
            raise SystemExit("--settings cannot be combined with --client all")
        return [(client, default_settings(client)) for client in CLIENTS]
    if args.settings:
        path = Path(args.settings).expanduser()
        client = args.client or detect_client(path)
        return [(client, path)]
    client = args.client or "qoder"
    return [(client, default_settings(client))]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Install the DSML guard hooks and MCP server.")
    parser.add_argument("command", choices=["install", "uninstall", "status"])
    parser.add_argument("--client", choices=[*CLIENTS, "all"], help="Client config to update (default: auto or qoder)")
    parser.add_argument("--settings", help="settings.json or config.json path")
    args = parser.parse_args(argv)

    targets = resolve_targets(args)
    code = 0
    for client, path in targets:
        if args.command == "install":
            result = install(path, client)
        elif args.command == "uninstall":
            result = uninstall(path, client)
        else:
            result = status(path, client)
        code = code or result
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
