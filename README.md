# DSML Tool-Call Guard

<p align="center">
  <a href="https://github.com/dirty1234dirty-dev/dsml-toolcall-guard/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/dirty1234dirty-dev/dsml-toolcall-guard?style=flat-square"></a>
  <a href="LICENSE"><img alt="AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-3DA639?style=flat-square"></a>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="MCP stdio" src="https://img.shields.io/badge/MCP-stdio-8B5CF6?style=flat-square">
  <img alt="Auto-continue" src="https://img.shields.io/badge/Stop%20hook-auto--continue-F59E0B?style=flat-square">
  <img alt="Context compaction" src="https://img.shields.io/badge/context--compaction-0EA5E9?style=flat-square">
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.zh-TW.md">繁體中文</a> · <a href="README.zh-CN.md">简体中文</a></p>

**The first known automatic fix for DeepSeek-style DSML tool-call leaks.**
When a model prints DSML tool-call markup as text instead of calling the tool, the reply ends with no visible output and no action. This guard detects the leak, blocks the stop, and feeds a continuation instruction back to the agent — automatically. If the leak repeats, it clears the poisoned context, injects a bounded recovery brief, and keeps the task moving. It also ships MCP tools to check, recover, and scrub the markup.

> To the best of our knowledge, this is the first public project that automatically detects and recovers from `|DSML|` leaks instead of leaving the turn truncated. If you know of an earlier one, open an issue and we will link it.

> The failure this fixes: a reply stops mid-sentence, pressing Continue produces nothing, and every later request replays the poisoned turn. Auto-continuation is the enforcement layer; context compaction is the loop breaker; the MCP tools are the repair kit.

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
                ├── attempt 2: clear context + recovery brief (compaction)
                ├── attempt 3: "final automatic continuation"
                └── attempt 4: allow stop, show a system message (loop cap)
```

On the first leak the hook exits `2` with the instruction on stderr. Qoder rejects the stop and runs that instruction as the next turn. If a complete block survived, the instruction lists the recoverable tool names; otherwise it tells the model to re-derive the action from the request.

On a repeat leak the history itself is considered poisoned. The hook writes a full Stop decision to stdout and exits `0`:

```json
{
  "decision": "block",
  "reason": "…recovery brief…",
  "hookSpecificOutput": { "hookEventName": "Stop", "clearContext": true }
}
```

Qoder clears the conversation context for the next turn and continues from `reason`, while the saved transcript is retained. The brief carries the original request, recent tool activity, the last visible progress, and any recoverable calls, so the task does not restart. This is the temporary escape from the `|DSML|` loop: replaying the contaminated history is what keeps reproducing the leak.

## Why leaks loop, and why compaction breaks it

DSML leaks usually surface after the session's context/temperature state (often referred to as `tmp`) has degraded: very long runs, a transcript already containing a bad turn, or a relay that mis-serializes native tool calls. One leaked block then teaches every later request the same broken format, because assistant turns are replayed as history.

- **First leak:** a normal continuation is enough; the task just needs to finish.
- **Repeat leak:** the history is the problem, not the instruction. Clearing it removes the bad examples from the working context.
- **Transcript safety:** the on-disk transcript is never deleted by the clear, so nothing is lost.
- **No per-turn reminder:** the guard never injects the forbidden markup names into every prompt. Earlier versions did, and repeating those tokens primed the very leak they were meant to prevent; the installer now removes any legacy reminder hook it finds.

This does not repair the upstream model or relay. It gives you an automatic, bounded way out of the loop until you can switch to a native structured tool-call endpoint.

## Quick start

```bash
git clone https://github.com/dirty1234dirty-dev/dsml-toolcall-guard.git
cd dsml-toolcall-guard

# Install the Stop hook and the MCP server (Qoder)
python scripts/install.py install

