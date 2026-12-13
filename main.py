"""
DeepSeek API Usage Monitor — system tray + dual-theme popup.
"""
import json, os, shutil, sys, threading, ctypes, datetime, time
from ctypes import wintypes

import webview, pystray
from PIL import Image, ImageDraw

import app_lifecycle
from config.settings import APP_NAME
from config.settings import Settings
from config.settings import SK_KEY_MASK
from api.deepseek import DeepSeekPlatform
from api.deepseek import fetch_balance
import codex_integration
import codex_sync
import dev_environment
import dev_git_sync
import dev_ipc
import dev_mappings
import dev_runtime
import process_control
import vscode_profiles
import window_presentation
from portable_secrets import PortableSecretsError
from usage_snapshot import build_usage_snapshot
from router import conversation, gateway as gateway_mod, notifier
from router import net_policy, sk_pool, upstream, usage_store

# ---------------------------------------------------------------------------
# Logging (no sensitive data)
# ---------------------------------------------------------------------------
def _log_path() -> str:
    """Keep logs beside the config so they survive temp-dir cleanup."""
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    directory = os.path.join(base, APP_NAME)
    try:
        os.makedirs(directory, exist_ok=True)
        return os.path.join(directory, "app.log")
    except OSError:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "app.log")


LOG_PATH = _log_path()


def log(msg: str):
    now = datetime.datetime.now().strftime("%H:%M:%S")
    line = f"[{now}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except:
        pass


log("=== App started ===")


_singleton_handle = None


def _acquire_single_instance() -> bool:
    """Hold a session mutex so duplicated logon triggers cannot stack."""
    global _singleton_handle
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False,
                                   "Local\\DeepSeekMonitor.Singleton")
    if not handle:
        return True
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return False
    _singleton_handle = handle
    return True


def _wait_for_singleton(timeout_seconds: float = 8.0) -> bool:
    """Retry because a just terminated build may still hold the mutex."""
    deadline = time.time() + timeout_seconds
    while True:
        if _acquire_single_instance():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.2)

# ---------------------------------------------------------------------------
# Win32
# ---------------------------------------------------------------------------
class _Accent(ctypes.Structure):
    _fields_ = [("s", ctypes.c_uint), ("f", ctypes.c_uint),
                ("c", ctypes.c_uint), ("a", ctypes.c_uint)]

class _Wca(ctypes.Structure):
    _fields_ = [("a", ctypes.c_int), ("d", ctypes.POINTER(_Accent)),
                ("s", ctypes.c_size_t)]

u32 = ctypes.windll.user32


def find_hwnd():
    return u32.FindWindowW(None, "DeepSeek Monitor")


def _apply_taskbar_visibility():
    window_presentation.hide_taskbar_button(find_hwnd())


def _show_window(panel_script=""):
    global _visible
    if _window is None:
        return False
    _window.show()
    _visible = True
    _apply_taskbar_visibility()
    threading.Timer(0.3, apply_acrylic).start()
    if panel_script:
        _window.evaluate_js(panel_script)
    return True


def apply_acrylic():
    hwnd = find_hwnd()
    if not hwnd:
        return
    try:
        a = _Accent(); a.s = 4; a.f = 2
        d = _Wca(); d.a = 19; d.s = ctypes.sizeof(a); d.d = ctypes.pointer(a)
        u32.SetWindowCompositionAttribute(wintypes.HWND(hwnd), ctypes.pointer(d))
    except Exception as e:
        log(f"Acrylic error: {e}")


def apply_shadow():
    """Enable native drop shadow on the window."""
    hwnd = find_hwnd()
    if not hwnd:
        return
    try:
        # Get current GWL_STYLE
        style = u32.GetWindowLongW(wintypes.HWND(hwnd), -20)  # GWL_EXSTYLE
        # Add WS_EX_NOREDIRECTIONBITMAP for layered windows
        style |= 0x00080000  # CS_DROPSHADOW
        u32.SetClassLongW(wintypes.HWND(hwnd), -26, style)  # GCL_STYLE
    except Exception:
        pass  # Non-critical


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
_settings = None
_api = None
_window = None
_visible = True
_background_mode = False
_gateway = None
_pool = None
_conversations = None
_usage_store = None
_ipc_server = None
_notifier = notifier.Notifier()
_balances = {}
_balance_lock = threading.Lock()


def initialize_settings(settings_factory=Settings, error_handler=None):
    try:
        return settings_factory(), ""
    except PortableSecretsError as exc:
        message = str(exc)
        if error_handler is not None:
            error_handler(message)
        return None, message


_settings, _settings_error = initialize_settings()


def _show_startup_error(message):
    try:
        ctypes.windll.user32.MessageBoxW(
            0,
            str(message),
            "YIERBUBU 便携模式",
            0x10,
        )
    except Exception:
        pass


def _managed_autostart_status():
    return {
        "enabled": False,
        "managed_by": "YIERBUBU",
        "registry_ok": False,
        "shortcut_ok": False,
    }


# ---------------------------------------------------------------------------
# Multi-SK gateway
# ---------------------------------------------------------------------------
def _get_price_table():
    return _settings.get("price_table") or usage_store.DEFAULT_PRICE_TABLE


def _apply_net_policy():
    """Apply the saved egress policy and log the chosen source address."""
    net_policy.configure(
        enabled=bool(_settings.get("use_system_proxy")),
        direct_interface=bool(_settings.get("direct_interface")),
        interface_ip=_settings.get("direct_interface_ip") or "",
    )
    log("Egress: system_proxy={} direct_interface={} source={}".format(
        net_policy.use_system_proxy(),
        net_policy.direct_interface_enabled(),
        net_policy.physical_ip() or "system-default"))


def _rebuild_pool():
    global _pool
    entries = _settings.get_sk_pool()
    default_upstream = _settings.get("upstream_base_url") or \
        upstream.DEFAULT_BASE_URL
    default_balance = _settings.get("balance_path") or \
        upstream.DEFAULT_BALANCE_PATH
    configs = []
    keys = {}
    for entry in entries:
        sk_id = entry.get("id", "")
        if not sk_id:
            continue
        configs.append(sk_pool.SKConfig(
            id=sk_id,
            name=entry.get("name", sk_id),
            weight=max(int(entry.get("weight", 1) or 1), 1),
            daily_cost_cap=float(entry.get("daily_cost_cap", 0) or 0),
            monthly_cost_cap=float(entry.get("monthly_cost_cap", 0) or 0),
            time_windows=list(entry.get("time_windows") or []),
            is_default=bool(entry.get("is_default", False)),
            is_platform=bool(entry.get("is_platform", False)),
            enabled=bool(entry.get("enabled", True)),
            base_url=(entry.get("base_url") or "").strip() or default_upstream,
            balance_path=(entry.get("balance_path") or "").strip()
            or default_balance,
        ))
        keys[sk_id] = entry.get("api_key", "")
    _pool = sk_pool.SKPool(
        configs,
        _usage_store,
        manual_next_sk_id=_settings.get("manual_next_sk_id") or "",
    )
    for sk in _pool.all():
        sk.api_key = keys.get(sk.cfg.id, "")
        cached = _balances.get(sk.cfg.id)
        if cached is not None:
            sk.balance = cached["balance"]
            sk.is_available = cached["is_available"]


def _default_endpoint():
    """Gateway-wide upstream from settings; bad values fall back."""
    configured = _settings.get("upstream_base_url") or upstream.DEFAULT_BASE_URL
    try:
        return upstream.parse_base_url(configured)
    except ValueError as exc:
        log("Invalid upstream base url {}: {}".format(configured, exc))
        return upstream.parse_base_url(upstream.DEFAULT_BASE_URL)


def _build_state():
    global _conversations
    _rebuild_pool()
    if _conversations is None:
        _conversations = conversation.ConversationStore(_pool, _usage_store)
    else:
        _conversations.set_pool(_pool)
    endpoint = _default_endpoint()
    return gateway_mod.GatewayState(
        pool=_pool,
        conversations=_conversations,
        usage=_usage_store,
        notifier=_notifier,
        upstream_host=endpoint.host,
        upstream_port=endpoint.port,
        upstream_scheme=endpoint.scheme,
        upstream_base_path=endpoint.base_path,
        conversation_cost_limit=float(
            _settings.get("conversation_cost_limit") or 5.0),
    )


def _start_gateway():
    global _gateway, _usage_store
    if _gateway is not None:
        return
    _usage_store = usage_store.UsageStore(price_table=_get_price_table())
    _usage_store.set_change_callback(_publish_usage)
    state = _build_state()
    base_port = int(_settings.get("gateway_port") or 8787)
    last_error = None
    for port in range(base_port, base_port + 10):
        try:
            _gateway = gateway_mod.Gateway(state, port=port)
            _gateway.start()
            log(f"Gateway started on 127.0.0.1:{_gateway.port}")
            _publish_usage()
            return
        except OSError as exc:
            last_error = exc
            continue
    log(f"Gateway start failed: {last_error}")


def _refresh_balances():
    if _pool is None:
        return
    for sk in _pool.all():
        if not sk.api_key:
            continue
        try:
            result = fetch_balance(sk.api_key,
                                   base_url=sk.cfg.base_url,
                                   balance_path=sk.cfg.balance_path)
        except Exception as exc:
            log(f"Balance fetch error for {sk.cfg.id}: {exc}")
            continue
        if result is None:
            log(f"Balance fetch failed for {sk.cfg.id}")
            continue
        with _balance_lock:
            _balances[sk.cfg.id] = result
            _pool.set_balance(
                sk.cfg.id, result["balance"], result["is_available"])
    _publish_usage()


def _balance_worker():
    while True:
        _refresh_balances()
        interval_minutes = max(
            int(_settings.get("balance_poll_minutes") or 10), 1)
        time.sleep(interval_minutes * 60)


def _kick_balance_refresh():
    thread = threading.Thread(target=_refresh_balances, daemon=True)
    thread.start()


