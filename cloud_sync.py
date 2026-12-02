"""Multi-device hourly-rollup cloud sync via S3-compatible storage (R2 / Aliyun OSS / S3).

Uses only Python's standard library (AWS Signature Version 4 over urllib).
Only privacy-safe aggregated counters and quota snapshots are synced — never
prompts, responses, local file paths, or credentials.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import socket
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app_version import VERSION


SNAPSHOT_SCHEMA_VERSION = 1
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
ENV_REF_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
GIT_REMOTE_URL_RE = re.compile(r"^\s*url\s*=\s*(.+?)\s*$")
REMOTE_ORIGIN_SECTION_RE = re.compile(r'^\s*\[remote\s+"origin"\]\s*$')
SECTION_RE = re.compile(r"^\s*\[.+\]\s*$")


class CloudSyncError(RuntimeError):
    """Raised when cloud sync configuration or S3 request fails."""


def _slugify(value: str, fallback: str = "device") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", (value or "").strip().lower()).strip("-_")
    return cleaned[:48] or fallback


def _resolve_secret(value: Any, env_fallbacks: tuple[str, ...]) -> str:
    if isinstance(value, str):
        raw = value.strip()
        if raw:
            match = ENV_REF_RE.match(raw)
            if match:
                return os.environ.get(match.group(1), "").strip()
            return raw
    for name in env_fallbacks:
        env_val = os.environ.get(name, "").strip()
        if env_val:
            return env_val
    return ""


def resolve_device_identity(config: dict[str, Any], db_path: Path) -> dict[str, str]:
    """Return a stable local device_id and human-friendly device_name."""
    cfg_id = str(config.get("device_id") or "").strip()
    cfg_name = str(config.get("device_name") or "").strip()
    host = socket.gethostname().split(".")[0] or "local"

    identity_file = db_path.expanduser().resolve().parent / "device.json"
    stored: dict[str, Any] = {}
    if identity_file.is_file():
        try:
            loaded = json.loads(identity_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stored = loaded
        except (OSError, json.JSONDecodeError):
            stored = {}

    device_id = _slugify(cfg_id) if cfg_id else str(stored.get("device_id") or "").strip()
    if not device_id:
        device_id = f"{_slugify(host, 'machine')}-{secrets.token_hex(3)}"

    device_name = cfg_name or str(stored.get("device_name") or "").strip() or host

    if not cfg_id and (stored.get("device_id") != device_id or stored.get("device_name") != device_name):
        try:
            identity_file.parent.mkdir(parents=True, exist_ok=True)
            identity_file.write_text(
                json.dumps(
                    {
                        "device_id": device_id,
                        "device_name": device_name,
                        "platform": platform.system(),
                        "arch": platform.machine(),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass

    return {
        "device_id": device_id,
        "device_name": device_name,
        "platform": platform.system() or "unknown",
        "arch": platform.machine() or "unknown",
    }


def git_remote_repo_name(project_path: str) -> str | None:
    """Extract canonical repository name from .git/config origin URL (read-only)."""
    if not project_path or project_path == "unknown":
        return None
    root = Path(project_path)
    git_entry = root / ".git"
    if not git_entry.exists():
        return None
    config_file: Path | None = None
    if git_entry.is_dir():
        config_file = git_entry / "config"
    elif git_entry.is_file():
        try:
            first_line = git_entry.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
            if first_line.lower().startswith("gitdir:"):
                git_dir = Path(first_line.split(":", 1)[1].strip())
                if not git_dir.is_absolute():
                    git_dir = (root / git_dir).resolve()
                # Worktrees share parent commondir config.
                commondir = git_dir / "commondir"
                if commondir.is_file():
                    rel = commondir.read_text(encoding="utf-8", errors="replace").strip()
                    git_dir = (git_dir / rel).resolve()
                config_file = git_dir / "config"
        except (OSError, IndexError):
            return None
    if not config_file or not config_file.is_file():
        return None
    try:
        in_origin = False
        for line in config_file.read_text(encoding="utf-8", errors="replace").splitlines():
            if REMOTE_ORIGIN_SECTION_RE.match(line):
                in_origin = True
                continue
            if in_origin and SECTION_RE.match(line):
                break
            if in_origin:
                match = GIT_REMOTE_URL_RE.match(line)
                if match:
                    url = match.group(1).strip().rstrip("/")
                    if url.endswith(".git"):
                        url = url[:-4]
                    tail = re.split(r"[/:]", url)[-1].strip()
                    return tail or None
    except OSError:
        return None
    return None


@dataclass
class S3Config:
    enabled: bool = False
    provider: str = "s3"  # "r2" | "oss" | "s3"
    bucket: str = ""
    prefix: str = "codex-office"
    endpoint: str = ""
    region: str = "us-east-1"
    signing_region: str = "us-east-1"
    addressing_style: str = "path"  # "path" | "virtual"
    access_key_id: str = ""
    secret_access_key: str = ""
    session_token: str = ""
    account_id: str = ""
    auto_sync_on_refresh: bool = True
    timeout_seconds: int = 20

    @property
    def is_configured(self) -> bool:
        return bool(
            self.enabled
            and self.bucket
            and self.endpoint
            and self.access_key_id
            and self.secret_access_key
        )

    def public_summary(self) -> dict[str, Any]:
        """Return a credential-free configuration summary safe for UI and logs."""
        provider_labels = {
            "r2": "Cloudflare R2",
            "oss": "阿里云 OSS",
            "s3": "S3 兼容存储",
        }
        return {
            "enabled": self.enabled,
            "configured": self.is_configured,
            "provider": self.provider,
            "provider_label": provider_labels.get(self.provider, self.provider),
            "bucket": self.bucket,
            "prefix": self.prefix,
            "endpoint": self.endpoint,
            "region": self.region,
            "addressing_style": self.addressing_style,
            "auto_sync_on_refresh": self.auto_sync_on_refresh,
            "has_credentials": bool(self.access_key_id and self.secret_access_key),
        }


def parse_s3_config(config: dict[str, Any]) -> S3Config:
    """Resolve cloud_sync settings with built-in presets for R2 and Aliyun OSS."""
    raw = config.get("cloud_sync")
    if not isinstance(raw, dict):
        return S3Config()

    enabled = bool(raw.get("enabled", False))
    provider = str(raw.get("provider") or "s3").strip().lower()
    if provider in {"cloudflare", "cloudflare_r2", "cloudflare-r2"}:
        provider = "r2"
    elif provider in {"aliyun", "aliyun_oss", "aliyun-oss", "alibaba"}:
        provider = "oss"
    elif provider not in {"r2", "oss", "s3"}:
        provider = "s3"

    bucket = str(raw.get("bucket") or os.environ.get("CODEX_OFFICE_S3_BUCKET", "")).strip()
    prefix = str(raw.get("prefix") or "codex-office").strip().strip("/") or "codex-office"
    account_id = str(raw.get("account_id") or os.environ.get("CODEX_OFFICE_R2_ACCOUNT_ID", "")).strip()
    endpoint = str(raw.get("endpoint") or os.environ.get("CODEX_OFFICE_S3_ENDPOINT", "")).strip().rstrip("/")
    raw_region = str(raw.get("region") or os.environ.get("CODEX_OFFICE_S3_REGION", "")).strip()
    raw_signing_region = str(raw.get("signing_region") or "").strip()
    raw_style = str(raw.get("addressing_style") or "auto").strip().lower()

    if provider == "r2":
        region = raw_region or "auto"
        signing_region = raw_signing_region or region
        if not endpoint and account_id:
            endpoint = f"https://{account_id}.r2.cloudflarestorage.com"
        addressing_style = "path" if raw_style in {"", "auto"} else raw_style
    elif provider == "oss":
        # Aliyun OSS S3-compatible endpoint:
        # e.g. region="cn-hangzhou" or "oss-cn-hangzhou" -> https://oss-cn-hangzhou.aliyuncs.com
        clean_region = raw_region or "cn-hangzhou"
        oss_region = clean_region if clean_region.startswith("oss-") else f"oss-{clean_region}"
        region = oss_region
        signing_region = raw_signing_region or oss_region
        if not endpoint:
            endpoint = f"https://{oss_region}.aliyuncs.com"
        # Aliyun OSS requires virtual-hosted-style addressing by default.
        addressing_style = "virtual" if raw_style in {"", "auto"} else raw_style
    else:
        region = raw_region or "us-east-1"
        signing_region = raw_signing_region or region
        if not endpoint:
            endpoint = f"https://s3.{region}.amazonaws.com"
        if raw_style in {"", "auto"}:
            addressing_style = "virtual" if endpoint.endswith(".amazonaws.com") else "path"
        else:
            addressing_style = raw_style

    if endpoint and "://" not in endpoint:
        endpoint = "https://" + endpoint
    if addressing_style not in {"path", "virtual"}:
        addressing_style = "path"

    access_key = _resolve_secret(
        raw.get("access_key_id"),
        ("CODEX_OFFICE_S3_ACCESS_KEY_ID", "AWS_ACCESS_KEY_ID"),
    )
    secret_key = _resolve_secret(
        raw.get("secret_access_key"),
        ("CODEX_OFFICE_S3_SECRET_ACCESS_KEY", "AWS_SECRET_ACCESS_KEY"),
    )
    session_token = _resolve_secret(
        raw.get("session_token"),
        ("CODEX_OFFICE_S3_SESSION_TOKEN", "AWS_SESSION_TOKEN"),
    )
    try:
        timeout = max(5, min(120, int(raw.get("timeout_seconds", 20))))
    except (TypeError, ValueError):
        timeout = 20

    return S3Config(
        enabled=enabled,
        provider=provider,
        bucket=bucket,
        prefix=prefix,
        endpoint=endpoint,
        region=region,
        signing_region=signing_region,
        addressing_style=addressing_style,
        access_key_id=access_key,
        secret_access_key=secret_key,
        session_token=session_token,
        account_id=account_id,
        auto_sync_on_refresh=bool(raw.get("auto_sync_on_refresh", True)),
        timeout_seconds=timeout,
    )


def _sigv4_sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_signing_key(secret_key: str, date_stamp: str, region: str, service: str = "s3") -> bytes:
    k_date = _sigv4_sign(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _sigv4_sign(k_date, region)
    k_service = _sigv4_sign(k_region, service)
    return _sigv4_sign(k_service, "aws4_request")


def _encode_uri_path(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    return "/".join(urllib.parse.quote(seg, safe="-_.~") for seg in path.split("/"))


def _canonical_query(params: dict[str, str] | None) -> str:
    if not params:
        return ""
    pairs = sorted(
        (urllib.parse.quote(str(k), safe="-_.~"), urllib.parse.quote(str(v), safe="-_.~"))
        for k, v in params.items()
    )
    return "&".join(f"{k}={v}" for k, v in pairs)


class S3Client:
    """Minimal standard-library AWS SigV4 client compatible with R2, Aliyun OSS, and S3."""

    def __init__(self, config: S3Config):
        self.config = config
        if not config.bucket or not config.endpoint:
            raise CloudSyncError("S3 配置不完整：缺少 bucket 或 endpoint")
        if not config.access_key_id or not config.secret_access_key:
            raise CloudSyncError("S3 凭证未配置：请设置 access_key_id 与 secret_access_key（或对应环境变量）")

    def build_url_and_path(self, key: str = "") -> tuple[str, str, str]:
        """Return (full_base_url_without_query, host_header, canonical_uri)."""
        parsed = urllib.parse.urlsplit(self.config.endpoint)
        scheme = parsed.scheme or "https"
        netloc = parsed.netloc
        base_path = parsed.path.rstrip("/")
        clean_key = key.lstrip("/")

        if self.config.addressing_style == "virtual":
            host = f"{self.config.bucket}.{netloc}"
            raw_path = f"{base_path}/{clean_key}" if clean_key else (base_path or "/")
        else:
            host = netloc
            if clean_key:
                raw_path = f"{base_path}/{self.config.bucket}/{clean_key}"
            else:
                raw_path = f"{base_path}/{self.config.bucket}"

        canonical_uri = _encode_uri_path(raw_path)
        return f"{scheme}://{host}{canonical_uri}", host, canonical_uri

    def sign_headers(
        self,
        method: str,
        key: str = "",
        query: dict[str, str] | None = None,
        payload: bytes = b"",
        extra_headers: dict[str, str] | None = None,
        now: datetime | None = None,
    ) -> tuple[str, dict[str, str]]:
        """Build full request URL and SigV4-signed HTTP headers."""
        dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = dt.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(payload).hexdigest() if payload else EMPTY_SHA256

        base_url, host, canonical_uri = self.build_url_and_path(key)
        canonical_qs = _canonical_query(query)
        full_url = f"{base_url}?{canonical_qs}" if canonical_qs else base_url

        headers_to_sign: dict[str, str] = {
            "host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if self.config.session_token:
            headers_to_sign["x-amz-security-token"] = self.config.session_token

        request_headers: dict[str, str] = {
            "Host": host,
            "X-Amz-Content-Sha256": payload_hash,
            "X-Amz-Date": amz_date,
        }
        if self.config.session_token:
            request_headers["X-Amz-Security-Token"] = self.config.session_token

        for k, v in (extra_headers or {}).items():
            lower_k = k.lower().strip()
            clean_v = " ".join(str(v).strip().split())
            request_headers[k] = clean_v
            if lower_k in {"content-type", "content-encoding"} or lower_k.startswith("x-amz-"):
                headers_to_sign[lower_k] = clean_v

        sorted_keys = sorted(headers_to_sign)
        canonical_headers = "".join(f"{k}:{headers_to_sign[k]}\n" for k in sorted_keys)
        signed_headers = ";".join(sorted_keys)
        canonical_request = "\n".join(
            [method.upper(), canonical_uri, canonical_qs, canonical_headers, signed_headers, payload_hash]
        )

        credential_scope = f"{date_stamp}/{self.config.signing_region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [
                "AWS4-HMAC-SHA256",
                amz_date,
                credential_scope,
                hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
            ]
        )
        signing_key = _sigv4_signing_key(
            self.config.secret_access_key, date_stamp, self.config.signing_region, "s3"
        )
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        request_headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.config.access_key_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        return full_url, request_headers

    def _request(
        self,
        method: str,
        key: str = "",
        query: dict[str, str] | None = None,
        payload: bytes = b"",
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url, headers = self.sign_headers(method, key, query, payload, extra_headers)
        req = urllib.request.Request(
            url,
            data=payload if method.upper() in {"PUT", "POST"} else None,
            headers=headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_seconds) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, resp_headers, resp.read()
        except urllib.error.HTTPError as exc:
            body_text = ""
            try:
                body_text = exc.read(512).decode("utf-8", errors="replace").strip()
            except OSError:
                pass
            code_match = re.search(r"<Code>([^<]+)</Code>", body_text)
            msg_match = re.search(r"<Message>([^<]+)</Message>", body_text)
            detail = (
                f"{code_match.group(1)}: {msg_match.group(1)}"
                if code_match and msg_match
                else (code_match.group(1) if code_match else body_text[:160])
            )
            raise CloudSyncError(f"S3 {method} 失败（HTTP {exc.code}）：{detail or exc.reason}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise CloudSyncError(f"无法连接云端存储（{self.config.endpoint}）：{exc}") from exc

    def test_connection(self) -> dict[str, Any]:
        """Verify bucket access via ListObjectsV2 (max-keys=1)."""
        prefix = f"{self.config.prefix}/devices/"
        status, _, body = self._request(
            "GET",
            key="",
            query={"list-type": "2", "max-keys": "1", "prefix": prefix},
        )
        return {"ok": status == 200, "status": status, "prefix": prefix, "bytes": len(body)}

    def put_object(self, key: str, payload: bytes, content_type: str = "application/gzip") -> str:
        _, headers, _ = self._request(
            "PUT",
            key=key,
            payload=payload,
            extra_headers={"Content-Type": content_type},
        )
        return headers.get("etag", "").strip('"')

    def get_object(self, key: str) -> tuple[bytes, str]:
        _, headers, body = self._request("GET", key=key)
        return body, headers.get("etag", "").strip('"')

    def list_objects(self, prefix: str) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            query: dict[str, str] = {"list-type": "2", "prefix": prefix, "max-keys": "1000"}
            if token:
                query["continuation-token"] = token
            _, _, body = self._request("GET", key="", query=query)
            root = ET.fromstring(body)
            ns = ""
            if root.tag.startswith("{"):
                ns = root.tag.split("}", 1)[0] + "}"
            for node in root.findall(f"{ns}Contents"):
                key_el = node.find(f"{ns}Key")
                if key_el is None or not key_el.text:
                    continue
                etag_el = node.find(f"{ns}ETag")
                size_el = node.find(f"{ns}Size")
                mod_el = node.find(f"{ns}LastModified")
                results.append(
                    {
                        "key": key_el.text,
                        "etag": (etag_el.text or "").strip('"') if etag_el is not None else "",
                        "size": int(size_el.text or 0) if size_el is not None else 0,
                        "last_modified": (mod_el.text or "") if mod_el is not None else "",
                    }
                )
            truncated_el = root.find(f"{ns}IsTruncated")
            is_truncated = truncated_el is not None and (truncated_el.text or "").lower() == "true"
            next_el = root.find(f"{ns}NextContinuationToken")
            if is_truncated and next_el is not None and next_el.text:
                token = next_el.text
            else:
                break
        return results


def ensure_sync_tables(conn: sqlite3.Connection) -> None:
    """Create cloud-sync & quota-snapshot tables if they do not exist."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS quota_snapshots (
            device_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            subscription_id TEXT NOT NULL,
            limit_id TEXT NOT NULL,
            limit_name TEXT NOT NULL DEFAULT '',
            plan_type TEXT NOT NULL DEFAULT '',
            captured_at TEXT NOT NULL,
            windows_json TEXT NOT NULL DEFAULT '[]',
            credits_json TEXT NOT NULL DEFAULT '{}',
            source TEXT NOT NULL DEFAULT 'local_log',
            PRIMARY KEY (device_id, provider, subscription_id, limit_id, captured_at)
        );

        CREATE INDEX IF NOT EXISTS quota_snapshots_sub_idx
            ON quota_snapshots(subscription_id, limit_id, captured_at);

        CREATE TABLE IF NOT EXISTS remote_devices (
            device_id TEXT PRIMARY KEY,
            device_name TEXT NOT NULL,
            platform TEXT NOT NULL DEFAULT '',
            arch TEXT NOT NULL DEFAULT '',
            app_version TEXT NOT NULL DEFAULT '',
            synced_at TEXT NOT NULL DEFAULT '',
            etag TEXT NOT NULL DEFAULT '',
            bucket_count INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            last_pulled_at TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS remote_usage_buckets (
            device_id TEXT NOT NULL,
            device_name TEXT NOT NULL,
            day TEXT NOT NULL,
            local_hour INTEGER NOT NULL DEFAULT 0,
            weekday INTEGER NOT NULL DEFAULT 0,
            project TEXT NOT NULL,
            model TEXT NOT NULL,
            pricing_tier TEXT NOT NULL DEFAULT 'short',
            agent_tool TEXT NOT NULL DEFAULT 'codex',
            model_provider TEXT NOT NULL DEFAULT 'unknown',
            reasoning_effort TEXT NOT NULL DEFAULT 'unknown',
            agent_type TEXT NOT NULL DEFAULT 'main',
            agent_nickname TEXT NOT NULL DEFAULT '',
            source_surface TEXT NOT NULL DEFAULT 'unknown',
            originator TEXT NOT NULL DEFAULT 'unknown',
            cli_version TEXT NOT NULL DEFAULT 'unknown',
            context_window INTEGER,
            calls INTEGER NOT NULL DEFAULT 0,
            cache_hit_calls INTEGER NOT NULL DEFAULT 0,
            sessions INTEGER NOT NULL DEFAULT 0,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            cached_input_tokens INTEGER NOT NULL DEFAULT 0,
            cache_write_input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            reasoning_output_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS remote_usage_buckets_day_idx
            ON remote_usage_buckets(day);
        CREATE INDEX IF NOT EXISTS remote_usage_buckets_device_idx
            ON remote_usage_buckets(device_id);

        CREATE TABLE IF NOT EXISTS remote_recent_buckets (
            device_id TEXT NOT NULL,
            bucket_ts_utc TEXT NOT NULL,
            agent_tool TEXT NOT NULL DEFAULT 'codex',
            model_provider TEXT NOT NULL DEFAULT 'unknown',
            model TEXT NOT NULL,
            pricing_tier TEXT NOT NULL DEFAULT 'short',
            calls INTEGER NOT NULL DEFAULT 0,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            cached_input_tokens INTEGER NOT NULL DEFAULT 0,
            cache_write_input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            reasoning_output_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (device_id, bucket_ts_utc, agent_tool, model, pricing_tier)
        );

        CREATE INDEX IF NOT EXISTS remote_recent_buckets_ts_idx
            ON remote_recent_buckets(bucket_ts_utc);
        """
    )
    conn.commit()


def _parse_iso_utc(ts: str) -> datetime | None:
    if not ts:
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _floor_15m_utc(dt: datetime) -> str:
    floored = dt.astimezone(timezone.utc).replace(minute=(dt.minute // 15) * 15, second=0, microsecond=0)
    return floored.isoformat(timespec="seconds").replace("+00:00", "Z")


def export_device_snapshot(
    conn: sqlite3.Connection,
    device: dict[str, str],
    resolver: Any,
    long_threshold: int = 272000,
    now: datetime | None = None,
    price_book: Any = None,
) -> dict[str, Any]:
    """Export privacy-safe hourly rollups, recent 15m buckets, and quota snapshots for this device."""
    ensure_sync_tables(conn)
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    recent_cutoff = now_utc - timedelta(days=14)
    quota_cutoff = (now_utc - timedelta(days=35)).isoformat(timespec="seconds").replace("+00:00", "Z")

    project_name_cache: dict[str, str] = {}

    def canonical_project(cwd: str) -> str:
        if cwd in project_name_cache:
            return project_name_cache[cwd]
        name, project_path = resolver.resolve(cwd)
        # Prefer git remote repo name if available for cross-device project normalization.
        remote_name = git_remote_repo_name(project_path)
        resolved = remote_name or name or "unknown"
        project_name_cache[cwd] = resolved
        return resolved

    hourly_map: dict[tuple[Any, ...], dict[str, Any]] = {}
    recent_15m_map: dict[tuple[Any, ...], dict[str, Any]] = {}

    rows = conn.execute(
        """
        SELECT timestamp, day, local_hour, weekday, cwd, model, session_id,
               originator, source_surface, cli_version, reasoning_effort,
               agent_type, agent_nickname, model_provider, agent_tool,
               input_tokens, cached_input_tokens, cache_write_input_tokens,
               output_tokens, reasoning_output_tokens, total_tokens, context_window
        FROM usage_events
        """
    )
    for row in rows:
        in_tok = int(row["input_tokens"] or 0)
        cached_tok = int(row["cached_input_tokens"] or 0)
        write_tok = int(row["cache_write_input_tokens"] or 0)
        out_tok = int(row["output_tokens"] or 0)
        reason_tok = int(row["reasoning_output_tokens"] or 0)
        total_tok = int(row["total_tokens"] or 0)
        model_name = str(row["model"] or "unknown")
        threshold = price_book.long_threshold_for(model_name) if price_book is not None else long_threshold
        tier = "long" if in_tok > threshold else "short"
        project = canonical_project(str(row["cwd"] or "unknown"))

        h_key = (
            str(row["day"]),
            int(row["local_hour"] or 0),
            int(row["weekday"] or 0),
            project,
            str(row["model"] or "unknown"),
            tier,
            str(row["agent_tool"] or "codex"),
            str(row["model_provider"] or "unknown"),
            str(row["reasoning_effort"] or "unknown"),
            str(row["agent_type"] or "main"),
            str(row["agent_nickname"] or ""),
            str(row["source_surface"] or "unknown"),
            str(row["originator"] or "unknown"),
            str(row["cli_version"] or "unknown"),
            int(row["context_window"]) if row["context_window"] is not None else None,
        )
        bucket = hourly_map.get(h_key)
        if bucket is None:
            bucket = {
                "day": h_key[0],
                "local_hour": h_key[1],
                "weekday": h_key[2],
                "project": h_key[3],
                "model": h_key[4],
                "pricing_tier": h_key[5],
                "agent_tool": h_key[6],
                "model_provider": h_key[7],
                "reasoning_effort": h_key[8],
                "agent_type": h_key[9],
                "agent_nickname": h_key[10],
                "source_surface": h_key[11],
                "originator": h_key[12],
                "cli_version": h_key[13],
                "context_window": h_key[14],
                "calls": 0,
                "cache_hit_calls": 0,
                "_sessions": set(),
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "cache_write_input_tokens": 0,
                "output_tokens": 0,
                "reasoning_output_tokens": 0,
                "total_tokens": 0,
            }
            hourly_map[h_key] = bucket
        bucket["calls"] += 1
        if cached_tok > 0:
            bucket["cache_hit_calls"] += 1
        sid = str(row["session_id"] or "")
        if sid:
            bucket["_sessions"].add(sid)
        bucket["input_tokens"] += in_tok
        bucket["cached_input_tokens"] += cached_tok
        bucket["cache_write_input_tokens"] += write_tok
        bucket["output_tokens"] += out_tok
        bucket["reasoning_output_tokens"] += reason_tok
        bucket["total_tokens"] += total_tok

        dt = _parse_iso_utc(str(row["timestamp"] or ""))
        if dt is not None and dt >= recent_cutoff:
            r_key = (
                _floor_15m_utc(dt),
                str(row["agent_tool"] or "codex"),
                str(row["model_provider"] or "unknown"),
                str(row["model"] or "unknown"),
                tier,
            )
            rb = recent_15m_map.get(r_key)
            if rb is None:
                rb = {
                    "bucket_ts_utc": r_key[0],
                    "agent_tool": r_key[1],
                    "model_provider": r_key[2],
                    "model": r_key[3],
                    "pricing_tier": r_key[4],
                    "calls": 0,
                    "input_tokens": 0,
                    "cached_input_tokens": 0,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 0,
                    "reasoning_output_tokens": 0,
                    "total_tokens": 0,
                }
                recent_15m_map[r_key] = rb
            rb["calls"] += 1
            rb["input_tokens"] += in_tok
            rb["cached_input_tokens"] += cached_tok
            rb["cache_write_input_tokens"] += write_tok
            rb["output_tokens"] += out_tok
            rb["reasoning_output_tokens"] += reason_tok
            rb["total_tokens"] += total_tok

    hourly_buckets: list[dict[str, Any]] = []
    for bucket in hourly_map.values():
        sessions = bucket.pop("_sessions")
        bucket["sessions"] = len(sessions)
        hourly_buckets.append(bucket)
    hourly_buckets.sort(key=lambda b: (b["day"], b["local_hour"], b["project"], b["model"]))

    recent_buckets = sorted(
        recent_15m_map.values(),
        key=lambda b: (b["bucket_ts_utc"], b["agent_tool"], b["model"]),
    )

    quota_rows = conn.execute(
        """
        SELECT provider, subscription_id, limit_id, limit_name, plan_type,
               captured_at, windows_json, credits_json, source
        FROM quota_snapshots
        WHERE device_id = ? AND captured_at >= ?
        ORDER BY captured_at ASC
        """,
        (device["device_id"], quota_cutoff),
    ).fetchall()
    quota_snapshots = [
        {
            "provider": r["provider"],
            "subscription_id": r["subscription_id"],
            "limit_id": r["limit_id"],
            "limit_name": r["limit_name"],
            "plan_type": r["plan_type"],
            "captured_at": r["captured_at"],
            "windows": json.loads(r["windows_json"] or "[]"),
            "credits": json.loads(r["credits_json"] or "{}"),
            "source": r["source"],
        }
        for r in quota_rows
    ]

    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "device": {
            "device_id": device["device_id"],
            "device_name": device["device_name"],
            "platform": device.get("platform", ""),
            "arch": device.get("arch", ""),
            "app_version": VERSION,
            "synced_at": now_utc.isoformat(timespec="seconds").replace("+00:00", "Z"),
        },
        "hourly_buckets": hourly_buckets,
        "recent_15m_buckets": recent_buckets,
        "quota_snapshots": quota_snapshots,
    }


def import_remote_snapshot(
    conn: sqlite3.Connection,
    snapshot: dict[str, Any],
    etag: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Replace cached data for one remote device atomically."""
    ensure_sync_tables(conn)
    dev = snapshot.get("device")
    if not isinstance(dev, dict) or not dev.get("device_id"):
        raise CloudSyncError("远端设备快照格式无效：缺少 device.device_id")

    device_id = str(dev["device_id"]).strip()
    device_name = str(dev.get("device_name") or device_id).strip()
    now_iso = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    hourly = snapshot.get("hourly_buckets") or []
    recent = snapshot.get("recent_15m_buckets") or []
    quotas = snapshot.get("quota_snapshots") or []

    conn.execute("DELETE FROM remote_usage_buckets WHERE device_id = ?", (device_id,))
    conn.execute("DELETE FROM remote_recent_buckets WHERE device_id = ?", (device_id,))
    conn.execute("DELETE FROM quota_snapshots WHERE device_id = ?", (device_id,))

    total_tokens = 0
    for b in hourly:
        if not isinstance(b, dict) or not b.get("day"):
            continue
        t = int(b.get("total_tokens") or 0)
        total_tokens += t
        conn.execute(
            """
            INSERT INTO remote_usage_buckets (
                device_id, device_name, day, local_hour, weekday, project, model,
                pricing_tier, agent_tool, model_provider, reasoning_effort,
                agent_type, agent_nickname, source_surface, originator, cli_version,
                context_window, calls, cache_hit_calls, sessions,
                input_tokens, cached_input_tokens, cache_write_input_tokens,
                output_tokens, reasoning_output_tokens, total_tokens
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                device_id,
                device_name,
                str(b["day"]),
                int(b.get("local_hour") or 0),
                int(b.get("weekday") or 0),
                str(b.get("project") or "unknown"),
                str(b.get("model") or "unknown"),
                str(b.get("pricing_tier") or "short"),
                str(b.get("agent_tool") or "codex"),
                str(b.get("model_provider") or "unknown"),
                str(b.get("reasoning_effort") or "unknown"),
                str(b.get("agent_type") or "main"),
                str(b.get("agent_nickname") or ""),
                str(b.get("source_surface") or "unknown"),
                str(b.get("originator") or "unknown"),
                str(b.get("cli_version") or "unknown"),
                int(b["context_window"]) if b.get("context_window") is not None else None,
                int(b.get("calls") or 0),
                int(b.get("cache_hit_calls") or 0),
                int(b.get("sessions") or 0),
                int(b.get("input_tokens") or 0),
                int(b.get("cached_input_tokens") or 0),
                int(b.get("cache_write_input_tokens") or 0),
                int(b.get("output_tokens") or 0),
                int(b.get("reasoning_output_tokens") or 0),
                t,
            ),
        )

    for rb in recent:
        if not isinstance(rb, dict) or not rb.get("bucket_ts_utc"):
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO remote_recent_buckets (
                device_id, bucket_ts_utc, agent_tool, model_provider, model,
                pricing_tier, calls, input_tokens, cached_input_tokens,
                cache_write_input_tokens, output_tokens, reasoning_output_tokens, total_tokens
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                device_id,
                str(rb["bucket_ts_utc"]),
                str(rb.get("agent_tool") or "codex"),
                str(rb.get("model_provider") or "unknown"),
                str(rb.get("model") or "unknown"),
                str(rb.get("pricing_tier") or "short"),
                int(rb.get("calls") or 0),
                int(rb.get("input_tokens") or 0),
                int(rb.get("cached_input_tokens") or 0),
                int(rb.get("cache_write_input_tokens") or 0),
                int(rb.get("output_tokens") or 0),
                int(rb.get("reasoning_output_tokens") or 0),
                int(rb.get("total_tokens") or 0),
            ),
        )

    for qs in quotas:
        if not isinstance(qs, dict) or not qs.get("captured_at"):
            continue
        conn.execute(
            """
            INSERT OR REPLACE INTO quota_snapshots (
                device_id, provider, subscription_id, limit_id, limit_name,
                plan_type, captured_at, windows_json, credits_json, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                device_id,
                str(qs.get("provider") or "openai"),
                str(qs.get("subscription_id") or "codex"),
                str(qs.get("limit_id") or "default"),
                str(qs.get("limit_name") or ""),
                str(qs.get("plan_type") or ""),
                str(qs["captured_at"]),
                json.dumps(qs.get("windows") or [], ensure_ascii=False, separators=(",", ":")),
                json.dumps(qs.get("credits") or {}, ensure_ascii=False, separators=(",", ":")),
                str(qs.get("source") or "remote_sync"),
            ),
        )

    conn.execute(
        """
        INSERT OR REPLACE INTO remote_devices (
            device_id, device_name, platform, arch, app_version,
            synced_at, etag, bucket_count, total_tokens, last_pulled_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            device_id,
            device_name,
            str(dev.get("platform") or ""),
            str(dev.get("arch") or ""),
            str(dev.get("app_version") or ""),
            str(dev.get("synced_at") or ""),
            etag,
            len(hourly),
            total_tokens,
            now_iso,
        ),
    )
    conn.commit()
    return {
        "device_id": device_id,
        "device_name": device_name,
        "buckets": len(hourly),
        "quotas": len(quotas),
        "total_tokens": total_tokens,
    }


def sync_with_cloud(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    db_path: Path,
    resolver: Any,
    long_threshold: int = 272000,
    push: bool = True,
    pull: bool = True,
    test_only: bool = False,
    price_book: Any = None,
) -> dict[str, Any]:
    """Push local hourly snapshot and pull other devices from S3/R2/OSS."""
    ensure_sync_tables(conn)
    s3_cfg = parse_s3_config(config)
    device = resolve_device_identity(config, db_path)
    started = time.monotonic()

    if not s3_cfg.enabled:
        return {
            "ok": False,
            "skipped": True,
            "reason": "cloud_sync 未启用",
            "config": s3_cfg.public_summary(),
            "device": device,
        }

    client = S3Client(s3_cfg)
    if test_only:
        probe = client.test_connection()
        return {
            "ok": bool(probe.get("ok")),
            "test_only": True,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "config": s3_cfg.public_summary(),
            "device": device,
            "probe": probe,
        }

    devices_prefix = f"{s3_cfg.prefix}/devices/"
    my_key = f"{devices_prefix}{device['device_id']}.json.gz"
    uploaded_bytes = 0
    uploaded_buckets = 0
    uploaded_etag = ""

    if push:
        snapshot = export_device_snapshot(
            conn, device, resolver, long_threshold=long_threshold, price_book=price_book
        )
        raw_json = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz_payload = gzip.compress(raw_json, compresslevel=6)
        uploaded_etag = client.put_object(my_key, gz_payload, content_type="application/gzip")
        uploaded_bytes = len(gz_payload)
        uploaded_buckets = len(snapshot["hourly_buckets"])

    pulled_devices: list[dict[str, Any]] = []
    skipped_unchanged = 0
    errors: list[str] = []

    if pull:
        existing_etags = {
            row["device_id"]: row["etag"]
            for row in conn.execute("SELECT device_id, etag FROM remote_devices")
        }
        objects = client.list_objects(devices_prefix)
        seen_remote_ids: set[str] = set()
        for obj in objects:
            key = str(obj["key"])
            if not key.endswith(".json.gz") or key == my_key:
                continue
            remote_id = Path(key).name[:-8]  # strip ".json.gz"
            if not remote_id or remote_id == device["device_id"]:
                continue
            seen_remote_ids.add(remote_id)
            if obj.get("etag") and existing_etags.get(remote_id) == obj["etag"]:
                skipped_unchanged += 1
                continue
            try:
                raw_bytes, etag = client.get_object(key)
                if raw_bytes[:2] == b"\x1f\x8b":
                    raw_bytes = gzip.decompress(raw_bytes)
                parsed = json.loads(raw_bytes.decode("utf-8"))
                info = import_remote_snapshot(conn, parsed, etag=etag or obj.get("etag", ""))
                pulled_devices.append(info)
            except (CloudSyncError, OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                errors.append(f"{remote_id}: {str(exc)[:160]}")

        # Remove devices that are no longer present in the cloud bucket.
        for old_id in set(existing_etags) - seen_remote_ids:
            conn.execute("DELETE FROM remote_devices WHERE device_id = ?", (old_id,))
            conn.execute("DELETE FROM remote_usage_buckets WHERE device_id = ?", (old_id,))
            conn.execute("DELETE FROM remote_recent_buckets WHERE device_id = ?", (old_id,))
            conn.execute("DELETE FROM quota_snapshots WHERE device_id = ?", (old_id,))
        conn.commit()

    return {
        "ok": not errors,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "config": s3_cfg.public_summary(),
        "device": device,
        "pushed": {
            "key": my_key,
            "bytes_gz": uploaded_bytes,
            "buckets": uploaded_buckets,
            "etag": uploaded_etag,
        }
        if push
        else None,
        "pulled": {
            "updated_devices": pulled_devices,
            "unchanged_devices": skipped_unchanged,
            "errors": errors,
        }
        if pull
        else None,
    }


def list_devices_summary(
    conn: sqlite3.Connection,
    config: dict[str, Any],
    db_path: Path,
) -> dict[str, Any]:
    """Return local + cached remote device summaries and cloud sync status for the dashboard."""
    ensure_sync_tables(conn)
    local_dev = resolve_device_identity(config, db_path)
    s3_cfg = parse_s3_config(config)

    local_row = conn.execute(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(total_tokens), 0) AS total_tokens, MAX(timestamp) AS last_ts FROM usage_events"
    ).fetchone()
    devices: list[dict[str, Any]] = [
        {
            "device_id": local_dev["device_id"],
            "device_name": local_dev["device_name"],
            "platform": local_dev.get("platform", ""),
            "arch": local_dev.get("arch", ""),
            "is_local": True,
            "app_version": VERSION,
            "calls": int(local_row["calls"] or 0),
            "total_tokens": int(local_row["total_tokens"] or 0),
            "synced_at": str(local_row["last_ts"] or ""),
        }
    ]
    for row in conn.execute(
        """
        SELECT r.device_id, r.device_name, r.platform, r.arch, r.app_version,
               r.synced_at, r.last_pulled_at, r.bucket_count, r.total_tokens,
               COALESCE((SELECT SUM(calls) FROM remote_usage_buckets b WHERE b.device_id = r.device_id), 0) AS calls
        FROM remote_devices r
        ORDER BY r.total_tokens DESC, r.device_name ASC
        """
    ):
        if row["device_id"] == local_dev["device_id"]:
            continue
        devices.append(
            {
                "device_id": row["device_id"],
                "device_name": row["device_name"],
                "platform": row["platform"],
                "arch": row["arch"],
                "is_local": False,
                "app_version": row["app_version"],
                "calls": int(row["calls"] or 0),
                "total_tokens": int(row["total_tokens"] or 0),
                "synced_at": row["synced_at"],
                "last_pulled_at": row["last_pulled_at"],
                "bucket_count": int(row["bucket_count"] or 0),
            }
        )

    total_all = sum(d["total_tokens"] for d in devices)
    for d in devices:
        d["token_share"] = d["total_tokens"] / total_all if total_all else 0.0

    return {
        "local_device": local_dev,
        "cloud_sync": s3_cfg.public_summary(),
        "devices": devices,
        "device_count": len(devices),
        "remote_count": max(0, len(devices) - 1),
    }


def query_remote_bucket_events(
    conn: sqlite3.Connection,
    start_day: str | None = None,
    end_day: str | None = None,
    local_device_id: str = "",
) -> list[dict[str, Any]]:
    """Return remote hourly buckets shaped as synthetic aggregated rows for dashboard merging."""
    ensure_sync_tables(conn)
    sql = """
        SELECT device_id, device_name, day, local_hour, weekday, project, model,
               pricing_tier, agent_tool, model_provider, reasoning_effort,
               agent_type, agent_nickname, source_surface, originator, cli_version,
               context_window, calls, cache_hit_calls, sessions,
               input_tokens, cached_input_tokens, cache_write_input_tokens,
               output_tokens, reasoning_output_tokens, total_tokens
        FROM remote_usage_buckets
        WHERE device_id != ?
    """
    params: list[Any] = [local_device_id]
    if start_day:
        sql += " AND day >= ?"
        params.append(start_day)
    if end_day:
        sql += " AND day <= ?"
        params.append(end_day)
    sql += " ORDER BY day, local_hour"

    result: list[dict[str, Any]] = []
    for row in conn.execute(sql, params):
        item = dict(row)
        item["is_bucket"] = True
        item["cwd"] = item["project"]
        item["timestamp"] = f"{item['day']}T{int(item['local_hour']):02d}:00:00"
        item["session_id"] = ""
        result.append(item)
    return result
