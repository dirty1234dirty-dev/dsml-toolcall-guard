---
name: dsml-toolcall-guard
license: AGPL-3.0
description: Never emit DeepSeek DSML tool-call markup as visible text, and auto-recover when it still leaks. A Stop hook detects leaked markup, refuses to end the turn, continues the reply, and on a repeat leak clears the poisoned context and injects a recovery brief instead of leaving the task truncated. MCP tools check, recover, scrub and report status. Use whenever a reply stops mid-sentence, a Continue produces no visible output, a tool call silently does nothing, the model is a DeepSeek/sheapi/relay endpoint, or you need to scan Qoder/ZCode logs for leaked tool markup or a |DSML| loop.
---

# DSML tool-call guard

## The rule

Never write DSML markup as text. Not as an example, not "for illustration", not
inside a code fence in an answer. If you intend to call a tool, call it. If a
call fails, call it again or explain the failure — do not describe the markup.

The markers, in every spelling that reaches clients:

```
<|DSML|tool_calls>        </|DSML|tool_calls>        <||DSML||tool_calls>
<|DSML|invoke name="X">   </|DSML|invoke>            <|DSML|tool name="X">
<|DSML|parameter name=…>  </|DSML|parameter>         <|DSML|tool_invoke …>
<|DSML|Tool loop>         </|DSML|Tool>
<||DSML|| calls>          (mangled: space inside, tag truncated)
```

Bars appear as U+FF5C (fullwidth) or ASCII `|`. A user typing these markers to
ask you to stop is legitimate; the scanner distinguishes who said it.

## Automatic recovery (the part that prevents truncation)

This is, to our knowledge, the first public automatic fix for `|DSML|` leaks:
detection, continuation, and context compaction without manual repair.

A skill alone cannot fix this failure: the model has to recognize the situation,
and the failure mode *is* the model not recognizing it. Enforcement therefore
lives in a **Stop hook**:

1. Qoder finishes a response and calls `Stop` with `last_assistant_message`.
2. `scripts/dsml_stop_guard.py` strips fenced/inline code and looks for markup
   outside it.
3. On the first leak it exits `2` and writes a continuation instruction to
   stderr. Qoder rejects the stop and feeds that instruction back as the next
   turn.
4. On a repeat leak the history itself is treated as poisoned. The hook emits a
   full Stop decision on stdout (`decision: block`, `hookSpecificOutput.clearContext: true`)
   and exits `0`. Qoder clears the working context and continues from the
   recovery brief in `reason`; the saved transcript is retained.
5. The brief carries the original request, recent tool activity, the last
   visible progress, and any recoverable calls, so the task continues instead
   of restarting.
6. A per-session cap (default 3) stops the loop if the upstream keeps leaking.
   Compaction happens once per window, on attempt 2 by default.

Clean text exits `0` and changes nothing. Markup that appears only inside code
spans is treated as documentation and never blocks, so explaining this skill
does not trigger it.

### Why compaction is the escape hatch

Leaks usually surface after the context/temperature state (`tmp`) has degraded:
very long runs, a transcript that already contains a bad turn, or a relay that
mis-serializes native tool calls. Because assistant turns are replayed as
history, one leaked block teaches the next turn the same broken format. A plain
continuation fixes the first occurrence; if it recurs, removing the bad history
from the working context is what breaks the cycle. The transcript is kept on
disk, so nothing is lost.

Install the Stop hook and MCP server for the current user:

```bash
python scripts/install.py install
python scripts/install.py status
```

