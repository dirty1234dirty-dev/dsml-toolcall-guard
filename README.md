# DSML Tool-Call Guard

<p align="center">
  <a href="https://github.com/dirty1234dirty-dev/dsml-toolcall-guard/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/dirty1234dirty-dev/dsml-toolcall-guard?style=flat-square"></a>
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-22C55E?style=flat-square"></a>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="MCP stdio" src="https://img.shields.io/badge/MCP-stdio-8B5CF6?style=flat-square">
  <img alt="Auto-continue" src="https://img.shields.io/badge/Stop%20hook-auto--continue-F59E0B?style=flat-square">
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.zh-TW.md">繁體中文</a> · <a href="README.zh-CN.md">简体中文</a></p>

**A Stop hook that refuses to let a DeepSeek-style tool-call leak truncate the turn.**
When a model prints DSML tool-call markup as text instead of calling the tool, the response ends with no visible output and no action. This guard detects that leak, blocks the stop, and feeds a continuation instruction back to the agent — automatically. It also ships MCP tools to check, recover, and scrub the markup.

> The failure this fixes: a reply stops mid-sentence, pressing Continue produces nothing, and every later request replays the poisoned turn. Auto-continuation is the enforcement layer; the MCP tools are the repair kit.

## What it detects

Every spelling that reaches clients, including mangled and truncated forms:

```
<|DSML|tool_calls>        </|DSML|tool_calls>        <||DSML||tool_calls>
<|DSML|invoke name="X">   </|DSML|invoke>            <|DSML|tool name="X">
<|DSML|parameter name=…>  </|DSML|parameter>         <|DSML|tool_invoke …>
<|DSML|Tool loop>         </|DSML|Tool>
<||DSML|| calls>          (space inside, tag cut short)
```

Both bar characters are accepted: U+FF5C (fullwidth) and ASCII `|`. Markup that appears **only inside fenced blocks or inline code** is treated as documentation and never blocks a turn.

## How automatic continuation works

```
agent finishes a response
        │
        ▼
Stop hook reads last_assistant_message
        │
        ├── clean ──────────────────────────────► exit 0, turn ends normally
        │
        └── leak outside code spans
                │
                ├── attempt 1: "continue the task, call the tool for real"
                ├── attempt 2: "stop using the text path, complete the task"
                ├── attempt 3: "final automatic continuation"
                └── attempt 4: allow stop, show a system message (loop cap)
```

The hook exits `2` with the instruction on stderr. Qoder rejects the stop and runs that instruction as the next turn. If a complete block survived, the instruction lists the recoverable tool names; otherwise it tells the model to re-derive the action from the request. The cap prevents an infinite loop when the upstream keeps leaking.

## Quick start

```bash
git clone https://github.com/dirty1234dirty-dev/dsml-toolcall-guard.git
cd dsml-toolcall-guard

# Install the Stop hook, the per-turn reminder, and the MCP server
python scripts/install.py install

# Confirm the registrations
python scripts/install.py status
```

Restart Qoder or start a new session so the hooks and MCP server load. The installer:

- writes to `~/.qoder/settings.json` (user scope) by default;
- preserves existing keys and writes a timestamped backup;
- is idempotent;
- uses the current Python interpreter, so it does not depend on `PATH`;
- can target another settings file with `--settings PATH`.

Remove everything it added:

```bash
python scripts/install.py uninstall
```

### Verify without waiting for a real leak

```bash
python -m unittest discover -s tests -v
```

The suite covers canonical, mangled, truncated, documentation-only, transcript-fallback, loop-cap, MCP handshake, and hook-output cases.

To exercise the hook directly:

```bash
python - <<'PY'
import json, subprocess, sys
block = '<|DSML|tool_calls>\n<|DSML|invoke name="Bash">\n<|DSML|parameter name="command" string="true">ls</|DSML|parameter>\n</|DSML|invoke>\n</|DSML|tool_calls>'
proc = subprocess.run(
    [sys.executable, "scripts/dsml_stop_guard.py"],
    input=json.dumps({"session_id": "demo", "last_assistant_message": block}),
    text=True, capture_output=True,
)
print("exit:", proc.returncode)   # 2 means "continue the turn"
print(proc.stderr)
PY
```

## MCP tools

Registered as the `dsml-guard` stdio server. All five tools are read-only.

| Tool | Arguments | Returns / use |
|---|---|---|
| `guard_check` | `text`, `ignore_code=true` | `leaked`, `state`, `markers`, `tags`, `calls` |
| `guard_recover` | `text` | Complete blocks parsed into `{tool, args}` calls to replay |
| `guard_scrub` | `text` | Cleaned text plus the number of markers removed |
| `guard_scan` | `days`, `limit` | Recent Qoder/ZCode log findings with severity |
| `guard_status` | — | Whether the Stop hook and MCP server are registered, plus recent events |

