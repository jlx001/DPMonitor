"""
Build script — packaging DeepSeek Monitor into a single Windows executable.
Usage: python build.py
"""
import argparse
import os
import subprocess
import sys

APP_VERSION = "1.1.1"
VERSION_FILE = "version_info.txt"
EXE_NAME = "DeepSeekMonitor-{}".format(APP_VERSION)


def _write_version_info(base):
    parts = APP_VERSION.split(".")
    while len(parts) < 4:
        parts.append("0")
    filevers = tuple(int(part) for part in parts[:4])
    version_text = ".".join(str(part) for part in filevers)
    path = os.path.join(base, VERSION_FILE)
    content = (
        "VSVersionInfo(\n"
        "  ffi=FixedFileInfo(\n"
        "    filevers={},\n"
        "    prodvers={},\n"
        "    mask=0x3f,\n"
        "    flags=0x0,\n"
        "    OS=0x40004,\n"
        "    fileType=0x1,\n"
        "    subtype=0x0,\n"
        "    date=(0, 0)\n"
        "  ),\n"
        "  kids=[\n"
        "    StringFileInfo([\n"
        "      StringTable(\n"
        "        '080404b0',\n"
        "        [StringStruct('CompanyName', 'DeepSeek Monitor'),\n"
        "         StringStruct('FileDescription', "
        "'DeepSeek Monitor Usage Monitor'),\n"
        "         StringStruct('FileVersion', '{}'),\n"
        "         StringStruct('InternalName', 'DeepSeekMonitor'),\n"
        "         StringStruct('OriginalFilename', '{}.exe'),\n"
        "         StringStruct('ProductName', 'DeepSeek Monitor'),\n"
        "         StringStruct('ProductVersion', '{}')])\n"
        "    ]),\n"
        "    VarFileInfo([VarStruct('Translation', [2052, 1200])])\n"
        "  ]\n"
        ")\n"
    ).format(filevers, filevers, version_text, EXE_NAME, version_text)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
    return path


def build(output_root=None):
    base = os.path.dirname(os.path.abspath(__file__))
    version_info = _write_version_info(base)
    output_root = os.path.abspath(output_root or os.path.join(base, "dist"))
    dist_path = os.path.join(output_root, "dist")
    work_path = os.path.join(output_root, "work")
    os.makedirs(dist_path, exist_ok=True)

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onedir", "--windowed",
        "--noconfirm",
        "--distpath", dist_path,
        "--workpath", work_path,
        "--specpath", output_root,
        "--name", EXE_NAME,
        "--version-file", version_info,
        "--add-data", f"{os.path.join(base, 'web')};web",
        "--hidden-import", "keyring.backends.Windows",
        "--hidden-import", "keyring.backends.win_cred",
        "--hidden-import", "pystray._win32",
        "--hidden-import", "ctypes",
        "--hidden-import", "_ctypes",
        "--hidden-import", "json",
        "--hidden-import", "requests",
        "--hidden-import", "webview",
        "--hidden-import", "PIL._imaging",
        "--hidden-import", "win32ctypes.core",
        "--hidden-import", "router.gateway",
        "--hidden-import", "router.sk_pool",
        "--hidden-import", "router.conversation",
        "--hidden-import", "router.usage_store",
        "--hidden-import", "router.notifier",
        "--hidden-import", "router.upstream",
        "--hidden-import", "codex_sync",
        "--hidden-import", "codex_db_sync",
        "--hidden-import", "codex_integration",
        "--hidden-import", "dev_environment",
        "--hidden-import", "dev_git_sync",
        "--hidden-import", "dev_ipc",
        "--hidden-import", "dev_mappings",
        "--hidden-import", "process_control",
        "--hidden-import", "vscode_profiles",
        "--hidden-import", "usage_snapshot",
        "--hidden-import", "win32com.client",
        "--hidden-import", "win32timezone",
        "--hidden-import", "win32api",
        "--hidden-import", "win32con",
        "--hidden-import", "win32file",
        "--hidden-import", "win32gui",
        "--hidden-import", "win32pipe",
        "--hidden-import", "win32process",
        "--hidden-import", "win32security",
        "--hidden-import", "pywintypes",
        "--hidden-import", "sqlite3",
        os.path.join(base, "main.py"),
    ]
    script_path = cmd.pop()
    conda_bin = os.path.join(sys.prefix, "Library", "bin")
    runtime_dlls = (
        "libssl-3-x64.dll",
        "libcrypto-3-x64.dll",
        "sqlite3.dll",
        "ffi.dll",
        "libexpat.dll",
        "liblzma.dll",
        "libbz2.dll",
        "libmpdec-4.dll",
    )
    for dll_name in runtime_dlls:
        dll_path = os.path.join(conda_bin, dll_name)
        if os.path.isfile(dll_path):
            cmd.extend(["--add-binary", dll_path + ";."])
    cmd.append(script_path)

    print("Building DeepSeekMonitor.exe ...")
    subprocess.check_call(cmd)
    print("\nDone! Output: {}\\{}".format(dist_path, EXE_NAME))

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-root")
    arguments = parser.parse_args()
    build(arguments.output_root)
