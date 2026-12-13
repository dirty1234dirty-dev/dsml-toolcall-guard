#!/usr/bin/env python3
"""Offline tests for the DSML guard. Run: python -m unittest discover -s tests"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import guard_core  # noqa: E402
import repair_dsml  # noqa: E402

BAR = "|"
OPEN = f"<{BAR}DSML{BAR}tool_calls>"
OPEN_INVOKE = f'<{BAR}DSML{BAR}invoke name="Bash">'
PARAM = f'<{BAR}DSML{BAR}parameter name="command" string="true">ls -la</{BAR}DSML{BAR}parameter>'
CLOSE_INVOKE = f"</{BAR}DSML{BAR}invoke>"
CLOSE = f"</{BAR}DSML{BAR}tool_calls>"
FULL_BLOCK = "\n".join([OPEN, OPEN_INVOKE, PARAM, CLOSE_INVOKE, CLOSE])


class InspectTests(unittest.TestCase):
    def test_canonical_leak_is_detected_and_recovered(self):
        result = guard_core.inspect(f"Running the command.\n{FULL_BLOCK}")
        self.assertTrue(result["leaked"])
        self.assertEqual(result["state"], "recoverable")
        self.assertEqual(result["calls"][0]["tool"], "Bash")
        self.assertEqual(result["calls"][0]["args"]["command"], "ls -la")

    def test_code_fence_is_documentation(self):
        text = f"Never emit this:\n```\n{FULL_BLOCK}\n```\n"
        result = guard_core.inspect(text)
        self.assertFalse(result["leaked"])
        self.assertTrue(result["leaked_in_code"])

    def test_inline_code_is_documentation(self):
        result = guard_core.inspect(f"Never write `{OPEN}` as text.")
        self.assertFalse(result["leaked"])
        self.assertTrue(result["leaked_in_code"])

    def test_truncated_tail_is_detected(self):
        text = f"Working on it.\n{CLOSE_INVOKE}\n{CLOSE}"
        result = guard_core.inspect(text)
        self.assertTrue(result["leaked"])
        self.assertEqual(result["state"], "truncated")

    def test_plain_prose_is_clean(self):
        result = guard_core.inspect("The DSML marker should never appear as text.")
        self.assertFalse(result["leaked"])
        self.assertEqual(result["markers"], 0)

    def test_scrub_removes_markup(self):
        cleaned, removed = repair_dsml.scrub_text(FULL_BLOCK)
        self.assertEqual(removed, 6)
        self.assertNotIn("DSML", cleaned)


class StopHookTests(unittest.TestCase):
    def run_hook(self, payload: dict, state_dir: str, limit: str = "3", compact: str = "0"):
        env = dict(os.environ)
        env["DSML_GUARD_STATE_DIR"] = state_dir
        env["DSML_GUARD_LOG"] = str(Path(state_dir) / "guard.log")
        env["DSML_GUARD_MAX_CONTINUATIONS"] = limit
        env["DSML_GUARD_COMPACT_AFTER"] = compact
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "dsml_stop_guard.py")],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
            timeout=20,
        )

    def test_leak_blocks_stop_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self.run_hook(
                {"session_id": "s1", "last_assistant_message": FULL_BLOCK}, tmp
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Continue the same task", proc.stderr)
            self.assertNotIn(f"<{BAR}", proc.stderr)

    def test_clean_message_allows_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self.run_hook(
                {"session_id": "s2", "last_assistant_message": "All done."}, tmp
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stderr, "")

    def test_documentation_does_not_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            message = f"Example:\n```\n{FULL_BLOCK}\n```\n"
            proc = self.run_hook({"session_id": "s3", "last_assistant_message": message}, tmp)
            self.assertEqual(proc.returncode, 0)

    def test_transcript_fallback_when_message_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "session.jsonl"
            record = {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": f"Working.\n{FULL_BLOCK}"}],
                },
            }
            transcript.write_text(json.dumps(record) + "\n", encoding="utf-8")
            proc = self.run_hook(
                {"session_id": "s5", "last_assistant_message": "", "transcript_path": str(transcript)},
                tmp,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Continue the same task", proc.stderr)

    def test_cap_stops_the_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = {"session_id": "s4", "last_assistant_message": FULL_BLOCK}
            codes = [self.run_hook(payload, tmp, "2").returncode for _ in range(3)]
            self.assertEqual(codes, [2, 2, 0])
            last = self.run_hook(payload, tmp, "2")
            self.assertEqual(last.returncode, 0)
            self.assertIn("systemMessage", last.stdout)

    def test_repeat_leak_clears_context_with_recovery_brief(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "session.jsonl"
            records = [
                {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "Build the release poster for Douyin."}],
                    },
                },
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "name": "Read", "input": {"file_path": "poster.md"}},
                            {"type": "text", "text": f"Working.\n{FULL_BLOCK}"},
                        ],
                    },
                },
            ]
            transcript.write_text(
                "\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8"
            )
            payload = {
                "session_id": "s6",
                "last_assistant_message": FULL_BLOCK,
                "transcript_path": str(transcript),
                "cwd": "C:\\work",
            }
            first = self.run_hook(payload, tmp, "3", "2")
            self.assertEqual(first.returncode, 2)

            second = self.run_hook(payload, tmp, "3", "2")
            self.assertEqual(second.returncode, 0)
            self.assertEqual(second.stderr, "")
            output = json.loads(second.stdout)
            self.assertEqual(output["decision"], "block")
            self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "Stop")
            self.assertTrue(output["hookSpecificOutput"]["clearContext"])
            self.assertIn("Build the release poster", output["reason"])
            self.assertIn("Read(file_path=poster.md)", output["reason"])
            self.assertNotIn(f"<{BAR}", output["reason"])
            self.assertTrue((Path(tmp) / "stop-s6.brief.txt").exists())

    def test_compaction_can_be_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = {"session_id": "s7", "last_assistant_message": FULL_BLOCK}
            codes = [self.run_hook(payload, tmp, "3", "0").returncode for _ in range(2)]
            self.assertEqual(codes, [2, 2])

    def test_unpersisted_state_stops_instead_of_looping(self):
        with tempfile.TemporaryDirectory() as tmp:
            payload = {
                "session_id": "s8",
                "last_assistant_message": FULL_BLOCK,
                "stop_hook_active": True,
            }
            proc = self.run_hook(payload, tmp, "3", "2")
            self.assertEqual(proc.returncode, 0)
            self.assertIn("state could not be persisted", proc.stdout)


class McpTests(unittest.TestCase):
    def test_initialize_list_and_call(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "guard_check", "arguments": {"text": FULL_BLOCK}},
            },
        ]
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "mcp_server.py")],
            input="\n".join(json.dumps(item) for item in requests) + "\n",
            text=True,
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0)
        replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        by_id = {reply.get("id"): reply for reply in replies}
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "dsml-guard")
        names = {tool["name"] for tool in by_id[2]["result"]["tools"]}
        self.assertIn("guard_check", names)
        text = by_id[3]["result"]["content"][0]["text"]
        self.assertIn('"leaked": true', text)


class InjectHookTests(unittest.TestCase):
    def test_wrapped_hook_specific_output(self):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "inject_guard.py")],
            input="{}",
            text=True,
            capture_output=True,
            timeout=20,
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("additionalContext", payload["hookSpecificOutput"])


if __name__ == "__main__":
    unittest.main()
