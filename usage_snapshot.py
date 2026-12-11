"""Build compact usage data for the YIERBUBU floating panel."""
import datetime as dt


def _stat(usage_store, sk_id):
    if usage_store is None:
        return {"tokens": 0, "requests": 0}
    return usage_store.daily_stats(sk_id)


def build_usage_snapshot(entries, usage_store, gateway_running,
                         gateway_port, manual_next_sk_id="",
                         runtime_status=None):
    runtime_status = runtime_status or {}
    today_cost = 0.0
    today_requests = 0
    today_tokens = 0
    items = []
    for entry in entries or []:
        sk_id = str(entry.get("id") or "")
        if not sk_id:
            continue
        cost = float(
            usage_store.today_cost(sk_id) if usage_store is not None else 0.0
        )
        stat = _stat(usage_store, sk_id)
        today_cost += cost
        today_requests += int(stat.get("requests") or 0)
        today_tokens += int(stat.get("tokens") or 0)
        if not entry.get("enabled", True):
            continue
        runtime = runtime_status.get(sk_id) or {}
        items.append({
            "id": sk_id,
            "name": str(entry.get("name") or sk_id),
            "today_cost": round(cost, 6),
            "month_cost": round(float(
                usage_store.month_cost(sk_id)
                if usage_store is not None else 0.0
            ), 6),
            "today_requests": int(stat.get("requests") or 0),
            "today_tokens": int(stat.get("tokens") or 0),
            "balance": runtime.get("balance"),
            "available": bool(runtime.get("is_available", True)),
            "suspended": bool(runtime.get("suspended", False)),
            "enabled": True,
            "is_default": bool(entry.get("is_default", False)),
        })
    manual_id = str(manual_next_sk_id or "").strip()
    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "gateway_running": bool(gateway_running),
        "gateway_port": gateway_port,
        "today_cost": round(today_cost, 6),
        "today_requests": today_requests,
        "today_tokens": today_tokens,
        "manual_next_sk_id": manual_id,
        "active_mode": "manual" if manual_id else "automatic",
        "sk_items": items,
    }
