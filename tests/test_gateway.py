import http.client
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from router import conversation, gateway, notifier, sk_pool, usage_store


PRICE_TABLE = {
    "default": {"cache_hit": 0.0, "cache_miss": 1.0, "output": 2.0},
    "deepseek-v4-flash": {"cache_hit": 0.05, "cache_miss": 1.5, "output": 4.5},
}


class MockUpstream:
    """Configurable fake upstream for gateway tests."""

    def __init__(self):
        self.logic = None
        self.auth_seen = []
        # Bind a handler subclass per instance so parallel mocks stay isolated.
        class Handler(MockHandler):
            pass
        Handler.mock = self
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class MockHandler(BaseHTTPRequestHandler):
    mock = None

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        self.mock.auth_seen.append(self.headers.get("Authorization", ""))
        status, content_type, payload = self.mock.logic(self.path, body)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class GatewayTestBase(unittest.TestCase):

    def setUp(self):
        self.upstream = MockUpstream()
        self.usage = usage_store.UsageStore(
            db_path=":memory:", price_table=PRICE_TABLE)
        configs = [
            sk_pool.SKConfig(id="sk1", name="SK1", weight=1),
            sk_pool.SKConfig(id="sk2", name="SK2", weight=1),
        ]
        self.pool = sk_pool.SKPool(configs, self.usage)
        for sk in self.pool.all():
            sk.api_key = "key-{}".format(sk.cfg.id)
        self.conversations = conversation.ConversationStore(
            self.pool, self.usage)
        self.notifications = []
        self.notifier = notifier.Notifier()

        def record_notification(kind, msg, sk_id):
            self.notifications.append((kind, msg, sk_id))

        self.notifier.add_sink(record_notification)
        self.state = gateway.GatewayState(
            pool=self.pool,
            conversations=self.conversations,
            usage=self.usage,
            notifier=self.notifier,
            upstream_host="127.0.0.1",
            upstream_port=self.upstream.port,
            upstream_scheme="http",
            conversation_cost_limit=5.0,
        )
        self.gateway = gateway.Gateway(self.state, port=0)
        self.gateway.start()

    def tearDown(self):
        self.gateway.stop()
        self.upstream.stop()
        self.usage.close()

    def post(self, path="/v1/responses", body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.gateway.port)
        payload = json.dumps(body or {
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "user", "content": "hi"},
            ],
        })
        conn.request("POST", path, body=payload, headers={
            "Content-Type": "application/json",
        })
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, resp.getheader("Content-Type"), data

    def json_ok(self, *args, **kwargs):
        return 200, "application/json", json.dumps({
            "id": "resp-1",
            "model": "deepseek-v4-flash",
            "usage": {
                "input_tokens": 1_000_000,
                "output_tokens": 200_000,
                "input_tokens_details": {"cached_tokens": 800_000},
            },
            "output_text": "ok",
        }).encode()


class ForwardTest(GatewayTestBase):

    def test_json_response_forwarded_and_usage_recorded(self):
        self.upstream.logic = self.json_ok
        status, content_type, body = self.post()
        self.assertEqual(status, 200)
        self.assertIn("output_text", json.loads(body))
        self.assertAlmostEqual(self.usage.today_cost("sk1"), 1.24, places=4)
        self.assertEqual(self.usage.conversations()[0]["requests"], 1)

    def test_sse_stream_forwarded_and_usage_recorded(self):
        stream = (
            'data: {"type":"response.created","response":{"id":"resp-1"}}\n\n'
            'data: {"type":"response.completed","response":{"id":"resp-1",'
            '"usage":{"input_tokens":1000000,"output_tokens":200000,'
            '"input_tokens_details":{"cached_tokens":800000}}}}\n\n'
            'data: [DONE]\n\n'
        ).encode()
        self.upstream.logic = lambda path, body: (
            200, "text/event-stream", stream)
        status, content_type, body = self.post()
        self.assertEqual(status, 200)
        self.assertEqual(content_type, "text/event-stream")
        self.assertIn(b"[DONE]", body)
        self.assertAlmostEqual(self.usage.today_cost("sk1"), 1.24, places=4)

    def test_healthz_returns_ok(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.gateway.port)
        conn.request("GET", "/healthz")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.read(), b"ok")
        conn.close()


