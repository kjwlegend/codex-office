"""Passive local Agent observations. Never resume, message, or modify Codex threads.

Only titles, topology, model metadata and event status are stored in snapshots.
The live service can expose a redacted 140-character current-request excerpt in
memory only. Full conversation, reasoning, commands and outputs stay in Codex.
The optional hierarchy DB belongs to this workbench, not to Codex.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ACTIVE_STATES = {"working", "waiting_agents", "waiting_user"}
IN_PROGRESS_TURN_STATUSES = {"inProgress", "in_progress", "active"}
FRESH_SECONDS = 300
STATUS_LABELS = {
    "working": "执行中 · 记录观察", "waiting_agents": "等待代理", "waiting_user": "等待确认",
    "idle": "本轮已结束", "failed": "本轮失败", "interrupted": "已中断",
    "archived": "已归档", "unknown": "状态待确认",
}

# Databases larger than these thresholds never trigger a historical scan of
# thread_items; inter-thread MCP links are tracked incrementally from the
# current watermark instead.
FULL_LINK_SCAN_MAX_BYTES = 32 * 1024 * 1024
FULL_LINK_SCAN_MAX_ROWS = 20_000
MAX_LINK_DELTA_ROWS = 2_000
COLD_ITEM_FULL_MAX_THREADS = 300
LINK_TOOLS = ("create_thread", "fork_thread", "send_message_to_thread")


def json_object(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def brief(value: Any, length: int = 140) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}", "[已隐藏密钥]", text)
    text = re.sub(r"(?i)(bearer\s+|(?:api[_ -]?key|password|secret|token)\s*[=:]\s*)[^\s,;]+", r"\1[已隐藏]", text)
    return text if len(text) <= length else text[:length - 1] + "…"


def epoch(value: Any) -> float:
    try:
        number = float(value or 0)
        return number / 1000 if number > 100_000_000_000 else number
    except (ValueError, TypeError):
        return 0


def task_excerpt(item: Any) -> str:
    value = json_object(item)
    content = value.get("content") or []
    text = "\n".join(str(c.get("text") or "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    if "<heartbeat>" in text:
        match = re.search(r"<instructions>(.*?)</instructions>", text, re.S)
        text = match.group(1) if match else "定时任务更新"
    else:
        text = re.sub(r"<(in-app-browser-context|environment_context|external_codex_apps_open_page)\b[^>]*>.*?</\1>", "", text, flags=re.S)
        for marker in ("## My request:", "## My request for Codex:"):
            if marker in text:
                text = text.rsplit(marker, 1)[-1]
    text = brief(text)
    return "" if text.lower() in {"继续", "好的", "好", "可以", "开始", "继续执行", "ok", "go"} else text


def db_signature(path: Path | None) -> tuple | None:
    """Cheap file/header fingerprint for a SQLite DB and its WAL, without opening SQLite."""
    if path is None:
        return None
    try:
        st = path.stat()
    except OSError:
        return None
    change_counter = b""
    try:
        with path.open("rb") as handle:
            handle.seek(24)
            change_counter = handle.read(4)
    except OSError:
        pass
    wal_sig = None
    wal_path = Path(str(path) + "-wal")
    try:
        wst = wal_path.stat()
        wal_header = b""
        if wst.st_size >= 32:
            with wal_path.open("rb") as handle:
                wal_header = handle.read(32)
        wal_sig = (wst.st_ino, wst.st_size, wst.st_mtime_ns, wal_header)
    except OSError:
        wal_sig = None
    return (st.st_ino, st.st_size, st.st_mtime_ns, change_counter, wal_sig)


@contextmanager
def read_db(path: Path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def write_db(path: Path):
    conn = sqlite3.connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def newest_db(home: Path, prefix: str) -> Path | None:
    candidates = list(home.glob(prefix + "_*.sqlite"))
    def version(path):
        match = re.search(r"_(\d+)\.sqlite$", path.name)
        return int(match[1]) if match else -1
    return max(candidates, key=version) if candidates else None


def observe_status(archived: bool, turn: dict | None, item: dict | None, now: float) -> dict:
    turn, item = turn or {}, item or {}
    observed = max(epoch(turn.get("started_at")), epoch(turn.get("completed_at")),
                   epoch(item.get("created_at_ms")), epoch(item.get("completed_at_ms")))
    state, reason = "unknown", "没有可确认的当前回合状态"
    activity = "尚无活动记录"
    kinds = {"commandExecution": "执行本地操作", "fileChange": "修改项目文件",
             "reasoning": "推进当前工作", "agentMessage": "整理工作结果",
             "webSearch": "查阅资料", "imageGeneration": "生成图像",
             "imageView": "查看图像", "contextCompaction": "整理会话上下文",
             "subAgentActivity": "处理代理分支动态", "plan": "更新工作计划"}
    activity = kinds.get(item.get("item_type"), "推进当前工作" if observed else activity)
    tool = str(item.get("tool") or "").rsplit("__", 1)[-1]
    if item.get("item_type") == "mcpToolCall":
        activity = "使用工具 · " + brief(tool, 45)
    if archived:
        state, reason = "archived", "会话已归档；不代表业务目标完成"
    elif turn.get("status") in {"completed", "failed", "interrupted"}:
        state = {"completed": "idle", "failed": "failed", "interrupted": "interrupted"}[turn["status"]]
        reason = "最新回合记录；本轮结束不等于整个项目完成"
    elif turn.get("status") in IN_PROGRESS_TURN_STATUSES:
        age = now - observed
        if observed and -30 <= age <= FRESH_SECONDS:
            state, reason = "working", "最近 5 分钟内有未结束回合的活动记录；不是运行时订阅确认"
            pending = item.get("status") in {"inProgress", "in_progress", "started", "running"}
            if pending and tool in {"wait", "wait_agent", "wait_threads"}:
                state, activity = "waiting_agents", "等待其他代理返回"
            elif pending and tool in {"request_user_input", "request_user_input_async", "request_permissions"}:
                state, activity = "waiting_user", "等待用户回应"
        else:
            reason = "未结束记录已超过 5 分钟或存在时钟差异；无法确认是否仍在运行，不据此判断卡住"
    return {"status": state, "status_label": STATUS_LABELS[state], "status_reason": reason,
            "last_activity_at": observed, "current_activity": activity,
            "turn_status": turn.get("status"), "status_source": "local_turn_history"}


class HierarchyStore:
    def __init__(self, path: Path):
        self.path = path

    def read(self) -> dict[str, str | None]:
        if not self.path.exists():
            return {}
        with read_db(self.path) as conn:
            return {r["child_id"]: r["parent_id"] for r in conn.execute("SELECT child_id,parent_id FROM hierarchy")}

    def save(self, child: str, parent: str | None, automatic: bool, nodes: list[dict], parents: dict):
        sessions = {n["id"] for n in nodes if n["kind"] == "session"}
        if child not in sessions or (parent is not None and parent not in sessions):
            raise ValueError("业务上下级只能选择存在的独立会话，不能选择 subagent")
        cursor, seen = parent, {child}
        while cursor:
            if cursor in seen:
                raise ValueError("这会形成循环委托，请选择其他业务上级")
            seen.add(cursor)
            cursor = parents.get(cursor)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with write_db(self.path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS hierarchy (child_id TEXT PRIMARY KEY,parent_id TEXT,updated_at REAL NOT NULL)")
            if automatic:
                conn.execute("DELETE FROM hierarchy WHERE child_id=?", (child,))
            else:
                conn.execute("INSERT INTO hierarchy VALUES (?,?,?) ON CONFLICT(child_id) DO UPDATE SET parent_id=excluded.parent_id,updated_at=excluded.updated_at", (child, parent, time.time()))


class LinkCacheStore:
    """Dedicated sibling SQLite cache for large thread_history watermarks & MCP links.

    Stored separately from `agent-graph.sqlite3` so read-only observation never
    creates or modifies the user's manual hierarchy database.
    """

    SCHEMA_VERSION = "1"

    def __init__(self, path: Path):
        self.path = path

    def _ensure_tables(self, conn: sqlite3.Connection) -> None:
        conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS thread_ordinals (thread_id TEXT PRIMARY KEY, next_ordinal INTEGER NOT NULL)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS mcp_links (
                edge_key TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                source TEXT NOT NULL,
                target TEXT NOT NULL,
                provenance TEXT NOT NULL,
                created_at_ms REAL NOT NULL
            )
            """
        )

    def load(self, history_path: Path, history_ino: int) -> tuple[int, dict[str, int], dict[tuple[str, str, str], dict]] | None:
        if not self.path.exists():
            return None
        try:
            with read_db(self.path) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {"meta", "thread_ordinals", "mcp_links"}.issubset(tables):
                    return None
                meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
                if (
                    meta.get("schema_version") != self.SCHEMA_VERSION
                    or meta.get("history_path") != str(history_path.resolve())
                    or meta.get("history_ino") != str(history_ino)
                ):
                    return None
                watermark = int(meta.get("watermark_rowid", "-1"))
                if watermark < 0:
                    return None
                ordinals = {
                    r["thread_id"]: int(r["next_ordinal"])
                    for r in conn.execute("SELECT thread_id, next_ordinal FROM thread_ordinals")
                }
                links: dict[tuple[str, str, str], dict] = {}
                for r in conn.execute("SELECT kind, source, target, provenance, created_at_ms FROM mcp_links"):
                    key = (r["kind"], r["source"], r["target"])
                    links[key] = {
                        "kind": r["kind"],
                        "source": r["source"],
                        "target": r["target"],
                        "provenance": r["provenance"],
                        "created_at_ms": float(r["created_at_ms"]),
                    }
                return watermark, ordinals, links
        except (OSError, ValueError, sqlite3.Error):
            return None

    def save(
        self,
        history_path: Path,
        history_ino: int,
        watermark: int,
        ordinals: dict[str, int],
        links: dict[tuple[str, str, str], dict],
        reset: bool = False,
        changed_ordinals: dict[str, int] | None = None,
        changed_links: list[dict] | None = None,
    ) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with write_db(self.path) as conn:
                self._ensure_tables(conn)
                if reset:
                    conn.execute("DELETE FROM thread_ordinals")
                    conn.execute("DELETE FROM mcp_links")
                    if ordinals:
                        conn.executemany(
                            "INSERT OR REPLACE INTO thread_ordinals VALUES (?, ?)",
                            list(ordinals.items()),
                        )
                    if links:
                        conn.executemany(
                            "INSERT OR REPLACE INTO mcp_links VALUES (?, ?, ?, ?, ?, ?)",
                            [
                                (
                                    f"{v['kind']}:{v['source']}:{v['target']}",
                                    v["kind"], v["source"], v["target"], v["provenance"], float(v["created_at_ms"]),
                                )
                                for v in links.values()
                            ],
                        )
                else:
                    if changed_ordinals:
                        conn.executemany(
                            "INSERT OR REPLACE INTO thread_ordinals VALUES (?, ?)",
                            list(changed_ordinals.items()),
                        )
                    if changed_links:
                        conn.executemany(
                            "INSERT OR REPLACE INTO mcp_links VALUES (?, ?, ?, ?, ?, ?)",
                            [
                                (
                                    f"{v['kind']}:{v['source']}:{v['target']}",
                                    v["kind"], v["source"], v["target"], v["provenance"], float(v["created_at_ms"]),
                                )
                                for v in changed_links
                            ],
                        )
                conn.executemany(
                    "INSERT OR REPLACE INTO meta VALUES (?, ?)",
                    [
                        ("schema_version", self.SCHEMA_VERSION),
                        ("history_path", str(history_path.resolve())),
                        ("history_ino", str(history_ino)),
                        ("watermark_rowid", str(watermark)),
                    ],
                )
        except (OSError, sqlite3.Error):
            pass


