import unittest

from usage_snapshot import build_usage_snapshot


class FakeUsageStore:

    def __init__(self):
        self.costs = {"sk-a": 2.0, "sk-b": 1.5}
        self.stats = {
            "sk-a": {"tokens": 700, "requests": 2},
            "sk-b": {"tokens": 500, "requests": 2},
        }

    def today_cost(self, sk_id):
        return self.costs.get(sk_id, 0.0)

    def month_cost(self, sk_id):
        return 10.0

    def daily_stats(self, sk_id):
        return self.stats.get(sk_id, {"tokens": 0, "requests": 0})


class UsageSnapshotTest(unittest.TestCase):

    def test_snapshot_sums_usage_and_lists_enabled_sk(self):
        entries = [
            {
                "id": "sk-a",
                "name": "主账号",
                "enabled": True,
                "is_default": False,
            },
            {
                "id": "sk-b",
                "name": "备用账号",
                "enabled": True,
                "is_default": True,
            },
            {
                "id": "sk-off",
                "name": "停用账号",
                "enabled": False,
                "is_default": False,
            },
        ]
        runtime = {
            "sk-a": {
                "balance": 20.0,
                "is_available": True,
                "suspended": False,
            },
            "sk-b": {
                "balance": 8.0,
                "is_available": False,
                "suspended": True,
            },
        }

        snapshot = build_usage_snapshot(
            entries,
            FakeUsageStore(),
            gateway_running=True,
            gateway_port=8787,
            manual_next_sk_id="sk-a",
            runtime_status=runtime,
        )

        self.assertTrue(snapshot["gateway_running"])
        self.assertEqual(snapshot["gateway_port"], 8787)
        self.assertEqual(snapshot["today_cost"], 3.5)
        self.assertEqual(snapshot["today_requests"], 4)
        self.assertEqual(snapshot["today_tokens"], 1200)
        self.assertEqual(snapshot["manual_next_sk_id"], "sk-a")
        self.assertEqual(snapshot["active_mode"], "manual")
        self.assertEqual(len(snapshot["sk_items"]), 2)
        self.assertEqual(snapshot["sk_items"][0]["id"], "sk-a")
        self.assertEqual(snapshot["sk_items"][1]["available"], False)
        self.assertEqual(snapshot["sk_items"][1]["suspended"], True)

    def test_empty_manual_id_reports_automatic_mode(self):
        snapshot = build_usage_snapshot(
            [],
            FakeUsageStore(),
            gateway_running=False,
            gateway_port=8787,
            manual_next_sk_id="",
            runtime_status={},
        )
        self.assertEqual(snapshot["active_mode"], "automatic")
        self.assertEqual(snapshot["today_cost"], 0.0)
        self.assertEqual(snapshot["sk_items"], [])


if __name__ == "__main__":
    unittest.main()
