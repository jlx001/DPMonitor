import unittest
from datetime import datetime, timedelta

from router import sk_pool, usage_store


PRICE_TABLE = {
    "default": {"cache_hit": 0.0, "cache_miss": 1.0, "output": 2.0},
}


def build_pool(weights, usage, **kwargs):
    configs = [
        sk_pool.SKConfig(
            id="sk{}".format(i + 1),
            name="SK{}".format(i + 1),
            weight=weight,
            **kwargs,
        )
        for i, weight in enumerate(weights)
    ]
    return sk_pool.SKPool(configs, usage)


class SelectSKTest(unittest.TestCase):

    def setUp(self):
        self.usage = usage_store.UsageStore(
            db_path=":memory:", price_table=PRICE_TABLE)

    def tearDown(self):
        self.usage.close()

    def test_weight_proportional_rotation_prefers_larger_share(self):
        pool = build_pool([1, 2], self.usage)
        picks = []
        for index in range(30):
            chosen = pool.select_sk()
            picks.append(chosen.cfg.id)
            self.usage.record_request(
                chosen.cfg.id, "conv-{}".format(index),
                "default", 1_000_000, 0, 0)
        self.assertGreater(picks.count("sk2"), picks.count("sk1"))

    def test_cap_filter_excludes_over_cap_sk(self):
        pool = build_pool([1, 2], self.usage)
        pool.get("sk2").cfg.daily_cost_cap = 0.5
        self.usage.record_request("sk2", "c1", "default", 1_000_000, 0, 0)
        self.assertEqual(pool.select_sk().cfg.id, "sk1")

    def test_time_window_filter_excludes_outside_window(self):
        pool = build_pool([1, 1], self.usage)
        future_start = datetime.now() + timedelta(minutes=2)
        future_end = future_start + timedelta(minutes=1)
        window = "{}:{}".format(
            future_start.strftime("%H:%M"), future_end.strftime("%H:%M"))
        pool.get("sk2").cfg.time_windows = [window]
        self.assertEqual(pool.select_sk().cfg.id, "sk1")

    def test_empty_time_windows_means_all_day(self):
        pool = build_pool([1, 1], self.usage)
        pool.get("sk1").cfg.time_windows = []
        self.assertIn(pool.select_sk().cfg.id, ("sk1", "sk2"))

    def test_suspended_sk_is_excluded(self):
        pool = build_pool([1, 1], self.usage)
        pool.suspend("sk1", 3600)
        self.assertEqual(pool.select_sk().cfg.id, "sk2")

    def test_balance_excludes_empty_account(self):
        pool = build_pool([1, 1], self.usage)
        pool.set_balance("sk1", 0.0, is_available=False)
        self.assertEqual(pool.select_sk().cfg.id, "sk2")

    def test_all_unavailable_uses_default_sk(self):
        pool = build_pool([1, 1], self.usage)
        pool.get("sk2").cfg.is_default = True
        pool.suspend("sk1", 3600)
        pool.suspend("sk2", 3600)
        self.assertEqual(pool.select_sk().cfg.id, "sk2")

    def test_healthy_fallback_returns_other_sk(self):
        pool = build_pool([1, 1], self.usage)
        self.assertEqual(pool.healthy_fallback("sk1").cfg.id, "sk2")
        self.assertEqual(pool.healthy_fallback("sk2").cfg.id, "sk1")

    def test_healthy_fallback_returns_none_when_single_sk(self):
        pool = build_pool([1], self.usage)
        self.assertIsNone(pool.healthy_fallback("sk1"))

    def test_manual_next_sk_takes_priority_for_new_conversation(self):
        configs = [
            sk_pool.SKConfig(id="sk1", name="SK1"),
            sk_pool.SKConfig(id="sk2", name="SK2"),
        ]
        pool = sk_pool.SKPool(
            configs, self.usage, manual_next_sk_id="sk2")
        self.assertEqual(pool.select_sk().cfg.id, "sk2")

    def test_unavailable_manual_sk_falls_back_to_automatic_selection(self):
        configs = [
            sk_pool.SKConfig(id="sk1", name="SK1"),
            sk_pool.SKConfig(id="sk2", name="SK2", enabled=False),
        ]
        pool = sk_pool.SKPool(
            configs, self.usage, manual_next_sk_id="sk2")
        self.assertEqual(pool.select_sk().cfg.id, "sk1")

    def test_sk_config_defaults(self):
        config = sk_pool.SKConfig(id="sk1", name="SK1")
        self.assertFalse(config.is_platform)


if __name__ == "__main__":
    unittest.main()