# Confirm the registrations
python scripts/install.py status
```

Restart Qoder or start a new session so the hooks and MCP server load. The installer:

- writes to `~/.qoder/settings.json` (user scope) by default;
- also supports ZCode (`--client zcode`, writing `~/.zcode/cli/config.json`, or `--client all`);
- installs only the Stop hook and MCP server, and removes any legacy per-turn reminder hook;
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

The suite covers canonical, mangled, truncated, documentation-only, transcript-fallback, loop-cap, context-compaction, MCP handshake, retired hook silence, installer migrations, hook-output, and state-loss safety cases.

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
| `guard_status` | — | Registration, `compact_after`, and recent continuation/compaction events |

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

Installed entries (paths are absolute on your machine). Qoder:

```jsonc
{
  "hooks": {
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

ZCode uses the same idea under `hooks.events.Stop` (a `type: "process"` entry with `timeoutMs` and `statusMessage`) and `mcp.servers.dsml-guard`.

Environment overrides for the Stop hook:

| Variable | Default | Purpose |
|---|---|---|
| `DSML_GUARD_MAX_CONTINUATIONS` | `3` | Maximum automatic continuations per session window |
| `DSML_GUARD_COMPACT_AFTER` | `2` | Attempt that triggers context compaction; `0` disables it |
| `DSML_GUARD_STATE_DIR` | `~/.qoder/state/dsml-guard` | Attempt counters and recovery briefs |
| `DSML_GUARD_LOG` | `~/.qoder/logs/dsml-guard.log` | Event log |

State expires after 30 minutes. A clean message clears the counter.

## Safety

- **Documentation is exempt.** Only markup outside code spans counts, so explaining the guard never triggers it.
- **Bounded.** At most three continuations per session window, at most one context clear, then the turn ends with a system message.
- **Context clearing is bounded and non-destructive.** It uses the host's documented Stop decision (`decision: block` + `clearContext: true`); the saved transcript is retained, and the injected brief is limited to the original request, recent tool names, and the last visible progress.
- **No mutation by default.** The hook reads the message and transcript; it never edits history. Scrubbing is a separate, explicit command that writes a backup first.
- **Read-only MCP.** None of the five tools writes files or runs commands.
- **No network.** Everything is local and uses the Python standard library.

## Compatibility and limits

- Built and verified on Qoder with the documented `Stop` contract (`last_assistant_message`, `stop_hook_active`, exit `2` + stderr, and the full `decision: block` + `clearContext` decision).
- ZCode is supported by the installer through its `hooks.events` config schema; its Stop hook contract is assumed to match Qoder's, and hosts without the `clearContext` decision degrade to a normal continuation.
- Any host that implements the same Stop hook contract can use the scripts; change the settings path with `--settings`.
- The guard cannot fix the upstream. It detects, continues, compacts, recovers, and cleans up. Prefer endpoints with native structured tool calls when leaks are frequent.
- A truncated block (only closing tags) cannot be reconstructed; the guard tells the model to re-derive instead of guessing.

## Repository layout

```text
dsml-toolcall-guard/
├── SKILL.md                  # Agent Skill entry (auto-trigger description)
├── README.md                 # English
├── README.zh-TW.md           # 繁體中文
├── README.zh-CN.md           # 简体中文
├── LICENSE                   # AGPL-3.0
├── hooks/settings.example.json
├── scripts/
│   ├── dsml_stop_guard.py    # Stop hook: continue, compact context on repeat leak
│   ├── guard_core.py         # Shared detection + continuation/compaction text
│   ├── inject_guard.py       # Retired reminder hook: silent no-op
│   ├── mcp_server.py         # MCP stdio server (5 tools)
│   ├── install.py            # Install / uninstall / status (Qoder + ZCode)
│   ├── scan_dsml.py          # Log scanner
│   └── repair_dsml.py        # Recover / scrub
└── tests/test_guard.py       # 20 offline tests
```

## Keywords

DeepSeek DSML · DSML tool_calls · `|DSML|` leak · tool-call markup printed as text · reply stops mid-sentence · Continue does nothing · turn truncation · poisoned transcript · context poisoning · context compaction · auto-continue · Stop hook · Qoder hooks · Claude Code hooks · Codex hooks · MCP server · MCP stdio · agent skill · AI agent guardrail · tool calling · OpenAI-compatible relay · sheapi · olithm · Python

工具呼叫外洩 · 工具调用泄漏 · 對話截斷 · 对话截断 · 自動續寫 · 自动续写 · 上下文壓縮 · 上下文压缩 · 繼續對話 · 继续对话 · 護欄 · 护栏 · 代理技能 · 智能體工具調用 · 智能体工具调用

## Development

Python 3.9+, standard library only. No build step.

```bash
python -m unittest discover -s tests -v
```

## License

AGPL-3.0. See [LICENSE](LICENSE).

---

<p align="center">
  Built by <a href="https://github.com/dirty1234dirty-dev">OLITHM</a> ·
  <a href="https://olithm.com/?utm_source=github&utm_medium=repo&utm_campaign=dsml-toolcall-guard">olithm.com</a>
</p>
