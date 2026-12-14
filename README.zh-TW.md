# DSML 工具呼叫護欄

<p align="center">
  <a href="https://github.com/dirty1234dirty-dev/dsml-toolcall-guard/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/dirty1234dirty-dev/dsml-toolcall-guard?style=flat-square"></a>
  <a href="LICENSE"><img alt="AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-3DA639?style=flat-square"></a>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="MCP stdio" src="https://img.shields.io/badge/MCP-stdio-8B5CF6?style=flat-square">
  <img alt="自動續寫" src="https://img.shields.io/badge/Stop%20hook-%E8%87%AA%E5%8B%95%E7%BA%8C%E5%AF%AB-F59E0B?style=flat-square">
  <img alt="Context compaction" src="https://img.shields.io/badge/context--compaction-0EA5E9?style=flat-square">
</p>

<p align="center"><a href="README.md">English</a> · <b>繁體中文</b> · <a href="README.zh-CN.md">简体中文</a></p>

**全球第一個已知能自動修復 DeepSeek 風格 DSML 工具呼叫外洩的方案。**
當模型把 DSML 工具呼叫標記當成文字印出，而不是真的呼叫工具時，回覆會以「沒有可見輸出、也沒有動作」結束。這個護欄會偵測外洩、拒絕結束回合，並把續寫指令送回 Agent——全自動完成。若外洩重複發生，它會清空被汙染的上下文、注入精簡的恢復摘要，讓任務繼續走下去。它也附上一組 MCP 工具，用來檢查、還原與清除標記。

> 就我們所知，這是第一個公開專案能在 `|DSML|` 外洩時自動偵測並恢復，而不是讓回合停在半途。若你知道更早的實作，歡迎開 issue，我們會補上連結。

> 它修的故障：回覆講到一半停住、按 Continue 沒反應、之後每個請求都重播被汙染的回合。自動續寫是強制層；上下文壓縮是打破迴圈的手段；MCP 工具是修復包。

## 偵測什麼

所有會到達客戶端的寫法，包含被扭曲與截斷的形式：

```
<|DSML|tool_calls>        </|DSML|tool_calls>        <||DSML||tool_calls>
<|DSML|invoke name="X">   </|DSML|invoke>            <|DSML|tool name="X">
<|DSML|parameter name=…>  </|DSML|parameter>         <|DSML|tool_invoke …>
<|DSML|Tool loop>         </|DSML|Tool>
<||DSML|| calls>          （中間有空格、標籤被截短）
```

兩種直線字元都接受：U+FF5C（全形）與 ASCII `|`。**只出現在圍欄區塊或行內程式碼**裡的標記會被視為文件說明，永遠不會攔截回合。

## 自動續寫怎麼運作

```
Agent 完成一段回覆
        │
        ▼
Stop hook 讀取 last_assistant_message
        │
        ├── 乾淨 ──────────────────────────────► 退出 0，正常結束
        │
        └── 程式碼區塊外有外洩
                │
                ├── 第 1 次：繼續任務，真的呼叫工具（保留上下文）
                ├── 第 2 次：清空上下文＋恢復摘要（壓縮）
                ├── 第 3 次：最後一次自動續寫
                └── 第 4 次：允許結束，顯示系統訊息（迴圈上限）
```

第一次外洩時，Hook 以退出碼 `2` 結束，並把指令寫到 stderr。Qoder 會拒絕這次停止，把該指令當成下一個回合執行。如果外洩區塊仍完整，指令會列出可還原的工具名稱；否則要求模型從原始需求重新推導動作。

外洩重複發生時，問題被視為歷史本身已中毒。Hook 改為把完整的 Stop 決策寫到 stdout 並以 `0` 結束：

```json
{
  "decision": "block",
  "reason": "…恢復摘要…",
  "hookSpecificOutput": { "hookEventName": "Stop", "clearContext": true }
}
```

Qoder 會為下一個回合清空對話上下文，並從 `reason` 繼續；已儲存的 transcript 仍保留。摘要把原始需求、近期工具活動、最後可見進度與可還原呼叫帶進新回合，因此任務不會重來。這就是暫時脫離 `|DSML|` 迴圈的方法：重播被汙染的歷史，正是讓外洩不斷重現的原因。

## 為什麼會迴圈，為什麼壓縮能解

DSML 外洩通常出現在工作階段的上下文／溫度狀態（俗稱 `tmp`）劣化之後：執行太久、transcript 已含壞回合，或中轉把原生工具呼叫序列化錯了。一個外洩區塊會教會之後的每個請求同樣的錯誤格式，因為 assistant 回合會被當成歷史重播。

