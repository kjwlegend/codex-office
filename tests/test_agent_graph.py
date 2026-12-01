import hashlib
import http.client
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path

from agent_graph import AgentGraphCollector, HierarchyStore, observe_status, write_db
from codex_usage import ProjectResolver
from workspace_server import WorkspaceServer


class AgentGraphTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.state = self.home / "state_5.sqlite"
        self.history = self.home / "thread_history_1.sqlite"
        self.hierarchy = self.home / "workbench.sqlite3"
        self.now = time.time()
        with write_db(self.state) as conn:
            conn.executescript("""
                CREATE TABLE threads(id TEXT PRIMARY KEY,cwd TEXT,title TEXT,source TEXT,model TEXT,
                    created_at REAL,updated_at REAL,archived INTEGER,agent_nickname TEXT,agent_role TEXT);
                CREATE TABLE thread_spawn_edges(parent_thread_id TEXT,child_thread_id TEXT PRIMARY KEY,status TEXT);
            """)
        with write_db(self.history) as conn:
            conn.executescript("""
                CREATE TABLE thread_turns(thread_id TEXT,turn_id TEXT,rollout_ordinal INTEGER,status TEXT,started_at REAL,completed_at REAL);
                CREATE INDEX turns_by_thread ON thread_turns(thread_id,rollout_ordinal);
                CREATE TABLE thread_items(thread_id TEXT,turn_id TEXT,item_id TEXT,rollout_ordinal INTEGER,
                    created_at_ms REAL,completed_at_ms REAL,item_type TEXT,item_json TEXT);
                CREATE INDEX items_by_turn ON thread_items(thread_id,turn_id,rollout_ordinal);
            """)
        self.collector = AgentGraphCollector(self.home, ProjectResolver({"project_mode": "cwd"}), self.hierarchy)

    def thread(self, tid, parent=None, archived=False, created=None):
        source = {"subagent": {"thread_spawn": {"parent_thread_id": parent}}} if parent else "appServer"
        with write_db(self.state) as conn:
            conn.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (tid, "/test/project", "Task " + tid, json.dumps(source), "gpt-6.1-sol",
                          self.now - 120 if created is None else created, self.now, archived, "Worker " + tid, "worker"))
            if parent:
                conn.execute("INSERT INTO thread_spawn_edges VALUES(?,?,?)", (parent, tid, "open"))

    def turn(self, tid, status="inProgress", ordinal=1, age=5):
        turn_id = tid + "-turn-" + str(ordinal)
        with write_db(self.history) as conn:
            conn.execute("INSERT INTO thread_turns VALUES(?,?,?,?,?,?)",
                         (tid, turn_id, ordinal, status, self.now - age, self.now - age if status != "inProgress" else None))
        return turn_id

    def item(self, tid, turn_id, kind, payload, ordinal=1, age=0):
        with write_db(self.history) as conn:
            conn.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?,?,?)",
                         (tid, turn_id, tid + "-item-" + str(ordinal), ordinal, (self.now - age) * 1000, None, kind, json.dumps(payload)))

    def create_link(self, parent, child, tool="create_thread", age=0):
        turn = self.turn(parent)
        self.item(parent, turn, "mcpToolCall", {"tool": tool, "status": "completed", "arguments": {"prompt": "PRIVATE PROMPT"},
                  "result": {"content": [{"type": "text", "text": json.dumps({"threadId": child})}]}}, age=age)

    def snapshot(self):
        return self.collector.snapshot(self.now)

    def test_business_sessions_remain_primary_and_native_agents_have_ownership(self):
        self.thread("a"); self.thread("b"); self.thread("c", parent="b"); self.thread("d", parent="c")
        self.create_link("a", "b")
        nodes = {n["id"]: n for n in self.snapshot()["nodes"]}
        self.assertEqual(nodes["b"]["kind"], "session")
        self.assertEqual(nodes["b"]["business_parent_id"], "a")
        self.assertEqual(nodes["c"]["kind"], "subagent")
        self.assertEqual(nodes["d"]["owner_session_id"], "b")
        self.assertEqual(nodes["d"]["parent_agent_id"], "c")

    def test_fork_is_creation_not_assumed_business_delegation(self):
        self.thread("a"); self.thread("b"); self.create_link("a", "b", tool="fork_thread")
        b = next(n for n in self.snapshot()["nodes"] if n["id"] == "b")
        self.assertEqual(b["created_by"], "a")
        self.assertIsNone(b["business_parent_id"])

    def test_inherited_creation_history_is_not_a_new_edge(self):
        self.thread("clone", created=self.now + 20); self.thread("b")
        self.create_link("clone", "b", age=20)
        self.assertFalse(any(e["kind"] == "created" for e in self.snapshot()["edges"]))

    def test_message_link_does_not_change_business_parent(self):
        self.thread("a"); self.thread("b")
        turn = self.turn("a")
        self.item("a", turn, "mcpToolCall", {"tool": "send_message_to_thread", "status": "completed", "arguments": {"threadId": "b", "prompt": "PRIVATE PROMPT"}, "result": {}})
        graph = self.snapshot()
        self.assertEqual([e["kind"] for e in graph["edges"]], ["collaboration"])
        self.assertIsNone(next(n for n in graph["nodes"] if n["id"] == "b")["business_parent_id"])
        self.assertNotIn("PRIVATE PROMPT", json.dumps(graph))

    def test_latest_completed_turn_beats_old_in_progress_and_open_spawn_edge(self):
        self.thread("a"); self.thread("worker", parent="a")
        self.turn("worker", age=10000)
        self.turn("worker", status="completed", ordinal=2)
        worker = next(n for n in self.snapshot()["nodes"] if n["id"] == "worker")
        self.assertEqual(worker["status"], "idle")

    def test_old_unfinished_turn_is_unknown_not_working_or_stuck(self):
        self.thread("a"); self.turn("a", age=700)
        self.assertEqual(self.snapshot()["nodes"][0]["status"], "unknown")
        fresh = observe_status(False, {"status": "inProgress", "started_at": self.now},
                               {"status": "inProgress", "tool": "wait", "created_at_ms": self.now * 1000}, self.now)
        self.assertEqual(fresh["status"], "waiting_agents")

    def test_manual_hierarchy_keeps_creation_history_and_native_ownership(self):
        self.thread("a"); self.thread("b"); self.thread("other"); self.thread("worker", parent="b")
        self.create_link("a", "b")
        before = hashlib.sha256(self.state.read_bytes()).hexdigest()
        graph = self.snapshot()
        self.collector.hierarchy.save("b", "other", False, graph["nodes"], {"b": "a"})
        nodes = {n["id"]: n for n in self.snapshot()["nodes"]}
        self.assertEqual(nodes["b"]["business_parent_id"], "other")
        self.assertEqual(nodes["b"]["created_by"], "a")
        self.assertEqual(nodes["worker"]["owner_session_id"], "b")
        self.assertEqual(hashlib.sha256(self.state.read_bytes()).hexdigest(), before)
        self.assertEqual(HierarchyStore(self.hierarchy).read(), {"b": "other"})

    def test_manual_root_suppresses_default_and_automatic_reset_restores_it(self):
        self.thread("a"); self.thread("b"); self.create_link("a", "b")
        graph = self.snapshot()
        self.collector.hierarchy.save("b", None, False, graph["nodes"], {"b": "a"})
        self.assertIsNone(next(n for n in self.snapshot()["nodes"] if n["id"] == "b")["business_parent_id"])
        self.collector.hierarchy.save("b", None, True, graph["nodes"], {})
        self.assertEqual(next(n for n in self.snapshot()["nodes"] if n["id"] == "b")["business_parent_id"], "a")

    def test_cycles_and_subagent_reparenting_are_rejected(self):
        self.thread("a"); self.thread("b"); self.thread("worker", parent="a")
        graph = self.snapshot()
        with self.assertRaisesRegex(ValueError, "循环"):
            self.collector.hierarchy.save("a", "b", False, graph["nodes"], {"b": "a"})
        with self.assertRaisesRegex(ValueError, "subagent"):
            self.collector.hierarchy.save("b", "worker", False, graph["nodes"], {})
        self.assertFalse(self.hierarchy.exists())

    def test_live_excerpt_is_short_redacted_and_not_in_offline_snapshot(self):
        self.thread("a"); turn = self.turn("a")
        self.item("a", turn, "userMessage", {"content": [{"type": "text", "text": '<in-app-browser-context>PRIVATE CONTEXT</in-app-browser-context>\n## My request:\n制作画布 api_key=sk-verysecret123456789 ' + "说明" * 100}]})
        self.item("a", turn, "commandExecution", {"command": "PRIVATE COMMAND", "aggregatedOutput": "PRIVATE OUTPUT", "status": "completed"}, ordinal=2)
        offline = self.snapshot()
        live = AgentGraphCollector(self.home, ProjectResolver({"project_mode": "cwd"}), self.hierarchy, include_task_excerpt=True).snapshot(self.now)
        self.assertEqual(offline["nodes"][0]["task_source"], "session_title")
        self.assertEqual(live["nodes"][0]["task_source"], "current_request_excerpt")
        self.assertLessEqual(len(live["nodes"][0]["task_summary"]), 140)
        for value in ["PRIVATE CONTEXT", "PRIVATE COMMAND", "PRIVATE OUTPUT", "sk-verysecret"]:
            self.assertNotIn(value, json.dumps(live))
        self.assertFalse(self.hierarchy.exists())

    def test_missing_database_degrades_with_explanation(self):
        graph = AgentGraphCollector(self.home / "missing", ProjectResolver({}), self.hierarchy).snapshot()
        self.assertEqual(graph["nodes"], [])
        self.assertTrue(graph["warnings"])

    def test_native_agent_without_known_parent_is_not_mislabeled_primary(self):
        self.thread("orphan")
        with write_db(self.state) as conn:
            conn.execute("UPDATE threads SET source=? WHERE id='orphan'", (json.dumps({"subagent": "review"}),))
        node = self.snapshot()["nodes"][0]
        self.assertEqual(node["kind"], "subagent")
        self.assertIsNone(node["owner_session_id"])

    def test_transient_source_failure_retains_last_snapshot_and_disables_edits(self):
        self.thread("a"); self.turn("a")
        server = self.make_server()
        first = server.graph(force=True)
        with patch.object(self.collector, "snapshot", return_value={"nodes": [], "warnings": ["database locked"]}):
            retained = server.graph(force=True)
            self.assertEqual(retained["nodes"], first["nodes"])
            self.assertEqual(retained["observed_at"], first["observed_at"])
            self.assertFalse(retained["capabilities"]["can_edit"])
            self.assertTrue(retained["data_stale"])

    def make_server(self):
        server = WorkspaceServer(("127.0.0.1", 0), self.collector, self.home / "report.html", 2)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def request(self, server, method, path, data=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request(method, path, json.dumps(data) if data is not None else None, headers or {})
        response = conn.getresponse()
        value = json.loads(response.read())
        status = response.status
        conn.close()
        return status, value

    def test_server_blocks_foreign_hosts_origins_and_files(self):
        self.thread("a"); server = self.make_server()
        self.assertEqual(self.request(server, "GET", "/api/agents", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request(server, "GET", "/config.json")[0], 404)
        self.assertEqual(self.request(server, "POST", "/api/hierarchy", {"child_id": "a"}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.request(server, "GET", "/api/health")[1]["codex_read_only"], True)
        self.assertFalse(self.hierarchy.exists())

    def test_server_saves_hierarchy_without_agent_actions_and_rejects_reset_cycle(self):
        self.thread("a"); self.thread("b"); self.create_link("a", "b")
        server = self.make_server()
        headers = {"Origin": "http://127.0.0.1:" + str(server.server_address[1]), "Content-Type": "application/json", "X-Workspace-Token": server.edit_token}
        status, _ = self.request(server, "POST", "/api/hierarchy", {"child_id": "b", "parent_id": None, "mode": "manual"}, headers)
        self.assertEqual(status, 200)
        status, _ = self.request(server, "POST", "/api/hierarchy", {"child_id": "a", "parent_id": "b", "mode": "manual"}, headers)
        self.assertEqual(status, 200)
        before = HierarchyStore(self.hierarchy).read()
        status, result = self.request(server, "POST", "/api/hierarchy", {"child_id": "b", "parent_id": None, "mode": "automatic"}, headers)
        self.assertEqual(status, 400)
        self.assertIn("循环", result["error"])
        self.assertEqual(HierarchyStore(self.hierarchy).read(), before)

    def test_unchanged_databases_skip_reopening_sqlite_but_still_expire_freshness(self):
        self.thread("a")
        turn = self.turn("a", status="inProgress", age=5)
        self.item("a", turn, "commandExecution", {"status": "inProgress"}, age=5)
        first = self.collector.snapshot(self.now)
        self.assertEqual(first["nodes"][0]["status"], "working")

        with patch("agent_graph.read_db", side_effect=AssertionError("should not reopen unchanged sqlite")):
            second = self.collector.snapshot(self.now + 10)
            self.assertEqual(second["nodes"][0]["status"], "working")
            expired = self.collector.snapshot(self.now + 400)
            self.assertEqual(expired["nodes"][0]["status"], "unknown")

    def test_large_history_db_starts_at_watermark_and_tracks_new_links_incrementally(self):
        self.thread("a")
        self.thread("b")
        self.thread("c")
        # Historical link created BEFORE watermark on a "large" DB.
        self.create_link("a", "b")
        # Add extra items to cross a low test threshold simulating a multi-GB DB.
        turn_a = self.turn("a", status="completed", ordinal=2, age=2)
        for i in range(6):
            self.item("a", turn_a, "reasoning", {"summary": f"step {i}"}, ordinal=i + 1, age=1)

        collector = AgentGraphCollector(
            self.home,
            ProjectResolver({"project_mode": "cwd"}),
            self.hierarchy,
            full_link_scan_max_rows=5,
        )
        cold = collector.snapshot(self.now)
        self.assertEqual(collector._link_scan_mode, "incremental_from_watermark")
        # Historical pre-watermark link is intentionally skipped (zero full scan).
        self.assertFalse(any(e["kind"] == "created" and e["target"] == "b" for e in cold["edges"]))
        # Hierarchy DB itself must still remain untouched; cache lives in sibling file.
        self.assertFalse(self.hierarchy.exists())
        self.assertTrue(collector.link_cache.path.exists())

        # New link created AFTER watermark must be captured incrementally.
        turn_new = self.turn("a", status="inProgress", ordinal=3, age=0)
        self.item(
            "a",
            turn_new,
            "mcpToolCall",
            {
                "tool": "create_thread",
                "status": "completed",
                "arguments": {"prompt": "PRIVATE"},
                "result": {"content": [{"type": "text", "text": json.dumps({"threadId": "c"})}]},
            },
            ordinal=1,
            age=0,
        )
        after = collector.snapshot(self.now + 1)
        self.assertTrue(any(e["kind"] == "created" and e["source"] == "a" and e["target"] == "c" for e in after["edges"]))
        self.assertEqual(next(n for n in after["nodes"] if n["id"] == "c")["business_parent_id"], "a")

        # Simulated restart: a fresh collector restores persisted cache and keeps the link.
        restarted = AgentGraphCollector(
            self.home,
            ProjectResolver({"project_mode": "cwd"}),
            self.hierarchy,
            full_link_scan_max_rows=5,
        )
        restored = restarted.snapshot(self.now + 2)
        self.assertEqual(restarted._link_scan_mode, "incremental_from_cache")
        self.assertTrue(any(e["kind"] == "created" and e["source"] == "a" and e["target"] == "c" for e in restored["edges"]))

    def test_projection_state_and_updated_at_ordinal_catch_in_place_mcp_completion(self):
        # Build a realistic Codex v5/thread_history schema with projection_state,
        # first_user_item_id, updated_at_ordinal, and partial indexes.
        proj_home = self.home / "modern"
        proj_home.mkdir()
        state = proj_home / "state_5.sqlite"
        history = proj_home / "thread_history_1.sqlite"
        with write_db(state) as conn:
            conn.executescript("""
                CREATE TABLE threads(id TEXT PRIMARY KEY,cwd TEXT,title TEXT,source TEXT,model TEXT,
                    created_at REAL,updated_at REAL,created_at_ms REAL,updated_at_ms REAL,archived INTEGER,
                    agent_nickname TEXT,agent_role TEXT);
                CREATE INDEX idx_threads_updated_at_ms ON threads(updated_at_ms DESC, id DESC);
                CREATE TABLE thread_spawn_edges(parent_thread_id TEXT,child_thread_id TEXT PRIMARY KEY,status TEXT);
            """)
            for tid in ("p1", "p2"):
                conn.execute(
                    "INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (tid, "/demo", "Task " + tid, '"appServer"', "gpt-6.2",
                     self.now - 10, self.now, (self.now - 10) * 1000, self.now * 1000, 0, tid, "worker"),
                )
        with write_db(history) as conn:
            conn.executescript("""
                CREATE TABLE thread_history_projection_state(
                    thread_id TEXT PRIMARY KEY, next_rollout_byte_offset INTEGER NOT NULL, next_rollout_ordinal INTEGER NOT NULL
                );
                CREATE TABLE thread_turns(
                    thread_id TEXT NOT NULL, turn_id TEXT NOT NULL, rollout_ordinal INTEGER NOT NULL,
                    status TEXT NOT NULL, started_at REAL, completed_at REAL, first_user_item_id TEXT,
                    PRIMARY KEY (thread_id, turn_id)
                );
                CREATE UNIQUE INDEX idx_thread_turns_page ON thread_turns(thread_id, rollout_ordinal);
                CREATE TABLE thread_items(
                    thread_id TEXT NOT NULL, turn_id TEXT NOT NULL, item_id TEXT NOT NULL,
                    rollout_ordinal INTEGER NOT NULL, created_at_ms REAL NOT NULL,
                    item_json TEXT NOT NULL, item_type TEXT NOT NULL DEFAULT '',
                    updated_at_ordinal INTEGER NOT NULL DEFAULT 0, completed_at_ms REAL,
                    PRIMARY KEY (thread_id, turn_id, item_id)
                );
                CREATE INDEX idx_thread_items_by_turn_page ON thread_items(thread_id, turn_id, rollout_ordinal);
                CREATE INDEX idx_thread_items_updated_page ON thread_items(thread_id, updated_at_ordinal);
                CREATE INDEX idx_thread_items_user_messages ON thread_items(thread_id, rollout_ordinal) WHERE item_type = 'userMessage';
            """)
            conn.execute("INSERT INTO thread_history_projection_state VALUES('p1', 100, 2)")
            conn.execute("INSERT INTO thread_turns VALUES('p1', 't1', 1, 'inProgress', ?, NULL, 'u1')", (self.now,))
            conn.execute(
                "INSERT INTO thread_items VALUES('p1', 't1', 'u1', 1, ?, ?, 'userMessage', 1, NULL)",
                (self.now * 1000, json.dumps({"content": [{"type": "text", "text": "部署生产环境"}]})),
            )
            conn.execute(
                "INSERT INTO thread_items VALUES('p1', 't1', 'm1', 2, ?, ?, 'mcpToolCall', 2, NULL)",
                (self.now * 1000, json.dumps({"tool": "create_thread", "status": "inProgress", "arguments": {}})),
            )

        collector = AgentGraphCollector(
            proj_home, ProjectResolver({"project_mode": "cwd"}), proj_home / "hierarchy.sqlite3",
            include_task_excerpt=True,
        )
        first = collector.snapshot(self.now)
        p1 = next(n for n in first["nodes"] if n["id"] == "p1")
        self.assertEqual(p1["task_summary"], "部署生产环境")
        self.assertEqual(p1["task_source"], "current_request_excerpt")
        self.assertFalse(any(e["kind"] == "created" for e in first["edges"]))

        # Update the same mcpToolCall row in-place to completed and bump updated_at_ordinal + projection_state.
        with write_db(history) as conn:
            conn.execute(
                "UPDATE thread_items SET item_json=?, updated_at_ordinal=3, completed_at_ms=? WHERE item_id='m1'",
                (
                    json.dumps({
                        "tool": "create_thread",
                        "status": "completed",
                        "result": {"content": [{"type": "text", "text": json.dumps({"threadId": "p2"})}]},
                    }),
                    (self.now + 1) * 1000,
                ),
            )
            conn.execute("UPDATE thread_history_projection_state SET next_rollout_byte_offset=200, next_rollout_ordinal=3 WHERE thread_id='p1'")

        second = collector.snapshot(self.now + 1)
        self.assertTrue(any(e["kind"] == "created" and e["source"] == "p1" and e["target"] == "p2" for e in second["edges"]))

    def test_server_etag_304_and_sse_stream(self):
        self.thread("a")
        self.turn("a", status="completed", age=10)
        server = self.make_server()

        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("GET", "/api/agents")
        resp1 = conn.getresponse()
        body1 = json.loads(resp1.read())
        etag = resp1.getheader("ETag")
        self.assertEqual(resp1.status, 200)
        self.assertTrue(etag)
        # Idle graph should recommend a backed-off poll interval >= 15s.
        self.assertGreaterEqual(body1["recommended_poll_seconds"], 15)

        conn.request("GET", "/api/agents", headers={"If-None-Match": etag})
        resp2 = conn.getresponse()
        raw2 = resp2.read()
        self.assertEqual(resp2.status, 304)
        self.assertEqual(raw2, b"")
        self.assertEqual(resp2.getheader("ETag"), etag)
        conn.close()

        # Verify SSE stream emits an initial snapshot event with matching id.
        sconn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        sconn.request("GET", "/api/agents/stream")
        sresp = sconn.getresponse()
        self.assertEqual(sresp.status, 200)
        self.assertIn("text/event-stream", sresp.getheader("Content-Type", ""))
        lines = []
        while True:
            line = sresp.readline().decode("utf-8")
            lines.append(line)
            if line == "\n" or len(lines) > 10:
                break
        sconn.close()
        joined = "".join(lines)
        self.assertIn("event: snapshot\n", joined)
        self.assertIn("id: " + etag.strip('"') + "\n", joined)
        self.assertIn("data: {", joined)


if __name__ == "__main__":
    unittest.main()
