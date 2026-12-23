#!/usr/bin/env python3
"""
每日下午收盘（北京时间 15:10 GitHub Actions 自动运行）全量跟踪：
1. 精选6核心股 + 4替补池（同步 index.html 与 q1-2027-plan.html）
2. 完整20股实战池（11只实际持仓体检 + 9只国产替代最强/AI/机器人推荐）
发现破位红灯或抵达高抛/换仓目标区立刻预警，内置腾讯 -> 新浪 -> 东方财富三源自动容灾！
"""
import json
import re
import socket
import sys
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

# Force IPv4 to avoid intermittent IPv6 unreachable in cloud VMs
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(*args, **kwargs):
    return [r for r in _orig_getaddrinfo(*args, **kwargs) if r[0] == socket.AF_INET]
socket.getaddrinfo = _ipv4_getaddrinfo

ROOT = Path(__file__).resolve().parent.parent
DATA_FILE = ROOT / "data" / "q1_2027_watchlist.json"
Q1_HTML_FILE = ROOT / "q1-2027-plan.html"
INDEX_HTML_FILE = ROOT / "index.html"
BJT = timezone(timedelta(hours=8))


def round_px(val, code=""):
    is_etf = str(code).startswith(("159", "16", "51", "56", "58"))
    return round(float(val), 3) if (is_etf or float(val) < 2.0) else round(float(val), 2)


def dedupe_stocks(stock_lists):
    seen = {}
    for lst in stock_lists:
        for s in lst:
            key = f"{s['market']}{s['code']}"
            if key not in seen:
                seen[key] = s
    return list(seen.values())


def fetch_tencent_quotes(stocks):
    codes = [f"{s['market']}{s['code']}" for s in stocks]
    url = "https://qt.gtimg.cn/q=" + ",".join(codes)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode("gbk", errors="ignore")

    quotes = {}
    for line in raw.strip().splitlines():
        m = re.match(r'v_(us[A-Za-z.]+|hk\d{5}|[a-z]{2}\d{6})="(.*)";', line.strip())
        if not m or not m.group(2):
            continue
        key, body = m.group(1), m.group(2)
        p = body.split("~")
        if len(p) < 35:
            continue
        price = float(p[3] or 0)
        prev_close = float(p[4] or 0)
        chg_pct = float(p[32] or 0)
        amt_raw = float(p[37] or 0) if len(p) > 37 and p[37] else 0.0
        if key.startswith("us"):
            amount_yi = round(amt_raw / 1e8, 2) if amt_raw > 1e6 else round(amt_raw / 10000.0, 2)
        elif key.startswith("hk"):
            amount_yi = round(amt_raw / 1e8, 2) if amt_raw > 1e6 else round(amt_raw / 10000.0, 2)
        else:
            amount_yi = round(amt_raw / 10000.0, 2)
        raw_dt = p[30] or ""
        if key.startswith(("sh", "sz")) and len(raw_dt) >= 12 and raw_dt[:8].isdigit():
            date_str = f"{raw_dt[:4]}-{raw_dt[4:6]}-{raw_dt[6:8]}"
            time_str = f"{raw_dt[8:10]}:{raw_dt[10:12]}"
        else:
            date_str, time_str = "", ""
        if price > 0:
            if chg_pct == 0 and prev_close > 0:
                chg_pct = round((price - prev_close) / prev_close * 100, 2)
            quotes[key] = {
                "close": round_px(price, key[2:]) if key.startswith(("sh", "sz")) else round(price, 2),
                "chg_pct": round(chg_pct, 2),
                "amount_yi": amount_yi,
                "date": date_str,
                "time": time_str,
            }
    return quotes


