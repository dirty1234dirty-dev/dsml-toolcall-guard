# DSML 工具调用护栏

<p align="center">
  <a href="https://github.com/dirty1234dirty-dev/dsml-toolcall-guard/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/dirty1234dirty-dev/dsml-toolcall-guard?style=flat-square"></a>
  <a href="LICENSE"><img alt="AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-3DA639?style=flat-square"></a>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="MCP stdio" src="https://img.shields.io/badge/MCP-stdio-8B5CF6?style=flat-square">
  <img alt="自动续写" src="https://img.shields.io/badge/Stop%20hook-%E8%87%AA%E5%8A%A8%E7%BB%AD%E5%86%99-F59E0B?style=flat-square">
  <img alt="Context compaction" src="https://img.shields.io/badge/context--compaction-0EA5E9?style=flat-square">
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.zh-TW.md">繁體中文</a> · <b>简体中文</b></p>

**全球第一个已知能自动修复 DeepSeek 风格 DSML 工具调用泄漏的方案。**
当模型把 DSML 工具调用标记当成文字输出，而不是真的调用工具时，回复会以“没有可见输出、也没有动作”结束。这个护栏会检测泄漏、拒绝结束回合，并把续写指令送回 Agent——全自动完成。若泄漏重复发生，它会清空被污染的上下文、注入精简的恢复摘要，让任务继续走下去。它还附带一组 MCP 工具，用于检查、还原与清除标记。

> 据我们所知，这是第一个公开项目能在 `|DSML|` 泄漏时自动检测并恢复，而不是让回合停在半途。如果你知道更早的实现，欢迎开 issue，我们会补上链接。

> 它修复的故障：回复说到一半停住、按 Continue 没反应、之后每个请求都重播被污染的回合。自动续写是强制层；上下文压缩是打破循环的手段；MCP 工具是修复包。

## 检测什么

所有会到达客户端的写法，包括被扭曲与截断的形式：

```
<|DSML|tool_calls>        </|DSML|tool_calls>        <||DSML||tool_calls>
<|DSML|invoke name="X">   </|DSML|invoke>            <|DSML|tool name="X">
<|DSML|parameter name=…>  </|DSML|parameter>         <|DSML|tool_invoke …>
<|DSML|Tool loop>         </|DSML|Tool>
<||DSML|| calls>          （中间有空格、标签被截短）
```

两种竖线字符都接受：U+FF5C（全角）与 ASCII `|`。**只出现在围栏区块或行内代码**里的标记会被视为文档说明，永远不会拦截回合。

## 自动续写如何工作

```
Agent 完成一段回复
        │
        ▼
Stop hook 读取 last_assistant_message
        │
        ├── 干净 ──────────────────────────────► 退出 0，正常结束
        │
        └── 代码区块外有泄漏
                │
                ├── 第 1 次：继续任务，真的调用工具（保留上下文）
                ├── 第 2 次：清空上下文＋恢复摘要（压缩）
                ├── 第 3 次：最后一次自动续写
                └── 第 4 次：允许结束，显示系统消息（循环上限）
```

第一次泄漏时，Hook 以退出码 `2` 结束，并把指令写到 stderr。Qoder 会拒绝这次停止，把该指令当成下一个回合执行。如果泄漏区块仍然完整，指令会列出可还原的工具名称；否则要求模型从原始需求重新推导动作。

泄漏重复发生时，问题被视为历史本身已中毒。Hook 改为把完整的 Stop 决策写到 stdout 并以 `0` 结束：

```json
{
  "decision": "block",
  "reason": "…恢复摘要…",
  "hookSpecificOutput": { "hookEventName": "Stop", "clearContext": true }
}
```

Qoder 会为下一个回合清空对话上下文，并从 `reason` 继续；已保存的 transcript 仍保留。摘要把原始需求、近期工具活动、最后可见进度与可还原调用带进新回合，因此任务不会重来。这就是暂时脱离 `|DSML|` 循环的方法：重播被污染的历史，正是让泄漏不断重现的原因。

## 为什么会循环，为什么压缩能解

DSML 泄漏通常出现在会话的上下文／温度状态（俗称 `tmp`）劣化之后：运行太久、transcript 已含坏回合，或中转把原生工具调用序列化错了。一个泄漏区块会教会之后的每个请求同样的错误格式，因为 assistant 回合会被当成历史重播。

