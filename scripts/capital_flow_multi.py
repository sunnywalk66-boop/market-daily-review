#!/usr/bin/env python3
"""
多源 A 股资金面交叉验证引擎（零第三方依赖 · 纯标准库 · GitHub Actions 100% 兼容）
数据源整合自开源项目 simonlin1212/a-stock-data (Apache-2.0) 及多源公开行情接口：
  1. 同花顺 (THS): 人气热榜 Top100 / 当日强势股题材归因 / 沪股通北向实时分钟流向
  2. 通达信 (TDX): 通达信数据中心(page3.tdx.com.cn / hot.icfqs.com) 个股龙虎榜营业部席位 / 全市场大宗交易
  3. 腾讯财经 (QQ): 个股近20日主力净流入 + 当日超大/大/中/小单四档 + 行业板块资金流排行（零封IP）
  4. 东方财富 (EM): 个股近20日主力/超大单/大单资金流（带温和节流防封，自动容灾）
  5. 新浪财经 (Sina): 个股近20日主力净流入 + 20日主力锁仓率 + 20日加权主力成本

用法：
  python3 scripts/capital_flow_multi.py 002371 300454 002131 605499
  python3 scripts/capital_flow_multi.py --watchlist   # 扫描当前持仓+核心池并输出JSON/表格
"""
from __future__ import annotations

import concurrent.futures
import json
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

# 强制 IPv4，规避云主机 IPv6 偶发超时
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(*args, **kwargs):
    return [r for r in _orig_getaddrinfo(*args, **kwargs) if r[0] == socket.AF_INET]
socket.getaddrinfo = _ipv4_getaddrinfo

BJT = timezone(timedelta(hours=8))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_EM_LOCK = threading.Lock()
_EM_LAST_TS = 0.0


def _market_prefix(code: str) -> str:
    c = str(code).strip()
    if c.startswith(("sh", "sz", "bj")):
        return c[:2]
    if c.startswith(("6", "5", "9")):
        return "sh"
    if c.startswith(("4", "8")):
        return "bj"
    return "sz"


def _norm_code(code: str) -> str:
    c = str(code).strip().lower()
    if c.startswith(("sh", "sz", "bj")):
        return c[2:]
    return c


def _http_get_json(url: str, headers: dict | None = None, timeout: int = 8) -> dict | list:
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
    return json.loads(raw)


def _http_post_json(url: str, body: dict, headers: dict | None = None, timeout: int = 8) -> dict:
    hdrs = {"User-Agent": UA, "Content-Type": "text/plain;charset=UTF-8"}
    if headers:
        hdrs.update(headers)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
    return json.loads(raw)


# =============================================================================
# 1. 同花顺 (THS / 10jqka) — 人气热榜 + 强势股归因 + 沪股通北向分钟流向
# =============================================================================
def fetch_ths_hot_list(period: str = "day") -> dict[str, dict]:
    """同花顺实时人气热榜 Top100，返回 {6位代码: {...}}。"""
    url = (
        "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock"
        f"?stock_type=a&type={period}&list_type=normal"
    )
    try:
        j = _http_get_json(url, timeout=8)
        lst = ((j.get("data") or {}).get("stock_list")) or []
        out = {}
        for it in lst:
            code = str(it.get("code") or "").strip()
            if not code:
                continue
            tag = it.get("tag") or {}
            out[code] = {
                "rank": it.get("order"),
                "name": it.get("name"),
                "heat": it.get("rate"),
                "pct": round(float(it.get("rise_and_fall") or 0), 2),
                "rank_chg": it.get("hot_rank_chg"),
                "concepts": (tag.get("concept_tag") or [])[:4],
                "pop_tag": tag.get("popularity_tag", ""),
            }
        return out
    except Exception:
        return {}