- **第一次外洩：** 一般續寫就夠，任務只差把它做完。
- **重複外洩：** 問題在歷史，不在指令；清掉它才能把壞範例移出工作上下文。
- **Transcript 安全：** 清空不會刪除磁碟上的 transcript，不會遺失內容。
- **沒有每回合提醒：** 護欄不會把禁用標記的名稱注入每個提示。舊版曾這樣做，重複那些詞彙反而誘發它原本要防止的外洩；安裝器現在會移除找到的舊提醒 hook。

它不會修好上游模型或中轉，但提供一個自動、有上限的脫困方式，直到你能改用原生結構化工具呼叫的端點。

## 快速開始

```bash
git clone https://github.com/dirty1234dirty-dev/dsml-toolcall-guard.git
cd dsml-toolcall-guard

# 安裝 Stop hook 與 MCP 伺服器（Qoder）
python scripts/install.py install

# 確認註冊狀態
python scripts/install.py status
```

重新啟動 Qoder 或開新工作階段，讓 hook 與 MCP 伺服器載入。安裝器會：

- 預設寫入 `~/.qoder/settings.json`（使用者層級）；
- 也支援 ZCode（`--client zcode`，寫入 `~/.zcode/cli/config.json`，或 `--client all`）；
- 只安裝 Stop hook 與 MCP 伺服器，並移除任何舊的每回合提醒 hook；
- 保留既有設定，並先寫入帶時間戳的備份；
- 可重複執行（idempotent）；
- 使用目前的 Python 解譯器，不依賴 `PATH`；
- 可用 `--settings PATH` 指定其他設定檔。

移除安裝器加入的所有內容：

```bash
python scripts/install.py uninstall
```

### 不等真的外洩，先驗證

```bash
python -m unittest discover -s tests -v
```

測試涵蓋標準、扭曲、截斷、純文件、transcript 備援、迴圈上限、上下文壓縮、MCP 握手、退役 hook 靜默、安裝器遷移、hook 輸出與狀態遺失防護等情境。

直接測試 hook：

```bash
python - <<'PY'
import json, subprocess, sys
block = '<|DSML|tool_calls>\n<|DSML|invoke name="Bash">\n<|DSML|parameter name="command" string="true">ls</|DSML|parameter>\n</|DSML|invoke>\n</|DSML|tool_calls>'
proc = subprocess.run(
    [sys.executable, "scripts/dsml_stop_guard.py"],
    input=json.dumps({"session_id": "demo", "last_assistant_message": block}),
    text=True, capture_output=True,
)
print("exit:", proc.returncode)   # 2 代表「繼續這個回合」
print(proc.stderr)
PY
```

## MCP 工具

以 `dsml-guard` stdio 伺服器註冊。五個工具都是唯讀。

| 工具 | 參數 | 回傳／用途 |
|---|---|---|
| `guard_check` | `text`、`ignore_code=true` | `leaked`、`state`、`markers`、`tags`、`calls` |
| `guard_recover` | `text` | 把完整區塊解析成可重放的 `{tool, args}` 呼叫 |
| `guard_scrub` | `text` | 清除後的文字與移除的標記數量 |
| `guard_scan` | `days`、`limit` | 近期 Qoder／ZCode 日誌的發現與嚴重度 |
| `guard_status` | — | 註冊狀態、`compact_after`，以及近期續寫／壓縮事件 |

MCP 是請求／回應模式，本身不能主動推送新回合。自動續寫由 Stop hook 負責；工具用於診斷、還原與清理。

## 命令列工具

```bash
# 掃描近期日誌（退出碼 3 代表發現外洩）
python scripts/scan_dsml.py --days 7

# 從完整的外洩區塊還原原本的呼叫
python scripts/repair_dsml.py repair --file leak.txt

# 從被汙染的 transcript 清除標記（先寫入 .dsml-bak）
python scripts/repair_dsml.py scrub --file poisoned.jsonl --in-place
```

| 狀態 | 意義 | 動作 |
|---|---|---|
| `recoverable` | 已解析完整區塊（退出 0） | 真的重放這些呼叫 |
| `truncated` | 只剩收尾標籤（退出 3） | 從意圖重新推導，不要猜 |
| `unknown` | 有標記但沒有完整區塊（退出 3） | 自行閱讀片段判斷 |
| `clean` | 沒有標記（退出 4） | 無需處理 |

解析器支援 JSON 跳脫引號（`name=\"Bash\"`）、兩種直線寬度、單／雙直線、`invoke`／`tool`／`tool_invoke`，以及空白被扭曲的標籤。

## 設定

安裝後的項目（路徑會是你的實際絕對路徑）。Qoder：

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

