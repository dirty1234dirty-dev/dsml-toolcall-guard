# DSML 工具调用护栏

<p align="center">
  <a href="https://github.com/dirty1234dirty-dev/dsml-toolcall-guard/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/dirty1234dirty-dev/dsml-toolcall-guard?style=flat-square"></a>
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-22C55E?style=flat-square"></a>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="MCP stdio" src="https://img.shields.io/badge/MCP-stdio-8B5CF6?style=flat-square">
  <img alt="自动续写" src="https://img.shields.io/badge/Stop%20hook-%E8%87%AA%E5%8A%A8%E7%BB%AD%E5%86%99-F59E0B?style=flat-square">
</p>

<p align="center"><a href="README.md">English</a> · <a href="README.zh-TW.md">繁體中文</a> · <b>简体中文</b></p>

**用一个 Stop hook，阻止 DeepSeek 风格的非法工具调用把回合截断。**
当模型把 DSML 工具调用标记当成文字输出，而不是真的调用工具时，回复会以“没有可见输出、也没有动作”结束。这个护栏会检测泄漏、拒绝结束回合，并把续写指令送回 Agent——全自动完成。它还附带一组 MCP 工具，用于检查、还原与清除标记。

> 它修复的故障：回复说到一半停住、按 Continue 没反应、之后每个请求都重播被污染的回合。自动续写是强制层；MCP 工具是修复包。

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
                ├── 第 1 次：“继续任务，真的调用工具”
                ├── 第 2 次：“停止走文字模拟路径，完成任务”
                ├── 第 3 次：“最后一次自动续写”
                └── 第 4 次：允许结束，显示系统消息（循环上限）
```

Hook 以退出码 `2` 结束，并把指令写到 stderr。Qoder 会拒绝这次停止，把该指令当成下一个回合执行。如果泄漏区块仍然完整，指令会列出可还原的工具名称；否则要求模型从原始需求重新推导动作。上限可避免上游持续泄漏时形成死循环。

## 快速开始

```bash
git clone https://github.com/dirty1234dirty-dev/dsml-toolcall-guard.git
cd dsml-toolcall-guard

# 安装 Stop hook、每回合提醒与 MCP 服务器
python scripts/install.py install

# 确认注册状态
python scripts/install.py status
```

重启 Qoder 或打开新会话，让 hook 与 MCP 服务器加载。安装器会：

- 默认写入 `~/.qoder/settings.json`（用户级）；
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

测试覆盖标准、扭曲、截断、纯文档、transcript 兜底、循环上限、MCP 握手与 hook 输出等场景。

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
| `guard_status` | — | Stop hook 与 MCP 服务器是否已注册，以及近期事件 |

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

安装后的条目（路径会是你的实际绝对路径）：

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

Stop hook 的环境变量：

| 变量 | 默认 | 用途 |
|---|---|---|
| `DSML_GUARD_MAX_CONTINUATIONS` | `3` | 每个会话窗口最多自动续写次数 |
| `DSML_GUARD_STATE_DIR` | `~/.qoder/state/dsml-guard` | 尝试次数计数文件 |
| `DSML_GUARD_LOG` | `~/.qoder/logs/dsml-guard.log` | 事件日志 |

状态会在 30 分钟后过期；干净的会清除计数。

## 安全性

- **文档豁免。** 只计算代码区块以外的标记，因此说明这个护栏不会误触发。
- **有上限。** 每个会话窗口最多三次续写，之后以系统消息结束。
- **默认不改写。** Hook 只读取消息与 transcript，不会修改历史。清理是另一个明确命令，且会先备份。
- **MCP 只读。** 五个工具都不写文件、不执行命令。
- **不联网。** 全部在本机执行，只使用 Python 标准库。

## 兼容性与限制

- 在 Qoder Desktop 上构建与验证，使用官方文档记载的 `Stop` 契约（`last_assistant_message`、`stop_hook_active`、退出 `2` + stderr）。
- 任何实现相同 Stop hook 契约的宿主都能使用这些脚本；用 `--settings` 指定配置文件路径。
- 护栏无法修复上游。它负责检测、续写、还原与清理。泄漏频繁时，优先改用原生结构化工具调用的端点。
- 被截断的区块（只剩收尾标签）无法重建；护栏会要求模型重新推导，而不是乱猜。

## 项目结构

```text
dsml-toolcall-guard/
├── SKILL.md                  # Agent Skill 入口（自动触发描述）
├── README.md                 # English
├── README.zh-TW.md           # 繁體中文
├── README.zh-CN.md           # 简体中文
├── LICENSE                   # MIT
├── hooks/settings.example.json
├── scripts/
│   ├── dsml_stop_guard.py    # Stop hook：检测泄漏、阻止结束、续写
│   ├── guard_core.py         # 共用检测与续写文字
│   ├── inject_guard.py       # UserPromptSubmit 提醒
│   ├── mcp_server.py         # MCP stdio 服务器（5 个工具）
│   ├── install.py            # 安装／移除／状态
│   ├── scan_dsml.py          # 日志扫描
│   └── repair_dsml.py        # 还原／清理
└── tests/test_guard.py       # 13 个离线测试
```

## 开发

Python 3.9+，只用标准库，没有构建步骤。

```bash
python -m unittest discover -s tests -v
```

## 授权

MIT，详见 [LICENSE](LICENSE)。

---

<p align="center">
  由 <a href="https://github.com/dirty1234dirty-dev">OLITHM</a> 制作 ·
  <a href="https://olithm.com/?utm_source=github&utm_medium=repo&utm_campaign=dsml-toolcall-guard">olithm.com</a>
</p>