_sync_last_run = 0.0


def _run_sync_once():
    """Merge the Codex home with the configured folder; log the outcome."""
    engine = _sync_engine()
    result = engine.merge()
    db = result.get("db") or {}
    db_import = sum(int((item or {}).get("imported") or 0) for item in db.values())
    db_push = sum(int((item or {}).get("pushed") or 0) for item in db.values())
    log("Codex auto sync: pushed={} pulled={} merged={} removed={} "
        "conflicts={} errors={} db_import={} db_push={}".format(
            result.get("pushed", 0), result.get("pulled", 0),
            result.get("merged", 0), result.get("removed", 0),
            len(result.get("conflicts") or []),
            len(result.get("errors") or []), db_import, db_push))
    if result.get("conflicts"):
        _notifier.notify(
            "sync_conflict",
            "同步出现 {} 个冲突文件，旧版本已存入 conflicts/".format(
                len(result["conflicts"])), sk_id="")


def _sync_worker():
    global _sync_last_run
    while True:
        time.sleep(30)
        try:
            if not _settings.get("codex_sync_enabled"):
                continue
            if not _settings.get("codex_sync_auto"):
                continue
            directory = _settings.get("codex_sync_dir") or ""
            if not directory or not os.path.isdir(directory):
                continue
            interval = max(int(
                _settings.get("codex_sync_interval_minutes") or 15), 1) * 60
            if time.time() - _sync_last_run < interval:
                continue
            _sync_last_run = time.time()
            _run_sync_once()
        except Exception as exc:
            log("Codex auto sync error: {}".format(exc))


def _register_notifier(tray_icon):
    def tray_sink(kind, message, sk_id):
        try:
            tray_icon.notify(message, title="DeepSeek Monitor")
        except Exception as exc:
            log(f"Tray notify error: {exc}")

    def panel_sink(kind, message, sk_id):
        if _window is None:
            return
        try:
            _window.evaluate_js(
                "try{if(window._onNotify)_onNotify("
                + json.dumps({"kind": kind, "message": message,
                              "sk_id": sk_id})
                + ")}catch(e){}")
        except Exception:
            pass

    _notifier.add_sink(tray_sink)
    _notifier.add_sink(panel_sink)


def _get_platform():
    global _api
    token = (_settings.get_platform_token() or "").replace("Bearer ", "").strip()
    cookie = _settings.get_platform_cookie()
    base_url = _settings.get("platform_base_url") or \
        upstream.DEFAULT_PLATFORM_BASE_URL
    if token and (_api is None
                  or getattr(_api, 'token', None) != token
                  or getattr(_api, 'base_url', None) != base_url.rstrip("/")):
        _api = DeepSeekPlatform(token, cookie, base_url=base_url)
    return _api if token else None


def _provider_name():
    return codex_integration.provider_name(
        _settings.get("codex_provider_name"))


def _normalize_path(path, fallback):
    """Balance paths are request paths, so they always start with a slash."""
    text = str(path or "").strip() or fallback
    return text if text.startswith("/") else "/" + text


def _sync_engine():
    return codex_sync.SyncEngine(
        sync_dir=_settings.get("codex_sync_dir") or "",
        state_path=codex_sync.default_state_path())


def _expand_path(path):
    return os.path.expanduser(os.path.expandvars(str(path or "").strip()))


def _dev_path_specs():
    portable_root = _expand_path(
        _settings.get("dev_portable_root") or r"E:\PortableDev")
    common = {
        "portable_root": portable_root,
        "expected_label": str(
            _settings.get("dev_expected_volume_label") or ""),
        "expected_serial": str(
            _settings.get("dev_expected_volume_serial") or ""),
    }
    return [
        dev_environment.PathSpec(
            field=mapping.id,
            source=mapping.source,
            target=mapping.target,
            portable_root=portable_root,
            **{
                "expected_label": common["expected_label"],
                "expected_serial": common["expected_serial"],
            },
        )
        for mapping in _dev_mapping_specs()
        if mapping.strategy == dev_mappings.STRATEGY_JUNCTION
    ]


def _dev_mapping_specs():
    raw_items = _settings.get("dev_mappings") or []
    if not isinstance(raw_items, list):
        raw_items = []
    if not raw_items:
        all_config = _settings.get_all()
        if not isinstance(all_config, dict):
            all_config = {}
        for key in (
                "dev_portable_root",
                "dev_codex_home_target",
                "dev_work_target",
                "dev_vscode_workspaces",
                "dev_dependency_roots"):
            if key not in all_config:
                all_config[key] = _settings.get(key)
        raw_items = dev_mappings.migrate_legacy_mappings(all_config)
    return [
        dev_mappings.MappingSpec.from_dict(item)
        for item in raw_items
    ]


def _dev_junction_mappings():
    return [
        mapping for mapping in _dev_mapping_specs()
        if mapping.enabled
        and mapping.strategy == dev_mappings.STRATEGY_JUNCTION
    ]


def _dev_git_mappings():
    return [
        mapping for mapping in _dev_mapping_specs()
        if mapping.enabled
        and mapping.strategy == dev_mappings.STRATEGY_GIT_SYNC
        and mapping.source_mode == dev_mappings.SOURCE_MODE_PATH
    ]


def _known_mapping_processes(path):
    processes = process_control.list_windows_processes()
    rules, _mapapp_rule = Bridge()._build_dev_rules()
    return process_control.select_processes(processes, rules)


def _release_mapping_processes(path):
    return process_control.release_known_path_processes(
        path,
        known_processes=_known_mapping_processes(path),
    )


def _usage_runtime_status():
    if _pool is None:
        return {}
    result = {}
    now = time.time()
    for sk in _pool.all():
        result[sk.cfg.id] = {
            "balance": sk.balance,
            "is_available": sk.is_available,
            "suspended": sk.suspended_until > now,
        }
    return result


def _usage_snapshot():
    return build_usage_snapshot(
        _settings.get_sk_pool(),
        _usage_store,
        gateway_running=_gateway is not None,
        gateway_port=_gateway.port if _gateway is not None else None,
        manual_next_sk_id=_settings.get("manual_next_sk_id") or "",
        runtime_status=_usage_runtime_status(),
    )


def _publish_usage():
    if _ipc_server is not None:
        try:
            _ipc_server.publish_usage(_usage_snapshot())
        except Exception as exc:
            log("Usage publish error: {}".format(exc))


def _make_icon():
    s = 64
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([4, 4, s - 4, s - 4], fill="#4F6BED")
    d.ellipse([15, 15, s - 15, s - 15], outline="#FFFFFF", width=3)
    d.ellipse([24, 24, s - 24, s - 24], fill="#FFFFFF")
    return img


