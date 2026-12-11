"""Locate and modify the Codex config.toml to route through the gateway."""
import glob
import os
import re
import shutil

from router import upstream

GATEWAY_TOKEN = "sk-local-gateway"
DEFAULT_PROVIDER = upstream.DEFAULT_PROVIDER_NAME
_SAFE_PROVIDER = re.compile(r"^[A-Za-z0-9_.-]+$")
ORIGINAL_BACKUP_SUFFIX = ".bak-gateway-original"


def provider_name(name=None):
    """Validate a provider id; fall back to the built-in default."""
    text = str(name or "").strip() or DEFAULT_PROVIDER
    return text if _SAFE_PROVIDER.match(text) else DEFAULT_PROVIDER


def section_header(name=None):
    return "[model_providers.{}]".format(provider_name(name))


def find_config_path():
    codex_home = os.environ.get("CODEX_HOME") or os.path.join(
        os.path.expanduser("~"), ".codex")
    return os.path.join(codex_home, "config.toml")


def original_backup_path(config_path):
    return config_path + ORIGINAL_BACKUP_SUFFIX


def status(config_path=None, provider=None):
    path = config_path or find_config_path()
    name = provider_name(provider)
    result = {"exists": os.path.exists(path), "mode": "missing",
              "base_url": None, "backup": None, "provider": name}
    if not result["exists"]:
        return result
    text = _read(path)
    section = _provider_section(text, name)
    base_url = _section_value(section, "base_url")
    result["base_url"] = base_url
    if base_url and ("127.0.0.1" in base_url or "localhost" in base_url):
        result["mode"] = "gateway"
    else:
        result["mode"] = "direct"
    result["backup"] = _restorable_backup(path, name)
    return result


def apply_gateway(config_path=None, port=8787, provider=None):
    path = config_path or find_config_path()
    name = provider_name(provider)
    _backup(path, name)
    text = _read(path)
    header = section_header(name)
    if _provider_section(text, name) is None:
        text = _append_section(text, port, name)
    else:
        text = _rewrite_section(text, port, name, header)
    _write(path, text)
    return status(path, provider=name)


def restore(config_path=None):
    path = config_path or find_config_path()
    backup = _restorable_backup(path)
    if backup is None:
        return False
    _write(path, _read(backup))
    return True


def _backup(path, provider=None):
    backup_path = original_backup_path(path)
    if os.path.exists(backup_path):
        return backup_path
    legacy_direct = _legacy_direct_backup(path, provider)
    if legacy_direct is not None:
        shutil.copyfile(legacy_direct, backup_path)
        return backup_path
    if status(path, provider=provider)["mode"] == "gateway":
        # The current file is already routed locally and is not a safe
        # source for the original direct configuration.
        return None
    shutil.copyfile(path, backup_path)
    return backup_path


def _restorable_backup(path, provider=None):
    backup_path = original_backup_path(path)
    if os.path.isfile(backup_path):
        return backup_path
    return _legacy_direct_backup(path, provider)


def _legacy_direct_backup(path, provider=None):
    pattern = os.path.join(os.path.dirname(path), "config.toml.bak-gateway-*")
    matches = [
        candidate for candidate in glob.glob(pattern)
        if candidate != original_backup_path(path)
    ]
    for candidate in sorted(matches, key=os.path.getmtime):
        try:
            text = _read(candidate)
        except OSError:
            continue
        section = _provider_section(text, provider)
        base_url = _section_value(section, "base_url") or ""
        if base_url and "127.0.0.1" not in base_url and "localhost" not in base_url:
            return candidate
    return None


def _provider_section(text, name):
    header = section_header(name)
    lines = text.splitlines(keepends=True)
    start = None
    for index, line in enumerate(lines):
        if line.strip() == header:
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].strip().startswith("["):
            end = index
            break
    return lines[start:end]


def _section_value(section_lines, key):
    if section_lines is None:
        return None
    pattern = re.compile(r"^{}\s*=\s*\"([^\"]*)\"".format(re.escape(key)))
    for line in section_lines:
        match = pattern.match(line.strip())
        if match:
            return match.group(1)
    return None


def _rewrite_section(text, port, name, header):
    lines = text.splitlines(keepends=True)
    start = None
    for index, line in enumerate(lines):
        if line.strip() == header:
            start = index
            break
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].strip().startswith("["):
            end = index
            break
    new_block = []
    replaced_url = False
    replaced_token = False
    for line in lines[start:end]:
        stripped = line.strip()
        if re.match(r"^base_url\s*=", stripped):
            new_block.append(
                'base_url = "http://127.0.0.1:{}/"\n'.format(port))
            replaced_url = True
        elif re.match(r"^experimental_bearer_token\s*=", stripped):
            new_block.append(
                'experimental_bearer_token = "{}"\n'.format(GATEWAY_TOKEN))
            replaced_token = True
        else:
            new_block.append(line)
    if not replaced_url:
        new_block.insert(
            1, 'base_url = "http://127.0.0.1:{}/"\n'.format(port))
    if not replaced_token:
        _insert_token_after_base_url(new_block)
    return ("".join(lines[:start]) + "".join(new_block)
            + "".join(lines[end:]))


def _insert_token_after_base_url(new_block):
    for index, line in enumerate(new_block):
        if line.strip().startswith("base_url"):
            new_block.insert(
                index + 1,
                'experimental_bearer_token = "{}"\n'.format(GATEWAY_TOKEN))
            return


def _append_section(text, port, name):
    block = (
        "\n" + section_header(name) + "\n"
        'name = "{}"\n'.format(name)
        + 'base_url = "http://127.0.0.1:{}/"\n'.format(port)
        + 'wire_api = "responses"\n'
        + 'experimental_bearer_token = "{}"\n'.format(GATEWAY_TOKEN)
    )
    if not text.endswith("\n"):
        text += "\n"
    return text + block


def _read(path):
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def _write(path, text):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)
