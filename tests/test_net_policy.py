import http.client
import os
import unittest
from unittest import mock

import requests

from api import deepseek
from router import gateway, net_policy


BALANCE_URL = "https://api.deepseek.com/user/balance"
ENV_PROXY = "http://127.0.0.1:7892"


class FakeResponse:
    """Minimal stand-in for a balance response."""

    status_code = 200

    def json(self):
        return {
            "balance_infos": [
                {"currency": "CNY", "total_balance": "20",
                 "granted_balance": "5", "topped_up_balance": "15"},
            ],
            "is_available": True,
        }


class RecordingSession(requests.Session):
    """Real session that records the URL instead of hitting the network."""

    calls = []

    def get(self, url, **kwargs):
        RecordingSession.calls.append(url)
        return FakeResponse()


class ProxyPolicyTest(unittest.TestCase):

    def setUp(self):
        RecordingSession.calls = []
        net_policy.configure(False)
        self.addCleanup(net_policy.configure, False)
        patcher = mock.patch.dict(os.environ, {
            "HTTP_PROXY": ENV_PROXY,
            "HTTPS_PROXY": ENV_PROXY,
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_direct_session_ignores_environment_proxy(self):
        session = deepseek.build_session()
        self.assertFalse(session.trust_env)
        settings = session.merge_environment_settings(
            BALANCE_URL, {}, None, None, None)
        self.assertEqual(dict(settings["proxies"]), {})

    def test_proxy_mode_session_follows_environment_proxy(self):
        net_policy.configure(True)
        session = deepseek.build_session()
        settings = session.merge_environment_settings(
            BALANCE_URL, {}, None, None, None)
        self.assertEqual(settings["proxies"]["https"], ENV_PROXY)

    def test_fetch_balance_only_calls_deepseek_api(self):
        with mock.patch("api.deepseek.requests.Session", RecordingSession):
            result = deepseek.fetch_balance("sk-test")
        self.assertEqual(RecordingSession.calls, [BALANCE_URL])
        self.assertEqual(result["balance"], 20.0)
        self.assertTrue(result["is_available"])

    def test_platform_client_switches_with_policy(self):
        direct = deepseek.DeepSeekPlatform("token")
        self.assertFalse(direct.sess.trust_env)
        net_policy.configure(True)
        proxied = deepseek.DeepSeekPlatform("token")
        self.assertTrue(proxied.sess.trust_env)


class ProxyUrlTest(unittest.TestCase):

    def setUp(self):
        net_policy.configure(False)
        self.addCleanup(net_policy.configure, False)

    def test_https_proxy_url_only_reads_system_when_enabled(self):
        with mock.patch("router.net_policy.urllib.request.getproxies",
                        return_value={"https": ENV_PROXY}):
            self.assertIsNone(net_policy.https_proxy_url())
            net_policy.configure(True)
            self.assertEqual(net_policy.https_proxy_url(), ENV_PROXY)

    def test_split_proxy_url_accepts_host_port_forms(self):
        self.assertEqual(net_policy.split_proxy_url("127.0.0.1:7892"),
                         ("127.0.0.1", 7892))
        self.assertEqual(net_policy.split_proxy_url(ENV_PROXY),
                         ("127.0.0.1", 7892))
        self.assertEqual(
            net_policy.split_proxy_url("http://user:pass@10.0.0.1:8080"),
            ("10.0.0.1", 8080))

    def test_split_proxy_url_rejects_unusable_values(self):
        self.assertIsNone(net_policy.split_proxy_url(""))
        self.assertIsNone(net_policy.split_proxy_url("127.0.0.1"))
        self.assertIsNone(
            net_policy.split_proxy_url("socks5://127.0.0.1:1080"))


class EgressBindingTest(unittest.TestCase):

    PHYSICAL = {"InterfaceAlias": "WLAN",
                "InterfaceDescription": "Intel(R) Wi-Fi 6E AX211 160MHz",
                "IPv4": "192.168.50.70"}
    VIRTUAL = {"InterfaceAlias": "本地连接 2",
               "InterfaceDescription": "TAP-Windows Adapter V9",
               "IPv4": "192.168.150.9"}

    def setUp(self):
        net_policy.configure()
        self.addCleanup(net_policy.configure)

    def test_no_binding_by_default(self):
        self.assertEqual(net_policy.physical_ip(), "")
        self.assertIsNone(net_policy.source_address())

    def test_manual_interface_ip_wins(self):
        net_policy.configure(direct_interface=True,
                             interface_ip="192.168.50.70")
        self.assertEqual(net_policy.physical_ip(), "192.168.50.70")
        self.assertEqual(net_policy.source_address(), "192.168.50.70")

    def test_proxy_mode_skips_binding(self):
        net_policy.configure(enabled=True, direct_interface=True,
                             interface_ip="192.168.50.70")
        self.assertIsNone(net_policy.source_address())

    def test_detect_skips_virtual_adapters(self):
        with mock.patch.object(net_policy, "_query_interfaces",
                               return_value=[self.VIRTUAL, self.PHYSICAL]):
            self.assertEqual(net_policy.detect_physical_ip(), "192.168.50.70")

    def test_detect_without_physical_adapter_keeps_system_route(self):
        with mock.patch.object(net_policy, "_query_interfaces",
                               return_value=[self.VIRTUAL]):
            net_policy.configure(direct_interface=True)
        self.assertEqual(net_policy.physical_ip(), "")
        self.assertIsNone(net_policy.source_address())

    def test_detect_failure_keeps_system_route(self):
        with mock.patch.object(net_policy, "_query_interfaces",
                               side_effect=OSError("no powershell")):
            net_policy.configure(direct_interface=True)
        self.assertIsNone(net_policy.source_address())

    def test_platform_session_binds_physical_adapter(self):
        net_policy.configure(direct_interface=True,
                             interface_ip="192.168.50.70")
        session = deepseek.build_session()
        self.assertIsInstance(session.get_adapter(BALANCE_URL),
                              net_policy.BoundHTTPAdapter)
        self.assertFalse(session.trust_env)

    def test_session_without_binding_keeps_default_adapter(self):
        session = deepseek.build_session()
        self.assertNotIsInstance(session.get_adapter(BALANCE_URL),
                                 net_policy.BoundHTTPAdapter)


class GatewayConnectTest(unittest.TestCase):

    def setUp(self):
        net_policy.configure(False)
        self.addCleanup(net_policy.configure, False)
        self.state = gateway.GatewayState(
            pool=None, conversations=None, usage=None, notifier=None,
            upstream_host="api.deepseek.com", upstream_port=443,
            upstream_scheme="https")

    def _connect(self):
        dispatch = gateway._GatewayDispatch(self.state, None)
        return dispatch._connect()

    def test_direct_mode_targets_upstream(self):
        conn = self._connect()
        self.assertIsInstance(conn, http.client.HTTPSConnection)
        self.assertEqual(conn.host, "api.deepseek.com")
        self.assertEqual(conn.port, 443)

    def test_proxy_mode_tunnels_to_upstream(self):
        net_policy.configure(True)
        with mock.patch("router.net_policy.https_proxy_url",
                        return_value="127.0.0.1:7892"):
            conn = self._connect()
        self.assertIsInstance(conn, http.client.HTTPSConnection)
        self.assertEqual(conn.host, "127.0.0.1")
        self.assertEqual(conn.port, 7892)
        self.assertEqual(conn._tunnel_host, "api.deepseek.com")
        self.assertEqual(conn._tunnel_port, 443)

    def test_unusable_proxy_falls_back_to_direct(self):
        net_policy.configure(True)
        with mock.patch("router.net_policy.https_proxy_url",
                        return_value="socks5://127.0.0.1:1080"):
            conn = self._connect()
        self.assertEqual(conn.host, "api.deepseek.com")

    def test_connect_binds_physical_source(self):
        net_policy.configure(direct_interface=True,
                             interface_ip="192.168.50.70")
        conn = self._connect()
        self.assertEqual(conn.source_address, ("192.168.50.70", 0))

    def test_connect_without_binding_leaves_source_default(self):
        conn = self._connect()
        self.assertIsNone(conn.source_address)


if __name__ == "__main__":
    unittest.main()
