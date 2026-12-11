import datetime as dt
import time
import unittest

from router import usage_store


PRICE_TABLE = {
    "default": {"cache_hit": 1.0, "cache_miss": 2.0, "output": 3.0},
    "deepseek-v4-flash": {"cache_hit": 0.05, "cache_miss": 1.5, "output": 4.5},
}


class EstimateCostTest(unittest.TestCase):

    def setUp(self):
        self.store = usage_store.UsageStore(
            db_path=":memory:", price_table=PRICE_TABLE)

    def tearDown(self):
        self.store.close()

    def test_estimate_cost_mixes_cached_and_missed_input(self):
        cost = self.store.estimate_cost(
            "deepseek-v4-flash", 1_000_000, 200_000, 800_000)
        expected = 0.05 * 0.8 + 1.5 * 0.2 + 4.5 * 0.2
        self.assertAlmostEqual(cost, expected)

    def test_estimate_cost_uses_default_prices_for_unknown_model(self):
        cost = self.store.estimate_cost("unknown-model", 1_000_000, 0, 0)
        self.assertAlmostEqual(cost, 2.0)

    def test_record_request_updates_daily_and_conversation(self):
        cost = self.store.record_request(
            "sk1", "conv-1", "deepseek-v4-flash", 1_000_000, 200_000, 800_000)
        self.assertAlmostEqual(cost, 1.24)
        self.assertAlmostEqual(self.store.today_cost("sk1"), 1.24)
        self.assertGreater(self.store.month_cost("sk1"), 0.0)
        convs = self.store.conversations()
        self.assertEqual(len(convs), 1)
        self.assertEqual(convs[0]["sk_id"], "sk1")
        self.assertAlmostEqual(convs[0]["cost"], 1.24)
        self.assertEqual(convs[0]["requests"], 1)

    def test_conversation_cost_accumulates_across_requests(self):
        self.store.record_request(
            "sk1", "conv-1", "deepseek-v4-flash", 1_000_000, 200_000, 800_000)
        self.store.record_request(
            "sk1", "conv-1", "deepseek-v4-flash", 500_000, 100_000, 400_000)
        convs = self.store.conversations()
        self.assertEqual(convs[0]["requests"], 2)
        self.assertGreater(convs[0]["cost"], 1.24)

    def test_daily_usage_separates_sk(self):
        self.store.record_request("sk1", "c1", "default", 1_000_000, 0, 0)
        self.store.record_request("sk2", "c2", "default", 2_000_000, 0, 0)
        self.assertAlmostEqual(self.store.today_cost("sk1"), 2.0)
        self.assertAlmostEqual(self.store.today_cost("sk2"), 4.0)

    def test_add_event_and_events(self):
        self.store.add_event("server_error", "余额不足", sk_id="sk1")
        events = self.store.events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["kind"], "server_error")
        self.assertEqual(events[0]["sk_id"], "sk1")

    def test_peak_and_off_peak_prices_by_time(self):
        table = {
            "default": {"cache_hit": 1.0, "cache_miss": 2.0, "output": 3.0},
            "_peak": {
                "default": {"cache_hit": 2.0, "cache_miss": 4.0, "output": 6.0},
            },
            "_peak_windows": ["09:00-12:00"],
            "_peak_weekdays": [0, 1, 2, 3, 4],
        }
        store = usage_store.UsageStore(db_path=":memory:", price_table=table)
        peak_time = dt.datetime(2026, 8, 24, 10, 0)
        off_peak_time = dt.datetime(2026, 8, 24, 20, 0)
        weekend_time = dt.datetime(2026, 8, 30, 10, 0)
        self.assertAlmostEqual(
            store.estimate_cost("default", 1_000_000, 0, 0, at_time=peak_time),
            4.0)
        self.assertAlmostEqual(
            store.estimate_cost(
                "default", 1_000_000, 0, 0, at_time=off_peak_time),
            2.0)
        self.assertAlmostEqual(
            store.estimate_cost(
                "default", 1_000_000, 0, 0, at_time=weekend_time),
            2.0)
        store.close()

    def test_record_request_stores_conversation_title(self):
        self.store.record_request(
            "sk1", "conv-1", "deepseek-v4-flash",
            1_000_000, 200_000, 800_000, title="帮我重构 SDK 的几何处理")
        convs = self.store.conversations()
        self.assertEqual(convs[0]["title"], "帮我重构 SDK 的几何处理")

    def test_change_callback_runs_after_record_request(self):
        events = []
        self.store.set_change_callback(lambda: events.append("changed"))
        self.store.record_request(
            "sk1", "conv-change", "default", 10, 20, 0)
        self.assertEqual(events, ["changed"])

    def test_daily_cost_series_returns_seven_days_with_zeros(self):
        self.store.record_request("sk1", "conv-1", "default", 1_000_000, 0, 0)
        series = self.store.daily_cost_series("sk1", days=7)
        self.assertEqual(len(series), 7)
        self.assertEqual(series[-1]["day"][:2], dt.date.today().isoformat()[5:7])
        self.assertGreater(series[-1]["cost"], 0.0)
        self.assertEqual(sum(1 for item in series[:-1] if item["cost"] == 0), 6)

    def test_daily_stats_returns_today_tokens_and_requests(self):
        self.store.record_request("sk1", "conv-1", "default", 1_000_000, 200_000, 0)
        self.store.record_request("sk1", "conv-2", "default", 500_000, 100_000, 0)
        stats = self.store.daily_stats("sk1")
        self.assertEqual(stats["requests"], 2)
        self.assertEqual(stats["tokens"], 1_800_000)
        self.assertGreater(stats["cost"], 0.0)

    def test_model_breakdown_today_and_month(self):
        self.store.record_request(
            "sk1", "conv-1", "deepseek-v4-flash", 1_000_000, 200_000, 800_000)
        self.store.record_request(
            "sk1", "conv-2", "deepseek-v4-pro", 500_000, 100_000, 200_000)
        today = self.store.model_breakdown("sk1", month=False)
        self.assertEqual(len(today), 2)
        flash = next(item for item in today
                     if item["model"] == "deepseek-v4-flash")
        self.assertEqual(flash["input_tokens"], 1_000_000)
        self.assertEqual(flash["cached_tokens"], 800_000)
        self.assertEqual(flash["output_tokens"], 200_000)
        self.assertGreater(flash["cost"], 0.0)
        month = self.store.model_breakdown("sk1", month=True)
        self.assertEqual(len(month), 2)

    def test_conversations_by_sk_filters(self):
        self.store.record_request(
            "sk1", "conv-1", "default", 1_000_000, 0, 0, title="对话A")
        self.store.record_request(
            "sk2", "conv-2", "default", 1_000_000, 0, 0, title="对话B")
        convs = self.store.conversations_by_sk("sk1")
        self.assertEqual(len(convs), 1)
        self.assertEqual(convs[0]["title"], "对话A")

    def test_daily_token_series(self):
        self.store.record_request("sk1", "conv-1", "default", 1_000_000, 200_000, 0)
        series = self.store.daily_token_series("sk1", days=7)
        self.assertEqual(len(series), 7)
        self.assertEqual(series[-1]["tokens"], 1_200_000)


