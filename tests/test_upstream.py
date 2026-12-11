import unittest

from router import upstream


class ParseBaseUrlTest(unittest.TestCase):

    def test_bare_host_defaults_to_https_443(self):
        endpoint = upstream.parse_base_url("api.deepseek.com")
        self.assertEqual(endpoint.scheme, "https")
        self.assertEqual(endpoint.host, "api.deepseek.com")
        self.assertEqual(endpoint.port, 443)
        self.assertEqual(endpoint.base_path, "")

    def test_http_with_port_and_path_prefix(self):
        endpoint = upstream.parse_base_url(
            "http://127.0.0.1:8787/api/v1/")
        self.assertEqual(endpoint.scheme, "http")
        self.assertEqual(endpoint.port, 8787)
        self.assertEqual(endpoint.base_path, "/api/v1")

    def test_https_without_port_uses_443(self):
        endpoint = upstream.parse_base_url("https://relay.example.com/openai")
        self.assertEqual(endpoint.port, 443)
        self.assertEqual(endpoint.base_path, "/openai")

    def test_empty_base_url_raises(self):
        with self.assertRaises(ValueError):
            upstream.parse_base_url("")

    def test_unsupported_scheme_raises(self):
        with self.assertRaises(ValueError):
            upstream.parse_base_url("ftp://example.com")

    def test_missing_host_raises(self):
        with self.assertRaises(ValueError):
            upstream.parse_base_url("https:///nohost")

    def test_key_ignores_path(self):
        first = upstream.parse_base_url("https://example.com/a")
        second = upstream.parse_base_url("https://example.com/b")
        self.assertEqual(first.key, second.key)


class JoinPathTest(unittest.TestCase):

    def test_prefix_is_added(self):
        self.assertEqual(
            upstream.join_path("/api/v1", "/responses"), "/api/v1/responses")

    def test_no_prefix_keeps_path(self):
        self.assertEqual(upstream.join_path("", "/v1/responses"),
                         "/v1/responses")

    def test_missing_leading_slash_is_fixed(self):
        self.assertEqual(upstream.join_path("/api", "responses"),
                         "/api/responses")


class UrlHelpersTest(unittest.TestCase):

    def test_normalize_strips_trailing_slash(self):
        self.assertEqual(
            upstream.normalize_base_url("https://example.com/"),
            "https://example.com")

    def test_normalize_adds_scheme(self):
        self.assertEqual(upstream.normalize_base_url("example.com"),
                         "https://example.com")

    def test_blank_falls_back(self):
        self.assertEqual(upstream.normalize_base_url(""),
                         upstream.DEFAULT_BASE_URL)

    def test_join_url_combines_base_and_path(self):
        self.assertEqual(
            upstream.join_url("https://relay.example.com/v1",
                              "user/balance"),
            "https://relay.example.com/v1/user/balance")

    def test_join_url_uses_account_defaults(self):
        self.assertEqual(
            upstream.join_url("", ""),
            upstream.DEFAULT_BASE_URL + upstream.DEFAULT_BALANCE_PATH)

    def test_join_url_rejects_bad_base(self):
        with self.assertRaises(ValueError):
            upstream.join_url("ftp://example.com", "/user/balance")


if __name__ == "__main__":
    unittest.main()