def _extract_mcp_link_candidates(sender: str, created_at_ms: Any, item_json: str) -> tuple[bool, list[dict]]:
    """Parse a single mcpToolCall JSON payload into (is_pending, extracted_links).

    Fast substring gate avoids JSON parsing for unrelated MCP calls.
    """
    if not item_json or not any(tok in item_json for tok in LINK_TOOLS):
        return False, []
    payload = json_object(item_json)
    tool_raw = str(payload.get("tool") or "")
    tool = tool_raw.rsplit("__", 1)[-1]
    if tool not in LINK_TOOLS:
        return False, []
    status = str(payload.get("status") or "")
    if status != "completed":
        pending = status in {"inProgress", "in_progress", "started", "running", ""}
        return pending, []
    ts_ms = float(created_at_ms or 0)
    if tool == "send_message_to_thread":
        args = payload.get("arguments")
        receiver = args.get("threadId") if isinstance(args, dict) else None
        if isinstance(receiver, str) and receiver and receiver != sender:
            return False, [{
                "kind": "collaboration",
                "source": sender,
                "target": receiver,
                "provenance": "recorded_message",
                "created_at_ms": ts_ms,
            }]
        return False, []
    output = json_object(payload.get("result"))
    values = [output.get("structuredContent") or {}]
    values.extend(
        json_object(c.get("text"))
        for c in (output.get("content") or [])
        if isinstance(c, dict) and c.get("type") == "text"
    )
    extracted: list[dict] = []
    for value in values:
        if not isinstance(value, dict):
            continue
        child = value.get("threadId")
        if isinstance(child, str) and child and child != sender:
            extracted.append({
                "kind": "created",
                "source": sender,
                "target": child,
                "provenance": tool,
                "created_at_ms": ts_ms,
            })
    return False, extracted


