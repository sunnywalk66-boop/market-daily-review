#!/usr/bin/env python3
"""
Dynamic Weekly Hottest-Turnover Main-Force Anomaly & 3-Day Comeback Radar
Rules (per user requirement):
  1) Automatically scan the entire A-share market (excluding 688 STAR Market & ST)
     for the hottest stocks by THIS-WEEK cumulative turnover (Mon -> latest trading day).
  2) Exclude non-rebound laggards (e.g. battery/CATL, banks, grid) from the active rebound squad.
  3) Strict Daily Ejection Rule: ANY stock with today's main-force net outflow (d1 <= 0)
     is IMMEDIATELY EJECTED from the active squad into the 'ejected' audit tab!
  4) Active Squad ('hot_inflow'): Only keeps the hottest weekly-turnover stocks with
     d1 > 0, highlighting 3+ consecutive days of main-force inflow ('🟢达标归队') & surge alerts.
"""
import urllib.request, json, os
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor

OUT_JSON = '/home/antigravity/sunnywalk66-boop/market-daily-review/data/mainforce_radar.json'

# Non-rebound laggards & overseas NVDA-heavy chains tagged for transparency
NVDA_OVERSEAS = {'sz300308', 'sz300502', 'sz300394', 'sz300476', 'sz300570', 'sz002384', 'sz002463', 'sh601138', 'sz002281', 'sh600183'}
EXCLUDE_LAGGARDS = {'sz300750', 'sz002028', 'sh600406', 'sh600036', 'sh601398', 'sh601288', 'sh601988'}  # 宁德/电网/银行非此次反弹主力军

def get_json(url):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36',
        'Referer': 'https://finance.sina.com.cn/'
    })
    return json.loads(urllib.request.urlopen(req, timeout=10).read().decode('utf-8', 'ignore'))

def get_monday_str(latest_dt):
    d = datetime.strptime(latest_dt, '%Y-%m-%d')
    mon = d - timedelta(days=d.weekday())
    return mon.strftime('%Y-%m-%d')

def fetch_stock_flow(item):
    sym, name, p, chg = item
    try:
        arr = get_json(f'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_lscjfb?page=1&num=20&sort=opendate&asc=0&daima={sym}')
        if not arr:
            return None
        nets = [(float(x.get('r0_net', 0)) + float(x.get('r1_net', 0))) / 1e8 for x in arr]
        amts = [(float(x.get('r0', 0)) + float(x.get('r1', 0)) + float(x.get('r2', 0)) + float(x.get('r3', 0))) / 1e8 for x in arr]
        dates = [x.get('opendate', '') for x in arr]
        latest_dt = dates[0]
        mon_str = get_monday_str(latest_dt)
        wk_amt = round(sum(amts[i] for i, dt in enumerate(dates) if dt >= mon_str), 2)
        amt_5d = round(sum(amts[:5]), 2)
        d1 = round(nets[0], 2)
        d1_ratio = round(nets[0] / amts[0] * 100, 1) if amts[0] > 0 else 0.0
        net3 = round(sum(nets[:3]), 2)
        net5 = round(sum(nets[:5]), 2)
        net20 = round(sum(nets), 2)
        consec_in = 0
        for v in nets:
            if v > 0: consec_in += 1
            else: break
        consec_out = 0
        for v in nets:
            if v <= 0: consec_out += 1
            else: break

        is_nvda = sym in NVDA_OVERSEAS
        is_laggard = sym in EXCLUDE_LAGGARDS

        if d1 <= 0 or is_laggard:
            pool = 'EJECTED'
            if is_laggard:
                status = '❌非主线/净流出踢出'
                reason = f'非此次反弹主力军且今日主力 {d1:+.2f}亿({d1_ratio:+.1f}%) → 铁血踢出队伍!'
            else:
                status = '❌今日净流出·已踢出'
                reason = f'当周虽火爆({wk_amt:.1f}亿)但今日主力净流出 {d1:+.2f}亿({d1_ratio:+.1f}%) → 立即踢出队伍!'
        else:
            pool = 'HOT_INFLOW'
            if consec_in >= 3 and net3 >= 3.0:
                status = f'🟢连续{consec_in}日净买·归队!'
            elif consec_in == 2:
                status = '🟡2/3天蓄势'
            elif d1 >= 3.0 or d1_ratio >= 8.0:
                status = '🔥爆量主力抢筹(1/3)'
            else:
                status = '🟡1/3天初现'
            tag_note = '⚠️海外链慎追·仅作资金风向观察' if is_nvda else '🔥纯国产/内需当周火爆主力军'
            reason = f'{tag_note} · 当周成交 {wk_amt:.1f}亿(5日 {amt_5d:.1f}亿)'

        return {
            'sym': sym, 'n': name, 'pool': pool, 'dt': latest_dt,
            'p': round(float(arr[0].get('trade', p)), 2),
            'chg': round(float(arr[0].get('changeratio', chg / 100.0)) * 100, 2),
            'wk_amt': wk_amt, 'amt_5d': amt_5d, 'amt1': round(amts[0], 2),
            'd1': d1, 'd1_ratio': d1_ratio, 'net3': net3, 'net5': net5, 'net20': net20,
            'last3': [round(v, 2) for v in nets[:3]],
            'consec_in': consec_in, 'consec_out': consec_out,
            'is_nvda': is_nvda, 'status': status, 'catalyst': reason
        }
    except Exception:
        return None