# ---------------------------------------------------------------------------
# Bridge
# ---------------------------------------------------------------------------
class Bridge:
    _event_publisher = None

    def set_event_publisher(self, publisher):
        self._event_publisher = publisher

    def _publish_dev_progress(self, operation, step, index, total,
                              status, label, message):
        publisher = self._event_publisher
        if publisher is None:
            return
        publisher("dev_operation_progress", {
            "operation": operation,
            "step": step,
            "index": index,
            "total": total,
            "status": status,
            "label": label,
            "message": message,
        })

    def log_js(self, message):
        log("JS: {}".format(message))
        return True

    def get_usage_data(self):
        platform = _get_platform()
        if not platform:
            return {"error": "no_token"}
        try:
            result = platform.get_all_usage()
            u = result.get("usage", {})
            log(f"Data OK: models={list(u.get('models',{}).keys())}, days={len(u.get('daily_breakdown',[]))}")
            return result
        except Exception as e:
            log(f"Data error: {e}")
            return {"error": str(e)}

    def get_settings(self):
        return _settings.get_all()

    def save_settings(self, raw: str):
        global _api
        data = json.loads(raw)
        try:
            if "upstream_base_url" in data:
                data["upstream_base_url"] = upstream.normalize_base_url(
                    data["upstream_base_url"],
                    fallback=upstream.DEFAULT_BASE_URL)
            if "platform_base_url" in data:
                data["platform_base_url"] = upstream.normalize_base_url(
                    data["platform_base_url"],
                    fallback=upstream.DEFAULT_PLATFORM_BASE_URL)
        except ValueError as exc:
            return {"success": False, "error": "地址无效：{}".format(exc)}
        if "balance_path" in data:
            data["balance_path"] = _normalize_path(
                data["balance_path"], upstream.DEFAULT_BALANCE_PATH)
        if "dev_mappings" in data:
            errors = dev_mappings.validate_mappings(
                data["dev_mappings"])
            if errors:
                return {
                    "success": False,
                    "error": errors[0].get("message")
                    or "路径映射配置无效",
                    "mapping_errors": errors,
                }
            data["dev_mappings"] = [
                dev_mappings.MappingSpec.from_dict(item).as_dict()
                for item in data["dev_mappings"]
            ]
        saved = _settings.save_all(data)
        _apply_net_policy()
        # 出口策略可能变化，丢弃缓存的平台客户端并刷新网关状态
        _api = None
        if _gateway is not None:
            _gateway.set_state(_build_state())
        _publish_usage()
        result = {"success": bool(saved),
                  "auto_start": _managed_autostart_status()}
        if not saved:
            log("Auto-start entry write failed")
            result["error"] = "开机自启写入失败"
        if _window:
            _window.evaluate_js(
                "try{if(window._onCfg)window._onCfg("
                + json.dumps(data) + ")}catch(e){}")
        return result

    def get_autostart_status(self):
        return _managed_autostart_status()

    def test_platform_token(self, token: str, cookie: str = ""):
        try:
            t = token.replace("Bearer ", "").strip()
            return {"valid": DeepSeekPlatform(t, cookie).test_connection()}
        except Exception:
            return {"valid": False}

    def open_settings(self):
        if _window:
            _window.evaluate_js("if(window.showPanel)showPanel('settings')")

    def hide_window(self):
        global _visible
        if _window:
            _window.hide()
            _visible = False

    def move_to(self, x: int, y: int):
        if _window:
            _window.move(x, y)
            now = datetime.datetime.now()
            if not hasattr(self, '_last_save') or (now - self._last_save).total_seconds() > 1:
                self._last_save = now
                _settings.set("window_x", x)
                _settings.set("window_y", y)

    def get_window_pos(self):
        sx = _settings.get("window_x") or 100
        sy = _settings.get("window_y") or 100
        return {"x": sx, "y": sy}

    def go_back_to_main(self):
        if _window:
            _window.evaluate_js("if(window.showPanel)showPanel('main')")

    def refresh_main(self):
        if _window:
            _window.evaluate_js(
                "if(window.showPanel)showPanel('main');"
                "if(window.refreshData)refreshData()")

    def get_gateway_status(self):
        return {
            "running": _gateway is not None,
            "port": _gateway.port if _gateway else None,
            "gateway_port": _settings.get("gateway_port"),
            "conversation_cost_limit": _settings.get(
                "conversation_cost_limit"),
            "balance_poll_minutes": _settings.get("balance_poll_minutes"),
            "price_table": _get_price_table(),
            "upstream_base_url": _settings.get("upstream_base_url"),
            "balance_path": _settings.get("balance_path"),
            "platform_base_url": _settings.get("platform_base_url"),
            "provider_name": _provider_name(),
            "codex": codex_integration.status(provider=_provider_name()),
        }

    def get_egress_status(self):
        return {
            "use_system_proxy": net_policy.use_system_proxy(),
            "direct_interface": net_policy.direct_interface_enabled(),
            "source_address": net_policy.physical_ip(),
            "system_proxy": net_policy.https_proxy_url() or "",
        }

    def get_sk_pool(self):
        try:
            result = []
            for entry in _settings.get_sk_pool():
                item = dict(entry)
                item["api_key"] = SK_KEY_MASK if item.get("api_key") else ""
                sk = _pool.get(item["id"]) if _pool else None
                item["balance"] = sk.balance if sk else None
                item["is_available"] = sk.is_available if sk else True
                item["suspended"] = bool(
                    sk and sk.suspended_until > time.time())
                item["is_platform"] = bool(item.get("is_platform", False))
                if _usage_store is not None:
                    item["today_cost"] = _usage_store.today_cost(item["id"])
                    item["month_cost"] = _usage_store.month_cost(item["id"])
                    daily = _usage_store.daily_stats(item["id"])
                    item["today_tokens"] = daily["tokens"]
                    item["today_requests"] = daily["requests"]
                else:
                    item["today_cost"] = 0
                    item["month_cost"] = 0
                    item["today_tokens"] = 0
                    item["today_requests"] = 0
                result.append(item)
            return result
        except Exception as exc:
            import traceback
            log("get_sk_pool error: {}\n{}".format(
                exc, traceback.format_exc()))
            raise

    def get_sk_daily_series(self, sk_id):
        if _usage_store is None:
            return []
        return _usage_store.daily_cost_series(sk_id, days=7)

    def get_sk_detail(self, sk_id):
        if _usage_store is None:
            return {}
        with _balance_lock:
            balance = dict(_balances.get(sk_id) or {})
        return {
            "balance": balance,
            "model_today": _usage_store.model_breakdown(sk_id, month=False),
            "model_month": _usage_store.model_breakdown(sk_id, month=True),
            "token_series": _usage_store.daily_token_series(sk_id, days=7),
            "conversations": _usage_store.conversations_by_sk(
                sk_id, limit=10),
        }

    def save_sk_pool(self, raw):
        entries = json.loads(raw)
        for entry in entries:
            base_url = (entry.get("base_url") or "").strip()
            if not base_url:
                continue
            try:
                upstream.parse_base_url(base_url)
            except ValueError as exc:
                return {"success": False,
                        "error": "SK {} 的上游地址无效：{}".format(
                            entry.get("name") or entry.get("id"), exc)}
            entry["balance_path"] = _normalize_path(
                entry.get("balance_path"), upstream.DEFAULT_BALANCE_PATH) \
                if entry.get("balance_path") else ""
        _settings.save_sk_pool(entries)
        manual_id = _settings.get("manual_next_sk_id") or ""
        if manual_id and manual_id not in {
                str(entry.get("id") or "") for entry in entries}:
            _settings.set("manual_next_sk_id", "")
        if _gateway is not None:
            _gateway.set_state(_build_state())
        _kick_balance_refresh()
        _publish_usage()
        return {"success": True}

    def test_sk(self, api_key, base_url="", balance_path=""):
        try:
            result = fetch_balance((api_key or "").strip(),
                                   base_url=base_url or
                                   _settings.get("upstream_base_url"),
                                   balance_path=balance_path or
                                   _settings.get("balance_path"))
            return {
                "valid": result is not None,
                "balance": result["balance"] if result else None,
            }
        except Exception:
            return {"valid": False, "balance": None}

    def get_sk_usage(self):
        totals = _usage_store.sk_totals() if _usage_store else []
        return {"totals": totals}

    def get_conversations(self):
        return _usage_store.conversations(limit=50) if _usage_store else []

    def clear_conversations(self):
        if _usage_store is None:
            return {"cleared": 0}
        return {"cleared": _usage_store.clear_conversations()}

    def get_events(self, limit=50):
        return _usage_store.events(limit=limit) if _usage_store else []

    def apply_codex_gateway(self):
        port = int(_settings.get("gateway_port") or 8787)
        return codex_integration.apply_gateway(
            port=port, provider=_provider_name())

    def restore_codex_config(self):
        return {"restored": codex_integration.restore()}

    def reload_gateway_config(self):
        if _gateway is not None:
            _gateway.set_state(_build_state())
        _publish_usage()
        return {"success": True}

    # --- Codex config & history sync -----------------------------------
    def get_codex_sync_status(self):
        engine = _sync_engine()
        status = engine.status()
        status.update({
            "enabled": bool(_settings.get("codex_sync_enabled")),
            "auto": bool(_settings.get("codex_sync_auto")),
            "interval": int(_settings.get("codex_sync_interval_minutes")
                            or 15),
        })
        return status

    def save_codex_sync_settings(self, raw):
        data = json.loads(raw)
        for key in ("codex_sync_enabled", "codex_sync_auto",
                    "codex_sync_interval_minutes", "codex_sync_dir"):
            if key in data:
                value = data[key]
                if key == "codex_sync_dir":
                    value = os.path.expanduser(os.path.expandvars(
                        str(value or "").strip()))
                elif key == "codex_sync_interval_minutes":
                    value = max(int(value or 15), 1)
                else:
                    value = bool(value)
                _settings.set(key, value)
        directory = _settings.get("codex_sync_dir") or ""
        exists = bool(directory) and os.path.isdir(directory)
        result = {"success": True, "dir_exists": exists}
        if directory and not exists:
            result["warning"] = "同步目录不存在，请先创建或选择"
        return result

    def run_codex_sync(self, mode="merge"):
        engine = _sync_engine()
        action = {"merge": engine.merge, "push": engine.push,
                  "pull": engine.pull}.get(mode)
        if action is None:
            return {"error": "unknown mode"}
        try:
            result = action()
        except ValueError as exc:
            return {"error": str(exc)}
        except OSError as exc:
            return {"error": "同步失败：{}".format(exc)}
        log("Codex sync {}: pushed={} pulled={} merged={} removed={} "
            "conflicts={} errors={}".format(
                mode, result.get("pushed", 0), result.get("pulled", 0),
                result.get("merged", 0), result.get("removed", 0),
                len(result.get("conflicts") or []),
                len(result.get("errors") or [])))
        result["status"] = engine.status()
        result["codex"] = codex_integration.status(provider=_provider_name())
        return result

    def choose_codex_sync_dir(self):
        if _window is None:
            return {"path": ""}
        try:
            picked = _window.create_file_dialog(
                webview.FOLDER_DIALOG,
                directory=_settings.get("codex_sync_dir") or None)
        except Exception as exc:
            log("Folder dialog error: {}".format(exc))
            return {"path": "", "error": str(exc)}
        if not picked:
            return {"path": ""}
        path = picked[0] if isinstance(picked, (list, tuple)) else picked
        _settings.set("codex_sync_dir", str(path))
        return {"path": str(path)}

    def open_codex_sync_dir(self):
        directory = _settings.get("codex_sync_dir") or ""
        if not directory or not os.path.isdir(directory):
            return {"opened": False}
        try:
            os.startfile(directory)  # noqa: S606 - user-initiated, local
            return {"opened": True}
        except OSError as exc:
            return {"opened": False, "error": str(exc)}

    # --- YIERBUBU bridge ------------------------------------------------
    def get_usage_snapshot(self):
        snapshot = _usage_snapshot()
        snapshot["dev_environment"] = self._dev_runtime_status()
        return snapshot

    def set_manual_next_sk(self, sk_id):
        selected = str(sk_id or "").strip()
        if selected:
            valid_ids = {
                str(item.get("id") or "")
                for item in _settings.get_sk_pool()
            }
            if selected not in valid_ids:
                return {"success": False, "error": "unknown sk"}
        _settings.set("manual_next_sk_id", selected)
        if _pool is not None:
            _pool.set_manual_next_sk(selected)
        if _gateway is not None:
            _gateway.set_state(_build_state())
        _publish_usage()
        return {"success": True, "snapshot": _usage_snapshot()}

    def show_usage(self):
        shown = _show_window(
            "if(window.showPanel)showPanel('main');"
            "if(window.refreshData)refreshData()")
        return {"shown": shown}

    def show_settings(self):
        shown = _show_window(
            "if(window.showPanel)showPanel('sk')")
        return {"shown": shown}

    def validate_dev_paths(self):
        mappings = [
            mapping for mapping in _dev_mapping_specs()
            if mapping.enabled
        ]
        checks = []
        actions_required = []
        path_required = []
        probe = dev_environment.WindowsPathProbe()
        portable_root = _expand_path(
            _settings.get("dev_portable_root") or "")
        marker = os.path.join(
            portable_root, ".portable-dev-root")
        marker_exists = os.path.exists(marker)
        for mapping in mappings:
            check = mapping.as_dict()
            check.update({
                "source": mapping.source,
                "target": mapping.target,
            })
            if mapping.strategy == dev_mappings.STRATEGY_JUNCTION:
                state = dev_environment.classify_mapping(mapping, probe)
                check.update(state.as_dict())
            else:
                source_exists = (
                    mapping.source_mode == dev_mappings.SOURCE_MODE_VSCODE
                    or os.path.isdir(mapping.source)
                )
                access_error = ""
                if (source_exists
                        and mapping.source_mode
                        != dev_mappings.SOURCE_MODE_VSCODE):
                    try:
                        dev_git_sync.ensure_repository_access(
                            mapping.source)
                    except OSError as exc:
                        access_error = str(exc)
                check.update({
                    "status": (
                        "configured"
                        if source_exists and not access_error
                        else (
                            "git_permission"
                            if source_exists else "source_missing")),
                    "message": (
                        "Git 同步映射已配置"
                        if source_exists and not access_error
                        else (
                            access_error
                            if source_exists else "本地目录不存在")),
                    "source_exists": source_exists,
                    "source_is_link": False,
                    "baseline_exists": False,
                    "target_exists": os.path.isdir(mapping.target),
                    "actual_link_target": "",
                })
            volume = probe.volume_info(mapping.target)
            expected_label = str(
                _settings.get("dev_expected_volume_label") or "")
            expected_serial = str(
                _settings.get("dev_expected_volume_serial") or "")
            if volume is None or (
                    expected_label and volume.label != expected_label) or (
                    expected_serial and volume.serial.upper()
                    != expected_serial.upper()):
                check["status"] = "wrong_volume"
                check["message"] = "目标卷标识不正确"
            if not check["target_exists"] and not marker_exists:
                check["path_required"] = True
            if check["status"] in (
                    "wrong_target", "conflict", "wrong_volume",
                    "source_missing", "git_permission"):
                actions_required.append(check)
            if check.get("path_required"):
                path_required.append(check)
            checks.append(check)
        ok = (
            not path_required
            and not actions_required
            and all(
                check["status"] in (
                    "mounted",
                    "mounted_no_baseline",
                    "unmounted",
                    "recoverable",
                    "missing_source",
                    "configured",
                )
                for check in checks
            )
        )
        return {
            "ok": ok,
            "checks": checks,
            "actions_required": actions_required,
            "path_required": path_required,
            "settings": {
                "portable_root": portable_root,
                "ssh_keys": (
                    dev_git_sync.ssh_key_status()
                    if os.name == "nt" else {}),
                "mappings": [
                    mapping.as_dict() for mapping in _dev_mapping_specs()],
            },
        }

    def save_dev_path(self, field, path):
        normalized_field = str(field or "").strip()
        value = os.path.abspath(_expand_path(path))
        if normalized_field == "portable_root":
            probe = dev_environment.WindowsPathProbe()
            volume = probe.volume_info(value)
            if volume is None:
                return {"success": False, "error": "目录所在磁盘不可用"}
            if not probe.is_dir(value):
                return {"success": False, "error": "目录不存在"}
            if not probe.is_writable(value):
                return {"success": False, "error": "目录不可写"}
            dev_environment.ensure_portable_marker(
                value, volume.label, volume.serial)
            _settings.set("dev_portable_root", value)
            _settings.set(
                "dev_codex_home_target",
                os.path.join(value, "CodexHome"))
            _settings.set(
                "dev_work_target",
                os.path.join(value, "Work"))
            _settings.set("dev_expected_volume_label", volume.label)
            _settings.set("dev_expected_volume_serial", volume.serial)
            mappings = _dev_mapping_specs()
            targets = {
                "codex-home": os.path.join(value, "CodexHome"),
                "work": os.path.join(value, "Work"),
                "test-data": os.path.join(value, "data"),
            }
            updated = []
            for mapping in mappings:
                item = mapping.as_dict()
                if mapping.id in targets:
                    item["target"] = targets[mapping.id]
                updated.append(item)
            _settings.set_dev_mappings(updated)
        elif normalized_field == "codex_home":
            _settings.set("dev_codex_home_target", value)
            mappings = _dev_mapping_specs()
            updated = []
            for mapping in mappings:
                item = mapping.as_dict()
                if mapping.id == "codex-home":
                    item["target"] = value
                updated.append(item)
            if updated:
                _settings.set_dev_mappings(updated)
        elif normalized_field == "work":
            _settings.set("dev_work_target", value)
            mappings = _dev_mapping_specs()
            for index, mapping in enumerate(mappings):
                if mapping.id == "work":
                    item = mapping.as_dict()
                    item["target"] = value
                    updated = [m.as_dict() for m in mappings]
                    updated[index] = item
                    _settings.set_dev_mappings(updated)
                    break
        else:
            return {"success": False, "error": "unknown path field"}
        return {"success": True, "validation": self.validate_dev_paths()}

    def _build_dev_rules(self):
        mapapp_path = _expand_path(_settings.get("dev_mapapp_path") or "")
        project_root = _expand_path(
            _settings.get("dev_project_root") or r"D:\Code")
        rules = []
        mapapp_rule = None
        if mapapp_path:
            mapapp_rule = process_control.ProcessRule(
                name=os.path.basename(mapapp_path),
                path_prefix=os.path.dirname(mapapp_path),
            )
            rules.append(mapapp_rule)
        rules.extend([
            process_control.ProcessRule(
                name="vsdbg.exe",
                command_line_contains=project_root,
            ),
            process_control.ProcessRule(
                name="MSBuild.exe",
                command_line_contains=project_root,
            ),
        ])
        rules.extend(process_control.codex_process_rules())
        rules.extend(process_control.vscode_process_rules())
        return rules, mapapp_rule

    @staticmethod
    def _dev_runtime_status():
        try:
            processes = process_control.list_windows_processes()
            codex_processes = process_control.select_codex_processes(
                processes)
            codex_running = any(
                process_control.is_codex_desktop_process(process)
                for process in codex_processes
            )
            vscode_processes = process_control.select_processes(
                processes,
                process_control.vscode_process_rules(),
            )
            vscode_running = any(
                process_control.is_vscode_desktop_process(process)
                for process in vscode_processes
            )
        except Exception as exc:
            return {
                "status": "unknown",
                "label": "状态未知",
                "codex_running": False,
                "vscode_running": False,
                "error": str(exc),
            }
        if codex_running and vscode_running:
            status, label = "running", "已开工"
        elif codex_running or vscode_running:
            status, label = "partial", "部分运行"
        else:
            status, label = "stopped", "已收工"
        return {
            "status": status,
            "label": label,
            "codex_running": codex_running,
            "vscode_running": vscode_running,
        }

    def _start_codex(self):
        codex_command = dev_runtime.resolve_codex_command()
        if not codex_command:
            return {"started": False, "error": "未找到 codex 命令"}
        project_root = _expand_path(
            _settings.get("dev_project_root") or r"D:\Code")
        cwd = project_root if os.path.isdir(project_root) else None
        try:
            launch_pid = process_control.launch_process(
                [codex_command, "app"],
                cwd=cwd,
                env=process_control.development_environment(),
            )
        except OSError as exc:
            return {
                "started": False,
                "ready": False,
                "error": "启动 Codex 失败：{}".format(exc),
            }
        ready = process_control.wait_for_processes(
            process_control.codex_process_rules(),
            predicate=lambda matches: any(
                process_control.is_codex_desktop_process(process)
                for process in matches
            ),
            timeout_seconds=45,
        )
        return {
            "started": True,
            "ready": ready["ok"],
            "pid": launch_pid,
            "pids": [process.pid for process in ready["matches"]],
            "wait": ready,
            "error": (
                ""
                if ready["ok"]
                else "Codex 桌面主进程未在 45 秒内出现"
            ),
        }

    def _start_vscode(self):
        configured = _settings.get("dev_vscode_workspaces") or []
        if isinstance(configured, str):
            configured = [configured]
        workspaces, missing = dev_runtime.select_existing_workspace_paths(
            configured)
        if not workspaces:
            return {
                "started": False,
                "error": "未配置可用的 VS Code 工作区",
                "missing": missing,
            }
        code_command = shutil.which("code")
        if not code_command:
            return {"started": False, "error": "未找到 code 命令"}
        pids = []
        environment = process_control.development_environment()
        try:
            for workspace in workspaces:
                command = [
                    os.environ.get("COMSPEC", "cmd.exe"),
                    "/d",
                    "/c",
                    code_command,
                    "--new-window",
                    workspace,
                ]
                pids.append(process_control.launch_process(
                    command,
                    cwd=os.path.dirname(workspace),
                    env=environment,
                ))
            ready = process_control.wait_for_processes(
                process_control.vscode_process_rules(),
                timeout_seconds=30,
            )
            return {
                "started": True,
                "ready": ready["ok"],
                "pids": pids,
                "workspaces": workspaces,
                "missing": missing,
                "wait": ready,
                "error": (
                    ""
                    if ready["ok"]
                    else "VS Code 主进程未在 30 秒内出现"
                ),
            }
        except OSError as exc:
            return {"started": False, "error": str(exc)}

    def initialize_dev_environment(self, confirmed=False,
                                   adopt_existing=False):
        if not confirmed:
            return {
                "success": False,
                "requires_confirmation": True,
                "error": "首次迁移需要明确确认",
            }
        codex_processes = process_control.select_codex_processes(
            process_control.list_windows_processes())
        if codex_processes:
            return {
                "success": False,
                "error": "请先完全退出 Codex 再执行首次迁移",
                "pids": [item.pid for item in codex_processes],
            }
        probe = dev_environment.WindowsPathProbe()
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_base = os.path.join(
            os.environ.get("APPDATA", os.path.expanduser("~")),
            APP_NAME,
            "migration-backups",
            stamp,
        )
        specs = _dev_path_specs()
        states = [
            (spec, dev_environment.classify_path(spec, probe))
            for spec in specs
        ]
        if not adopt_existing:
            for spec, state in states:
                target_has_files = (
                    os.path.isdir(spec.target)
                    and bool(os.listdir(spec.target))
                )
                if (state.status ==
                        dev_environment.PathState.SOURCE_IS_REAL_DIR
                        and target_has_files):
                    return {
                        "success": False,
                        "status": "target_not_empty",
                        "field": spec.field,
                        "source": spec.source,
                        "target": spec.target,
                        "requires_adoption_confirmation": True,
                        "message": (
                            "E 盘目标目录已有文件。确认后将以现有文件"
                            "为准，先备份当前源目录再创建目录联接。"
                        ),
                    }
        summaries = []
        completed = []

        def rollback(reason):
            rollback_errors = []
            for item in reversed(completed):
                if item["kind"] == "link":
                    try:
                        os.rmdir(item["source"])
                    except OSError as exc:
                        rollback_errors.append(str(exc))
                elif item["kind"] == "migration":
                    if not dev_environment.restore_migrated_path(
                            item["source"], item["backup"]):
                        rollback_errors.append(
                            "无法恢复 {}".format(item["source"]))
            return {
                "success": False,
                "error": reason,
                "rollback_errors": rollback_errors,
                "migrations": summaries,
            }

        for spec, state in states:
            if state.status == dev_environment.PathState.LINK_VALID:
                summaries.append({"field": spec.field, "status": "skipped"})
                continue
            if state.status == dev_environment.PathState.LINK_MISSING:
                try:
                    dev_environment.create_junction(spec.source, spec.target)
                except OSError as exc:
                    return rollback(str(exc))
                summaries.append({"field": spec.field, "status": "linked"})
                completed.append({"kind": "link", "source": spec.source})
                continue
            if state.status == dev_environment.PathState.SOURCE_IS_REAL_DIR:
                backup = os.path.join(backup_base, spec.field)
                target_has_files = (
                    os.path.isdir(spec.target)
                    and bool(os.listdir(spec.target))
                )
                if adopt_existing and target_has_files:
                    migrated = dev_environment.adopt_existing_target(
                        spec.source,
                        spec.target,
                        backup,
                    )
                    operation = "adopted"
                else:
                    migrated = dev_environment.migrate_directory(
                        spec.source,
                        spec.target,
                        backup,
                    )
                    operation = "migrated"
                summaries.append({
                    "field": spec.field,
                    "status": operation if migrated["ok"] else "failed",
                    "result": migrated,
                })
                if not migrated["ok"]:
                    return rollback(migrated.get("error") or "迁移失败")
                completed.append({
                    "kind": "migration",
                    "source": spec.source,
                    "backup": backup,
                })
                continue
            return rollback(
                "{}: {}".format(spec.field, state.message))
        return {
            "success": True,
            "migrations": summaries,
            "validation": self.validate_dev_paths(),
        }

    def _prepare_dev_links(self):
        mounted = []
        for mapping in _dev_junction_mappings():
            result = dev_environment.mount_mapping(
                mapping,
                release_processes=_release_mapping_processes,
            )
            item = mapping.as_dict()
            item.update(result)
            mounted.append(item)
            if not result.get("ok"):
                return {
                    "success": False,
                    "status": result.get("status") or "failed",
                    "field": mapping.id,
                    "error": result.get("error") or "路径映射失败",
                    "blocking": result.get("blocking") or [],
                    "mappings": mounted,
                }
        return {
            "success": True,
            "repaired": [],
            "mounted": mounted,
            "validation": self.validate_dev_paths(),
        }

    def repair_dev_links(self):
        validation = self.validate_dev_paths()
        conflicts = [
            item for item in validation["actions_required"]
            if item.get("status") in ("wrong_target", "conflict")
        ]
        if conflicts:
            item = conflicts[0]
            return {
                "success": False,
                "status": item.get("status"),
                "field": item.get("id"),
                "error": item.get("message") or "映射需要人工确认",
            }
        return {
            "success": True,
            "repaired": [],
            "message": "映射状态无需自动修复。",
        }

    def _unmount_dev_junction_mappings(self):
        results = []
        for mapping in reversed(_dev_junction_mappings()):
            result = dev_environment.unmount_mapping(
                mapping,
                release_processes=_release_mapping_processes,
            )
            item = mapping.as_dict()
            item.update(result)
            results.append(item)
            if not result.get("ok"):
                return {
                    "success": False,
                    "status": result.get("status") or "failed",
                    "field": mapping.id,
                    "error": result.get("error") or "恢复本地目录失败",
                    "blocking": result.get("blocking") or [],
                    "mappings": results,
                }
        return {
            "success": True,
            "mappings": results,
        }

    @staticmethod
    def _vscode_config_root():
        portable_root = _expand_path(
            _settings.get("dev_portable_root") or "")
        if not portable_root:
            raise OSError("未配置 E 盘开发根目录")
        return os.path.join(portable_root, "DevEnv", "VSCode")

    @staticmethod
    def _workspace_profile(workspace_path, config_root):
        workspace_path = vscode_profiles.normalize_local_path(
            workspace_path)
        if os.path.isdir(workspace_path):
            workspace_kind = "folder"
            folders = [workspace_path]
        elif os.path.isfile(workspace_path):
            workspace_kind = "file"
            folders = dev_runtime.read_workspace_folders(workspace_path)
        else:
            raise OSError("工作区不存在：{}".format(workspace_path))
        existing = []
        missing = []
        for folder in folders:
            if os.path.isdir(folder):
                existing.append(folder)
            else:
                missing.append(folder)
        profile = vscode_profiles.make_workspace_profile(
            workspace_path,
            workspace_kind,
            existing,
            config_root,
        )
        return profile, missing

    def _sync_dependency_mappings(
            self, action, include_untracked=False):
        results = []
        errors = []
        portable_root = _expand_path(
            _settings.get("dev_portable_root") or "")
        for mapping in _dev_git_mappings():
            source = mapping.source
            repository = dev_git_sync.repository_path(
                portable_root, "Dependencies", source)
            try:
                if os.path.isdir(os.path.join(source, ".git")):
                    result = dev_git_sync.sync_existing_repository(
                        source,
                        repository,
                        commit_changes=(action == "stop"),
                        include_untracked=include_untracked,
                    )
                else:
                    sync_function = (
                        dev_git_sync.sync_for_start
                        if action == "start"
                        else dev_git_sync.sync_for_stop)
                    result = sync_function(
                        [source],
                        portable_root,
                        "Dependencies",
                        include_untracked=include_untracked,
                    )
                    if (result.get("items")
                            and isinstance(result["items"][0], dict)):
                        result.update(result["items"][0])
                result.update(mapping.as_dict())
                results.append(result)
                if result.get("success") is False:
                    errors.append({
                        "id": mapping.id,
                        "path": source,
                        "error": result.get("error") or "依赖同步失败",
                    })
            except (OSError, ValueError) as exc:
                errors.append({
                    "id": mapping.id,
                    "path": source,
                    "error": str(exc),
                })
        return {
            "success": not errors,
            "items": results,
            "errors": errors,
        }

    def sync_dependency_files(self):
        sync_result = self._sync_dependency_mappings(
            "stop",
            include_untracked=True,
        )
        committed = sum(
            1 for item in (sync_result.get("items") or [])
            if item.get("committed")
        )
        if not sync_result.get("success"):
            errors = sync_result.get("errors") or []
            detail = "；".join(
                str(item.get("error") or item.get("path") or "")
                for item in errors
            )
            return {
                "success": False,
                "status": "failed",
                "error": detail or "依赖完整同步失败",
                "dependency_sync": sync_result,
            }
        return {
            "success": True,
            "status": "completed",
            "message": "依赖完整扫描完成，提交 {} 项变化".format(committed),
            "dependency_sync": sync_result,
        }

    def _prepare_vscode_workspace_configs(self, workspace_paths):
        try:
            config_root = self._vscode_config_root()
            index_path = os.path.join(config_root, "profiles.json")
            index = vscode_profiles.load_profile_index(index_path)
            prepared = []
            missing_folders = []
            config_sources = []
            for workspace_path in workspace_paths:
                profile, missing = self._workspace_profile(
                    workspace_path, config_root)
                missing_folders.extend(missing)
                for folder in profile["folders"]:
                    source = folder["config_source"]
                    if os.path.isdir(source):
                        config_sources.append(source)
                vscode_profiles.ensure_profile(index, profile)
                prepared.append(profile["id"])
            vscode_profiles.save_profile_index(index_path, index)
            legacy_restore = vscode_profiles.unmount_all()
            if not legacy_restore.get("success"):
                raise OSError(
                    "旧配置挂载恢复失败：{}".format(
                        legacy_restore.get("errors") or []))
            portable_root = _expand_path(
                _settings.get("dev_portable_root") or "")
            workspace_sync = dev_git_sync.sync_for_start(
                config_sources,
                portable_root,
                "VSCode",
                include_untracked=True,
            )
            if not workspace_sync.get("success"):
                raise OSError(
                    "VSCode 配置仓库同步失败：{}".format(
                        workspace_sync.get("errors") or []))
            dependency_sync = self._sync_dependency_mappings("start")
            if not dependency_sync.get("success"):
                raise OSError(
                    "依赖仓库同步失败：{}".format(
                        dependency_sync.get("errors") or []))
            return {
                "success": True,
                "workspaces": prepared,
                "config_repositories": workspace_sync.get("items") or [],
                "dependency_repositories": (
                    dependency_sync.get("items") or []),
                "missing_folders": missing_folders,
            }
        except (OSError, ValueError) as exc:
            return {
                "success": False,
                "error": str(exc),
            }

    def _find_new_vscode_workspaces(self, sessions):
        config_root = self._vscode_config_root()
        index_path = os.path.join(config_root, "profiles.json")
        index = vscode_profiles.load_profile_index(index_path)
        known = {
            item.get("id") for item in index.get("profiles") or []
        }
        known_folders = {
            folder.get("source")
            for item in index.get("profiles") or []
            for folder in item.get("folders") or []
        }
        new_items = []
        for session in sessions:
            profile, _missing = self._workspace_profile(
                session["workspace_path"], config_root)
            folder_sources = {
                folder["source"] for folder in profile["folders"]
            }
            is_known_folder_open = (
                profile["workspace_kind"] == "folder"
                and folder_sources
                and folder_sources.issubset(known_folders)
            )
            if profile["id"] not in known and not is_known_folder_open:
                new_items.append(session)
        return new_items

    def _workspace_config_sources(self, sessions):
        config_root = self._vscode_config_root()
        sources = []
        seen = set()
        for session in sessions:
            profile, _missing = self._workspace_profile(
                session["workspace_path"], config_root)
            for folder in profile["folders"]:
                source = folder["config_source"]
                key = os.path.normcase(source)
                if key in seen or not os.path.isdir(source):
                    continue
                seen.add(key)
                sources.append(source)
        return sources

    def _find_vscode_config_changes(self, sessions):
        return {
            "mappings": [],
            "sessions": [],
        }

    def _capture_vscode_workspaces(self, sessions):
        try:
            config_root = self._vscode_config_root()
            index_path = os.path.join(config_root, "profiles.json")
            index = vscode_profiles.load_profile_index(index_path)
            saved = []
            for session in sessions:
                profile, _missing = self._workspace_profile(
                    session["workspace_path"], config_root)
                vscode_profiles.ensure_profile(index, profile)
                saved.append(profile["id"])
            vscode_profiles.save_profile_index(index_path, index)
            if saved:
                configured = _settings.get(
                    "dev_vscode_workspaces") or []
                merged = list(configured)
                known = {
                    os.path.normcase(os.path.normpath(
                        str(path)))
                    for path in configured
                }
                for session in sessions:
                    workspace_path = session["workspace_path"]
                    key = os.path.normcase(os.path.normpath(
                        workspace_path))
                    if key not in known:
                        merged.append(workspace_path)
                        known.add(key)
                _settings.set("dev_vscode_workspaces", merged)
            return {
                "success": True,
                "saved": saved,
            }
        except (OSError, ValueError) as exc:
            return {
                "success": False,
                "error": str(exc),
            }

    def _close_vscode_and_commit(self, config_sources):
        close_result = process_control.close_vscode_processes(
            close_timeout_seconds=5,
        )
        log(
            "VS Code close: requested={}, remaining_main={}, "
            "remaining_helpers={}".format(
                len(close_result.get("requested") or []),
                len(close_result.get("remaining_main") or []),
                len(close_result.get("remaining") or [])
                - len(close_result.get("remaining_main") or []),
            )
        )
        if not close_result.get("ok"):
            return {
                "ok": False,
                "error": "VS Code 未完全关闭",
                "close": close_result,
                "workspace_sync": {},
                "dependency_sync": {},
            }
        try:
            legacy_restore = vscode_profiles.unmount_all()
            if not legacy_restore.get("success"):
                raise OSError(
                    "旧配置挂载恢复失败：{}".format(
                        legacy_restore.get("errors") or []))
            portable_root = _expand_path(
                _settings.get("dev_portable_root") or "")
            workspace_sync = dev_git_sync.sync_for_stop(
                config_sources,
                portable_root,
                "VSCode",
                include_untracked=True,
            )
            dependency_sync = self._sync_dependency_mappings("stop")
        except (OSError, ValueError) as exc:
            return {
                "ok": False,
                "error": str(exc),
                "close": close_result,
                "workspace_sync": {},
                "dependency_sync": {},
            }
        if not workspace_sync.get("success"):
            return {
                "ok": False,
                "error": "VSCode 配置仓库提交失败",
                "close": close_result,
                "workspace_sync": workspace_sync,
                "dependency_sync": dependency_sync,
            }
        if not dependency_sync.get("success"):
            return {
                "ok": False,
                "error": "依赖仓库提交失败",
                "close": close_result,
                "workspace_sync": workspace_sync,
                "dependency_sync": dependency_sync,
            }
        return {
            "ok": True,
            "close": close_result,
            "workspace_sync": workspace_sync,
            "dependency_sync": dependency_sync,
        }

    @staticmethod
    def _close_running_vscode():
        processes = process_control.list_windows_processes()
        running = process_control.select_processes(
            processes,
            process_control.vscode_process_rules(),
        )
        if not running:
            return {
                "ok": True,
                "skipped": True,
                "remaining": [],
            }
        result = process_control.close_vscode_processes(
            close_timeout_seconds=5,
        )
        log(
            "VS Code restart close: requested={}, remaining_main={}, "
            "remaining_helpers={}".format(
                len(result.get("requested") or []),
                len(result.get("remaining_main") or []),
                len(result.get("remaining") or [])
                - len(result.get("remaining_main") or []),
            )
        )
        result["skipped"] = False
        return result

    def start_dev_environment(self):
        operation = "start"
        total = 8
        steps = []

        def report(index, step, status, label, message):
            self._publish_dev_progress(
                operation=operation,
                step=step,
                index=index,
                total=total,
                status=status,
                label=label,
                message=message,
            )
            if status != "running":
                steps.append({
                    "step": step,
                    "index": index,
                    "total": total,
                    "status": status,
                    "label": label,
                    "message": message,
                })

        def failed(error, status="failed", extra=None):
            state = self._dev_runtime_status()
            result = {
                "success": False,
                "status": status,
                "error": error,
                "message": error,
                "steps": steps,
                "dev_environment": state,
            }
            if extra:
                result.update(extra)
            return result

        report(1, "check_codex", "running", "检查 Codex",
               "正在检查 Codex 运行状态")
        try:
            processes = process_control.list_windows_processes()
        except Exception as exc:
            report(1, "check_codex", "error", "检查 Codex",
                   "无法读取进程列表")
            return failed("检查 Codex 状态失败：{}".format(exc))
        codex_processes = process_control.select_codex_processes(processes)
        codex_running = any(
            process_control.is_codex_desktop_process(process)
            for process in codex_processes
        )
        report(
            1,
            "check_codex",
            "ok",
            "检查 Codex",
            "Codex 正在运行" if codex_running else "Codex 未运行",
        )

        if codex_running:
            report(2, "close_codex", "running", "关闭 Codex",
                   "正在关闭旧 Codex 进程")
            restart = process_control.close_process_rules(
                process_control.codex_process_rules(),
                close_timeout_seconds=5,
            )
            if not restart.get("ok"):
                message = "关闭旧 Codex 失败"
                report(2, "close_codex", "error", "关闭 Codex", message)
                return failed(message, extra={"restart": restart})
            report(2, "close_codex", "ok", "关闭 Codex",
                   "旧 Codex 已完全退出")
        else:
            report(2, "close_codex", "skipped", "关闭 Codex",
                   "Codex 未运行，无需关闭")

        report(3, "prepare_links", "running", "检查链接",
               "正在检查并修复目录联接")
        links = self._prepare_dev_links()
        if not links.get("success"):
            message = links.get("error") or "开发目录链接不可用"
            report(3, "prepare_links", "error", "检查链接", message)
            return failed(
                message,
                status=links.get("status") or "failed",
                extra={
                    "link_result": links,
                    "blocking": links.get("blocking") or [],
                    "path_required": links.get("path_required") or [],
                    "actions_required": links.get(
                        "actions_required") or [],
                },
            )
        repaired = links.get("repaired") or []
        report(
            3,
            "prepare_links",
            "ok",
            "检查链接",
            "已修复 {}".format("、".join(repaired))
            if repaired else "目录联接正常",
        )

        report(4, "prepare_workspaces", "running", "准备工作区配置",
               "正在重启 VS Code 并准备项目配置")
        configured_workspaces = (
            _settings.get("dev_vscode_workspaces") or []
        )
        if isinstance(configured_workspaces, str):
            configured_workspaces = [configured_workspaces]
        try:
            vscode_close = self._close_running_vscode()
        except Exception as exc:
            vscode_close = {"ok": False, "error": str(exc)}
        if not vscode_close.get("ok"):
            message = vscode_close.get(
                "error") or "重启 VS Code 失败"
            report(4, "prepare_workspaces", "error",
                   "准备工作区配置", message)
            return failed(
                message,
                extra={"vscode_close": vscode_close},
            )
        workspace_configs = self._prepare_vscode_workspace_configs(
            configured_workspaces)
        if not workspace_configs.get("success"):
            message = workspace_configs.get(
                "error") or "准备项目配置失败"
            report(4, "prepare_workspaces", "error",
                   "准备工作区配置", message)
            return failed(
                message,
                extra={
                    "vscode_close": vscode_close,
                    "workspace_configs": workspace_configs,
                },
            )
        report(
            4,
            "prepare_workspaces",
            "ok",
            "准备工作区配置",
            "已处理 {} 个工作区、{} 个项目配置仓库、"
            "{} 个依赖配置仓库".format(
                len(workspace_configs.get("workspaces") or []),
                len(workspace_configs.get("config_repositories") or []),
                len(workspace_configs.get("dependency_repositories") or []),
            ),
        )

        report(5, "start_codex", "running", "启动 Codex",
               "正在启动 Codex")
        codex = self._start_codex()
        if not codex.get("ready"):
            message = codex.get("error") or "Codex 启动失败"
            report(5, "start_codex", "error", "启动 Codex", message)
            return failed(
                message,
                extra={
                    "codex": codex,
                    "workspace_configs": workspace_configs,
                },
            )
        report(5, "start_codex", "ok", "启动 Codex",
               "Codex 桌面主进程已出现")

        report(6, "start_vscode", "running", "启动工作区",
               "正在打开 VS Code 工作区")
        vscode = self._start_vscode()
        if not vscode.get("ready"):
            message = vscode.get("error") or "VS Code 工作区启动失败"
            report(6, "start_vscode", "error", "启动工作区", message)
            return failed(
                message,
                extra={
                    "codex": codex,
                    "vscode": vscode,
                    "workspace_configs": workspace_configs,
                },
            )
        workspaces = vscode.get("workspaces") or []
        report(
            6,
            "start_vscode",
            "ok",
            "启动工作区",
            "已打开 {} 个工作区".format(len(workspaces)),
        )

        mapapp_path = _expand_path(
            _settings.get("dev_mapapp_path") or "")
        mapapp = None
        if _settings.get("dev_start_mapapp") and mapapp_path:
            report(7, "start_mapapp", "running", "启动调试程序",
                   "正在启动 MapApp")
            _rules, mapapp_rule = self._build_dev_rules()
            try:
                mapapp = process_control.start_process_if_missing(
                    mapapp_rule,
                    [mapapp_path],
                    cwd=os.path.dirname(mapapp_path),
                    env=process_control.development_environment(),
                )
            except OSError as exc:
                mapapp = {"error": str(exc)}
            if mapapp.get("error"):
                report(7, "start_mapapp", "error", "启动调试程序",
                       mapapp["error"])
                return failed(
                    "MapApp 启动失败：{}".format(mapapp["error"]),
                    extra={
                        "codex": codex,
                        "vscode": vscode,
                        "mapapp": mapapp,
                    },
                )
            report(7, "start_mapapp", "ok", "启动调试程序",
                   "MapApp 已就绪")
        else:
            report(7, "start_mapapp", "skipped", "启动调试程序",
                   "未启用 MapApp")

        report(8, "check_status", "running", "检查运行状态",
               "正在复查 Codex 和 VS Code")
        state = self._dev_runtime_status()
        ready = state.get("codex_running") and state.get(
            "vscode_running")
        if not ready:
            message = "启动后状态复查失败：{}".format(
                state.get("label") or "运行状态不完整")
            report(8, "check_status", "error", "检查运行状态", message)
            return failed(
                message,
                extra={
                    "codex": codex,
                    "vscode": vscode,
                    "mapapp": mapapp,
                },
            )
        report(8, "check_status", "ok", "检查运行状态",
               "Codex 和 VS Code 均在运行")
        return {
            "success": True,
            "status": "ready",
            "message": "开发环境已启动。",
            "steps": steps,
            "codex": codex,
            "vscode": vscode,
            "mapapp": mapapp,
            "vscode_close": vscode_close,
            "workspace_configs": workspace_configs,
            "dev_environment": state,
        }

    def stop_dev_environment(self, confirm_dirty=False):
        operation = "stop"
        total = 9
        steps = []

        def report(index, step, status, label, message):
            self._publish_dev_progress(
                operation=operation,
                step=step,
                index=index,
                total=total,
                status=status,
                label=label,
                message=message,
            )
            if status != "running":
                steps.append({
                    "step": step,
                    "index": index,
                    "total": total,
                    "status": status,
                    "label": label,
                    "message": message,
                })

        def result(success, status, message, extra=None):
            state = self._dev_runtime_status()
            data = {
                "success": success,
                "status": status,
                "message": message,
                "steps": steps,
                "dev_environment": state,
            }
            if not success:
                data["error"] = message
            if extra:
                data.update(extra)
            return data

        report(1, "check_workspaces", "running", "检查工作区",
               "正在读取 VS Code 工作区")
        workspace_info = dev_runtime.discover_code_workspace_sessions()
        roots = workspace_info.get("roots") or []
        sessions = workspace_info.get("sessions") or []
        try:
            new_workspaces = self._find_new_vscode_workspaces(
                sessions)
            config_changes = self._find_vscode_config_changes(
                sessions)
        except (OSError, ValueError) as exc:
            report(1, "check_workspaces", "error", "检查工作区",
                   str(exc))
            return result(
                False,
                "failed",
                "检查项目配置失败：{}".format(exc),
            )
        report(
            1,
            "check_workspaces",
            "ok",
            "检查工作区",
            "发现 {} 个工作区，其中 {} 个尚未记录".format(
                len(sessions), len(new_workspaces)),
        )

        report(2, "check_git", "running", "检查 Git",
               "正在检查未提交修改")
        repositories = dev_runtime.find_git_repositories(roots)
        dirty, git_errors = dev_runtime.find_dirty_repositories(
            repositories)
        if git_errors:
            report(2, "check_git", "error", "检查 Git",
                   "部分仓库检查失败")
            return result(
                False,
                "git_check_failed",
                "无法检查所有 Git 仓库，未关闭任何程序。",
                {
                    "repositories": repositories,
                    "git_errors": git_errors,
                    "dirty_repositories": dirty,
                    "new_workspaces": new_workspaces,
                    "workspace_error": workspace_info.get("error") or "",
                },
            )
        workspace_configs_pending = bool(
            new_workspaces or config_changes["mappings"])
        if (dirty or workspace_configs_pending) and not confirm_dirty:
            pending_status = (
                "workspace_configs_pending"
                if workspace_configs_pending else
                "dirty_repositories"
            )
            pending_message = (
                "发现未记录的工作区或项目配置。请先在 VS Code 中保存"
                "所有工作区和项目配置，再确认收工。"
                if workspace_configs_pending else
                "以下仓库存在未提交修改。请先确认编辑器内容已保存，"
                "再决定是否继续收工。"
            )
            if dirty and workspace_configs_pending:
                pending_message += (
                    " 另有 {} 个 Git 仓库存在未提交修改。".format(
                        len(dirty))
                )
            report(2, "check_git", "pending", "检查收工条件",
                   pending_message)
            return result(
                False,
                pending_status,
                pending_message,
                {
                    "repositories": dirty,
                    "dirty_repositories": dirty,
                    "git_errors": git_errors,
                    "new_workspaces": new_workspaces,
                    "pending_configs": config_changes["mappings"],
                    "workspace_error": workspace_info.get("error") or "",
                },
            )
        report(
            2,
            "check_git",
            "ok",
            "检查 Git",
            "收工条件检查通过",
        )

        report(3, "save_workspace_configs", "running",
               "保存项目配置", "正在保存未记录的项目配置")
        if workspace_configs_pending:
            workspace_configs = self._capture_vscode_workspaces(
                sessions)
            if not workspace_configs.get("success"):
                message = workspace_configs.get(
                    "error") or "保存项目配置失败"
                report(3, "save_workspace_configs", "error",
                       "保存项目配置", message)
                return result(
                    False,
                    "failed",
                    message,
                    {"workspace_configs": workspace_configs},
                )
            report(
                3,
                "save_workspace_configs",
                "ok",
                "保存项目配置",
                "已记录 {} 个工作区".format(
                    len(workspace_configs.get("saved") or [])),
            )
        else:
            workspace_configs = {
                "success": True,
                "saved": [],
            }
            report(3, "save_workspace_configs", "skipped",
                   "保存项目配置", "没有未记录的工作区")

        config_sources = self._workspace_config_sources(sessions)
        report(4, "close_vscode", "running", "关闭 VS Code",
               "正在关闭 VS Code 并提交配置")
        vscode_close = self._close_vscode_and_commit(
            config_sources)
        if not vscode_close.get("ok"):
            report(4, "close_vscode", "error", "关闭 VS Code",
                   "VS Code 未完全关闭")
            return result(
                False,
                "failed",
                vscode_close.get("error") or (
                    "VS Code 未完全关闭，未继续执行收工。"),
                {
                    "vscode_close": vscode_close,
                    "workspace_configs": workspace_configs,
                },
            )
        workspace_commits = sum(
            1 for item in (
                vscode_close.get("workspace_sync", {}).get("items") or []
            )
            if item.get("committed")
        )
        dependency_commits = sum(
            1 for item in (
                vscode_close.get("dependency_sync", {}).get("items") or []
            )
            if item.get("committed")
        )
        report(4, "close_vscode", "ok", "关闭 VS Code",
               "VS Code 已退出，提交 {} 项配置仓库、{} 项依赖仓库".format(
                   workspace_commits, dependency_commits))

        report(5, "close_codex", "running", "关闭 Codex",
               "正在关闭 Codex")
        codex_close = process_control.close_process_rules(
            process_control.codex_process_rules(),
            close_timeout_seconds=5,
        )
        if not codex_close.get("ok"):
            report(5, "close_codex", "error", "关闭 Codex",
                   "Codex 未完全关闭")
            return result(
                False,
                "failed",
                "Codex 未完全关闭，未继续执行收工。",
                {
                    "vscode_close": vscode_close,
                    "codex_close": codex_close,
                    "workspace_configs": workspace_configs,
                },
            )
        report(5, "close_codex", "ok", "关闭 Codex",
               "Codex 已完全退出")

        report(6, "checkpoint", "running", "数据库收尾",
               "正在执行 SQLite checkpoint")
        codex_target = _dev_path_specs()[0].target
        checkpoint = dev_runtime.checkpoint_sqlite_databases(codex_target)
        if checkpoint["errors"]:
            report(6, "checkpoint", "error", "数据库收尾",
                   "SQLite checkpoint 失败")
            return result(
                False,
                "failed",
                "SQLite checkpoint 失败。",
                {
                    "vscode_close": vscode_close,
                    "codex_close": codex_close,
                    "checkpoint": checkpoint,
                    "workspace_configs": workspace_configs,
                },
            )
        report(6, "checkpoint", "ok", "数据库收尾",
               "SQLite checkpoint 完成")

        report(7, "unmount_links", "running", "恢复本地目录",
               "正在卸载映射并恢复本地原目录")
        unmount_result = self._unmount_dev_junction_mappings()
        if not unmount_result.get("success"):
            message = (
                unmount_result.get("error") or "恢复本地目录失败")
            report(
                7,
                "unmount_links",
                "error",
                "恢复本地目录",
                message,
            )
            return result(
                False,
                unmount_result.get("status") or "failed",
                message,
                {
                    "vscode_close": vscode_close,
                    "codex_close": codex_close,
                    "checkpoint": checkpoint,
                    "unmount_result": unmount_result,
                    "workspace_configs": workspace_configs,
                },
            )
        report(7, "unmount_links", "ok", "恢复本地目录",
               "本地原目录已恢复")

        report(8, "check_links", "running", "检查链接",
               "正在检查开发目录状态")
        validation = self.validate_dev_paths()
        links_ok = (
            validation["ok"]
            and not validation["actions_required"]
        )
        if not links_ok:
            report(8, "check_links", "error", "检查链接",
                   "开发目录联接无效")
        else:
            report(8, "check_links", "ok", "检查链接",
                   "开发目录联接正常")

        report(9, "check_status", "running", "检查运行状态",
               "正在确认所有开发进程已退出")
        state = self._dev_runtime_status()
        stopped = (
            not state.get("codex_running")
            and not state.get("vscode_running")
        )
        success = links_ok and stopped
        message = (
            "Codex 和 VS Code 已关闭，E 盘数据库已收尾。"
            if success else
            "收工未完全成功：运行状态或开发目录联接仍有异常。"
        )
        report(
            9,
            "check_status",
            "ok" if success else "error",
            "检查运行状态",
            message,
        )
        return result(
            success,
            "stopped" if success else "failed",
            message,
            {
                "dirty_repositories": dirty,
                "git_errors": git_errors,
                "new_workspaces": new_workspaces,
                "pending_configs": config_changes["mappings"],
                "workspace_configs": workspace_configs,
                "vscode_close": vscode_close,
                "codex_close": codex_close,
                "checkpoint": checkpoint,
                "unmount_result": unmount_result,
                "e_drive_validation": validation,
            },
        )

    def choose_dev_path(self, field):
        if _window is None:
            return {"path": ""}
        current = {
            "codex_home": _settings.get("dev_codex_home_target"),
            "work": _settings.get("dev_work_target"),
            "portable_root": _settings.get("dev_portable_root"),
        }.get(field)
        try:
            picked = _window.create_file_dialog(
                webview.FOLDER_DIALOG, directory=current or None)
        except Exception as exc:
            return {"path": "", "error": str(exc)}
        if not picked:
            return {"path": ""}
        path = picked[0] if isinstance(picked, (list, tuple)) else picked
        saved = self.save_dev_path(field, str(path))
        saved["path"] = str(path)
        return saved

    def choose_dev_workspaces(self, kind="file"):
        if _window is None:
            return {"paths": [], "error": "窗口尚未创建"}
        current = ""
        configured = _settings.get("dev_vscode_workspaces") or []
        if configured:
            current = os.path.dirname(str(configured[0]))
        try:
            if kind == "folder":
                picked = _window.create_file_dialog(
                    webview.FOLDER_DIALOG,
                    directory=current or None,
                )
            else:
                picked = _window.create_file_dialog(
                    webview.OPEN_DIALOG,
                    directory=current or None,
                    allow_multiple=True,
                )
        except Exception as exc:
            return {"paths": [], "error": str(exc)}
        if not picked:
            return {"paths": []}
        if isinstance(picked, str):
            picked = [picked]
        return {"paths": [str(path) for path in picked]}

    def handle_command(self, command, payload):
        if command == "get_snapshot":
            return self.get_usage_snapshot()
        if command == "show_usage":
            return self.show_usage()
        if command == "show_settings":
            return self.show_settings()
        if command == "set_manual_next_sk":
            return self.set_manual_next_sk(payload.get("sk_id", ""))
        if command == "validate_dev_path":
            return self.validate_dev_paths()
        if command == "choose_dev_path":
            return self.choose_dev_path(str(payload.get("field") or ""))
        if command == "initialize_dev_environment":
            return self.initialize_dev_environment(
                confirmed=bool(payload.get("confirmed")),
                adopt_existing=bool(payload.get("adopt_existing")))
        if command == "repair_dev_links":
            return self.repair_dev_links()
        if command == "start_dev_environment":
            return self.start_dev_environment()
        if command == "stop_dev_environment":
            return self.stop_dev_environment(
                confirm_dirty=bool(payload.get("confirm_dirty")))
        if command == "shutdown_monitor":
            threading.Timer(
                0.2, _shutdown_application).start()
            return {"success": True}
        raise ValueError("unsupported command")


