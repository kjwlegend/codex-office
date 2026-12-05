"""Multi-agent local data collectors (read-only) for mainstream AI coding tools.

Supports:
- Codex (~/.codex)
- Claude Code (~/.claude, ~/.config/claude)
- Gemini CLI (~/.gemini/tmp, ~/.gemini/history)
- Antigravity (~/.gemini/antigravity, ~/.gemini/antigravity-cli)
- Cursor (~/.cursor)
- OpenCode (~/.local/share/opencode)
- Oh My Pi (~/.omp/agent/sessions)
- pi (~/.pi/agent/sessions)
- DeepSeek Harness (~/.dsh/sessions)
- Grok (~/.grok/sessions, ~/.grok/logs/unified.jsonl)
- ZCode (~/.zcode/sessions, ~/.zcode/cli/exec)
- MiniMax Code (~/.minimax/v2/sqlite/runtime-state.sqlite)

All external tool databases and logs are opened strictly read-only. Only safe
metadata, token counters, status, and short redacted task excerpts (live API
only) are read. Full prompts, reasoning, commands, and outputs are never
persisted into the local index or exported snapshots.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo


AGENT_TOOL_META: dict[str, dict[str, str]] = {
    "codex": {
        "id": "codex",
        "label": "Codex",
        "short": "Codex",
        "provider": "openai",
        "color": "#10a37f",
    },
    "claude_code": {
        "id": "claude_code",
        "label": "Claude Code",
        "short": "Claude",
        "provider": "anthropic",
        "color": "#d97757",
    },
    "gemini_cli": {
        "id": "gemini_cli",
        "label": "Gemini CLI",
        "short": "Gemini",
        "provider": "google",
        "color": "#4285f4",
    },
    "antigravity": {
        "id": "antigravity",
        "label": "Antigravity",
        "short": "AGY",
        "provider": "google",
        "color": "#7c5cff",
    },
    "cursor": {
        "id": "cursor",
        "label": "Cursor",
        "short": "Cursor",
        "provider": "cursor",
        "color": "#0ea5e9",
    },
    "opencode": {
        "id": "opencode",
        "label": "OpenCode",
        "short": "OpenCode",
        "provider": "opencode",
        "color": "#f59e0b",
    },
    "oh_my_pi": {
        "id": "oh_my_pi",
        "label": "Oh My Pi",
        "short": "OMP",
        "provider": "multi",
        "color": "#ec4899",
    },
    "pi": {
        "id": "pi",
        "label": "pi",
        "short": "pi",
        "provider": "multi",
        "color": "#8b5cf6",
    },
    "deepseek_harness": {
        "id": "deepseek_harness",
        "label": "DeepSeek Harness",
        "short": "DSH",
        "provider": "deepseek",
        "color": "#2563eb",
    },
    "grok": {
        "id": "grok",
        "label": "Grok",
        "short": "Grok",
        "provider": "xai",
        "color": "#334155",
    },
    "zcode": {
        "id": "zcode",
        "label": "ZCode",
        "short": "ZCode",
        "provider": "zhipu",
        "color": "#14b8a6",
    },
    "minimax_code": {
        "id": "minimax_code",
        "label": "MiniMax Code",
        "short": "MiniMax",
        "provider": "minimax",
        "color": "#f43f5e",
    },
}

ALL_AGENT_TOOLS = tuple(AGENT_TOOL_META.keys())
MODEL_FAMILY_ORDER = ("GPT", "Claude", "Gemini", "Grok", "Step", "DeepSeek", "GLM", "Kimi", "Qwen", "MiniMax", "Other")
FRESH_SECONDS = 300

TOOL_ACTIVITY_MAP = {
    "run_command": "执行本地操作",
    "run_code": "执行本地操作",
    "bash": "执行本地操作",
    "shell": "执行本地操作",
    "terminal": "执行本地操作",
    "execute_command": "执行本地操作",
    "edit_file": "修改项目文件",
    "write_file": "修改项目文件",
    "write_to_file": "修改项目文件",
    "replace_file_content": "修改项目文件",
    "multi_replace_file_content": "修改项目文件",
    "edit": "修改项目文件",
    "write": "修改项目文件",
    "multiedit": "修改项目文件",
    "notebookedit": "修改项目文件",
    "read_file": "阅读项目源码",
    "read": "阅读项目源码",
    "view_file": "阅读项目源码",
    "view_file_outline": "阅读项目源码",
    "grep": "检索代码仓库",
    "grep_search": "检索代码仓库",
    "glob": "检索代码仓库",
    "find_by_name": "检索代码仓库",
    "search_web": "查阅资料",
    "websearch": "查阅资料",
    "webfetch": "查阅资料",
    "read_url_content": "查阅资料",
    "invoke_subagent": "调度子代理协作",
    "spawn_subagent": "调度子代理协作",
    "dispatch_task": "调度子代理协作",
    "agent": "调度子代理协作",
    "task": "调度子代理协作",
    "swarm": "多代理协同调度",
    "ask_question": "等待用户回应",
    "askuserquestion": "等待用户回应",
    "update_steps": "更新工作计划",
    "todowrite": "更新工作计划",
}


def tool_label(tool_id: str) -> str:
    return AGENT_TOOL_META.get(tool_id, {}).get("label", tool_id or "Unknown")


_GPT_RE = re.compile(r"(?:^|[-_./:])(?:gpt|o1|o3|o4|codex|chat-latest)(?:[-_./:0-9]|$)")
_STEP_RE = re.compile(r"(?:^|[-_./:])step(?=[-_.0-9]|$)")
_GLM_RE = re.compile(r"(?:^|[-_./:])(?:chat)?glm(?=[-_.0-9]|$)")


def _clean_model_for_classify(model: str) -> str:
    raw = (model or "").strip().lower()
    if "/" in raw:
        raw = raw.rsplit("/", 1)[-1]
    if ":" in raw:
        raw = raw.split(":", 1)[0]
    if raw.startswith("cursor-"):
        raw = raw[len("cursor-"):]
    return raw


def infer_model_family(model: str) -> str:
    """Classify a model identifier into one of the 10 canonical model families or Other."""
    full = (model or "").strip().lower()
    clean = _clean_model_for_classify(full)
    if not clean or clean in {"unknown", "default"}:
        return "Other"
    if any(tok in clean for tok in ("claude", "sonnet", "opus", "haiku")):
        return "Claude"
    if any(tok in clean for tok in ("gemini", "gemma")):
        return "Gemini"
    if "grok" in clean:
        return "Grok"
    if "deepseek" in clean or "deepseek" in full:
        return "DeepSeek"
    if _GLM_RE.search(clean) or "codegeex" in clean:
        return "GLM"
    if "kimi" in clean or "moonshot" in clean or "moonshot" in full:
        return "Kimi"
    if "qwen" in clean or "qwq" in clean:
        return "Qwen"
    if "minimax" in clean or "minimax" in full or clean.startswith("abab"):
        return "MiniMax"
    if _STEP_RE.search(clean) or "stepfun" in full:
        return "Step"
    if _GPT_RE.search(clean):
        return "GPT"
    return "Other"


def infer_model_provider(model: str, default: str = "unknown") -> str:
    family = infer_model_family(model)
    mapping = {
        "Claude": "anthropic",
        "Gemini": "google",
        "GPT": "openai",
        "Grok": "xai",
        "Step": "stepfun",
        "DeepSeek": "deepseek",
        "GLM": "zhipu",
        "Kimi": "moonshot",
        "Qwen": "qwen",
        "MiniMax": "minimax",
    }
    if family in mapping:
        return mapping[family]
    lower = (model or "").lower()
    if "anthropic" in lower:
        return "anthropic"
    if "google" in lower or "palm" in lower:
        return "google"
    if "openai" in lower:
        return "openai"
    if "xai" in lower:
        return "xai"
    if "zhipu" in lower or "zai" in lower:
        return "zhipu"
    if "minimax" in lower:
        return "minimax"
    return default


def infer_reasoning_effort(model: str, explicit: str = "") -> str:
    if explicit and explicit != "unknown":
        return explicit
    lower = (model or "").lower()
    for suffix, effort in (
        ("-xhigh", "xhigh"),
        ("-high", "high"),
        ("-medium", "medium"),
        ("-med", "medium"),
        ("-low", "low"),
        ("-minimal", "low"),
    ):
        if lower.endswith(suffix):
            return effort
    return "unknown"


def _brief(value: Any, length: int = 140) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = re.sub(r"\bsk-[A-Za-z0-9_-]{12,}", "[已隐藏密钥]", text)
    text = re.sub(
        r"(?i)(bearer\s+|(?:api[_ -]?key|password|secret|token)\s*[=:]\s*)[^\s,;]+",
        r"\1[已隐藏]",
        text,
    )
    return text if len(text) <= length else text[: length - 1] + "…"


def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, (int, float)):
        num = float(value)
        if num <= 0:
            return None
        if num > 100_000_000_000:
            num /= 1000.0
        try:
            return datetime.fromtimestamp(num, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _local_dims(timestamp_value: Any, tz: ZoneInfo, fallback: date) -> tuple[str, int, int, str]:
    parsed = _parse_ts(timestamp_value)
    if parsed is None:
        return fallback.isoformat(), 0, fallback.weekday(), ""
    localized = parsed.astimezone(tz)
    return (
        localized.date().isoformat(),
        localized.hour,
        localized.weekday(),
        parsed.astimezone(timezone.utc).isoformat(timespec="seconds"),
    )


def _file_uri_to_path(uri: str) -> str:
    if not uri:
        return ""
    if uri.startswith("file://"):
        parsed = urlparse(uri)
        return unquote(parsed.path or "")
    return uri


def _decode_encoded_project_dir(name: str) -> str:
    """Best-effort decode of Claude/Cursor hyphen-encoded directory names."""
    if not name or name in {"empty-window", "unknown"}:
        return "unknown"
    if name.startswith("-"):
        candidate = "/" + name[1:].replace("-", "/")
        if Path(candidate).exists():
            return candidate
        return "/" + name[1:]
    if name.startswith("Users-"):
        # Reconstruct /Users/<user>/... greedily against existing directories.
        parts = name.split("-")
        cur = Path("/")
        i = 0
        while i < len(parts):
            matched = False
            for j in range(len(parts), i, -1):
                seg = "-".join(parts[i:j])
                nxt = cur / seg
                if nxt.exists():
                    cur = nxt
                    i = j
                    matched = True
                    break
            if not matched:
                cur = cur / parts[i]
                i += 1
        return str(cur)
    return name


def _activity_for_tool_name(name: str) -> str:
    if not name:
        return "推进当前工作"
    clean = str(name).rsplit("__", 1)[-1].strip()
    mapped = TOOL_ACTIVITY_MAP.get(clean.lower())
    if mapped:
        return mapped
    return "使用工具 · " + _brief(clean, 45)


@contextmanager
def _read_sqlite(path: Path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    try:
        yield conn
    finally:
        conn.close()


def _safe_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


_GRAPH_CACHE_LOCK = threading.Lock()
_FILE_PARSE_CACHE: dict[str, tuple[tuple[int, int, int], Any]] = {}
_DB_CACHE: dict[str, tuple[tuple, Any]] = {}
_MAX_FILE_PARSE_CACHE = 4000


def clear_provider_graph_caches() -> None:
    """Clear in-memory graph parse caches (useful for tests)."""
    with _GRAPH_CACHE_LOCK:
        _FILE_PARSE_CACHE.clear()
        _DB_CACHE.clear()


def _file_sig(stat: os.stat_result) -> tuple[int, int, int]:
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def _sqlite_db_sig(path: Path) -> tuple | None:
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


def _cache_get_file(key: str, sig: tuple[int, int, int]):
    with _GRAPH_CACHE_LOCK:
        entry = _FILE_PARSE_CACHE.get(key)
        if entry is not None and entry[0] == sig:
            return entry[1]
    return None


def _cache_set_file(key: str, sig: tuple[int, int, int], value: Any) -> None:
    with _GRAPH_CACHE_LOCK:
        if len(_FILE_PARSE_CACHE) >= _MAX_FILE_PARSE_CACHE:
            # Drop oldest 25% entries (insertion-ordered dict).
            drop = _MAX_FILE_PARSE_CACHE // 4
            for old_key in list(_FILE_PARSE_CACHE.keys())[:drop]:
                _FILE_PARSE_CACHE.pop(old_key, None)
        _FILE_PARSE_CACHE[key] = (sig, value)


def _cache_get_db(key: str, sig: tuple | None):
    if sig is None:
        return None
    with _GRAPH_CACHE_LOCK:
        entry = _DB_CACHE.get(key)
        if entry is not None and entry[0] == sig:
            return entry[1]
    return None


def _cache_set_db(key: str, sig: tuple | None, value: Any) -> None:
    if sig is None:
        return
    with _GRAPH_CACHE_LOCK:
        if len(_DB_CACHE) >= 256:
            _DB_CACHE.pop(next(iter(_DB_CACHE)), None)
        _DB_CACHE[key] = (sig, value)


def _read_head_tail_lines(
    path: Path,
    head_lines: int = 30,
    tail_lines: int = 30,
    tail_bytes: int = 131072,
) -> list[bytes]:
    """Read only head and tail lines of a JSONL file without loading huge files into RAM."""
    with path.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        if size <= tail_bytes * 2:
            raw_lines = handle.readlines()
            n = len(raw_lines)
            if n <= head_lines + tail_lines:
                return raw_lines
            return raw_lines[:head_lines] + raw_lines[n - tail_lines:]

        head: list[bytes] = []
        bytes_read = 0
        for _ in range(head_lines):
            line = handle.readline(tail_bytes)
            if not line:
                break
            head.append(line)
            bytes_read += len(line)
            if bytes_read >= tail_bytes:
                break

        seek_pos = max(0, size - tail_bytes)
        handle.seek(seek_pos)
        tail_chunk = handle.read()
        tail_all = tail_chunk.splitlines()
        if seek_pos > 0 and tail_all:
            # First split fragment may begin mid-line.
            tail_all = tail_all[1:]
        return head + tail_all[-tail_lines:]


def default_agent_sources(
    codex_home: Path | None = None,
    claude_home: Path | None = None,
    gemini_home: Path | None = None,
    antigravity_home: Path | None = None,
    cursor_home: Path | None = None,
    opencode_home: Path | None = None,
    oh_my_pi_home: Path | None = None,
    pi_home: Path | None = None,
    deepseek_harness_home: Path | None = None,
    grok_home: Path | None = None,
    zcode_home: Path | None = None,
    minimax_home: Path | None = None,
    config: dict[str, Any] | None = None,
    include_others: bool = True,
) -> dict[str, list[Path]]:
    """Return discovered default root directories for each agent tool."""
    cfg_sources = (config or {}).get("agent_sources") or {}
    if not isinstance(cfg_sources, dict):
        cfg_sources = {}

    def expand_paths(explicit: Path | None, cfg_key: str, env_vars: tuple[str, ...], defaults: tuple[str, ...]) -> list[Path]:
        if explicit is not None:
            return [explicit.expanduser()]
        if cfg_key in cfg_sources and cfg_sources[cfg_key]:
            raw = cfg_sources[cfg_key]
            items = [raw] if isinstance(raw, str) else list(raw)
            return [Path(p).expanduser() for p in items if isinstance(p, str) and p]
        for env in env_vars:
            if os.environ.get(env):
                return [Path(os.environ[env]).expanduser()]
        return [Path(p).expanduser() for p in defaults]

    sources: dict[str, list[Path]] = {
        "codex": expand_paths(codex_home, "codex", ("CODEX_HOME",), ("~/.codex",)),
    }
    if not include_others:
        for tool, explicit in (
            ("claude_code", claude_home),
            ("gemini_cli", gemini_home),
            ("antigravity", antigravity_home),
            ("cursor", cursor_home),
            ("opencode", opencode_home),
            ("oh_my_pi", oh_my_pi_home),
            ("pi", pi_home),
            ("deepseek_harness", deepseek_harness_home),
            ("grok", grok_home),
            ("zcode", zcode_home),
            ("minimax_code", minimax_home),
        ):
            if explicit is not None:
                sources[tool] = [explicit.expanduser()]
        return sources

    sources["claude_code"] = expand_paths(
        claude_home, "claude_code", ("CLAUDE_CONFIG_DIR",), ("~/.claude", "~/.config/claude")
    )
    sources["gemini_cli"] = expand_paths(
        gemini_home, "gemini_cli", ("GEMINI_HOME",), ("~/.gemini",)
    )
    sources["antigravity"] = expand_paths(
        antigravity_home,
        "antigravity",
        ("ANTIGRAVITY_HOME",),
        ("~/.gemini/antigravity", "~/.gemini/antigravity-cli"),
    )
    sources["cursor"] = expand_paths(
        cursor_home, "cursor", ("CURSOR_HOME",), ("~/.cursor",)
    )
    sources["opencode"] = expand_paths(
        opencode_home, "opencode", ("OPENCODE_DATA_DIR",), ("~/.local/share/opencode",)
    )
    sources["oh_my_pi"] = [oh_my_pi_home.expanduser()] if oh_my_pi_home is not None else [Path("~/.omp").expanduser()]
    sources["pi"] = [pi_home.expanduser()] if pi_home is not None else [Path("~/.pi").expanduser()]
    sources["deepseek_harness"] = (
        [deepseek_harness_home.expanduser()] if deepseek_harness_home is not None else [Path("~/.dsh").expanduser()]
    )
    sources["grok"] = [grok_home.expanduser()] if grok_home is not None else [Path("~/.grok").expanduser()]
    sources["zcode"] = [zcode_home.expanduser()] if zcode_home is not None else [Path("~/.zcode").expanduser()]
    sources["minimax_code"] = expand_paths(
        minimax_home, "minimax_code", ("MINIMAX_CODE_HOME", "MINIMAX_HOME"), ("~/.minimax",)
    )
    return sources


# ---------------------------------------------------------------------------
# Usage Event Insertion Helper
# ---------------------------------------------------------------------------

def _insert_event(
    conn: sqlite3.Connection,
    *,
    file_path: str,
    line_no: int,
    timestamp: str,
    day: str,
    local_hour: int,
    weekday: int,
    cwd: str,
    model: str,
    session_id: str,
    originator: str,
    source_surface: str,
    cli_version: str,
    reasoning_effort: str,
    agent_type: str,
    agent_nickname: str,
    model_provider: str,
    agent_tool: str,
    input_tokens: int,
    cached_input_tokens: int,
    cache_write_input_tokens: int,
    output_tokens: int,
    reasoning_output_tokens: int,
    total_tokens: int,
    context_window: int | None = None,
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO usage_events (
            file_path, line_no, timestamp, day, local_hour, weekday, cwd, model,
            session_id, originator, source_surface, cli_version,
            reasoning_effort, agent_type, agent_nickname, model_provider, agent_tool,
            input_tokens, cached_input_tokens, cache_write_input_tokens,
            output_tokens, reasoning_output_tokens, total_tokens, context_window
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            file_path,
            line_no,
            timestamp,
            day,
            local_hour,
            weekday,
            cwd or "unknown",
            model or "unknown",
            session_id or "",
            originator or agent_tool,
            source_surface or "unknown",
            cli_version or "unknown",
            reasoning_effort or "unknown",
            agent_type or "main",
            agent_nickname or "",
            model_provider or "unknown",
            agent_tool,
            input_tokens,
            cached_input_tokens,
            cache_write_input_tokens,
            output_tokens,
            reasoning_output_tokens,
            total_tokens,
            context_window,
        ),
    )


def _file_unchanged(conn: sqlite3.Connection, path: Path, scan_version: int) -> tuple[bool, os.stat_result]:
    stat = path.stat()
    stored = conn.execute("SELECT * FROM files WHERE path = ?", (str(path),)).fetchone()
    unchanged = (
        stored is not None
        and stored["scan_version"] == scan_version
        and stored["inode"] == stat.st_ino
        and stored["size"] == stat.st_size
        and stored["mtime_ns"] == stat.st_mtime_ns
    )
    return unchanged, stat


def _save_file_record(
    conn: sqlite3.Connection,
    path: Path,
    stat: os.stat_result,
    offset: int,
    line_no: int,
    state: dict[str, Any],
    scan_version: int,
) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO files
            (path, inode, size, mtime_ns, offset, line_no, state_json, scan_version)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            str(path),
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            offset,
            line_no,
            json.dumps(state, separators=(",", ":")),
            scan_version,
        ),
    )


# ---------------------------------------------------------------------------
# 1. Claude Code Scanner & Graph Collector
# ---------------------------------------------------------------------------

def _discover_claude_files(roots: list[Path]) -> list[Path]:
    found: set[Path] = set()
    for root in roots:
        proj = root / "projects"
        if not proj.exists():
            continue
        for dirpath, _, filenames in os.walk(proj):
            base = Path(dirpath)
            for name in filenames:
                if name.endswith(".jsonl"):
                    found.add(base / name)
    return sorted(found)


def _claude_subagent_meta(path: Path) -> tuple[bool, str, str]:
    """Return (is_subagent, parent_session_id, nickname)."""
    if path.parent.name == "subagents":
        parent_id = path.parent.parent.name
        meta_path = path.with_suffix(".meta.json")
        nickname = path.stem
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                nickname = str(meta.get("agentType") or meta.get("name") or nickname)
            except (OSError, ValueError):
                pass
        return True, parent_id, nickname
    return False, "", ""


def scan_claude_file(
    conn: sqlite3.Connection, path: Path, tz: ZoneInfo, scan_version: int
) -> tuple[bool, int, int, int]:
    unchanged, stat = _file_unchanged(conn, path, scan_version)
    if unchanged:
        return False, 0, 0, 0

    path_text = str(path)
    conn.execute("DELETE FROM usage_events WHERE file_path = ?", (path_text,))
    is_subagent, parent_session_id, meta_nick = _claude_subagent_meta(path)
    encoded_dir = path.parent.parent.parent.name if is_subagent else path.parent.name
    fallback_cwd = _decode_encoded_project_dir(encoded_dir)
    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz).date()

    # Deduplicate streaming chunks by message.id (or requestId), keeping the final/largest snapshot.
    by_msg: dict[str, tuple[int, dict[str, Any]]] = {}
    session_cwd = fallback_cwd
    session_id = path.stem
    cli_version = "unknown"
    invalid = 0
    bytes_read = 0
    line_no = 0

    with path.open("rb") as handle:
        for raw in handle:
            line_no += 1
            bytes_read += len(raw)
            if b'"usage"' not in raw and b'"cwd"' not in raw and b'"sessionId"' not in raw:
                continue
            try:
                rec = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                invalid += 1
                continue
            if not isinstance(rec, dict):
                continue
            if rec.get("cwd"):
                session_cwd = str(rec["cwd"])
            if rec.get("sessionId"):
                session_id = str(rec["sessionId"])
            if rec.get("version"):
                cli_version = str(rec["version"])
            msg = rec.get("message")
            if not isinstance(msg, dict):
                continue
            usage = msg.get("usage")
            if not isinstance(usage, dict):
                continue
            raw_in = _safe_int(usage.get("input_tokens"))
            cache_read = _safe_int(usage.get("cache_read_input_tokens"))
            cache_write = _safe_int(usage.get("cache_creation_input_tokens"))
            out = _safe_int(usage.get("output_tokens"))
            total_in = raw_in + cache_read + cache_write
            total = total_in + out
            if total <= 0:
                continue
            msg_id = str(msg.get("id") or rec.get("requestId") or f"line-{line_no}")
            sidechain = is_subagent or bool(rec.get("isSidechain"))
            nick = str(rec.get("agentId") or meta_nick or "")
            model = str(msg.get("model") or rec.get("model") or "unknown")
            content = msg.get("content")
            has_thinking = isinstance(content, list) and any(
                isinstance(c, dict) and c.get("type") == "thinking" for c in content
            )
            entry = {
                "timestamp": rec.get("timestamp") or "",
                "cwd": str(rec.get("cwd") or session_cwd or fallback_cwd),
                "model": model,
                "session_id": f"claude:{session_id}" + (f":{path.stem}" if is_subagent else ""),
                "cli_version": str(rec.get("version") or cli_version),
                "reasoning_effort": "high" if has_thinking else "unknown",
                "agent_type": "subagent" if sidechain else "main",
                "agent_nickname": nick,
                "input_tokens": total_in,
                "cached_input_tokens": cache_read,
                "cache_write_input_tokens": cache_write,
                "output_tokens": out,
                "reasoning_output_tokens": 0,
                "total_tokens": total,
            }
            prev = by_msg.get(msg_id)
            if prev is None or entry["total_tokens"] >= prev[1]["total_tokens"]:
                by_msg[msg_id] = (line_no, entry)

    events = 0
    for ln, entry in sorted(by_msg.values(), key=lambda x: x[0]):
        day, local_hour, weekday, ts_norm = _local_dims(entry["timestamp"], tz, fallback_day)
        _insert_event(
            conn,
            file_path=path_text,
            line_no=ln,
            timestamp=ts_norm or str(entry["timestamp"]),
            day=day,
            local_hour=local_hour,
            weekday=weekday,
            cwd=entry["cwd"],
            model=entry["model"],
            session_id=entry["session_id"],
            originator="claude-code",
            source_surface="cli",
            cli_version=entry["cli_version"],
            reasoning_effort=entry["reasoning_effort"],
            agent_type=entry["agent_type"],
            agent_nickname=entry["agent_nickname"],
            model_provider=infer_model_provider(entry["model"], "anthropic"),
            agent_tool="claude_code",
            input_tokens=entry["input_tokens"],
            cached_input_tokens=entry["cached_input_tokens"],
            cache_write_input_tokens=entry["cache_write_input_tokens"],
            output_tokens=entry["output_tokens"],
            reasoning_output_tokens=entry["reasoning_output_tokens"],
            total_tokens=entry["total_tokens"],
        )
        events += 1

    _save_file_record(
        conn,
        path,
        stat,
        stat.st_size,
        line_no,
        {"tool": "claude_code", "session_id": session_id, "parent_id": parent_session_id},
        scan_version,
    )
    return True, events, invalid, bytes_read


def collect_claude_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    files = _discover_claude_files(roots)
    # Limit graph inspection to files active within the last 30 days (up to 150 most recent) for fast polling.
    recent_files = sorted(
        (p for p in files if p.exists()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:150]

    for path in recent_files:
        try:
            stat = path.stat()
        except OSError:
            continue
        cache_key = f"claude:{path}"
        sig = _file_sig(stat)
        parsed = _cache_get_file(cache_key, sig)
        if parsed is None:
            is_subagent, parent_raw_id, meta_nick = _claude_subagent_meta(path)
            encoded_dir = path.parent.parent.parent.name if is_subagent else path.parent.name
            cwd = _decode_encoded_project_dir(encoded_dir)
            session_id = path.stem
            model = "unknown"
            first_user = ""
            last_user = ""
            last_activity = "尚无活动记录"
            last_ts = stat.st_mtime
            created_ts = stat.st_mtime
            last_role = ""
            last_stop_reason = ""
            last_tool_name = ""
            has_thinking = False
            is_sidechain = is_subagent
            agent_nick = meta_nick

            try:
                sample_lines = _read_head_tail_lines(path, head_lines=30, tail_lines=30)
            except OSError:
                continue

            for raw_line in sample_lines:
                try:
                    rec = json.loads(raw_line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("cwd"):
                    cwd = str(rec["cwd"])
                if rec.get("sessionId"):
                    session_id = str(rec["sessionId"])
                if rec.get("isSidechain"):
                    is_sidechain = True
                if rec.get("agentId") and not agent_nick:
                    agent_nick = str(rec["agentId"])
                ts = _parse_ts(rec.get("timestamp"))
                if ts:
                    ts_sec = ts.timestamp()
                    created_ts = min(created_ts, ts_sec)
                    last_ts = max(last_ts, ts_sec)
                rtype = rec.get("type")
                msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
                if msg.get("model"):
                    model = str(msg["model"])
                if rtype == "user" or msg.get("role") == "user":
                    last_role = "user"
                    content = msg.get("content")
                    text = ""
                    if isinstance(content, str):
                        text = content
                    elif isinstance(content, list):
                        text = " ".join(
                            str(c.get("text") or "")
                            for c in content
                            if isinstance(c, dict) and c.get("type") == "text"
                        )
                    text = _brief(text, 140)
                    if text and not first_user:
                        first_user = text
                    if text:
                        last_user = text
                elif rtype == "assistant" or msg.get("role") == "assistant":
                    last_role = "assistant"
                    last_stop_reason = str(msg.get("stop_reason") or "")
                    content = msg.get("content")
                    if isinstance(content, list):
                        for block in content:
                            if not isinstance(block, dict):
                                continue
                            btype = block.get("type")
                            if btype == "thinking":
                                has_thinking = True
                            elif btype == "tool_use":
                                last_tool_name = str(block.get("name") or "")
                                last_activity = _activity_for_tool_name(last_tool_name)
                            elif btype == "text" and not last_tool_name:
                                last_activity = "整理工作结果"

            parsed = {
                "is_subagent": is_subagent,
                "parent_raw_id": parent_raw_id,
                "cwd": cwd,
                "session_id": session_id,
                "model": model,
                "first_user": first_user,
                "last_user": last_user,
                "last_activity": last_activity,
                "last_ts": last_ts,
                "created_ts": created_ts,
                "last_role": last_role,
                "last_stop_reason": last_stop_reason,
                "last_tool_name": last_tool_name,
                "has_thinking": has_thinking,
                "is_sidechain": is_sidechain,
                "agent_nick": agent_nick,
            }
            _cache_set_file(cache_key, sig, parsed)

        is_subagent = parsed["is_subagent"]
        parent_raw_id = parsed["parent_raw_id"]
        cwd = parsed["cwd"]
        session_id = parsed["session_id"]
        model = parsed["model"]
        first_user = parsed["first_user"]
        last_user = parsed["last_user"]
        last_activity = parsed["last_activity"]
        last_ts = parsed["last_ts"]
        created_ts = parsed["created_ts"]
        last_role = parsed["last_role"]
        last_stop_reason = parsed["last_stop_reason"]
        last_tool_name = parsed["last_tool_name"]
        has_thinking = parsed["has_thinking"]
        is_sidechain = parsed["is_sidechain"]
        agent_nick = parsed["agent_nick"]

        age = now - last_ts
        if last_stop_reason == "end_turn":
            status = "idle"
            reason = "Claude Code 本轮已回复结束；不代表整个项目完成"
        elif age <= FRESH_SECONDS and (last_role == "user" or last_stop_reason == "tool_use"):
            if last_tool_name.lower() in {"askuserquestion", "ask_question"}:
                status = "waiting_user"
                last_activity = "等待用户回应"
                reason = "最近 5 分钟内 Claude Code 等待用户确认"
            elif last_tool_name.lower() in {"agent", "task"}:
                status = "waiting_agents"
                last_activity = "等待其他代理返回"
                reason = "最近 5 分钟内 Claude Code 正在等待子代理返回"
            else:
                status = "working"
                reason = "最近 5 分钟内 Claude Code 有活跃回合记录"
        elif last_stop_reason == "tool_use" and age > FRESH_SECONDS:
            status = "unknown"
            reason = "未结束记录已超过 5 分钟；无法确认是否仍在运行"
        else:
            status = "idle"
            reason = "最新本地会话记录；本轮结束不等于项目完成"

        node_id = f"claude:{session_id}" + (f":{path.stem}" if is_subagent else "")
        parent_id = f"claude:{parent_raw_id}" if is_subagent and parent_raw_id else None
        project_name, project_path = resolver.resolve(cwd)
        title = _brief(first_user or f"Claude Code · {project_name}", 180)
        excerpt = _brief(last_user or title, 140) if include_task_excerpt else title

        nodes.append(
            {
                "id": node_id,
                "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                "kind": "subagent" if is_sidechain else "session",
                "agent_tool": "claude_code",
                "agent_tool_label": "Claude Code",
                "title": title,
                "task_summary": excerpt or title,
                "task_source": "current_request_excerpt" if include_task_excerpt and last_user else "session_title",
                "agent_name": _brief(agent_nick or ("Claude Subagent" if is_sidechain else "Claude Code"), 45),
                "agent_role": "subagent" if is_sidechain else "default",
                "model": _brief(model, 60),
                "reasoning_effort": "high" if has_thinking else "unknown",
                "project": project_name,
                "project_id": project_path,
                "cwd": cwd,
                "created_at": created_ts,
                "archived": False,
                "parent_agent_id": parent_id,
                "owner_session_id": parent_id if is_subagent else node_id,
                "created_by": None,
                "status": status,
                "status_label": _status_label(status),
                "status_reason": reason,
                "last_activity_at": last_ts,
                "current_activity": last_activity,
                "turn_status": last_stop_reason or None,
                "status_source": "claude_local_transcript",
            }
        )
        if parent_id:
            edges.append(
                {"source": parent_id, "target": node_id, "kind": "subagent", "provenance": "native_spawn"}
            )
    return nodes, edges


# ---------------------------------------------------------------------------
# 2. Gemini CLI Scanner & Graph Collector
# ---------------------------------------------------------------------------

def _gemini_project_map(gemini_root: Path) -> dict[str, str]:
    """Map Gemini CLI project hashes / directory names to real project paths."""
    mapping: dict[str, str] = {}
    projects_file = gemini_root / "projects.json"
    if projects_file.is_file():
        try:
            data = json.loads(projects_file.read_text(encoding="utf-8"))
            projects = data.get("projects") if isinstance(data, dict) else None
            if isinstance(projects, dict):
                for proj_path, name in projects.items():
                    h = hashlib.sha256(str(proj_path).encode("utf-8")).hexdigest()
                    mapping[h] = str(proj_path)
                    if isinstance(name, str) and name:
                        mapping[name] = str(proj_path)
        except (OSError, ValueError):
            pass
    tmp_dir = gemini_root / "tmp"
    if tmp_dir.is_dir():
        for child in tmp_dir.iterdir():
            if not child.is_dir():
                continue
            root_marker = child / ".project_root"
            if root_marker.is_file():
                try:
                    val = root_marker.read_text(encoding="utf-8").strip()
                    if val:
                        mapping[child.name] = val
                except OSError:
                    pass
    return mapping


def _discover_gemini_files(roots: list[Path]) -> list[tuple[Path, Path]]:
    """Return list of (gemini_root, session_file)."""
    found: list[tuple[Path, Path]] = []
    seen: set[Path] = set()
    for root in roots:
        for sub in (root / "tmp", root / "history"):
            if not sub.exists():
                continue
            for dirpath, _, filenames in os.walk(sub):
                base = Path(dirpath)
                if base.name != "chats" and "chats" not in base.parts:
                    continue
                for name in filenames:
                    if not (name.endswith(".json") or name.endswith(".jsonl")):
                        continue
                    if name == "logs.json":
                        continue
                    p = base / name
                    if p not in seen:
                        seen.add(p)
                        found.append((root, p))
    return sorted(found, key=lambda x: str(x[1]))


def _extract_gemini_messages(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse either a single JSON session object or JSONL stream from Gemini CLI."""
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if not text:
        return {}, []
    if path.suffix == ".jsonl":
        meta: dict[str, Any] = {}
        msgs: list[dict[str, Any]] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            if "messages" in obj and isinstance(obj["messages"], list):
                meta.update(obj)
                msgs.extend(m for m in obj["messages"] if isinstance(m, dict))
            else:
                if "sessionId" in obj and not meta.get("sessionId"):
                    meta["sessionId"] = obj["sessionId"]
                if "projectHash" in obj and not meta.get("projectHash"):
                    meta["projectHash"] = obj["projectHash"]
                if "cwd" in obj and not meta.get("cwd"):
                    meta["cwd"] = obj["cwd"]
                msgs.append(obj)
        return meta, msgs
    data = json.loads(text)
    if isinstance(data, dict):
        raw_msgs = data.get("messages")
        return data, [m for m in raw_msgs if isinstance(m, dict)] if isinstance(raw_msgs, list) else []
    if isinstance(data, list):
        return {}, [m for m in data if isinstance(m, dict)]
    return {}, []


