import os
import tempfile
import unittest

from router import conversation, sk_pool, usage_store


PRICE_TABLE = {
    "default": {"cache_hit": 0.0, "cache_miss": 1.0, "output": 2.0},
}


def make_request(messages):
    return {"model": "deepseek-v4-flash", "input": messages}


def message(role, text):
    return {"type": "message", "role": role, "content": text}


class ConversationStoreTest(unittest.TestCase):

    def setUp(self):
        self.usage = usage_store.UsageStore(
            db_path=":memory:", price_table=PRICE_TABLE)
        configs = [
            sk_pool.SKConfig(id="sk1", name="SK1", weight=1),
            sk_pool.SKConfig(id="sk2", name="SK2", weight=1),
        ]
        self.pool = sk_pool.SKPool(configs, self.usage)
        self.store = conversation.ConversationStore(self.pool, self.usage)

    def tearDown(self):
        self.usage.close()

    def test_same_conversation_keeps_binding_across_turns(self):
        first = self.store.get_or_create(make_request(
            [message("system", "s"), message("user", "你好")]))
        second = self.store.get_or_create(make_request([
            message("system", "s"), message("user", "你好"),
            message("assistant", "好的"), message("user", "继续"),
        ]))
        self.assertEqual(first.conv_id, second.conv_id)

    def test_first_requests_with_same_system_prompt_do_not_collide(self):
        conv_a = self.store.get_or_create(make_request(
            [message("system", "s"), message("user", "A")]))
        conv_b = self.store.get_or_create(make_request(
            [message("system", "s"), message("user", "B")]))
        self.assertNotEqual(conv_a.conv_id, conv_b.conv_id)

    def test_parallel_conversations_interleave_without_mixing(self):
        conv_a = self.store.get_or_create(make_request(
            [message("system", "s"), message("user", "A")]))
        conv_b = self.store.get_or_create(make_request(
            [message("system", "s"), message("user", "B")]))
        turn_a2 = self.store.get_or_create(make_request([
            message("system", "s"), message("user", "A"),
            message("assistant", "ok"), message("user", "A2"),
        ]))
        turn_b2 = self.store.get_or_create(make_request([
            message("system", "s"), message("user", "B"),
            message("assistant", "ok"), message("user", "B2"),
        ]))
        self.assertEqual(turn_a2.conv_id, conv_a.conv_id)
        self.assertEqual(turn_b2.conv_id, conv_b.conv_id)

    def test_retry_same_body_reuses_conversation_after_first_turn(self):
        self.store.get_or_create(make_request(
            [message("system", "s"), message("user", "X")]))
        retried = make_request([
            message("system", "s"), message("user", "X"),
            message("assistant", "ok"), message("user", "Y"),
        ])
        first = self.store.get_or_create(retried)
        second = self.store.get_or_create(retried)
        self.assertEqual(first.conv_id, second.conv_id)

    def test_previous_response_id_chains_to_same_conversation(self):
        first = self.store.get_or_create(make_request(
            [message("system", "s"), message("user", "X")]))
        self.store.register_response(first, "resp-123")
        chained = self.store.get_or_create({
            "model": "deepseek-v4-flash",
            "previous_response_id": "resp-123",
            "input": [
                message("system", "s"), message("user", "X"),
                message("assistant", "ok"), message("user", "Y"),
            ],
        })
        self.assertEqual(chained.conv_id, first.conv_id)

    def test_mixed_input_items_match_by_full_sequence(self):
        first = self.store.get_or_create(make_request(
            [message("user", "hi")]))
        second = self.store.get_or_create(make_request([
            message("user", "hi"),
            {"type": "reasoning"},
            {"type": "message", "role": "assistant",
             "content": [{"type": "output_text", "text": "ok"}]},
            {"type": "function_call", "name": "exec_command",
             "arguments": "{}", "call_id": "call-1"},
            {"type": "function_call_output", "call_id": "call-1",
             "output": "done"},
            message("user", "继续"),
        ]))
        self.assertEqual(first.conv_id, second.conv_id)

    def test_bindings_persist_across_store_restart(self):
        configs = [
            sk_pool.SKConfig(id="sk1", name="SK1", weight=1),
            sk_pool.SKConfig(id="sk2", name="SK2", weight=1),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            db_path = os.path.join(tmp_dir, "usage.db")
            first_usage = usage_store.UsageStore(
                db_path=db_path, price_table=PRICE_TABLE)
            first_store = conversation.ConversationStore(
                sk_pool.SKPool(configs, first_usage), first_usage)
            bound = first_store.get_or_create(make_request(
                [message("user", "你好")]))
            first_usage.close()

            second_usage = usage_store.UsageStore(
                db_path=db_path, price_table=PRICE_TABLE)
            second_store = conversation.ConversationStore(
                sk_pool.SKPool(configs, second_usage), second_usage)
            chained = second_store.get_or_create(make_request([
                message("user", "你好"),
                message("assistant", "好的"),
                message("user", "继续"),
            ]))
            self.assertEqual(chained.conv_id, bound.conv_id)
            self.assertEqual(chained.sk_id, bound.sk_id)
            second_usage.close()

    def test_set_pool_updates_selection_source(self):
        new_pool = sk_pool.SKPool(
            [sk_pool.SKConfig(id="sk9", name="SK9", weight=1)], self.usage)
        self.store.set_pool(new_pool)
        conv = self.store.get_or_create(make_request(
            [message("user", "新对话")]))
        self.assertEqual(conv.sk_id, "sk9")

    def test_compaction_keeps_binding_via_tail_match(self):
        conv = self.store.get_or_create(make_request([
            message("system", "s"), message("user", "u1"),
        ]))
        self.store.get_or_create(make_request([
            message("system", "s"), message("user", "u1"),
            message("assistant", "a1"), message("user", "u2"),
            message("assistant", "a2"), message("user", "u3"),
            message("assistant", "a3"), message("user", "u4"),
        ]))
        compacted = self.store.get_or_create(make_request([
            message("system", "s"), message("system", "summary"),
            message("assistant", "a1"), message("user", "u2"),
            message("assistant", "a2"), message("user", "u3"),
            message("assistant", "a3"), message("user", "u4"),
            message("assistant", "a4"), message("user", "u5"),
        ]))
        self.assertEqual(compacted.conv_id, conv.conv_id)

    def test_different_tail_creates_new_conversation(self):
        conv = self.store.get_or_create(make_request([
            message("system", "s"), message("user", "u1"),
            message("assistant", "a1"), message("user", "u2"),
            message("assistant", "a2"), message("user", "u3"),
        ]))
        other = self.store.get_or_create(make_request([
            message("system", "s"), message("user", "v1"),
            message("assistant", "b1"), message("user", "v2"),
            message("assistant", "b2"), message("user", "v3"),
        ]))
        self.assertNotEqual(conv.conv_id, other.conv_id)

    def test_conversation_map_is_bounded(self):
        bounded = conversation.ConversationStore(
            self.pool, self.usage, max_entries=5)
        for index in range(20):
            bounded.get_or_create(make_request([
                message("system", "s"), message("user", "Q{}".format(index)),
            ]))
        self.assertLessEqual(len(bounded._conversations), 5)


if __name__ == "__main__":
    unittest.main()