def fetch_ths_hot_reason(date_str: str | None = None) -> dict[str, dict]:
    """同花顺当日强势股归因，返回 {6位代码: {reason, dde_net, pct, turnover}}。"""
    if not date_str:
        date_str = datetime.now(BJT).strftime("%Y-%m-%d")
    url = (
        f"http://zx.10jqka.com.cn/event/api/getharden/"
        f"date/{date_str}/orderby/date/orderway/desc/charset/GBK/"
    )
    try:
        j = _http_get_json(url, timeout=8)
        if j.get("errocode", 0) != 0:
            return {}
        out = {}
        for row in (j.get("data") or []):
            code = str(row.get("code") or "").strip()
            if code:
                out[code] = {
                    "name": row.get("name"),
                    "reason": row.get("reason") or "",
                    "pct": round(float(row.get("zhangfu") or 0), 2),
                    "turnover": round(float(row.get("huanshou") or 0), 2),
                    "dde_net": float(row.get("ddejingliang") or 0),
                }
        return out
    except Exception:
        return {}


def fetch_ths_northbound() -> dict:
    """同花顺沪深股通当日实时分钟流向（重点参考沪股通 hgt_yi）。"""
    url = "https://data.hexin.cn/market/hsgtApi/method/dayChart/"
    try:
        d = _http_get_json(
            url,
            headers={"Host": "data.hexin.cn", "Referer": "https://data.hexin.cn/"},
            timeout=8,
        )
        times = d.get("time") or []
        hgt = d.get("hgt") or []
        sgt = d.get("sgt") or []
        if not times:
            return {}
        last_hgt = next((v for v in reversed(hgt) if v is not None), None)
        last_sgt = next((v for v in reversed(sgt) if v is not None), None)
        return {
            "time": times[-1],
            "hgt_yi": round(float(last_hgt), 2) if last_hgt is not None else None,
            "sgt_yi": round(float(last_sgt), 2) if last_sgt is not None else None,
            "points": len(times),
        }
    except Exception:
        return {}


# =============================================================================
# 2. 通达信数据中心 (TDX) — 龙虎榜营业部席位 + 全市场大宗交易
# =============================================================================
def _tdx_call(entry: str, params: list, host: str = "page3") -> list[list[dict]]:
    hosts = {
        "page3": "http://page3.tdx.com.cn:7615",
        "hot": "http://hot.icfqs.com:7615",
    }
    url = f"{hosts[host]}/TQLEX?Entry=CWServ.{entry}"
    payload = _http_post_json(url, {"Params": params, "oauth_zzfw": "1"}, timeout=8)
    if not isinstance(payload, dict) or payload.get("ErrorCode") != 0:
        return []
    tables = []
    for tbl in (payload.get("ResultSets") or []):
        cols = tbl.get("ColName") or []
        content = tbl.get("Content") or []
        tables.append([dict(zip(cols, row)) for row in content if len(row) == len(cols)])
    return tables