def fetch_sina_quotes(stocks):
    codes = [f"{s['market']}{s['code']}" for s in stocks]
    url = "https://hq.sinajs.cn/list=" + ",".join(codes)
    req = urllib.request.Request(
        url,
        headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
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
                "close": round_px(price, key[2:]),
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
                "close": round_px(price, code),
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
    grp = stock.get("group", "")
    is_standby = stock.get("sector") == "standby"
    swap_to = stock.get("swap_to") or "国产替代强势股"

    if grp == "holding_rotate":
        if p <= stock["stop_loss"]:
            return f"🔴 红灯破位！立刻止损换→{swap_to}"
        if p >= stock["res_low"]:
            return f"🎯 抵达换仓/锁盈区！执行高抛换→{swap_to}"
        if stock["chg_pct"] <= -5.0:
            return f"🚨 破位急跌预警·反抽清/破{stock['stop_loss']}止损"
        return f"⚠️ 待换仓观察·借反抽切→{swap_to}"

    s_sup = stock.get("strong_sup") or stock["stop_loss"]
    if p <= stock["stop_loss"]:
        if is_standby:
            return "🚫 替补破位·暂不考虑"
        return f"🔴 红灯破位！立刻调仓换→{swap_to}"
    if p <= s_sup:
        if is_standby:
            return "🚫 替补破位·暂不考虑"
        return f"🔴 破强支撑红线·破位预警→{swap_to}"
    if p <= stock["sup_high"]:
        return "⭐ 替补已进低吸区·随时可切入" if is_standby else "⭐ 落入支撑区·可分批低吸"
    if p >= stock["res_low"]:
        return "🔥 触及压力位·可逢高锁利"
    if stock["chg_pct"] >= 8.5:
        return "⚡ 单日加速·切忌追高"
    if not is_standby and stock["chg_pct"] <= -5.5:
        return "🟡 黄灯急跌预警·紧盯强支撑"
    return "✅ 替补蓄势待命" if is_standby else "✅ 绿灯持股·严守强支撑"


def sync_html_payload(data):
    payload = json.dumps(data, ensure_ascii=False)
    for target, start_tok, end_tok, var_name in [
        (Q1_HTML_FILE, "/*__WATCHLIST_DATA_START__*/", "/*__WATCHLIST_DATA_END__*/", "WATCHLIST_DATA"),
        (INDEX_HTML_FILE, "/*__Q1_PLAN_DATA_START__*/", "/*__Q1_PLAN_DATA_END__*/", "Q1_PLAN_DATA"),
    ]:
        if not target.exists():
            continue
        html = target.read_text(encoding="utf-8")
        pattern = re.escape(start_tok) + r".*?" + re.escape(end_tok)
        replacement = f"{start_tok}\nconst {var_name} = {payload};\n{end_tok}"
        new_html, count = re.subn(pattern, lambda _: replacement, html, flags=re.S)
        if count == 1:
            target.write_text(new_html, encoding="utf-8")
            print(f"[OK] 已同步最新收盘数据到 {target.name}")
        else:
            print(f"[WARN] 未在 {target.name} 中找到注入标记，跳过")


def main():
    dry_run = "--dry-run" in sys.argv
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    core_stocks = data.get("stocks", [])
    full_stocks = data.get("full_portfolio", [])
    us_core = data.get("us_core", [])
    hk_core = data.get("hk_core", [])
    unique_cn = dedupe_stocks([core_stocks, full_stocks])
    quotes = fetch_quotes_with_fallback(unique_cn)
    if us_core or hk_core:
        try:
            global_quotes = fetch_tencent_quotes(us_core + hk_core)
            quotes.update(global_quotes)
            print(f"[INFO] 美港股行情同步: {len(global_quotes)}/{len(us_core)+len(hk_core)}只")
        except Exception as exc:
            print(f"[WARN] 美港股行情拉取失败(保留上次数据): {exc}")

    dates, times = [], []
    updated_core, updated_full = 0, 0
    swap_alerts, rotate_alerts, buy_alerts = [], [], []

    for s in core_stocks:
        q = quotes.get(f"{s['market']}{s['code']}")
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
        updated_core += 1

    for s in full_stocks:
        q = quotes.get(f"{s['market']}{s['code']}")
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
        updated_full += 1
        is_etf = str(s["code"]).startswith(("159", "16", "51", "56", "58"))
        px_fmt = f"{s['close']:.3f}" if (is_etf or s["close"] < 2) else f"{s['close']:.2f}"
        if "红灯破位" in s["signal"] or "破位急跌" in s["signal"]:
            swap_alerts.append(f"{s['name']}({px_fmt}/{s['chg_pct']:+.2f}%) {s['signal']}")
        elif "抵达换仓" in s["signal"]:
            rotate_alerts.append(f"{s['name']}({px_fmt}/{s['chg_pct']:+.2f}%) {s['signal']}")
        elif "低吸" in s["signal"] or "压力位" in s["signal"]:
            buy_alerts.append(f"{s['name']}({px_fmt}/{s['chg_pct']:+.2f}%) {s['signal']}")

    for s in us_core + hk_core:
        q = quotes.get(f"{s['market']}{s['code']}")
        if not q:
            continue
        s["close"] = q["close"]
        s["chg_pct"] = q["chg_pct"]
        if q.get("amount_yi"):
            s["amount_yi"] = q["amount_yi"]
        s["signal"] = calc_signal(s)

    # Auto-refresh capital flow (1D/5D main-force net inflow) & technicals (MA5/20/60, vol_ratio, tech_tag) for consumer_5, robot_4, and key holdings (300503/300496/002415)
    for s in full_stocks:
        if s.get("group") not in ("consumer_5", "robot_4") and s.get("code") not in ("300454", "300496", "002415", "002979", "300058", "300475", "605133", "605499", "002371"):
            continue
        sym = f"{s['market']}{s['code']}"
        try:
            u_kl = (
                "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen=65"
            )
            kl = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(u_kl, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}),
                    timeout=10,
                ).read().decode("utf-8")
            )
            if kl:
                closes = [float(r["close"]) for r in kl]
                vols = [float(r["volume"]) for r in kl]
                if len(closes) >= 5:
                    s["ma5"] = round_px(sum(closes[-5:]) / 5, s["code"])
                if len(closes) >= 20:
                    s["ma20"] = round_px(sum(closes[-20:]) / 20, s["code"])
                if len(closes) >= 60:
                    s["ma60"] = round_px(sum(closes[-60:]) / 60, s["code"])
                if len(vols) >= 6 and sum(vols[-6:-1]) > 0:
                    s["vol_ratio"] = round(vols[-1] / (sum(vols[-6:-1]) / 5), 2)
                c_px = s["close"]
                if c_px >= s.get("ma5", 0) >= s.get("ma20", 0) >= s.get("ma60", 0) and s.get("ma60", 0) > 0:
                    s["tech_tag"] = "📈 均线完美多头排列"
                elif c_px >= s.get("ma60", 0) and c_px >= s.get("ma20", 0):
                    s["tech_tag"] = "🔥 站稳MA20/MA60多头"
                elif c_px >= s.get("ma20", 0):
                    s["tech_tag"] = "⚖️ MA20上方蓄势整理"
                else:
                    s["tech_tag"] = "⚠️ 失守MA20偏弱观察"
        except Exception as exc:
            print(f"[WARN] consumer_5 kline {sym}: {exc}")
        try:
            u_fl = (
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                f"MoneyFlow.ssl_qsfx_lscjfb?page=1&num=5&sort=opendate&asc=0&daima={sym}"
            )
            fl = json.loads(
                urllib.request.urlopen(
                    urllib.request.Request(u_fl, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}),
                    timeout=10,
                ).read().decode("utf-8")
            )
            if fl:
                s["flow_1d_wan"] = round((float(fl[0].get("r0_net", 0)) + float(fl[0].get("r1_net", 0))) / 1e4, 0)
                s["flow_5d_wan"] = round(
                    sum(float(x.get("r0_net", 0)) + float(x.get("r1_net", 0)) for x in fl) / 1e4, 0
                )
        except Exception as exc:
            print(f"[WARN] consumer_5 flow {sym}: {exc}")

    # Auto-refresh five_themes_10 & ssf_10 quotes and 1D/5D main-force flows
    extra_items = []
    for key_pool in ("five_themes_10", "ssf_10"):
        pool_obj = data.get(key_pool)
        if isinstance(pool_obj, dict) and isinstance(pool_obj.get("items"), list):
            extra_items.extend(pool_obj["items"])
    if extra_items:
        extra_req = []
        seen_ex = set()
        for it in extra_items:
            c = str(it.get("code", ""))
            m = it.get("market") or ("sh" if c.startswith(("6", "5")) else "sz")
            sym = f"{m}{c}"
            if sym not in seen_ex:
                seen_ex.add(sym)
                extra_req.append({"market": m, "code": c})
        try:
            ex_quotes = fetch_tencent_quotes(extra_req)
            quotes.update(ex_quotes)
        except Exception as exc:
            print(f"[WARN] five_themes/ssf quotes: {exc}")
        flow_cache = {}
        for req_s in extra_req:
            sym = f"{req_s['market']}{req_s['code']}"
            try:
                u_fl = (
                    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
                    f"MoneyFlow.ssl_qsfx_lscjfb?page=1&num=5&sort=opendate&asc=0&daima={sym}"
                )
                fl = json.loads(
                    urllib.request.urlopen(
                        urllib.request.Request(u_fl, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}),
                        timeout=10,
                    ).read().decode("utf-8")
                )
                if fl:
                    f1 = round((float(fl[0].get("r0_net", 0)) + float(fl[0].get("r1_net", 0))) / 1e4, 0)
                    f5 = round(sum(float(x.get("r0_net", 0)) + float(x.get("r1_net", 0)) for x in fl) / 1e4, 0)
                    flow_cache[sym] = (f1, f5)
            except Exception as exc:
                print(f"[WARN] pool flow {sym}: {exc}")
        for it in extra_items:
            c = str(it.get("code", ""))
            m = it.get("market") or ("sh" if c.startswith(("6", "5")) else "sz")
            sym = f"{m}{c}"
            if sym in quotes:
                it["close"] = quotes[sym]["close"]
                it["chg_pct"] = quotes[sym]["chg_pct"]
            if sym in flow_cache:
                it["flow_1d_wan"], it["flow_5d_wan"] = flow_cache[sym]

    latest_date = max(dates) if dates else datetime.now(BJT).strftime("%Y-%m-%d")
    latest_time = max(times) if times else datetime.now(BJT).strftime("%H:%M")
    phase = "收盘" if latest_time >= "15:00" else ("午盘" if "11:29" <= latest_time <= "13:00" else "盘中")
    now_label = f"{latest_date} {latest_time} ({phase})"
    data["meta"]["as_of"] = now_label

    core5 = [x for x in full_stocks if x.get("group") in ("holding_keep", "rec_domestic")]
    etf3 = [x for x in full_stocks if x.get("group") == "rec_etf"]
    hold_stocks = [x for x in full_stocks if x.get("holding")]
    avg_c5 = round(sum(x["chg_pct"] for x in core5) / max(1, len(core5)), 2)
    avg_etf = round(sum(x["chg_pct"] for x in etf3) / max(1, len(etf3)), 2)
    avg_hold = round(sum(x["chg_pct"] for x in hold_stocks) / max(1, len(hold_stocks)), 2)
    n_c5, n_etf, n_hold, n_full = len(core5), len(etf3), len(hold_stocks), len(full_stocks)

    top_up = sorted(full_stocks, key=lambda x: x["chg_pct"], reverse=True)[:3]
    top_dn = sorted(full_stocks, key=lambda x: x["chg_pct"])[:2]
    up_str = "、".join(f"{x['name']}({x['chg_pct']:+.2f}%)" for x in top_up)
    dn_str = "、".join(f"{x['name']}({x['chg_pct']:+.2f}%)" for x in top_dn)

    tips = []
    if swap_alerts:
        tips.append("🚨 破位警报：" + "；".join(swap_alerts[:3]))
    if rotate_alerts:
        tips.append("🎯 清仓/换股触发：" + "；".join(rotate_alerts[:3]))
    if buy_alerts:
        tips.append("⭐ 支撑/压力触发：" + "；".join(buy_alerts[:4]))
    if not tips:
        tips.append("实盘核心+待配标的全部绿灯运行，严守强支撑与15%现金纪律！")
    tip_text = " | ".join(tips)

    anomalies = []
    for s in full_stocks + us_core + hk_core:
        p = s["close"]
        chg = s["chg_pct"]
        grp = s.get("group", "")
        mkt = s.get("market", "")
        is_etf = str(s["code"]).startswith(("159", "16", "51", "56", "58"))
        cur_pfx = "$" if mkt == "us" else ("HK$" if mkt == "hk" else "")
        mkt_tag = "🇺🇸" if mkt == "us" else ("🇭🇰" if mkt == "hk" else "")
        px_fmt = f"{cur_pfx}{p:.3f}" if (is_etf or p < 2) else f"{cur_pfx}{p:.2f}"
        s_sup = s.get("strong_sup") or s.get("stop_loss") or 0
        w_sup = s.get("weak_sup") or s.get("sup_high") or 0
        w_res = s.get("weak_res") or s.get("res_low") or 0
        s_res = s.get("strong_res") or s.get("res_high") or 0
        swap_to = s.get("swap_to") or "替补池标的"

        if p <= s_sup and s_sup > 0:
            anomalies.append({
                "level": "danger",
                "tag": f"🔴 {mkt_tag}破强支撑异动",
                "name": s["name"],
                "code": s["code"],
                "price": px_fmt,
                "chg_pct": chg,
                "msg": f"现价 {px_fmt} 跌破强支撑 {cur_pfx}{s_sup}！触发止损/换仓预警，建议切换→{swap_to}。"
            })
        elif grp == "holding_rotate" and p >= (s.get("res_low") or w_res):
            anomalies.append({
                "level": "warn",
                "tag": "🎯 旧股反抽清仓触发",
                "name": s["name"],
                "code": s["code"],
                "price": px_fmt,
                "chg_pct": chg,
                "msg": f"旧持仓现价 {px_fmt} 已进入反抽清仓区({s.get('res_low')}–{s.get('res_high')})，按计划果断清仓归拢主线！"
            })
        elif chg <= -3.5:
            anomalies.append({
                "level": "danger",
                "tag": f"⚡ {mkt_tag}急跌异动预警",
                "name": s["name"],
                "code": s["code"],
                "price": px_fmt,
                "chg_pct": chg,
                "msg": f"单日急跌 {chg:+.2f}%（现价 {px_fmt}），紧盯强支撑 {cur_pfx}{s_sup}，严禁盲目抄底！"
            })
        elif chg >= 4.0 or (is_etf and chg >= 2.5):
            anomalies.append({
                "level": "hot",
                "tag": f"🚀 {mkt_tag}放量急涨异动",
                "name": s["name"],
                "code": s["code"],
                "price": px_fmt,
                "chg_pct": chg,
                "msg": f"单日大涨 {chg:+.2f}%（现价 {px_fmt}），严禁次日早盘情绪追高，回踩弱支撑 {cur_pfx}{w_sup} 附近再分批！"
            })
        elif grp in ("holding_keep", "rec_domestic", "rec_etf", "us_core", "hk_core") and p >= w_res and w_res > 0:
            anomalies.append({
                "level": "hot",
                "tag": f"🔥 {mkt_tag}触及弱压力区",
                "name": s["name"],
                "code": s["code"],
                "price": px_fmt,
                "chg_pct": chg,
                "msg": f"现价 {px_fmt} 逼近弱压力 {cur_pfx}{w_res}（强压 {cur_pfx}{s_res}），关注放量突破或先锁部分利润。"
            })
        elif grp in ("holding_keep", "rec_domestic", "rec_etf") and p <= (s.get("sup_high") or w_sup) and w_sup > 0:
            anomalies.append({
                "level": "buy",
                "tag": f"⭐ {mkt_tag}落入支撑低吸区",
                "name": s["name"],
                "code": s["code"],
                "price": px_fmt,
                "chg_pct": chg,
                "msg": f"现价 {px_fmt} 回踩至弱支撑 {cur_pfx}{w_sup} 附近（强支撑 {cur_pfx}{s_sup}），符合分批建仓/加仓条件，守强支撑即可。"
            })

    # Sort anomalies by severity: danger -> warn -> hot -> buy
    sev_rank = {"danger": 0, "warn": 1, "hot": 2, "buy": 3}
    anomalies.sort(key=lambda x: sev_rank.get(x["level"], 9))
    data["anomalies"] = anomalies

    logs = [x for x in data.get("daily_logs", []) if x.get("date") != latest_date]
    logs.insert(
        0,
        {
            "date": latest_date,
            "hot_sector": f"核心{n_c5}股 {avg_c5:+.2f}% | 精选{n_etf}ETF {avg_etf:+.2f}%",
            "summary": f"{n_full}标的{phase}体检：核心{n_c5}股均值 {avg_c5:+.2f}%、精选{n_etf}ETF均值 {avg_etf:+.2f}%、现持仓{n_hold}股均值 {avg_hold:+.2f}%。领涨：{up_str}；回撤：{dn_str}。异动提醒：{len(anomalies)}条。",
            "action_tip": tip_text,
        },
    )
    data["daily_logs"] = logs[:45]

    # Sync live actual performance into calendar_plan & roll today / next-3-trading-days spotlight
    cal_plan = data.get("calendar_plan") or []
    if cal_plan:
        sh_close, sh_chg = None, None
        try:
            idx_q = fetch_tencent_quotes([{"market": "sh", "code": "000001"}])
            if "sh000001" in idx_q:
                sh_close = idx_q["sh000001"]["close"]
                sh_chg = idx_q["sh000001"]["chg_pct"]
        except Exception as exc:
            print(f"[WARN] 上证指数拉取失败: {exc}")

        trading_days = [c for c in cal_plan if c.get("level") != "holiday"]
        # Before official close (15:00), today is still in the active 3-day window; after close, roll to next 3
        next3_dates = [
            c["date"] for c in trading_days
            if (c["date"] >= latest_date if phase != "收盘" else c["date"] > latest_date)
        ][:3]
        for c in cal_plan:
            c["is_today"] = (c["date"] == latest_date)
            c["is_next3"] = (c["date"] in next3_dates)
            if c["date"] == latest_date:
                c["actual"] = {
                    "as_of": now_label,
                    "phase": phase,
                    "sh_close": sh_close,
                    "sh_chg": sh_chg,
                    "hold_avg": avg_hold,
                    "core_avg": avg_c5,
                    "etf_avg": avg_etf,
                    "up_str": up_str,
                    "dn_str": dn_str,
                    "anom_cnt": len(anomalies),
                    "summary": f"{phase}实况：上证 {sh_close}({sh_chg:+.2f}%) | 已持{n_hold}核均值 {avg_hold:+.2f}% | 领涨：{up_str}；回撤：{dn_str}" if sh_close else f"{phase}实况：已持{n_hold}核均值 {avg_hold:+.2f}% | 领涨：{up_str}",
                }
        if isinstance(data.get("calendar_meta"), dict):
            data["calendar_meta"]["updated"] = now_label

    # 全量 A股(五源) + 港股(双源) 资金面交叉验证（同花顺 + 通达信 + 腾讯 + 东财 + 新浪）
    try:
        from capital_flow_multi import analyze_all_cn_and_hk
        cn_targets = []
        seen_cn = set()

        def _add_cn(code, name, tag):
            c = str(code).strip()
            if c and c not in seen_cn and not c.startswith(("159", "16", "51", "56", "58")):
                seen_cn.add(c)
                cn_targets.append({"code": c, "name": name, "tag": tag})

        # 1. 当前实盘持仓 & 观察池 (full_portfolio)
        grp_label = {
            "holding_keep": "🏆实盘持有",
            "holding_rotate": "⚠️待清/减",
            "rec_domestic": "🔥真龙池",
            "robot_4": "🤖机器人",
            "consumer_5": "🛍️消费",
        }
        for s in data.get("full_portfolio", []):
            if s.get("market") in ("sh", "sz"):
                _add_cn(s["code"], s["name"], grp_label.get(s.get("group", ""), "A股"))

        # 2. 五大主线10强池 (five_themes_10)
        ft = data.get("five_themes_10") or {}
        for st in (ft.get("items") or []):
            tname = st.get("theme") or "五大主线"
            _add_cn(st.get("code", ""), st.get("name", ""), f"主线·{tname[:4]}")

        # 3. 社保基金10强 (ssf_10)
        ssf = data.get("ssf_10") or {}
        for st in (ssf.get("items") or []):
            _add_cn(st.get("code", ""), st.get("name", ""), "🏛️社保10强")

        # 4. 全部港股核心 (hk_core)
        hk_targets = []
        seen_hk = set()
        for s in data.get("hk_core", []):
            c5 = str(s.get("code", "")).strip().zfill(5)
            if c5 and c5 not in seen_hk:
                seen_hk.add(c5)
                hk_targets.append({"code": c5, "name": s.get("name", ""), "tag": s.get("sector") or "港股核心"})

        if cn_targets or hk_targets:
            cf_report = analyze_all_cn_and_hk(cn_targets, hk_targets, date_str=latest_date)
            data["capital_flow_multi"] = cf_report

            # 将精简多源资金面字段回写到 full_portfolio 与 hk_core 每张个股卡片
            cn_map = {r["code"]: r for r in cf_report.get("stocks", [])}
            for s in data.get("full_portfolio", []):
                r = cn_map.get(str(s.get("code", "")).strip())
                if r:
                    c = r["consensus"]
                    s["cf_multi"] = {
                        "qq_20d": r["qq"].get("net_20d_yi") if r["qq"] else None,
                        "em_10d": r["em"].get("net_10d_yi") if r["em"] else None,
                        "em_1d": r["em"].get("net_1d_yi") if r["em"] else None,
                        "sina_20d": r["sina"].get("net_20d_yi") if r["sina"] else None,
                        "lock_20d": c["avg_lock_20d_pct"],
                        "mf_cost": c["avg_mf_cost"],
                        "mf_pnl": c["mf_pnl_pct"],
                        "verdict": c["verdict"],
                        "pos_src": c["pos_sources"],
                        "tags": c["extra_tags"],
                    }

            hk_map = {r["code"]: r for r in cf_report.get("hk_stocks", [])}
            for s in data.get("hk_core", []):
                c5 = str(s.get("code", "")).strip().zfill(5)
                r = hk_map.get(c5)
                if r:
                    s["cf_hk"] = {
                        "net_1d": r["net_1d_yi"],
                        "super_1d": r["super_1d_yi"],
                        "net_5d": r["net_5d_yi"],
                        "net_10d": r["net_10d_yi"],
                        "ratio": r["net_ratio_pct"],
                        "vwap_20d": r["vwap_20d"],
                        "pnl_vwap": r["pnl_vs_vwap_pct"],
                        "up_vol": r["up_vol_20d_pct"],
                        "verdict": r["verdict"],
                    }

            print(
                f"[INFO] 全量资金面交叉验证完成: A股 {len(cf_report.get('stocks', []))} 只(五源) + "
                f"港股 {len(cf_report.get('hk_stocks', []))} 只(双源)"
            )
    except Exception as exc:
        print(f"[WARN] 五源资金面交叉验证跳过: {exc}")

    print(f"[INFO] 更新完成 核心{updated_core}/{len(core_stocks)} | 全量{n_full}标的 {updated_full}/{n_full} ({now_label})")
    print(f"[INFO] 核心{n_c5}股 {avg_c5:+.2f}% | 精选{n_etf}ETF {avg_etf:+.2f}% | 现持仓{n_hold}股 {avg_hold:+.2f}% | 异动{len(anomalies)}条")
    for a in anomalies:
        print(f"  [{a['tag']}] {a['name']}({a['price']}/{a['chg_pct']:+.2f}%) {a['msg']}")

    if not dry_run:
        DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        sync_html_payload(data)
        print(f"[OK] 已写入 {DATA_FILE}")


if __name__ == "__main__":
    main()
