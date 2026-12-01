#!/usr/bin/env python3
"""
每日下午收盘（北京时间 15:10 GitHub Actions 自动运行）跟踪 2026.12–2027.Q1 核心板块与21只个股脚本
内置三源自动容灾：腾讯财经 (qt.gtimg.cn) -> 新浪财经 (hq.sinajs.cn) -> 东方财富 (push2.eastmoney.com)
"""
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "q1_2027_watchlist.json"
HTML_FILE = ROOT / "q1-2027-plan.html"
BJT = timezone(timedelta(hours=8))


def fetch_tencent_quotes(stocks):
    codes = [f"{s['market']}{s['code']}" for s in stocks]
    url = "https://qt.gtimg.cn/q=" + ",".join(codes)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode("gbk", errors="ignore")

    quotes = {}
    for line in raw.strip().splitlines():
        m = re.match(r'v_([a-z]{2}\d{6})="(.*)";', line.strip())
        if not m or not m.group(2):
            continue
        key, body = m.group(1), m.group(2)
        p = body.split("~")
        if len(p) < 38:
            continue
        price = float(p[3] or 0)
        prev_close = float(p[4] or 0)
        chg_pct = float(p[32] or 0)
        amount_wan = float(p[37] or 0)  # 万元
        raw_dt = p[30] or ""  # YYYYMMDDHHMMSS
        date_str = f"{raw_dt[:4]}-{raw_dt[4:6]}-{raw_dt[6:8]}" if len(raw_dt) >= 8 else ""
        time_str = f"{raw_dt[8:10]}:{raw_dt[10:12]}" if len(raw_dt) >= 12 else ""
        if price > 0:
            if chg_pct == 0 and prev_close > 0:
                chg_pct = round((price - prev_close) / prev_close * 100, 2)
            quotes[key] = {
                "close": round(price, 2),
                "chg_pct": round(chg_pct, 2),
                "amount_yi": round(amount_wan / 10000.0, 2),
                "date": date_str,
                "time": time_str,
            }
    return quotes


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
    with urllib.request.urlopen(req, timeout=15) as resp:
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
        amount = float(parts[9] or 0) / 1e8
        date_str = parts[30]
        time_str = (parts[31] or "")[:5]
        if price > 0 and prev_close > 0:
            chg_pct = round((price - prev_close) / prev_close * 100, 2)
            quotes[key] = {
                "close": round(price, 2),
                "chg_pct": chg_pct,
                "amount_yi": round(amount, 2),
                "date": date_str,
                "time": time_str,
            }
    return quotes


def fetch_eastmoney_quotes(stocks):
    secids = [f"{'1' if s['market'] == 'sh' else '0'}.{s['code']}" for s in stocks]
    url = (
        "https://push2.eastmoney.com/api/qt/ulist.np/get?"
        "fltt=2&invt=2&fields=f2,f3,f6,f12,f13&secids=" + ",".join(secids)
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8", errors="ignore"))

    quotes = {}
    now_bjt = datetime.now(BJT)
    today_str = now_bjt.strftime("%Y-%m-%d")
    time_str = now_bjt.strftime("%H:%M")
    for item in (payload.get("data") or {}).get("diff") or []:
        code = str(item.get("f12", ""))
        mkt = "sh" if item.get("f13") == 1 else "sz"
        price = item.get("f2")
        chg = item.get("f3")
        amt = item.get("f6")
        if isinstance(price, (int, float)) and price > 0:
            quotes[f"{mkt}{code}"] = {
                "close": round(float(price), 2),
                "chg_pct": round(float(chg or 0), 2),
                "amount_yi": round(float(amt or 0) / 1e8, 2),
                "date": today_str,
                "time": time_str,
            }
    return quotes


def fetch_quotes_with_fallback(stocks):
    for name, fn in [
        ("Tencent", fetch_tencent_quotes),
        ("Sina", fetch_sina_quotes),
        ("Eastmoney", fetch_eastmoney_quotes),
    ]:
        try:
            q = fn(stocks)
            if len(q) >= len(stocks) // 2:
                print(f"[INFO] 行情源命中: {name} ({len(q)}/{len(stocks)}只)")
                return q
            print(f"[WARN] {name} 返回数量不足 ({len(q)}), 尝试下一数据源")
        except Exception as exc:
            print(f"[WARN] {name} 拉取失败: {exc}")
    raise RuntimeError("所有免费行情数据源均拉取失败")


def calc_signal(stock):
    p = stock["close"]
    if p <= stock["stop_loss"]:
        return "🚨 跌破止损线·严控风险"
    if p <= stock["sup_high"]:
        return "⭐ 落入低吸支撑区·可正T/低吸"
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
    quotes = fetch_quotes_with_fallback(data["stocks"])

    updated = 0
    dates = []
    times = []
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
        if q.get("date"):
            dates.append(q["date"])
        if q.get("time"):
            times.append(q["time"])
        updated += 1
        if any(k in s["signal"] for k in ("低吸", "止损", "高抛", "加速")):
            alerts.append(f"{s['name']}({s['close']:.2f}/{s['chg_pct']:+.2f}%) {s['signal']}")

    latest_date = max(dates) if dates else datetime.now(BJT).strftime("%Y-%m-%d")
    latest_time = max(times) if times else datetime.now(BJT).strftime("%H:%M")
    phase = "收盘" if latest_time >= "15:00" else ("午盘" if "11:29" <= latest_time <= "13:00" else "盘中")
    now_label = f"{latest_date} {latest_time} ({phase})"
    data["meta"]["as_of"] = now_label

    sector_stats = []
    for sec in data["sectors"]:
        items = [x["chg_pct"] for x in data["stocks"] if x["sector"] == sec["id"]]
        if items:
            avg = round(sum(items) / len(items), 2)
            sector_stats.append((sec["name"], avg))
    sector_stats.sort(key=lambda x: x[1], reverse=True)
    best_sec = f"{sector_stats[0][0]} ({sector_stats[0][1]:+.2f}%)" if sector_stats else "均衡轮动"
    sec_brief = " | ".join(f"{n.split(' ')[0]} {v:+.2f}%" for n, v in sector_stats)

    top_up = sorted(data["stocks"], key=lambda x: x["chg_pct"], reverse=True)[:3]
    top_dn = sorted(data["stocks"], key=lambda x: x["chg_pct"])[:2]
    up_str = "、".join(f"{x['name']}({x['chg_pct']:+.2f}%)" for x in top_up)
    dn_str = "、".join(f"{x['name']}({x['chg_pct']:+.2f}%)" for x in top_dn)

    logs = [x for x in data.get("daily_logs", []) if x.get("date") != latest_date]
    logs.insert(
        0,
        {
            "date": latest_date,
            "hot_sector": best_sec,
            "summary": f"板块均值：{sec_brief}。领涨：{up_str}；走弱：{dn_str}。",
            "action_tip": "；".join(alerts[:5]) if alerts else "21只核心标的均处于箱体安全区间，维持底仓+10%机动现金纪律。",
        },
    )
    data["daily_logs"] = logs[:45]

    print(f"[INFO] 更新完成 {updated}/{len(data['stocks'])} 只 ({now_label})")
    print(f"[INFO] 板块表现: {sec_brief}")
    for line in alerts:
        print("  ", line)

    if not dry_run:
        DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        sync_html_payload(data)
        print(f"[OK] 已写入 {DATA_FILE}")


if __name__ == "__main__":
    main()