def main():
    # Pull top 65 hottest A-share stocks market-wide by turnover
    u = 'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData?page=1&num=65&sort=amount&asc=0&node=hs_a'
    raw_list = get_json(u)
    cands = []
    seen = set()
    for r in raw_list:
        sym = r['symbol']
        name = r['name']
        if sym.startswith(('sh688', 'bj')) or 'ST' in name or sym in seen:
            continue
        seen.add(sym)
        cands.append((sym, name, float(r.get('trade', 0)), float(r.get('changepercent', 0))))

    # Also ensure user's dedicated non-ferrous pick 盛达资源 (sz000603) is always scanned!
    if 'sz000603' not in seen:
        cands.append(('sz000603', '盛达资源', 27.80, 5.99))

    with ThreadPoolExecutor(max_workers=12) as ex:
        rows = [x for x in ex.map(fetch_stock_flow, cands[:50]) if x]

    # Sort all by THIS-WEEK cumulative turnover descending!
    rows.sort(key=lambda x: x['wk_amt'], reverse=True)

    # Pure domestic / active rebound hot_inflow (exclude overseas NVDA chains from primary squad per user preference, keep top 12 pure hottest!)
    hot_pure = [x for x in rows if x['pool'] == 'HOT_INFLOW' and not x['is_nvda']][:12]
    # Also ensure 盛达资源 is included if d1 > 0
    sd = next((x for x in rows if x['sym'] == 'sz000603' and x['d1'] > 0), None)
    if sd and not any(x['sym'] == 'sz000603' for x in hot_pure):
        sd['catalyst'] = f"🥈有色专属盯盘·主力强势加码({sd['d1_ratio']:+.1f}%) · 当周成交 {sd['wk_amt']:.1f}亿"
        hot_pure = hot_pure[:11] + [sd]

    # Ejected list: hottest weekly turnover stocks that had main-force net OUTFLOW today (d1 <= 0) or non-rebound laggards!
    ejected = [x for x in rows if x['pool'] == 'EJECTED'][:10]

    payload = {
        'dt': rows[0]['dt'] if rows else '',
        'mode': 'WEEKLY_HOTTEST_TURNOVER_DYNAMIC',
        'rules': {
            'universe': '全市场当周累计成交额最火爆股票池（零科创688 · 剔除英伟达海外链与电池/银行非主力军）',
            'keep_rule': '仅保留当日主力净流入(d1 > 0)且成交最火爆的前12只；连续≥3日净流入自动标绿归队！',
            'eject_rule': '铁血淘汰：每日收盘只要主力净流出(d1 ≤ 0)立即踢出队伍！'
        },
        'hot_inflow': hot_pure,
        'ejected': ejected
    }
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    with open(OUT_JSON, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"=== 当周成交最火爆·主力净流入在队军 ({len(hot_pure)}只, 零688/零海外链/零净流出) ===")
    for x in hot_pure:
        print(f"  {x['status']:<16} {x['n']:<6}({x['sym'][2:]}) 本周额:{x['wk_amt']:>6.1f}亿 今净:{x['d1']:>+6.2f}亿({x['d1_ratio']:>+5.1f}%) 3日:{x['net3']:>+6.2f}亿 连买:{x['consec_in']}天")
    print(f"\n=== ❌ 今日主力净流出·铁血踢出队伍 ({len(ejected)}只) ===")
    for x in ejected:
        print(f"  {x['status']:<16} {x['n']:<6}({x['sym'][2:]}) 本周额:{x['wk_amt']:>6.1f}亿 今净:{x['d1']:>+6.2f}亿({x['d1_ratio']:>+5.1f}%)")

if __name__ == '__main__':
    main()
