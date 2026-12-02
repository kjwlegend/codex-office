"""Loopback-only workbench server; Codex databases are always read-only."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from agent_graph import ACTIVE_STATES, AgentGraphCollector
from app_version import VERSION
from release_status import ReleaseChecker


def _compute_graph_etag(payload: dict) -> str:
    """Hash semantic graph content (excluding volatile timestamps and auth token)."""
    digest_input = {
        "nodes": payload.get("nodes") or [],
        "edges": payload.get("edges") or [],
        "projects": payload.get("projects") or [],
        "tools": payload.get("tools") or [],
        "warnings": payload.get("warnings") or [],
        "data_stale": bool(payload.get("data_stale", False)),
        "can_edit": bool((payload.get("capabilities") or {}).get("can_edit", False)),
    }
    raw = json.dumps(digest_input, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


class WorkspaceServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    max_sse_clients = 16

    def __init__(
        self,
        address,
        collector,
        report_path: Path,
        refresh_seconds=5,
        refresh_usage=None,
        sync_cloud=None,
        subscriptions_provider=None,
    ):
        self.graph_lock = threading.Lock()
        self.graph_cond = threading.Condition(self.graph_lock)
        self.stop_event = threading.Event()
        super().__init__(address, WorkspaceHandler)
        self.collector = collector
        self.report_path = report_path
        self.refresh_seconds = refresh_seconds
        self.edit_token = secrets.token_urlsafe(32)
        self.cached_graph = None
        self.cached_payload = None
        self.cached_payload_bytes = b""
        self.cached_etag = ""
        self.graph_revision = 0
        self.cached_active_count = 0
        self.cached_at = 0.0
        self.sse_clients = 0
        self.refresh_usage = refresh_usage
        self.usage_lock = threading.Lock()
        self.usage_job = {"status": "idle", "revision": 0}
        self.sync_cloud = sync_cloud
        self.sync_lock = threading.Lock()
        self.sync_job = {"status": "idle", "revision": 0}
        self.subscriptions_provider = subscriptions_provider
        self.release_checker = ReleaseChecker()

    def shutdown(self):
        stop = getattr(self, "stop_event", None)
        if stop is not None:
            stop.set()
        cond = getattr(self, "graph_cond", None)
        if cond is not None:
            with cond:
                cond.notify_all()
        super().shutdown()

    def server_close(self):
        stop = getattr(self, "stop_event", None)
        if stop is not None:
            stop.set()
        cond = getattr(self, "graph_cond", None)
        if cond is not None:
            with cond:
                cond.notify_all()
        super().server_close()

    def usage_status(self):
        with self.usage_lock:
            return {**self.usage_job, "available": self.refresh_usage is not None,
                    "edit_token": self.edit_token}

    def cloud_sync_status(self):
        with self.sync_lock:
            return {**self.sync_job, "available": self.sync_cloud is not None,
                    "edit_token": self.edit_token}

    def start_cloud_sync(self):
        with self.sync_lock:
            if self.sync_cloud is None:
                raise ValueError("当前服务未启用云端同步，请在 config.json 配置 cloud_sync 后重启工作台")
            if self.sync_job["status"] == "running":
                return dict(self.sync_job)
            self.sync_job = {"status": "running", "revision": self.sync_job["revision"] + 1,
                             "started_at": time.time()}
            job = dict(self.sync_job)

        def run_sync():
            try:
                detail = self.sync_cloud()
            except Exception as exc:
                result = {"status": "failed", "error": str(exc)[:240]}
            else:
                result = {"status": "succeeded", "result": detail if isinstance(detail, dict) else {}}
            with self.sync_lock:
                self.sync_job.update(result, finished_at=time.time())

        threading.Thread(target=run_sync, name="office-cloud-sync", daemon=True).start()
        return job

    def start_usage_refresh(self):
        with self.usage_lock:
            if self.refresh_usage is None:
                raise ValueError("当前服务不支持更新用量，请重新启动工作台")
            if self.usage_job["status"] == "running":
                return dict(self.usage_job)
            self.usage_job = {"status": "running", "revision": self.usage_job["revision"] + 1,
                              "started_at": time.time()}
            job = dict(self.usage_job)
        def update():
            try:
                self.refresh_usage()
            except Exception as exc:
                result = {"status": "failed", "error": str(exc)[:240]}
            else:
                result = {"status": "succeeded"}
            with self.usage_lock:
                self.usage_job.update(result, finished_at=time.time())
        threading.Thread(target=update, name="office-usage-refresh", daemon=True).start()
        return job

    @property
    def hosts(self):
        port = self.server_address[1]
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def graph_envelope(self, force=False, min_interval: float | None = None):
        """Return (payload, payload_bytes, etag, revision, active_count)."""
        ttl = self.refresh_seconds if min_interval is None else min_interval
        with self.graph_cond:
            if force or self.cached_graph is None or time.monotonic() - self.cached_at >= ttl:
                observed = self.collector.snapshot()
                if not observed["nodes"] and observed["warnings"] and self.cached_graph and self.cached_graph["nodes"]:
                    self.cached_graph = {
                        **self.cached_graph,
                        "warnings": observed["warnings"] + ["数据源暂不可读，保留上次观察"],
                        "data_stale": True,
                    }
                else:
                    self.cached_graph = observed
                self.cached_at = time.monotonic()
                active_count = sum(1 for n in self.cached_graph.get("nodes", ()) if n.get("status") in ACTIVE_STATES)
                recommended_poll = self.refresh_seconds if active_count > 0 else min(30, max(self.refresh_seconds * 3, 15))
                payload = {
                    **self.cached_graph,
                    "refresh_seconds": self.refresh_seconds,
                    "recommended_poll_seconds": recommended_poll,
                    "active_count": active_count,
                    "capabilities": {"can_edit": not self.cached_graph.get("data_stale", False)},
                    "edit_token": self.edit_token,
                }
                etag = _compute_graph_etag(payload)
                changed = etag != self.cached_etag or not self.cached_payload_bytes
                if changed:
                    self.graph_revision += 1
                    self.cached_etag = etag
                payload["revision"] = self.graph_revision
                self.cached_active_count = active_count
                self.cached_payload = payload
                if changed:
                    self.cached_payload_bytes = json.dumps(
                        payload, ensure_ascii=False, separators=(",", ":")
                    ).encode("utf-8")
                    self.graph_cond.notify_all()
            return (
                self.cached_payload,
                self.cached_payload_bytes,
                self.cached_etag,
                self.graph_revision,
                self.cached_active_count,
            )

    def graph(self, force=False):
        payload, _, _, _, _ = self.graph_envelope(force=force)
        return payload


class WorkspaceHandler(BaseHTTPRequestHandler):
    server: WorkspaceServer

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format, *args):
        # API polling and SSE are intentionally quiet; no request bodies or node titles are logged.
        if args and str(args[1] if len(args) > 1 else "") not in {"200", "204", "304"}:
            super().log_message(format, *args)

    def _send_security_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")

    def respond(self, status, body, content_type="application/json; charset=utf-8", extra_headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        if content_type is not None:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self._send_security_headers()
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if data:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def json_response(self, status, value, extra_headers=None):
        self.respond(status, json.dumps(value, ensure_ascii=False, separators=(",", ":")), extra_headers=extra_headers)

    def valid_host(self):
        return self.headers.get("Host", "").lower() in self.server.hosts

    def _etag_matches(self, header_value: str, etag: str) -> bool:
        if not header_value or not etag:
            return False
        for token in header_value.split(","):
            cleaned = token.strip()
            if cleaned.startswith("W/"):
                cleaned = cleaned[2:].strip()
            if cleaned.strip('"') == etag:
                return True
        return False

    def _handle_agents_stream(self, query_params):
        self.close_connection = True
        with self.server.graph_lock:
            if self.server.sse_clients >= self.server.max_sse_clients:
                self.json_response(429, {"error": "实时观察连接过多，请关闭多余标签页"})
                return
            self.server.sse_clients += 1
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self._send_security_headers()
            self.end_headers()

            client_etag = (
                self.headers.get("Last-Event-ID", "").strip()
                or (query_params.get("etag") or [""])[0].strip()
            ).strip('"')
            last_sent_etag = client_etag
            last_ping = 0.0
            first_tick = True

            while not self.server.stop_event.is_set():
                min_interval = (
                    0.0 if first_tick
                    else (min(float(self.server.refresh_seconds), 2.0) if self.server.cached_active_count > 0
                          else float(self.server.refresh_seconds))
                )
                first_tick = False
                payload, payload_bytes, etag, rev, active_count = self.server.graph_envelope(
                    force=False, min_interval=min_interval
                )
                now_mono = time.monotonic()
                if etag != last_sent_etag:
                    frame = (
                        f"event: snapshot\nid: {etag}\ndata: ".encode("utf-8")
                        + payload_bytes
                        + b"\n\n"
                    )
                    self.wfile.write(frame)
                    self.wfile.flush()
                    last_sent_etag = etag
                    last_ping = now_mono
                elif now_mono - last_ping >= 15.0 or last_ping == 0.0:
                    hb = json.dumps(
                        {
                            "observed_at": payload.get("observed_at"),
                            "revision": rev,
                            "active_count": active_count,
                            "recommended_poll_seconds": payload.get("recommended_poll_seconds", self.server.refresh_seconds),
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    self.wfile.write(f"event: heartbeat\nid: {etag}\ndata: {hb}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    last_ping = now_mono

                wait_s = min(float(self.server.refresh_seconds), 2.0) if active_count > 0 else float(self.server.refresh_seconds)
                with self.server.graph_cond:
                    if not self.server.stop_event.is_set() and self.server.cached_etag == last_sent_etag:
                        self.server.graph_cond.wait(timeout=wait_s)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with self.server.graph_lock:
                self.server.sse_clients = max(0, self.server.sse_clients - 1)

    def do_GET(self):
        if not self.valid_host():
            self.json_response(403, {"error": "仅允许本机工作台地址"})
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        try:
            if path in {"/", "/codex-usage-report.html"}:
                self.respond(200, self.server.report_path.read_bytes(), "text/html; charset=utf-8")
            elif path == "/api/agents":
                query = parse_qs(parsed.query)
                force = query.get("force") == ["1"]
                payload, payload_bytes, etag, rev, active_count = self.server.graph_envelope(force=force)
                headers = {
                    "ETag": f'"{etag}"',
                    "X-Graph-Revision": str(rev),
                    "X-Graph-Active-Count": str(active_count),
                    "X-Observed-At": str(payload.get("observed_at") or ""),
                    "X-Recommended-Poll-Seconds": str(payload.get("recommended_poll_seconds", self.server.refresh_seconds)),
                }
                if not force and self._etag_matches(self.headers.get("If-None-Match", ""), etag):
                    self.respond(304, b"", content_type=None, extra_headers=headers)
                else:
                    self.respond(200, payload_bytes, extra_headers=headers)
            elif path == "/api/agents/stream":
                self._handle_agents_stream(parse_qs(parsed.query))
            elif path == "/api/health":
                self.json_response(200, {"ok": True, "app": "codex-local-workbench", "version": VERSION, "workspace": str(self.server.report_path.parent), "mode": "local_records", "codex_read_only": True})
            elif path == "/api/usage-refresh":
                self.json_response(200, self.server.usage_status())
            elif path == "/api/cloud-sync":
                self.json_response(200, self.server.cloud_sync_status())
            elif path == "/api/subscriptions":
                if self.server.subscriptions_provider is None:
                    self.json_response(404, {"error": "当前服务未启用实时订阅查询"})
                else:
                    self.json_response(200, self.server.subscriptions_provider())
            elif path == "/api/release":
                refresh = parse_qs(parsed.query).get("refresh") == ["1"]
                self.json_response(200, self.server.release_checker.status(refresh=refresh))
            elif path == "/favicon.ico":
                self.respond(204, b"", "image/x-icon")
            else:
                self.json_response(404, {"error": "没有这个工作台入口"})
        except (OSError, ValueError) as exc:
            self.json_response(503, {"error": "本地数据暂不可读：" + str(exc)[:180]})

    def do_POST(self):
        # No API sends prompts, resumes threads, interrupts turns, or edits Codex DBs.
        origin = self.headers.get("Origin", "")
        if not self.valid_host() or origin not in {"http://" + h for h in self.server.hosts}:
            self.json_response(403, {"error": "业务编排只允许在本机工作台内修改"})
            return
        if self.headers.get("X-Workspace-Token") != self.server.edit_token:
            self.json_response(403, {"error": "请重新连接工作台后再保存"})
            return
        path = urlsplit(self.path).path
        if path not in {"/api/hierarchy", "/api/usage-refresh", "/api/cloud-sync"}:
            self.json_response(404, {"error": "没有这个操作"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > 8192 or self.headers.get_content_type() != "application/json":
                self.json_response(400, {"error": "请求必须是小于 8 KiB 的 JSON"})
                return
            data = json.loads(self.rfile.read(size))
            if path == "/api/usage-refresh":
                if data != {}:
                    raise ValueError("更新用量不接受额外参数")
                self.json_response(202, self.server.start_usage_refresh())
                return
            if path == "/api/cloud-sync":
                if data != {}:
                    raise ValueError("云端同步不接受额外参数")
                self.json_response(202, self.server.start_cloud_sync())
                return
            if not isinstance(data, dict) or not isinstance(data.get("child_id"), str):
                raise ValueError("缺少会话标识")
            parent = data.get("parent_id")
            if parent is not None and not isinstance(parent, str):
                raise ValueError("业务上级标识格式不正确")
            automatic = data.get("mode") == "automatic"
            if data.get("mode") not in {"manual", "automatic"}:
                raise ValueError("编排方式不正确")
            graph = self.server.graph()
            if graph.get("data_stale"):
                self.json_response(503, {"error": "数据源暂不可读，待状态恢复后再修改业务编排"})
                return
            parents = {n["id"]: n.get("business_parent_id") for n in graph["nodes"]}
            if automatic:
                sessions = {n["id"] for n in graph["nodes"] if n["kind"] == "session"}
                parent = next((e["source"] for e in graph["edges"] if e["kind"] == "created" and e["target"] == data["child_id"] and e["provenance"] == "create_thread" and e["source"] in sessions), None)
            # Validate reset-to-automatic against other manual links, too.
            self.server.collector.hierarchy.save(data["child_id"], parent, automatic, graph["nodes"], parents)
            self.json_response(200, self.server.graph(force=True))
        except (ValueError, UnicodeError) as exc:
            self.json_response(400, {"error": str(exc)[:180]})
        except (OSError, sqlite3.Error) as exc:
            self.json_response(503, {"error": "编排设置未能保存：" + str(exc)[:180]})


def serve(
    codex_home,
    resolver,
    hierarchy_path,
    report_path,
    port=8766,
    refresh_seconds=5,
    open_browser=False,
    refresh_usage=None,
    sources=None,
    sync_cloud=None,
    subscriptions_provider=None,
):
    if not 1 <= port <= 65535 or not 2 <= refresh_seconds <= 60:
        raise ValueError("端口应为 1–65535，刷新间隔应为 2–60 秒")
    if not report_path.is_file():
        raise ValueError("请先生成统计看板：python3 codex_usage.py dashboard --days 30")
    collector = AgentGraphCollector(codex_home, resolver, hierarchy_path, include_task_excerpt=True, sources=sources)
    url = f"http://127.0.0.1:{port}/codex-usage-report.html#page=agents"
    try:
        server = WorkspaceServer(
            ("127.0.0.1", port),
            collector,
            report_path,
            refresh_seconds,
            refresh_usage,
            sync_cloud=sync_cloud,
            subscriptions_provider=subscriptions_provider,
        )
    except OSError:
        # Reopening this same workbench is harmless; never stop another listener.
        try:
            with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as response:
                health = json.load(response)
            if health.get("app") != "codex-local-workbench" or health.get("workspace") != str(report_path.parent):
                raise ValueError("该端口不是当前工作台")
        except (OSError, ValueError):
            raise OSError(f"端口 {port} 已被占用，请选择其他 --port 或关闭原启动窗口")
        print(f"Workbench already running: {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        return 0
    print(f"Agent Office: {url}\nAgent observation uses change-driven stream & indexed cache (base {refresh_seconds}s); local agent sources are read-only.\nPress Ctrl+C to stop.", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
