"""Subscription quota tracking, reset countdowns, and empirical remaining-token estimation.

Auto-discovers Codex rate_limits from local & synced snapshots (supporting dynamic
primary/secondary windows, multiple limit_ids, plan_type, and credits), and supports
user-declared subscriptions/budgets in config.json for Claude Code, Antigravity,
Cursor, OpenCode, and pay-as-you-go API accounts.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from cloud_sync import ensure_sync_tables


PLAN_LABELS = {
    "pro": "Pro",
    "plus": "Plus",
    "team": "Team",
    "enterprise": "Enterprise",
    "free": "Free",
    "go": "Go",
    "max": "Max",
    "max_5x": "Max 5x",
    "max_20x": "Max 20x",
    "ultra": "Ultra",
}

# Built-in optional presets for config.json subscriptions (used when user specifies "preset").
SUBSCRIPTION_PRESETS: dict[str, dict[str, Any]] = {
    "codex_plus": {
        "name": "Codex Plus",
        "tool": "codex",
        "provider": "openai",
        "plan": "Plus",
        "windows": [
            {"slot": "primary", "window_minutes": 300, "estimated_window_usd": 12.0},
            {"slot": "secondary", "window_minutes": 10080, "estimated_window_usd": 65.0},
        ],
    },
    "codex_pro": {
        "name": "Codex Pro",
        "tool": "codex",
        "provider": "openai",
        "plan": "Pro",
        "windows": [
            {"slot": "primary", "window_minutes": 10080, "estimated_window_usd": 500.0},
        ],
    },
    "claude_pro": {
        "name": "Claude Pro",
        "tool": "claude_code",
        "provider": "anthropic",
        "plan": "Pro",
        "windows": [
            {"slot": "primary", "window_minutes": 300, "estimated_window_usd": 12.0},
            {"slot": "secondary", "window_minutes": 10080, "estimated_window_usd": 75.0},
        ],
    },
    "claude_max_5x": {
        "name": "Claude Max 5x",
        "tool": "claude_code",
        "provider": "anthropic",
        "plan": "Max 5x",
        "windows": [
            {"slot": "primary", "window_minutes": 300, "estimated_window_usd": 60.0},
            {"slot": "secondary", "window_minutes": 10080, "estimated_window_usd": 350.0},
        ],
    },
    "claude_max_20x": {
        "name": "Claude Max 20x",
        "tool": "claude_code",
        "provider": "anthropic",
        "plan": "Max 20x",
        "windows": [
            {"slot": "primary", "window_minutes": 300, "estimated_window_usd": 200.0},
            {"slot": "secondary", "window_minutes": 10080, "estimated_window_usd": 1200.0},
        ],
    },
    "antigravity_pro": {
        "name": "Antigravity Pro",
        "tool": "antigravity",
        "provider": "google",
        "plan": "Pro",
        "windows": [
            {"slot": "primary", "window_minutes": 300, "estimated_window_usd": 25.0},
            {"slot": "secondary", "window_minutes": 10080, "estimated_window_usd": 180.0},
        ],
    },
    "antigravity_ultra": {
        "name": "Antigravity Ultra",
        "tool": "antigravity",
        "provider": "google",
        "plan": "Ultra",
        "windows": [
            {"slot": "primary", "window_minutes": 300, "estimated_window_usd": 120.0},
            {"slot": "secondary", "window_minutes": 10080, "estimated_window_usd": 750.0},
        ],
    },
    "cursor_pro": {
        "name": "Cursor Pro",
        "tool": "cursor",
        "provider": "cursor",
        "plan": "Pro",
        "monthly_budget_usd": 20.0,
    },
}

TOOL_DISPLAY = {
    "codex": {"label": "Codex", "provider": "openai", "color": "#10a37f"},
    "claude_code": {"label": "Claude Code", "provider": "anthropic", "color": "#d97757"},
    "gemini_cli": {"label": "Gemini CLI", "provider": "google", "color": "#3b82f6"},
    "antigravity": {"label": "Antigravity", "provider": "google", "color": "#6366f1"},
    "cursor": {"label": "Cursor", "provider": "cursor", "color": "#0ea5e9"},
    "opencode": {"label": "OpenCode", "provider": "opencode", "color": "#f59e0b"},
    "oh_my_pi": {"label": "Oh My Pi", "provider": "multi", "color": "#ec4899"},
    "pi": {"label": "pi", "provider": "multi", "color": "#8b5cf6"},
    "deepseek_harness": {"label": "DeepSeek Harness", "provider": "deepseek", "color": "#2563eb"},
    "grok": {"label": "Grok", "provider": "xai", "color": "#334155"},
    "zcode": {"label": "ZCode", "provider": "zhipu", "color": "#14b8a6"},
    "minimax_code": {"label": "MiniMax Code", "provider": "minimax", "color": "#f43f5e"},
}


def format_window_label(window_minutes: int) -> str:
    if window_minutes <= 0:
        return "周期窗口"
    if window_minutes % 10080 == 0:
        weeks = window_minutes // 10080
        return "7 天窗口" if weeks == 1 else f"{weeks * 7} 天窗口"
    if window_minutes % 1440 == 0:
        days = window_minutes // 1440
        return f"{days} 天窗口"
    if window_minutes % 60 == 0:
        hours = window_minutes // 60
        return f"{hours} 小时窗口"
    return f"{window_minutes} 分钟窗口"


def _parse_utc(value: Any) -> datetime | None:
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
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _iso_utc(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def extract_codex_quota_snapshot(
    timestamp_value: Any,
    payload: dict[str, Any],
    device_id: str,
) -> dict[str, Any] | None:
    """Extract normalized quota snapshot from a Codex token_count event payload."""
    rl = payload.get("rate_limits")
    if not isinstance(rl, dict):
        return None
    dt = _parse_utc(timestamp_value)
    if dt is None:
        return None

    windows: list[dict[str, Any]] = []
    for slot in ("primary", "secondary"):
        raw_w = rl.get(slot)
        if not isinstance(raw_w, dict):
            continue
        try:
            used_pct = max(0.0, min(100.0, float(raw_w.get("used_percent", 0.0))))
        except (TypeError, ValueError):
            continue
        try:
            window_minutes = int(raw_w.get("window_minutes") or 0)
        except (TypeError, ValueError):
            window_minutes = 0
        reset_dt = _parse_utc(raw_w.get("resets_at"))
        windows.append(
            {
                "slot": slot,
                "window_minutes": window_minutes,
                "used_percent": round(used_pct, 2),
                "resets_at": _iso_utc(reset_dt),
                "resets_at_epoch": int(reset_dt.timestamp()) if reset_dt else 0,
            }
        )

    credits_raw = rl.get("credits")
    credits: dict[str, Any] = {}
    if isinstance(credits_raw, dict) and (credits_raw.get("has_credits") or credits_raw.get("unlimited")):
        balance_val: float | None = None
        if credits_raw.get("balance") is not None:
            try:
                balance_val = round(float(credits_raw["balance"]), 4)
            except (TypeError, ValueError):
                balance_val = None
        credits = {
            "has_credits": bool(credits_raw.get("has_credits")),
            "unlimited": bool(credits_raw.get("unlimited")),
            "balance": balance_val,
        }

    if not windows and not credits:
        return None

    limit_id = str(rl.get("limit_id") or "codex").strip() or "codex"
    limit_name = str(rl.get("limit_name") or "").strip()
    plan_type = str(rl.get("plan_type") or "").strip().lower()

    return {
        "device_id": device_id,
        "provider": "openai",
        "subscription_id": "codex",
        "limit_id": limit_id,
        "limit_name": limit_name,
        "plan_type": plan_type,
        "captured_at": _iso_utc(dt),
        "windows": windows,
        "credits": credits,
        "source": "codex_log",
    }


def save_quota_snapshot(conn: sqlite3.Connection, snapshot: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT OR REPLACE INTO quota_snapshots (
            device_id, provider, subscription_id, limit_id, limit_name,
            plan_type, captured_at, windows_json, credits_json, source
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snapshot["device_id"],
            snapshot["provider"],
            snapshot["subscription_id"],
            snapshot["limit_id"],
            snapshot.get("limit_name", ""),
            snapshot.get("plan_type", ""),
            snapshot["captured_at"],
            json.dumps(snapshot.get("windows") or [], ensure_ascii=False, separators=(",", ":")),
            json.dumps(snapshot.get("credits") or {}, ensure_ascii=False, separators=(",", ":")),
            snapshot.get("source", "local_log"),
        ),
    )


def _parse_window_minutes_hint(window_text: str, bucket_id: str = "") -> int:
    text = f"{window_text} {bucket_id}".lower()
    if "weekly" in text or "week" in text or "7d" in text:
        return 10080
    if "daily" in text or "24h" in text or "1d" in text:
        return 1440
    m_hr = re.search(r"(\d+)\s*h(?:our)?", text)
    if m_hr:
        return int(m_hr.group(1)) * 60
    m_day = re.search(r"(\d+)\s*d(?:ay)?", text)
    if m_day:
        return int(m_day.group(1)) * 1440
    m_min = re.search(r"(\d+)\s*m(?:in)?", text)
    if m_min:
        return int(m_min.group(1))
    return 0


def _slug_limit_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return slug or "default"


def _antigravity_models_for_group(limit_id: str, limit_name: str) -> list[str] | None:
    label = f"{limit_id} {limit_name}".lower()
    if "gemini" in label:
        return ["gemini", "neon", "hydrogen", "carbon", "argon", "orchestrator"]
    if "claude" in label or "gpt" in label or "3p" in label:
        return ["claude", "opus", "sonnet", "haiku", "gpt"]
    return None


def find_antigravity_cli(config: dict[str, Any] | None = None) -> str | None:
    """Locate the official Antigravity CLI (`agy`) binary without probing private services."""
    candidates: list[str] = []
    if isinstance(config, dict) and config.get("antigravity_cli_path"):
        candidates.append(str(Path(str(config["antigravity_cli_path"])).expanduser()))
    if os.environ.get("AGY_BIN"):
        candidates.append(str(Path(os.environ["AGY_BIN"]).expanduser()))
    which_agy = shutil.which("agy")
    if which_agy:
        candidates.append(which_agy)
    for rel in (
        "~/.local/bin/agy",
        "~/.gemini/antigravity/bin/agy",
        "~/.antigravity/bin/agy",
        "/opt/homebrew/bin/agy",
        "/usr/local/bin/agy",
    ):
        candidates.append(str(Path(rel).expanduser()))
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def parse_antigravity_usage_payload(
    usage_payload: dict[str, Any],
    device_id: str,
    credits_payload: dict[str, Any] | None = None,
    captured_at: datetime | None = None,
    plan_type: str = "",
) -> list[dict[str, Any]]:
    """Parse structured JSON from `agy -p /usage --output-format json` into quota_snapshots."""
    if not isinstance(usage_payload, dict):
        return []
    cmd = usage_payload.get("command")
    data = cmd.get("data") if isinstance(cmd, dict) else usage_payload.get("data")
    if not isinstance(data, dict):
        return []
    groups = data.get("groups")
    if not isinstance(groups, list) or not groups:
        return []

    credits: dict[str, Any] = {}
    if isinstance(credits_payload, dict):
        c_cmd = credits_payload.get("command")
        c_data = c_cmd.get("data") if isinstance(c_cmd, dict) else credits_payload.get("data")
        if isinstance(c_data, dict) and c_data.get("remaining_credits") is not None:
            try:
                credits = {
                    "has_credits": True,
                    "unlimited": False,
                    "balance": round(float(c_data["remaining_credits"]), 4),
                }
            except (TypeError, ValueError):
                credits = {}

    now_dt = (captured_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    captured_iso = _iso_utc(now_dt)
    snapshots: list[dict[str, Any]] = []

    for idx, grp in enumerate(groups):
        if not isinstance(grp, dict):
            continue
        group_name = str(grp.get("name") or f"Group {idx + 1}").strip()
        limit_id = _slug_limit_id(group_name)
        raw_buckets = grp.get("buckets")
        if not isinstance(raw_buckets, list):
            continue
        windows: list[dict[str, Any]] = []
        # Sort shorter windows first (5h before weekly) so the immediate limit is easy to read.
        parsed_buckets: list[tuple[int, dict[str, Any]]] = []
        for b_idx, b in enumerate(raw_buckets):
            if not isinstance(b, dict):
                continue
            rem_frac_raw = b.get("remaining_fraction")
            if rem_frac_raw is None:
                continue
            try:
                rem_frac = max(0.0, min(1.0, float(rem_frac_raw)))
            except (TypeError, ValueError):
                continue
            used_pct = round((1.0 - rem_frac) * 100.0, 2)
            wm = _parse_window_minutes_hint(str(b.get("window") or ""), str(b.get("id") or ""))
            reset_dt = _parse_utc(b.get("reset_time"))
            # 1970-01-01T00:00:00Z means the rolling window has not been triggered yet.
            reset_ep = int(reset_dt.timestamp()) if reset_dt and reset_dt.timestamp() > 86400 * 365 else 0
            parsed_buckets.append(
                (
                    wm or 999999,
                    {
                        "slot": str(b.get("id") or ("primary" if b_idx == 0 else "secondary")),
                        "window_minutes": wm,
                        "used_percent": used_pct,
                        "resets_at": _iso_utc(reset_dt) if reset_ep > 0 else "",
                        "resets_at_epoch": reset_ep,
                    },
                )
            )
        parsed_buckets.sort(key=lambda pair: pair[0])
        windows = [item for _, item in parsed_buckets]
        if not windows:
            continue
        snapshots.append(
            {
                "device_id": device_id,
                "provider": "google",
                "subscription_id": "antigravity",
                "limit_id": limit_id,
                "limit_name": group_name,
                "plan_type": str(plan_type or "").strip(),
                "captured_at": captured_iso,
                "windows": windows,
                "credits": credits if idx == 0 else {},
                "source": "antigravity_cli",
            }
        )
    return snapshots


def _extract_last_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    return None


def collect_antigravity_cli_quotas(
    conn: sqlite3.Connection,
    device_id: str,
    config: dict[str, Any] | None = None,
    min_interval_seconds: int = 300,
    force: bool = False,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """On-demand quota fetch via official `agy -p /usage --output-format json` with cooldown."""
    ensure_sync_tables(conn)
    cfg = config if isinstance(config, dict) else {}
    if cfg.get("antigravity_quota_probe") is False:
        return {"ok": False, "skipped": True, "reason": "disabled"}

    agy_bin = find_antigravity_cli(cfg)
    if not agy_bin:
        return {"ok": False, "skipped": True, "reason": "agy_not_installed"}

    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if not force and min_interval_seconds > 0:
        row = conn.execute(
            """
            SELECT MAX(captured_at) AS latest
            FROM quota_snapshots
            WHERE device_id = ? AND subscription_id = 'antigravity' AND source = 'antigravity_cli'
            """,
            (device_id,),
        ).fetchone()
        latest_dt = _parse_utc(row["latest"]) if row and row["latest"] else None
        if latest_dt is not None and (now_dt - latest_dt).total_seconds() < min_interval_seconds:
            return {"ok": True, "skipped": True, "reason": "cooldown", "captured_at": row["latest"]}

    try:
        usage_proc = subprocess.run(
            [agy_bin, "-p", "/usage", "--output-format", "json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": f"agy /usage 失败：{exc}"}

    if usage_proc.returncode != 0:
        return {"ok": False, "error": f"agy /usage 退出码 {usage_proc.returncode}"}

    usage_json = _extract_last_json_object(usage_proc.stdout)
    if not usage_json or usage_json.get("status") != "SUCCESS":
        return {"ok": False, "error": "agy /usage 未返回有效配额数据"}

    credits_json: dict[str, Any] | None = None
    try:
        credits_proc = subprocess.run(
            [agy_bin, "-p", "/credits", "--output-format", "json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=30,
            check=False,
        )
        if credits_proc.returncode == 0:
            parsed_credits = _extract_last_json_object(credits_proc.stdout)
            if parsed_credits and parsed_credits.get("status") == "SUCCESS":
                credits_json = parsed_credits
    except (OSError, subprocess.TimeoutExpired):
        credits_json = None

    snapshots = parse_antigravity_usage_payload(
        usage_json,
        device_id=device_id,
        credits_payload=credits_json,
        captured_at=now_dt,
    )
    if not snapshots:
        return {"ok": False, "error": "agy /usage 中没有解析到有效窗口"}

    for snap in snapshots:
        save_quota_snapshot(conn, snap)
    conn.commit()
    return {"ok": True, "count": len(snapshots), "captured_at": snapshots[0]["captured_at"]}


def _cost_with_tier(price_book: Any, record: dict[str, Any]) -> dict[str, Any]:
    """Compute API-equivalent cost supporting both raw events and pre-aggregated buckets."""
    if not record.get("is_bucket"):
        return price_book.cost(record)
    resolved, entry, status = price_book.resolve(str(record.get("model", "unknown")))
    if entry is None:
        return {
            "known": False,
            "resolved_model": None,
            "pricing_status": status,
            "cost": 0.0,
            "savings": 0.0,
            "potential_additional_savings": 0.0,
            "uncached_input_tokens": max(
                0, int(record.get("input_tokens", 0)) - int(record.get("cached_input_tokens", 0))
            ),
        }
    tier = "long" if record.get("pricing_tier") == "long" and entry.get("long") else "short"
    rates = entry.get(tier) or entry.get("short")
    input_tokens = int(record.get("input_tokens", 0))
    cached_tokens = min(input_tokens, int(record.get("cached_input_tokens", 0)))
    write_tokens = min(max(0, input_tokens - cached_tokens), int(record.get("cache_write_input_tokens", 0)))
    uncached_tokens = max(0, input_tokens - cached_tokens - write_tokens)
    output_tokens = int(record.get("output_tokens", 0))

    input_cost = uncached_tokens * float(rates["input"]) / 1_000_000
    cached_cost = cached_tokens * float(rates.get("cached_input", rates["input"])) / 1_000_000
    write_cost = write_tokens * float(rates.get("cache_write", rates["input"])) / 1_000_000
    output_cost = output_tokens * float(rates["output"]) / 1_000_000
    baseline_input = input_tokens * float(rates["input"]) / 1_000_000
    actual_input = input_cost + cached_cost + write_cost
    all_cached = input_tokens * float(rates.get("cached_input", rates["input"])) / 1_000_000
    return {
        "known": True,
        "resolved_model": resolved,
        "pricing_status": status,
        "pricing_tier": tier,
        "uncached_input_tokens": uncached_tokens,
        "cost": actual_input + output_cost,
        "savings": baseline_input - actual_input,
        "potential_additional_savings": max(0.0, actual_input - all_cached),
    }


def _load_usage_timeline(
    conn: sqlite3.Connection,
    price_book: Any,
    local_device_id: str,
    tz: ZoneInfo,
    lookback_days: int = 45,
    now_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    """Load unified local + remote usage slices with UTC timestamps & priced cost."""
    ensure_sync_tables(conn)
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff_day = (now_dt.astimezone(tz).date() - timedelta(days=lookback_days)).isoformat()
    timeline: list[dict[str, Any]] = []

    # 1. Local events (exact timestamp).
    for row in conn.execute(
        """
        SELECT timestamp, day, local_hour, agent_tool, model_provider, model,
               input_tokens, cached_input_tokens, cache_write_input_tokens,
               output_tokens, reasoning_output_tokens, total_tokens
        FROM usage_events
        WHERE day >= ?
        """,
        (cutoff_day,),
    ):
        dt = _parse_utc(row["timestamp"])
        if dt is None:
            try:
                local_dt = datetime.fromisoformat(f"{row['day']}T{int(row['local_hour'] or 0):02d}:00:00").replace(
                    tzinfo=tz
                )
                dt = local_dt.astimezone(timezone.utc)
            except ValueError:
                continue
        ev = dict(row)
        ev["is_bucket"] = False
        priced = _cost_with_tier(price_book, ev)
        timeline.append(
            {
                "ts": dt.timestamp(),
                "device_id": local_device_id,
                "agent_tool": str(row["agent_tool"] or "codex"),
                "model_provider": str(row["model_provider"] or "unknown"),
                "model": str(row["model"] or "unknown"),
                "calls": 1,
                "input_tokens": int(row["input_tokens"] or 0),
                "cached_input_tokens": int(row["cached_input_tokens"] or 0),
                "output_tokens": int(row["output_tokens"] or 0),
                "total_tokens": int(row["total_tokens"] or 0),
                "cost_usd": float(priced["cost"]),
                "known_price": bool(priced["known"]),
            }
        )

    # 2. Remote recent 15m buckets (preferred for the last 14 days).
    recent_min_by_device: dict[str, float] = {}
    for row in conn.execute(
        """
        SELECT device_id, bucket_ts_utc, agent_tool, model_provider, model,
               pricing_tier, calls, input_tokens, cached_input_tokens,
               cache_write_input_tokens, output_tokens, reasoning_output_tokens, total_tokens
        FROM remote_recent_buckets
        WHERE device_id != ?
        """,
        (local_device_id,),
    ):
        dt = _parse_utc(row["bucket_ts_utc"])
        if dt is None:
            continue
        ts = dt.timestamp()
        dev = str(row["device_id"])
        if dev not in recent_min_by_device or ts < recent_min_by_device[dev]:
            recent_min_by_device[dev] = ts
        ev = dict(row)
        ev["is_bucket"] = True
        priced = _cost_with_tier(price_book, ev)
        timeline.append(
            {
                "ts": ts,
                "device_id": dev,
                "agent_tool": str(row["agent_tool"] or "codex"),
                "model_provider": str(row["model_provider"] or "unknown"),
                "model": str(row["model"] or "unknown"),
                "calls": int(row["calls"] or 0),
                "input_tokens": int(row["input_tokens"] or 0),
                "cached_input_tokens": int(row["cached_input_tokens"] or 0),
                "output_tokens": int(row["output_tokens"] or 0),
                "total_tokens": int(row["total_tokens"] or 0),
                "cost_usd": float(priced["cost"]),
                "known_price": bool(priced["known"]),
            }
        )

    # 3. Remote hourly buckets older than each device's recent_15m cutoff.
    for row in conn.execute(
        """
        SELECT device_id, day, local_hour, agent_tool, model_provider, model,
               pricing_tier, calls, input_tokens, cached_input_tokens,
               cache_write_input_tokens, output_tokens, reasoning_output_tokens, total_tokens
        FROM remote_usage_buckets
        WHERE device_id != ? AND day >= ?
        """,
        (local_device_id, cutoff_day),
    ):
        try:
            local_dt = datetime.fromisoformat(f"{row['day']}T{int(row['local_hour'] or 0):02d}:00:00").replace(
                tzinfo=tz
            )
        except ValueError:
            continue
        ts = local_dt.astimezone(timezone.utc).timestamp()
        dev = str(row["device_id"])
        # Avoid double-counting remote usage already covered by 15m buckets.
        if dev in recent_min_by_device and ts >= recent_min_by_device[dev]:
            continue
        ev = dict(row)
        ev["is_bucket"] = True
        priced = _cost_with_tier(price_book, ev)
        timeline.append(
            {
                "ts": ts,
                "device_id": dev,
                "agent_tool": str(row["agent_tool"] or "codex"),
                "model_provider": str(row["model_provider"] or "unknown"),
                "model": str(row["model"] or "unknown"),
                "calls": int(row["calls"] or 0),
                "input_tokens": int(row["input_tokens"] or 0),
                "cached_input_tokens": int(row["cached_input_tokens"] or 0),
                "output_tokens": int(row["output_tokens"] or 0),
                "total_tokens": int(row["total_tokens"] or 0),
                "cost_usd": float(priced["cost"]),
                "known_price": bool(priced["known"]),
            }
        )

    timeline.sort(key=lambda item: item["ts"])
    return timeline


def _filter_timeline(
    timeline: list[dict[str, Any]],
    tool: str | None = None,
    models: list[str] | None = None,
    start_ts: float | None = None,
    end_ts: float | None = None,
) -> list[dict[str, Any]]:
    model_patterns = [m.lower() for m in (models or []) if m]
    out: list[dict[str, Any]] = []
    for item in timeline:
        if start_ts is not None and item["ts"] < start_ts:
            continue
        if end_ts is not None and item["ts"] > end_ts:
            continue
        if tool and item["agent_tool"] != tool:
            continue
        if model_patterns:
            m_lower = item["model"].lower()
            if not any(pat in m_lower for pat in model_patterns):
                continue
        out.append(item)
    return out


def _sum_slice(items: list[dict[str, Any]]) -> dict[str, Any]:
    total_tokens = sum(i["total_tokens"] for i in items)
    input_tokens = sum(i["input_tokens"] for i in items)
    cached_tokens = sum(i["cached_input_tokens"] for i in items)
    output_tokens = sum(i["output_tokens"] for i in items)
    cost_usd = sum(i["cost_usd"] for i in items)
    calls = sum(i["calls"] for i in items)
    known_tokens = sum(i["total_tokens"] for i in items if i["known_price"])
    return {
        "calls": calls,
        "total_tokens": total_tokens,
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_tokens,
        "output_tokens": output_tokens,
        "cost_usd": round(cost_usd, 6),
        "known_price_tokens": known_tokens,
        "cache_hit_rate": cached_tokens / input_tokens if input_tokens else 0.0,
    }


def _compute_burn_profile(
    timeline: list[dict[str, Any]],
    tool: str | None,
    models: list[str] | None,
    now_ts: float,
) -> dict[str, Any]:
    """Compute recent 7d/30d effective USD-per-token rate and top-model rates."""
    recent_7d = _filter_timeline(timeline, tool=tool, models=models, start_ts=now_ts - 7 * 86400, end_ts=now_ts)
    recent_30d = _filter_timeline(timeline, tool=tool, models=models, start_ts=now_ts - 30 * 86400, end_ts=now_ts)
    sample = recent_7d if sum(i["total_tokens"] for i in recent_7d) > 0 else recent_30d
    sample_days = 7 if sample is recent_7d else 30

    agg = _sum_slice(sample)
    eff_usd_per_token = agg["cost_usd"] / agg["known_price_tokens"] if agg["known_price_tokens"] > 0 and agg["cost_usd"] > 0 else 0.0

    # Active-day burn rate over recent 7d (or 24h if very fresh).
    last_24h = _sum_slice(_filter_timeline(timeline, tool=tool, models=models, start_ts=now_ts - 86400, end_ts=now_ts))
    agg_7d = _sum_slice(recent_7d)
    usd_per_hour_7d = agg_7d["cost_usd"] / (7 * 24) if agg_7d["cost_usd"] > 0 else 0.0
    usd_per_hour_24h = last_24h["cost_usd"] / 24.0 if last_24h["cost_usd"] > 0 else 0.0
    tokens_per_hour_7d = agg_7d["total_tokens"] / (7 * 24) if agg_7d["total_tokens"] > 0 else 0.0
    # Blend 7d average with 24h pace so recent bursts are reflected without extreme jitter.
    blended_usd_per_hour = (
        0.6 * usd_per_hour_7d + 0.4 * usd_per_hour_24h
        if usd_per_hour_7d > 0 and usd_per_hour_24h > 0
        else (usd_per_hour_24h or usd_per_hour_7d)
    )
    blended_tokens_per_hour = (
        0.6 * tokens_per_hour_7d + 0.4 * (last_24h["total_tokens"] / 24.0)
        if tokens_per_hour_7d > 0 and last_24h["total_tokens"] > 0
        else ((last_24h["total_tokens"] / 24.0) or tokens_per_hour_7d)
    )

    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in sample:
        by_model[item["model"]].append(item)

    model_rates: list[dict[str, Any]] = []
    for model_name, rows in by_model.items():
        m_agg = _sum_slice(rows)
        if m_agg["known_price_tokens"] <= 0 or m_agg["cost_usd"] <= 0:
            continue
        rate = m_agg["cost_usd"] / m_agg["known_price_tokens"]
        model_rates.append(
            {
                "model": model_name,
                "tokens": m_agg["total_tokens"],
                "cost_usd": m_agg["cost_usd"],
                "cache_hit_rate": m_agg["cache_hit_rate"],
                "usd_per_1m_tokens": round(rate * 1_000_000, 4),
                "usd_per_token": rate,
            }
        )
    model_rates.sort(key=lambda m: (m["tokens"], m["cost_usd"]), reverse=True)

    return {
        "sample_days": sample_days,
        "effective_usd_per_token": eff_usd_per_token,
        "effective_usd_per_1m_tokens": round(eff_usd_per_token * 1_000_000, 4),
        "cache_hit_rate": agg["cache_hit_rate"],
        "blended_usd_per_hour": blended_usd_per_hour,
        "blended_tokens_per_hour": blended_tokens_per_hour,
        "last_24h": last_24h,
        "last_7d": agg_7d,
        "top_models": model_rates[:4],
    }


def _calibrate_window_capacity_usd(
    history_points: list[dict[str, Any]],
    timeline: list[dict[str, Any]],
    tool: str,
    models: list[str] | None,
    window_minutes: int,
    fallback_usd: float | None = None,
) -> tuple[float | None, str, int, float | None]:
    """Estimate full 100%-window equivalent USD capacity from historical (used_percent, cost) cycles.

    Returns (capacity_usd, confidence, sample_count, capacity_tokens_fallback).
    """
    if window_minutes <= 0:
        return fallback_usd, ("configured" if fallback_usd else "unknown"), 0, None

    window_sec = window_minutes * 60
    # Group snapshots into distinct reset cycles (bucket resets_at to 5-minute tolerance).
    cycles: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for pt in history_points:
        reset_ep = int(pt.get("resets_at_epoch") or 0)
        if reset_ep <= 0:
            continue
        cycle_key = round(reset_ep / 300) * 300
        cycles[cycle_key].append(pt)

    usd_estimates: list[float] = []
    token_estimates: list[float] = []

    for cycle_reset, pts in sorted(cycles.items()):
        pts.sort(key=lambda p: p["captured_ts"])
        # Use earliest and latest snapshot inside the same reset cycle.
        first_pt = pts[0]
        last_pt = pts[-1]
        cycle_start = cycle_reset - window_sec

        # Case A: We observed usage from near the start of the cycle (or full cycle up to last_pt).
        pct = float(last_pt["used_percent"])
        if pct >= 5.0:
            # Prefer full-cycle aligned usage [cycle_start, last_pt.captured_ts].
            full_slice = _filter_timeline(
                timeline, tool=tool, models=models, start_ts=cycle_start, end_ts=last_pt["captured_ts"]
            )
            full_agg = _sum_slice(full_slice)
            # Also check incremental delta within observed points when pct grew meaningfully.
            delta_pct = float(last_pt["used_percent"]) - float(first_pt["used_percent"])
            if delta_pct >= 10.0 and first_pt["used_percent"] >= 5.0:
                inc_slice = _filter_timeline(
                    timeline,
                    tool=tool,
                    models=models,
                    start_ts=first_pt["captured_ts"],
                    end_ts=last_pt["captured_ts"],
                )
                inc_agg = _sum_slice(inc_slice)
                if inc_agg["cost_usd"] >= 0.05:
                    est_usd = inc_agg["cost_usd"] / (delta_pct / 100.0)
                    est_tok = inc_agg["total_tokens"] / (delta_pct / 100.0)
                    if est_usd > 0.1:
                        usd_estimates.append(est_usd)
                        token_estimates.append(est_tok)
                        continue
            if full_agg["cost_usd"] >= 0.05:
                est_usd = full_agg["cost_usd"] / (pct / 100.0)
                est_tok = full_agg["total_tokens"] / (pct / 100.0)
                if est_usd > 0.1:
                    usd_estimates.append(est_usd)
                    token_estimates.append(est_tok)

    if len(usd_estimates) >= 2:
        return (
            round(float(statistics.median(usd_estimates)), 4),
            "high",
            len(usd_estimates),
            round(float(statistics.median(token_estimates)), 1) if token_estimates else None,
        )
    if len(usd_estimates) == 1:
        est = usd_estimates[0]
        if fallback_usd and fallback_usd > 0:
            # Gentle blend when only one cycle sample exists.
            blended = 0.75 * est + 0.25 * fallback_usd
            return round(blended, 4), "medium", 1, token_estimates[0]
        return round(est, 4), "medium", 1, token_estimates[0]
    if fallback_usd and fallback_usd > 0:
        return round(float(fallback_usd), 4), "configured", 0, None
    return None, "estimating", 0, None


def _estimate_remaining_block(
    remaining_usd: float | None,
    remaining_percent: float,
    burn: dict[str, Any],
    fallback_capacity_tokens: float | None = None,
) -> dict[str, Any]:
    """Translate remaining equivalent USD into estimated tokens and per-model breakdowns."""
    eff_rate = burn["effective_usd_per_token"]
    est_tokens: int | None = None
    if remaining_usd is not None and remaining_usd >= 0 and eff_rate > 0:
        est_tokens = int(round(remaining_usd / eff_rate))
    elif fallback_capacity_tokens and fallback_capacity_tokens > 0:
        est_tokens = int(round(fallback_capacity_tokens * (remaining_percent / 100.0)))

    model_breakdown: list[dict[str, Any]] = []
    if remaining_usd is not None and remaining_usd >= 0:
        for m in burn["top_models"][:3]:
            if m["usd_per_token"] > 0:
                model_breakdown.append(
                    {
                        "model": m["model"],
                        "estimated_tokens": int(round(remaining_usd / m["usd_per_token"])),
                        "cache_hit_rate": round(m["cache_hit_rate"], 4),
                        "usd_per_1m_tokens": m["usd_per_1m_tokens"],
                    }
                )
    return {
        "estimated_remaining_usd": round(remaining_usd, 4) if remaining_usd is not None else None,
        "estimated_remaining_tokens": est_tokens,
        "effective_usd_per_1m_tokens": burn["effective_usd_per_1m_tokens"],
        "reference_cache_hit_rate": round(burn["cache_hit_rate"], 4),
        "model_estimates": model_breakdown,
    }


def _pace_status(
    used_percent: float,
    remaining_usd: float | None,
    seconds_to_reset: int | None,
    burn: dict[str, Any],
    reset_elapsed: bool = False,
    unstarted: bool = False,
) -> dict[str, Any]:
    if unstarted:
        return {"level": "abundant", "label": "未使用 · 首次调用开始计时", "runway_hours": None}
    if reset_elapsed:
        return {"level": "reset_ready", "label": "已重置（待新调用刷新）", "runway_hours": None}
    if used_percent >= 99.5:
        return {"level": "exhausted", "label": "已触达窗口上限", "runway_hours": 0.0}

    pace_usd_hr = burn["blended_usd_per_hour"]
    runway_hours: float | None = None
    if remaining_usd is not None and pace_usd_hr > 0.0001:
        runway_hours = round(remaining_usd / pace_usd_hr, 1)

    if runway_hours is not None and seconds_to_reset is not None and seconds_to_reset > 0:
        hours_to_reset = seconds_to_reset / 3600.0
        if runway_hours < hours_to_reset * 0.85:
            return {"level": "tight", "label": "按当前节奏可能提前耗尽", "runway_hours": runway_hours}
        if runway_hours < hours_to_reset * 1.25:
            return {"level": "steady", "label": "节奏接近上限，建议留意", "runway_hours": runway_hours}
        return {"level": "abundant", "label": "按当前节奏充裕", "runway_hours": runway_hours}

    if used_percent >= 85.0:
        return {"level": "tight", "label": "余量偏低", "runway_hours": runway_hours}
    if used_percent >= 60.0:
        return {"level": "steady", "label": "正常消耗中", "runway_hours": runway_hours}
    return {"level": "abundant", "label": "余量充裕", "runway_hours": runway_hours}


def _next_monthly_reset(now_local: datetime, reset_day: int) -> tuple[datetime, datetime]:
    """Return (current_cycle_start_utc, next_reset_utc) for a monthly billing day (1..28)."""
    day = max(1, min(28, int(reset_day)))
    year, month = now_local.year, now_local.month
    this_month_reset = now_local.replace(day=day, hour=0, minute=0, second=0, microsecond=0)
    if now_local >= this_month_reset:
        start_local = this_month_reset
        next_month = month + 1
        next_year = year + (1 if next_month > 12 else 0)
        next_month = 1 if next_month > 12 else next_month
        end_local = start_local.replace(year=next_year, month=next_month)
    else:
        end_local = this_month_reset
        prev_month = month - 1
        prev_year = year - (1 if prev_month < 1 else 0)
        prev_month = 12 if prev_month < 1 else prev_month
        start_local = end_local.replace(year=prev_year, month=prev_month)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def _build_auto_codex_subscriptions(
    conn: sqlite3.Connection,
    timeline: list[dict[str, Any]],
    device_names: dict[str, str],
    custom_overrides: dict[str, dict[str, Any]],
    now_dt: datetime,
) -> list[dict[str, Any]]:
    """Build live Codex subscription cards directly from captured rate_limits snapshots."""
    rows = conn.execute(
        """
        SELECT device_id, provider, subscription_id, limit_id, limit_name,
               plan_type, captured_at, windows_json, credits_json, source
        FROM quota_snapshots
        WHERE subscription_id = 'codex'
        ORDER BY captured_at ASC
        """
    ).fetchall()
    if not rows:
        return []

    now_ts = now_dt.timestamp()
    by_limit: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        dt = _parse_utc(r["captured_at"])
        if dt is None:
            continue
        by_limit[str(r["limit_id"] or "codex")].append(
            {
                "device_id": r["device_id"],
                "limit_id": str(r["limit_id"] or "codex"),
                "limit_name": str(r["limit_name"] or ""),
                "plan_type": str(r["plan_type"] or ""),
                "captured_at": r["captured_at"],
                "captured_ts": dt.timestamp(),
                "windows": json.loads(r["windows_json"] or "[]"),
                "credits": json.loads(r["credits_json"] or "{}"),
                "source": r["source"],
            }
        )

    # Sort so primary "codex" bucket always comes first, followed by active secondary limit_ids.
    ordered_ids = sorted(
        by_limit.keys(),
        key=lambda lid: (0 if lid == "codex" else 1, -by_limit[lid][-1]["captured_ts"]),
    )

    cards: list[dict[str, Any]] = []
    # Only include non-primary limit_ids if seen in the last 30 days.
    for lid in ordered_ids:
        pts = by_limit[lid]
        latest = pts[-1]
        if lid != "codex" and (now_ts - latest["captured_ts"]) > 30 * 86400:
            continue

        override = custom_overrides.get(lid) or (custom_overrides.get("codex") if lid == "codex" else None) or {}
        plan_code = latest["plan_type"] or str(override.get("plan") or "")
        plan_label = PLAN_LABELS.get(plan_code.lower(), plan_code.upper() if plan_code else "订阅")
        if lid == "codex":
            card_name = str(override.get("name") or f"Codex {plan_label}".strip())
        else:
            card_name = str(override.get("name") or latest["limit_name"] or f"Codex · {lid}")

        models_filter = override.get("models") if isinstance(override.get("models"), list) else None
        burn = _compute_burn_profile(timeline, tool="codex", models=models_filter, now_ts=now_ts)

        # Collect per-window historical trajectory keyed by (slot, window_minutes).
        window_hist: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
        for pt in pts:
            for w in pt["windows"]:
                wm = int(w.get("window_minutes") or 0)
                window_hist[(w.get("slot", "primary"), wm)].append(
                    {
                        "captured_ts": pt["captured_ts"],
                        "used_percent": float(w.get("used_percent") or 0.0),
                        "resets_at_epoch": int(w.get("resets_at_epoch") or 0),
                    }
                )

        # Fallback preset USD hints if calibration has 0 samples.
        preset_key = f"codex_{plan_code.lower()}" if plan_code else ""
        preset_windows = {
            int(pw.get("window_minutes") or 0): float(pw.get("estimated_window_usd") or 0.0)
            for pw in (SUBSCRIPTION_PRESETS.get(preset_key, {}).get("windows") or [])
        }
        override_windows = {
            int(ow.get("window_minutes") or 0): float(ow.get("estimated_window_usd") or 0.0)
            for ow in (override.get("windows") or [])
            if isinstance(ow, dict) and ow.get("estimated_window_usd")
        }

        rendered_windows: list[dict[str, Any]] = []
        for w in latest["windows"]:
            slot = str(w.get("slot") or "primary")
            wm = int(w.get("window_minutes") or 0)
            raw_used_pct = float(w.get("used_percent") or 0.0)
            reset_ep = int(w.get("resets_at_epoch") or 0)
            reset_elapsed = bool(reset_ep > 0 and reset_ep <= now_ts)
            eff_used_pct = 0.0 if reset_elapsed else raw_used_pct
            eff_rem_pct = round(max(0.0, 100.0 - eff_used_pct), 2)
            seconds_to_reset = max(0, int(reset_ep - now_ts)) if reset_ep > 0 and not reset_elapsed else None

            win_start_ts = (reset_ep - wm * 60) if (reset_ep > 0 and wm > 0 and not reset_elapsed) else (now_ts - max(300, wm) * 60)
            win_usage = _sum_slice(
                _filter_timeline(timeline, tool="codex", models=models_filter, start_ts=win_start_ts, end_ts=now_ts)
            )

            fallback_usd = override_windows.get(wm) or preset_windows.get(wm) or None
            cap_usd, confidence, sample_count, cap_tokens = _calibrate_window_capacity_usd(
                window_hist[(slot, wm)],
                timeline,
                tool="codex",
                models=models_filter,
                window_minutes=wm,
                fallback_usd=fallback_usd,
            )
            rem_usd = (cap_usd * (eff_rem_pct / 100.0)) if cap_usd is not None else None
            est_block = _estimate_remaining_block(rem_usd, eff_rem_pct, burn, fallback_capacity_tokens=cap_tokens)
            pace = _pace_status(eff_used_pct, rem_usd, seconds_to_reset, burn, reset_elapsed=reset_elapsed)

            rendered_windows.append(
                {
                    "slot": slot,
                    "label": format_window_label(wm),
                    "window_minutes": wm,
                    "used_percent": round(eff_used_pct, 2),
                    "remaining_percent": eff_rem_pct,
                    "reported_used_percent": round(raw_used_pct, 2),
                    "resets_at": w.get("resets_at") or "",
                    "resets_at_epoch": reset_ep,
                    "seconds_to_reset": seconds_to_reset,
                    "reset_elapsed": reset_elapsed,
                    "window_usage": win_usage,
                    "calibrated_capacity_usd": cap_usd,
                    "calibration_confidence": confidence,
                    "calibration_samples": sample_count,
                    "pace": pace,
                    **est_block,
                }
            )

        # Identify bottleneck window (minimum remaining tokens / remaining percent).
        bottleneck = None
        if rendered_windows:
            bottleneck = min(
                rendered_windows,
                key=lambda x: (
                    x["estimated_remaining_tokens"]
                    if x["estimated_remaining_tokens"] is not None
                    else float("inf"),
                    x["remaining_percent"],
                ),
            )

        cards.append(
            {
                "id": f"codex:{lid}",
                "name": card_name,
                "tool": "codex",
                "provider": "openai",
                "color": TOOL_DISPLAY["codex"]["color"],
                "plan": plan_label,
                "limit_id": lid,
                "source": "auto_log",
                "source_label": "本地日志自动读取",
                "captured_at": latest["captured_at"],
                "captured_device_id": latest["device_id"],
                "captured_device_name": device_names.get(latest["device_id"], latest["device_id"]),
                "windows": rendered_windows,
                "window_count": len(rendered_windows),
                "credits": latest["credits"] or None,
                "bottleneck": {
                    "label": bottleneck["label"],
                    "remaining_percent": bottleneck["remaining_percent"],
                    "estimated_remaining_tokens": bottleneck["estimated_remaining_tokens"],
                    "estimated_remaining_usd": bottleneck["estimated_remaining_usd"],
                    "resets_at": bottleneck["resets_at"],
                    "seconds_to_reset": bottleneck["seconds_to_reset"],
                    "reset_elapsed": bottleneck["reset_elapsed"],
                    "pace": bottleneck["pace"],
                }
                if bottleneck
                else None,
                "burn": {
                    "sample_days": burn["sample_days"],
                    "effective_usd_per_1m_tokens": burn["effective_usd_per_1m_tokens"],
                    "cache_hit_rate": round(burn["cache_hit_rate"], 4),
                    "last_24h_tokens": burn["last_24h"]["total_tokens"],
                    "last_24h_cost_usd": burn["last_24h"]["cost_usd"],
                    "last_7d_tokens": burn["last_7d"]["total_tokens"],
                    "last_7d_cost_usd": burn["last_7d"]["cost_usd"],
                    "model_estimates": bottleneck["model_estimates"] if bottleneck else [],
                },
            }
        )
    return cards


def _build_auto_antigravity_subscriptions(
    conn: sqlite3.Connection,
    timeline: list[dict[str, Any]],
    device_names: dict[str, str],
    custom_overrides: dict[str, dict[str, Any]],
    now_dt: datetime,
) -> list[dict[str, Any]]:
    """Build live Antigravity subscription cards from `agy -p /usage` snapshots."""
    rows = conn.execute(
        """
        SELECT device_id, provider, subscription_id, limit_id, limit_name,
               plan_type, captured_at, windows_json, credits_json, source
        FROM quota_snapshots
        WHERE subscription_id = 'antigravity'
        ORDER BY captured_at ASC
        """
    ).fetchall()
    if not rows:
        return []

    now_ts = now_dt.timestamp()
    by_limit: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        dt = _parse_utc(r["captured_at"])
        if dt is None:
            continue
        by_limit[str(r["limit_id"] or "gemini-models")].append(
            {
                "device_id": r["device_id"],
                "limit_id": str(r["limit_id"] or "gemini-models"),
                "limit_name": str(r["limit_name"] or ""),
                "plan_type": str(r["plan_type"] or ""),
                "captured_at": r["captured_at"],
                "captured_ts": dt.timestamp(),
                "windows": json.loads(r["windows_json"] or "[]"),
                "credits": json.loads(r["credits_json"] or "{}"),
                "source": r["source"],
            }
        )

    ordered_ids = sorted(
        by_limit.keys(),
        key=lambda lid: (0 if "gemini" in lid else 1, -by_limit[lid][-1]["captured_ts"]),
    )

    cards: list[dict[str, Any]] = []
    for lid in ordered_ids:
        pts = by_limit[lid]
        latest = pts[-1]
        override = custom_overrides.get(lid) or custom_overrides.get("antigravity") or {}
        plan_label = str(override.get("plan") or latest["plan_type"] or "Antigravity").strip()
        group_title = latest["limit_name"] or lid
        card_name = str(
            override.get("name")
            if lid in custom_overrides and override.get("name")
            else f"{plan_label} · {group_title}" if plan_label.lower() != "antigravity" else f"Antigravity · {group_title}"
        )

        models_filter = (
            override.get("models")
            if isinstance(override.get("models"), list)
            else _antigravity_models_for_group(lid, group_title)
        )
        burn = _compute_burn_profile(timeline, tool="antigravity", models=models_filter, now_ts=now_ts)
        # If a specific model pool (e.g., 3P Claude/GPT pool) has zero recent usage yet, fall back to overall tool profile.
        if burn["effective_usd_per_token"] <= 0:
            burn = _compute_burn_profile(timeline, tool="antigravity", models=None, now_ts=now_ts)

        window_hist: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
        for pt in pts:
            for w in pt["windows"]:
                wm = int(w.get("window_minutes") or 0)
                window_hist[(w.get("slot", "primary"), wm)].append(
                    {
                        "captured_ts": pt["captured_ts"],
                        "used_percent": float(w.get("used_percent") or 0.0),
                        "resets_at_epoch": int(w.get("resets_at_epoch") or 0),
                    }
                )

        preset_key = "antigravity_ultra" if "ultra" in plan_label.lower() else ("antigravity_pro" if "pro" in plan_label.lower() else "")
        preset_windows = {
            int(pw.get("window_minutes") or 0): float(pw.get("estimated_window_usd") or 0.0)
            for pw in (SUBSCRIPTION_PRESETS.get(preset_key, {}).get("windows") or [])
        }
        override_windows = {
            int(ow.get("window_minutes") or 0): float(ow.get("estimated_window_usd") or 0.0)
            for ow in (override.get("windows") or [])
            if isinstance(ow, dict) and ow.get("estimated_window_usd")
        }

        rendered_windows: list[dict[str, Any]] = []
        for w in latest["windows"]:
            slot = str(w.get("slot") or "primary")
            wm = int(w.get("window_minutes") or 0)
            raw_used_pct = float(w.get("used_percent") or 0.0)
            reset_ep = int(w.get("resets_at_epoch") or 0)
            unstarted = reset_ep == 0 and raw_used_pct <= 0.01
            reset_elapsed = bool(reset_ep > 0 and reset_ep <= now_ts)
            eff_used_pct = 0.0 if (reset_elapsed or unstarted) else raw_used_pct
            eff_rem_pct = round(max(0.0, 100.0 - eff_used_pct), 2)
            seconds_to_reset = max(0, int(reset_ep - now_ts)) if reset_ep > 0 and not reset_elapsed else None

            win_start_ts = (
                (reset_ep - wm * 60)
                if (reset_ep > 0 and wm > 0 and not reset_elapsed)
                else (now_ts - max(300, wm) * 60)
            )
            win_usage = _sum_slice(
                _filter_timeline(timeline, tool="antigravity", models=models_filter, start_ts=win_start_ts, end_ts=now_ts)
            )

            fallback_usd = override_windows.get(wm) or preset_windows.get(wm) or None
            cap_usd, confidence, sample_count, cap_tokens = _calibrate_window_capacity_usd(
                window_hist[(slot, wm)],
                timeline,
                tool="antigravity",
                models=models_filter,
                window_minutes=wm,
                fallback_usd=fallback_usd,
            )
            # Even with a single fresh agy snapshot (where used_percent >= 3% and window usage is known),
            # calibrate directly from aligned window usage if _calibrate skipped due to <5% threshold.
            if (cap_usd is None or confidence == "configured") and not unstarted and not reset_elapsed and eff_used_pct >= 2.0 and win_usage["cost_usd"] >= 0.5:
                live_est = win_usage["cost_usd"] / (eff_used_pct / 100.0)
                if live_est > 1.0:
                    cap_usd = round(live_est, 4)
                    confidence = "medium"
                    sample_count = max(1, sample_count)
                    cap_tokens = win_usage["total_tokens"] / (eff_used_pct / 100.0)

            rem_usd = (cap_usd * (eff_rem_pct / 100.0)) if cap_usd is not None else None
            est_block = _estimate_remaining_block(rem_usd, eff_rem_pct, burn, fallback_capacity_tokens=cap_tokens)
            pace = _pace_status(
                eff_used_pct,
                rem_usd,
                seconds_to_reset,
                burn,
                reset_elapsed=reset_elapsed,
                unstarted=unstarted,
            )
            rendered_windows.append(
                {
                    "slot": slot,
                    "label": format_window_label(wm),
                    "window_minutes": wm,
                    "used_percent": round(eff_used_pct, 2),
                    "remaining_percent": eff_rem_pct,
                    "reported_used_percent": round(raw_used_pct, 2),
                    "resets_at": w.get("resets_at") or "",
                    "resets_at_epoch": reset_ep,
                    "seconds_to_reset": seconds_to_reset,
                    "reset_elapsed": reset_elapsed,
                    "unstarted": unstarted,
                    "window_usage": win_usage,
                    "calibrated_capacity_usd": cap_usd,
                    "calibration_confidence": confidence,
                    "calibration_samples": sample_count,
                    "pace": pace,
                    **est_block,
                }
            )

        bottleneck = (
            min(
                rendered_windows,
                key=lambda x: (
                    x["estimated_remaining_tokens"] if x["estimated_remaining_tokens"] is not None else float("inf"),
                    x["remaining_percent"],
                ),
            )
            if rendered_windows
            else None
        )

        cards.append(
            {
                "id": f"antigravity:{lid}",
                "name": card_name,
                "tool": "antigravity",
                "provider": "google",
                "color": TOOL_DISPLAY["antigravity"]["color"],
                "plan": plan_label,
                "limit_id": lid,
                "source": "auto_cli",
                "source_label": "Antigravity CLI 自动读取",
                "captured_at": latest["captured_at"],
                "captured_device_id": latest["device_id"],
                "captured_device_name": device_names.get(latest["device_id"], latest["device_id"]),
                "windows": rendered_windows,
                "window_count": len(rendered_windows),
                "credits": latest["credits"] if (latest["credits"] and latest["credits"].get("balance", 0) > 0) else None,
                "bottleneck": {
                    "label": bottleneck["label"],
                    "remaining_percent": bottleneck["remaining_percent"],
                    "estimated_remaining_tokens": bottleneck["estimated_remaining_tokens"],
                    "estimated_remaining_usd": bottleneck["estimated_remaining_usd"],
                    "resets_at": bottleneck["resets_at"],
                    "seconds_to_reset": bottleneck["seconds_to_reset"],
                    "reset_elapsed": bottleneck["reset_elapsed"],
                    "unstarted": bottleneck.get("unstarted", False),
                    "pace": bottleneck["pace"],
                }
                if bottleneck
                else None,
                "burn": {
                    "sample_days": burn["sample_days"],
                    "effective_usd_per_1m_tokens": burn["effective_usd_per_1m_tokens"],
                    "cache_hit_rate": round(burn["cache_hit_rate"], 4),
                    "last_24h_tokens": burn["last_24h"]["total_tokens"],
                    "last_24h_cost_usd": burn["last_24h"]["cost_usd"],
                    "last_7d_tokens": burn["last_7d"]["total_tokens"],
                    "last_7d_cost_usd": burn["last_7d"]["cost_usd"],
                    "model_estimates": bottleneck["model_estimates"] if bottleneck else [],
                },
            }
        )
    return cards


def _build_configured_subscription(
    entry: dict[str, Any],
    timeline: list[dict[str, Any]],
    tz: ZoneInfo,
    now_dt: datetime,
) -> dict[str, Any]:
    """Build a subscription card from user config.json declaration (supports presets & budgets)."""
    preset_name = str(entry.get("preset") or "").strip().lower()
    merged = {**SUBSCRIPTION_PRESETS.get(preset_name, {}), **entry}

    tool = str(merged.get("tool") or "codex").strip()
    tool_meta = TOOL_DISPLAY.get(tool, {"label": tool, "provider": "unknown", "color": "#4f46e5"})
    sub_id = str(merged.get("id") or f"custom:{tool}:{merged.get('name', 'plan')}").strip()
    name = str(merged.get("name") or f"{tool_meta['label']} {merged.get('plan', '')}".strip())
    plan = str(merged.get("plan") or "自定义套餐")
    models_filter = merged.get("models") if isinstance(merged.get("models"), list) else None
    now_ts = now_dt.timestamp()
    now_local = now_dt.astimezone(tz)

    burn = _compute_burn_profile(timeline, tool=tool if tool != "all" else None, models=models_filter, now_ts=now_ts)
    rendered_windows: list[dict[str, Any]] = []

    # 1. Explicit rolling / anchored windows.
    for idx, raw_w in enumerate(merged.get("windows") or []):
        if not isinstance(raw_w, dict):
            continue
        slot = str(raw_w.get("slot") or ("primary" if idx == 0 else "secondary"))
        wm = int(raw_w.get("window_minutes") or 0)
        cap_usd = float(raw_w["estimated_window_usd"]) if raw_w.get("estimated_window_usd") else None

        # Support either explicit resets_at or monthly_reset_day or rolling window.
        reset_dt = _parse_utc(raw_w.get("resets_at"))
        monthly_day = raw_w.get("monthly_reset_day")
        if monthly_day:
            start_dt, end_dt = _next_monthly_reset(now_local, int(monthly_day))
            reset_dt = end_dt
            win_start_ts = start_dt.timestamp()
            wm = int((end_dt - start_dt).total_seconds() // 60)
            label = str(raw_w.get("label") or "月度周期")
        elif reset_dt is not None and wm > 0:
            win_start_ts = reset_dt.timestamp() - wm * 60
            label = str(raw_w.get("label") or format_window_label(wm))
        else:
            win_start_ts = now_ts - max(60, wm) * 60
            label = str(raw_w.get("label") or (format_window_label(wm) if wm else "滚动窗口"))

        win_usage = _sum_slice(
            _filter_timeline(
                timeline,
                tool=tool if tool != "all" else None,
                models=models_filter,
                start_ts=win_start_ts,
                end_ts=now_ts,
            )
        )

        reset_ep = int(reset_dt.timestamp()) if reset_dt else 0
        reset_elapsed = bool(reset_ep > 0 and reset_ep <= now_ts)
        seconds_to_reset = max(0, int(reset_ep - now_ts)) if reset_ep > 0 and not reset_elapsed else None

        if raw_w.get("observed_used_percent") is not None and not reset_elapsed:
            used_pct = max(0.0, min(100.0, float(raw_w["observed_used_percent"])))
            confidence = "configured"
        elif cap_usd and cap_usd > 0:
            used_pct = min(100.0, (win_usage["cost_usd"] / cap_usd) * 100.0)
            confidence = "configured"
        else:
            used_pct = 0.0
            confidence = "estimating"

        rem_pct = round(max(0.0, 100.0 - used_pct), 2)
        rem_usd = max(0.0, cap_usd - win_usage["cost_usd"]) if cap_usd and raw_w.get("observed_used_percent") is None else (
            cap_usd * (rem_pct / 100.0) if cap_usd else None
        )
        est_block = _estimate_remaining_block(rem_usd, rem_pct, burn)
        pace = _pace_status(used_pct, rem_usd, seconds_to_reset, burn, reset_elapsed=reset_elapsed)

        rendered_windows.append(
            {
                "slot": slot,
                "label": label,
                "window_minutes": wm,
                "used_percent": round(used_pct, 2),
                "remaining_percent": rem_pct,
                "reported_used_percent": round(used_pct, 2),
                "resets_at": _iso_utc(reset_dt),
                "resets_at_epoch": reset_ep,
                "seconds_to_reset": seconds_to_reset,
                "reset_elapsed": reset_elapsed,
                "window_usage": win_usage,
                "calibrated_capacity_usd": cap_usd,
                "calibration_confidence": confidence,
                "calibration_samples": 0,
                "pace": pace,
                **est_block,
            }
        )

    # 2. Monthly or credit budget shorthand.
    if not rendered_windows and (merged.get("monthly_budget_usd") or merged.get("budget_usd")):
        budget = float(merged.get("monthly_budget_usd") or merged.get("budget_usd"))
        reset_day = int(merged.get("monthly_reset_day") or 1)
        start_dt, end_dt = _next_monthly_reset(now_local, reset_day)
        win_usage = _sum_slice(
            _filter_timeline(
                timeline,
                tool=tool if tool != "all" else None,
                models=models_filter,
                start_ts=start_dt.timestamp(),
                end_ts=now_ts,
            )
        )
        used_pct = min(100.0, (win_usage["cost_usd"] / budget) * 100.0) if budget > 0 else 0.0
        rem_pct = round(max(0.0, 100.0 - used_pct), 2)
        rem_usd = max(0.0, budget - win_usage["cost_usd"])
        seconds_to_reset = max(0, int(end_dt.timestamp() - now_ts))
        est_block = _estimate_remaining_block(rem_usd, rem_pct, burn)
        pace = _pace_status(used_pct, rem_usd, seconds_to_reset, burn)
        rendered_windows.append(
            {
                "slot": "primary",
                "label": "月度预算",
                "window_minutes": int((end_dt - start_dt).total_seconds() // 60),
                "used_percent": round(used_pct, 2),
                "remaining_percent": rem_pct,
                "reported_used_percent": round(used_pct, 2),
                "resets_at": _iso_utc(end_dt),
                "resets_at_epoch": int(end_dt.timestamp()),
                "seconds_to_reset": seconds_to_reset,
                "reset_elapsed": False,
                "window_usage": win_usage,
                "calibrated_capacity_usd": budget,
                "calibration_confidence": "configured",
                "calibration_samples": 0,
                "pace": pace,
                **est_block,
            }
        )

    bottleneck = (
        min(
            rendered_windows,
            key=lambda x: (
                x["estimated_remaining_tokens"] if x["estimated_remaining_tokens"] is not None else float("inf"),
                x["remaining_percent"],
            ),
        )
        if rendered_windows
        else None
    )

    return {
        "id": sub_id,
        "name": name,
        "tool": tool,
        "provider": str(merged.get("provider") or tool_meta["provider"]),
        "color": tool_meta["color"],
        "plan": plan,
        "limit_id": sub_id,
        "source": "configured",
        "source_label": "配置估算",
        "captured_at": _iso_utc(now_dt),
        "captured_device_id": "",
        "captured_device_name": "全设备聚合",
        "windows": rendered_windows,
        "window_count": len(rendered_windows),
        "credits": None,
        "bottleneck": {
            "label": bottleneck["label"],
            "remaining_percent": bottleneck["remaining_percent"],
            "estimated_remaining_tokens": bottleneck["estimated_remaining_tokens"],
            "estimated_remaining_usd": bottleneck["estimated_remaining_usd"],
            "resets_at": bottleneck["resets_at"],
            "seconds_to_reset": bottleneck["seconds_to_reset"],
            "reset_elapsed": bottleneck["reset_elapsed"],
            "pace": bottleneck["pace"],
        }
        if bottleneck
        else None,
        "burn": {
            "sample_days": burn["sample_days"],
            "effective_usd_per_1m_tokens": burn["effective_usd_per_1m_tokens"],
            "cache_hit_rate": round(burn["cache_hit_rate"], 4),
            "last_24h_tokens": burn["last_24h"]["total_tokens"],
            "last_24h_cost_usd": burn["last_24h"]["cost_usd"],
            "last_7d_tokens": burn["last_7d"]["total_tokens"],
            "last_7d_cost_usd": burn["last_7d"]["cost_usd"],
            "model_estimates": bottleneck["model_estimates"] if bottleneck else [],
        },
    }


def _build_observed_tool_card(
    tool: str,
    timeline: list[dict[str, Any]],
    now_dt: datetime,
) -> dict[str, Any]:
    """Fallback observed-usage card for detected tools without explicit quota config."""
    meta = TOOL_DISPLAY.get(tool, {"label": tool, "provider": "unknown", "color": "#4f46e5"})
    now_ts = now_dt.timestamp()
    burn = _compute_burn_profile(timeline, tool=tool, models=None, now_ts=now_ts)
    w_5h = _sum_slice(_filter_timeline(timeline, tool=tool, start_ts=now_ts - 5 * 3600, end_ts=now_ts))
    w_7d = burn["last_7d"]
    w_30d = _sum_slice(_filter_timeline(timeline, tool=tool, start_ts=now_ts - 30 * 86400, end_ts=now_ts))
    return {
        "id": f"observed:{tool}",
        "name": meta["label"],
        "tool": tool,
        "provider": meta["provider"],
        "color": meta["color"],
        "plan": "待配置套餐",
        "limit_id": tool,
        "source": "observed_only",
        "source_label": "已检测消耗 · 待配套餐",
        "captured_at": _iso_utc(now_dt),
        "captured_device_id": "",
        "captured_device_name": "全设备聚合",
        "windows": [],
        "window_count": 0,
        "credits": None,
        "bottleneck": None,
        "observed_windows": {
            "5h": w_5h,
            "7d": w_7d,
            "30d": w_30d,
        },
        "burn": {
            "sample_days": burn["sample_days"],
            "effective_usd_per_1m_tokens": burn["effective_usd_per_1m_tokens"],
            "cache_hit_rate": round(burn["cache_hit_rate"], 4),
            "last_24h_tokens": burn["last_24h"]["total_tokens"],
            "last_24h_cost_usd": burn["last_24h"]["cost_usd"],
            "last_7d_tokens": w_7d["total_tokens"],
            "last_7d_cost_usd": w_7d["cost_usd"],
            "model_estimates": [],
        },
    }


def build_subscriptions_report(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    price_book: Any,
    tz: ZoneInfo,
    local_device: dict[str, str],
    devices_summary: dict[str, Any] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Assemble unified subscription quota, reset schedule, and remaining-token report."""
    ensure_sync_tables(conn)
    now_dt = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    timeline = _load_usage_timeline(
        conn, price_book, local_device["device_id"], tz, lookback_days=45, now_utc=now_dt
    )

    device_names: dict[str, str] = {local_device["device_id"]: local_device["device_name"]}
    for dev in (devices_summary or {}).get("devices") or []:
        device_names[str(dev["device_id"])] = str(dev.get("device_name") or dev["device_id"])

    raw_subs = config.get("subscriptions")
    configured_list = [s for s in raw_subs if isinstance(s, dict)] if isinstance(raw_subs, list) else []

    # Separate auto-probed overrides (Codex & Antigravity) from standalone configured subscriptions.
    codex_overrides: dict[str, dict[str, Any]] = {}
    antigravity_overrides: dict[str, dict[str, Any]] = {}
    standalone_configs: list[dict[str, Any]] = []
    has_auto_antigravity = bool(
        conn.execute("SELECT 1 FROM quota_snapshots WHERE subscription_id = 'antigravity' LIMIT 1").fetchone()
    )
    for entry in configured_list:
        preset_name = str(entry.get("preset") or "").strip().lower()
        tool = str(entry.get("tool") or SUBSCRIPTION_PRESETS.get(preset_name, {}).get("tool") or "").strip()
        if tool == "codex" and not entry.get("standalone"):
            key = str(entry.get("limit_id") or "codex")
            codex_overrides[key] = entry
        elif tool == "antigravity" and has_auto_antigravity and not entry.get("standalone"):
            key = str(entry.get("limit_id") or "antigravity")
            antigravity_overrides[key] = entry
        else:
            standalone_configs.append(entry)

    items: list[dict[str, Any]] = []
    items.extend(_build_auto_codex_subscriptions(conn, timeline, device_names, codex_overrides, now_dt))
    items.extend(_build_auto_antigravity_subscriptions(conn, timeline, device_names, antigravity_overrides, now_dt))

    covered_tools = {item["tool"] for item in items}
    for entry in standalone_configs:
        card = _build_configured_subscription(entry, timeline, tz, now_dt)
        items.append(card)
        covered_tools.add(card["tool"])

    # Auto-add observed-only cards for any other active tool found in local or remote usage.
    active_tools = sorted({item["agent_tool"] for item in timeline if item["total_tokens"] > 0})
    for tool in active_tools:
        if tool not in covered_tools:
            items.append(_build_observed_tool_card(tool, timeline, now_dt))

    # Pick tightest active subscription for top-level alert summary.
    monitored = [item for item in items if item.get("bottleneck")]
    tightest = (
        min(
            monitored,
            key=lambda x: (
                0 if x["bottleneck"]["pace"]["level"] == "exhausted" else 1,
                0 if x["bottleneck"]["pace"]["level"] == "tight" else 1,
                x["bottleneck"]["remaining_percent"],
            ),
        )
        if monitored
        else None
    )

    return {
        "generated_at": _iso_utc(now_dt),
        "items": items,
        "monitored_count": len(monitored),
        "total_count": len(items),
        "tightest": {
            "id": tightest["id"],
            "name": tightest["name"],
            "window_label": tightest["bottleneck"]["label"],
            "remaining_percent": tightest["bottleneck"]["remaining_percent"],
            "resets_at": tightest["bottleneck"]["resets_at"],
            "seconds_to_reset": tightest["bottleneck"]["seconds_to_reset"],
            "pace": tightest["bottleneck"]["pace"],
        }
        if tightest
        else None,
        "available_presets": sorted(SUBSCRIPTION_PRESETS.keys()),
    }