# ---------------------------------------------------------------------------
# Tray
# ---------------------------------------------------------------------------
def _on_toggle(icon, item):
    global _visible
    if _visible:
        _window.hide(); _visible = False
    else:
        _show_window()

def _on_refresh(icon, item):
    if _window:
        _window.evaluate_js(
            "if(window.manualRefresh)manualRefresh() "
            "else if(window.refreshData)refreshData()")

def _on_settings(icon, item):
    if _window:
        _window.evaluate_js("if(window.showPanel)showPanel('settings')")

def _shutdown_application(icon=None):
    global _gateway, _ipc_server
    if _ipc_server is not None:
        try:
            _ipc_server.stop()
        except Exception:
            pass
        _ipc_server = None
    if _gateway is not None:
        try:
            _gateway.stop()
        except Exception:
            pass
    if icon is not None:
        icon.stop()
    try: _window.destroy()
    except: pass
    os._exit(0)


def _on_quit(icon, item):
    _shutdown_application(icon)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    global _window, _ipc_server, _background_mode, _settings

    if "--resolve-codex" in sys.argv:
        index = sys.argv.index("--resolve-codex")
        if index + 1 >= len(sys.argv):
            return 3
        resolved = dev_runtime.resolve_codex_command()
        try:
            with open(
                    sys.argv[index + 1],
                    "w",
                    encoding="utf-8",
                    newline="\n") as handle:
                handle.write(resolved + "\n")
        except OSError:
            return 4
        return 0 if resolved else 1

    verify_password = "--verify-portable-password" in sys.argv
    _settings, settings_error = initialize_settings(
        error_handler=None if verify_password else _show_startup_error)
    if settings_error:
        return 2
    if verify_password:
        _settings.get_api_key()
        _settings.get_platform_token()
        _settings.get_platform_cookie()
        _settings.get_sk_pool()
        return 0

    if not app_lifecycle.take_over(log):
        log("A newer build is already running; exiting")
        return
    if not _wait_for_singleton():
        log("Another instance is already running; exiting")
        return
    _background_mode = window_presentation.is_background_launch(sys.argv)
    log("Background mode={}".format(_background_mode))
    _apply_net_policy()
    log("Executable: {} (frozen={})".format(
        sys.executable, getattr(sys, "frozen", False)))
    legacy_status = _settings.remove_legacy_auto_start()
    log("Auto-start managed_by={} enabled={}".format(
        legacy_status["managed_by"], legacy_status["enabled"]))

    base = os.path.dirname(os.path.abspath(__file__))
    if getattr(sys, "frozen", False):
        base = sys._MEIPASS

    index_html = os.path.join(base, "web", "index.html")
    if not os.path.exists(index_html):
        index_html = os.path.abspath("web/index.html")

    # Tray
    tray = pystray.Icon("dsmon", _make_icon(), "DeepSeek Monitor",
        pystray.Menu(
            pystray.MenuItem("显示/隐藏", _on_toggle, default=True),
            pystray.MenuItem("设置", _on_settings),
            pystray.MenuItem("刷新", _on_refresh),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", _on_quit),
        ))
    threading.Thread(target=tray.run, daemon=True).start()
    log("Tray started")
    _register_notifier(tray)
    _start_gateway()
    threading.Thread(target=_balance_worker, daemon=True).start()
    threading.Thread(target=_sync_worker, daemon=True).start()

    # Window
    bridge = Bridge()
    _window = webview.create_window(
        title="DeepSeek Monitor",
        url=index_html,
        width=400, height=750,
        hidden=True, frameless=True, on_top=True, easy_drag=False,
        js_api=bridge,
    )
    _ipc_server = dev_ipc.NamedPipeControlServer(
        bridge, on_error=lambda error: log("IPC error: {}".format(error)))
    _ipc_server.start()
    dev_ipc.write_pipe_name(
        dev_ipc.pipe_name_file(), _ipc_server.pipe_name)
    _publish_usage()
    log("Window created")

    def on_loaded():
        log("Page loaded")
        _apply_taskbar_visibility()
        # Restore saved position or use default
        sx = _settings.get("window_x") or 100
        sy = _settings.get("window_y") or 100
        _window.move(sx, sy)
        threading.Timer(0.5, apply_acrylic).start()
        threading.Timer(0.8, apply_shadow).start()
        if _background_mode:
            _window.hide()
        else:
            _show_window()

    _window.events.loaded += on_loaded

    log("Starting event loop...")
    _run_ui()
    if _ipc_server is not None:
        _ipc_server.stop()


def _run_ui():
    """Retry the UI because WebView2 can still be warming up after logon."""
    for attempt, delay in enumerate((0, 20, 45), start=1):
        if delay:
            log(f"UI retry {attempt} in {delay}s")
            time.sleep(delay)
        try:
            webview.start(gui="edgechromium", http_server=True, debug=False)
            log("Event loop ended")
            return True
        except Exception as exc:
            log(f"start crashed: {exc}")
            import traceback
            log(traceback.format_exc())
    return False


if __name__ == "__main__":
    raise SystemExit(main())