ZCode 使用相同概念，位於 `hooks.events.Stop`（`type: "process"` 項目，含 `timeoutMs` 與 `statusMessage`）及 `mcp.servers.dsml-guard`。

Stop hook 的環境變數：

| 變數 | 預設 | 用途 |
|---|---|---|
| `DSML_GUARD_MAX_CONTINUATIONS` | `3` | 每個工作階段視窗最多自動續寫次數 |
| `DSML_GUARD_COMPACT_AFTER` | `2` | 第幾次外洩觸發上下文壓縮；`0` 代表停用 |
| `DSML_GUARD_STATE_DIR` | `~/.qoder/state/dsml-guard` | 嘗試次數計數與恢復摘要檔 |
| `DSML_GUARD_LOG` | `~/.qoder/logs/dsml-guard.log` | 事件日誌 |

狀態會在 30 分鐘後過期；乾淨的訊息會清除計數。

## 安全性

- **文件豁免。** 只計算程式碼區塊以外的標記，因此說明這個護欄不會誤觸發。
- **有上限。** 每個工作階段視窗最多三次續寫、最多一次清空上下文，之後以系統訊息結束。
- **清空上下文有界且不破壞資料。** 使用宿主文件記載的 Stop 決策（`decision: block` + `clearContext: true`）；已儲存的 transcript 會保留，注入的摘要只含原始需求、近期工具名稱與最後可見進度。
- **預設不改寫。** Hook 只讀取訊息與 transcript，不會修改歷史。清除是另一個明確命令，且會先備份。
- **MCP 唯讀。** 五個工具都不寫檔、不執行命令。
- **不連網。** 全部在本機執行，只使用 Python 標準庫。

## 相容性與限制

- 在 Qoder 上建置與驗證，使用官方文件記載的 `Stop` 契約（`last_assistant_message`、`stop_hook_active`、退出 `2` + stderr，以及完整 `decision: block` + `clearContext` 決策）。
- ZCode 由安裝器透過其 `hooks.events` 設定格式支援；其 Stop hook 契約假設與 Qoder 相同，沒有 `clearContext` 決策的宿主會退化為一般續寫。
- 任何實作相同 Stop hook 契約的宿主都能使用這些腳本；用 `--settings` 指定設定檔路徑。
- 護欄無法修復上游。它負責偵測、續寫、壓縮、還原與清理。外洩頻繁時，優先改用原生結構化工具呼叫的端點。
- 被截斷的區塊（只剩收尾標籤）無法重建；護欄會要求模型重新推導，而不是亂猜。

## 專案結構

```text
dsml-toolcall-guard/
├── SKILL.md                  # Agent Skill 入口（自動觸發描述）
├── README.md                 # English
├── README.zh-TW.md           # 繁體中文
├── README.zh-CN.md           # 简体中文
├── LICENSE                   # AGPL-3.0
├── hooks/settings.example.json
├── scripts/
│   ├── dsml_stop_guard.py    # Stop hook：偵測外洩、續寫、重複外洩時壓縮上下文
│   ├── guard_core.py         # 共用偵測與續寫／壓縮文字
│   ├── inject_guard.py       # 已退役的提醒 hook：靜默 no-op
│   ├── mcp_server.py         # MCP stdio 伺服器（5 個工具）
│   ├── install.py            # 安裝／移除／狀態（Qoder + ZCode）
│   ├── scan_dsml.py          # 日誌掃描
│   └── repair_dsml.py        # 還原／清除
└── tests/test_guard.py       # 20 個離線測試
```

## 關鍵字

DeepSeek DSML · DSML tool_calls · `|DSML|` 外洩 · 工具呼叫外洩 · 工具调用泄漏 · 對話截斷 · 对话截断 · 回覆停住 · Continue 沒反應 · 自動續寫 · 自动续写 · 上下文壓縮 · 上下文压缩 · 繼續對話 · 继续对话 · Stop hook · Qoder hooks · Claude Code hooks · Codex hooks · MCP server · MCP stdio · Agent Skill · 代理技能 · AI agent 護欄 · 护栏 · 工具呼叫 · tool calling · OpenAI-compatible 中轉 · sheapi · olithm · Python

## 開發

Python 3.9+，只用標準庫，沒有建置步驟。

```bash
python -m unittest discover -s tests -v
```

## 授權

AGPL-3.0，詳見 [LICENSE](LICENSE)。

---

<p align="center">
  由 <a href="https://github.com/dirty1234dirty-dev">OLITHM</a> 製作 ·
  <a href="https://olithm.com/?utm_source=github&utm_medium=repo&utm_campaign=dsml-toolcall-guard">olithm.com</a>
</p>
