import json
import os
import subprocess
import sys

import keyring
import keyring.errors

import dev_mappings
from portable_secrets import PortableSecretStore
from router.usage_store import DEFAULT_PRICE_TABLE

APP_NAME = "DeepSeekMonitor"
KEYRING_SERVICE = "DeepSeekMonitor"
SK_KEY_MASK = "********"
AUTOSTART_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_SHORTCUT = APP_NAME + ".lnk"
CREATE_NO_WINDOW = 0x08000000
CONFIG_VERSION = 9

DEFAULT_CONFIG = {
    "refresh_interval_minutes": 10,
    "auto_start": False,
    "alert_enabled": False,
    "alert_balance_threshold": 10.0,
    "alert_daily_threshold": 50.0,
    "hidden_models": [],
    "_version": CONFIG_VERSION,
    "theme": "glass",
    "window_width": 400,
    "window_height": 680,
    "window_x": None,
    "window_y": None,
    "gateway_port": 8787,
    "conversation_cost_limit": 5.0,
    "balance_poll_minutes": 10,
    "use_system_proxy": False,
    "direct_interface": True,
    "direct_interface_ip": "",
    "upstream_base_url": "https://api.deepseek.com",
    "balance_path": "/user/balance",
    "platform_base_url": "https://platform.deepseek.com/api/v0",
    "codex_provider_name": "deepseek",
    "codex_sync_enabled": False,
    "codex_sync_dir": "",
    "codex_sync_auto": True,
    "codex_sync_interval_minutes": 15,
    "manual_next_sk_id": "",
    "dev_codex_home_target": r"E:\PortableDev\CodexHome",
    "dev_work_target": r"E:\PortableDev\Work",
    "dev_portable_root": r"E:\PortableDev",
    "dev_expected_volume_label": "办公",
    "dev_expected_volume_serial": "A211D7F1",
    "dev_project_root": r"D:\Code",
    "dev_vscode_workspaces": [],
    "dev_dependency_roots": [],
    "dev_start_mapapp": False,
    "dev_mapapp_path": "",
    "sk_pool": [],
    "price_table": DEFAULT_PRICE_TABLE,
}


def _config_dir():
    if sys.platform == "win32":
        portable_root = os.environ.get("YIERBUBU_PORTABLE_DATA")
        if portable_root:
            base = os.path.join(portable_root, "Roaming")
        else:
            base = os.environ.get("APPDATA", os.path.expanduser("~"))
    else:
        base = os.path.expanduser("~/.config")
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def _config_path():
    return os.path.join(_config_dir(), "config.json")


def _get_cred(username: str) -> str:
    try:
        cred = keyring.get_credential(KEYRING_SERVICE, username)
        return cred.password if cred else ""
    except keyring.errors.KeyringError:
        return ""


def _set_cred(username: str, password: str):
    try:
        keyring.set_password(KEYRING_SERVICE, username, password)
    except keyring.errors.KeyringError:
        pass


def _delete_cred(username: str):
    try:
        keyring.delete_password(KEYRING_SERVICE, username)
    except keyring.errors.PasswordDeleteError:
        pass