def scan_gemini_file(
    conn: sqlite3.Connection,
    gemini_root: Path,
    path: Path,
    proj_map: dict[str, str],
    tz: ZoneInfo,
    scan_version: int,
) -> tuple[bool, int, int, int]:
    unchanged, stat = _file_unchanged(conn, path, scan_version)
    if unchanged:
        return False, 0, 0, 0

    path_text = str(path)
    conn.execute("DELETE FROM usage_events WHERE file_path = ?", (path_text,))
    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz).date()
    try:
        meta, messages = _extract_gemini_messages(path)
    except (OSError, ValueError):
        return True, 0, 1, stat.st_size

    project_hash = str(meta.get("projectHash") or path.parent.parent.name)
    cwd = str(
        meta.get("cwd")
        or meta.get("projectRoot")
        or proj_map.get(project_hash)
        or project_hash
        or "unknown"
    )
    session_id = f"gemini:{meta.get('sessionId') or path.stem}"
    default_model = str(meta.get("model") or "gemini-2.5-pro")
    events = 0

    for idx, msg in enumerate(messages, 1):
        mtype = str(msg.get("type") or msg.get("role") or "").lower()
        if mtype not in {"gemini", "model", "assistant"}:
            continue
        tokens = msg.get("tokens") or msg.get("usageMetadata") or msg.get("usage")
        if not isinstance(tokens, dict):
            continue
        raw_input = _safe_int(tokens.get("input") or tokens.get("promptTokenCount") or tokens.get("input_tokens"))
        cached = _safe_int(tokens.get("cached") or tokens.get("cachedContentTokenCount") or tokens.get("cached_input_tokens"))
        raw_output = _safe_int(tokens.get("output") or tokens.get("candidatesTokenCount") or tokens.get("output_tokens"))
        thoughts = _safe_int(tokens.get("thoughts") or tokens.get("thoughtsTokenCount") or tokens.get("reasoning_output_tokens"))
        tool_toks = _safe_int(tokens.get("tool") or tokens.get("toolUsePromptTokenCount"))
        # Gemini CLI `input` includes cached prompt tokens unless raw_input < cached.
        input_tokens = max(raw_input, cached) + tool_toks if raw_input >= cached else raw_input + cached + tool_toks
        output_tokens = raw_output + thoughts
        total_tokens = _safe_int(tokens.get("total") or tokens.get("totalTokenCount"))
        if total_tokens < input_tokens + output_tokens:
            total_tokens = input_tokens + output_tokens
        if total_tokens <= 0:
            continue

        model = str(msg.get("model") or default_model)
        ts_val = msg.get("timestamp") or meta.get("lastUpdated") or meta.get("startTime")
        day, local_hour, weekday, ts_norm = _local_dims(ts_val, tz, fallback_day)
        _insert_event(
            conn,
            file_path=path_text,
            line_no=idx,
            timestamp=ts_norm,
            day=day,
            local_hour=local_hour,
            weekday=weekday,
            cwd=cwd,
            model=model,
            session_id=session_id,
            originator="gemini-cli",
            source_surface="cli",
            cli_version=str(meta.get("cliVersion") or "unknown"),
            reasoning_effort=infer_reasoning_effort(model, "high" if thoughts > 0 else "unknown"),
            agent_type="main",
            agent_nickname="",
            model_provider=infer_model_provider(model, "google"),
            agent_tool="gemini_cli",
            input_tokens=input_tokens,
            cached_input_tokens=min(cached, input_tokens),
            cache_write_input_tokens=0,
            output_tokens=output_tokens,
            reasoning_output_tokens=thoughts,
            total_tokens=total_tokens,
        )
        events += 1

    _save_file_record(
        conn, path, stat, stat.st_size, len(messages), {"tool": "gemini_cli", "session_id": session_id}, scan_version
    )
    return True, events, 0, stat.st_size


