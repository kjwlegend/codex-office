"""Unit tests for subscription quota extraction, reset detection, calibration, and token estimation."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import codex_usage
import subscription_quota


class SubscriptionQuotaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_path = self.root / "usage.sqlite3"
        self.conn = codex_usage.connect_db(self.db_path)
        self.addCleanup(self.conn.close)
        self.pricing = codex_usage.load_json(codex_usage.DEFAULT_PRICING)
        self.price_book = codex_usage.PriceBook(self.pricing)
        self.tz = ZoneInfo("Asia/Shanghai")

    def test_codex_rate_limits_extraction_calibration_and_remaining_tokens(self):
        # Build a synthetic Codex rollout JSONL with dual windows (5h + 7d), plan_type, and credits.
        now = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
        reset_7d_prev = int((now - timedelta(days=2)).timestamp())
        reset_7d_curr = int((now + timedelta(days=5)).timestamp())
        reset_5h_curr = int((now + timedelta(hours=3)).timestamp())

        codex_home = self.root / ".codex"
        session_file = codex_home / "sessions" / "2026" / "11" / "rollout-2026-11-28T00-00-00-demo.jsonl"
        session_file.parent.mkdir(parents=True, exist_ok=True)

        lines = [
            {
                "timestamp": (now - timedelta(days=4)).isoformat(),
                "type": "session_meta",
                "payload": {"id": "sess-1", "cwd": "/tmp/proj", "originator": "codex_cli_rs", "source": "cli", "cli_version": "0.118.0", "model_provider": "openai"},
            },
            {
                "timestamp": (now - timedelta(days=4)).isoformat(),
                "type": "turn_context",
                "payload": {"cwd": "/tmp/proj", "model": "gpt-5.4", "effort": "high"},
            },
            # Previous 7d cycle usage (~$25 equiv cost -> 50% used => implies ~$50 capacity)
            {
                "timestamp": (now - timedelta(days=3)).isoformat(),
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 4_000_000,
                            "cached_input_tokens": 0,
                            "output_tokens": 1_000_000,
                            "reasoning_output_tokens": 0,
                            "total_tokens": 5_000_000,
                        }
                    },
                    "rate_limits": {
                        "limit_id": "codex",
                        "plan_type": "pro",
                        "primary": {"used_percent": 50.0, "window_minutes": 10080, "resets_at": reset_7d_prev},
                        "secondary": None,
                        "credits": {"has_credits": True, "unlimited": False, "balance": "1234.50"},
                    },
                },
            },
            # Current 7d cycle + 5h cycle usage
            {
                "timestamp": (now - timedelta(hours=1)).isoformat(),
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 6_000_000,
                            "cached_input_tokens": 0,
                            "output_tokens": 1_500_000,
                            "reasoning_output_tokens": 0,
                            "total_tokens": 7_500_000,
                        }
                    },
                    "rate_limits": {
                        "limit_id": "codex",
                        "plan_type": "pro",
                        "primary": {"used_percent": 25.0, "window_minutes": 10080, "resets_at": reset_7d_curr},
                        "secondary": {"used_percent": 40.0, "window_minutes": 300, "resets_at": reset_5h_curr},
                        "credits": {"has_credits": True, "unlimited": False, "balance": "1200.00"},
                    },
                },
            },
        ]
        session_file.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")

        codex_usage.scan_usage(self.conn, codex_home, self.tz, quiet=True, device_id="mac-test")

        report = subscription_quota.build_subscriptions_report(
            self.conn,
            config={"timezone": "Asia/Shanghai"},
            price_book=self.price_book,
            tz=self.tz,
            local_device={"device_id": "mac-test", "device_name": "Mac Test"},
            now_utc=now,
        )
        self.assertEqual(report["monitored_count"], 1)
        card = report["items"][0]
        self.assertEqual(card["plan"], "Pro")
        self.assertEqual(len(card["windows"]), 2)
        self.assertEqual(card["credits"]["balance"], 1200.0)

        w7 = next(w for w in card["windows"] if w["window_minutes"] == 10080)
        w5 = next(w for w in card["windows"] if w["window_minutes"] == 300)
        self.assertAlmostEqual(w7["remaining_percent"], 75.0)
        self.assertAlmostEqual(w5["remaining_percent"], 60.0)
        self.assertGreater(w7["estimated_remaining_tokens"], 0)
        self.assertEqual(w7["calibration_confidence"], "high")
        self.assertGreaterEqual(w7["calibration_samples"], 2)
        self.assertTrue(len(w7["model_estimates"]) >= 1)

    def test_elapsed_reset_window_is_marked_reset_ready(self):
        now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
        past_reset = int((now - timedelta(minutes=30)).timestamp())
        snap = {
            "device_id": "mac-test",
            "provider": "openai",
            "subscription_id": "codex",
            "limit_id": "codex",
            "limit_name": "",
            "plan_type": "pro",
            "captured_at": (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z"),
            "windows": [
                {
                    "slot": "primary",
                    "window_minutes": 10080,
                    "used_percent": 100.0,
                    "resets_at": datetime.fromtimestamp(past_reset, tz=timezone.utc).isoformat().replace("+00:00", "Z"),
                    "resets_at_epoch": past_reset,
                }
            ],
            "credits": {},
            "source": "codex_log",
        }
        subscription_quota.save_quota_snapshot(self.conn, snap)
        self.conn.commit()

        report = subscription_quota.build_subscriptions_report(
            self.conn,
            config={"timezone": "Asia/Shanghai"},
            price_book=self.price_book,
            tz=self.tz,
            local_device={"device_id": "mac-test", "device_name": "Mac Test"},
            now_utc=now,
        )
        w = report["items"][0]["windows"][0]
        self.assertTrue(w["reset_elapsed"])
        self.assertEqual(w["used_percent"], 0.0)
        self.assertEqual(w["remaining_percent"], 100.0)
        self.assertEqual(w["pace"]["level"], "reset_ready")

    def test_configured_claude_preset_and_monthly_budget(self):
        now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
        self.conn.execute(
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
                "/tmp/claude/s.jsonl",
                1,
                (now - timedelta(hours=1)).isoformat(),
                "2026-11-28",
                19,
                5,
                "/tmp/proj",
                "claude-sonnet-4-5",
                "c-1",
                "claude_code",
                "cli",
                "1.0",
                "unknown",
                "main",
                "",
                "anthropic",
                "claude_code",
                500_000,
                200_000,
                0,
                100_000,
                0,
                600_000,
                200000,
            ),
        )
        self.conn.commit()

        report = subscription_quota.build_subscriptions_report(
            self.conn,
            config={
                "timezone": "Asia/Shanghai",
                "subscriptions": [
                    {"preset": "claude_max_5x"},
                    {"name": "Anthropic API", "tool": "claude_code", "monthly_budget_usd": 100.0, "monthly_reset_day": 1},
                ],
            },
            price_book=self.price_book,
            tz=self.tz,
            local_device={"device_id": "mac-test", "device_name": "Mac Test"},
            now_utc=now,
        )
        self.assertEqual(report["monitored_count"], 2)
        claude_card = next(c for c in report["items"] if c["plan"] == "Max 5x")
        self.assertEqual(len(claude_card["windows"]), 2)
        self.assertGreater(claude_card["bottleneck"]["estimated_remaining_tokens"], 0)
        api_card = next(c for c in report["items"] if c["name"] == "Anthropic API")
        self.assertEqual(api_card["windows"][0]["label"], "月度预算")
        self.assertGreater(api_card["windows"][0]["remaining_percent"], 90.0)

    def test_antigravity_cli_usage_parsing_calibration_and_unstarted_pool(self):
        now = datetime(2026, 11, 28, 12, 45, 0, tzinfo=timezone.utc)
        # Seed Antigravity Gemini usage inside the current 5h and 7d windows.
        self.conn.execute(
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
                "/tmp/agy/t.jsonl",
                1,
                (now - timedelta(hours=1)).isoformat(),
                "2026-11-28",
                19,
                5,
                "/tmp/proj",
                "gemini-4-neon-medium",
                "agy:1",
                "antigravity",
                "ide",
                "antigravity",
                "high",
                "main",
                "",
                "google",
                "antigravity",
                9_000_000,
                8_000_000,
                0,
                200_000,
                0,
                9_200_000,
                None,
            ),
        )
        self.conn.commit()

        usage_payload = {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {
                                    "id": "gemini-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 0.92688,
                                    "reset_time": "2026-12-03T07:17:35Z",
                                },
                                {
                                    "id": "gemini-5h",
                                    "window": "5h",
                                    "remaining_fraction": 0.94006,
                                    "reset_time": "2026-11-28T14:56:18Z",
                                },
                            ],
                        },
                        {
                            "name": "Claude and GPT models",
                            "buckets": [
                                {
                                    "id": "3p-weekly",
                                    "window": "weekly",
                                    "remaining_fraction": 1.0,
                                    "reset_time": "1970-01-01T00:00:00Z",
                                },
                                {
                                    "id": "3p-5h",
                                    "window": "5h",
                                    "remaining_fraction": 1.0,
                                    "reset_time": "1970-01-01T00:00:00Z",
                                },
                            ],
                        },
                    ]
                },
            },
        }
        credits_payload = {"status": "SUCCESS", "command": {"name": "credits", "data": {"remaining_credits": 42}}}
        snaps = subscription_quota.parse_antigravity_usage_payload(
            usage_payload, device_id="mac-test", credits_payload=credits_payload, captured_at=now
        )
        self.assertEqual(len(snaps), 2)
        for s in snaps:
            subscription_quota.save_quota_snapshot(self.conn, s)
        self.conn.commit()

        # Verify cooldown skips re-probing within 5 minutes.
        cooldown_res = subscription_quota.collect_antigravity_cli_quotas(
            self.conn, "mac-test", config={"antigravity_cli_path": "/bin/sh"}, min_interval_seconds=300, now_utc=now + timedelta(seconds=60)
        )
        self.assertTrue(cooldown_res.get("skipped"))
        self.assertEqual(cooldown_res.get("reason"), "cooldown")

        report = subscription_quota.build_subscriptions_report(
            self.conn,
            config={"timezone": "Asia/Shanghai", "subscriptions": [{"tool": "antigravity", "plan": "Google AI Ultra"}]},
            price_book=self.price_book,
            tz=self.tz,
            local_device={"device_id": "mac-test", "device_name": "Mac Test"},
            now_utc=now,
        )
        self.assertEqual(report["monitored_count"], 2)
        gemini_card = next(c for c in report["items"] if c["id"] == "antigravity:gemini-models")
        self.assertEqual(gemini_card["plan"], "Google AI Ultra")
        self.assertEqual(gemini_card["source"], "auto_cli")
        self.assertEqual(gemini_card["credits"]["balance"], 42.0)
        self.assertEqual(gemini_card["windows"][0]["window_minutes"], 300)
        self.assertAlmostEqual(gemini_card["windows"][0]["remaining_percent"], 94.01, places=1)
        self.assertAlmostEqual(gemini_card["windows"][1]["remaining_percent"], 92.69, places=1)
        self.assertGreater(gemini_card["windows"][0]["estimated_remaining_tokens"], 0)

        third_party_card = next(c for c in report["items"] if c["id"] == "antigravity:claude-and-gpt-models")
        self.assertTrue(third_party_card["windows"][0]["unstarted"])
        self.assertFalse(third_party_card["windows"][0]["reset_elapsed"])
        self.assertEqual(third_party_card["windows"][0]["resets_at"], "")


if __name__ == "__main__":
    unittest.main()
