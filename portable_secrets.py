"""Password-encrypted credential storage for the portable build."""
import base64
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC


STORE_VERSION = 1
DEFAULT_ITERATIONS = 600_000
AAD = b"YIERBUBU_PORTABLE_SECRETS_V1"


class PortableSecretsError(ValueError):
    """The portable password or encrypted store is invalid."""


def _encode(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _decode(value: str) -> bytes:
    return base64.b64decode(str(value), validate=True)


def _derive_key(password: str, salt: bytes, iterations: int) -> bytes:
    if not password:
        raise PortableSecretsError("便携模式主密码不能为空")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(password.encode("utf-8"))


class PortableSecretStore:
    """Encrypted username-to-secret map stored beside the portable build."""

    def __init__(self, root, password, iterations=DEFAULT_ITERATIONS,
                 fallback_get=None):
        self.root = os.path.abspath(str(root))
        self.path = os.path.join(self.root, "secrets.enc")
        self.password = str(password or "")
        self.iterations = int(iterations)
        self.fallback_get = fallback_get
        self.secrets = {}
        if os.path.isfile(self.path):
            self._load()
        else:
            if not self.password:
                raise PortableSecretsError("便携模式主密码不能为空")
            self.save()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                envelope = json.load(handle)
            iterations = int(envelope["iterations"])
            salt = _decode(envelope["salt"])
            nonce = _decode(envelope["nonce"])
            ciphertext = _decode(envelope["ciphertext"])
            key = _derive_key(self.password, salt, iterations)
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, AAD)
            value = json.loads(plaintext.decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("secret payload is not an object")
        except InvalidTag as exc:
            raise PortableSecretsError("便携模式主密码错误") from exc
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise PortableSecretsError(
                "便携密钥库损坏或格式无效") from exc
        self.iterations = iterations
        self.secrets = {
            str(username): str(secret)
            for username, secret in value.items()
        }

    def save(self):
        os.makedirs(self.root, exist_ok=True)
        salt = os.urandom(16)
        nonce = os.urandom(12)
        key = _derive_key(self.password, salt, self.iterations)
        plaintext = json.dumps(
            self.secrets,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        ciphertext = AESGCM(key).encrypt(nonce, plaintext, AAD)
        envelope = {
            "version": STORE_VERSION,
            "kdf": "pbkdf2-hmac-sha256",
            "iterations": self.iterations,
            "salt": _encode(salt),
            "nonce": _encode(nonce),
            "ciphertext": _encode(ciphertext),
        }
        temporary = self.path + ".tmp"
        with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(envelope, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)

    def get(self, username, default=""):
        username = str(username)
        if username in self.secrets:
            return self.secrets[username]
        if self.fallback_get is not None:
            value = self.fallback_get(username)
            if value:
                self.secrets[username] = str(value)
                self.save()
                return self.secrets[username]
        return default

    def set(self, username, secret):
        self.secrets[str(username)] = str(secret)

    def delete(self, username):
        self.secrets.pop(str(username), None)