def collect_gemini_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    pairs = _discover_gemini_files(roots)
    proj_maps = {r: _gemini_project_map(r) for r in roots}
    recent = sorted(pairs, key=lambda pair: pair[1].stat().st_mtime, reverse=True)[:120]

    for root, path in recent:
        try:
            stat = path.stat()
        except OSError:
            continue
        cache_key = f"gemini:{path}"
        sig = _file_sig(stat)
        parsed = _cache_get_file(cache_key, sig)
        if parsed is None:
            try:
                meta, messages = _extract_gemini_messages(path)
            except (OSError, ValueError):
                continue
            if not messages:
                _cache_set_file(cache_key, sig, {"empty": True})
                continue
            project_hash = str(meta.get("projectHash") or path.parent.parent.name)
            model = str(meta.get("model") or "gemini-2.5-pro")
            first_user = ""
            last_user = ""
            last_activity = "整理工作结果"
            last_type = ""
            for msg in messages:
                mtype = str(msg.get("type") or msg.get("role") or "").lower()
                last_type = mtype
                if msg.get("model"):
                    model = str(msg["model"])
                content = msg.get("content")
                if isinstance(content, list):
                    content = " ".join(str(c.get("text") or "") if isinstance(c, dict) else str(c) for c in content)
                if mtype == "user":
                    txt = _brief(content, 140)
                    if txt and not first_user:
                        first_user = txt
                    if txt:
                        last_user = txt
                elif mtype in {"gemini", "model", "assistant"}:
                    tool_calls = msg.get("toolCalls") or msg.get("tool_calls") or []
                    if isinstance(tool_calls, list) and tool_calls:
                        last_tc = tool_calls[-1]
                        tname = last_tc.get("name") if isinstance(last_tc, dict) else ""
                        last_activity = _activity_for_tool_name(str(tname))
                    else:
                        last_activity = "整理工作结果"

            created_dt = _parse_ts(meta.get("startTime"))
            updated_dt = _parse_ts(meta.get("lastUpdated")) or _parse_ts(messages[-1].get("timestamp"))
            created_ts = created_dt.timestamp() if created_dt else stat.st_mtime
            last_ts = updated_dt.timestamp() if updated_dt else stat.st_mtime
            has_active_tool = any(
                isinstance(tc, dict) and tc.get("status") in {"scheduled", "executing", "validating"}
                for tc in (messages[-1].get("toolCalls") or [])
            )
            parsed = {
                "empty": False,
                "project_hash": project_hash,
                "meta_cwd": meta.get("cwd") or meta.get("projectRoot") or "",
                "session_id": meta.get("sessionId") or path.stem,
                "summary": meta.get("summary") or "",
                "model": model,
                "first_user": first_user,
                "last_user": last_user,
                "last_activity": last_activity,
                "last_type": last_type,
                "has_active_tool": has_active_tool,
                "created_ts": created_ts,
                "last_ts": last_ts,
            }
            _cache_set_file(cache_key, sig, parsed)

        if parsed.get("empty"):
            continue
        project_hash = parsed["project_hash"]
        cwd = str(parsed["meta_cwd"] or proj_maps.get(root, {}).get(project_hash) or project_hash or "unknown")
        node_id = f"gemini:{parsed['session_id']}"
        model = parsed["model"]
        first_user = parsed["first_user"]
        last_user = parsed["last_user"]
        last_activity = parsed["last_activity"]
        last_type = parsed["last_type"]
        created_ts = parsed["created_ts"]
        last_ts = parsed["last_ts"]
        age = now - last_ts

        if last_type == "user" and age <= FRESH_SECONDS:
            status = "working"
            reason = "最近 5 分钟内 Gemini CLI 有活跃请求"
        elif age <= FRESH_SECONDS and parsed["has_active_tool"]:
            status = "working"
            reason = "最近 5 分钟内 Gemini CLI 正在执行工具"
        else:
            status = "idle"
            reason = "Gemini CLI 最新本地会话记录；本轮结束不等于项目完成"

        project_name, project_path = resolver.resolve(cwd)
        title = _brief(parsed["summary"] or first_user or f"Gemini CLI · {project_name}", 180)
        excerpt = _brief(last_user or title, 140) if include_task_excerpt else title
        nodes.append(
            {
                "id": node_id,
                "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                "kind": "session",
                "agent_tool": "gemini_cli",
                "agent_tool_label": "Gemini CLI",
                "title": title,
                "task_summary": excerpt or title,
                "task_source": "current_request_excerpt" if include_task_excerpt and last_user else "session_title",
                "agent_name": "Gemini CLI",
                "agent_role": "default",
                "model": _brief(model, 60),
                "reasoning_effort": infer_reasoning_effort(model),
                "project": project_name,
                "project_id": project_path,
                "cwd": cwd,
                "created_at": created_ts,
                "archived": False,
                "parent_agent_id": None,
                "owner_session_id": node_id,
                "created_by": None,
                "status": status,
                "status_label": _status_label(status),
                "status_reason": reason,
                "last_activity_at": last_ts,
                "current_activity": last_activity,
                "turn_status": None,
                "status_source": "gemini_cli_session",
            }
        )
    return nodes, edges


# ---------------------------------------------------------------------------
# 3. Antigravity (IDE & CLI) Scanner & Graph Collector
# ---------------------------------------------------------------------------

def _load_antigravity_summaries(root: Path) -> dict[str, dict[str, Any]]:
    summaries: dict[str, dict[str, Any]] = {}
    db = root / "conversation_summaries.db"
    if not db.is_file():
        return summaries
    cache_key = f"agy_summaries:{db}"
    sig = _sqlite_db_sig(db)
    cached = _cache_get_db(cache_key, sig)
    if cached is not None:
        return cached
    try:
        with _read_sqlite(db) as conn:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(conversation_summaries)")}
            wanted = [
                "conversation_id",
                "title",
                "step_count",
                "last_modified_time",
                "workspace_uris",
                "status",
                "source",
                "project_id",
                "agent_name",
                "parent_conversation_id",
                "nesting_depth",
                "not_fully_idle",
                "killed",
                "last_user_input_time",
            ]
            selected = [c for c in wanted if c in cols]
            if "conversation_id" not in selected:
                return summaries
            for row in conn.execute("SELECT " + ",".join(selected) + " FROM conversation_summaries"):
                item = dict(row)
                cid = str(item["conversation_id"])
                cwd = "unknown"
                raw_uris = item.get("workspace_uris") or ""
                try:
                    parsed_uris = json.loads(raw_uris) if isinstance(raw_uris, str) and raw_uris.startswith("[") else []
                    if parsed_uris and isinstance(parsed_uris[0], str):
                        cwd = _file_uri_to_path(parsed_uris[0]) or "unknown"
                except ValueError:
                    pass
                item["cwd"] = cwd
                summaries[cid] = item
            # Also check conversation_parents table if present
            has_parents = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='conversation_parents'"
            ).fetchone()
            if has_parents:
                for prow in conn.execute("SELECT conversation_id, parent_id FROM conversation_parents"):
                    cid = str(prow["conversation_id"])
                    if cid in summaries and not summaries[cid].get("parent_conversation_id"):
                        summaries[cid]["parent_conversation_id"] = str(prow["parent_id"])
        _cache_set_db(cache_key, sig, summaries)
    except (OSError, sqlite3.Error):
        pass
    return summaries


def _discover_antigravity_transcripts(roots: list[Path]) -> list[tuple[Path, str, Path]]:
    found: list[tuple[Path, str, Path]] = []
    seen: set[Path] = set()
    for root in roots:
        brain = root / "brain"
        if not brain.is_dir():
            continue
        for conv_dir in sorted(brain.iterdir()):
            if not conv_dir.is_dir():
                continue
            tf = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
            if tf.is_file() and tf not in seen:
                seen.add(tf)
                found.append((root, conv_dir.name, tf))
    return found


def scan_antigravity_file(
    conn: sqlite3.Connection,
    root: Path,
    conv_id: str,
    path: Path,
    summary: dict[str, Any],
    tz: ZoneInfo,
    scan_version: int,
) -> tuple[bool, int, int, int]:
    stat = path.stat()
    path_text = str(path)
    stored = conn.execute("SELECT * FROM files WHERE path = ?", (path_text,)).fetchone()
    unchanged = (
        stored is not None
        and stored["scan_version"] == scan_version
        and stored["inode"] == stat.st_ino
        and stored["size"] == stat.st_size
        and stored["mtime_ns"] == stat.st_mtime_ns
    )
    if unchanged:
        return False, 0, 0, 0

    append_only = (
        stored is not None
        and stored["scan_version"] == scan_version
        and stored["inode"] == stat.st_ino
        and stat.st_size >= stored["offset"]
    )
    if append_only:
        offset = int(stored["offset"])
        line_no = int(stored["line_no"])
        state = json.loads(stored["state_json"])
    else:
        conn.execute("DELETE FROM usage_events WHERE file_path = ?", (path_text,))
        offset = 0
        line_no = 0
        state = {"tool": "antigravity", "model": "unknown"}

    cwd = str(summary.get("cwd") or "unknown")
    parent_cid = str(summary.get("parent_conversation_id") or "")
    nesting_depth = _safe_int(summary.get("nesting_depth"))
    agent_type = "subagent" if (parent_cid or nesting_depth > 0) else "main"
    agent_nick = str(summary.get("agent_name") or "")
    is_cli = "cli" in root.name.lower() or "CLI" in str(summary.get("source") or "")
    source_surface = "cli" if is_cli else "ide"
    originator = "antigravity-cli" if is_cli else "antigravity"
    session_id = f"agy:{conv_id}"
    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz).date()

    events = 0
    invalid = 0
    bytes_read = 0

    with path.open("rb") as handle:
        handle.seek(offset)
        while True:
            line_start = handle.tell()
            raw = handle.readline()
            if not raw:
                break
            if not raw.endswith(b"\n"):
                handle.seek(line_start)
                break
            line_no += 1
            bytes_read += len(raw)
            if b'"PLANNER_RESPONSE"' not in raw and b'"input_tokens"' not in raw:
                continue
            try:
                rec = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                invalid += 1
                continue
            if not isinstance(rec, dict):
                continue
            if rec.get("type") != "PLANNER_RESPONSE":
                continue
            raw_in = _safe_int(rec.get("input_tokens"))
            cache_read = _safe_int(rec.get("cache_read_tokens"))
            cache_write = _safe_int(rec.get("cache_write_tokens"))
            out = _safe_int(rec.get("output_tokens"))
            # Antigravity `input_tokens` is uncached input; `cache_read_tokens` is additive.
            total_in = raw_in + cache_read + cache_write
            total = total_in + out
            if total <= 0:
                continue
            model = str(rec.get("model") or state.get("model") or "unknown")
            state["model"] = model
            has_thinking = bool(rec.get("thinking"))
            effort = infer_reasoning_effort(model, "high" if has_thinking else "unknown")
            day, local_hour, weekday, ts_norm = _local_dims(rec.get("created_at"), tz, fallback_day)
            _insert_event(
                conn,
                file_path=path_text,
                line_no=line_no,
                timestamp=ts_norm or str(rec.get("created_at") or ""),
                day=day,
                local_hour=local_hour,
                weekday=weekday,
                cwd=cwd,
                model=model,
                session_id=session_id,
                originator=originator,
                source_surface=source_surface,
                cli_version="antigravity",
                reasoning_effort=effort,
                agent_type=agent_type,
                agent_nickname=agent_nick,
                model_provider=infer_model_provider(model, "google"),
                agent_tool="antigravity",
                input_tokens=total_in,
                cached_input_tokens=cache_read,
                cache_write_input_tokens=cache_write,
                output_tokens=out,
                reasoning_output_tokens=0,
                total_tokens=total,
            )
            events += 1
        final_offset = handle.tell()

    _save_file_record(conn, path, stat, final_offset, line_no, state, scan_version)
    return True, events, invalid, bytes_read


