import os
import tempfile
import unittest
from unittest import mock
import json

from config import settings as settings_mod
from portable_secrets import PortableSecretStore


class FakeCredential:
    def __init__(self, password):
        self.password = password


class SettingsSkPoolTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cred_store = {}
        self._patch("config.settings._config_dir", return_value=self.tmp.name)
        self._patch(
            settings_mod.keyring.__name__ + ".get_password",
            side_effect=lambda service, username: self.cred_store.get(username),
        )
        self._patch(
            settings_mod.keyring.__name__ + ".set_password",
            side_effect=lambda service, username, password:
                self.cred_store.__setitem__(username, password),
        )
        self._patch(
            settings_mod.keyring.__name__ + ".delete_password",
            side_effect=lambda service, username:
                self.cred_store.pop(username, None),
        )

        def fake_get_credential(service, username):
            if username in self.cred_store:
                return FakeCredential(self.cred_store[username])
            return None

        self._patch(
            settings_mod.keyring.__name__ + ".get_credential",
            side_effect=fake_get_credential,
        )
        self.settings = settings_mod.Settings()

    def _patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_and_get_sk_pool(self):
        entries = [
            {"id": "sk1", "name": "主账号", "weight": 1,
             "is_platform": True, "api_key": "key-1"},
            {"id": "sk2", "name": "次账号", "weight": 2,
             "is_default": True, "api_key": "key-2"},
        ]
        self.settings.save_sk_pool(entries)
        loaded = self.settings.get_sk_pool()
        self.assertEqual(loaded[0]["api_key"], "key-1")
        self.assertTrue(loaded[0]["is_platform"])
        self.assertEqual(loaded[1]["api_key"], "key-2")
        self.assertTrue(loaded[1]["is_default"])
        stored = self.settings.get("sk_pool")
        self.assertNotIn("api_key", stored[0])

    def test_save_with_mask_keeps_existing_key(self):
        self.settings.save_sk_pool([
            {"id": "sk1", "name": "a", "api_key": "secret-1"},
        ])
        self.settings.save_sk_pool([
            {"id": "sk1", "name": "a", "api_key": settings_mod.SK_KEY_MASK},
        ])
        self.assertEqual(
            self.settings.get_sk_pool()[0]["api_key"], "secret-1")

    def test_save_sk_pool_removes_deleted_key_from_keyring(self):
        self.settings.save_sk_pool([
            {"id": "sk1", "name": "a", "api_key": "secret-1"},
            {"id": "sk2", "name": "b", "api_key": "secret-2"},
        ])
        self.settings.save_sk_pool([
            {"id": "sk1", "name": "a", "api_key": settings_mod.SK_KEY_MASK},
        ])
        loaded = self.settings.get_sk_pool()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["api_key"], "secret-1")
        self.assertNotIn("sk_pool:sk2", self.cred_store)


class PortableSettingsTest(unittest.TestCase):

    def test_portable_settings_use_encrypted_file_not_keyring(self):
        with tempfile.TemporaryDirectory() as config_root, \
                tempfile.TemporaryDirectory() as portable_root:
            with mock.patch.object(
                        settings_mod,
                        "_config_dir",
                        return_value=config_root,
                    ), \
                    mock.patch.dict(os.environ, {
                        "YIERBUBU_PORTABLE_DATA": portable_root,
                        "YIERBUBU_PORTABLE_PASSWORD": "portable-password",
                    }, clear=False), \
                    mock.patch.object(
                        settings_mod.keyring,
                        "get_credential",
                        side_effect=AssertionError(
                            "portable mode must not query keyring"),
                    ), \
                    mock.patch.object(
                        settings_mod.keyring,
                        "set_password",
                        side_effect=AssertionError(
                            "portable mode must not write keyring"),
                    ):
                settings = settings_mod.Settings()
                settings.set_api_key("sk-portable-secret")
                self.assertEqual(
                    settings.get_api_key(),
                    "sk-portable-secret",
                )

                reopened = PortableSecretStore(
                    portable_root,
                    "portable-password",
                )
                self.assertEqual(
                    reopened.get("api_key"),
                    "sk-portable-secret",
                )


class ConfigMigrationTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch(
            "config.settings._config_dir", return_value=self.tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = os.path.join(self.tmp.name, "config.json")

    def _write_config(self, data):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)

    def _read_config(self):
        with open(self.path, "r", encoding="utf-8") as handle:
            return json.load(handle)

    def test_migration_backfills_proxy_switch_and_keeps_prices(self):
        custom = {"default": {"cache_hit": 0.5, "cache_miss": 2.0,
                              "output": 9.0}}
        self._write_config({
            "refresh_interval_minutes": 5,
            "price_table": custom,
            "_version": 3,
        })
        settings_mod.Settings()
        stored = self._read_config()
        self.assertEqual(stored["price_table"], custom)
        self.assertFalse(stored["use_system_proxy"])
        self.assertEqual(stored["refresh_interval_minutes"], 5)
        self.assertEqual(stored["_version"], settings_mod.CONFIG_VERSION)

    def test_migration_of_older_config_resets_price_table(self):
        self._write_config({"price_table": {"flat": 1.0}, "_version": 2})
        settings_mod.Settings()
        stored = self._read_config()
        self.assertEqual(stored["price_table"],
                         settings_mod.DEFAULT_PRICE_TABLE)
        self.assertFalse(stored["use_system_proxy"])

    def test_migration_moves_single_vscode_workspace_to_list(self):
        workspace = r"D:\Code\scenemapsdk.code-workspace"
        self._write_config({
            "_version": 7,
            "dev_vscode_workspace": workspace,
        })
        settings_mod.Settings()
        stored = self._read_config()
        self.assertEqual(stored["dev_vscode_workspaces"], [workspace])

    def test_migration_builds_unified_mappings(self):
        self._write_config({
            "_version": 8,
            "dev_portable_root": r"E:\PortableDev",
            "dev_codex_home_target": r"E:\PortableDev\CodexHome",
            "dev_work_target": r"E:\PortableDev\Work",
            "dev_dependency_roots": [r"D:\Code\__depends"],
        })

        settings_mod.Settings()
        stored = self._read_config()
        identifiers = {
            item["id"] for item in stored["dev_mappings"]}

        self.assertEqual(stored["_version"], 9)
        self.assertIn("codex-home", identifiers)
        self.assertIn("work", identifiers)
        self.assertIn("test-data", identifiers)
        self.assertIn("vscode-project-config", identifiers)
        self.assertTrue(any(
            item_id.startswith("dependency-")
            for item_id in identifiers
        ))

    def test_atomic_write_failure_preserves_existing_config(self):
        original = {
            "_version": 9,
            "dev_mappings": [],
            "theme": "glass",
        }
        self._write_config(original)

        with mock.patch.object(
                settings_mod.os,
                "replace",
                side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                settings_mod.Settings().set("theme", "dark")

        self.assertEqual(self._read_config()["theme"], "glass")

    def test_new_config_contains_default_mappings(self):
        settings_mod.Settings()
        stored = self._read_config()

        self.assertGreaterEqual(len(stored["dev_mappings"]), 4)
        self.assertIn("codex-home", {
            item["id"] for item in stored["dev_mappings"]})


class AutoStartTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._patch("config.settings._config_dir", return_value=self.tmp.name)
        self.settings = settings_mod.Settings()
        self.state = {"run": None, "shortcut": False,
                      "shortcut_result": "updated"}
        self._patch("config.settings.Settings._read_auto_start",
                    side_effect=lambda: self.state["run"])
        self._patch("config.settings.Settings._write_auto_start",
                    side_effect=self._write_run)
        self._patch("config.settings.Settings._remove_auto_start",
                    side_effect=lambda: self.state.__setitem__("run", None))
        self._patch("config.settings.Settings._sync_startup_shortcut",
                    side_effect=self._sync_shortcut)
        self._patch("config.settings.Settings._remove_startup_shortcut",
                    side_effect=lambda: self.state.__setitem__(
                        "shortcut", False))
        self._patch(
            "config.settings.Settings._startup_shortcut_path",
            side_effect=lambda: os.path.join(self.tmp.name, "entry.lnk"))

    def _write_run(self, command):
        self.state["run"] = command

    def _sync_shortcut(self):
        if self.state["shortcut_result"] == "updated":
            self.state["shortcut"] = True
        return self.state["shortcut_result"]

    def _patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_enable_writes_both_triggers_and_disable_removes_them(self):
        status = self.settings.set_auto_start(True)
        self.assertEqual(self.state["run"],
                         self.settings._auto_start_command())
        self.assertTrue(self.state["shortcut"])
        self.assertTrue(status["enabled"])
        self.assertTrue(status["registry_ok"])
        self.settings.set_auto_start(False)
        self.assertIsNone(self.state["run"])
        self.assertFalse(self.state["shortcut"])
        self.assertFalse(self.settings.get("auto_start"))

    def test_sync_keeps_live_entry_of_a_frozen_build(self):
        live = os.path.join(self.tmp.name, "DeepSeekMonitor-1.0.3.exe")
        with open(live, "w", encoding="utf-8") as handle:
            handle.write("")
        self.settings.set("auto_start", True)
        self.state["run"] = '"{}"'.format(live)
        self.state["shortcut_result"] = "unchanged"
        self.assertFalse(self.settings.sync_auto_start())
        self.assertEqual(self.state["run"], '"{}"'.format(live))

    def test_sync_repoints_shortcut_of_a_stale_build(self):
        self.settings.set("auto_start", True)
        self.state["run"] = self.settings._auto_start_command()
        self.assertTrue(self.settings.sync_auto_start())
        self.assertTrue(self.state["shortcut"])

    def test_sync_repairs_dangling_entry(self):
        self.settings.set("auto_start", True)
        self.state["run"] = '"C:\\missing\\DeepSeekMonitor-1.0.2.exe"'
        self.assertTrue(self.settings.sync_auto_start())
        self.assertEqual(self.state["run"],
                         self.settings._auto_start_command())
        self.assertTrue(self.state["shortcut"])

    def test_legacy_auto_start_is_removed(self):
        self.state["run"] = '"C:\\old\\DeepSeekMonitor.exe"'
        self.state["shortcut"] = True
        status = self.settings.remove_legacy_auto_start()
        self.assertIsNone(self.state["run"])
        self.assertFalse(self.state["shortcut"])
        self.assertFalse(self.settings.get("auto_start"))
        self.assertEqual(status["managed_by"], "YIERBUBU")

    def test_save_ignores_legacy_auto_start_field(self):
        self.settings.save_all({"auto_start": True})
        self.assertIsNone(self.state["run"])
        self.assertFalse(self.settings.get("auto_start"))


if __name__ == "__main__":
    unittest.main()
