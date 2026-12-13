#!/usr/bin/env python3
"""Install or remove the DSML guard's Stop hook and MCP server.

Usage:
    python scripts/install.py install [--settings PATH]
    python scripts/install.py uninstall [--settings PATH]
    python scripts/install.py status [--settings PATH]

The default target is ~/.qoder/settings.json (user scope). Existing content is
preserved; a timestamped backup is written before every change. The installer
uses the current Python interpreter so the hooks do not depend on PATH.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
HOOK_NAME = "dsml-stop-guard"
PROMPT_HOOK_NAME = "dsml-user-prompt"
MCP_NAME = "dsml-guard"
MCP_TOOLS = ["guard_check", "guard_recover", "guard_scrub", "guard_scan", "guard_status"]


def default_settings() -> Path:
    return Path.home() / ".qoder" / "settings.json"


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


def hook_entry(script: Path, name: str, timeout: int) -> dict:
    return {
        "type": "command",
        "command": sys.executable,
        "args": [str(script)],
        "name": name,
        "timeout": timeout,
    }


def merge_hook(hooks: dict, event: str, entry: dict) -> bool:
    groups = hooks.setdefault(event, [])
    for group in groups:
        if not isinstance(group, dict):
            continue
        for existing in group.get("hooks") or []:
            if isinstance(existing, dict) and existing.get("name") == entry["name"]:
                if existing != entry:
                    existing.clear()
                    existing.update(entry)
                    return True
                return False
    groups.append({"hooks": [entry]})
    return True


def remove_hook(hooks: dict, name: str) -> bool:
    changed = False
    for event in list(hooks):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for group in groups:
            if not isinstance(group, dict):
                kept_groups.append(group)
                continue
            entries = group.get("hooks")
            if isinstance(entries, list):
                kept = [e for e in entries if not (isinstance(e, dict) and e.get("name") == name)]
                if len(kept) != len(entries):
                    changed = True
                group["hooks"] = kept
            if group.get("hooks"):
                kept_groups.append(group)
            elif group.get("hooks") == []:
                changed = True
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
            changed = True
    return changed


def install(settings_path: Path) -> int:
    data = load(settings_path)
    hooks = data.setdefault("hooks", {})
    mcp = data.setdefault("mcpServers", {})

    changed = False
    changed |= merge_hook(
        hooks,
        "UserPromptSubmit",
        hook_entry(SCRIPTS / "inject_guard.py", PROMPT_HOOK_NAME, 5),
    )
    changed |= merge_hook(
        hooks,
        "Stop",
        hook_entry(SCRIPTS / "dsml_stop_guard.py", HOOK_NAME, 10),
    )

    desired_mcp = {
        "command": sys.executable,
        "args": [str(SCRIPTS / "mcp_server.py")],
        "description": "DSML leak detection, recovery and transcript scrubbing",
        "alwaysAllow": MCP_TOOLS,
    }
    if mcp.get(MCP_NAME) != desired_mcp:
        mcp[MCP_NAME] = desired_mcp
        changed = True

    if not changed:
        print(f"already installed: {settings_path}")
        return 0

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    previous = backup(settings_path)
    settings_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"installed into {settings_path}")
    if previous:
        print(f"backup: {previous}")
    print("Restart Qoder or start a new session so the hooks and MCP server load.")
    return 0


def uninstall(settings_path: Path) -> int:
    data = load(settings_path)
    hooks = data.get("hooks", {})
    mcp = data.get("mcpServers", {})
    changed = False
    if isinstance(hooks, dict):
        changed |= remove_hook(hooks, HOOK_NAME)
        changed |= remove_hook(hooks, PROMPT_HOOK_NAME)
        if not hooks:
            data.pop("hooks", None)
    if isinstance(mcp, dict) and MCP_NAME in mcp:
        del mcp[MCP_NAME]
        changed = True
        if not mcp:
            data.pop("mcpServers", None)

    if not changed:
        print(f"nothing to remove in {settings_path}")
        return 0

    previous = backup(settings_path)
    settings_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"removed from {settings_path}")
    if previous:
        print(f"backup: {previous}")
    return 0


def status(settings_path: Path) -> int:
    data = load(settings_path) if settings_path.exists() else {}
    hooks = data.get("hooks", {}) if isinstance(data.get("hooks"), dict) else {}
    names = []
    for groups in hooks.values():
        for group in groups if isinstance(groups, list) else []:
            for entry in group.get("hooks") or [] if isinstance(group, dict) else []:
                if isinstance(entry, dict) and entry.get("name"):
                    names.append(entry["name"])
    mcp = data.get("mcpServers", {}) if isinstance(data.get("mcpServers"), dict) else {}
    report = {
        "settings": str(settings_path),
        "settings_exists": settings_path.exists(),
        "stop_hook": HOOK_NAME in names,
        "prompt_hook": PROMPT_HOOK_NAME in names,
        "mcp_server": MCP_NAME in mcp,
        "hook_names": names,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["stop_hook"] and report["mcp_server"] else 1


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Install the DSML guard hooks and MCP server.")
    parser.add_argument("command", choices=["install", "uninstall", "status"])
    parser.add_argument("--settings", help="settings.json path (default: ~/.qoder/settings.json)")
    args = parser.parse_args(argv)
    path = Path(args.settings).expanduser() if args.settings else default_settings()
    if args.command == "install":
        return install(path)
    if args.command == "uninstall":
        return uninstall(path)
    return status(path)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
