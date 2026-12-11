import os
import tempfile
import time
import unittest

from codex_integration import (
    apply_gateway,
    find_config_path,
    restore,
    status,
)


ORIGINAL_CONFIG = (
    'model = "deepseek-v4-flash"\n'
    'model_provider = "deepseek"\n'
    "\n"
    "[marketplaces.openai-bundled]\n"
    'source_type = "local"\n'
    "\n"
    "[model_providers.deepseek]\n"
    'name = "deepseek"\n'
    'base_url = "https://api.deepseek.com/"\n'
    'wire_api = "responses"\n'
    'experimental_bearer_token = "sk-real-key"\n'
    "\n"
    "[model_providers.other]\n"
    'name = "other"\n'
)


class CodexIntegrationTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "config.toml")
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(ORIGINAL_CONFIG)

    def tearDown(self):
        self.dir.cleanup()

    def test_apply_gateway_changes_only_provider_fields(self):
        apply_gateway(self.path, 8787)
        text = self._read()
        self.assertIn('base_url = "http://127.0.0.1:8787/"', text)
        self.assertIn('experimental_bearer_token = "sk-local-gateway"', text)
        self.assertIn('model = "deepseek-v4-flash"', text)
        self.assertIn("[model_providers.other]", text)
        self.assertIn('name = "other"', text)
        self.assertNotIn("sk-real-key", text)

    def test_backup_created_and_restore_returns_original(self):
        apply_gateway(self.path, 8787)
        backups = [name for name in os.listdir(self.dir.name)
                   if name.startswith("config.toml.bak-gateway-")]
        self.assertEqual(len(backups), 1)
        restore(self.path)
        self.assertEqual(self._read(), ORIGINAL_CONFIG)

    def test_second_apply_does_not_replace_original_backup(self):
        apply_gateway(self.path, 8787)
        time.sleep(1.05)
        apply_gateway(self.path, 8788)
        self.assertTrue(restore(self.path))
        self.assertEqual(self._read(), ORIGINAL_CONFIG)

    def test_status_detects_direct_and_gateway_mode(self):
        self.assertEqual(status(self.path)["mode"], "direct")
        apply_gateway(self.path, 8787)
        self.assertEqual(status(self.path)["mode"], "gateway")

    def test_missing_provider_section_is_appended(self):
        minimal = os.path.join(self.dir.name, "minimal.toml")
        with open(minimal, "w", encoding="utf-8") as handle:
            handle.write('model = "deepseek-v4-flash"\n')
        apply_gateway(minimal, 8787)
        with open(minimal, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("[model_providers.deepseek]", text)
        self.assertIn('base_url = "http://127.0.0.1:8787/"', text)

    def test_missing_bearer_token_line_is_inserted(self):
        without_token = ORIGINAL_CONFIG.replace(
            'experimental_bearer_token = "sk-real-key"\n', "")
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(without_token)
        apply_gateway(self.path, 8787)
        text = self._read()
        self.assertIn('experimental_bearer_token = "sk-local-gateway"', text)

    def test_find_config_path_points_to_codex_home(self):
        self.assertTrue(find_config_path().replace("\\", "/").endswith(
            ".codex/config.toml"))

    def _read(self):
        with open(self.path, encoding="utf-8") as handle:
            return handle.read()


if __name__ == "__main__":
    unittest.main()