class PerSkEndpointTest(GatewayTestBase):
    """A key's own base URL wins over the gateway-wide upstream."""

    def test_sk_base_url_overrides_gateway_default(self):
        second = MockUpstream()
        self.addCleanup(second.stop)
        seen = []
        second.logic = lambda path, body: (
            seen.append(path) or self.json_ok())
        self.pool.get("sk2").cfg.enabled = False
        self.pool.get("sk1").cfg.base_url = "http://127.0.0.1:{}/api/v1".format(
            second.port)

        status, _, body = self.post()
        self.assertEqual(status, 200)
        self.assertIn(b"output_text", body)
        self.assertEqual(seen, ["/api/v1/v1/responses"])
        self.assertEqual(self.upstream.auth_seen, [])
        self.assertEqual(second.auth_seen, ["Bearer key-sk1"])


class ErrorHandlingTest(GatewayTestBase):

    def test_401_switches_to_healthy_sk_and_retries(self):
        calls = {"count": 0}

        def logic(path, body):
            calls["count"] += 1
            if self.upstream.auth_seen[-1] == "Bearer key-sk1":
                return 401, "application/json", b'{"error":"auth failed"}'
            return 200, "application/json", json.dumps({
                "id": "resp-2", "model": "deepseek-v4-flash",
                "usage": {"input_tokens": 1000, "output_tokens": 100,
                          "input_tokens_details": {"cached_tokens": 500}},
                "output_text": "retried",
            }).encode()

        self.upstream.logic = logic
        status, _, body = self.post()
        self.assertEqual(status, 200)
        self.assertIn(b"retried", body)
        self.assertEqual(calls["count"], 2)
        self.assertIn("Bearer key-sk2", self.upstream.auth_seen)
        self.assertGreaterEqual(
            len([n for n in self.notifications if n[0] == "key_switched"]), 1)

    def test_402_passthrough_and_suspends_sk(self):
        error_body = json.dumps({
            "error": {
                "message": "Insufficient Balance",
                "type": "payment_required",
            },
        }).encode()
        self.upstream.logic = lambda path, body: (
            402, "application/json", error_body)
        status, _, body = self.post()
        self.assertEqual(status, 402)
        self.assertIn(b"Insufficient Balance", body)
        self.assertTrue(self.pool.get("sk1").suspended_until > 0)
        self.assertEqual(self.usage.today_cost("sk1"), 0.0)
        self.assertGreaterEqual(
            len([n for n in self.notifications if n[0] == "server_error"]), 1)

    def test_429_passthrough_and_suspends_sk(self):
        self.upstream.logic = lambda path, body: (
            429, "application/json", b'{"error":"rate limit"}')
        status, _, body = self.post()
        self.assertEqual(status, 429)
        self.assertTrue(self.pool.get("sk1").suspended_until > 0)

    def test_400_passthrough_without_suspending(self):
        self.upstream.logic = lambda path, body: (
            400, "application/json", b'{"error":"bad request"}')
        status, _, body = self.post()
        self.assertEqual(status, 400)
        self.assertEqual(self.pool.get("sk1").suspended_until, 0.0)

    def test_conversation_cost_limit_notifies_once(self):
        self.state.conversation_cost_limit = 1.0
        self.upstream.logic = self.json_ok
        self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "system", "content": "s"},
                {"type": "message", "role": "user", "content": "hi"},
            ],
        })
        self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "system", "content": "s"},
                {"type": "message", "role": "user", "content": "hi"},
                {"type": "message", "role": "assistant", "content": "ok"},
                {"type": "message", "role": "user", "content": "more"},
            ],
        })
        limit_notices = [n for n in self.notifications if n[0] == "cost_limit"]
        self.assertEqual(len(limit_notices), 1)

    def test_title_extracted_from_input_text(self):
        self.upstream.logic = self.json_ok
        self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "developer",
                 "content": [{"type": "input_text", "text": "system"}]},
                {"type": "message", "role": "user",
                 "content": [
                     {"type": "input_text", "text": "帮我写一个脚本"},
                     {"type": "input_text", "text": "第二段"},
                 ]},
            ],
        })
        self.assertEqual(
            self.usage.conversations()[0]["title"], "帮我写一个脚本")

    def test_bound_conversation_keeps_sk_when_sk_removed(self):
        self.upstream.logic = self.json_ok
        self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "user", "content": "hi"},
            ],
        })
        bound_sk = self.usage.conversations()[0]["sk_id"]
        self.pool.remove(bound_sk)
        status, _, body = self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "user", "content": "hi"},
                {"type": "message", "role": "assistant", "content": "ok"},
                {"type": "message", "role": "user", "content": "more"},
            ],
        })
        self.assertEqual(status, 503)
        self.assertIn(b"bound sk removed", body)
        conv = next(iter(self.conversations._conversations.values()))
        self.assertEqual(conv.sk_id, bound_sk)
        removed_notices = [
            n for n in self.notifications if n[0] == "sk_removed"]
        self.assertGreaterEqual(len(removed_notices), 1)