def collect_antigravity_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_cids: set[str] = set()

    for root in roots:
        if not root.exists():
            continue
        summaries = _load_antigravity_summaries(root)
        brain = root / "brain"
        all_cids = set(summaries.keys())
        if brain.is_dir():
            for d in brain.iterdir():
                if d.is_dir() and (d / ".system_generated" / "logs" / "transcript.jsonl").is_file():
                    all_cids.add(d.name)

        for cid in sorted(all_cids):
            if cid in seen_cids:
                continue
            seen_cids.add(cid)
            summary = summaries.get(cid, {})
            tf = brain / cid / ".system_generated" / "logs" / "transcript.jsonl"
            model = "unknown"
            last_activity = "推进当前工作"
            last_user = ""
            first_user = ""
            created_ts = 0.0
            last_ts = 0.0
            last_step_status = ""
            last_tool_name = ""
            subagent_children: list[str] = []

            if tf.is_file():
                try:
                    tstat = tf.stat()
                    tkey = f"agy_tf:{tf}"
                    tsig = _file_sig(tstat)
                    tparsed = _cache_get_file(tkey, tsig)
                    if tparsed is None:
                        t_last_ts = tstat.st_mtime
                        t_created_ts = 0.0
                        t_model = "unknown"
                        t_last_activity = "推进当前工作"
                        t_first_user = ""
                        t_last_user = ""
                        t_last_step_status = ""
                        t_last_tool_name = ""
                        for raw_line in _read_head_tail_lines(tf, head_lines=15, tail_lines=25):
                            try:
                                rec = json.loads(raw_line)
                            except (ValueError, UnicodeDecodeError):
                                continue
                            if not isinstance(rec, dict):
                                continue
                            dt = _parse_ts(rec.get("created_at"))
                            if dt:
                                sec = dt.timestamp()
                                t_created_ts = sec if not t_created_ts else min(t_created_ts, sec)
                                t_last_ts = max(t_last_ts, sec)
                            if rec.get("model"):
                                t_model = str(rec["model"])
                            rtype = rec.get("type")
                            if rtype == "USER_INPUT":
                                txt = _brief(rec.get("content") or "", 140)
                                if txt and not t_first_user:
                                    t_first_user = txt
                                if txt:
                                    t_last_user = txt
                            elif rtype == "PLANNER_RESPONSE":
                                t_last_step_status = str(rec.get("status") or "")
                                tcs = rec.get("tool_calls") or []
                                if isinstance(tcs, list) and tcs:
                                    last_tc = tcs[-1]
                                    if isinstance(last_tc, dict):
                                        t_last_tool_name = str(last_tc.get("name") or "")
                                        t_last_activity = _activity_for_tool_name(t_last_tool_name)
                                else:
                                    t_last_activity = "整理工作结果"
                        tparsed = {
                            "model": t_model,
                            "last_activity": t_last_activity,
                            "last_user": t_last_user,
                            "first_user": t_first_user,
                            "created_ts": t_created_ts,
                            "last_ts": t_last_ts,
                            "last_step_status": t_last_step_status,
                            "last_tool_name": t_last_tool_name,
                        }
                        _cache_set_file(tkey, tsig, tparsed)
                    model = tparsed["model"]
                    last_activity = tparsed["last_activity"]
                    last_user = tparsed["last_user"]
                    first_user = tparsed["first_user"]
                    created_ts = tparsed["created_ts"]
                    last_ts = tparsed["last_ts"]
                    last_step_status = tparsed["last_step_status"]
                    last_tool_name = tparsed["last_tool_name"]
                except OSError:
                    pass

            mod_dt = _parse_ts(summary.get("last_modified_time"))
            if mod_dt:
                last_ts = max(last_ts, mod_dt.timestamp())
                if not created_ts:
                    created_ts = mod_dt.timestamp()
            if not last_ts:
                continue

            raw_status = str(summary.get("status") or "").upper()
            not_idle = bool(summary.get("not_fully_idle"))
            killed = bool(summary.get("killed"))
            age = now - last_ts

            if killed:
                status = "interrupted"
                reason = "Antigravity 会话已终止"
            elif "WAITING" in raw_status or (age <= FRESH_SECONDS and last_tool_name == "ask_question"):
                status = "waiting_user"
                last_activity = "等待用户回应"
                reason = "Antigravity 正在等待用户确认"
            elif ("RUNNING" in raw_status or not_idle or last_step_status == "RUNNING") and age <= FRESH_SECONDS:
                status = "working"
                reason = "最近 5 分钟内 Antigravity 有活跃执行记录"
            elif ("RUNNING" in raw_status or not_idle) and age > FRESH_SECONDS:
                status = "unknown"
                reason = "未结束记录已超过 5 分钟；无法确认是否仍在运行"
            elif age <= 45 and tf.is_file():
                # Active transcript write within last 45s (e.g., current live session)
                status = "working"
                reason = "最近 45 秒内 Antigravity 日志持续写入中"
            else:
                status = "idle"
                reason = "Antigravity 最新本地会话记录；本轮结束不等于项目完成"

            cwd = str(summary.get("cwd") or "unknown")
            project_name, project_path = resolver.resolve(cwd)
            parent_cid = str(summary.get("parent_conversation_id") or "")
            nesting = _safe_int(summary.get("nesting_depth"))
            is_sub = bool(parent_cid or nesting > 0)
            node_id = f"agy:{cid}"
            parent_id = f"agy:{parent_cid}" if parent_cid else None
            title = _brief(summary.get("title") or first_user or f"Antigravity · {project_name}", 180)
            excerpt = _brief(last_user or title, 140) if include_task_excerpt else title
            agent_name = _brief(
                summary.get("agent_name") or ("Antigravity Subagent" if is_sub else "Antigravity"), 45
            )

            nodes.append(
                {
                    "id": node_id,
                    "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                    "kind": "subagent" if is_sub else "session",
                    "agent_tool": "antigravity",
                    "agent_tool_label": "Antigravity",
                    "title": title,
                    "task_summary": excerpt or title,
                    "task_source": "current_request_excerpt" if include_task_excerpt and last_user else "session_title",
                    "agent_name": agent_name,
                    "agent_role": "subagent" if is_sub else "default",
                    "model": _brief(model, 60),
                    "reasoning_effort": infer_reasoning_effort(model),
                    "project": project_name,
                    "project_id": project_path,
                    "cwd": cwd,
                    "created_at": created_ts or last_ts,
                    "archived": False,
                    "parent_agent_id": parent_id,
                    "owner_session_id": parent_id if is_sub else node_id,
                    "created_by": None,
                    "status": status,
                    "status_label": _status_label(status),
                    "status_reason": reason,
                    "last_activity_at": last_ts,
                    "current_activity": last_activity,
                    "turn_status": raw_status or None,
                    "status_source": "antigravity_local_records",
                }
            )
            if parent_id:
                edges.append(
                    {"source": parent_id, "target": node_id, "kind": "subagent", "provenance": "native_spawn"}
                )
            for child in subagent_children:
                edges.append(
                    {"source": node_id, "target": f"agy:{child}", "kind": "subagent", "provenance": "native_spawn"}
                )
    return nodes, edges


# ---------------------------------------------------------------------------
# 4. OpenCode Scanner & Graph Collector
# ---------------------------------------------------------------------------

def scan_opencode_sources(
    conn: sqlite3.Connection, roots: list[Path], tz: ZoneInfo, scan_version: int
) -> tuple[int, int, int, int]:
    """Scan OpenCode SQLite DB (`opencode.db`) or legacy JSON storage."""
    scanned = events = invalid = bytes_read = 0
    for root in roots:
        db = root / "opencode.db"
        if db.is_file():
            unchanged, stat = _file_unchanged(conn, db, scan_version)
            if not unchanged:
                path_text = str(db)
                conn.execute("DELETE FROM usage_events WHERE file_path = ?", (path_text,))
                fallback_day = datetime.fromtimestamp(stat.st_mtime, tz).date()
                row_events = 0
                try:
                    with _read_sqlite(db) as oconn:
                        tables = {r[0] for r in oconn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                        sessions: dict[str, dict[str, Any]] = {}
                        if "session" in tables:
                            for s in oconn.execute("SELECT * FROM session"):
                                d = dict(s)
                                sessions[str(d.get("id") or "")] = d
                        if "message" in tables:
                            for idx, m in enumerate(oconn.execute("SELECT * FROM message"), 1):
                                d = dict(m)
                                data = {}
                                if isinstance(d.get("data"), str):
                                    try:
                                        data = json.loads(d["data"])
                                    except ValueError:
                                        data = {}
                                role = str(d.get("role") or data.get("role") or "")
                                if role != "assistant":
                                    continue
                                tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
                                cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
                                raw_in = _safe_int(tokens.get("input") or d.get("input_tokens"))
                                cache_read = _safe_int(cache.get("read") or tokens.get("cache_read"))
                                cache_write = _safe_int(cache.get("write") or tokens.get("cache_write"))
                                out = _safe_int(tokens.get("output") or d.get("output_tokens"))
                                reasoning = _safe_int(tokens.get("reasoning"))
                                total_in = raw_in + cache_read + cache_write
                                total_out = out + reasoning
                                total = total_in + total_out
                                if total <= 0:
                                    continue
                                sid = str(d.get("session_id") or data.get("sessionID") or "")
                                sinfo = sessions.get(sid, {})
                                cwd = str(sinfo.get("directory") or sinfo.get("cwd") or data.get("path", {}).get("cwd") or "unknown")
                                model = str(data.get("modelID") or data.get("model") or d.get("model") or "unknown")
                                provider = str(data.get("providerID") or infer_model_provider(model, "opencode"))
                                ts_val = d.get("time_created") or (data.get("time") or {}).get("created")
                                day, local_hour, weekday, ts_norm = _local_dims(ts_val, tz, fallback_day)
                                is_sub = bool(sinfo.get("parent_id") or sinfo.get("parentID"))
                                _insert_event(
                                    conn,
                                    file_path=path_text,
                                    line_no=idx,
                                    timestamp=ts_norm,
                                    day=day,
                                    local_hour=local_hour,
                                    weekday=weekday,
                                    cwd=cwd,
                                    model=model,
                                    session_id=f"opencode:{sid}",
                                    originator="opencode",
                                    source_surface="cli",
                                    cli_version="opencode",
                                    reasoning_effort="high" if reasoning > 0 else infer_reasoning_effort(model),
                                    agent_type="subagent" if is_sub else "main",
                                    agent_nickname=str(data.get("agent") or ""),
                                    model_provider=provider,
                                    agent_tool="opencode",
                                    input_tokens=total_in,
                                    cached_input_tokens=cache_read,
                                    cache_write_input_tokens=cache_write,
                                    output_tokens=total_out,
                                    reasoning_output_tokens=reasoning,
                                    total_tokens=total,
                                )
                                row_events += 1
                except (OSError, sqlite3.Error):
                    invalid += 1
                _save_file_record(conn, db, stat, stat.st_size, row_events, {"tool": "opencode"}, scan_version)
                scanned += 1
                events += row_events
                bytes_read += stat.st_size
    return scanned, events, invalid, bytes_read


def collect_opencode_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    for root in roots:
        db = root / "opencode.db"
        if not db.is_file():
            continue
        try:
            cache_key = f"opencode_sessions:{db}"
            sig = _sqlite_db_sig(db)
            session_rows = _cache_get_db(cache_key, sig)
            if session_rows is None:
                with _read_sqlite(db) as oconn:
                    tables = {r[0] for r in oconn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if "session" not in tables:
                        _cache_set_db(cache_key, sig, [])
                        continue
                    session_rows = [dict(s) for s in oconn.execute("SELECT * FROM session ORDER BY time_updated DESC LIMIT 80")]
                _cache_set_db(cache_key, sig, session_rows)
            for d in session_rows:
                sid = str(d.get("id") or "")
                if not sid:
                    continue
                cwd = str(d.get("directory") or d.get("cwd") or "unknown")
                project_name, project_path = resolver.resolve(cwd)
                parent_raw = str(d.get("parent_id") or d.get("parentID") or "")
                is_sub = bool(parent_raw)
                node_id = f"opencode:{sid}"
                parent_id = f"opencode:{parent_raw}" if is_sub else None
                updated_dt = _parse_ts(d.get("time_updated") or d.get("time_created"))
                created_dt = _parse_ts(d.get("time_created"))
                last_ts = updated_dt.timestamp() if updated_dt else now
                created_ts = created_dt.timestamp() if created_dt else last_ts
                status = "working" if now - last_ts <= 90 else "idle"
                title = _brief(d.get("title") or f"OpenCode · {project_name}", 180)
                nodes.append(
                    {
                        "id": node_id,
                        "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                        "kind": "subagent" if is_sub else "session",
                        "agent_tool": "opencode",
                        "agent_tool_label": "OpenCode",
                        "title": title,
                        "task_summary": title,
                        "task_source": "session_title",
                        "agent_name": "OpenCode Subagent" if is_sub else "OpenCode",
                        "agent_role": "subagent" if is_sub else "default",
                        "model": "unknown",
                        "reasoning_effort": "unknown",
                        "project": project_name,
                        "project_id": project_path,
                        "cwd": cwd,
                        "created_at": created_ts,
                        "archived": False,
                        "parent_agent_id": parent_id,
                        "owner_session_id": parent_id if is_sub else node_id,
                        "created_by": None,
                        "status": status,
                        "status_label": _status_label(status),
                        "status_reason": "OpenCode 本地数据库观察记录",
                        "last_activity_at": last_ts,
                        "current_activity": "推进当前工作" if status == "working" else "整理工作结果",
                        "turn_status": None,
                        "status_source": "opencode_local_db",
                    }
                )
                if parent_id:
                    edges.append(
                        {"source": parent_id, "target": node_id, "kind": "subagent", "provenance": "native_spawn"}
                    )
        except (OSError, sqlite3.Error):
            pass
    return nodes, edges


# ---------------------------------------------------------------------------
# 5. Cursor Scanner & Graph Collector
# ---------------------------------------------------------------------------

def _discover_cursor_transcripts(roots: list[Path]) -> list[Path]:
    found: set[Path] = set()
    for root in roots:
        proj = root / "projects"
        if not proj.is_dir():
            continue
        for p in proj.glob("*/agent-transcripts/*/*.jsonl"):
            if p.is_file():
                found.add(p)
    return sorted(found)


def scan_cursor_file(
    conn: sqlite3.Connection, path: Path, tz: ZoneInfo, scan_version: int
) -> tuple[bool, int, int, int]:
    """Scan Cursor agent-transcript JSONL for any explicit token usage records."""
    unchanged, stat = _file_unchanged(conn, path, scan_version)
    if unchanged:
        return False, 0, 0, 0

    path_text = str(path)
    conn.execute("DELETE FROM usage_events WHERE file_path = ?", (path_text,))
    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz).date()
    encoded_proj = path.parents[2].name
    cwd = _decode_encoded_project_dir(encoded_proj)
    session_id = f"cursor:{path.stem}"
    events = 0
    invalid = 0
    bytes_read = 0
    line_no = 0

    with path.open("rb") as handle:
        for raw in handle:
            line_no += 1
            bytes_read += len(raw)
            if b"token" not in raw.lower() and b"usage" not in raw.lower():
                continue
            try:
                rec = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                invalid += 1
                continue
            if not isinstance(rec, dict):
                continue
            usage = rec.get("usage") or (rec.get("message") or {}).get("usage")
            if not isinstance(usage, dict):
                continue
            raw_in = _safe_int(usage.get("input_tokens") or usage.get("prompt_tokens"))
            cached = _safe_int(usage.get("cached_input_tokens") or usage.get("cache_read_input_tokens"))
            cache_write = _safe_int(usage.get("cache_creation_input_tokens"))
            out = _safe_int(usage.get("output_tokens") or usage.get("completion_tokens"))
            total_in = max(raw_in, cached) if raw_in >= cached else raw_in + cached + cache_write
            total = _safe_int(usage.get("total_tokens")) or (total_in + out)
            if total <= 0:
                continue
            model = str(rec.get("model") or (rec.get("message") or {}).get("model") or "unknown")
            day, local_hour, weekday, ts_norm = _local_dims(rec.get("timestamp"), tz, fallback_day)
            _insert_event(
                conn,
                file_path=path_text,
                line_no=line_no,
                timestamp=ts_norm,
                day=day,
                local_hour=local_hour,
                weekday=weekday,
                cwd=cwd,
                model=model,
                session_id=session_id,
                originator="cursor",
                source_surface="ide",
                cli_version="cursor",
                reasoning_effort=infer_reasoning_effort(model),
                agent_type="main",
                agent_nickname="",
                model_provider=infer_model_provider(model, "cursor"),
                agent_tool="cursor",
                input_tokens=total_in,
                cached_input_tokens=min(cached, total_in),
                cache_write_input_tokens=cache_write,
                output_tokens=out,
                reasoning_output_tokens=0,
                total_tokens=total,
            )
            events += 1

    _save_file_record(conn, path, stat, stat.st_size, line_no, {"tool": "cursor", "session_id": session_id}, scan_version)
    return True, events, invalid, bytes_read


def collect_cursor_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    # Optional model lookup from ~/.cursor/ai-tracking/ai-code-tracking.db
    conv_models: dict[str, str] = {}
    for root in roots:
        cdb = root / "ai-tracking" / "ai-code-tracking.db"
        if cdb.is_file():
            cache_key = f"cursor_models:{cdb}"
            sig = _sqlite_db_sig(cdb)
            cached_models = _cache_get_db(cache_key, sig)
            if cached_models is not None:
                conv_models.update(cached_models)
            else:
                local_models: dict[str, str] = {}
                try:
                    with _read_sqlite(cdb) as cconn:
                        for r in cconn.execute(
                            "SELECT conversationId, model FROM ai_code_hashes WHERE conversationId IS NOT NULL AND model IS NOT NULL GROUP BY conversationId"
                        ):
                            local_models[str(r["conversationId"])] = str(r["model"])
                    _cache_set_db(cache_key, sig, local_models)
                    conv_models.update(local_models)
                except (OSError, sqlite3.Error):
                    pass

    files = _discover_cursor_transcripts(roots)
    recent = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:40]
    for path in recent:
        try:
            stat = path.stat()
        except OSError:
            continue
        encoded_proj = path.parents[2].name
        cwd = _decode_encoded_project_dir(encoded_proj)
        if cwd == "unknown" or cwd.startswith("/var/folders/"):
            continue
        project_name, project_path = resolver.resolve(cwd)
        cid = path.stem
        node_id = f"cursor:{cid}"
        cache_key = f"cursor_tf:{path}"
        sig = _file_sig(stat)
        cparsed = _cache_get_file(cache_key, sig)
        if cparsed is None:
            first_user = ""
            last_role = ""
            try:
                sample_lines = _read_head_tail_lines(path, head_lines=20, tail_lines=5)
                for raw in sample_lines[:20]:
                    try:
                        rec = json.loads(raw)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if not isinstance(rec, dict):
                        continue
                    role = rec.get("role") or (rec.get("message") or {}).get("role") or ""
                    if role:
                        last_role = str(role)
                    if role == "user" and not first_user:
                        msg = rec.get("message") or rec
                        content = msg.get("content")
                        if isinstance(content, list):
                            txt = " ".join(str(c.get("text") or "") for c in content if isinstance(c, dict))
                        else:
                            txt = str(content or "")
                        txt = re.sub(r"<user_query>(.*?)</user_query>", r"\1", txt, flags=re.S)
                        first_user = _brief(txt, 140)
                if sample_lines:
                    try:
                        tail = json.loads(sample_lines[-1])
                        if isinstance(tail, dict):
                            last_role = str(tail.get("role") or tail.get("type") or last_role)
                    except (ValueError, UnicodeDecodeError):
                        pass
            except OSError:
                continue
            cparsed = {"first_user": first_user, "last_role": last_role}
            _cache_set_file(cache_key, sig, cparsed)
        first_user = cparsed["first_user"]
        last_role = cparsed["last_role"]

        last_ts = stat.st_mtime
        age = now - last_ts
        status = "working" if age <= FRESH_SECONDS and last_role == "user" else "idle"
        model = conv_models.get(cid, "cursor-agent")
        title = _brief(first_user or f"Cursor · {project_name}", 180)
        nodes.append(
            {
                "id": node_id,
                "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                "kind": "session",
                "agent_tool": "cursor",
                "agent_tool_label": "Cursor",
                "title": title,
                "task_summary": title if include_task_excerpt else _brief(f"Cursor · {project_name}", 140),
                "task_source": "current_request_excerpt" if include_task_excerpt and first_user else "session_title",
                "agent_name": "Cursor Agent",
                "agent_role": "default",
                "model": _brief(model, 60),
                "reasoning_effort": infer_reasoning_effort(model),
                "project": project_name,
                "project_id": project_path,
                "cwd": cwd,
                "created_at": getattr(stat, "st_birthtime", last_ts),
                "archived": False,
                "parent_agent_id": None,
                "owner_session_id": node_id,
                "created_by": None,
                "status": status,
                "status_label": _status_label(status),
                "status_reason": "Cursor 本地会话转录记录观察",
                "last_activity_at": last_ts,
                "current_activity": "推进当前工作" if status == "working" else "整理工作结果",
                "turn_status": None,
                "status_source": "cursor_local_transcript",
            }
        )
    return nodes, edges


