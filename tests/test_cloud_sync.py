"""Unit tests for S3/R2/Aliyun OSS SigV4 cloud sync and lossless hourly rollup merging."""

from __future__ import annotations

import gzip
import hashlib
import json
import tempfile
import threading
import unittest
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import cloud_sync
import codex_usage


class _MockS3State:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.requests: list[tuple[str, str, dict[str, str]]] = []


class _MockS3Handler(BaseHTTPRequestHandler):
    state: _MockS3State

    def log_message(self, format, *args):
        pass

    def do_PUT(self):
        parsed = urlsplit(self.path)
        size = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(size)
        self.state.requests.append(("PUT", parsed.path, {k.lower(): v for k, v in self.headers.items()}))
        self.state.objects[parsed.path] = body
        etag = hashlib.md5(body).hexdigest()
        self.send_response(200)
        self.send_header("ETag", f'"{etag}"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query)
        self.state.requests.append(("GET", parsed.path, {k.lower(): v for k, v in self.headers.items()}))
        if query.get("list-type") == ["2"]:
            prefix = (query.get("prefix") or [""])[0]
            bucket_prefix = parsed.path.rstrip("/") + "/"
            items = []
            for path, payload in sorted(self.state.objects.items()):
                if not path.startswith(bucket_prefix):
                    continue
                key = path[len(bucket_prefix):]
                if not key.startswith(prefix):
                    continue
                etag = hashlib.md5(payload).hexdigest()
                items.append(
                    f"<Contents><Key>{key}</Key><ETag>\"{etag}\"</ETag>"
                    f"<Size>{len(payload)}</Size><LastModified>2026-11-28T10:00:00Z</LastModified></Contents>"
                )
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                f"<IsTruncated>false</IsTruncated>{''.join(items)}</ListBucketResult>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Content-Length", str(len(xml)))
            self.end_headers()
            self.wfile.write(xml)
            return

        if parsed.path not in self.state.objects:
            self.send_response(404)
            self.end_headers()
            return
        body = self.state.objects[parsed.path]
        etag = hashlib.md5(body).hexdigest()
        self.send_response(200)
        self.send_header("ETag", f'"{etag}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class CloudSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pricing = codex_usage.load_json(codex_usage.DEFAULT_PRICING)
        self.price_book = codex_usage.PriceBook(self.pricing)

    def _start_mock_s3(self):
        state = _MockS3State()

        class Handler(_MockS3Handler):
            pass

        Handler.state = state
        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server, state

    def test_r2_and_oss_config_presets_and_sigv4_signing(self):
        r2_cfg = cloud_sync.parse_s3_config(
            {
                "cloud_sync": {
                    "enabled": True,
                    "provider": "r2",
                    "account_id": "acct123",
                    "bucket": "usage-bucket",
                    "access_key_id": "AKIA_R2",
                    "secret_access_key": "SECRET_R2",
                }
            }
        )
        self.assertEqual(r2_cfg.endpoint, "https://acct123.r2.cloudflarestorage.com")
        self.assertEqual(r2_cfg.region, "auto")
        self.assertEqual(r2_cfg.addressing_style, "path")
        r2_client = cloud_sync.S3Client(r2_cfg)
        url, headers = r2_client.sign_headers(
            "PUT",
            "codex-office/devices/mac-1.json.gz",
            payload=b"hello",
            now=datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(url, "https://acct123.r2.cloudflarestorage.com/usage-bucket/codex-office/devices/mac-1.json.gz")
        self.assertIn("Credential=AKIA_R2/20261128/auto/s3/aws4_request", headers["Authorization"])

        oss_cfg = cloud_sync.parse_s3_config(
            {
                "cloud_sync": {
                    "enabled": True,
                    "provider": "oss",
                    "region": "cn-hangzhou",
                    "bucket": "my-oss-bucket",
                    "access_key_id": "AKIA_OSS",
                    "secret_access_key": "SECRET_OSS",
                }
            }
        )
        self.assertEqual(oss_cfg.endpoint, "https://oss-cn-hangzhou.aliyuncs.com")
        self.assertEqual(oss_cfg.signing_region, "oss-cn-hangzhou")
        self.assertEqual(oss_cfg.addressing_style, "virtual")
        oss_client = cloud_sync.S3Client(oss_cfg)
        oss_url, oss_headers = oss_client.sign_headers(
            "GET",
            "codex-office/devices/mac-1.json.gz",
            now=datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(oss_url, "https://my-oss-bucket.oss-cn-hangzhou.aliyuncs.com/codex-office/devices/mac-1.json.gz")
        self.assertEqual(oss_headers["Host"], "my-oss-bucket.oss-cn-hangzhou.aliyuncs.com")
        self.assertIn("Credential=AKIA_OSS/20261128/oss-cn-hangzhou/s3/aws4_request", oss_headers["Authorization"])
        # Public summary never exposes secrets.
        summary = oss_cfg.public_summary()
        self.assertNotIn("SECRET_OSS", json.dumps(summary))
        self.assertTrue(summary["has_credentials"])

    def test_two_device_sync_and_lossless_long_context_pricing_merge(self):
        server, state = self._start_mock_s3()
        endpoint = f"http://127.0.0.1:{server.server_port}"
        tz = ZoneInfo("Asia/Shanghai")

        def make_device_env(name: str, events: list[tuple[str, str, int, int, int]]):
            db_path = self.root / name / "usage.sqlite3"
            conn = codex_usage.connect_db(db_path)
            self.addCleanup(conn.close)
            for idx, (ts, model, in_tok, cached_tok, out_tok) in enumerate(events, 1):
                conn.execute(
                    """
                    INSERT INTO usage_events (
                        file_path, line_no, timestamp, day, local_hour, weekday, cwd, model,
                        session_id, originator, source_surface, cli_version,
                        reasoning_effort, agent_type, agent_nickname, model_provider, agent_tool,
                        input_tokens, cached_input_tokens, cache_write_input_tokens,
                        output_tokens, reasoning_output_tokens, total_tokens, context_window
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"/tmp/{name}/rollout.jsonl",
                        idx,
                        ts,
                        "2026-11-28",
                        10,
                        5,
                        f"/Users/{name}/work/alpha-app",
                        model,
                        f"sess-{name}-1",
                        "codex_cli_rs",
                        "cli",
                        "0.118.0",
                        "high",
                        "main",
                        "",
                        "openai",
                        "codex",
                        in_tok,
                        cached_tok,
                        0,
                        out_tok,
                        0,
                        in_tok + out_tok,
                        272000,
                    ),
                )
            conn.commit()
            cfg = {
                "timezone": "Asia/Shanghai",
                "project_mode": "git",
                "project_aliases": {},
                "device_id": name,
                "device_name": name.upper(),
                "cloud_sync": {
                    "enabled": True,
                    "provider": "s3",
                    "endpoint": endpoint,
                    "addressing_style": "path",
                    "bucket": "sync-test",
                    "prefix": "codex-office",
                    "region": "auto",
                    "access_key_id": "test-ak",
                    "secret_access_key": "test-sk",
                },
            }
            return conn, db_path, cfg

        # Device A has a short-context call AND a long-context call (> 272k input) in the same hour.
        conn_a, db_a, cfg_a = make_device_env(
            "macbook",
            [
                ("2026-11-28T02:10:00Z", "gpt-5.4", 100_000, 60_000, 5_000),
                ("2026-11-28T02:20:00Z", "gpt-5.4", 350_000, 200_000, 10_000),
            ],
        )
        # Device B has one short-context call on the same normalized project "alpha-app".
        conn_b, db_b, cfg_b = make_device_env(
            "studio",
            [
                ("2026-11-28T02:30:00Z", "gpt-5.4", 80_000, 40_000, 4_000),
            ],
        )

        # Device A pushes snapshot.
        res_a = cloud_sync.sync_with_cloud(
            conn_a, cfg_a, db_a, codex_usage.ProjectResolver(cfg_a), long_threshold=self.price_book.long_threshold
        )
        self.assertTrue(res_a["ok"])
        self.assertEqual(res_a["pushed"]["buckets"], 2)  # short + long tiers kept separate!
        # Confirm uploaded blob is valid gzipped JSON.
        raw_blob = state.objects["/sync-test/codex-office/devices/macbook.json.gz"]
        decoded = json.loads(gzip.decompress(raw_blob).decode("utf-8"))
        self.assertEqual(len(decoded["hourly_buckets"]), 2)

        # Device B pushes & pulls Device A.
        res_b = cloud_sync.sync_with_cloud(
            conn_b, cfg_b, db_b, codex_usage.ProjectResolver(cfg_b), long_threshold=self.price_book.long_threshold
        )
        self.assertTrue(res_b["ok"])
        self.assertEqual(len(res_b["pulled"]["updated_devices"]), 1)

        # Query combined events on Device B and compare against direct ground-truth cost of all 3 raw events.
        dev_b = cloud_sync.resolve_device_identity(cfg_b, db_b)
        merged_events = codex_usage.query_events(
            conn_b, date(2026, 11, 28), date(2026, 11, 28), local_device=dev_b, include_remote=True
        )
        _, merged_total = codex_usage.aggregate_events(
            merged_events, codex_usage.ProjectResolver(cfg_b), self.price_book
        )

        raw_ground_truth = [
            {"model": "gpt-5.4", "input_tokens": 100_000, "cached_input_tokens": 60_000, "cache_write_input_tokens": 0, "output_tokens": 5_000, "total_tokens": 105_000},
            {"model": "gpt-5.4", "input_tokens": 350_000, "cached_input_tokens": 200_000, "cache_write_input_tokens": 0, "output_tokens": 10_000, "total_tokens": 360_000},
            {"model": "gpt-5.4", "input_tokens": 80_000, "cached_input_tokens": 40_000, "cache_write_input_tokens": 0, "output_tokens": 4_000, "total_tokens": 84_000},
        ]
        expected_cost = sum(self.price_book.cost(e)["cost"] for e in raw_ground_truth)
        self.assertEqual(merged_total["calls"], 3)
        self.assertEqual(merged_total["total_tokens"], 549_000)
        self.assertAlmostEqual(merged_total["estimated_cost_usd"], expected_cost, places=6)

        # Second sync on Device B should skip unchanged remote ETag.
        res_b2 = cloud_sync.sync_with_cloud(
            conn_b, cfg_b, db_b, codex_usage.ProjectResolver(cfg_b), long_threshold=self.price_book.long_threshold
        )
        self.assertEqual(res_b2["pulled"]["unchanged_devices"], 1)
        self.assertEqual(len(res_b2["pulled"]["updated_devices"]), 0)

        # Device summary reports 2 devices.
        dev_summary = cloud_sync.list_devices_summary(conn_b, cfg_b, db_b)
        self.assertEqual(dev_summary["device_count"], 2)


if __name__ == "__main__":
    unittest.main()