def fetch_tdx_dragon_tiger(code: str, lookback_days: int = 10, end_date: str | None = None) -> dict:
    """通达信数据中心：查询个股近 N 个自然日龙虎榜席位（机构/沪深股通/游资净额）。"""
    digits = _norm_code(code)
    end_dt = datetime.strptime(end_date, "%Y-%m-%d") if end_date else datetime.now(BJT)
    start_str = (end_dt - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    end_str = end_dt.strftime("%Y-%m-%d")
    try:
        tables = _tdx_call("cfg_fx_yzlhb", ["yybxq", start_str, end_str, digits, "", 0, 200], "hot")
        if not tables or not tables[0]:
            return {"on_list": False, "count": 0}
        rows = tables[0]
        reasons = {str(r.get("rq", ""))[:10]: r.get("sbmc", "") for r in (tables[1] if len(tables) > 1 else [])}
        # 取最近一次上榜日期的当日(dr)席位（若无dr取3r）
        dates = sorted({str(r.get("rq", ""))[:10] for r in rows if r.get("rq")})
        latest = dates[-1]
        latest_rows = [r for r in rows if str(r.get("rq", ""))[:10] == latest]
        dr_rows = [r for r in latest_rows if r.get("sblx") == "dr"] or latest_rows

        inst_net = 0.0
        hk_net = 0.0
        total_buy = 0.0
        total_sell = 0.0
        for r in dr_rows:
            buy = float(r.get("mrje") or 0)
            sell = float(r.get("mcje") or 0)
            net = buy - sell
            total_buy += buy
            total_sell += sell
            branch = str(r.get("yyb") or "")
            if "机构专用" in branch:
                inst_net += net
            elif "沪股通" in branch or "深股通" in branch:
                hk_net += net

        return {
            "on_list": True,
            "latest_date": latest,
            "reason": reasons.get(latest, ""),
            "net_yi": round((total_buy - total_sell) / 1e8, 2),
            "inst_net_yi": round(inst_net / 1e8, 2),
            "hk_net_yi": round(hk_net / 1e8, 2),
            "seats": len(dr_rows),
        }
    except Exception:
        return {"on_list": False, "count": 0}


def fetch_tdx_block_trades(date_str: str | None = None) -> dict[str, dict]:
    """通达信数据中心：当日全市场大宗交易汇总，返回 {6位代码: {trades, amount_wan, avg_premium_pct}}。"""
    if not date_str:
        date_str = datetime.now(BJT).strftime("%Y-%m-%d")
    try:
        tables = _tdx_call("tdxsj_dzjy_gg", ["0", date_str, "001", "0", "1", "2000"], "page3")
        if not tables or not tables[0]:
            return {}
        agg: dict[str, list] = {}
        for r in tables[0]:
            code = str(r.get("code") or "").strip()
            if not code:
                continue
            agg.setdefault(code, []).append({
                "amt_wan": float(r.get("T005") or 0),
                "prem": float(r.get("yjl") or 0),
                "buyer": str(r.get("T007") or ""),
                "seller": str(r.get("T008") or ""),
            })
        out = {}
        for code, items in agg.items():
            tot_amt = sum(x["amt_wan"] for x in items)
            avg_prem = sum(x["prem"] * x["amt_wan"] for x in items) / tot_amt if tot_amt > 0 else 0.0
            has_inst_buy = any("机构" in x["buyer"] for x in items)
            out[code] = {
                "trades": len(items),
                "amount_yi": round(tot_amt / 1e4, 2),
                "avg_premium_pct": round(avg_prem, 2),
                "inst_buy": has_inst_buy,
            }
        return out
    except Exception:
        return {}


# =============================================================================
# 3. 腾讯财经 (QQ) — 个股近20日主力资金流 + 当日四档 + 行业板块资金流排行
# =============================================================================
def fetch_tencent_fund_flow(code: str, days: int = 20) -> dict:
    """腾讯主力资金流（零封IP，单笔≥20万或≥6万股为主力），返回20D/5D/当日净额、四档及锁仓率。"""
    digits = _norm_code(code)
    mkt = _market_prefix(code)
    if mkt == "bj":
        return {}
    symbol = f"{mkt}{digits}"
    url = (
        "https://proxy.finance.qq.com/cgi/cgi-bin/fundflow/hsfundtab"
        f"?code={symbol}&type=historyFundFlow,todayFundFlow,fiveDayFundFlow&klineNeedDay={days + 5}"
    )
    try:
        j = _http_get_json(url, headers={"Referer": "https://gu.qq.com/"}, timeout=8)
        data = j.get("data") or {}
        hist = (data.get("historyFundFlow") or {}).get("oneDayKlineList") or []
        if not hist:
            return {}
        recent = hist[-days:]
        nets = [float(r.get("mainNetIn") or 0) for r in recent]
        prices = [float(r.get("price") or 0) for r in recent]
        net_20d = sum(nets)
        net_5d = sum(nets[-5:])
        net_1d = nets[-1]

        # 20日主力锁仓率 = 净流入 / 累计正流入（衡量拉升后主力残留比例）
        pos_in = sum(x for x in nets if x > 0)
        lock_pct = round(max(0.0, min(100.0, (net_20d / pos_in * 100))) if pos_in > 0 else 0.0, 1)

        # 20日主力加权建仓成本（按正向净流入加权价格）
        pos_w = sum(x * p for x, p in zip(nets, prices) if x > 0 and p > 0)
        mf_cost = round(pos_w / pos_in, 2) if pos_in > 0 else 0.0

        today = data.get("todayFundFlow") or {}
        return {
            "date": recent[-1].get("date", ""),
            "close": prices[-1],
            "net_1d_yi": round(net_1d / 1e8, 2),
            "net_5d_yi": round(net_5d / 1e8, 2),
            "net_20d_yi": round(net_20d / 1e8, 2),
            "super_1d_yi": round(float(today.get("superFlow") or 0) / 1e8, 2),
            "big_1d_yi": round(float(today.get("bigFlow") or 0) / 1e8, 2),
            "small_1d_yi": round(float(today.get("smallFlow") or 0) / 1e8, 2),
            "lock_20d_pct": lock_pct,
            "mf_cost_20d": mf_cost,
        }
    except Exception:
        return {}


def fetch_tencent_board_flow(kind: str = "industry", top_n: int = 6) -> dict:
    """腾讯板块主力资金流排行（industry=申万一级行业, concept=概念板块）。"""
    board_map = {"industry": "hy", "concept": "gn"}
    bt = board_map.get(kind, "hy")
    url = (
        "https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank"
        f"?board_type={bt}&sort_type=priceRatio&direct=down&offset=0&count=100"
    )
    try:
        j = _http_get_json(url, headers={"Referer": "https://gu.qq.com/"}, timeout=8)
        items = ((j.get("data") or {}).get("rank_list")) or []
        parsed = []
        for x in items:
            lzg = x.get("lzg") or {}
            parsed.append({
                "name": x.get("name", ""),
                "chg_pct": round(float(x.get("zdf") or 0), 2),
                "net_1d_yi": round(float(x.get("zljlr") or 0) / 1e4, 2),
                "net_5d_yi": round(float(x.get("zljlr_d5") or 0) / 1e4, 2),
                "net_20d_yi": round(float(x.get("zljlr_d20") or 0) / 1e4, 2),
                "leader": lzg.get("name", ""),
            })
        parsed.sort(key=lambda r: r["net_1d_yi"], reverse=True)
        return {
            "top_in": parsed[:top_n],
            "top_out": list(reversed(parsed[-top_n:])),
        }
    except Exception:
        return {"top_in": [], "top_out": []}


# =============================================================================
# 4. 东方财富 (EM) — 个股近20日主力/超大单/大单资金流（内置温和节流防封）
# =============================================================================
def fetch_em_fund_flow(code: str, days: int = 20) -> dict:
    """东财 push2his 资金流（串行节流防风控，失败静默降级）。"""
    global _EM_LAST_TS
    digits = _norm_code(code)
    mkt = _market_prefix(code)
    secid = f"{'1' if mkt == 'sh' else '0'}.{digits}"
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
        f"?secid={secid}&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56&lmt={days}"
    )
    try:
        with _EM_LOCK:
            wait = 0.85 - (time.monotonic() - _EM_LAST_TS)
            if wait > 0:
                time.sleep(wait)
            j = _http_get_json(url, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=8)
            _EM_LAST_TS = time.monotonic()
        klines = ((j.get("data") or {}).get("klines")) or []
        if not klines:
            return {}
        rows = []
        for line in klines:
            p = line.split(",")
            if len(p) >= 6:
                rows.append({
                    "date": p[0],
                    "main": float(p[1]) if p[1] != "-" else 0.0,
                    "small": float(p[2]) if p[2] != "-" else 0.0,
                    "large": float(p[4]) if p[4] != "-" else 0.0,
                    "super": float(p[5]) if p[5] != "-" else 0.0,
                })
        if not rows:
            return {}
        net_20d = sum(r["main"] for r in rows)
        net_5d = sum(r["main"] for r in rows[-5:])
        pos_in = sum(r["main"] for r in rows if r["main"] > 0)
        lock_pct = round(max(0.0, min(100.0, (net_20d / pos_in * 100))) if pos_in > 0 else 0.0, 1)
        return {
            "date": rows[-1]["date"],
            "net_1d_yi": round(rows[-1]["main"] / 1e8, 2),
            "super_1d_yi": round(rows[-1]["super"] / 1e8, 2),
            "net_5d_yi": round(net_5d / 1e8, 2),
            "net_20d_yi": round(net_20d / 1e8, 2),
            "lock_20d_pct": lock_pct,
        }
    except Exception:
        return {}


