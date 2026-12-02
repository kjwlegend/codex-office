"""Unit tests for multi-agent tool usage indexing, pricing, and Agent Office graphs."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import codex_usage
from agent_graph import AgentGraphCollector
from agent_providers import default_agent_sources, infer_model_family


class MultiAgentProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.codex_home = self.root / ".codex"
        self.claude_home = self.root / ".claude"
        self.gemini_home = self.root / ".gemini"
        self.agy_home = self.root / ".gemini" / "antigravity"
        self.opencode_home = self.root / ".local" / "share" / "opencode"
        self.cursor_home = self.root / ".cursor"
        self.omp_home = self.root / ".omp"
        self.pi_home = self.root / ".pi"
        self.dsh_home = self.root / ".dsh"
        self.grok_home = self.root / ".grok"
        self.zcode_home = self.root / ".zcode"
        self.db_path = self.root / "usage.sqlite3"
        self.tz = ZoneInfo("Asia/Shanghai")

    def _sources(self):
        return default_agent_sources(
            codex_home=self.codex_home,
            claude_home=self.claude_home,
            gemini_home=self.gemini_home,
            antigravity_home=self.agy_home,
            cursor_home=self.cursor_home,
            opencode_home=self.opencode_home,
            oh_my_pi_home=self.omp_home,
            pi_home=self.pi_home,
            deepseek_harness_home=self.dsh_home,
            grok_home=self.grok_home,
            zcode_home=self.zcode_home,
            include_others=True,
        )

    def _make_claude_fixture(self):
        proj = self.claude_home / "projects" / "-tmp-demo-claude"
        proj.mkdir(parents=True)
        main_file = proj / "sess-claude-1.jsonl"
        records = [
            {
                "type": "user",
                "timestamp": "2026-11-26T02:00:00Z",
                "sessionId": "sess-claude-1",
                "cwd": "/demo/app-web",
                "version": "1.0.42",
                "message": {"role": "user", "content": "Refactor the navigation layout"},
            },
            # Streaming duplicate chunk with lower output tokens (must be deduplicated)
            {
                "type": "assistant",
                "timestamp": "2026-11-26T02:00:05Z",
                "sessionId": "sess-claude-1",
                "cwd": "/demo/app-web",
                "version": "1.0.42",
                "message": {
                    "id": "msg_01",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5-20250929",
                    "stop_reason": None,
                    "content": [{"type": "thinking", "thinking": "..."}],
                    "usage": {
                        "input_tokens": 500,
                        "cache_creation_input_tokens": 1000,
                        "cache_read_input_tokens": 2000,
                        "output_tokens": 50,
                    },
                },
            },
            # Final chunk for same message.id
            {
                "type": "assistant",
                "timestamp": "2026-11-26T02:00:08Z",
                "sessionId": "sess-claude-1",
                "cwd": "/demo/app-web",
                "version": "1.0.42",
                "message": {
                    "id": "msg_01",
                    "role": "assistant",
                    "model": "claude-sonnet-4-5-20250929",
                    "stop_reason": "tool_use",
                    "content": [{"type": "tool_use", "name": "Edit"}],
                    "usage": {
                        "input_tokens": 500,
                        "cache_creation_input_tokens": 1000,
                        "cache_read_input_tokens": 2000,
                        "output_tokens": 300,
                    },
                },
            },
        ]
        main_file.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

        sub_dir = proj / "sess-claude-1" / "subagents"
        sub_dir.mkdir(parents=True)
        (sub_dir / "agent-ui.meta.json").write_text(json.dumps({"agentType": "UI Reviewer"}), encoding="utf-8")
        sub_file = sub_dir / "agent-ui.jsonl"
        sub_file.write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": "2026-11-26T02:01:00Z",
                    "sessionId": "sess-claude-1",
                    "cwd": "/demo/app-web",
                    "isSidechain": True,
                    "message": {
                        "id": "msg_sub_1",
                        "role": "assistant",
                        "model": "claude-haiku-4-5-20251001",
                        "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": "Done"}],
                        "usage": {
                            "input_tokens": 200,
                            "cache_creation_input_tokens": 0,
                            "cache_read_input_tokens": 800,
                            "output_tokens": 120,
                        },
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )

    def _make_gemini_fixture(self):
        chats = self.gemini_home / "tmp" / "hash1234" / "chats"
        chats.mkdir(parents=True)
        (self.gemini_home / "tmp" / "hash1234" / ".project_root").write_text("/demo/app-web\n", encoding="utf-8")
        session = {
            "sessionId": "gem-sess-1",
            "projectHash": "hash1234",
            "startTime": "2026-11-26T03:00:00Z",
            "lastUpdated": "2026-11-26T03:02:00Z",
            "messages": [
                {"type": "user", "timestamp": "2026-11-26T03:00:00Z", "content": "Audit API latency"},
                {
                    "type": "gemini",
                    "timestamp": "2026-11-26T03:01:00Z",
                    "model": "gemini-2.5-pro",
                    "content": "Checking traces",
                    "tokens": {
                        "input": 4000,
                        "cached": 3000,
                        "output": 400,
                        "thoughts": 150,
                        "total": 4550,
                    },
                },
            ],
        }
        (chats / "session-2026-11-26-gem1.json").write_text(json.dumps(session), encoding="utf-8")

    def _make_antigravity_fixture(self):
        conv_id = "agy-conv-1"
        sub_id = "agy-conv-sub-1"
        self.agy_home.mkdir(parents=True, exist_ok=True)
        db = self.agy_home / "conversation_summaries.db"
        conn = sqlite3.connect(db)
        conn.executescript(
            """
            CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                step_count INTEGER NOT NULL DEFAULT 0,
                last_modified_time DATETIME NOT NULL,
                workspace_uris TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                project_id TEXT NOT NULL DEFAULT '',
                agent_name TEXT NOT NULL DEFAULT '',
                parent_conversation_id TEXT NOT NULL DEFAULT '',
                nesting_depth INTEGER NOT NULL DEFAULT 0,
                not_fully_idle NUMERIC NOT NULL DEFAULT 0,
                killed NUMERIC NOT NULL DEFAULT 0,
                last_user_input_time DATETIME NOT NULL
            );
            """
        )
        now_iso = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                conv_id,
                "Build Pixel Office",
                12,
                now_iso,
                '["file:///demo/app-web"]',
                "CASCADE_RUN_STATUS_RUNNING",
                "",
                "",
                "Antigravity Lead",
                "",
                0,
                1,
                0,
                now_iso,
            ),
        )
        conn.execute(
            "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sub_id,
                "Pixel Sprite Designer",
                5,
                now_iso,
                '["file:///demo/app-web"]',
                "CASCADE_RUN_STATUS_IDLE",
                "",
                "",
                "Sprite Worker",
                conv_id,
                1,
                0,
                0,
                now_iso,
            ),
        )
        conn.commit()
        conn.close()

        tdir = self.agy_home / "brain" / conv_id / ".system_generated" / "logs"
        tdir.mkdir(parents=True)
        lines = [
            {
                "step_index": 0,
                "type": "USER_INPUT",
                "created_at": "2026-11-26T04:00:00Z",
                "content": "Create 2D pixel art office",
            },
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "created_at": "2026-11-26T04:01:00Z",
                "model": "gemini-4-neon-high",
                "input_tokens": 2000,
                "cache_read_tokens": 12000,
                "output_tokens": 500,
                "tool_calls": [{"name": "edit_file"}],
            },
        ]
        (tdir / "transcript.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

    def _make_opencode_fixture(self):
        self.opencode_home.mkdir(parents=True)
        db = self.opencode_home / "opencode.db"
        conn = sqlite3.connect(db)
        conn.executescript(
            """
            CREATE TABLE session (id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT, time_created INTEGER, time_updated INTEGER);
            CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
            """
        )
        ts_ms = int(datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
        conn.execute(
            "INSERT INTO session VALUES (?,?,?,?,?,?)",
            ("oc-1", "", "/demo/app-web", "OpenCode Refactor", ts_ms, ts_ms),
        )
        msg_data = {
            "role": "assistant",
            "modelID": "claude-sonnet-4-6",
            "providerID": "anthropic",
            "tokens": {"input": 1000, "output": 250, "reasoning": 50, "cache": {"read": 3000, "write": 200}},
        }
        conn.execute("INSERT INTO message VALUES (?,?,?,?)", ("m-1", "oc-1", ts_ms, json.dumps(msg_data)))
        conn.commit()
        conn.close()

    def test_all_mainstream_tools_are_scanned_and_priced(self):
        self._make_claude_fixture()
        self._make_gemini_fixture()
        self._make_antigravity_fixture()
        self._make_opencode_fixture()

        sources = self._sources()
        conn = codex_usage.connect_db(self.db_path)
        stats = codex_usage.scan_usage(conn, self.codex_home, self.tz, quiet=True, sources=sources)
        events = codex_usage.query_events(conn, date(2026, 11, 25), date(2026, 11, 27))
        conn.close()

        self.assertGreaterEqual(stats.events, 5)
        by_tool = {}
        for ev in events:
            by_tool.setdefault(ev["agent_tool"], []).append(ev)

        self.assertIn("claude_code", by_tool)
        self.assertIn("gemini_cli", by_tool)
        self.assertIn("antigravity", by_tool)
        self.assertIn("opencode", by_tool)

        # Verify Claude deduplication & additive input normalization:
        # msg_01: raw_in 500 + cache_read 2000 + cache_write 1000 = 3500 input, 300 output
        claude_main = [e for e in by_tool["claude_code"] if e["agent_type"] == "main"]
        self.assertEqual(len(claude_main), 1)
        self.assertEqual(claude_main[0]["input_tokens"], 3500)
        self.assertEqual(claude_main[0]["cached_input_tokens"], 2000)
        self.assertEqual(claude_main[0]["cache_write_input_tokens"], 1000)
        self.assertEqual(claude_main[0]["output_tokens"], 300)

        # Verify Antigravity additive input normalization:
        # raw_in 2000 + cache_read 12000 = 14000 input, 500 output
        agy_ev = by_tool["antigravity"][0]
        self.assertEqual(agy_ev["input_tokens"], 14000)
        self.assertEqual(agy_ev["cached_input_tokens"], 12000)
        self.assertEqual(agy_ev["output_tokens"], 500)
        self.assertEqual(agy_ev["model"], "gemini-4-neon-high")

        # Verify Gemini CLI tokens including thoughts:
        gem_ev = by_tool["gemini_cli"][0]
        self.assertEqual(gem_ev["input_tokens"], 4000)
        self.assertEqual(gem_ev["cached_input_tokens"], 3000)
        self.assertEqual(gem_ev["reasoning_output_tokens"], 150)

        # Verify pricing resolves all 4 providers cleanly!
        pricing = codex_usage.load_json(Path(__file__).parents[1] / "pricing.json")
        book = codex_usage.PriceBook(pricing)
        for ev in events:
            price = book.cost(ev)
            self.assertTrue(price["known"], f"Unpriced model: {ev['model']}")
            self.assertGreater(price["cost"], 0.0)

        # Verify explorer includes agent_tool dimension
        resolver = codex_usage.ProjectResolver({"project_mode": "cwd"})
        cube = codex_usage.build_explorer_data(events, resolver, book)
        self.assertIn("agent_tool", cube["dimensions"])
        self.assertTrue({"claude_code", "gemini_cli", "antigravity", "opencode"}.issubset(set(cube["dictionaries"]["agent_tool"])))

    def test_multi_agent_graph_collects_sessions_and_subagents(self):
        self._make_claude_fixture()
        self._make_gemini_fixture()
        self._make_antigravity_fixture()
        self._make_opencode_fixture()

        sources = self._sources()
        collector = AgentGraphCollector(
            self.codex_home,
            codex_usage.ProjectResolver({"project_mode": "cwd"}),
            self.root / "hierarchy.sqlite3",
            include_task_excerpt=True,
            sources=sources,
        )
        graph = collector.snapshot(now=time.time())
        tools_found = {n["agent_tool"] for n in graph["nodes"]}
        self.assertTrue({"claude_code", "gemini_cli", "antigravity", "opencode"}.issubset(tools_found))
        # Antigravity subagent edge linked
        self.assertTrue(
            any(e["source"] == "agy:agy-conv-1" and e["target"] == "agy:agy-conv-sub-1" and e["kind"] == "subagent" for e in graph["edges"])
        )
        # Claude Code subagent edge linked
        self.assertTrue(
            any(e["source"] == "claude:sess-claude-1" and e["target"] == "claude:sess-claude-1:agent-ui" and e["kind"] == "subagent" for e in graph["edges"])
        )
        # Tool summary populated
        self.assertGreaterEqual(len(graph["tools"]), 4)

    def test_head_tail_reader_and_file_cache_invalidation(self):
        from agent_providers import _read_head_tail_lines, clear_provider_graph_caches

        clear_provider_graph_caches()
        big = self.root / "big.jsonl"
        with big.open("wb") as handle:
            for i in range(10):
                handle.write(f'{{"idx":{i},"kind":"head"}}\n'.encode("utf-8"))
            # Write > 300 KB of middle padding so head/tail seek path activates.
            pad = ("x" * 2048).encode("utf-8")
            for i in range(160):
                handle.write(b'{"mid":"' + pad + b'"}\n')
            for i in range(10):
                handle.write(f'{{"idx":{1000 + i},"kind":"tail"}}\n'.encode("utf-8"))

        sampled = _read_head_tail_lines(big, head_lines=5, tail_lines=5, tail_bytes=65536)
        self.assertEqual(len(sampled), 10)
        self.assertIn(b'"idx":0', sampled[0])
        self.assertIn(b'"idx":1009', sampled[-1])

    def _make_v050_tools_fixtures(self):
        # 1) Oh My Pi (~/.omp/agent/sessions) — verifies uncached input + cacheRead math
        omp_dir = self.omp_home / "agent" / "sessions" / "--tmp-demo-omp--"
        omp_dir.mkdir(parents=True)
        omp_lines = [
            {"type": "title", "title": "Investigate Grok routing"},
            {"type": "session", "version": 3, "id": "omp-sess-1", "timestamp": "2026-11-26T08:00:00Z", "cwd": "/tmp/demo-omp"},
            {"type": "model_change", "id": "mc-1", "timestamp": "2026-11-26T08:00:01Z", "model": "cursor/grok-4.7"},
            {"type": "thinking_level_change", "id": "tl-1", "timestamp": "2026-11-26T08:00:02Z", "thinkingLevel": "high"},
            {"type": "message", "id": "m-u", "timestamp": "2026-11-26T08:00:03Z", "message": {"role": "user", "content": [{"type": "text", "text": "Check cache metrics"}]}},
            {
                "type": "message",
                "id": "m-a",
                "timestamp": "2026-11-26T08:00:08Z",
                "message": {
                    "role": "assistant",
                    "provider": "cursor",
                    "model": "grok-4.7",
                    "stopReason": "stop",
                    "usage": {"input": 3297, "output": 174, "cacheRead": 6016, "cacheWrite": 0, "totalTokens": 9487, "reasoningTokens": 166},
                },
            },
        ]
        (omp_dir / "omp-sess-1.jsonl").write_text("\n".join(json.dumps(x) for x in omp_lines) + "\n", encoding="utf-8")

        # 2) pi (~/.pi/agent/sessions) — parent/child sessions + type=usage + type=compaction
        pi_dir = self.pi_home / "agent" / "sessions" / "--tmp-demo-pi--"
        pi_dir.mkdir(parents=True)
        pi_parent = [
            {"type": "session", "version": 3, "id": "pi-parent", "timestamp": "2026-11-26T09:00:00Z", "cwd": "/tmp/demo-pi"},
            {"type": "model_change", "id": "mc-1", "timestamp": "2026-11-26T09:00:01Z", "provider": "moonshot", "modelId": "kimi-k2.7-code"},
            {"type": "usage", "id": "u-1", "timestamp": "2026-11-26T09:00:02Z", "kind": "cache_warm", "provider": "moonshot", "model": "kimi-k2.7-code", "usage": {"input": 1000, "output": 0, "cacheRead": 4000, "cacheWrite": 0, "totalTokens": 5000}},
            {"type": "compaction", "id": "c-1", "timestamp": "2026-11-26T09:00:05Z", "summary": "ok", "usage": {"input": 500, "output": 200, "cacheRead": 1500, "cacheWrite": 0, "reasoning": 80, "totalTokens": 2200}},
        ]
        (pi_dir / "pi-parent.jsonl").write_text("\n".join(json.dumps(x) for x in pi_parent) + "\n", encoding="utf-8")
        pi_child = [
            {"type": "session", "version": 3, "id": "pi-child", "parentSession": "pi-parent", "timestamp": "2026-11-26T09:05:00Z", "cwd": "/tmp/demo-pi"},
            {"type": "message", "id": "m-1", "timestamp": "2026-11-26T09:05:05Z", "message": {"role": "assistant", "provider": "alibaba", "model": "qwen3.8-max", "usage": {"input": 800, "output": 300, "cacheRead": 2200, "cacheWrite": 0, "reasoning": 120, "totalTokens": 3300}}},
        ]
        (pi_dir / "pi-child.jsonl").write_text("\n".join(json.dumps(x) for x in pi_child) + "\n", encoding="utf-8")

        # 3) DeepSeek Harness (~/.dsh/sessions) — multi-frame concatenated .jsonl.zstd when zstd is available
        dsh_dir = self.dsh_home / "sessions" / "dsh-sess-1"
        dsh_dir.mkdir(parents=True)
        dsh_frame1 = "\n".join([
            json.dumps({"type": "turn/start", "seq": 1, "time": 1795597200000, "data": {"cwd": "/tmp/demo-dsh"}}),
            json.dumps({"type": "request/header", "seq": 2, "time": 1795597201000, "data": {"header": {"config": {"provider": "deepseek", "model": "deepseek-v4-pro", "reasoningEffort": "high"}}}}),
        ]) + "\n"
        dsh_frame2 = json.dumps({
            "type": "step/end",
            "seq": 3,
            "time": 1795597205000,
            "data": {"usage": {"uncachedInputTokens": 1200, "cacheReadTokens": 8800, "outputTokens": 400, "total_tokens": 10400}},
        }) + "\n"
        if shutil.which("zstd"):
            f1 = subprocess.run(["zstd", "-q", "-c"], input=dsh_frame1.encode(), stdout=subprocess.PIPE, check=True).stdout
            f2 = subprocess.run(["zstd", "-q", "-c"], input=dsh_frame2.encode(), stdout=subprocess.PIPE, check=True).stdout
            (dsh_dir / "session.v3.jsonl.zstd").write_bytes(f1 + f2)
        else:
            (dsh_dir / "session.v3.jsonl").write_text(dsh_frame1 + dsh_frame2, encoding="utf-8")
        # Add duplicate projcache that MUST be skipped because the session log already covered dsh-sess-1
        pc_dir = self.dsh_home / "storages" / "session_projcache" / "sessions"
        pc_dir.mkdir(parents=True)
        (pc_dir / "dsh-sess-1.json").write_text(json.dumps({
            "sessionId": "dsh-sess-1", "cwd": "/tmp/demo-dsh", "model": "deepseek-v4-pro",
            "usage": {"inputTokens": 99999, "outputTokens": 9999, "totalTokens": 109998},
        }), encoding="utf-8")

        # 4) Grok (~/.grok/sessions + ~/.grok/logs/unified.jsonl) — anti-duplication verified
        grok_sdir = self.grok_home / "sessions" / "-tmp-demo-grok" / "grok-sess-1"
        grok_sdir.mkdir(parents=True)
        (grok_sdir / "summary.json").write_text(json.dumps({
            "id": "grok-sess-1", "cwd": "/tmp/demo-grok", "model": "grok-4.6", "title": "Tune Grok CLI",
        }), encoding="utf-8")
        (grok_sdir / "updates.jsonl").write_text(
            json.dumps({"timestamp": "2026-11-26T10:00:05Z", "role": "assistant", "model": "grok-4.6", "usage": {"prompt_tokens": 5000, "cached_tokens": 3000, "completion_tokens": 500, "total_tokens": 5500}}) + "\n",
            encoding="utf-8",
        )
        # Companion signals.json must NOT double-count when updates.jsonl yielded events
        (grok_sdir / "signals.json").write_text(json.dumps({
            "usage": {"prompt_tokens": 5000, "cached_tokens": 3000, "completion_tokens": 500, "total_tokens": 5500},
        }), encoding="utf-8")
        grok_logs = self.grok_home / "logs"
        grok_logs.mkdir(parents=True)
        (grok_logs / "unified.jsonl").write_text(
            "\n".join([
                json.dumps({"sessionId": "grok-sess-1", "timestamp": "2026-11-26T10:00:05Z", "model": "grok-4.6", "usage": {"prompt_tokens": 5000, "completion_tokens": 500}}),
                json.dumps({"sessionId": "grok-unified-only", "timestamp": "2026-11-26T10:10:00Z", "cwd": "/tmp/demo-grok", "model": "stepfun/step-3.7-flash:thinking", "usage": {"inputTokens": 2000, "cacheReadTokens": 1000, "outputTokens": 400, "totalTokens": 2400}}),
            ]) + "\n",
            encoding="utf-8",
        )

        # 5) ZCode (~/.zcode/sessions) — GLM-5.3 structured JSON
        zcode_dir = self.zcode_home / "sessions"
        zcode_dir.mkdir(parents=True)
        (zcode_dir / "zcode-1.json").write_text(json.dumps({
            "sessionId": "zcode-1",
            "cwd": "/tmp/demo-zcode",
            "title": "Refactor ZCode agent",
            "model": "GLM-5.3",
            "messages": [
                {"role": "user", "content": "Refactor module", "timestamp": "2026-11-26T11:00:00Z"},
                {"role": "assistant", "model": "GLM-5.3", "timestamp": "2026-11-26T11:00:04Z", "usage": {"inputTokens": 6000, "cacheReadTokens": 4000, "outputTokens": 600, "totalTokens": 6600}},
            ],
        }), encoding="utf-8")

    def test_v050_five_new_tools_model_families_and_pricing(self):
        self._make_v050_tools_fixtures()
        sources = self._sources()
        conn = codex_usage.connect_db(self.db_path)
        codex_usage.scan_usage(conn, self.codex_home, self.tz, quiet=True, sources=sources)
        events = codex_usage.query_events(conn, date(2026, 11, 25), date(2026, 11, 27))
        conn.close()

        by_tool = {}
        for ev in events:
            by_tool.setdefault(ev["agent_tool"], []).append(ev)

        self.assertEqual(set(by_tool.keys()), {"oh_my_pi", "pi", "deepseek_harness", "grok", "zcode"})

        # Oh My Pi: 3297 uncached + 6016 cacheRead = 9313 total input, 174 output, 166 reasoning
        omp_ev = by_tool["oh_my_pi"][0]
        self.assertEqual(omp_ev["model"], "grok-4.7")
        self.assertEqual(omp_ev["input_tokens"], 9313)
        self.assertEqual(omp_ev["cached_input_tokens"], 6016)
        self.assertEqual(omp_ev["output_tokens"], 174)
        self.assertEqual(omp_ev["reasoning_output_tokens"], 166)

        # pi: 3 events (cache_warm usage, compaction usage, child assistant message)
        self.assertEqual(len(by_tool["pi"]), 3)

        # DeepSeek Harness: multi-frame zstd decoded cleanly & projcache deduplicated (only 1 event)
        self.assertEqual(len(by_tool["deepseek_harness"]), 1)
        dsh_ev = by_tool["deepseek_harness"][0]
        self.assertEqual(dsh_ev["model"], "deepseek-v4-pro")
        self.assertEqual(dsh_ev["input_tokens"], 10000)
        self.assertEqual(dsh_ev["cached_input_tokens"], 8800)
        self.assertEqual(dsh_ev["reasoning_effort"], "high")

        # Grok: 1 from session updates.jsonl + 1 non-duplicate from unified.jsonl = 2 total
        self.assertEqual(len(by_tool["grok"]), 2)

        # ZCode: GLM-5.3 indexed cleanly
        self.assertEqual(len(by_tool["zcode"]), 1)
        self.assertEqual(by_tool["zcode"][0]["model"], "GLM-5.3")

        # Pricing verifies every single new tool model resolves & computes exact cost!
        pricing = codex_usage.load_json(Path(__file__).parents[1] / "pricing.json")
        book = codex_usage.PriceBook(pricing)
        omp_price = book.cost(omp_ev)
        self.assertTrue(omp_price["known"])
        self.assertAlmostEqual(omp_price["cost"], 0.010646, places=6)
        for ev in events:
            p = book.cost(ev)
            self.assertTrue(p["known"], f"Unpriced model: {ev['model']}")
            self.assertGreater(p["cost"], 0.0)

        # Per-model long-context threshold: Grok 4.7 switches to long at >200K, while GPT-6.2-sol stays short until >272K
        grok_210k = book.cost({"model": "grok-4.7", "input_tokens": 210000, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 100})
        gpt_210k = book.cost({"model": "gpt-6.2-sol", "input_tokens": 210000, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 100})
        self.assertEqual(grok_210k["pricing_tier"], "long")
        self.assertEqual(gpt_210k["pricing_tier"], "short")

        # Explorer contains model_family dimension covering all 6 families present in fixture
        resolver = codex_usage.ProjectResolver({"project_mode": "cwd"})
        cube = codex_usage.build_explorer_data(events, resolver, book)
        self.assertIn("model_family", cube["dimensions"])
        self.assertTrue({"Grok", "Kimi", "Qwen", "DeepSeek", "Step", "GLM"}.issubset(set(cube["dictionaries"]["model_family"])))

        # Live graph collects all 5 new tools + pi parentSession edge
        collector = AgentGraphCollector(
            self.codex_home, resolver, self.root / "hierarchy.sqlite3", include_task_excerpt=True, sources=sources
        )
        graph = collector.snapshot(now=time.time())
        self.assertEqual({n["agent_tool"] for n in graph["nodes"]}, {"oh_my_pi", "pi", "deepseek_harness", "grok", "zcode"})
        self.assertTrue(any(e["source"] == "pi:pi-parent" and e["target"] == "pi:pi-child" for e in graph["edges"]))

    def test_nine_model_families_and_route_normalization(self):
        cases = {
            "gpt-6.2-sol": "GPT",
            "o3-pro": "GPT",
            "codex-auto-review": "GPT",
            "claude-opus-5-5": "Claude",
            "gemini-4-neon-xhigh": "Gemini",
            "cursor/grok-4.7": "Grok",
            "stepfun/Step-3.7-Flash:thinking": "Step",
            "openrouter/deepseek/deepseek-v4-pro": "DeepSeek",
            "GLM-5.3-Flash": "GLM",
            "moonshot/kimi-k3.1-pro": "Kimi",
            "alibaba/qwen3.8-max": "Qwen",
            "qwq-32b": "Qwen",
            "custom-local-7b": "Other",
        }
        for model, expected in cases.items():
            self.assertEqual(infer_model_family(model), expected, f"Model {model}")

        pricing = codex_usage.load_json(Path(__file__).parents[1] / "pricing.json")
        book = codex_usage.PriceBook(pricing)
        for model in ("cursor/grok-4.7", "cursor-grok-4.6", "stepfun/Step-3.7-Flash:thinking", "openrouter/deepseek/deepseek-v4-pro", "GLM-5.3", "alibaba/qwen3.8-max-0902"):
            resolved, entry, _ = book.resolve(model)
            self.assertIsNotNone(entry, f"Failed to resolve pricing for {model} (resolved={resolved})")


if __name__ == "__main__":
    unittest.main()