`install` writes to `~/.qoder/settings.json` by default (use `--client zcode`
or `--client all` for ZCode's `~/.zcode/cli/config.json`), backs the file up
first, and is idempotent. It installs only the Stop hook and MCP server and
removes any legacy per-turn reminder hook: repeating the forbidden markup names
in every prompt primed the exact leak it was meant to prevent. `uninstall`
removes only the entries it added.

## Why this matters more than it looks

When the model emits markup as text, three things go wrong in sequence:

1. The turn completes with **no visible text and no tool call**.
2. The harness injects "your previous response had no visible output".
3. The model produces the same markup again. The user sees the agent freeze
   mid-sentence, and pressing Continue does nothing.

This is a real end-of-turn loop, not a UI bug. A leaked block also **poisons
every later request** in the session, because prior assistant turns are replayed
as history. The Stop hook breaks the loop; compaction removes the poisoned
examples from the working context; scrubbing repairs the history on disk.

DeepSeek-family endpoints served through relays are the usual source.

## Retry discipline

When a tool call fails, the correct response is another tool call with a
corrected argument — never prose wrapped in DSML, and never a fake call you
describe but don't make.

1. Read the actual error. Most failures are a bad path, a missing flag, or a
   timeout, not a protocol problem.
2. Retry with the argument fixed, or with a different tool.
3. After two identical failures, stop retrying and report what failed and what
   you tried.

If you catch yourself about to write any variant of the marker, delete it and
emit the tool call through the tool channel instead.

## MCP tools

The bundled stdio server (`scripts/mcp_server.py`, registered as `dsml-guard`)
exposes five read-only tools:

| Tool | Use it to |
|---|---|
| `guard_check` | Inspect a suspicious response; returns `leaked`, `state`, `markers`, `calls` |
| `guard_recover` | Parse complete blocks into real tool calls you can replay |
| `guard_scrub` | Remove markup from text before it re-enters history |
| `guard_scan` | Scan recent Qoder/ZCode logs for assistant-authored leaks |
| `guard_status` | Confirm the Stop hook and MCP server are registered in Qoder/ZCode, check for a leftover reminder hook, and see `compact_after` and recent continue/compact events |

MCP is request/response, so it cannot continue a turn by itself. The Stop hook
is what makes continuation automatic; the tools are for diagnosis and repair.

## Detecting leaks in a session

```bash
python "$HOME/.agents/skills/dsml-toolcall-guard/scripts/scan_dsml.py" --days 7
```

Exit 3 means leaks were found. Only assistant-authored text counts; a user
echoing the markers is excluded. The scanner covers Qoder session transcripts
and ZCode logs. An *assistant* turn legitimately discussing these markers is
still flagged — read the excerpt before concluding anything.

The scanner also catches markup buried in a failed turn's `error` blob, which is
where a leaked-DSML turn usually ends up.

## Recovering a leaked block

A **complete** block still carries the tool name and parameters, so the intended
call can be replayed:

```bash
python "$HOME/.agents/skills/dsml-toolcall-guard/scripts/repair_dsml.py" repair --file leak.txt
```

| state | meaning | action |
|---|---|---|
| `recoverable` | complete block(s) parsed (exit 0) | make those tool calls for real |
| `truncated` | only closing tags survived (exit 3) | unrecoverable — re-derive from intent |
| `unknown` | markers but no complete block (exit 3) | read the excerpt yourself |
| `clean` | no markup (exit 4) | nothing to do |

**Do not guess a truncated call.** When only closing tags remain, the tool name
and inputs were consumed upstream; inventing a call would run the wrong
command. Re-issue from what the user asked for.

The parser handles JSON-escaped quoting (`name=\"Bash\"`), both bar widths,
single/double bars, `invoke`/`tool`/`tool_invoke`, and whitespace-mangled tags.

## Scrubbing a poisoned transcript

Once a bad turn is in history, every later request replays it:

```bash
python "$HOME/.agents/skills/dsml-toolcall-guard/scripts/repair_dsml.py" scrub --file poisoned.jsonl --in-place
```

It writes a `.dsml-bak` first and deletes only the markup, leaving the prose.
Prefer starting a fresh session when you can; scrubbing is a repair of last
resort.

## What this skill does not do

It cannot fix the upstream. The model or relay is producing bad markup; the
guard detects, continues, recovers, and cleans up after it. Reducing exposure
helps:

- Prefer an endpoint whose tool-call format is native (structured `tool_use` /
  `tool_calls`) rather than a text-emulated one.
- If leaks are frequent on one provider, route that provider elsewhere or use a
  model that emits native tool calls.

The hook is only as good as the host honoring Stop exit codes. If a client does
not run Stop hooks, use the MCP tools or the CLI scripts manually. Context
compaction relies on the documented `decision: block` + `clearContext` Stop
decision; hosts without it still receive the reason as a continuation prompt,
which degrades gracefully.

## Note on "use a standalone Git Bash"

The DSML leak is a **model output** issue — no shell wrapper can prevent it,
because the markup is generated before any tool runs. Git Bash matters only for
the separate problem of temp-directory buildup; that lives in the
`git-bash-temp-hygiene` skill. A leak shows up as markup *in the reply*, while a
shell problem shows up as a bash error *in the tool result*.