# =============================================================================
# 5. 新浪财经 (Sina) — 个股近20日主力净流入 + 锁仓率 + 加权主力成本
# =============================================================================
def fetch_sina_fund_flow(code: str, days: int = 20) -> dict:
    """新浪 MoneyFlow.ssl_qsfx_lscjfb（20D 主力净流入/锁仓率/主力成本）。"""
    digits = _norm_code(code)
    mkt = _market_prefix(code)
    if mkt == "bj":
        return {}
    symbol = f"{mkt}{digits}"
    url = (
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        f"MoneyFlow.ssl_qsfx_lscjfb?page=1&num={days}&sort=opendate&asc=0&daima={symbol}"
    )
    try:
        rows = _http_get_json(url, headers={"Referer": "https://finance.sina.com.cn/"}, timeout=8)
        if not isinstance(rows, list) or not rows:
            return {}
        rows = list(reversed(rows))  # 按日期升序
        nets = [float(r.get("r0_net") or 0) for r in rows]
        prices = [float(r.get("trade") or 0) for r in rows]
        net_20d = sum(nets)
        net_5d = sum(nets[-5:])
        pos_in = sum(x for x in nets if x > 0)
        lock_pct = round(max(0.0, min(100.0, (net_20d / pos_in * 100))) if pos_in > 0 else 0.0, 1)
        pos_w = sum(x * p for x, p in zip(nets, prices) if x > 0 and p > 0)
        mf_cost = round(pos_w / pos_in, 2) if pos_in > 0 else 0.0
        return {
            "date": rows[-1].get("opendate", ""),
            "close": prices[-1],
            "net_1d_yi": round(nets[-1] / 1e8, 2),
            "net_5d_yi": round(net_5d / 1e8, 2),
            "net_20d_yi": round(net_20d / 1e8, 2),
            "lock_20d_pct": lock_pct,
            "mf_cost_20d": mf_cost,
        }
    except Exception:
        return {}


