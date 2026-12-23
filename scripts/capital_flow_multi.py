#!/usr/bin/env python3
"""
多源 A股 + 港股 资金面交叉验证引擎（零第三方依赖 · 纯标准库 · GitHub Actions 100% 兼容）
数据源整合自开源项目 simonlin1212/a-stock-data (Apache-2.0) 及多源公开行情接口：
  A股五源：
    1. 同花顺 (THS): 人气热榜 Top100 / 当日强势股题材归因 / 沪股通北向实时分钟流向
    2. 通达信 (TDX): 通达信数据中心(page3.tdx.com.cn / hot.icfqs.com) 个股龙虎榜营业部席位 / 全市场大宗交易
    3. 腾讯财经 (QQ): 个股近20日主力净流入 + 当日超大/大/中/小单四档 + 行业板块资金流排行（零封IP）
    4. 东方财富 (EM): 单次批量拉取全部A股 1D/5D/10D 主力 + 超大单 + 大单 + 主力净占比（100%命中、零频控）
    5. 新浪财经 (Sina): 个股近20日主力净流入 + 20日主力锁仓率 + 20日加权主力成本
  港股双源：
    1. 东方财富港股批量资金流 (secid=116.xxxxx): 当日主力/超大单/大单/主力净占比 + 5D主力 + 10D主力（港元）
    2. 腾讯港股20日K线 (web.ifzq.gtimg.cn): 20日量价加权成本(VWAP20) + 现价浮盈亏 + 20日阳线量能承接比

用法：
  python3 scripts/capital_flow_multi.py --watchlist
  python3 scripts/capital_flow_multi.py 002371 300454 002131
"""
from __future__ import annotations

import concurrent.futures
import json
import socket
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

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


def _market_prefix(code: str) -> str:
    c = str(code).strip().lower()
    if c.startswith(("sh", "sz", "bj", "hk")):
        return c[:2]
    if c.startswith(("6", "5", "9")):
        return "sh"
    if c.startswith(("4", "8")):
        return "bj"
    return "sz"


def _norm_code(code: str) -> str:
    c = str(code).strip().lower()
    if c.startswith(("sh", "sz", "bj", "hk")):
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
# 3. 腾讯财经 (QQ) — 个股近20日主力资金流 + 当日四档 + 行业板块资金流 + 港股20D K线
# =============================================================================
def fetch_tencent_fund_flow(code: str, days: int = 20) -> dict:
    digits = _norm_code(code)
    mkt = _market_prefix(code)
    if mkt in ("bj", "hk"):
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

        pos_in = sum(x for x in nets if x > 0)
        lock_pct = round(max(0.0, min(100.0, (net_20d / pos_in * 100))) if pos_in > 0 else 0.0, 1)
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


def fetch_tencent_hk_kline_stats(code5: str) -> dict:
    """腾讯港股20日K线：计算20日量价加权成本(VWAP20)、现价浮盈亏%、20日阳线量能占比%。"""
    c5 = _norm_code(code5).zfill(5)
    sym = f"hk{c5}"
    url = f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get?param={sym},day,,,20,qfq"
    try:
        j = _http_get_json(url, headers={"Referer": "https://gu.qq.com/"}, timeout=8)
        node = (j.get("data") or {}).get(sym) or {}
        bars = node.get("qfqday") or node.get("day") or []
        if not bars:
            return {}
        tot_v = 0.0
        tot_pv = 0.0
        up_v = 0.0
        last_close = 0.0
        for b in bars:
            if len(b) < 6:
                continue
            o, c, h, l, v = float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])
            typ = (h + l + c) / 3.0
            tot_v += v
            tot_pv += typ * v
            if c >= o:
                up_v += v
            last_close = c
        vwap20 = round(tot_pv / tot_v, 2) if tot_v > 0 else 0.0
        pnl_pct = round((last_close - vwap20) / vwap20 * 100, 1) if (vwap20 > 0 and last_close > 0) else 0.0
        up_vol_pct = round(up_v / tot_v * 100, 1) if tot_v > 0 else 50.0
        return {
            "close": last_close,
            "vwap_20d": vwap20,
            "pnl_vs_vwap_pct": pnl_pct,
            "up_vol_20d_pct": up_vol_pct,
            "date": bars[-1][0],
        }
    except Exception:
        return {}