class AgentGraphCollector:
    def __init__(
        self,
        codex_home: Path,
        resolver,
        hierarchy_path: Path,
        include_task_excerpt: bool = False,
        sources=None,
        full_link_scan_max_bytes: int = FULL_LINK_SCAN_MAX_BYTES,
        full_link_scan_max_rows: int = FULL_LINK_SCAN_MAX_ROWS,
    ):
        self.home = codex_home.expanduser()
        self.resolver = resolver
        self.hierarchy = HierarchyStore(hierarchy_path)
        self.link_cache = LinkCacheStore(hierarchy_path.with_name(hierarchy_path.stem + "-cache.sqlite3"))
        self.include_task_excerpt = include_task_excerpt
        self.sources = sources
        self.full_link_scan_max_bytes = full_link_scan_max_bytes
        self.full_link_scan_max_rows = full_link_scan_max_rows

        # Incremental state_5.sqlite cache
        self._state_path: Path | None = None
        self._state_sig: tuple | None = None
        self._state_columns: set[str] = set()
        self._state_has_edges: bool = False
        self._state_all_updated_ms: bool = False
        self._state_thread_count: int = 0
        self._state_archived_count: int = 0
        self._state_max_updated_ms: float = 0.0
        self._state_spawn_count: int = 0
        self._rows_by_id: dict[str, dict] = {}
        self._sorted_rows: list[dict] = []
        self._native_parents: dict[str, str] = {}
        self._native_ids: set[str] = set()
        self._base_nodes_by_id: dict[str, dict] = {}
        self._spawn_rows: list[dict] = []

        # Incremental thread_history_1.sqlite cache
        self._history_path: Path | None = None
        self._history_ino: int | None = None
        self._history_sig: tuple | None = None
        self._history_schema: dict[str, bool] = {}
        self._history_initialized: bool = False
        self._proj_state: dict[str, tuple[int, int]] = {}
        self._turns_by_id: dict[str, dict] = {}
        self._items_by_id: dict[str, dict | None] = {}
        self._tasks_by_id: dict[str, tuple[str, str]] = {}
        self._items_max_rowid: int = 0

        # Incremental inter-thread MCP link state
        self._link_watermark_rowid: int | None = None
        self._link_thread_ordinals: dict[str, int] = {}
        self._pending_mcp_rowids: set[int] = set()
        self._raw_links: dict[tuple[str, str, str], dict] = {}
        self._link_scan_mode: str = "none"

        # Hierarchy override cache
        self._hierarchy_sig: tuple | None = None
        self._overrides: dict[str, str | None] = {}

    def _reset_state_cache(self) -> None:
        self._state_sig = None
        self._state_columns = set()
        self._state_has_edges = False
        self._state_all_updated_ms = False
        self._state_thread_count = 0
        self._state_archived_count = 0
        self._state_max_updated_ms = 0.0
        self._state_spawn_count = 0
        self._rows_by_id = {}
        self._sorted_rows = []
        self._native_parents = {}
        self._native_ids = set()
        self._base_nodes_by_id = {}
        self._spawn_rows = []

    def _reset_history_cache(self) -> None:
        self._history_ino = None
        self._history_sig = None
        self._history_schema = {}
        self._history_initialized = False
        self._proj_state = {}
        self._turns_by_id = {}
        self._items_by_id = {}
        self._tasks_by_id = {}
        self._items_max_rowid = 0
        self._link_watermark_rowid = None
        self._link_thread_ordinals = {}
        self._pending_mcp_rowids = set()
        self._raw_links = {}
        self._link_scan_mode = "none"

    def _refresh_state_db(self, state_path: Path) -> tuple[list[dict], list[dict], set[str], str | None]:
        """Read or incrementally update Codex thread metadata from state_*.sqlite."""
        sig = db_signature(state_path)
        if state_path != self._state_path or (sig is not None and self._state_sig is not None and sig[0] != self._state_sig[0]):
            self._reset_state_cache()
            self._state_path = state_path
        if sig is not None and sig == self._state_sig and self._rows_by_id:
            return self._sorted_rows, self._spawn_rows, set(), None

        wanted = [
            "id", "cwd", "title", "name", "source", "model", "model_provider", "reasoning_effort",
            "agent_nickname", "agent_role", "agent_path", "archived", "created_at", "updated_at",
            "created_at_ms", "updated_at_ms", "cli_version",
        ]
        changed_ids: set[str] = set()
        try:
            with read_db(state_path) as conn:
                if not self._state_columns:
                    self._state_columns = {r["name"] for r in conn.execute("PRAGMA table_info(threads)")}
                    self._state_has_edges = bool(
                        conn.execute("SELECT 1 FROM sqlite_master WHERE name='thread_spawn_edges'").fetchone()
                    )
                    if "updated_at_ms" in self._state_columns:
                        null_cnt = conn.execute("SELECT COUNT(*) FROM threads WHERE updated_at_ms IS NULL").fetchone()[0]
                        self._state_all_updated_ms = null_cnt == 0
                select_cols = ",".join(k for k in wanted if k in self._state_columns)

                did_incremental = False
                if self._rows_by_id and self._state_all_updated_ms and "updated_at_ms" in self._state_columns:
                    stats_row = conn.execute(
                        "SELECT COUNT(*) AS cnt, "
                        "SUM(CASE WHEN COALESCE(archived, 0) != 0 THEN 1 ELSE 0 END) AS arch, "
                        "MAX(updated_at_ms) AS max_ms FROM threads"
                    ).fetchone()
                    cnt = int(stats_row["cnt"] or 0)
                    arch = int(stats_row["arch"] or 0)
                    max_ms = float(stats_row["max_ms"] or 0)
                    if cnt >= self._state_thread_count and arch == self._state_archived_count and max_ms >= self._state_max_updated_ms:
                        cutoff = max(0.0, self._state_max_updated_ms - 1000.0)
                        delta_rows = [
                            dict(r)
                            for r in conn.execute(
                                f"SELECT {select_cols} FROM threads WHERE updated_at_ms >= ?",
                                (cutoff,),
                            )
                        ]
                        for r in delta_rows:
                            prev = self._rows_by_id.get(r["id"])
                            if prev != r:
                                self._rows_by_id[r["id"]] = r
                                changed_ids.add(r["id"])
                        if len(self._rows_by_id) == cnt:
                            spawn_changed = False
                            if self._state_has_edges:
                                scnt = int(conn.execute("SELECT COUNT(*) FROM thread_spawn_edges").fetchone()[0] or 0)
                                if scnt != self._state_spawn_count:
                                    self._spawn_rows = [dict(r) for r in conn.execute("SELECT * FROM thread_spawn_edges")]
                                    self._state_spawn_count = len(self._spawn_rows)
                                    spawn_changed = True
                            # If the DB file changed but no updated_at_ms/spawn delta showed up
                            # (e.g., an in-place title/name edit), fall back to a full reload once.
                            if changed_ids or spawn_changed or max_ms > self._state_max_updated_ms:
                                self._state_thread_count = cnt
                                self._state_archived_count = arch
                                self._state_max_updated_ms = max_ms
                                did_incremental = True

                if not did_incremental:
                    loaded = [dict(r) for r in conn.execute(f"SELECT {select_cols} FROM threads ORDER BY created_at,id")]
                    new_map = {r["id"]: r for r in loaded}
                    for tid, r in new_map.items():
                        if self._rows_by_id.get(tid) != r:
                            changed_ids.add(tid)
                    self._rows_by_id = new_map
                    self._state_thread_count = len(loaded)
                    self._state_archived_count = sum(1 for r in loaded if r.get("archived"))
                    if "updated_at_ms" in self._state_columns:
                        self._state_max_updated_ms = max((float(r.get("updated_at_ms") or 0) for r in loaded), default=0.0)
                    self._spawn_rows = (
                        [dict(r) for r in conn.execute("SELECT * FROM thread_spawn_edges")]
                        if self._state_has_edges else []
                    )
                    self._state_spawn_count = len(self._spawn_rows)
            self._state_sig = sig
        except (OSError, sqlite3.Error) as exc:
            return [], [], set(), "读取会话元数据失败：" + brief(exc)

        self._sorted_rows = sorted(self._rows_by_id.values(), key=lambda r: (r.get("created_at") or 0, r["id"]))
        self._rebuild_static_node_cache(changed_ids)
        return self._sorted_rows, self._spawn_rows, changed_ids, None

    def _rebuild_static_node_cache(self, changed_ids: set[str]) -> None:
        """Build or incrementally update static thread fields, native spawn ownership, and redacted labels."""
        metadata = self._rows_by_id
        native_parents: dict[str, str] = {}
        native_ids: set[str] = set()
        for row in self._sorted_rows:
            tid = row["id"]
            source = json_object(row.get("source"))
            if "subagent" in source or str(row.get("source") or "").lower().startswith("subagent"):
                native_ids.add(tid)
            spawn = source.get("subagent", {})
            spawn = spawn.get("thread_spawn", {}) if isinstance(spawn, dict) else {}
            if isinstance(spawn.get("parent_thread_id"), str) and spawn["parent_thread_id"]:
                native_parents[tid] = spawn["parent_thread_id"]
        for edge in self._spawn_rows:
            # The native spawn table describes subagents, never business session types.
            native_parents.setdefault(edge["child_thread_id"], edge["parent_thread_id"])
            native_ids.add(edge["child_thread_id"])

        topology_changed = (native_parents != self._native_parents) or (native_ids != self._native_ids)
        self._native_parents = native_parents
        self._native_ids = native_ids

        # Prune deleted threads
        if len(self._base_nodes_by_id) > len(metadata):
            for stale_id in list(self._base_nodes_by_id):
                if stale_id not in metadata:
                    self._base_nodes_by_id.pop(stale_id, None)

        targets = self._sorted_rows if (topology_changed or not self._base_nodes_by_id) else [
            metadata[tid] for tid in changed_ids if tid in metadata
        ]
        for row in targets:
            tid = row["id"]
            name, project_path = self.resolver.resolve(str(row.get("cwd") or "unknown"))
            parent = native_parents.get(tid)
            owner, seen = tid, set()
            while owner in native_parents and owner not in seen:
                seen.add(owner)
                owner = native_parents[owner]
            if owner in seen or owner not in metadata or tid in native_ids and tid not in native_parents:
                owner = None
            title = brief(row.get("name") or row.get("title") or "未命名会话", 180)
            self._base_nodes_by_id[tid] = {
                "id": tid,
                "usage_key": hashlib.sha256(tid.encode("utf-8")).hexdigest()[:24],
                "kind": "subagent" if tid in native_ids else "session",
                "agent_tool": "codex",
                "agent_tool_label": "Codex",
                "title": title,
                "agent_name": brief(row.get("agent_nickname") or ("Subagent" if tid in native_ids else "主 Agent"), 45),
                "agent_role": brief(row.get("agent_role") or "default", 40),
                "model": brief(row.get("model") or "unknown", 60),
                "reasoning_effort": brief(row.get("reasoning_effort") or "unknown", 20),
                "project": name,
                "project_id": project_path,
                "cwd": str(row.get("cwd") or ""),
                "created_at": epoch(row.get("created_at_ms") or row.get("created_at")),
                "archived": bool(row.get("archived")),
                "parent_agent_id": parent,
                "owner_session_id": owner,
                "_fallback_updated": epoch(row.get("updated_at_ms") or row.get("updated_at")),
            }

    def _inspect_history_schema(self, conn: sqlite3.Connection) -> dict[str, bool]:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        turn_cols = {r["name"] for r in conn.execute("PRAGMA table_info(thread_turns)")} if "thread_turns" in tables else set()
        item_cols = {r["name"] for r in conn.execute("PRAGMA table_info(thread_items)")} if "thread_items" in tables else set()
        return {
            "has_turns": "thread_turns" in tables,
            "has_items": "thread_items" in tables,
            "has_projection_state": "thread_history_projection_state" in tables,
            "has_first_user_item_id": "first_user_item_id" in turn_cols,
            "has_updated_at_ordinal": "updated_at_ordinal" in item_cols,
            "has_user_msg_index": "idx_thread_items_user_messages" in indexes,
            "has_updated_page_index": "idx_thread_items_updated_page" in indexes,
        }

    def _query_latest_item(self, conn: sqlite3.Connection, tid: str, turn_id: str) -> dict | None:
        item_row = conn.execute(
            "SELECT item_type,created_at_ms,completed_at_ms,"
            "json_extract(item_json,'$.status') AS status,"
            "json_extract(item_json,'$.tool') AS tool "
            "FROM thread_items WHERE thread_id=? AND turn_id=? "
            "ORDER BY rollout_ordinal DESC LIMIT 1",
            (tid, turn_id),
        ).fetchone()
        return dict(item_row) if item_row else None

    def _query_user_excerpt(self, conn: sqlite3.Connection, tid: str, turn: dict) -> str:
        first_uid = turn.get("first_user_item_id")
        if first_uid:
            row = conn.execute(
                "SELECT item_json FROM thread_items WHERE thread_id=? AND turn_id=? AND item_id=?",
                (tid, turn["turn_id"], first_uid),
            ).fetchone()
            if row:
                return task_excerpt(row[0])
        if self._history_schema.get("has_user_msg_index"):
            row = conn.execute(
                "SELECT turn_id, item_json FROM thread_items "
                "WHERE thread_id=? AND item_type='userMessage' "
                "ORDER BY rollout_ordinal DESC LIMIT 1",
                (tid,),
            ).fetchone()
            if row and row["turn_id"] == turn["turn_id"]:
                return task_excerpt(row["item_json"])
            return ""
        row = conn.execute(
            "SELECT item_json FROM thread_items "
            "WHERE thread_id=? AND turn_id=? AND item_type='userMessage' "
            "ORDER BY rollout_ordinal DESC LIMIT 1",
            (tid, turn["turn_id"]),
        ).fetchone()
        return task_excerpt(row[0]) if row else ""

    def _ingest_mcp_rows(self, candidate_rows) -> list[dict]:
        newly_saved: list[dict] = []
        for row in candidate_rows:
            if row["item_type"] != "mcpToolCall":
                continue
            rid = int(row["rowid"])
            pending, extracted = _extract_mcp_link_candidates(row["thread_id"], row["created_at_ms"], row["item_json"])
            if pending:
                if len(self._pending_mcp_rowids) >= 500:
                    self._pending_mcp_rowids.pop()
                self._pending_mcp_rowids.add(rid)
                continue
            self._pending_mcp_rowids.discard(rid)
            for link in extracted:
                key = (link["kind"], link["source"], link["target"])
                prev = self._raw_links.get(key)
                if prev is None or link["created_at_ms"] < prev["created_at_ms"]:
                    self._raw_links[key] = link
                    newly_saved.append(link)
        return newly_saved

    def _refresh_history_db(
        self,
        history_path: Path,
        rows: list[dict],
        metadata: dict[str, dict],
        state_changed_ids: set[str],
        now: float,
    ) -> str | None:
        """Incrementally refresh turns, latest items, excerpts, and MCP links without full scans."""
        sig = db_signature(history_path)
        if sig is None:
            return None
        history_ino = int(sig[0])
        db_size = int(sig[1])

        if history_path != self._history_path or (self._history_ino is not None and history_ino != self._history_ino):
            self._reset_history_cache()
            self._history_path = history_path

        need_excerpt_backfill = (
            self.include_task_excerpt
            and self._history_initialized
            and any(
                not r.get("archived")
                and r["id"] in self._turns_by_id
                and (
                    self._tasks_by_id.get(r["id"], ("", ""))[0] != self._turns_by_id[r["id"]].get("turn_id")
                )
                and max(
                    epoch(self._turns_by_id[r["id"]].get("started_at")),
                    epoch(self._turns_by_id[r["id"]].get("completed_at")),
                    epoch((self._items_by_id.get(r["id"]) or {}).get("created_at_ms")),
                    epoch((self._items_by_id.get(r["id"]) or {}).get("completed_at_ms")),
                ) >= now - 86400
                for r in rows
            )
        )
        new_threads_unseen = [r["id"] for r in rows if r["id"] not in self._turns_by_id and r["id"] in state_changed_ids]
        if (
            self._history_initialized
            and sig == self._history_sig
            and not need_excerpt_backfill
            and not new_threads_unseen
        ):
            return None

        try:
            with read_db(history_path) as conn:
                if not self._history_schema:
                    self._history_schema = self._inspect_history_schema(conn)
                    self._history_ino = history_ino
                if not self._history_schema.get("has_turns"):
                    self._history_sig = sig
                    self._history_initialized = True
                    return None

                has_items = self._history_schema.get("has_items", False)
                max_rowid = 0
                if has_items:
                    max_rowid = int(conn.execute("SELECT MAX(rowid) FROM thread_items").fetchone()[0] or 0)
                    if self._link_watermark_rowid is not None and max_rowid < self._link_watermark_rowid:
                        # Database was truncated/recreated in place; reset caches cleanly.
                        self._reset_history_cache()
                        self._history_path = history_path
                        self._history_schema = self._inspect_history_schema(conn)
                        self._history_ino = history_ino

                has_proj = self._history_schema.get("has_projection_state", False)
                has_first_uid = self._history_schema.get("has_first_user_item_id", False)
                turn_cols = "turn_id,status,started_at,completed_at,rollout_ordinal" + (
                    ",first_user_item_id" if has_first_uid else ""
                )

                proj: dict[str, tuple[int, int]] = {}
                if has_proj:
                    proj = {
                        r[0]: (int(r[1]), int(r[2]))
                        for r in conn.execute(
                            "SELECT thread_id, next_rollout_ordinal, next_rollout_byte_offset "
                            "FROM thread_history_projection_state"
                        )
                    }

                changed_tids: set[str] = set()
                if not self._history_initialized:
                    # Single indexed aggregate over thread_turns (fast even on 9+ GB DBs).
                    latest_turns_sql = (
                        f"SELECT t.thread_id, t.turn_id, t.status, t.started_at, t.completed_at, t.rollout_ordinal"
                        f"{', t.first_user_item_id' if has_first_uid else ''} "
                        f"FROM thread_turns t "
                        f"JOIN (SELECT thread_id, MAX(rollout_ordinal) AS max_ord FROM thread_turns GROUP BY thread_id) m "
                        f"ON t.thread_id = m.thread_id AND t.rollout_ordinal = m.max_ord"
                    )
                    for tr in conn.execute(latest_turns_sql):
                        self._turns_by_id[tr["thread_id"]] = dict(tr)

                    if has_items:
                        full_cold = len(rows) <= COLD_ITEM_FULL_MAX_THREADS
                        recent_cutoff = now - 7 * 86400
                        for row in rows:
                            tid = row["id"]
                            turn = self._turns_by_id.get(tid)
                            if not turn:
                                continue
                            updated = epoch(row.get("updated_at_ms") or row.get("updated_at"))
                            if (
                                full_cold
                                or not row.get("archived")
                                or turn.get("status") in IN_PROGRESS_TURN_STATUSES
                                or updated >= recent_cutoff
                            ):
                                self._items_by_id[tid] = self._query_latest_item(conn, tid, turn["turn_id"])
                    if has_proj:
                        self._proj_state = proj
                    self._items_max_rowid = max_rowid
                else:
                    if has_proj:
                        for tid, val in proj.items():
                            if self._proj_state.get(tid) != val:
                                changed_tids.add(tid)
                        for tid in state_changed_ids:
                            if tid in proj or tid not in self._turns_by_id:
                                changed_tids.add(tid)
                        for tid in changed_tids:
                            if tid not in metadata:
                                continue
                            tr = conn.execute(
                                f"SELECT {turn_cols} FROM thread_turns WHERE thread_id=? "
                                f"ORDER BY rollout_ordinal DESC LIMIT 1",
                                (tid,),
                            ).fetchone()
                            if tr:
                                turn = dict(tr)
                                self._turns_by_id[tid] = turn
                                if has_items:
                                    self._items_by_id[tid] = self._query_latest_item(conn, tid, turn["turn_id"])
                            else:
                                self._turns_by_id.pop(tid, None)
                                self._items_by_id.pop(tid, None)
                        self._proj_state = proj
                    else:
                        # Legacy/test DB without projection_state: check latest turns + new item rowids.
                        latest_turns_sql = (
                            f"SELECT t.thread_id, t.turn_id, t.status, t.started_at, t.completed_at, t.rollout_ordinal"
                            f"{', t.first_user_item_id' if has_first_uid else ''} "
                            f"FROM thread_turns t "
                            f"JOIN (SELECT thread_id, MAX(rollout_ordinal) AS max_ord FROM thread_turns GROUP BY thread_id) m "
                            f"ON t.thread_id = m.thread_id AND t.rollout_ordinal = m.max_ord"
                        )
                        for tr in conn.execute(latest_turns_sql):
                            tid = tr["thread_id"]
                            turn = dict(tr)
                            if self._turns_by_id.get(tid) != turn:
                                self._turns_by_id[tid] = turn
                                changed_tids.add(tid)
                        if has_items and max_rowid > self._items_max_rowid:
                            for r in conn.execute(
                                "SELECT DISTINCT thread_id FROM thread_items WHERE rowid > ?",
                                (self._items_max_rowid,),
                            ):
                                changed_tids.add(r[0])
                        changed_tids.update(state_changed_ids)
                        if has_items:
                            for tid in changed_tids:
                                turn = self._turns_by_id.get(tid)
                                if turn:
                                    self._items_by_id[tid] = self._query_latest_item(conn, tid, turn["turn_id"])
                    self._items_max_rowid = max_rowid

                # Query short user-message excerpt only for recent unarchived turns whose turn_id changed.
                if self.include_task_excerpt and has_items:
                    for row in rows:
                        if row.get("archived"):
                            continue
                        tid = row["id"]
                        turn = self._turns_by_id.get(tid)
                        if not turn:
                            continue
                        item = self._items_by_id.get(tid) or {}
                        observed = max(
                            epoch(turn.get("started_at")),
                            epoch(turn.get("completed_at")),
                            epoch(item.get("created_at_ms")),
                            epoch(item.get("completed_at_ms")),
                        )
                        if observed < now - 86400:
                            continue
                        cached_task = self._tasks_by_id.get(tid)
                        if cached_task is not None and cached_task[0] == turn["turn_id"] and tid not in changed_tids:
                            continue
                        self._tasks_by_id[tid] = (turn["turn_id"], self._query_user_excerpt(conn, tid, turn))

                # Incremental MCP inter-thread links (never full-scans large thread_items).
                if has_items:
                    self._refresh_mcp_links(conn, history_path, history_ino, db_size, max_rowid, proj, changed_tids)

                self._history_sig = sig
                self._history_initialized = True
        except (OSError, sqlite3.Error) as exc:
            return "回合或关系记录读取不完整：" + brief(exc)
        return None

    def _refresh_mcp_links(
        self,
        conn: sqlite3.Connection,
        history_path: Path,
        history_ino: int,
        db_size: int,
        max_rowid: int,
        proj: dict[str, tuple[int, int]],
        changed_tids: set[str],
    ) -> None:
        is_large = db_size > self.full_link_scan_max_bytes or max_rowid > self.full_link_scan_max_rows
        cache_reset = False
        cache_dirty = False
        changed_ordinals: dict[str, int] = {}
        changed_links: list[dict] = []

        if self._link_watermark_rowid is None:
            if is_large:
                loaded = self.link_cache.load(history_path, history_ino)
                if loaded is not None and loaded[0] <= max_rowid:
                    self._link_watermark_rowid, self._link_thread_ordinals, self._raw_links = loaded
                    self._link_scan_mode = "incremental_from_cache"
                else:
                    # Cold start on a large DB: start from the current watermark (zero history scan).
                    self._link_watermark_rowid = max_rowid
                    self._link_thread_ordinals = {tid: val[0] for tid, val in proj.items()}
                    self._raw_links = {}
                    self._link_scan_mode = "incremental_from_watermark"
                    self.link_cache.save(
                        history_path,
                        history_ino,
                        self._link_watermark_rowid,
                        self._link_thread_ordinals,
                        self._raw_links,
                        reset=True,
                    )
                    return
            else:
                self._link_watermark_rowid = 0
                self._link_thread_ordinals = {}
                self._link_scan_mode = "full_small_db"

        # 1. Scan newly inserted rows strictly by integer rowid B-tree range.
        if max_rowid > self._link_watermark_rowid:
            start_rowid = self._link_watermark_rowid
            if is_large and (max_rowid - start_rowid) > MAX_LINK_DELTA_ROWS:
                start_rowid = max_rowid - MAX_LINK_DELTA_ROWS
            rows_new = conn.execute(
                "SELECT rowid, thread_id, created_at_ms, item_type, item_json "
                "FROM thread_items WHERE rowid > ? AND rowid <= ? ORDER BY rowid",
                (start_rowid, max_rowid),
            ).fetchall()
            changed_links.extend(self._ingest_mcp_rows(rows_new))
            self._link_watermark_rowid = max_rowid
            cache_dirty = True

        # 2. Scan in-place updated items (e.g., mcpToolCall transitioning inProgress -> completed)
        #    using Codex's indexed updated_at_ordinal per changed thread.
        has_upd_idx = (
            self._history_schema.get("has_updated_at_ordinal")
            and self._history_schema.get("has_updated_page_index")
            and bool(proj)
        )
        if has_upd_idx:
            tids_to_check = changed_tids if self._link_thread_ordinals else set()
            for tid in tids_to_check:
                cur_val = proj.get(tid)
                if cur_val is None:
                    continue
                new_ord = cur_val[0]
                prev_ord = self._link_thread_ordinals.get(tid)
                if prev_ord is not None and new_ord > prev_ord:
                    start_ord = max(prev_ord, new_ord - MAX_LINK_DELTA_ROWS) if is_large else prev_ord
                    rows_upd = conn.execute(
                        "SELECT rowid, thread_id, created_at_ms, item_type, item_json "
                        "FROM thread_items WHERE thread_id=? AND updated_at_ordinal>=? "
                        "ORDER BY updated_at_ordinal",
                        (tid, start_ord),
                    ).fetchall()
                    changed_links.extend(self._ingest_mcp_rows(rows_upd))
                if self._link_thread_ordinals.get(tid) != new_ord:
                    self._link_thread_ordinals[tid] = new_ord
                    changed_ordinals[tid] = new_ord
                    cache_dirty = True
            for tid, val in proj.items():
                if tid not in self._link_thread_ordinals:
                    self._link_thread_ordinals[tid] = val[0]
                    changed_ordinals[tid] = val[0]
                    cache_dirty = True
        elif self._pending_mcp_rowids:
            # Fallback for schemas without updated_at_ordinal: point-lookup previously inProgress rowids.
            for rid in list(self._pending_mcp_rowids):
                row = conn.execute(
                    "SELECT rowid, thread_id, created_at_ms, item_type, item_json "
                    "FROM thread_items WHERE rowid=?",
                    (rid,),
                ).fetchone()
                if row:
                    changed_links.extend(self._ingest_mcp_rows([row]))
                else:
                    self._pending_mcp_rowids.discard(rid)

        if is_large and (cache_dirty or cache_reset):
            self.link_cache.save(
                history_path,
                history_ino,
                self._link_watermark_rowid,
                self._link_thread_ordinals,
                self._raw_links,
                reset=cache_reset,
                changed_ordinals=changed_ordinals,
                changed_links=changed_links,
            )

    def _read_hierarchy_overrides(self) -> tuple[dict[str, str | None], str | None]:
        sig = db_signature(self.hierarchy.path)
        if sig is None:
            self._hierarchy_sig = None
            self._overrides = {}
            return {}, None
        if sig == self._hierarchy_sig:
            return self._overrides, None
        try:
            self._overrides = self.hierarchy.read()
            self._hierarchy_sig = sig
            return self._overrides, None
        except (OSError, sqlite3.Error) as exc:
            return {}, "业务编排配置读取失败：" + brief(exc)

    def snapshot(self, now: float | None = None) -> dict:
        from agent_providers import AGENT_TOOL_META, collect_additional_graph_nodes

        now = time.time() if now is None else now
        result = {
            "version": 2,
            "observed_at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
            "observation_mode": "local_records",
            "refresh_seconds": 5,
            "nodes": [],
            "edges": [],
            "projects": [],
            "tools": [],
            "warnings": [],
            "capabilities": {"can_edit": False},
            "status_note": "只读观察多端本地记录（Codex / Claude Code / Gemini CLI / Antigravity / Cursor / OpenCode），超过 5 分钟的未结束记录显示为待确认。",
        }
        state_path = newest_db(self.home, "state")
        history_path = newest_db(self.home, "thread_history")
        extra_nodes: list[dict] = []
        extra_edges: list[dict] = []
        if self.sources:
            extra_nodes, extra_edges = collect_additional_graph_nodes(
                self.sources, self.resolver, now, include_task_excerpt=self.include_task_excerpt
            )

        rows: list[dict] = []
        spawn_rows: list[dict] = []
        state_changed_ids: set[str] = set()
        if state_path is None:
            self._reset_state_cache()
            self._state_path = None
            if not extra_nodes:
                result["warnings"].append("没有找到本地 Codex 会话数据库")
                return result
        else:
            rows, spawn_rows, state_changed_ids, state_warn = self._refresh_state_db(state_path)
            if state_warn:
                result["warnings"].append(state_warn)
                if not extra_nodes:
                    return result

        metadata = self._rows_by_id
        native_parents = self._native_parents
        native_ids = self._native_ids

        statuses: dict[str, dict] = {}
        tasks: dict[str, str] = {}
        created: dict[str, dict] = {}
        collaboration: dict[tuple[str, str], dict] = {}

        if rows and history_path is not None:
            hist_warn = self._refresh_history_db(history_path, rows, metadata, state_changed_ids, now)
            if hist_warn:
                result["warnings"].append(hist_warn)
            for row in rows:
                tid = row["id"]
                turn = self._turns_by_id.get(tid)
                item = self._items_by_id.get(tid) if turn else None
                obs = observe_status(bool(row.get("archived")), turn, item, now)
                statuses[tid] = obs
                if self.include_task_excerpt and turn and not row.get("archived") and obs["last_activity_at"] >= now - 86400:
                    cached_task = self._tasks_by_id.get(tid)
                    if cached_task and cached_task[0] == turn.get("turn_id") and cached_task[1]:
                        tasks[tid] = cached_task[1]

            # Project cached incremental MCP links against current metadata & fork-copy guard.
            ordered_links = sorted(self._raw_links.values(), key=lambda x: x["created_at_ms"])
            for link in ordered_links:
                sender = link["source"]
                target = link["target"]
                if sender not in metadata or target not in metadata or target == sender:
                    continue
                # Forks can copy old tool history; copied creation is not a new delegation.
                if epoch(link["created_at_ms"]) + 3 < epoch(metadata[sender].get("created_at_ms") or metadata[sender].get("created_at")):
                    continue
                if link["kind"] == "collaboration":
                    collaboration[(sender, target)] = {
                        "source": sender, "target": target, "kind": "collaboration", "provenance": "recorded_message",
                    }
                elif target not in native_ids:
                    created.setdefault(
                        target,
                        {"source": sender, "target": target, "kind": "created", "provenance": link["provenance"]},
                    )
        elif rows:
            self._reset_history_cache()
            self._history_path = None
            result["warnings"].append("没有回合历史库，无法判断当前执行状态")

        nodes = []
        for row in rows:
            tid = row["id"]
            base = self._base_nodes_by_id[tid]
            observation = statuses.get(tid) or observe_status(base["archived"], None, None, now)
            last_activity = observation["last_activity_at"] or base["_fallback_updated"]
            task_text = tasks.get(tid)
            title = base["title"]
            node = {
                "id": base["id"], "usage_key": base["usage_key"],
                "kind": base["kind"], "agent_tool": "codex", "agent_tool_label": "Codex",
                "title": title, "task_summary": task_text or title,
                "task_source": "current_request_excerpt" if task_text else "session_title",
                "agent_name": base["agent_name"], "agent_role": base["agent_role"],
                "model": base["model"], "reasoning_effort": base["reasoning_effort"],
                "project": base["project"], "project_id": base["project_id"], "cwd": base["cwd"],
                "created_at": base["created_at"], "archived": base["archived"],
                "parent_agent_id": base["parent_agent_id"], "owner_session_id": base["owner_session_id"],
                "created_by": created.get(tid, {}).get("source"),
                **observation, "last_activity_at": last_activity,
            }
            nodes.append(node)

        existing_ids = {n["id"] for n in nodes}
        for enode in extra_nodes:
            if enode["id"] not in existing_ids:
                nodes.append(enode)
                existing_ids.add(enode["id"])

        by_id = {n["id"]: n for n in nodes}
        parents = {
            child: edge["source"]
            for child, edge in created.items()
            if edge["provenance"] == "create_thread" and by_id.get(edge["source"], {}).get("kind") == "session"
        }
        overrides, ov_warn = self._read_hierarchy_overrides()
        if ov_warn:
            result["warnings"].append(ov_warn)
        for child, parent in overrides.items():
            if by_id.get(child, {}).get("kind") == "session" and (parent is None or by_id.get(parent, {}).get("kind") == "session"):
                if parent:
                    parents[child] = parent
                else:
                    parents.pop(child, None)
        for child in list(parents):
            seen, cursor = {child}, parents[child]
            while cursor:
                if cursor in seen:
                    parents.pop(child, None)
                    result["warnings"].append("忽略循环业务关系，相关会话保持独立")
                    break
                seen.add(cursor)
                cursor = parents.get(cursor)

        edges = [
            {"source": p, "target": c, "kind": "subagent", "provenance": "native_spawn"}
            for c, p in native_parents.items() if p in by_id and c in by_id
        ]
        edges += [e for e in extra_edges if e["source"] in by_id and e["target"] in by_id]
        edges += list(created.values()) + list(collaboration.values())
        edges += [
            {"source": p, "target": c, "kind": "delegation", "provenance": "manual" if c in overrides else "created_default"}
            for c, p in parents.items()
        ]

        children_by_parent: dict[str, list[dict]] = {}
        for node in nodes:
            pid = node["parent_agent_id"]
            if pid:
                children_by_parent.setdefault(pid, []).append(node)
        for node in nodes:
            node["business_parent_id"] = parents.get(node["id"])
            node["hierarchy_mode"] = "manual" if node["id"] in overrides else "automatic"
            descendants = children_by_parent.get(node["id"], ())
            node["direct_subagent_count"] = len(descendants)
            node["direct_active_subagents"] = sum(n["status"] in ACTIVE_STATES for n in descendants)

        projects = {}
        tools = {}
        for node in nodes:
            p = projects.setdefault(
                node["project_id"],
                {"id": node["project_id"], "name": node["project"], "sessions": 0, "subagents": 0, "active": 0, "tools": set()},
            )
            p["sessions" if node["kind"] == "session" else "subagents"] += 1
            p["active"] += node["status"] in ACTIVE_STATES
            tid_tool = node.get("agent_tool") or "codex"
            p["tools"].add(tid_tool)
            meta = AGENT_TOOL_META.get(tid_tool, {"id": tid_tool, "label": tid_tool, "color": "#12776a"})
            t = tools.setdefault(
                tid_tool,
                {"id": tid_tool, "label": meta["label"], "color": meta["color"], "sessions": 0, "subagents": 0, "active": 0},
            )
            t["sessions" if node["kind"] == "session" else "subagents"] += 1
            t["active"] += node["status"] in ACTIVE_STATES
        project_list = [{**p, "tools": sorted(p["tools"])} for p in projects.values()]
        result.update(nodes=nodes, edges=edges, projects=project_list, tools=list(tools.values()))
        return result