# =============================================================================
# 6. 多源交叉验证总控：合成 腾讯 + 东财 + 新浪 + 通达信(龙虎榜/大宗) + 同花顺(热榜/归因)
# =============================================================================
def analyze_stocks_multi_source(
    stocks: list[tuple[str, str]],
    date_str: str | None = None,
    include_em: bool = True,
    max_workers: int = 8,
) -> dict:
    """
    批量执行五源交叉验证：
      stocks: [(code, name), ...]
    返回:
      {
        "as_of": "...",
        "market_context": {"ths_northbound": ..., "board_flow_hy": ...},
        "stocks": [ {code, name, qq, em, sina, tdx_lhb, tdx_block, ths_hot, ths_reason, consensus}, ... ]
      }
    """
    if not date_str:
        date_str = datetime.now(BJT).strftime("%Y-%m-%d")

    # 1. 并行拉取市场级同花顺 / 通达信大宗 / 腾讯行业资金流
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        f_ths_hot = pool.submit(fetch_ths_hot_list, "day")
        f_ths_rsn = pool.submit(fetch_ths_hot_reason, date_str)
        f_ths_nb = pool.submit(fetch_ths_northbound)
        f_tdx_blk = pool.submit(fetch_tdx_block_trades, date_str)
        f_qq_hy = pool.submit(fetch_tencent_board_flow, "industry", 6)

        ths_hot_map = f_ths_hot.result()
        ths_rsn_map = f_ths_rsn.result()
        ths_nb = f_ths_nb.result()
        tdx_blk_map = f_tdx_blk.result()
        qq_hy = f_qq_hy.result()

    # 2. 并行拉取个股级 腾讯 + 新浪 + 通达信龙虎榜 + 东财(内部有锁节流)
    def _one(code: str, name: str) -> dict:
        digits = _norm_code(code)
        qq = fetch_tencent_fund_flow(digits, 20)
        sina = fetch_sina_fund_flow(digits, 20)
        tdx_lhb = fetch_tdx_dragon_tiger(digits, 10, date_str)
        em = fetch_em_fund_flow(digits, 20) if include_em else {}
        ths_hot = ths_hot_map.get(digits)
        ths_rsn = ths_rsn_map.get(digits)
        tdx_blk = tdx_blk_map.get(digits)

        # 计算多源交叉验证共识
        sources_20d = []
        if qq:
            sources_20d.append(("腾讯", qq["net_20d_yi"], qq["lock_20d_pct"]))
        if em:
            sources_20d.append(("东财", em["net_20d_yi"], em["lock_20d_pct"]))
        if sina:
            sources_20d.append(("新浪", sina["net_20d_yi"], sina["lock_20d_pct"]))

        pos_cnt = sum(1 for _, net, _ in sources_20d if net > 0)
        tot_cnt = len(sources_20d)
        avg_lock = round(sum(lk for _, _, lk in sources_20d) / tot_cnt, 1) if tot_cnt else 0.0

        # 合成综合主力成本（腾讯 & 新浪均值）
        costs = [x["mf_cost_20d"] for x in (qq, sina) if x and x.get("mf_cost_20d", 0) > 0]
        avg_cost = round(sum(costs) / len(costs), 2) if costs else 0.0
        close_px = (qq or {}).get("close") or (sina or {}).get("close") or 0.0
        mf_pnl_pct = round((close_px - avg_cost) / avg_cost * 100, 1) if (close_px > 0 and avg_cost > 0) else 0.0

        if tot_cnt >= 2 and pos_cnt == tot_cnt and avg_lock >= 55:
            verdict = "🟢 三源共振深锁"
        elif tot_cnt >= 2 and pos_cnt >= 2:
            verdict = "🟢 多源共振流入"
        elif pos_cnt == 1 and tot_cnt >= 2:
            verdict = "🟡 多源分歧洗盘"
        elif tot_cnt > 0 and pos_cnt == 0:
            verdict = "🔴 多源共振流出"
        else:
            verdict = "⚪ 数据不足"

        # 叠加通达信/同花顺附加信号标签
        extra_tags = []
        if tdx_lhb.get("on_list"):
            inst_s = f"机构{tdx_lhb['inst_net_yi']:+.2f}亿" if tdx_lhb["inst_net_yi"] != 0 else ""
            hk_s = f"外资{tdx_lhb['hk_net_yi']:+.2f}亿" if tdx_lhb["hk_net_yi"] != 0 else ""
            extra_tags.append(f"TDX龙虎榜({tdx_lhb['latest_date'][5:]} 净{tdx_lhb['net_yi']:+.2f}亿 {inst_s}{hk_s})".strip())
        if tdx_blk:
            extra_tags.append(f"TDX大宗({tdx_blk['amount_yi']:.2f}亿/折溢{tdx_blk['avg_premium_pct']:+.1f}%)")
        if ths_hot:
            extra_tags.append(f"THS热榜#{ths_hot['rank']}")
        if ths_rsn:
            extra_tags.append(f"THS强势({ths_rsn['reason'][:16]})")

        return {
            "code": digits,
            "name": name,
            "close": close_px,
            "qq": qq,
            "em": em,
            "sina": sina,
            "tdx_lhb": tdx_lhb,
            "tdx_block": tdx_blk,
            "ths_hot": ths_hot,
            "ths_reason": ths_rsn,
            "consensus": {
                "verdict": verdict,
                "pos_sources": f"{pos_cnt}/{tot_cnt}",
                "avg_lock_20d_pct": avg_lock,
                "avg_mf_cost": avg_cost,
                "mf_pnl_pct": mf_pnl_pct,
                "extra_tags": extra_tags,
            },
        }

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_one, c, n) for c, n in stocks]
        for f in futs:
            results.append(f.result())

    return {
        "as_of": datetime.now(BJT).strftime("%Y-%m-%d %H:%M BJT"),
        "date": date_str,
        "sources": ["同花顺(THS)", "通达信(TDX)", "腾讯资金流(QQ)", "东方财富(EM)", "新浪资金流(Sina)"],
        "market_context": {
            "ths_northbound": ths_nb,
            "board_flow_hy": qq_hy,
        },
        "stocks": results,
    }


