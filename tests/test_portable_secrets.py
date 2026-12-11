import tempfile
import unittest
from pathlib import Path

from portable_secrets import PortableSecretStore, PortableSecretsError


class PortableSecretStoreTest(unittest.TestCase):

    def test_new_store_creates_encrypted_file_immediately(self):
        with tempfile.TemporaryDirectory() as root:
            PortableSecretStore(root, "new-password")
            self.assertTrue((Path(root) / "secrets.enc").is_file())

    def test_round_trip_encrypts_secret_values(self):
        with tempfile.TemporaryDirectory() as root:
            store = PortableSecretStore(
                root,
                "correct horse battery staple",
                iterations=1000,
            )
            store.set("api_key", "sk-plain-secret")
            store.set("platform_token", "token-value")
            store.save()

            encrypted_path = Path(root) / "secrets.enc"
            encrypted = encrypted_path.read_text(encoding="utf-8")
            self.assertNotIn("sk-plain-secret", encrypted)
            self.assertNotIn("token-value", encrypted)

            reopened = PortableSecretStore(
                root,
                "correct horse battery staple",
            )
            self.assertEqual(
                reopened.get("api_key"),
                "sk-plain-secret",
            )
            self.assertEqual(
                reopened.get("platform_token"),
                "token-value",
            )

    def test_wrong_password_does_not_modify_existing_store(self):
        with tempfile.TemporaryDirectory() as root:
            store = PortableSecretStore(root, "right-password")
            store.set("api_key", "secret")
            store.save()
            path = Path(root) / "secrets.enc"
            before = path.read_bytes()

            with self.assertRaises(PortableSecretsError):
                PortableSecretStore(root, "wrong-password")

            self.assertEqual(path.read_bytes(), before)

    def test_fallback_credentials_are_imported_once(self):
        with tempfile.TemporaryDirectory() as root:
            calls = []

            def fallback_get(username):
                calls.append(username)
                return "legacy-secret" if username == "api_key" else ""

            store = PortableSecretStore(
                root,
                "portable-password",
                iterations=1000,
                fallback_get=fallback_get,
            )
            self.assertEqual(store.get("api_key"), "legacy-secret")
            self.assertEqual(store.get("api_key"), "legacy-secret")
            self.assertEqual(calls, ["api_key"])

            reopened = PortableSecretStore(
                root,
                "portable-password",
            )
            self.assertEqual(reopened.get("api_key"), "legacy-secret")


if __name__ == "__main__":
    unittest.main()