class Settings:

    def __init__(self):
        portable_root = os.environ.get("YIERBUBU_PORTABLE_DATA")
        self._portable_store = None
        if portable_root:
            password = os.environ.get(
                "YIERBUBU_PORTABLE_PASSWORD") or ""
            self._portable_store = PortableSecretStore(
                portable_root,
                password,
                fallback_get=_get_cred,
            )
        self._path = _config_path()
        self._ensure_defaults()
        self._migrate()

    def _credential_get(self, username):
        if self._portable_store is not None:
            return self._portable_store.get(username)
        return _get_cred(username)

    def _credential_set(self, username, value):
        if self._portable_store is not None:
            self._portable_store.set(username, value)
            self._portable_store.save()
            return
        _set_cred(username, value)

    def _credential_delete(self, username):
        if self._portable_store is not None:
            self._portable_store.delete(username)
            self._portable_store.save()
            return
        _delete_cred(username)

    def _ensure_defaults(self):
        if not os.path.exists(self._path):
            self._write(DEFAULT_CONFIG.copy())

    def _migrate(self):
        """Fill in keys added after this config file was written."""
        data = self._read()
        before = dict(data)
        if data.get("_version", 0) < 8:
            legacy_workspace = data.pop("dev_vscode_workspace", "")
            if "dev_vscode_workspaces" not in data:
                data["dev_vscode_workspaces"] = (
                    [legacy_workspace] if legacy_workspace else []
                )
        if data.get("_version", 0) < 3:
            data["price_table"] = DEFAULT_PRICE_TABLE
        if "dev_mappings" not in data:
            data["dev_mappings"] = (
                dev_mappings.migrate_legacy_mappings(data))
        for key, value in DEFAULT_CONFIG.items():
            data.setdefault(key, value)
        data["_version"] = CONFIG_VERSION
        if data != before:
            self._write(data)

    def _read(self):
        with open(self._path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _write(self, data):
        temporary = "{}.{}.tmp".format(self._path, os.getpid())
        try:
            with open(temporary, "w", encoding="utf-8", newline="\n") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, self._path)
        finally:
            if os.path.exists(temporary):
                try:
                    os.remove(temporary)
                except OSError:
                    pass

    def get_dev_mappings(self):
        return [
            dev_mappings.MappingSpec.from_dict(item).as_dict()
            for item in (self.get("dev_mappings") or [])
        ]

    def set_dev_mappings(self, items):
        normalized = [
            dev_mappings.MappingSpec.from_dict(item).as_dict()
            for item in (items or [])
        ]
        errors = dev_mappings.validate_mappings(normalized)
        if errors:
            raise ValueError(errors[0]["message"])
        self.set("dev_mappings", normalized)

    # --- API Key ---
    def get_api_key(self):
        return self._credential_get("api_key")

    def set_api_key(self, key: str):
        if key:
            self._credential_set("api_key", key)
        else:
            self._credential_delete("api_key")

    # --- Platform Token ---
    def get_platform_token(self):
        return self._credential_get("platform_token")

    def set_platform_token(self, token: str):
        if token:
            self._credential_set("platform_token", token)
        else:
            self._credential_delete("platform_token")

    # --- Platform Cookie ---
    def get_platform_cookie(self):
        return self._credential_get("platform_cookie")

    def set_platform_cookie(self, cookie: str):
        if cookie:
            self._credential_set("platform_cookie", cookie)
        else:
            self._credential_delete("platform_cookie")

    # --- SK pool ---
    def get_sk_pool(self):
        pool = self.get("sk_pool") or []
        result = []
        for entry in pool:
            item = dict(entry)
            item["api_key"] = self._credential_get(
                "sk_pool:{}".format(item.get("id", "")))
            result.append(item)
        return result

    def save_sk_pool(self, entries):
        previous_ids = {
            entry.get("id")
            for entry in (self.get("sk_pool") or [])
        }
        safe = []
        for entry in entries:
            item = dict(entry)
            raw_key = item.pop("api_key", "") or ""
            sk_id = item.get("id", "")
            if raw_key and raw_key != SK_KEY_MASK:
                self._credential_set(
                    "sk_pool:{}".format(sk_id), raw_key)
            safe.append(item)
        current_ids = {entry.get("id") for entry in safe}
        for removed_id in previous_ids - current_ids:
            self._credential_delete(
                "sk_pool:{}".format(removed_id))
        self.set("sk_pool", safe)

    # --- General settings ---
    def get(self, key: str):
        data = self._read()
        return data.get(key, DEFAULT_CONFIG.get(key))

    def set(self, key: str, value):
        data = self._read()
        data[key] = value
        self._write(data)

    def get_all(self):
        data = self._read()
        data["api_key"] = self.get_api_key()
        data["platform_token"] = self.get_platform_token()
        data["platform_cookie"] = self.get_platform_cookie()
        return data

    def save_all(self, new_data: dict):
        api_key = new_data.pop("api_key", None)
        platform_token = new_data.pop("platform_token", None)
        platform_cookie = new_data.pop("platform_cookie", None)
        if api_key is not None:
            self.set_api_key(api_key)
        if platform_token is not None:
            self.set_platform_token(platform_token)
        if platform_cookie is not None:
            self.set_platform_cookie(platform_cookie)
        new_data.pop("auto_start", None)
        current = self._read()
        current.update(new_data)
        self._write(current)
        return True

    # --- Auto-start ---
    @staticmethod
    def _auto_start_target():
        """Executable and arguments that launch this build."""
        if getattr(sys, "frozen", False):
            return sys.executable, ""
        project_root = os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))
        return sys.executable, os.path.join(project_root, "main.py")

    @classmethod
    def _auto_start_command(cls):
        target, arguments = cls._auto_start_target()
        if arguments:
            return '"{}" "{}"'.format(target, arguments)
        return '"{}"'.format(target)

    @staticmethod
    def _startup_shortcut_path():
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        folder = os.path.join(base, "Microsoft", "Windows", "Start Menu",
                              "Programs", "Startup")
        return os.path.join(folder, AUTOSTART_SHORTCUT)

    @staticmethod
    def _powershell_quote(text: str) -> str:
        return "'" + str(text).replace("'", "''") + "'"

    @staticmethod
    def _powershell_path() -> str:
        shell = os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"), "System32",
            "WindowsPowerShell", "v1.0", "powershell.exe")
        return shell if os.path.exists(shell) else "powershell.exe"

    def _sync_startup_shortcut(self) -> str:
        """Point the Startup shortcut at this build.

        Returns "unchanged", "updated" or "failed" so the caller can report
        a version change without spawning PowerShell twice.
        """
        target, arguments = self._auto_start_target()
        shortcut = self._startup_shortcut_path()
        if not os.path.isdir(os.path.dirname(shortcut)):
            return "failed"
        script = (
            "$ws = New-Object -ComObject WScript.Shell;"
            "$lnk = $ws.CreateShortcut({shortcut});"
            "$before = $lnk.TargetPath + '|' + $lnk.Arguments;"
            "$lnk.TargetPath = {target};"
            "$lnk.Arguments = {arguments};"
            "$lnk.WorkingDirectory = {workdir};"
            "$lnk.Save();"
            "$after = $ws.CreateShortcut({shortcut}).TargetPath;"
            "if ($after -ne {target}) {{ 'failed' }} "
            "elseif ($before -eq {expected}) {{ 'unchanged' }} "
            "else {{ 'updated' }}"
        ).format(
            shortcut=self._powershell_quote(shortcut),
            target=self._powershell_quote(target),
            arguments=self._powershell_quote(arguments),
            workdir=self._powershell_quote(
                os.path.dirname(arguments or target)),
            expected=self._powershell_quote(
                "{}|{}".format(target, arguments)),
        )
        try:
            completed = subprocess.run(
                [self._powershell_path(), "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-Command", script],
                timeout=30, creationflags=CREATE_NO_WINDOW,
                capture_output=True, text=True)
        except (OSError, subprocess.SubprocessError):
            return "failed"
        lines = [line.strip() for line in (completed.stdout or "").splitlines()
                 if line.strip()]
        return lines[-1] if lines else "failed"

    def _remove_startup_shortcut(self):
        try:
            os.remove(self._startup_shortcut_path())
        except OSError:
            pass

    @staticmethod
    def _read_auto_start():
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                AUTOSTART_KEY_PATH, 0,
                                winreg.KEY_READ) as key:
                value, _ = winreg.QueryValueEx(key, APP_NAME)
                return value
        except FileNotFoundError:
            return None

    @staticmethod
    def _write_auto_start(command: str):
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,
                                AUTOSTART_KEY_PATH, 0,
                                winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)

    @staticmethod
    def _remove_auto_start():
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                AUTOSTART_KEY_PATH, 0,
                                winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, APP_NAME)
        except FileNotFoundError:
            pass

    def sync_auto_start(self):
        """Repoint both logon triggers at this build's executable."""
        if not self.get("auto_start"):
            return False
        command = self._auto_start_command()
        changed = False
        # A source-tree run must not replace a working frozen entry, so only
        # a frozen build or a dangling entry rewrites the Run value.
        try:
            current = self._read_auto_start()
            if current != command and (
                    getattr(sys, "frozen", False)
                    or self._is_dangling_command(current)):
                self._write_auto_start(command)
                current = command
                changed = True
        except OSError:
            return changed
        if current == command:
            if self._sync_startup_shortcut() == "updated":
                changed = True
        return changed

    @staticmethod
    def _is_dangling_command(command) -> bool:
        """True when a registered command points at a deleted file."""
        if not command:
            return True
        text = str(command).strip()
        if text.startswith('"'):
            target = text[1:].split('"', 1)[0]
        else:
            target = text.split(" ", 1)[0]
        return not os.path.exists(target)

    def auto_start_status(self) -> dict:
        """Current logon-trigger state, for the settings panel."""
        command = self._auto_start_command()
        target, _ = self._auto_start_target()
        try:
            registry_command = self._read_auto_start()
        except OSError:
            registry_command = None
        shortcut = self._startup_shortcut_path()
        return {
            "enabled": bool(self.get("auto_start")),
            "command": command,
            "target_exists": os.path.exists(target),
            "registry_command": registry_command,
            "registry_ok": registry_command == command,
            "shortcut_path": shortcut,
            "shortcut_ok": os.path.exists(shortcut),
        }

    def set_auto_start(self, enable: bool):
        """Register or remove both logon triggers, verifying the write."""
        if enable:
            command = self._auto_start_command()
            self._write_auto_start(command)
            if self._read_auto_start() == command:
                self._sync_startup_shortcut()
        else:
            self._remove_auto_start()
            self._remove_startup_shortcut()
        self.set("auto_start", enable)
        return self.auto_start_status()

    def remove_legacy_auto_start(self):
        """Remove logon entries owned by releases before pet-managed startup."""
        self._remove_auto_start()
        self._remove_startup_shortcut()
        if self.get("auto_start"):
            self.set("auto_start", False)
        return {
            "enabled": False,
            "managed_by": "YIERBUBU",
            "registry_ok": False,
            "shortcut_ok": False,
        }