def _status_label(status: str) -> str:
    return {
        "working": "执行中 · 记录观察",
        "waiting_agents": "等待代理",
        "waiting_user": "等待确认",
        "idle": "本轮已结束",
        "failed": "本轮失败",
        "interrupted": "已中断",
        "archived": "已归档",
        "unknown": "状态待确认",
    }.get(status, "状态待确认")


def _split_provider_model(raw_model: str, explicit_provider: str = "") -> tuple[str, str]:
    """Split 'provider/model' strings cleanly while preserving clean model IDs."""
    text = str(raw_model or "").strip()
    prov = str(explicit_provider or "").strip()
    if "/" in text:
        prefix, rest = text.split("/", 1)
        if not prov:
            prov = prefix.strip()
        # Keep only the final segment for nested gateway routes like openrouter/deepseek/deepseek-r1.
        model_id = rest.rsplit("/", 1)[-1].strip() or text
        return prov, model_id
    return prov, text


def _normalize_generic_usage(
    usage: Any,
    *,
    uncached_input_default: bool = False,
) -> tuple[int, int, int, int, int, int] | None:
    """Normalize diverse provider/tool token usage dicts into Agent Office's unified counters.

    Returns (input_tokens, cached_input_tokens, cache_write_input_tokens,
             output_tokens, reasoning_output_tokens, total_tokens) or None when empty.
    """
    if not isinstance(usage, dict):
        return None
    prompt_details = usage.get("prompt_tokens_details") or usage.get("input_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or usage.get("output_tokens_details") or {}
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    if not isinstance(completion_details, dict):
        completion_details = {}

    has_uncached_key = any(k in usage and usage.get(k) is not None for k in ("uncachedInputTokens", "uncached_input_tokens"))
    uncached_explicit = _safe_int(
        usage.get("uncachedInputTokens") if usage.get("uncachedInputTokens") is not None else usage.get("uncached_input_tokens")
    )
    raw_in = _safe_int(
        next(
            (
                usage.get(k)
                for k in ("inputTokens", "input_tokens", "prompt_tokens", "promptTokens", "input")
                if usage.get(k) is not None
            ),
            0,
        )
    )
    cache_read = _safe_int(
        next(
            (
                usage.get(k)
                for k in (
                    "cacheReadTokens",
                    "cache_read_input_tokens",
                    "cache_read_tokens",
                    "cacheRead",
                    "prompt_cache_hit_tokens",
                    "cached_input_tokens",
                    "cached_tokens",
                    "cachedTokens",
                )
                if usage.get(k) is not None
            ),
            prompt_details.get("cached_tokens") or prompt_details.get("cache_read_tokens") or 0,
        )
    )
    cache_write = _safe_int(
        next(
            (
                usage.get(k)
                for k in (
                    "cacheWriteTokens",
                    "cache_write_input_tokens",
                    "cache_creation_input_tokens",
                    "cache_write_tokens",
                    "cacheWrite",
                )
                if usage.get(k) is not None
            ),
            prompt_details.get("cache_write_tokens") or 0,
        )
    )
    out = _safe_int(
        next(
            (
                usage.get(k)
                for k in ("outputTokens", "output_tokens", "completion_tokens", "completionTokens", "output")
                if usage.get(k) is not None
            ),
            0,
        )
    )
    reasoning = _safe_int(
        next(
            (
                usage.get(k)
                for k in ("reasoningTokens", "reasoning_output_tokens", "reasoning_tokens", "reasoning")
                if usage.get(k) is not None
            ),
            completion_details.get("reasoning_tokens") or 0,
        )
    )
    total = _safe_int(
        next((usage.get(k) for k in ("totalTokens", "total_tokens") if usage.get(k) is not None), 0)
    )

    if has_uncached_key:
        total_in = uncached_explicit + cache_read + cache_write
    elif uncached_input_default:
        total_in = raw_in + cache_read + cache_write
    elif total > 0 and (cache_read > 0 or cache_write > 0) and (raw_in + cache_read + cache_write + out) == total:
        total_in = raw_in + cache_read + cache_write
    else:
        total_in = max(raw_in, cache_read + cache_write)

    cached = min(cache_read, total_in)
    cwrite = min(cache_write, max(0, total_in - cached))
    total = max(total, total_in + out)
    if total <= 0:
        return None
    return total_in, cached, cwrite, out, min(reasoning, out) if out else reasoning, total


def _extract_text_preview(content: Any, length: int = 140) -> str:
    if isinstance(content, str):
        return _brief(content, length)
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in (None, "text", "input_text", "output_text"):
                val = item.get("text") or item.get("content") or ""
                if val:
                    parts.append(str(val))
        return _brief(" ".join(parts), length)
    return ""


# ---------------------------------------------------------------------------
# 6 & 7. Oh My Pi (~/.omp) & pi (~/.pi)
# ---------------------------------------------------------------------------

def _discover_pi_family_files(roots: list[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        for base in (root / "agent" / "sessions", root / "sessions"):
            if not base.is_dir():
                continue
            for path in sorted(base.rglob("*.jsonl")):
                if path.name.startswith(".") or ".lock" in path.name:
                    continue
                try:
                    resolved = path.resolve()
                except OSError:
                    continue
                if resolved not in seen and path.is_file():
                    seen.add(resolved)
                    found.append(path)
    return found


def scan_pi_family_file(
    conn: sqlite3.Connection,
    path: Path,
    tool_id: str,
    tz: ZoneInfo,
    scan_version: int,
) -> tuple[bool, int, int, int]:
    unchanged, stat = _file_unchanged(conn, path, scan_version)
    if unchanged:
        return False, 0, 0, 0

    conn.execute("DELETE FROM usage_events WHERE file_path = ?", (str(path),))
    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).astimezone(tz).date()
    events = 0
    invalid = 0
    bytes_read = 0
    line_no = 0
    session_id = path.stem
    cwd = "unknown"
    model = "unknown"
    model_provider = ""
    reasoning_effort = "unknown"

    with path.open("rb") as handle:
        for raw in handle:
            line_no += 1
            bytes_read += len(raw)
            try:
                rec = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                invalid += 1
                continue
            if not isinstance(rec, dict):
                continue

            rec_type = str(rec.get("type") or "")
            if rec_type == "session":
                if rec.get("id"):
                    session_id = str(rec["id"])
                if rec.get("cwd"):
                    cwd = str(rec["cwd"])
                continue
            if rec_type == "thinking_level_change":
                lvl = str(rec.get("thinkingLevel") or "").strip().lower()
                if lvl:
                    reasoning_effort = lvl
                continue
            if rec_type == "model_change":
                if rec.get("modelId"):
                    prov, mid = _split_provider_model(str(rec["modelId"]), str(rec.get("provider") or ""))
                else:
                    prov, mid = _split_provider_model(str(rec.get("model") or ""), str(rec.get("provider") or ""))
                if mid:
                    model = mid
                if prov:
                    model_provider = prov
                continue

            usage_obj = None
            rec_model = model
            rec_prov = model_provider
            ts_val = rec.get("timestamp")
            if rec_type == "message":
                msg = rec.get("message")
                if not isinstance(msg, dict) or msg.get("role") != "assistant":
                    continue
                usage_obj = msg.get("usage")
                if msg.get("model"):
                    p, m = _split_provider_model(str(msg["model"]), str(msg.get("provider") or ""))
                    if m:
                        rec_model = m
                        model = m
                    if p:
                        rec_prov = p
                        model_provider = p
                elif msg.get("provider"):
                    rec_prov = str(msg["provider"])
                ts_val = msg.get("timestamp") or ts_val
            elif rec_type in ("usage", "compaction", "branch_summary"):
                usage_obj = rec.get("usage")
                if rec.get("model"):
                    p, m = _split_provider_model(str(rec["model"]), str(rec.get("provider") or ""))
                    if m:
                        rec_model = m
                    if p:
                        rec_prov = p
            else:
                continue

            normalized = _normalize_generic_usage(usage_obj, uncached_input_default=True)
            if not normalized:
                continue
            total_in, cached, cwrite, out, reasoning, total = normalized
            day_str, local_hour, weekday, ts_iso = _local_dims(ts_val, tz, fallback_day)
            _insert_event(
                conn,
                file_path=str(path),
                line_no=line_no,
                timestamp=ts_iso or fallback_day.isoformat() + "T00:00:00+00:00",
                day=day_str,
                local_hour=local_hour,
                weekday=weekday,
                cwd=cwd,
                model=rec_model,
                session_id=f"{tool_id}:{session_id}",
                originator=tool_id,
                source_surface="cli",
                cli_version=tool_id,
                reasoning_effort=infer_reasoning_effort(rec_model, reasoning_effort),
                agent_type="main",
                agent_nickname="",
                model_provider=rec_prov or infer_model_provider(rec_model, tool_id),
                agent_tool=tool_id,
                input_tokens=total_in,
                cached_input_tokens=cached,
                cache_write_input_tokens=cwrite,
                output_tokens=out,
                reasoning_output_tokens=reasoning,
                total_tokens=total,
            )
            events += 1

    _save_file_record(
        conn, path, stat, stat.st_size, line_no, {"tool": tool_id, "session_id": session_id}, scan_version
    )
    return True, events, invalid, bytes_read


def collect_pi_family_nodes(
    roots: list[Path],
    tool_id: str,
    resolver,
    now: float,
    include_task_excerpt: bool = False,
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    files = _discover_pi_family_files(roots)
    recent = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:40]
    label = tool_label(tool_id)
    pending_parents: list[tuple[str, str]] = []
    id_set: set[str] = set()

    for path in recent:
        try:
            stat = path.stat()
        except OSError:
            continue
        session_id = path.stem
        parent_session = ""
        cwd = "unknown"
        title = ""
        first_user = ""
        model = "unknown"
        reasoning_effort = "unknown"
        last_role = ""
        last_stop = ""
        last_tool = ""
        created_at = getattr(stat, "st_birthtime", stat.st_mtime)
        last_ts = stat.st_mtime

        try:
            with path.open("rb") as handle:
                lines = handle.readlines()
        except OSError:
            continue

        sample = lines[:40] + (lines[-20:] if len(lines) > 40 else [])
        for raw in sample:
            try:
                rec = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(rec, dict):
                continue
            rt = str(rec.get("type") or "")
            parsed_ts = _parse_ts(rec.get("timestamp"))
            if parsed_ts:
                last_ts = max(last_ts, parsed_ts.timestamp())
            if rt == "session":
                if rec.get("id"):
                    session_id = str(rec["id"])
                if rec.get("cwd"):
                    cwd = str(rec["cwd"])
                if rec.get("parentSession"):
                    parent_session = str(rec["parentSession"])
                if parsed_ts:
                    created_at = parsed_ts.timestamp()
            elif rt == "title" and rec.get("title"):
                title = _brief(rec["title"], 180)
            elif rt == "thinking_level_change" and rec.get("thinkingLevel"):
                reasoning_effort = str(rec["thinkingLevel"]).lower()
            elif rt == "model_change":
                _, mid = _split_provider_model(str(rec.get("modelId") or rec.get("model") or ""))
                if mid:
                    model = mid
            elif rt == "message":
                msg = rec.get("message")
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "")
                if role:
                    last_role = role
                if role == "user" and not first_user:
                    first_user = _extract_text_preview(msg.get("content"), 140)
                if role == "assistant":
                    _, mid = _split_provider_model(str(msg.get("model") or ""))
                    if mid:
                        model = mid
                    if msg.get("stopReason"):
                        last_stop = str(msg["stopReason"])
                    content = msg.get("content")
                    if isinstance(content, list):
                        for block in content:
                            if isinstance(block, dict) and block.get("type") in ("toolCall", "tool_use"):
                                tname = block.get("name") or block.get("toolName") or ""
                                if tname:
                                    last_tool = str(tname)

        project_name, project_path = resolver.resolve(cwd)
        node_id = f"{tool_id}:{session_id}"
        id_set.add(node_id)
        if parent_session:
            pending_parents.append((f"{tool_id}:{parent_session}", node_id))

        age = now - last_ts
        if last_stop in ("error", "failed"):
            status = "failed"
        elif last_stop in ("aborted", "interrupted"):
            status = "interrupted"
        elif age <= FRESH_SECONDS and (last_role == "user" or last_stop == "toolUse" or last_tool):
            status = "working"
        else:
            status = "idle"

        display_title = title or first_user or f"{label} · {project_name}"
        activity = (
            _activity_for_tool_name(last_tool)
            if status == "working" and last_tool
            else ("推进当前工作" if status == "working" else "整理工作结果")
        )
        nodes.append(
            {
                "id": node_id,
                "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                "kind": "session",
                "agent_tool": tool_id,
                "agent_tool_label": label,
                "title": _brief(display_title, 180),
                "task_summary": _brief(display_title if include_task_excerpt else (title or f"{label} · {project_name}"), 140),
                "task_source": "current_request_excerpt" if include_task_excerpt and first_user else "session_title",
                "agent_name": f"{label} Agent",
                "agent_role": "default",
                "model": _brief(model, 60),
                "reasoning_effort": infer_reasoning_effort(model, reasoning_effort),
                "project": project_name,
                "project_id": project_path,
                "cwd": cwd,
                "created_at": created_at,
                "archived": False,
                "parent_agent_id": None,
                "owner_session_id": node_id,
                "created_by": f"{tool_id}:{parent_session}" if parent_session else None,
                "status": status,
                "status_label": _status_label(status),
                "status_reason": f"{label} 本地会话日志观察",
                "last_activity_at": last_ts,
                "current_activity": activity,
                "turn_status": last_stop or None,
                "status_source": f"{tool_id}_local_session",
            }
        )

    for src, dst in pending_parents:
        if src in id_set and dst in id_set and src != dst:
            edges.append({"source": src, "target": dst, "kind": "created", "provenance": "parent_session"})
    return nodes, edges


# ---------------------------------------------------------------------------
# 8. DeepSeek Harness (~/.dsh)
# ---------------------------------------------------------------------------

def _read_zstd_or_plain_lines(path: Path) -> list[bytes]:
    """Read plain JSONL or multi-frame concatenated Zstandard JSONL safely."""
    suffix = path.suffix.lower()
    if suffix not in (".zstd", ".zst"):
        return path.read_bytes().splitlines()

    # 1) Python 3.14+ stdlib compression.zstd (streaming multi-frame)
    try:
        from compression import zstd as std_zstd  # type: ignore

        with std_zstd.open(path, "rb") as handle:
            return handle.read().splitlines()
    except Exception:
        pass

    # 2) Optional third-party zstandard (read_across_frames=True for multi-frame logs)
    try:
        import zstandard  # type: ignore

        dctx = zstandard.ZstdDecompressor()
        with path.open("rb") as fh:
            with dctx.stream_reader(fh, read_across_frames=True) as reader:
                return reader.read().splitlines()
    except Exception:
        pass

    # 3) System zstdcat / zstd -dc CLI fallback (natively supports concatenated frames)
    cmd = None
    if shutil.which("zstdcat"):
        cmd = ["zstdcat", str(path)]
    elif shutil.which("zstd"):
        cmd = ["zstd", "-dc", str(path)]
    if cmd:
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15)
            if proc.returncode == 0 and proc.stdout:
                return proc.stdout.splitlines()
        except (OSError, subprocess.SubprocessError):
            pass
    return []


def _discover_dsh_files(roots: list[Path]) -> tuple[list[Path], list[Path]]:
    """Return (session_log_files, projcache_json_files) under ~/.dsh."""
    logs: list[Path] = []
    caches: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        sdir = root / "sessions"
        if sdir.is_dir():
            for pattern in ("*.jsonl.zstd", "*.jsonl.zst", "*.jsonl"):
                for path in sorted(sdir.rglob(pattern)):
                    if path.name.startswith("."):
                        continue
                    try:
                        resolved = path.resolve()
                    except OSError:
                        continue
                    if resolved not in seen and path.is_file():
                        seen.add(resolved)
                        logs.append(path)
        cdir = root / "storages" / "session_projcache" / "sessions"
        if cdir.is_dir():
            for path in sorted(cdir.glob("*.json")):
                if path.name.startswith("."):
                    continue
                try:
                    resolved = path.resolve()
                except OSError:
                    continue
                if resolved not in seen and path.is_file():
                    seen.add(resolved)
                    caches.append(path)
    return logs, caches


def _dsh_session_id_from_path(path: Path) -> str:
    name = path.name
    if name.startswith("session.") and path.parent.name and path.parent.name != "sessions":
        return path.parent.name
    for ext in (".jsonl.zstd", ".jsonl.zst", ".jsonl", ".json"):
        if name.endswith(ext):
            return name[: -len(ext)]
    return path.stem