# =============================================================================
# 4. 东方财富 (EM) — 单次批量拉取全部 A股 / 港股 1D/5D/10D 主力+超大单+大单（零频控）
# =============================================================================
def fetch_em_batch_fund_flow(secids: list[str]) -> dict[str, dict]:
    """
    批量拉取东财主力资金流（支持 A股 0./1. 与 港股 116.），一次请求拿全！
    返回 {code: {close, chg_pct, amount_yi, net_1d_yi, super_1d_yi, large_1d_yi, net_ratio_pct, net_5d_yi, net_10d_yi}}
    """
    if not secids:
        return {}
    out = {}
    # 每批最多 50 只，防止 URL 过长
    for i in range(0, len(secids), 50):
        chunk = secids[i:i + 50]
        url = (
            "https://push2.eastmoney.com/api/qt/ulist.np/get"
            "?fltt=2&invt=2&fields=f12,f14,f2,f3,f6,f62,f66,f72,f184,f164,f174"
            "&secids=" + ",".join(chunk)
        )
        try:
            j = _http_get_json(url, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=10)
            diff = (j.get("data") or {}).get("diff") or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            for it in diff:
                code = str(it.get("f12") or "").strip()
                if not code:
                    continue
                def _num(k):
                    v = it.get(k)
                    return float(v) if isinstance(v, (int, float)) else 0.0
                out[code] = {
                    "close": _num("f2"),
                    "chg_pct": round(_num("f3"), 2),
                    "amount_yi": round(_num("f6") / 1e8, 2),
                    "net_1d_yi": round(_num("f62") / 1e8, 2),
                    "super_1d_yi": round(_num("f66") / 1e8, 2),
                    "large_1d_yi": round(_num("f72") / 1e8, 2),
                    "net_ratio_pct": round(_num("f184"), 2),
                    "net_5d_yi": round(_num("f164") / 1e8, 2),
                    "net_10d_yi": round(_num("f174") / 1e8, 2),
                }
        except Exception:
            continue
    return out