class ConversationLifecycleTest(unittest.TestCase):

    def setUp(self):
        self.store = usage_store.UsageStore(
            db_path=":memory:", price_table=PRICE_TABLE)

    def tearDown(self):
        self.store.close()

    def test_touch_conversation_refreshes_last_seen_only(self):
        self.store.record_request(
            "sk1", "conv-1", "default", 1_000_000, 0, 0, title="旧对话")
        before = self.store.conversations()[0]["last_seen"]
        time.sleep(1.1)
        self.assertTrue(self.store.touch_conversation("conv-1"))
        after = self.store.conversations()[0]["last_seen"]
        self.assertGreater(after, before)
        conv = self.store.conversations()[0]
        self.assertEqual(conv["requests"], 1)
        self.assertEqual(conv["cost"], 2.0)

    def test_touch_does_not_create_row_for_unknown_conversation(self):
        self.assertFalse(self.store.touch_conversation("conv-missing"))
        self.assertEqual(self.store.conversations(), [])

    def test_touch_moves_existing_conversation_to_top(self):
        self.store.record_request(
            "sk1", "conv-old", "default", 100_000, 0, 0, title="先发")
        time.sleep(1.1)
        self.store.record_request(
            "sk1", "conv-new", "default", 100_000, 0, 0, title="后发")
        self.assertEqual(
            self.store.conversations()[0]["fingerprint"], "conv-new")
        time.sleep(1.1)
        self.store.touch_conversation("conv-old")
        self.assertEqual(
            self.store.conversations()[0]["fingerprint"], "conv-old")

    def test_clear_conversations_keeps_usage_aggregates(self):
        self.store.record_request(
            "sk1", "conv-1", "default", 1_000_000, 0, 0, title="对话A")
        self.store.add_event("server_error", "余额不足", sk_id="sk1")
        cleared = self.store.clear_conversations()
        self.assertEqual(cleared, 1)
        self.assertEqual(self.store.conversations(), [])
        self.assertGreater(self.store.today_cost("sk1"), 0.0)
        self.assertEqual(len(self.store.events(limit=10)), 1)


if __name__ == "__main__":
    unittest.main()