def scan_dsh_file(
    conn: sqlite3.Connection,
    path: Path,
    tz: ZoneInfo,
    scan_version: int,
) -> tuple[bool, int, int, int, str]:
    """Scan one DeepSeek Harness session file (.jsonl.zstd / .jsonl / projcache .json)."""
    sid_hint = _dsh_session_id_from_path(path)
    unchanged, stat = _file_unchanged(conn, path, scan_version)
    if unchanged:
        return False, 0, 0, 0, sid_hint

    conn.execute("DELETE FROM usage_events WHERE file_path = ?", (str(path),))
    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).astimezone(tz).date()
    events = 0
    invalid = 0
    bytes_read = stat.st_size
    session_id = sid_hint
    cwd = "unknown"
    model = "deepseek-v4-flash"
    model_provider = "deepseek"
    reasoning_effort = "unknown"
    line_no = 0

    if path.suffix.lower() == ".json":
        try:
            doc = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            return True, 0, 1, bytes_read, session_id
        if isinstance(doc, dict):
            session_id = str(doc.get("sessionId") or doc.get("id") or session_id)
            cwd = str(doc.get("cwd") or doc.get("workingDir") or doc.get("workspace") or cwd)
            if doc.get("model"):
                p, m = _split_provider_model(str(doc["model"]), str(doc.get("provider") or ""))
                if m:
                    model = m
                if p:
                    model_provider = p
            usage_obj = doc.get("usage") or doc.get("tokenUsage") or doc.get("tokens")
            normalized = _normalize_generic_usage(usage_obj)
            if normalized:
                total_in, cached, cwrite, out, reasoning, total = normalized
                day_str, local_hour, weekday, ts_iso = _local_dims(
                    doc.get("updatedAt") or doc.get("timestamp") or stat.st_mtime, tz, fallback_day
                )
                _insert_event(
                    conn,
                    file_path=str(path),
                    line_no=1,
                    timestamp=ts_iso or fallback_day.isoformat() + "T00:00:00+00:00",
                    day=day_str,
                    local_hour=local_hour,
                    weekday=weekday,
                    cwd=cwd,
                    model=model,
                    session_id=f"dsh:{session_id}",
                    originator="deepseek_harness",
                    source_surface="cli",
                    cli_version="dsh",
                    reasoning_effort=infer_reasoning_effort(model, reasoning_effort),
                    agent_type="main",
                    agent_nickname="",
                    model_provider=model_provider or infer_model_provider(model, "deepseek"),
                    agent_tool="deepseek_harness",
                    input_tokens=total_in,
                    cached_input_tokens=cached,
                    cache_write_input_tokens=cwrite,
                    output_tokens=out,
                    reasoning_output_tokens=reasoning,
                    total_tokens=total,
                )
                events = 1
        _save_file_record(
            conn, path, stat, stat.st_size, 1, {"tool": "deepseek_harness", "session_id": session_id}, scan_version
        )
        return True, events, invalid, bytes_read, session_id

    lines = _read_zstd_or_plain_lines(path)
    for raw in lines:
        line_no += 1
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            invalid += 1
            continue
        if not isinstance(rec, dict):
            continue

        rtype = str(rec.get("type") or "")
        data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        if rec.get("sessionId"):
            session_id = str(rec["sessionId"])
        elif data.get("sessionId"):
            session_id = str(data["sessionId"])

        for ckey in ("cwd", "workingDir", "workspace", "projectPath"):
            if data.get(ckey):
                cwd = str(data[ckey])
                break
            if rec.get(ckey):
                cwd = str(rec[ckey])
                break

        if rtype == "request/header":
            header = data.get("header") if isinstance(data.get("header"), dict) else data
            cfg = header.get("config") if isinstance(header.get("config"), dict) else header
            if isinstance(cfg, dict):
                if cfg.get("model"):
                    p, m = _split_provider_model(str(cfg["model"]), str(cfg.get("provider") or ""))
                    if m:
                        model = m
                    if p:
                        model_provider = p
                if cfg.get("reasoningEffort"):
                    reasoning_effort = str(cfg["reasoningEffort"]).lower()
            continue

        usage_obj = None
        for container in (
            data.get("usage"),
            (data.get("message") or {}).get("usage") if isinstance(data.get("message"), dict) else None,
            (data.get("step") or {}).get("usage") if isinstance(data.get("step"), dict) else None,
            rec.get("usage"),
        ):
            if isinstance(container, dict):
                usage_obj = container
                break

        if not usage_obj:
            continue

        ev_model = model
        ev_prov = model_provider
        for msrc in (data, data.get("message") if isinstance(data.get("message"), dict) else {}, rec):
            if isinstance(msrc, dict) and msrc.get("model"):
                p, m = _split_provider_model(str(msrc["model"]), str(msrc.get("provider") or ""))
                if m:
                    ev_model = m
                    model = m
                if p:
                    ev_prov = p
                    model_provider = p
                break

        normalized = _normalize_generic_usage(usage_obj)
        if not normalized:
            continue
        total_in, cached, cwrite, out, reasoning, total = normalized
        ts_val = rec.get("time") or rec.get("timestamp") or data.get("timestamp")
        day_str, local_hour, weekday, ts_iso = _local_dims(ts_val, tz, fallback_day)
        _insert_event(
            conn,
            file_path=str(path),
            line_no=line_no,
            timestamp=ts_iso or fallback_day.isoformat() + "T00:00:00+00:00",
            day=day_str,
            local_hour=local_hour,
            weekday=weekday,
            cwd=cwd,
            model=ev_model,
            session_id=f"dsh:{session_id}",
            originator="deepseek_harness",
            source_surface="cli",
            cli_version="dsh",
            reasoning_effort=infer_reasoning_effort(ev_model, reasoning_effort),
            agent_type="main",
            agent_nickname="",
            model_provider=ev_prov or infer_model_provider(ev_model, "deepseek"),
            agent_tool="deepseek_harness",
            input_tokens=total_in,
            cached_input_tokens=cached,
            cache_write_input_tokens=cwrite,
            output_tokens=out,
            reasoning_output_tokens=reasoning,
            total_tokens=total,
        )
        events += 1

    _save_file_record(
        conn, path, stat, stat.st_size, line_no, {"tool": "deepseek_harness", "session_id": session_id}, scan_version
    )
    return True, events, invalid, bytes_read, session_id


def collect_dsh_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    logs, _ = _discover_dsh_files(roots)
    recent = sorted(logs, key=lambda p: p.stat().st_mtime, reverse=True)[:40]

    for path in recent:
        try:
            stat = path.stat()
        except OSError:
            continue
        lines = _read_zstd_or_plain_lines(path)
        if not lines:
            continue
        session_id = _dsh_session_id_from_path(path)
        cwd = "unknown"
        model = "deepseek-v4-flash"
        reasoning_effort = "unknown"
        first_user = ""
        last_type = ""
        last_tool = ""
        created_at = getattr(stat, "st_birthtime", stat.st_mtime)
        last_ts = stat.st_mtime

        sample = lines[:40] + (lines[-20:] if len(lines) > 40 else [])
        for raw in sample:
            try:
                rec = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(rec, dict):
                continue
            rt = str(rec.get("type") or "")
            if rt:
                last_type = rt
            data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
            parsed_ts = _parse_ts(rec.get("time") or rec.get("timestamp"))
            if parsed_ts:
                last_ts = max(last_ts, parsed_ts.timestamp())
            if data.get("cwd") or data.get("workingDir"):
                cwd = str(data.get("cwd") or data.get("workingDir"))
            if rt == "request/header":
                cfg = (data.get("header") or {}).get("config") if isinstance(data.get("header"), dict) else data
                if isinstance(cfg, dict):
                    _, mid = _split_provider_model(str(cfg.get("model") or ""))
                    if mid:
                        model = mid
                    if cfg.get("reasoningEffort"):
                        reasoning_effort = str(cfg["reasoningEffort"]).lower()
            elif rt in ("user/message", "turn/start") and not first_user:
                first_user = _extract_text_preview(data.get("content") or data.get("message") or data.get("text"), 140)
            elif "tool" in rt:
                tname = data.get("tool") or data.get("name") or ""
                if tname:
                    last_tool = str(tname)

        project_name, project_path = resolver.resolve(cwd)
        node_id = f"dsh:{session_id}"
        age = now - last_ts
        if "error" in last_type or "fail" in last_type:
            status = "failed"
        elif age <= FRESH_SECONDS and last_type in ("turn/start", "step/start", "user/message", "request/header", "tool/call"):
            status = "working"
        else:
            status = "idle"
        title = first_user or f"DeepSeek Harness · {project_name}"
        nodes.append(
            {
                "id": node_id,
                "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                "kind": "session",
                "agent_tool": "deepseek_harness",
                "agent_tool_label": "DeepSeek Harness",
                "title": _brief(title, 180),
                "task_summary": _brief(title if include_task_excerpt else f"DeepSeek Harness · {project_name}", 140),
                "task_source": "current_request_excerpt" if include_task_excerpt and first_user else "session_title",
                "agent_name": "DeepSeek Harness",
                "agent_role": "default",
                "model": _brief(model, 60),
                "reasoning_effort": infer_reasoning_effort(model, reasoning_effort),
                "project": project_name,
                "project_id": project_path,
                "cwd": cwd,
                "created_at": created_at,
                "archived": False,
                "parent_agent_id": None,
                "owner_session_id": node_id,
                "created_by": None,
                "status": status,
                "status_label": _status_label(status),
                "status_reason": "DeepSeek Harness 本地会话事件流观察",
                "last_activity_at": last_ts,
                "current_activity": _activity_for_tool_name(last_tool) if status == "working" and last_tool else ("推进当前工作" if status == "working" else "整理工作结果"),
                "turn_status": last_type or None,
                "status_source": "dsh_local_session",
            }
        )
    return nodes, edges


# ---------------------------------------------------------------------------
# 9. Grok CLI (~/.grok)
# ---------------------------------------------------------------------------

def _grok_dir_cwd(session_dir: Path, summary: dict[str, Any]) -> str:
    if summary.get("cwd"):
        return str(summary["cwd"])
    if summary.get("workingDir"):
        return str(summary["workingDir"])
    for cand in (session_dir / ".cwd", session_dir.parent / ".cwd"):
        if cand.is_file():
            try:
                val = cand.read_text(encoding="utf-8", errors="replace").strip()
                if val:
                    return val
            except OSError:
                pass
    parent_name = session_dir.parent.name
    if parent_name and parent_name != "sessions":
        decoded = unquote(parent_name)
        if decoded.startswith("/") and Path(decoded).exists():
            return decoded
        return _decode_encoded_project_dir(decoded)
    return "unknown"


def _discover_grok_sessions(roots: list[Path]) -> tuple[list[Path], list[Path]]:
    """Return (session_dirs, unified_log_files) under ~/.grok."""
    session_dirs: list[Path] = []
    unified_logs: list[Path] = []
    seen_dirs: set[Path] = set()
    markers = ("summary.json", "updates.jsonl", "chat_history.jsonl", "signals.json")
    for root in roots:
        sroot = root / "sessions"
        if sroot.is_dir():
            for marker in markers:
                for mpath in sorted(sroot.rglob(marker)):
                    sdir = mpath.parent
                    try:
                        resolved = sdir.resolve()
                    except OSError:
                        continue
                    if resolved not in seen_dirs:
                        seen_dirs.add(resolved)
                        session_dirs.append(sdir)
        ulog = root / "logs" / "unified.jsonl"
        if ulog.is_file():
            unified_logs.append(ulog)
    return session_dirs, unified_logs