- **第一次泄漏：** 普通续写就够，任务只差把它做完。
- **重复泄漏：** 问题在历史，不在指令；清掉它才能把坏示例移出工作上下文。
- **Transcript 安全：** 清空不会删除磁盘上的 transcript，不会丢失内容。
- **没有每回合提醒：** 护栏不会把禁用标记的名称注入每条提示。旧版曾这样做，重复这些词反而诱发它原本要防止的泄漏；安装器现在会移除找到的旧提醒 hook。

它不会修好上游模型或中转，但提供一个自动、有上限的脱困方式，直到你能改用原生结构化工具调用的端点。

## 快速开始

```bash
git clone https://github.com/dirty1234dirty-dev/dsml-toolcall-guard.git
cd dsml-toolcall-guard

# 安装 Stop hook 与 MCP 服务器（Qoder）
python scripts/install.py install

# 确认注册状态
python scripts/install.py status
```

重启 Qoder 或打开新会话，让 hook 与 MCP 服务器加载。安装器会：

- 默认写入 `~/.qoder/settings.json`（用户级）；
- 也支持 ZCode（`--client zcode`，写入 `~/.zcode/cli/config.json`，或 `--client all`）；
- 只安装 Stop hook 与 MCP 服务器，并移除任何旧的每回合提醒 hook；
- 保留现有设置，并先写入带时间戳的备份；
- 可重复执行（idempotent）；
- 使用当前 Python 解释器，不依赖 `PATH`；
- 可用 `--settings PATH` 指定其他配置文件。

移除安装器加入的所有内容：

```bash
python scripts/install.py uninstall
```

### 不必等真实泄漏，先验证

```bash
python -m unittest discover -s tests -v
```

测试覆盖标准、扭曲、截断、纯文档、transcript 兜底、循环上限、上下文压缩、MCP 握手、退役 hook 静默、安装器迁移、hook 输出与状态丢失防护等场景。

直接测试 hook：

```bash
python - <<'PY'
import json, subprocess, sys
block = '<|DSML|tool_calls>\n<|DSML|invoke name="Bash">\n<|DSML|parameter name="command" string="true">ls</|DSML|parameter>\n</|DSML|invoke>\n</|DSML|tool_calls>'
proc = subprocess.run(
    [sys.executable, "scripts/dsml_stop_guard.py"],
    input=json.dumps({"session_id": "demo", "last_assistant_message": block}),
    text=True, capture_output=True,
)
print("exit:", proc.returncode)   # 2 代表“继续这个回合”
print(proc.stderr)
PY
```

## MCP 工具

以 `dsml-guard` stdio 服务器注册。五个工具都是只读的。

| 工具 | 参数 | 返回／用途 |
|---|---|---|
| `guard_check` | `text`、`ignore_code=true` | `leaked`、`state`、`markers`、`tags`、`calls` |
| `guard_recover` | `text` | 把完整区块解析成可重放的 `{tool, args}` 调用 |
| `guard_scrub` | `text` | 清理后的文本与移除的标记数量 |
| `guard_scan` | `days`、`limit` | 近期 Qoder／ZCode 日志的发现与严重度 |
| `guard_status` | — | 注册状态、`compact_after`，以及近期续写／压缩事件 |

MCP 是请求／响应模式，本身不能主动推送新回合。自动续写由 Stop hook 负责；工具用于诊断、还原与清理。

## 命令行工具

```bash
# 扫描近期日志（退出码 3 代表发现泄漏）
python scripts/scan_dsml.py --days 7

# 从完整的泄漏区块还原原本的调用
python scripts/repair_dsml.py repair --file leak.txt

# 从被污染的 transcript 清理标记（先写入 .dsml-bak）
python scripts/repair_dsml.py scrub --file poisoned.jsonl --in-place
```

| 状态 | 含义 | 动作 |
|---|---|---|
| `recoverable` | 已解析完整区块（退出 0） | 真的重放这些调用 |
| `truncated` | 只剩收尾标签（退出 3） | 从意图重新推导，不要猜 |
| `unknown` | 有标记但没有完整区块（退出 3） | 自行阅读片段判断 |
| `clean` | 没有标记（退出 4） | 无需处理 |

解析器支持 JSON 转义引号（`name=\"Bash\"`）、两种竖线宽度、单／双竖线、`invoke`／`tool`／`tool_invoke`，以及空白被扭曲的标签。

## 配置

安装后的条目（路径会是你的实际绝对路径）。Qoder：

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