# =============================================================================
# 5. 新浪财经 (Sina) — 个股近20日主力净流入 + 锁仓率 + 加权主力成本
# =============================================================================
def fetch_sina_fund_flow(code: str, days: int = 20) -> dict:
    digits = _norm_code(code)
    mkt = _market_prefix(code)
    if mkt in ("bj", "hk"):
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
        rows = list(reversed(rows))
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
# 6. 总控：全量 A股五源 + 港股双源 资金面交叉验证
# =============================================================================
def analyze_all_cn_and_hk(
    cn_stocks: list[dict],
    hk_stocks: list[dict] | None = None,
    date_str: str | None = None,
    max_workers: int = 10,
) -> dict:
    """
    cn_stocks: [{"code": "002371", "name": "北方华创", "tag": "持仓/主线/社保"}, ...]
    hk_stocks: [{"code": "00700", "name": "腾讯控股", "tag": "港股核心"}, ...]
    """
    if not date_str:
        date_str = datetime.now(BJT).strftime("%Y-%m-%d")
    hk_stocks = hk_stocks or []

    # 1. 构造东财一次性批量 secids（全部A股 + 全部港股）
    cn_secids = []
    for s in cn_stocks:
        d = _norm_code(s["code"])
        m = _market_prefix(s["code"])
        if m in ("sh", "sz"):
            cn_secids.append(f"{'1' if m == 'sh' else '0'}.{d}")
    hk_secids = [f"116.{_norm_code(s['code']).zfill(5)}" for s in hk_stocks]

    # 2. 并行拉取市场级数据 + 东财A股/港股全量批量资金流
    with concurrent.futures.ThreadPoolExecutor(max_workers=7) as pool:
        f_ths_hot = pool.submit(fetch_ths_hot_list, "day")
        f_ths_rsn = pool.submit(fetch_ths_hot_reason, date_str)
        f_ths_nb = pool.submit(fetch_ths_northbound)
        f_tdx_blk = pool.submit(fetch_tdx_block_trades, date_str)
        f_qq_hy = pool.submit(fetch_tencent_board_flow, "industry", 6)
        f_em_cn = pool.submit(fetch_em_batch_fund_flow, cn_secids)
        f_em_hk = pool.submit(fetch_em_batch_fund_flow, hk_secids)

        ths_hot_map = f_ths_hot.result()
        ths_rsn_map = f_ths_rsn.result()
        ths_nb = f_ths_nb.result()
        tdx_blk_map = f_tdx_blk.result()
        qq_hy = f_qq_hy.result()
        em_cn_map = f_em_cn.result()
        em_hk_map = f_em_hk.result()

    # 3. 并行拉取全部 A 股个股级（腾讯20D + 新浪20D + 通达信龙虎榜）
    def _one_cn(item: dict) -> dict:
        digits = _norm_code(item["code"])
        name = item["name"]
        role = item.get("tag", "")
        is_etf = digits.startswith(("159", "16", "51", "56", "58"))
        qq = fetch_tencent_fund_flow(digits, 20)
        sina = {} if is_etf else fetch_sina_fund_flow(digits, 20)
        tdx_lhb = {"on_list": False, "count": 0} if is_etf else fetch_tdx_dragon_tiger(digits, 10, date_str)
        em = em_cn_map.get(digits, {})
        ths_hot = ths_hot_map.get(digits)
        ths_rsn = ths_rsn_map.get(digits)
        tdx_blk = tdx_blk_map.get(digits)

        # 三源中线主力净额共识（腾讯20D + 东财10D + 新浪20D）
        src_vals = []
        if qq:
            src_vals.append(("腾讯20D", qq["net_20d_yi"]))
        if em:
            src_vals.append(("东财10D", em["net_10d_yi"]))
        if sina:
            src_vals.append(("新浪20D", sina["net_20d_yi"]))

        pos_cnt = sum(1 for _, v in src_vals if v > 0)
        tot_cnt = len(src_vals)
        locks = [x["lock_20d_pct"] for x in (qq, sina) if x and "lock_20d_pct" in x]
        avg_lock = round(sum(locks) / len(locks), 1) if locks else 0.0

        costs = [x["mf_cost_20d"] for x in (qq, sina) if x and x.get("mf_cost_20d", 0) > 0]
        avg_cost = round(sum(costs) / len(costs), 2) if costs else 0.0
        close_px = (em or {}).get("close") or (qq or {}).get("close") or (sina or {}).get("close") or 0.0
        chg_pct = (em or {}).get("chg_pct", 0.0)
        mf_pnl_pct = round((close_px - avg_cost) / avg_cost * 100, 1) if (close_px > 0 and avg_cost > 0) else 0.0

        if tot_cnt >= 2 and pos_cnt == tot_cnt and avg_lock >= 50:
            verdict = "🟢 三源共振深锁"
        elif tot_cnt >= 2 and pos_cnt >= 2:
            verdict = "🟢 多源共振流入"
        elif pos_cnt == 1 and tot_cnt >= 2:
            verdict = "🟡 多源分歧洗盘"
        elif tot_cnt > 0 and pos_cnt == 0:
            verdict = "🔴 多源共振流出"
        else:
            verdict = "⚪ 数据不足"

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
            "role": role,
            "close": close_px,
            "chg_pct": chg_pct,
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

    # 4. 并行拉取全部港股（东财批量1D/5D/10D + 腾讯20D K线量价成本）
    def _one_hk(item: dict) -> dict:
        c5 = _norm_code(item["code"]).zfill(5)
        name = item["name"]
        role = item.get("tag", "港股核心")
        em = em_hk_map.get(c5, {})
        qqk = fetch_tencent_hk_kline_stats(c5)

        close_px = em.get("close") or qqk.get("close") or 0.0
        chg_pct = em.get("chg_pct", 0.0)
        n1 = em.get("net_1d_yi", 0.0)
        sup1 = em.get("super_1d_yi", 0.0)
        n5 = em.get("net_5d_yi", 0.0)
        n10 = em.get("net_10d_yi", 0.0)
        ratio = em.get("net_ratio_pct", 0.0)
        vwap20 = qqk.get("vwap_20d", 0.0)
        pnl_vwap = qqk.get("pnl_vs_vwap_pct", 0.0)
        up_vol = qqk.get("up_vol_20d_pct", 50.0)

        if n5 > 0 and n10 > 0 and (n1 > 0 or sup1 > 0):
            verdict = "🟢 港股主力共振流入"
        elif n5 > 0 and n10 > 0:
            verdict = "🟢 港股中线吸筹(短洗)"
        elif (n1 > 0 and n5 > 0) or (n10 > 0 and sup1 > 0):
            verdict = "🟡 港股分歧承接"
        elif n5 < 0 and n10 < 0:
            verdict = "🔴 港股主力共振流出"
        else:
            verdict = "🟡 港股震荡观望"

        return {
            "code": c5,
            "name": name,
            "role": role,
            "close": close_px,
            "chg_pct": chg_pct,
            "amount_yi": em.get("amount_yi", 0.0),
            "net_1d_yi": n1,
            "super_1d_yi": sup1,
            "large_1d_yi": em.get("large_1d_yi", 0.0),
            "net_ratio_pct": ratio,
            "net_5d_yi": n5,
            "net_10d_yi": n10,
            "vwap_20d": vwap20,
            "pnl_vs_vwap_pct": pnl_vwap,
            "up_vol_20d_pct": up_vol,
            "verdict": verdict,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        cn_futs = [pool.submit(_one_cn, it) for it in cn_stocks]
        hk_futs = [pool.submit(_one_hk, it) for it in hk_stocks]
        cn_results = [f.result() for f in cn_futs]
        hk_results = [f.result() for f in hk_futs]

    return {
        "as_of": datetime.now(BJT).strftime("%Y-%m-%d %H:%M BJT"),
        "date": date_str,
        "sources": ["同花顺(THS)", "通达信(TDX)", "腾讯资金流(QQ)", "东方财富(EM)", "新浪资金流(Sina)"],
        "hk_sources": ["东方财富港股主力(EM 1D/5D/10D)", "腾讯港股20D量价成本(QQ)"],
        "market_context": {
            "ths_northbound": ths_nb,
            "board_flow_hy": qq_hy,
        },
        "stocks": cn_results,
        "hk_stocks": hk_results,
    }


# 兼容旧函数签名
def analyze_stocks_multi_source(
    stocks: list[tuple[str, str]],
    date_str: str | None = None,
    include_em: bool = True,
    max_workers: int = 8,
) -> dict:
    cn_list = [{"code": c, "name": n, "tag": ""} for c, n in stocks]
    return analyze_all_cn_and_hk(cn_list, [], date_str=date_str, max_workers=max_workers)


if __name__ == "__main__":
    args = sys.argv[1:]
    cn = [{"code": _norm_code(a), "name": _norm_code(a), "tag": ""} for a in args if not a.startswith("--")]
    if not cn:
        cn = [
            {"code": "002371", "name": "北方华创", "tag": "持仓"},
            {"code": "002131", "name": "利欧股份", "tag": "AI应用"},
        ]
    hk = [
        {"code": "00700", "name": "腾讯控股", "tag": "港股核心"},
        {"code": "09660", "name": "地平线机器人-W", "tag": "港股机器人"},
    ]
    res = analyze_all_cn_and_hk(cn, hk)
    print(json.dumps(res, ensure_ascii=False, indent=2))