def _print_report(report: dict) -> None:
    mc = report["market_context"]
    nb = mc.get("ths_northbound") or {}
    hy = mc.get("board_flow_hy") or {}
    print(f"\n=== 五源资金面交叉验证（同花顺 + 通达信 + 腾讯 + 东财 + 新浪）| {report['as_of']} ===")
    if nb:
        print(f"📡 同花顺北向({nb.get('time')}): 沪股通累计 {nb.get('hgt_yi')} 亿")
    if hy.get("top_in"):
        top_in_s = " | ".join(f"{x['name']}({x['net_1d_yi']:+.1f}亿/{x['chg_pct']:+.2f}%)" for x in hy["top_in"][:5])
        top_out_s = " | ".join(f"{x['name']}({x['net_1d_yi']:+.1f}亿/{x['chg_pct']:+.2f}%)" for x in hy["top_out"][:5])
        print(f"🔥 板块主力净流入Top5: {top_in_s}")
        print(f"🧊 板块主力净流出Top5: {top_out_s}")
    print("-" * 120)
    print(f"{'代码':<7} {'名称':<6} {'现价':>6} {'腾讯20D':>8} {'东财20D':>8} {'新浪20D':>8} {'均锁仓':>6} {'主力成本':>7} {'浮盈亏':>6}  {'交叉验证结论 & TDX/THS信号'}")
    print("-" * 120)
    for r in report["stocks"]:
        qq20 = f"{r['qq']['net_20d_yi']:+.2f}亿" if r["qq"] else "  N/A"
        em20 = f"{r['em']['net_20d_yi']:+.2f}亿" if r["em"] else "  N/A"
        sn20 = f"{r['sina']['net_20d_yi']:+.2f}亿" if r["sina"] else "  N/A"
        c = r["consensus"]
        tags = " | ".join(c["extra_tags"]) if c["extra_tags"] else "-"
        print(
            f"{r['code']:<7} {r['name']:<6} {r['close']:>6.2f} {qq20:>8} {em20:>8} {sn20:>8} "
            f"{c['avg_lock_20d_pct']:>5.1f}% {c['avg_mf_cost']:>7.2f} {c['mf_pnl_pct']:>+5.1f}%  "
            f"{c['verdict']}({c['pos_sources']}) | {tags}"
        )


def main():
    args = sys.argv[1:]
    if not args or "--watchlist" in args:
        # 默认扫描当前7只A股持仓 + 五大主线核心真龙
        targets = [
            ("002371", "北方华创"),
            ("002415", "海康威视"),
            ("600150", "中国船舶"),
            ("002262", "恩华药业"),
            ("605499", "东鹏饮料"),
            ("300604", "长川科技"),
            ("300783", "三只松鼠"),
            ("300454", "深信服"),
            ("002472", "双环传动"),
            ("002979", "雷赛智能"),
            ("002131", "利欧股份"),
            ("600588", "用友网络"),
        ]
    else:
        targets = [(_norm_code(a), _norm_code(a)) for a in args if not a.startswith("--")]

    date_arg = None
    for a in args:
        if a.startswith("--date="):
            date_arg = a.split("=", 1)[1]

    report = analyze_stocks_multi_source(targets, date_str=date_arg, include_em=True)
    if "--json" in args:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_report(report)


if __name__ == "__main__":
    main()