def scan_grok_session_dir(
    conn: sqlite3.Connection,
    sdir: Path,
    tz: ZoneInfo,
    scan_version: int,
) -> tuple[bool, int, int, int, str, set[str]]:
    """Scan one Grok session directory with anti-duplication between streams and summary signals."""
    session_id = sdir.name
    summary: dict[str, Any] = {}
    summary_file = sdir / "summary.json"
    if summary_file.is_file():
        try:
            loaded = json.loads(summary_file.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                summary = loaded
                if loaded.get("id") or loaded.get("sessionId"):
                    session_id = str(loaded.get("id") or loaded.get("sessionId"))
        except (OSError, ValueError):
            pass

    cwd = _grok_dir_cwd(sdir, summary)
    default_model = str(summary.get("model") or summary.get("modelId") or "grok-4")
    _, default_model = _split_provider_model(default_model, "xai")

    stream_file = next((sdir / name for name in ("updates.jsonl", "chat_history.jsonl") if (sdir / name).is_file()), None)
    signals_file = sdir / "signals.json" if (sdir / "signals.json").is_file() else None
    primary_file = stream_file or signals_file or (summary_file if summary_file.is_file() else None)
    if primary_file is None:
        return False, 0, 0, 0, session_id, set()

    tracked_paths = {str(primary_file)}
    unchanged, stat = _file_unchanged(conn, primary_file, scan_version)
    if unchanged:
        return False, 0, 0, 0, session_id, tracked_paths

    # Clear stale rows for any companion files in this session dir to guarantee zero double counting.
    for comp in (sdir / "updates.jsonl", sdir / "chat_history.jsonl", sdir / "signals.json", sdir / "summary.json"):
        conn.execute("DELETE FROM usage_events WHERE file_path = ?", (str(comp),))

    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).astimezone(tz).date()
    events = 0
    invalid = 0
    bytes_read = 0
    line_no = 0
    model = default_model

    if stream_file is not None:
        with stream_file.open("rb") as handle:
            for raw in handle:
                line_no += 1
                bytes_read += len(raw)
                if not raw.strip():
                    continue
                try:
                    rec = json.loads(raw)
                except (ValueError, UnicodeDecodeError):
                    invalid += 1
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("model"):
                    _, m = _split_provider_model(str(rec["model"]))
                    if m:
                        model = m
                msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}
                if msg.get("model"):
                    _, m = _split_provider_model(str(msg["model"]))
                    if m:
                        model = m
                upd = rec.get("update") if isinstance(rec.get("update"), dict) else {}
                usage_obj = rec.get("usage") or msg.get("usage") or upd.get("usage")
                normalized = _normalize_generic_usage(usage_obj)
                if not normalized:
                    continue
                total_in, cached, cwrite, out, reasoning, total = normalized
                ts_val = rec.get("timestamp") or msg.get("timestamp") or rec.get("time")
                day_str, local_hour, weekday, ts_iso = _local_dims(ts_val, tz, fallback_day)
                _insert_event(
                    conn,
                    file_path=str(primary_file),
                    line_no=line_no,
                    timestamp=ts_iso or fallback_day.isoformat() + "T00:00:00+00:00",
                    day=day_str,
                    local_hour=local_hour,
                    weekday=weekday,
                    cwd=cwd,
                    model=model,
                    session_id=f"grok:{session_id}",
                    originator="grok",
                    source_surface="cli",
                    cli_version="grok",
                    reasoning_effort=infer_reasoning_effort(model),
                    agent_type="main",
                    agent_nickname="",
                    model_provider=infer_model_provider(model, "xai"),
                    agent_tool="grok",
                    input_tokens=total_in,
                    cached_input_tokens=cached,
                    cache_write_input_tokens=cwrite,
                    output_tokens=out,
                    reasoning_output_tokens=reasoning,
                    total_tokens=total,
                )
                events += 1

    # Fall back to signals.json / summary.json aggregate counters only when stream yielded 0 usage events.
    if events == 0:
        for fallback_doc_path in (signals_file, summary_file if summary_file.is_file() else None):
            if not fallback_doc_path or not fallback_doc_path.is_file():
                continue
            try:
                doc = json.loads(fallback_doc_path.read_text(encoding="utf-8", errors="replace"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            if doc.get("model"):
                _, m = _split_provider_model(str(doc["model"]))
                if m:
                    model = m
            usage_obj = doc.get("usage") or doc.get("tokens") or doc.get("tokenUsage") or doc
            normalized = _normalize_generic_usage(usage_obj)
            if not normalized:
                continue
            total_in, cached, cwrite, out, reasoning, total = normalized
            ts_val = doc.get("updatedAt") or doc.get("timestamp") or summary.get("updatedAt") or stat.st_mtime
            day_str, local_hour, weekday, ts_iso = _local_dims(ts_val, tz, fallback_day)
            _insert_event(
                conn,
                file_path=str(primary_file),
                line_no=1,
                timestamp=ts_iso or fallback_day.isoformat() + "T00:00:00+00:00",
                day=day_str,
                local_hour=local_hour,
                weekday=weekday,
                cwd=cwd,
                model=model,
                session_id=f"grok:{session_id}",
                originator="grok",
                source_surface="cli",
                cli_version="grok",
                reasoning_effort=infer_reasoning_effort(model),
                agent_type="main",
                agent_nickname="",
                model_provider=infer_model_provider(model, "xai"),
                agent_tool="grok",
                input_tokens=total_in,
                cached_input_tokens=cached,
                cache_write_input_tokens=cwrite,
                output_tokens=out,
                reasoning_output_tokens=reasoning,
                total_tokens=total,
            )
            events = 1
            bytes_read = max(bytes_read, fallback_doc_path.stat().st_size)
            break

    _save_file_record(
        conn, primary_file, stat, stat.st_size, max(line_no, 1), {"tool": "grok", "session_id": session_id}, scan_version
    )
    return True, events, invalid, bytes_read, session_id, tracked_paths


def scan_grok_unified_log(
    conn: sqlite3.Connection,
    path: Path,
    covered_sessions: set[str],
    tz: ZoneInfo,
    scan_version: int,
) -> tuple[bool, int, int, int]:
    unchanged, stat = _file_unchanged(conn, path, scan_version)
    if unchanged:
        return False, 0, 0, 0

    conn.execute("DELETE FROM usage_events WHERE file_path = ?", (str(path),))
    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).astimezone(tz).date()
    events = invalid = bytes_read = line_no = 0
    with path.open("rb") as handle:
        for raw in handle:
            line_no += 1
            bytes_read += len(raw)
            if not raw.strip():
                continue
            try:
                rec = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                invalid += 1
                continue
            if not isinstance(rec, dict):
                continue
            sid = str(rec.get("sessionId") or rec.get("session_id") or "")
            if sid and sid in covered_sessions:
                continue
            usage_obj = rec.get("usage") or rec.get("tokens")
            normalized = _normalize_generic_usage(usage_obj)
            if not normalized:
                continue
            _, model = _split_provider_model(str(rec.get("model") or "grok-4"))
            total_in, cached, cwrite, out, reasoning, total = normalized
            day_str, local_hour, weekday, ts_iso = _local_dims(
                rec.get("timestamp") or rec.get("time"), tz, fallback_day
            )
            _insert_event(
                conn,
                file_path=str(path),
                line_no=line_no,
                timestamp=ts_iso or fallback_day.isoformat() + "T00:00:00+00:00",
                day=day_str,
                local_hour=local_hour,
                weekday=weekday,
                cwd=str(rec.get("cwd") or rec.get("workingDir") or "unknown"),
                model=model or "grok-4",
                session_id=f"grok:{sid}" if sid else f"grok:unified:{line_no}",
                originator="grok",
                source_surface="cli",
                cli_version="grok",
                reasoning_effort=infer_reasoning_effort(model),
                agent_type="main",
                agent_nickname="",
                model_provider=infer_model_provider(model, "xai"),
                agent_tool="grok",
                input_tokens=total_in,
                cached_input_tokens=cached,
                cache_write_input_tokens=cwrite,
                output_tokens=out,
                reasoning_output_tokens=reasoning,
                total_tokens=total,
            )
            events += 1
    _save_file_record(conn, path, stat, stat.st_size, line_no, {"tool": "grok", "unified": True}, scan_version)
    return True, events, invalid, bytes_read


def collect_grok_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    session_dirs, _ = _discover_grok_sessions(roots)

    def _dir_mtime(d: Path) -> float:
        m = 0.0
        for name in ("updates.jsonl", "chat_history.jsonl", "summary.json", "signals.json"):
            p = d / name
            if p.is_file():
                try:
                    m = max(m, p.stat().st_mtime)
                except OSError:
                    pass
        return m

    recent = sorted(session_dirs, key=_dir_mtime, reverse=True)[:40]
    for sdir in recent:
        last_ts = _dir_mtime(sdir)
        if not last_ts:
            continue
        summary: dict[str, Any] = {}
        sfile = sdir / "summary.json"
        if sfile.is_file():
            try:
                loaded = json.loads(sfile.read_text(encoding="utf-8", errors="replace"))
                if isinstance(loaded, dict):
                    summary = loaded
            except (OSError, ValueError):
                pass
        session_id = str(summary.get("id") or summary.get("sessionId") or sdir.name)
        cwd = _grok_dir_cwd(sdir, summary)
        project_name, project_path = resolver.resolve(cwd)
        _, model = _split_provider_model(str(summary.get("model") or summary.get("modelId") or "grok-4"))
        title = _brief(summary.get("title") or "", 180)
        last_role = ""
        ufile = sdir / "updates.jsonl" if (sdir / "updates.jsonl").is_file() else (sdir / "chat_history.jsonl")
        if ufile.is_file():
            try:
                lines = ufile.read_bytes().splitlines()
                for raw in lines[-10:]:
                    try:
                        rec = json.loads(raw)
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if isinstance(rec, dict):
                        role = rec.get("role") or (rec.get("message") or {}).get("role") or ""
                        if role:
                            last_role = str(role)
                        if not title and role == "user":
                            title = _extract_text_preview(rec.get("content") or (rec.get("message") or {}).get("content"), 140)
            except OSError:
                pass
        age = now - last_ts
        status = "working" if age <= FRESH_SECONDS and last_role == "user" else "idle"
        node_id = f"grok:{session_id}"
        display_title = title or f"Grok · {project_name}"
        created_ts = _parse_ts(summary.get("createdAt"))
        nodes.append(
            {
                "id": node_id,
                "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                "kind": "session",
                "agent_tool": "grok",
                "agent_tool_label": "Grok",
                "title": _brief(display_title, 180),
                "task_summary": _brief(display_title if include_task_excerpt else f"Grok · {project_name}", 140),
                "task_source": "current_request_excerpt" if include_task_excerpt and title else "session_title",
                "agent_name": "Grok Agent",
                "agent_role": "default",
                "model": _brief(model or "grok-4", 60),
                "reasoning_effort": infer_reasoning_effort(model),
                "project": project_name,
                "project_id": project_path,
                "cwd": cwd,
                "created_at": created_ts.timestamp() if created_ts else last_ts,
                "archived": False,
                "parent_agent_id": None,
                "owner_session_id": node_id,
                "created_by": None,
                "status": status,
                "status_label": _status_label(status),
                "status_reason": "Grok CLI 本地会话记录观察",
                "last_activity_at": last_ts,
                "current_activity": "推进当前工作" if status == "working" else "整理工作结果",
                "turn_status": None,
                "status_source": "grok_local_session",
            }
        )
    return nodes, edges


# ---------------------------------------------------------------------------
# 10. ZCode (~/.zcode)
# ---------------------------------------------------------------------------

_ZCODE_CONFIG_NAMES = {"setting.json", "settings.json", "provider_config.json", "credentials.json", "config.json"}


def _discover_zcode_files(roots: list[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        for base in (root / "sessions", root / "cli" / "exec", root / "cli" / "sessions"):
            if not base.is_dir():
                continue
            for pattern in ("*.jsonl", "*.json"):
                for path in sorted(base.rglob(pattern)):
                    if path.name.startswith(".") or path.name.lower() in _ZCODE_CONFIG_NAMES:
                        continue
                    try:
                        resolved = path.resolve()
                    except OSError:
                        continue
                    if resolved not in seen and path.is_file():
                        seen.add(resolved)
                        found.append(path)
    return found


def _iter_zcode_records(path: Path) -> tuple[list[dict[str, Any]], int, int]:
    """Read ZCode JSONL or structured JSON session files into a flat list of record dicts."""
    raw_bytes = path.read_bytes()
    bytes_read = len(raw_bytes)
    invalid = 0
    if path.suffix.lower() == ".jsonl":
        records: list[dict[str, Any]] = []
        for raw in raw_bytes.splitlines():
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                invalid += 1
                continue
            if isinstance(obj, dict):
                records.append(obj)
        return records, invalid, bytes_read

    try:
        doc = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except ValueError:
        return [], 1, bytes_read
    if isinstance(doc, list):
        return [r for r in doc if isinstance(r, dict)], 0, bytes_read
    if isinstance(doc, dict):
        header = {k: doc.get(k) for k in ("sessionId", "id", "cwd", "workingDir", "projectPath", "model", "provider", "timestamp", "title") if doc.get(k) is not None}
        nested = None
        for key in ("messages", "turns", "events", "history", "records"):
            if isinstance(doc.get(key), list):
                nested = doc[key]
                break
        if nested is not None:
            out: list[dict[str, Any]] = []
            if header:
                out.append({"_header": True, **header})
            out.extend(r for r in nested if isinstance(r, dict))
            return out, 0, bytes_read
        return [doc], 0, bytes_read
    return [], 0, bytes_read


def scan_zcode_file(
    conn: sqlite3.Connection,
    path: Path,
    tz: ZoneInfo,
    scan_version: int,
) -> tuple[bool, int, int, int]:
    unchanged, stat = _file_unchanged(conn, path, scan_version)
    if unchanged:
        return False, 0, 0, 0

    conn.execute("DELETE FROM usage_events WHERE file_path = ?", (str(path),))
    fallback_day = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).astimezone(tz).date()
    records, invalid, bytes_read = _iter_zcode_records(path)
    events = 0
    session_id = path.stem
    cwd = "unknown"
    model = "glm-5"
    model_provider = "zhipu"

    for idx, rec in enumerate(records, 1):
        if rec.get("sessionId") or (rec.get("_header") and rec.get("id")):
            session_id = str(rec.get("sessionId") or rec.get("id"))
        for ckey in ("cwd", "workingDir", "projectPath", "workspace"):
            if rec.get(ckey):
                cwd = str(rec[ckey])
                break
        if rec.get("model"):
            p, m = _split_provider_model(str(rec["model"]), str(rec.get("provider") or ""))
            if m:
                model = m
            if p:
                model_provider = p
        if rec.get("_header"):
            continue
        usage_obj = rec.get("usage") or rec.get("tokenUsage") or (
            rec.get("message").get("usage") if isinstance(rec.get("message"), dict) else None
        )
        normalized = _normalize_generic_usage(usage_obj)
        if not normalized:
            continue
        total_in, cached, cwrite, out, reasoning, total = normalized
        ts_val = rec.get("timestamp") or rec.get("createdAt") or rec.get("time")
        day_str, local_hour, weekday, ts_iso = _local_dims(ts_val, tz, fallback_day)
        _insert_event(
            conn,
            file_path=str(path),
            line_no=idx,
            timestamp=ts_iso or fallback_day.isoformat() + "T00:00:00+00:00",
            day=day_str,
            local_hour=local_hour,
            weekday=weekday,
            cwd=cwd,
            model=model,
            session_id=f"zcode:{session_id}",
            originator="zcode",
            source_surface="cli",
            cli_version="zcode",
            reasoning_effort=infer_reasoning_effort(model),
            agent_type="main",
            agent_nickname="",
            model_provider=infer_model_provider(model, model_provider or "zhipu"),
            agent_tool="zcode",
            input_tokens=total_in,
            cached_input_tokens=cached,
            cache_write_input_tokens=cwrite,
            output_tokens=out,
            reasoning_output_tokens=reasoning,
            total_tokens=total,
        )
        events += 1

    _save_file_record(
        conn, path, stat, stat.st_size, len(records), {"tool": "zcode", "session_id": session_id}, scan_version
    )
    return True, events, invalid, bytes_read


def collect_zcode_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    files = _discover_zcode_files(roots)
    recent = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:40]

    for path in recent:
        try:
            stat = path.stat()
            records, _, _ = _iter_zcode_records(path)
        except OSError:
            continue
        if not records:
            continue
        session_id = path.stem
        cwd = "unknown"
        model = "glm-5"
        title = ""
        first_user = ""
        last_role = ""
        last_ts = stat.st_mtime
        created_at = getattr(stat, "st_birthtime", stat.st_mtime)

        for rec in records[:40] + (records[-15:] if len(records) > 40 else []):
            if rec.get("sessionId"):
                session_id = str(rec["sessionId"])
            for ckey in ("cwd", "workingDir", "projectPath", "workspace"):
                if rec.get(ckey):
                    cwd = str(rec[ckey])
                    break
            if rec.get("model"):
                _, mid = _split_provider_model(str(rec["model"]))
                if mid:
                    model = mid
            if rec.get("title") and not title:
                title = _brief(rec["title"], 180)
            role = str(rec.get("role") or "")
            if role:
                last_role = role
            if role == "user" and not first_user:
                first_user = _extract_text_preview(rec.get("content"), 140)
            parsed_ts = _parse_ts(rec.get("timestamp") or rec.get("createdAt"))
            if parsed_ts:
                last_ts = max(last_ts, parsed_ts.timestamp())

        project_name, project_path = resolver.resolve(cwd)
        node_id = f"zcode:{session_id}"
        age = now - last_ts
        status = "working" if age <= FRESH_SECONDS and last_role == "user" else "idle"
        display_title = title or first_user or f"ZCode · {project_name}"
        nodes.append(
            {
                "id": node_id,
                "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                "kind": "session",
                "agent_tool": "zcode",
                "agent_tool_label": "ZCode",
                "title": _brief(display_title, 180),
                "task_summary": _brief(display_title if include_task_excerpt else (title or f"ZCode · {project_name}"), 140),
                "task_source": "current_request_excerpt" if include_task_excerpt and first_user else "session_title",
                "agent_name": "ZCode Agent",
                "agent_role": "default",
                "model": _brief(model, 60),
                "reasoning_effort": infer_reasoning_effort(model),
                "project": project_name,
                "project_id": project_path,
                "cwd": cwd,
                "created_at": created_at,
                "archived": False,
                "parent_agent_id": None,
                "owner_session_id": node_id,
                "created_by": None,
                "status": status,
                "status_label": _status_label(status),
                "status_reason": "ZCode 本地会话记录观察",
                "last_activity_at": last_ts,
                "current_activity": "推进当前工作" if status == "working" else "整理工作结果",
                "turn_status": None,
                "status_source": "zcode_local_session",
            }
        )
    return nodes, edges


# ---------------------------------------------------------------------------
# 11. MiniMax Code (~/.minimax/v2/sqlite/runtime-state.sqlite)
# ---------------------------------------------------------------------------

def _discover_minimax_dbs(roots: list[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        candidates = (
            root / "v2" / "sqlite" / "runtime-state.sqlite",
            root / "sqlite" / "runtime-state.sqlite",
            root / "runtime-state.sqlite",
        )
        for cand in candidates:
            if not cand.is_file():
                continue
            resolved = cand.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(cand)
            break
    return found


def _minimax_extract_text(raw_content: Any) -> str:
    if isinstance(raw_content, str):
        return _brief(raw_content, 140)
    if isinstance(raw_content, list):
        parts = []
        for item in raw_content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                txt = item.get("text") or item.get("content") or ""
                if isinstance(txt, str) and txt:
                    parts.append(txt)
        return _brief(" ".join(parts), 140)
    if isinstance(raw_content, dict):
        return _brief(str(raw_content.get("text") or raw_content.get("content") or ""), 140)
    return ""


def _minimax_normalize_tokens(row: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
    """Return (total_in, cache_read, cache_write, total_out, reasoning, total)."""
    raw_in = _safe_int(row.get("input_tokens"))
    cache_read = _safe_int(row.get("cache_read_tokens"))
    cache_write = _safe_int(row.get("cache_write_tokens"))
    out = _safe_int(row.get("output_tokens"))
    reasoning = _safe_int(row.get("reasoning_tokens"))
    raw_total = 0
    raw_blob = row.get("raw")
    if isinstance(raw_blob, str) and raw_blob.startswith("{"):
        try:
            parsed = json.loads(raw_blob)
            if isinstance(parsed, dict):
                raw_total = _safe_int(parsed.get("totalTokens") or parsed.get("total_tokens"))
        except ValueError:
            raw_total = 0

    # MiniMax Code's pi-agent runtime records uncached input separately from cacheRead/cacheWrite.
    # Verify against raw.totalTokens when available to stay accurate if a provider logs inclusive input.
    additive_in = raw_in + cache_read + cache_write
    if raw_total > 0 and raw_in >= cache_read + cache_write and abs((raw_in + out) - raw_total) <= 2:
        total_in = raw_in
    else:
        total_in = additive_in

    if raw_total > 0 and out >= reasoning and abs((total_in + out) - raw_total) <= 2:
        total_out = out
    else:
        total_out = out + reasoning
    total = total_in + total_out
    return total_in, cache_read, cache_write, total_out, reasoning, total


def scan_minimax_sources(
    conn: sqlite3.Connection, roots: list[Path], tz: ZoneInfo, scan_version: int
) -> tuple[int, int, int, int, set[str]]:
    """Incrementally scan MiniMax Code runtime-state.sqlite (WAL-aware)."""
    scanned = events = invalid = bytes_read = 0
    tracked: set[str] = set()
    for db in _discover_minimax_dbs(roots):
        path_text = str(db)
        tracked.add(path_text)
        try:
            stat = db.stat()
        except OSError:
            continue
        sig = _sqlite_db_sig(db)
        sig_hex = hashlib.sha256(repr(sig).encode("utf-8")).hexdigest()[:24] if sig else ""
        stored = conn.execute("SELECT * FROM files WHERE path = ?", (path_text,)).fetchone()
        prev_state: dict[str, Any] = {}
        if stored is not None:
            try:
                prev_state = json.loads(stored["state_json"] or "{}")
            except ValueError:
                prev_state = {}
        if (
            stored is not None
            and stored["scan_version"] == scan_version
            and sig_hex
            and prev_state.get("db_sig") == sig_hex
        ):
            continue

        fallback_day = datetime.fromtimestamp(stat.st_mtime, tz).date()
        row_events = 0
        max_id = 0
        try:
            with _read_sqlite(db) as mconn:
                tables = {r[0] for r in mconn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "local_runtime_token_usage" not in tables:
                    continue
                sessions: dict[str, dict[str, Any]] = {}
                if "local_runtime_sessions" in tables:
                    s_cols = {r["name"] for r in mconn.execute("PRAGMA table_info(local_runtime_sessions)")}
                    wanted = [
                        c for c in (
                            "session_id", "agent_name", "runtime", "session_kind",
                            "parent_session_id", "workspace_dir", "project_workspace_dir",
                        ) if c in s_cols
                    ]
                    if "session_id" in wanted:
                        for s in mconn.execute("SELECT " + ",".join(wanted) + " FROM local_runtime_sessions"):
                            sd = dict(s)
                            sessions[str(sd.get("session_id") or "")] = sd

                max_id = int(
                    mconn.execute("SELECT COALESCE(MAX(id), 0) FROM local_runtime_token_usage").fetchone()[0] or 0
                )
                prev_last_id = int(prev_state.get("last_usage_id", 0) or 0)
                can_incremental = (
                    stored is not None
                    and stored["scan_version"] == scan_version
                    and stored["inode"] == stat.st_ino
                    and max_id >= prev_last_id
                )
                if not can_incremental:
                    conn.execute("DELETE FROM usage_events WHERE file_path = ?", (path_text,))
                    start_id = 0
                else:
                    start_id = prev_last_id

                query = (
                    "SELECT id, session_id, agent_name, framework_type, model, ts, "
                    "input_tokens, output_tokens, reasoning_tokens, cache_read_tokens, "
                    "cache_write_tokens, raw FROM local_runtime_token_usage "
                    "WHERE id > ? ORDER BY id"
                )
                for r in mconn.execute(query, (start_id,)):
                    d = dict(r)
                    total_in, cache_read, cache_write, total_out, reasoning, total = _minimax_normalize_tokens(d)
                    if total <= 0:
                        continue
                    sid = str(d.get("session_id") or "")
                    sinfo = sessions.get(sid, {})
                    cwd = str(
                        sinfo.get("project_workspace_dir")
                        or sinfo.get("workspace_dir")
                        or "unknown"
                    )
                    raw_prov, clean_model = _split_provider_model(str(d.get("model") or "unknown"))
                    model = clean_model or "unknown"
                    provider = infer_model_provider(model, raw_prov or "minimax")
                    day, local_hour, weekday, ts_norm = _local_dims(d.get("ts"), tz, fallback_day)
                    is_sub = bool(sinfo.get("parent_session_id") or sinfo.get("session_kind") == "task")
                    nick = str(d.get("agent_name") or sinfo.get("agent_name") or "")
                    surface = str(sinfo.get("runtime") or d.get("framework_type") or "desktop")
                    _insert_event(
                        conn,
                        file_path=path_text,
                        line_no=int(d["id"]),
                        timestamp=ts_norm,
                        day=day,
                        local_hour=local_hour,
                        weekday=weekday,
                        cwd=cwd,
                        model=model,
                        session_id=f"minimax:{sid}" if sid else f"minimax:row:{d['id']}",
                        originator="minimax_code",
                        source_surface=surface,
                        cli_version="minimax-code",
                        reasoning_effort="high" if reasoning > 0 else infer_reasoning_effort(model),
                        agent_type="subagent" if is_sub else "main",
                        agent_nickname=nick,
                        model_provider=provider,
                        agent_tool="minimax_code",
                        input_tokens=total_in,
                        cached_input_tokens=min(cache_read, total_in),
                        cache_write_input_tokens=cache_write,
                        output_tokens=total_out,
                        reasoning_output_tokens=reasoning,
                        total_tokens=total,
                    )
                    row_events += 1
        except (OSError, sqlite3.Error):
            invalid += 1
            continue

        wal_size = 0
        try:
            wal_size = Path(str(db) + "-wal").stat().st_size
        except OSError:
            pass
        _save_file_record(
            conn,
            db,
            stat,
            max_id,
            max_id,
            {"tool": "minimax_code", "db_sig": sig_hex, "last_usage_id": max_id},
            scan_version,
        )
        scanned += 1
        events += row_events
        bytes_read += stat.st_size + wal_size
    return scanned, events, invalid, bytes_read, tracked


def collect_minimax_nodes(
    roots: list[Path], resolver, now: float, include_task_excerpt: bool = False
) -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_sids: set[str] = set()

    for db in _discover_minimax_dbs(roots):
        cache_key = f"minimax_graph:{db}"
        sig = _sqlite_db_sig(db)
        cached = _cache_get_db(cache_key, sig)
        if cached is None:
            try:
                with _read_sqlite(db) as mconn:
                    tables = {r[0] for r in mconn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if "local_runtime_sessions" not in tables:
                        _cache_set_db(cache_key, sig, [])
                        continue
                    s_cols = {r["name"] for r in mconn.execute("PRAGMA table_info(local_runtime_sessions)")}
                    wanted = [
                        c for c in (
                            "session_id", "agent_name", "runtime", "session_kind", "status",
                            "archived", "visibility", "parent_session_id", "workspace_dir",
                            "project_workspace_dir", "title", "created_at_ms", "updated_at_ms",
                        ) if c in s_cols
                    ]
                    if "session_id" not in wanted:
                        _cache_set_db(cache_key, sig, [])
                        continue
                    order_col = "updated_at_ms" if "updated_at_ms" in s_cols else "rowid"
                    sessions = [
                        dict(r)
                        for r in mconn.execute(
                            f"SELECT {','.join(wanted)} FROM local_runtime_sessions ORDER BY {order_col} DESC LIMIT 120"
                        )
                    ]

                    agent_states: dict[str, dict[str, Any]] = {}
                    if "local_runtime_session_agent_state" in tables:
                        for r in mconn.execute(
                            "SELECT session_id, terminal_outcome, event_id, updated_at_ms FROM local_runtime_session_agent_state"
                        ):
                            agent_states[str(r["session_id"])] = dict(r)

                    locks: dict[str, dict[str, Any]] = {}
                    if "local_runtime_session_locks" in tables:
                        for r in mconn.execute(
                            "SELECT session_id, owner_kind, acquired_at_ms, expires_at_ms FROM local_runtime_session_locks"
                        ):
                            locks[str(r["session_id"])] = dict(r)

                    pending_questions: set[str] = set()
                    if "questionnaire_requests" in tables:
                        for r in mconn.execute(
                            "SELECT DISTINCT session_id FROM questionnaire_requests "
                            "WHERE COALESCE(status, '') NOT IN ('answered', 'dismissed', 'completed', 'cancelled')"
                        ):
                            pending_questions.add(str(r["session_id"]))

                    running_subagent_owners: set[str] = set()
                    if "local_runtime_background_tasks" in tables:
                        for r in mconn.execute(
                            "SELECT DISTINCT owner_session_id FROM local_runtime_background_tasks "
                            "WHERE kind='subagent' AND status='running' AND COALESCE(is_deleted, 0)=0"
                        ):
                            running_subagent_owners.add(str(r["owner_session_id"]))

                    has_usage = "local_runtime_token_usage" in tables
                    has_msgs = "local_runtime_message_rows" in tables
                    prepared: list[dict[str, Any]] = []
                    for s in sessions:
                        sid = str(s.get("session_id") or "")
                        if not sid:
                            continue
                        if str(s.get("visibility") or "") == "hidden" and not s.get("parent_session_id"):
                            continue
                        model = "unknown"
                        usage_ts_ms = 0
                        if has_usage:
                            urow = mconn.execute(
                                "SELECT model, ts FROM local_runtime_token_usage "
                                "WHERE session_id=? ORDER BY ts DESC, id DESC LIMIT 1",
                                (sid,),
                            ).fetchone()
                            if urow:
                                _, clean_model = _split_provider_model(str(urow["model"] or "unknown"))
                                model = clean_model or "unknown"
                                usage_ts_ms = _safe_int(urow["ts"])

                        last_activity = "整理工作结果"
                        last_user = ""
                        msg_ts_ms = 0
                        if has_msgs:
                            mrow = mconn.execute(
                                "SELECT role, created_at_ms, data_json FROM local_runtime_message_rows "
                                "WHERE session_id=? ORDER BY id DESC LIMIT 1",
                                (sid,),
                            ).fetchone()
                            if mrow:
                                msg_ts_ms = _safe_int(mrow["created_at_ms"])
                                try:
                                    md = json.loads(mrow["data_json"] or "{}")
                                except ValueError:
                                    md = {}
                                if isinstance(md, dict):
                                    tcs = md.get("tool_calls") or []
                                    if isinstance(tcs, list) and tcs:
                                        last_tc = tcs[-1]
                                        tname = (
                                            (last_tc.get("tool_name") or last_tc.get("name") or "")
                                            if isinstance(last_tc, dict) else ""
                                        )
                                        last_activity = _activity_for_tool_name(str(tname))
                                    elif mrow["role"] == "user":
                                        last_activity = "推进当前工作"
                                    elif md.get("thinking_content") and not md.get("msg_content"):
                                        last_activity = "推进当前工作"
                            urow_msg = mconn.execute(
                                "SELECT data_json FROM local_runtime_message_rows "
                                "WHERE session_id=? AND role='user' ORDER BY id DESC LIMIT 1",
                                (sid,),
                            ).fetchone()
                            if urow_msg:
                                try:
                                    ud = json.loads(urow_msg["data_json"] or "{}")
                                except ValueError:
                                    ud = {}
                                if isinstance(ud, dict):
                                    last_user = _minimax_extract_text(
                                        ud.get("msg_content") if "msg_content" in ud else ud.get("content")
                                    )

                        st_row = agent_states.get(sid) or {}
                        lk_row = locks.get(sid) or {}
                        prepared.append({
                            "session": s,
                            "model": model,
                            "usage_ts_ms": usage_ts_ms,
                            "msg_ts_ms": msg_ts_ms,
                            "last_activity": last_activity,
                            "last_user": last_user,
                            "state_outcome": st_row.get("terminal_outcome"),
                            "state_event_id": str(st_row.get("event_id") or ""),
                            "state_updated_ms": _safe_int(st_row.get("updated_at_ms")),
                            "lock_expires_ms": _safe_int(lk_row.get("expires_at_ms")),
                            "lock_kind": str(lk_row.get("owner_kind") or ""),
                            "has_pending_question": sid in pending_questions,
                            "has_running_subagent": sid in running_subagent_owners,
                        })
                cached = prepared
                _cache_set_db(cache_key, sig, cached)
            except (OSError, sqlite3.Error):
                continue

        for entry in cached:
            s = entry["session"]
            sid = str(s.get("session_id") or "")
            if not sid or sid in seen_sids:
                continue
            seen_sids.add(sid)
            cwd = str(s.get("project_workspace_dir") or s.get("workspace_dir") or "unknown")
            project_name, project_path = resolver.resolve(cwd)
            parent_raw = str(s.get("parent_session_id") or "")
            is_sub = bool(parent_raw or s.get("session_kind") == "task")
            node_id = f"minimax:{sid}"
            parent_id = f"minimax:{parent_raw}" if parent_raw else None

            created_ms = _safe_int(s.get("created_at_ms"))
            updated_ms = max(
                _safe_int(s.get("updated_at_ms")),
                entry["state_updated_ms"],
                entry["usage_ts_ms"],
                entry["msg_ts_ms"],
            )
            created_ts = (created_ms / 1000.0) if created_ms > 0 else now
            last_ts = (updated_ms / 1000.0) if updated_ms > 0 else created_ts
            age = now - last_ts

            archived = bool(s.get("archived"))
            raw_status = str(s.get("status") or "").lower()
            outcome = str(entry["state_outcome"] or "").lower()
            lock_active = entry["lock_expires_ms"] > int(now * 1000) and entry["lock_kind"] == "turn"
            in_progress = (
                lock_active
                or raw_status in {"started", "running", "in_progress", "active"}
                or (not outcome and "running" in entry["state_event_id"].lower())
            )
            activity = entry["last_activity"]

            if archived:
                status = "archived"
                reason = "MiniMax Code 会话已归档；不代表业务目标完成"
            elif entry["has_pending_question"]:
                status = "waiting_user"
                activity = "等待用户回应"
                reason = "MiniMax Code 正在等待用户确认"
            elif outcome in {"failed", "error"}:
                status = "failed"
                reason = "MiniMax Code 本轮执行失败"
            elif outcome in {"cancelled", "canceled", "aborted", "interrupted"}:
                status = "interrupted"
                reason = "MiniMax Code 会话已中断"
            elif outcome == "completed" and not lock_active:
                status = "idle"
                reason = "MiniMax Code 最新本地回合已结束；不代表整个项目完成"
            elif in_progress and -30 <= age <= FRESH_SECONDS:
                if entry["has_running_subagent"]:
                    status = "waiting_agents"
                    activity = "等待其他代理返回"
                    reason = "最近 5 分钟内 MiniMax Code 正在等待子代理任务返回"
                else:
                    status = "working"
                    reason = "最近 5 分钟内 MiniMax Code 有活跃执行回合记录"
            elif in_progress and age > FRESH_SECONDS:
                status = "unknown"
                reason = "未结束记录已超过 5 分钟；无法确认是否仍在运行"
            else:
                status = "idle"
                reason = "MiniMax Code 最新本地会话记录；本轮结束不等于项目完成"

            raw_agent = str(s.get("agent_name") or "").strip()
            agent_label = raw_agent.capitalize() if raw_agent else ("MiniMax Subagent" if is_sub else "MiniMax Code")
            title = _brief(s.get("title") or entry["last_user"] or f"MiniMax Code · {project_name}", 180)
            excerpt = _brief(entry["last_user"] or title, 140) if include_task_excerpt else title

            nodes.append(
                {
                    "id": node_id,
                    "usage_key": hashlib.sha256(node_id.encode("utf-8")).hexdigest()[:24],
                    "kind": "subagent" if is_sub else "session",
                    "agent_tool": "minimax_code",
                    "agent_tool_label": "MiniMax Code",
                    "title": title,
                    "task_summary": excerpt or title,
                    "task_source": "current_request_excerpt" if include_task_excerpt and entry["last_user"] else "session_title",
                    "agent_name": _brief(agent_label, 45),
                    "agent_role": _brief(raw_agent or ("subagent" if is_sub else "default"), 40),
                    "model": _brief(entry["model"], 60),
                    "reasoning_effort": infer_reasoning_effort(entry["model"]),
                    "project": project_name,
                    "project_id": project_path,
                    "cwd": cwd,
                    "created_at": created_ts,
                    "archived": archived,
                    "parent_agent_id": parent_id,
                    "owner_session_id": parent_id if (is_sub and parent_id) else node_id,
                    "created_by": None,
                    "status": status,
                    "status_label": _status_label(status),
                    "status_reason": reason,
                    "last_activity_at": last_ts,
                    "current_activity": activity,
                    "turn_status": outcome or raw_status or None,
                    "status_source": "minimax_local_db",
                }
            )
            if parent_id:
                edges.append(
                    {"source": parent_id, "target": node_id, "kind": "subagent", "provenance": "native_spawn"}
                )
    return nodes, edges


# ---------------------------------------------------------------------------
# Unified Orchestration Entrypoints
# ---------------------------------------------------------------------------

def scan_additional_tools(
    conn: sqlite3.Connection,
    sources: dict[str, list[Path]],
    tz: ZoneInfo,
    scan_version: int,
    quiet: bool = False,
) -> tuple[int, int, int, int, int, int, set[str]]:
    """Scan all non-Codex agent tools; return (discovered, scanned, unchanged, events, invalid, bytes_read, paths)."""
    discovered = scanned = unchanged = events = invalid = bytes_read = 0
    discovered_paths: set[str] = set()

    # Claude Code
    claude_files = _discover_claude_files(sources.get("claude_code", []))
    discovered += len(claude_files)
    for path in claude_files:
        discovered_paths.add(str(path))
        try:
            changed, ev, inv, br = scan_claude_file(conn, path, tz, scan_version)
        except OSError:
            continue
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1

    # Gemini CLI
    gemini_roots = sources.get("gemini_cli", [])
    gemini_files = _discover_gemini_files(gemini_roots)
    gemini_maps = {r: _gemini_project_map(r) for r in gemini_roots}
    discovered += len(gemini_files)
    for root, path in gemini_files:
        discovered_paths.add(str(path))
        try:
            changed, ev, inv, br = scan_gemini_file(conn, root, path, gemini_maps[root], tz, scan_version)
        except OSError:
            continue
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1

    # Antigravity (IDE + CLI)
    agy_roots = sources.get("antigravity", [])
    agy_summaries = {r: _load_antigravity_summaries(r) for r in agy_roots}
    agy_files = _discover_antigravity_transcripts(agy_roots)
    discovered += len(agy_files)
    for root, conv_id, path in agy_files:
        discovered_paths.add(str(path))
        try:
            changed, ev, inv, br = scan_antigravity_file(
                conn, root, conv_id, path, agy_summaries[root].get(conv_id, {}), tz, scan_version
            )
        except OSError:
            continue
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1

    # OpenCode
    oc_roots = sources.get("opencode", [])
    for r in oc_roots:
        if (r / "opencode.db").is_file():
            discovered += 1
            discovered_paths.add(str(r / "opencode.db"))
    oc_sc, oc_ev, oc_inv, oc_br = scan_opencode_sources(conn, oc_roots, tz, scan_version)
    scanned += oc_sc
    events += oc_ev
    invalid += oc_inv
    bytes_read += oc_br

    # Cursor
    cursor_files = _discover_cursor_transcripts(sources.get("cursor", []))
    discovered += len(cursor_files)
    for path in cursor_files:
        discovered_paths.add(str(path))
        try:
            changed, ev, inv, br = scan_cursor_file(conn, path, tz, scan_version)
        except OSError:
            continue
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1

    # Oh My Pi & pi
    for pi_tool in ("oh_my_pi", "pi"):
        pi_files = _discover_pi_family_files(sources.get(pi_tool, []))
        discovered += len(pi_files)
        for path in pi_files:
            discovered_paths.add(str(path))
            try:
                changed, ev, inv, br = scan_pi_family_file(conn, path, pi_tool, tz, scan_version)
            except OSError:
                continue
            if changed:
                scanned += 1
                events += ev
                invalid += inv
                bytes_read += br
            else:
                unchanged += 1

    # DeepSeek Harness
    dsh_logs, dsh_caches = _discover_dsh_files(sources.get("deepseek_harness", []))
    dsh_covered_sids: set[str] = set()
    discovered += len(dsh_logs)
    for path in dsh_logs:
        discovered_paths.add(str(path))
        try:
            changed, ev, inv, br, sid = scan_dsh_file(conn, path, tz, scan_version)
        except OSError:
            continue
        dsh_covered_sids.add(sid)
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1
    for cpath in dsh_caches:
        if _dsh_session_id_from_path(cpath) in dsh_covered_sids:
            continue
        discovered += 1
        discovered_paths.add(str(cpath))
        try:
            changed, ev, inv, br, _ = scan_dsh_file(conn, cpath, tz, scan_version)
        except OSError:
            continue
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1

    # Grok CLI
    grok_dirs, grok_unified = _discover_grok_sessions(sources.get("grok", []))
    grok_covered: set[str] = set()
    discovered += len(grok_dirs)
    for sdir in grok_dirs:
        try:
            changed, ev, inv, br, sid, tracked = scan_grok_session_dir(conn, sdir, tz, scan_version)
        except OSError:
            continue
        discovered_paths |= tracked
        if sid:
            grok_covered.add(sid)
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1
    for ulog in grok_unified:
        discovered += 1
        discovered_paths.add(str(ulog))
        try:
            changed, ev, inv, br = scan_grok_unified_log(conn, ulog, grok_covered, tz, scan_version)
        except OSError:
            continue
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1

    # ZCode
    zcode_files = _discover_zcode_files(sources.get("zcode", []))
    discovered += len(zcode_files)
    for path in zcode_files:
        discovered_paths.add(str(path))
        try:
            changed, ev, inv, br = scan_zcode_file(conn, path, tz, scan_version)
        except OSError:
            continue
        if changed:
            scanned += 1
            events += ev
            invalid += inv
            bytes_read += br
        else:
            unchanged += 1

    # MiniMax Code
    mm_sc, mm_ev, mm_inv, mm_br, mm_paths = scan_minimax_sources(
        conn, sources.get("minimax_code", []), tz, scan_version
    )
    discovered += len(mm_paths)
    discovered_paths |= mm_paths
    scanned += mm_sc
    unchanged += max(0, len(mm_paths) - mm_sc)
    events += mm_ev
    invalid += mm_inv
    bytes_read += mm_br

    return discovered, scanned, unchanged, events, invalid, bytes_read, discovered_paths


def collect_additional_graph_nodes(
    sources: dict[str, list[Path]],
    resolver,
    now: float,
    include_task_excerpt: bool = False,
) -> tuple[list[dict], list[dict]]:
    """Collect read-only Agent Office nodes/edges from all non-Codex agent tools."""
    nodes: list[dict] = []
    edges: list[dict] = []

    for collector, key in (
        (collect_claude_nodes, "claude_code"),
        (collect_gemini_nodes, "gemini_cli"),
        (collect_antigravity_nodes, "antigravity"),
        (collect_opencode_nodes, "opencode"),
        (collect_cursor_nodes, "cursor"),
        (lambda r, res, n, include_task_excerpt=False: collect_pi_family_nodes(r, "oh_my_pi", res, n, include_task_excerpt=include_task_excerpt), "oh_my_pi"),
        (lambda r, res, n, include_task_excerpt=False: collect_pi_family_nodes(r, "pi", res, n, include_task_excerpt=include_task_excerpt), "pi"),
        (collect_dsh_nodes, "deepseek_harness"),
        (collect_grok_nodes, "grok"),
        (collect_zcode_nodes, "zcode"),
        (collect_minimax_nodes, "minimax_code"),
    ):
        roots = sources.get(key) or []
        if not roots:
            continue
        try:
            n, e = collector(roots, resolver, now, include_task_excerpt=include_task_excerpt)
            nodes.extend(n)
            edges.extend(e)
        except Exception:
            continue
    return nodes, edges
