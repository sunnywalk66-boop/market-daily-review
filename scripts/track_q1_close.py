#!/usr/bin/env python3
"""
每日下午收盘（15:05–16:00）自动跟踪 2026.12–2027.Q1 核心板块与21只个股脚本
用法：
  python3 scripts/track_q1_close.py            # 拉取新浪实时收盘行情并更新 JSON 与 q1-2027-plan.html
  python3 scripts/track_q1_close.py --dry-run  # 仅打印最新信号不写盘
"""
import json
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "q1_2027_watchlist.json"
HTML_FILE = ROOT / "q1-2027-plan.html"


def fetch_sina_quotes(stocks):
    codes = [f"{s['market']}{s['code']}" for s in stocks]
    url = "https://hq.sinajs.cn/list=" + ",".join(codes)
    req = urllib.request.Request(
        url,
        headers={
            "Referer": "https://finance.sina.com.cn/",
            "User-Agent": "Mozilla/5.0",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        raw = resp.read().decode("gbk", errors="ignore")

    quotes = {}
    for line in raw.strip().splitlines():
        m = re.match(r'var hq_str_([a-z]{2}\d{6})="(.*)";', line.strip())
        if not m or not m.group(2):
            continue
        key, body = m.group(1), m.group(2)
        parts = body.split(",")
        if len(parts) < 32:
            continue
        prev_close = float(parts[2] or 0)
        price = float(parts[3] or 0)
        high = float(parts[4] or 0)
        low = float(parts[5] or 0)
        amount = float(parts[9] or 0) / 1e8  # 亿元
        date_str = parts[30]
        time_str = parts[31]
        if price > 0 and prev_close > 0:
            chg_pct = round((price - prev_close) / prev_close * 100, 2)
            quotes[key] = {
                "close": round(price, 2),
                "chg_pct": chg_pct,
                "high": round(high, 2),
                "low": round(low, 2),
                "amount_yi": round(amount, 2),
                "date": date_str,
                "time": time_str,
            }
    return quotes


def calc_signal(stock):
    p = stock["close"]
    if p <= stock["stop_loss"]:
        return "🚨 跌破止损线·严控风险"
    if p <= stock["sup_high"]:
        return "⭐ 落入低吸支撑区·可正T/分批买"
    if p >= stock["res_low"]:
        return "🔥 触及压力区·可反T高抛1/3"
    if stock["chg_pct"] >= 8.5:
        return "⚡ 单日加速·切忌追高"
    return "✅ 趋势持有·按均线观察"


def sync_html_payload(data):
    if not HTML_FILE.exists():
        return
    html = HTML_FILE.read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False)
    pattern = r"(/\*__WATCHLIST_DATA_START__\*/)(.*?)(/\*__WATCHLIST_DATA_END__\*/)"
    replacement = rf"\1\nconst WATCHLIST_DATA = {payload};\n\3"
    new_html, count = re.subn(pattern, replacement, html, flags=re.S)
    if count == 1:
        HTML_FILE.write_text(new_html, encoding="utf-8")
        print(f"[OK] 已同步最新收盘数据到 {HTML_FILE.name}")
    else:
        print("[WARN] 未在 HTML 中找到数据注入标记，跳过 HTML 同步")


def main():
    dry_run = "--dry-run" in sys.argv
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    try:
        quotes = fetch_sina_quotes(data["stocks"])
    except Exception as exc:
        print(f"[ERROR] 拉取实时行情失败: {exc}")
        sys.exit(1)

    updated = 0
    latest_date = None
    alerts = []
    for s in data["stocks"]:
        key = f"{s['market']}{s['code']}"
        q = quotes.get(key)
        if not q:
            continue
        s["close"] = q["close"]
        s["chg_pct"] = q["chg_pct"]
        s["amount_yi"] = q["amount_yi"]
        s["signal"] = calc_signal(s)
        latest_date = q["date"] or latest_date
        updated += 1
        if "低吸" in s["signal"] or "止损" in s["signal"] or "高抛" in s["signal"]:
            alerts.append(f"{s['name']}({s['close']}元/{s['chg_pct']:+.2f}%) -> {s['signal']}")

    now_label = f"{latest_date or datetime.now().strftime('%Y-%m-%d')} 15:00"
    data["meta"]["as_of"] = now_label

    if latest_date:
        logs = [x for x in data.get("daily_logs", []) if x.get("date") != latest_date]
        sector_avgs = {}
        for sec in data["sectors"]:
            items = [x["chg_pct"] for x in data["stocks"] if x["sector"] == sec["id"]]
            if items:
                sector_avgs[sec["name"]] = round(sum(items) / len(items), 2)
        best_sec = max(sector_avgs.items(), key=lambda kv: kv[1])[0] if sector_avgs else "均衡轮动"
        logs.insert(
            0,
            {
                "date": latest_date,
                "summary": f"收盘自动跟踪更新({updated}只标的)：领涨方向为「{best_sec}」。触发重点信号 {len(alerts)} 条。",
                "hot_sector": best_sec,
                "action_tip": "；".join(alerts[:4]) if alerts else "核心个股处于箱体中轴，维持底仓+机动仓纪律。",
            },
        )
        data["daily_logs"] = logs[:30]

    print(f"[INFO] 成功获取 {updated}/{len(data['stocks'])} 只个股收盘数据 ({now_label})")
    for line in alerts:
        print("  ", line)

    if not dry_run:
        DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        sync_html_payload(data)
        print(f"[OK] 已更新 {DATA_FILE}")


if __name__ == "__main__":
    main()