class TitleInjectionTest(GatewayTestBase):

    def test_title_skips_environment_context_user_message(self):
        self.upstream.logic = self.json_ok
        self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "developer",
                 "content": [{"type": "input_text", "text": "system"}]},
                {"type": "message", "role": "user",
                 "content": [{"type": "input_text",
                              "text": "<environment_context>\n"
                                      "  <cwd>D:\\Code\\deepseekInfo"
                                      "</cwd>\n"
                                      "</environment_context>"}]},
                {"type": "message", "role": "user",
                 "content": [{"type": "input_text",
                              "text": "帮我看看最近对话问题"}]},
            ],
        })
        self.assertEqual(
            self.usage.conversations()[0]["title"], "帮我看看最近对话问题")

    def test_title_skips_environment_context_part_within_same_message(self):
        self.upstream.logic = self.json_ok
        self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "user",
                 "content": [
                     {"type": "input_text",
                      "text": "<environment_context>\n"
                              "  <cwd>D:\\Code\\deepseekInfo"
                              "</cwd>\n</environment_context>"},
                     {"type": "input_text", "text": "第二段真实提问"},
                 ]},
            ],
        })
        self.assertEqual(
            self.usage.conversations()[0]["title"], "第二段真实提问")

    def test_title_skips_injected_first_user_message(self):
        self.upstream.logic = self.json_ok
        self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "developer",
                 "content": [{"type": "input_text", "text": "system"}]},
                {"type": "message", "role": "user",
                 "content": [{"type": "input_text",
                              "text": "# AGENTS.md instructions\n"
                                      "<INSTRUCTIONS>\nrule"}]},
                {"type": "message", "role": "user",
                 "content": [{"type": "input_text",
                              "text": "帮我看看最近对话问题"}]},
            ],
        })
        self.assertEqual(
            self.usage.conversations()[0]["title"], "帮我看看最近对话问题")

    def test_title_skips_injected_part_within_same_message(self):
        self.upstream.logic = self.json_ok
        self.post(body={
            "model": "deepseek-v4-flash",
            "input": [
                {"type": "message", "role": "user",
                 "content": [
                     {"type": "input_text",
                      "text": "# AGENTS.md instructions\nrule"},
                     {"type": "input_text", "text": "第二段真实提问"},
                 ]},
            ],
        })
        self.assertEqual(
            self.usage.conversations()[0]["title"], "第二段真实提问")


if __name__ == "__main__":
    unittest.main()