MCP is request/response: it cannot push a new turn by itself. The Stop hook provides automatic continuation; the tools are for diagnosis, recovery, and cleanup.

## CLI tools

```bash
# Scan recent logs (exit 3 = leaks found)
python scripts/scan_dsml.py --days 7

# Recover intended calls from a complete leaked block
python scripts/repair_dsml.py repair --file leak.txt

# Strip markup from a poisoned transcript (writes a .dsml-bak first)
python scripts/repair_dsml.py scrub --file poisoned.jsonl --in-place
```

| State | Meaning | Action |
|---|---|---|
| `recoverable` | Complete block(s) parsed (exit 0) | Replay those calls for real |
| `truncated` | Only closing tags survived (exit 3) | Re-derive from intent; never guess |
| `unknown` | Markers but no complete block (exit 3) | Read the excerpt manually |
| `clean` | No markup (exit 4) | Nothing to do |

The parser handles JSON-escaped quoting (`name=\"Bash\"`), both bar widths, single/double bars, `invoke`/`tool`/`tool_invoke`, and whitespace-mangled tags.

## Configuration

Installed entries (paths are absolute on your machine):

```jsonc
{
  "hooks": {
    "UserPromptSubmit": [{
      "hooks": [{
        "type": "command",
        "command": "<python>",
        "args": ["<repo>/scripts/inject_guard.py"],
        "name": "dsml-user-prompt",
        "timeout": 5
      }]
    }],
    "Stop": [{
      "hooks": [{
        "type": "command",
        "command": "<python>",
        "args": ["<repo>/scripts/dsml_stop_guard.py"],
        "name": "dsml-stop-guard",
        "timeout": 10
      }]
    }]
  },
  "mcpServers": {
    "dsml-guard": {
      "command": "<python>",
      "args": ["<repo>/scripts/mcp_server.py"],
      "alwaysAllow": ["guard_check", "guard_recover", "guard_scrub", "guard_scan", "guard_status"]
    }
  }
}
```

Environment overrides for the Stop hook:

| Variable | Default | Purpose |
|---|---|---|
| `DSML_GUARD_MAX_CONTINUATIONS` | `3` | Maximum automatic continuations per session window |
| `DSML_GUARD_STATE_DIR` | `~/.qoder/state/dsml-guard` | Attempt counters |
| `DSML_GUARD_LOG` | `~/.qoder/logs/dsml-guard.log` | Event log |

State expires after 30 minutes. A clean message clears the counter.

## Safety

- **Documentation is exempt.** Only markup outside code spans counts, so explaining the guard never triggers it.
- **Bounded.** At most three continuations per session window, then the turn ends with a system message.
- **No mutation by default.** The hook reads the message and transcript; it never edits history. Scrubbing is a separate, explicit command that writes a backup first.
- **Read-only MCP.** None of the five tools writes files or runs commands.
- **No network.** Everything is local and uses the Python standard library.

## Compatibility and limits

- Built and verified on Qoder Desktop with the documented `Stop` contract (`last_assistant_message`, `stop_hook_active`, exit `2` + stderr).
- Any host that implements the same Stop hook contract can use the scripts; change the settings path with `--settings`.
- The guard cannot fix the upstream. It detects, continues, recovers, and cleans up. Prefer endpoints with native structured tool calls when leaks are frequent.
- A truncated block (only closing tags) cannot be reconstructed; the guard tells the model to re-derive instead of guessing.

## Repository layout

```text
dsml-toolcall-guard/
├── SKILL.md                  # Agent Skill entry (auto-trigger description)
├── README.md                 # English
├── README.zh-TW.md           # 繁體中文
├── README.zh-CN.md           # 简体中文
├── LICENSE                   # MIT
├── hooks/settings.example.json
├── scripts/
│   ├── dsml_stop_guard.py    # Stop hook: detect leak, block stop, continue
│   ├── guard_core.py         # Shared detection + continuation text
│   ├── inject_guard.py       # UserPromptSubmit reminder
│   ├── mcp_server.py         # MCP stdio server (5 tools)
│   ├── install.py            # Install / uninstall / status
│   ├── scan_dsml.py          # Log scanner
│   └── repair_dsml.py        # Recover / scrub
└── tests/test_guard.py       # 13 offline tests
```

## Development

Python 3.9+, standard library only. No build step.

```bash
python -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).

---

<p align="center">
  Built by <a href="https://github.com/dirty1234dirty-dev">OLITHM</a> ·
  <a href="https://olithm.com/?utm_source=github&utm_medium=repo&utm_campaign=dsml-toolcall-guard">olithm.com</a>
</p>
