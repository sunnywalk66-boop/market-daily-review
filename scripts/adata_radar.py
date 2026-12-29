#!/usr/bin/env python3
"""
A股四维共振分析引擎：五源资金 + adata热度 + adata龙虎榜 + adata扫雷
基于开源项目 https://github.com/1nchaos/adata 与仓库内置 scripts/capital_flow_multi.py 融合构建。

四大维度：
  1. 资金 (Capital Flow): 五源交叉验证(QQ/EM/Sina/THS/TDX 主力净额/锁仓率/主力成本) + adata 两融余额 + 北向资金
  2. 热度 (Heat): adata 同花顺人气榜 Top100 (连板/概念标签) + 同花顺热门概念 Top20 (连续上榜天数)
  3. 龙虎榜 (LHB): adata 每日龙虎榜全市场榜单 + 上榜个股营业部席位明细(机构/北向/游资拆解)
  4. 扫雷 (Mine Clearance): adata 通达信100分排雷评分(财务/经营/交易/市场/退市风险) + 近一月限售解禁排雷

用法：
  python3 scripts/adata_radar.py 002371 000603 000555
  python3 scripts/adata_radar.py --date 2026-12-28 002371 000555
  python3 scripts/adata_radar.py --json 002371 000603
  python3 scripts/adata_radar.py --market-only
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import Any

# 允许直接作为脚本运行并导入同目录 capital_flow_multi
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import adata  # noqa: E402
import pandas as pd  # noqa: E402

try:
    import capital_flow_multi as cfm  # noqa: E402
except Exception:
    cfm = None

BJT = timezone(timedelta(hours=8))

# 降低 adata 内部重试告警刷屏
logging.getLogger("adata").setLevel(logging.ERROR)


def _norm_code(code: str) -> str:
    c = str(code).strip().lower()
    for p in ("sh", "sz", "bj", "hk"):
        if c.startswith(p):
            c = c[2:]
            break
    return c.zfill(6)


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or pd.isna(v):
            return default
        return float(v)
    except Exception:
        return default


def _safe_int(v: Any, default: int = 0) -> int:
    try:
        if v is None or pd.isna(v):
            return default
        return int(float(v))
    except Exception:
        return default


def _safe_str(v: Any) -> str:
    if v is None or pd.isna(v):
        return ""
    s = str(v).strip()
    return "" if s.lower() == "nan" else s


def fetch_adata_hot_stocks() -> tuple[dict[str, dict], list[dict]]:
    """同花顺人气热榜 Top100"""
    try:
        df = adata.sentiment.hot.hot_rank_100_ths()
        if df is None or df.empty:
            return {}, []
        by_code: dict[str, dict] = {}
        top_list: list[dict] = []
        for _, row in df.iterrows():
            code = _norm_code(row.get("stock_code", ""))
            item = {
                "rank": _safe_int(row.get("rank")),
                "code": code,
                "name": _safe_str(row.get("short_name")),
                "hot_value": _safe_float(row.get("hot_value")),
                "pop_tag": _safe_str(row.get("pop_tag")),
                "concept_tag": _safe_str(row.get("concept_tag")),
            }
            by_code[code] = item
            top_list.append(item)
        return by_code, top_list
    except Exception:
        return {}, []


def fetch_adata_hot_concepts() -> list[dict]:
    """同花顺热门概念 Top20"""
    try:
        df = adata.sentiment.hot.hot_concept_20_ths()
        if df is None or df.empty:
            return []
        out = []
        for _, row in df.iterrows():
            out.append({
                "rank": _safe_int(row.get("rank")),
                "code": _safe_str(row.get("concept_code")),
                "name": _safe_str(row.get("concept_name")),
                "change_pct": round(_safe_float(row.get("change_pct")), 2),
                "hot_value": round(_safe_float(row.get("hot_value")), 1),
                "hot_tag": _safe_str(row.get("hot_tag")),
            })
        return out
    except Exception:
        return []


def fetch_adata_lhb_daily(report_date: str | None = None) -> tuple[str, dict[str, dict], list[dict]]:
    """获取最近一个有数据的交易日全市场龙虎榜"""
    if report_date:
        candidates = [report_date]
    else:
        now = datetime.now(BJT)
        candidates = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(0, 7)]

    for dt in candidates:
        try:
            df = adata.sentiment.hot.list_a_list_daily(report_date=dt)
            if df is not None and not df.empty:
                by_code: dict[str, dict] = {}
                for _, row in df.iterrows():
                    code = _norm_code(row.get("stock_code", ""))
                    reason = str(row.get("reason", "") or "")
                    net_yi = round(_safe_float(row.get("a_net_amount")) / 1e8, 2)
                    buy_yi = round(_safe_float(row.get("a_buy_amount")) / 1e8, 2)
                    sell_yi = round(_safe_float(row.get("a_sell_amount")) / 1e8, 2)
                    if code not in by_code:
                        by_code[code] = {
                            "trade_date": str(row.get("trade_date", dt)),
                            "code": code,
                            "name": str(row.get("short_name", "")),
                            "close": _safe_float(row.get("close")),
                            "chg_pct": round(_safe_float(row.get("change_cpt")), 2),
                            "turnover_pct": round(_safe_float(row.get("turnover_ratio")), 2),
                            "net_yi": net_yi,
                            "buy_yi": buy_yi,
                            "sell_yi": sell_yi,
                            "net_rate_pct": round(_safe_float(row.get("net_amount_rate")), 2),
                            "reasons": [reason] if reason else [],
                        }
                    else:
                        if reason and reason not in by_code[code]["reasons"]:
                            by_code[code]["reasons"].append(reason)
                sorted_top = sorted(by_code.values(), key=lambda x: x["net_yi"], reverse=True)
                return dt, by_code, sorted_top
        except Exception:
            continue
    return "", {}, []


def fetch_adata_lhb_detail(code: str, report_date: str) -> dict:
    """获取个股龙虎榜营业部明细，自动拆出机构与北向净买卖"""
    if not report_date:
        return {}
    try:
        df = adata.sentiment.hot.get_a_list_info(stock_code=code, report_date=report_date)
        if df is None or df.empty:
            return {}
        # 去重（同一营业部可能因多个上榜原因重复出现）
        df = df.drop_duplicates(subset=["operate_name", "a_buy_amount", "a_sell_amount"])
        inst_net = 0.0
        north_net = 0.0
        seats = []
        for _, row in df.iterrows():
            op = str(row.get("operate_name", ""))
            buy = _safe_float(row.get("a_buy_amount")) / 1e8
            sell = _safe_float(row.get("a_sell_amount")) / 1e8
            net = _safe_float(row.get("a_net_amount")) / 1e8
            if "机构专用" in op:
                inst_net += net
            if "深股通" in op or "沪股通" in op:
                north_net += net
            seats.append({
                "operate_name": op,
                "buy_yi": round(buy, 2),
                "sell_yi": round(sell, 2),
                "net_yi": round(net, 2),
            })
        top_buys = sorted([s for s in seats if s["net_yi"] > 0], key=lambda x: x["net_yi"], reverse=True)[:3]
        top_sells = sorted([s for s in seats if s["net_yi"] < 0], key=lambda x: x["net_yi"])[:3]
        return {
            "inst_net_yi": round(inst_net, 2),
            "north_net_yi": round(north_net, 2),
            "top_buys": top_buys,
            "top_sells": top_sells,
        }
    except Exception:
        return {}


def fetch_adata_mine(code: str) -> dict:
    """通达信 100 分个股扫雷"""
    try:
        df = adata.sentiment.mine.mine_clearance_tdx(stock_code=code)
        if df is None or df.empty:
            return {
                "score": 100,
                "grade": "🟢 安全(无风险项)",
                "risk_count": 0,
                "risks": [],
            }
        score = _safe_int(df.iloc[0].get("score"), 100)
        short_name = _safe_str(df.iloc[0].get("short_name"))
        risks = []
        for _, row in df.iterrows():
            f_t = _safe_str(row.get("f_type"))
            s_t = _safe_str(row.get("s_type"))
            rsn = _safe_str(row.get("reason"))
            if f_t or s_t or rsn:
                risks.append({
                    "category": f_t,
                    "item": s_t,
                    "reason": rsn,
                })
        if score < 60:
            grade = "🔴 高危红雷(一票否决)"
        elif score < 85:
            grade = "🟡 风险警示"
        else:
            grade = "🟢 安全"
        return {
            "short_name": short_name,
            "score": score,
            "grade": grade,
            "risk_count": len(risks),
            "risks": risks,
        }
    except Exception as e:
        return {
            "score": -1,
            "grade": f"⚪ 扫雷异常({type(e).__name__})",
            "risk_count": 0,
            "risks": [],
        }


def fetch_adata_lifting() -> tuple[dict[str, list[dict]], list[dict]]:
    """近一月限售解禁排雷"""
    try:
        df = adata.sentiment.stock_lifting_last_month()
        if df is None or df.empty:
            return {}, []
        by_code: dict[str, list[dict]] = {}
        all_rows: list[dict] = []
        for _, row in df.iterrows():
            code = _norm_code(row.get("stock_code", ""))
            item = {
                "code": code,
                "name": str(row.get("short_name", "")),
                "lift_date": str(row.get("lift_date", "")),
                "amount_yi": round(_safe_float(row.get("amount")) / 1e8, 2),
                "ratio_pct": round(_safe_float(row.get("ratio")), 2),
                "price": round(_safe_float(row.get("price")), 2),
            }
            by_code.setdefault(code, []).append(item)
            all_rows.append(item)
        all_rows.sort(key=lambda x: x["amount_yi"], reverse=True)
        return by_code, all_rows
    except Exception:
        return {}, []


def fetch_adata_margin() -> dict:
    """最新两融余额与日变动"""
    try:
        start_dt = (datetime.now(BJT) - timedelta(days=15)).strftime("%Y-%m-%d")
        df = adata.sentiment.securities_margin(start_date=start_dt)
        if df is None or df.empty:
            return {}
        df = df.sort_values("trade_date", ascending=False).reset_index(drop=True)
        latest = df.iloc[0]
        rzye = _safe_float(latest.get("rzye")) / 1e8
        rqye = _safe_float(latest.get("rqye")) / 1e8
        rzrqye = _safe_float(latest.get("rzrqye")) / 1e8
        chg_yi = 0.0
        if len(df) >= 2:
            prev_rzrq = _safe_float(df.iloc[1].get("rzrqye")) / 1e8
            chg_yi = round(rzrqye - prev_rzrq, 2)
        return {
            "trade_date": str(latest.get("trade_date", "")),
            "rzye_yi": round(rzye, 2),
            "rqye_yi": round(rqye, 2),
            "rzrqye_yi": round(rzrqye, 2),
            "daily_chg_yi": chg_yi,
        }
    except Exception:
        return {}


def analyze_with_adata(
    codes: list[str],
    report_date: str | None = None,
    include_capital_flow: bool = True,
    max_workers: int = 8,
) -> dict:
    """四维共振总控分析：五源资金 + adata热度 + adata龙虎榜 + adata扫雷"""
    norm_codes = [_norm_code(c) for c in codes]

    # 1. 并行拉取全市场上下文（热度Top100、热门概念Top20、龙虎榜、近一月解禁、两融）
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        f_hot_stocks = pool.submit(fetch_adata_hot_stocks)
        f_hot_concepts = pool.submit(fetch_adata_hot_concepts)
        f_lhb = pool.submit(fetch_adata_lhb_daily, report_date)
        f_lifting = pool.submit(fetch_adata_lifting)
        f_margin = pool.submit(fetch_adata_margin)
        f_cfm = (
            pool.submit(
                cfm.analyze_all_cn_and_hk,
                [{"code": c, "name": c, "tag": ""} for c in norm_codes],
                [],
            )
            if (include_capital_flow and cfm and norm_codes)
            else None
        )

        hot_stock_map, hot_stock_top = f_hot_stocks.result()
        hot_concepts = f_hot_concepts.result()
        lhb_date, lhb_map, lhb_top = f_lhb.result()
        lifting_map, lifting_top = f_lifting.result()
        margin_info = f_margin.result()
        cfm_res = f_cfm.result() if f_cfm else {}

    cfm_by_code = {s["code"]: s for s in (cfm_res.get("stocks") or [])}

    # 2. 并行拉取个股扫雷 + 龙虎榜营业部明细
    def _one_stock(code: str) -> dict:
        mine = fetch_adata_mine(code)
        hot = hot_stock_map.get(code)
        lhb = lhb_map.get(code)
        lhb_detail = fetch_adata_lhb_detail(code, lhb_date) if lhb else {}
        lifting = lifting_map.get(code, [])
        cf = cfm_by_code.get(code, {})
        cf_cons = cf.get("consensus") or {}

        cf_name = cf.get("name") or ""
        if cf_name == code:
            cf_name = ""
        name = (
            mine.get("short_name")
            or (hot["name"] if hot else "")
            or (lhb["name"] if lhb else "")
            or cf_name
            or code
        )

        # 综合四维结论
        flags = []
        if mine["score"] >= 0 and mine["score"] < 60:
            flags.append(f"🔴扫雷红雷({mine['score']}分)")
        elif mine["score"] >= 0 and mine["score"] < 85:
            flags.append(f"🟡扫雷警示({mine['score']}分)")
        else:
            flags.append(f"🟢扫雷{mine['score']}分")

        if lifting:
            big = max(lifting, key=lambda x: x["ratio_pct"])
            flags.append(f"⚠️解禁({big['lift_date']} 占{big['ratio_pct']}%/{big['amount_yi']}亿)")

        if hot:
            tag_s = f" {hot['pop_tag']}" if hot["pop_tag"] else ""
            flags.append(f"🔥同花顺热榜#{hot['rank']}{tag_s}")

        if lhb:
            inst_s = f" 机构{lhb_detail['inst_net_yi']:+.2f}亿" if lhb_detail.get("inst_net_yi") else ""
            nb_s = f" 北向{lhb_detail['north_net_yi']:+.2f}亿" if lhb_detail.get("north_net_yi") else ""
            flags.append(f"🐉龙虎榜({lhb_date[5:]} 净{lhb['net_yi']:+.2f}亿{inst_s}{nb_s})")

        if cf_cons.get("verdict"):
            flags.append(f"💰{cf_cons['verdict']}({cf_cons.get('pos_sources', '')})")

        return {
            "code": code,
            "name": name,
            "close": cf.get("close", lhb["close"] if lhb else 0.0),
            "chg_pct": cf.get("chg_pct", lhb["chg_pct"] if lhb else 0.0),
            "summary_tags": flags,
            "capital_flow": cf_cons,
            "heat": hot,
            "lhb": {**(lhb or {}), **lhb_detail} if lhb else None,
            "mine": mine,
            "lifting_30d": lifting,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        stock_results = list(pool.map(_one_stock, norm_codes))

    return {
        "as_of": datetime.now(BJT).strftime("%Y-%m-%d %H:%M BJT"),
        "adata_version": adata.version(),
        "lhb_date": lhb_date,
        "market": {
            "margin": margin_info,
            "hot_concepts_top20": hot_concepts,
            "hot_stocks_top15": hot_stock_top[:15],
            "lhb_net_buy_top10": lhb_top[:10],
            "lifting_top10": lifting_top[:10],
            "board_flow_hy": (cfm_res.get("market_context") or {}).get("board_flow_hy"),
        },
        "stocks": stock_results,
    }


def _print_readable(res: dict) -> None:
    print(f"=== A股四维共振雷达 (adata v{res['adata_version']} | {res['as_of']}) ===")
    mkt = res["market"]
    mg = mkt.get("margin") or {}
    if mg:
        print(
            f"【两融余额】{mg['trade_date']}: 两融 {mg['rzrqye_yi']:.1f}亿 "
            f"(融资 {mg['rzye_yi']:.1f}亿 | 融券 {mg['rqye_yi']:.1f}亿 | 日变动 {mg['daily_chg_yi']:+.2f}亿)"
        )
    concepts = mkt.get("hot_concepts_top20") or []
    if concepts:
        top5 = " / ".join(
            f"#{c['rank']}{c['name']}({c['change_pct']:+.2f}% {c['hot_tag']})"
            for c in concepts[:6]
        )
        print(f"【同花顺热门概念】{top5}")

    lhb_top = mkt.get("lhb_net_buy_top10") or []
    if lhb_top:
        top5_lhb = " / ".join(
            f"{x['name']}({x['code']} 净{x['net_yi']:+.2f}亿)"
            for x in lhb_top[:5]
        )
        print(f"【龙虎榜净买Top5 ({res['lhb_date']})】{top5_lhb}")

    if res["stocks"]:
        print("\n--- 个股四维体检 (资金 + 热度 + 龙虎榜 + 扫雷) ---")
        for s in res["stocks"]:
            print(f"\n[{s['code']} {s['name']}] 现价:{s['close']} ({s['chg_pct']:+.2f}%)")
            print("  综合标签:", " | ".join(s["summary_tags"]))
            cf = s.get("capital_flow") or {}
            if cf:
                print(
                    f"  资金面  : {cf.get('verdict')} ({cf.get('pos_sources')}) | "
                    f"20D锁仓率:{cf.get('avg_lock_20d_pct')}% | "
                    f"主力成本:{cf.get('avg_mf_cost')} (浮盈亏 {cf.get('mf_pnl_pct')}%)"
                )
            if s["mine"]["risks"]:
                for r in s["mine"]["risks"][:4]:
                    print(f"  扫雷项  : [{r['category']}/{r['item']}] {r['reason']}")
            if s["lifting_30d"]:
                for lf in s["lifting_30d"]:
                    print(
                        f"  解禁雷  : {lf['lift_date']} 解禁 {lf['amount_yi']}亿 "
                        f"(占总股本 {lf['ratio_pct']}%)"
                    )
            if s["lhb"] and s["lhb"].get("top_buys"):
                buys = ", ".join(
                    f"{b['operate_name'][:14]}({b['net_yi']:+.2f}亿)"
                    for b in s["lhb"]["top_buys"]
                )
                print(f"  龙虎买席: {buys}")


def main() -> None:
    parser = argparse.ArgumentParser(description="A股四维共振雷达：五源资金 + adata热度 + 龙虎榜 + 扫雷")
    parser.add_argument("codes", nargs="*", help="A股代码列表，如 002371 000603")
    parser.add_argument("--date", default=None, help="指定龙虎榜日期 YYYY-MM-DD")
    parser.add_argument("--json", action="store_true", help="输出原始 JSON")
    parser.add_argument("--market-only", action="store_true", help="仅拉取全市场热度/龙虎榜/两融/解禁概况")
    parser.add_argument("--no-cf", action="store_true", help="跳过五源资金流以加速纯 adata 扫描")
    args = parser.parse_args()

    codes = [] if args.market_only else (args.codes or ["002371", "000603", "000555"])
    res = analyze_with_adata(
        codes,
        report_date=args.date,
        include_capital_flow=not args.no_cf,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_readable(res)


if __name__ == "__main__":
    main()