ZCode 使用相同概念，位于 `hooks.events.Stop`（`type: "process"` 条目，含 `timeoutMs` 与 `statusMessage`）及 `mcp.servers.dsml-guard`。

Stop hook 的环境变量：

| 变量 | 默认 | 用途 |
|---|---|---|
| `DSML_GUARD_MAX_CONTINUATIONS` | `3` | 每个会话窗口最多自动续写次数 |
| `DSML_GUARD_COMPACT_AFTER` | `2` | 第几次泄漏触发上下文压缩；`0` 表示禁用 |
| `DSML_GUARD_STATE_DIR` | `~/.qoder/state/dsml-guard` | 尝试次数计数与恢复摘要文件 |
| `DSML_GUARD_LOG` | `~/.qoder/logs/dsml-guard.log` | 事件日志 |

状态会在 30 分钟后过期；干净的会清除计数。

## 安全性

- **文档豁免。** 只计算代码区块以外的标记，因此说明这个护栏不会误触发。
- **有上限。** 每个会话窗口最多三次续写、最多一次清空上下文，之后以系统消息结束。
- **清空上下文有界且不破坏数据。** 使用宿主文档记载的 Stop 决策（`decision: block` + `clearContext: true`）；已保存的 transcript 会保留，注入的摘要只含原始需求、近期工具名称与最后可见进度。
- **默认不改写。** Hook 只读取消息与 transcript，不会修改历史。清理是另一个明确命令，且会先备份。
- **MCP 只读。** 五个工具都不写文件、不执行命令。
- **不联网。** 全部在本机执行，只使用 Python 标准库。

## 兼容性与限制

- 在 Qoder 上构建与验证，使用官方文档记载的 `Stop` 契约（`last_assistant_message`、`stop_hook_active`、退出 `2` + stderr，以及完整 `decision: block` + `clearContext` 决策）。
- ZCode 由安装器通过其 `hooks.events` 配置格式支持；其 Stop hook 契约假设与 Qoder 相同，没有 `clearContext` 决策的宿主会退化为普通续写。
- 任何实现相同 Stop hook 契约的宿主都能使用这些脚本；用 `--settings` 指定配置文件路径。
- 护栏无法修复上游。它负责检测、续写、压缩、还原与清理。泄漏频繁时，优先改用原生结构化工具调用的端点。
- 被截断的区块（只剩收尾标签）无法重建；护栏会要求模型重新推导，而不是乱猜。

## 项目结构

```text
dsml-toolcall-guard/
├── SKILL.md                  # Agent Skill 入口（自动触发描述）
├── README.md                 # English
├── README.zh-TW.md           # 繁體中文
├── README.zh-CN.md           # 简体中文
├── LICENSE                   # AGPL-3.0
├── hooks/settings.example.json
├── scripts/
│   ├── dsml_stop_guard.py    # Stop hook：检测泄漏、续写、重复泄漏时压缩上下文
│   ├── guard_core.py         # 共用检测与续写／压缩文字
│   ├── inject_guard.py       # 已退役的提醒 hook：静默 no-op
│   ├── mcp_server.py         # MCP stdio 服务器（5 个工具）
│   ├── install.py            # 安装／移除／状态（Qoder + ZCode）
│   ├── scan_dsml.py          # 日志扫描
│   └── repair_dsml.py        # 还原／清理
└── tests/test_guard.py       # 20 个离线测试
```

## 关键词

DeepSeek DSML · DSML tool_calls · `|DSML|` 泄漏 · 工具调用泄漏 · 工具呼叫外洩 · 对话截断 · 對話截斷 · 回复停住 · Continue 没反应 · 自动续写 · 自動續寫 · 上下文压缩 · 上下文壓縮 · 继续对话 · 繼續對話 · Stop hook · Qoder hooks · Claude Code hooks · Codex hooks · MCP server · MCP stdio · Agent Skill · 代理技能 · AI agent 护栏 · 護欄 · 工具调用 · tool calling · OpenAI-compatible 中转 · sheapi · olithm · Python

## 开发

Python 3.9+，只用标准库，没有构建步骤。

```bash
python -m unittest discover -s tests -v
```

## 授权

AGPL-3.0，详见 [LICENSE](LICENSE)。

---

<p align="center">
  由 <a href="https://github.com/dirty1234dirty-dev">OLITHM</a> 制作 ·
  <a href="https://olithm.com/?utm_source=github&utm_medium=repo&utm_campaign=dsml-toolcall-guard">olithm.com</a>
</p>
