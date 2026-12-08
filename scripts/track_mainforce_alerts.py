#!/usr/bin/env python3
"""
Real-time Main-Force Capital Flow Anomaly & 3-Day Comeback Radar
Monitors:
  1) Active Main-Force Top 10 (alert on big outflow / swap out)
  2) Comeback Watchlist (中芯国际/中际旭创/兆易创新/宁德时代/紫金矿业/三花/拓普/新易盛/胜宏/海光/寒武纪)
     -> Trigger ADD-TO-TRACKING alert once a stock prints 3 consecutive days of strong main-force net inflow!
"""
import urllib.request, json, os
from concurrent.futures import ThreadPoolExecutor

OUT_JSON = '/home/antigravity/sunnywalk66-boop/market-daily-review/data/mainforce_radar.json'

ACTIVE_TOP10 = [
    ('sh603893', '瑞芯微',   '端侧AI芯片'),
    ('sz002371', '北方华创', '半导体设备'),
    ('sh600519', '贵州茅台', '大消费'),
    ('sz000333', '美的集团', '白电出海'),
    ('sh600641', '万业企业', '离子注入设备'),
    ('sz300567', '精测电子', '20cm量检测设备'),
    ('sz300760', '迈瑞医疗', '医疗器械'),
    ('sz300124', '汇川技术', '工控机器人'),
    ('sh601100', '恒立液压', '机器人丝杠'),
    ('sz000603', '盛达资源', '纯白银+黄金高弹性'),
]

COMEBACK_WATCH = [
    ('sh688981', '中芯国际', '国产晶圆', '盯外盘芯片企稳+主力3连回流即归队'),
    ('sz300308', '中际旭创', '光模块CPO', '等12/09 NVDA 10-Q利空出尽+主力3连回流'),
    ('sh603986', '兆易创新', '国产存储', '等12/18富时A50剔除+伯恩斯坦存储情绪出清'),
    ('sz300750', '宁德时代', '锂电储能', '今日已翻红，盯连续3日主力净流入确认归队'),
    ('sh601899', '紫金矿业', '黄金铜矿', '央行25连买黄金催化，盯主力由出转3连买'),
    ('sz002050', '三花智控', '机器人T链', '等TSLA合并破裂情绪出清+站回MA5+主力3连买'),
    ('sh601689', '拓普集团', '机器人T链', '等12/10 Cybercab节点与箱底44.50企稳+3连买'),
    ('sz300502', '新易盛',   '光模块CPO', '等12/09 NVDA 10-Q明朗+止跌缩量+主力3连买'),
    ('sz300476', '胜宏科技', 'AI-PCB',   '等12/18富时A50剔除落地出清+主力3连买'),
    ('sh688041', '海光信息', '国产CPU',  '近5日仅微流-0.14亿，距3连回流归队最近!'),
]

def fetch_flow(item, pool):
    sym, name, sec = item[0], item[1], item[2]
    catalyst = item[3] if len(item) > 3 else ''
    try:
        u = f'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_qsfx_lscjfb?page=1&num=20&sort=opendate&asc=0&daima={sym}'
        req = urllib.request.Request(u, headers={'User-Agent':'Mozilla/5.0','Referer':'https://finance.sina.com.cn'})
        mf = json.loads(urllib.request.urlopen(req, timeout=8).read().decode('utf-8','ignore'))
        if not mf:
            return {'sym': sym, 'n': name, 'pool': pool, 'err': 'empty'}
        nets = [(float(x.get('r0_net',0)) + float(x.get('r1_net',0))) / 1e8 for x in mf[:20]]
        amts = [(float(x.get('r0',0))+float(x.get('r1',0))+float(x.get('r2',0))+float(x.get('r3',0))) / 1e8 for x in mf[:20]]
        dates = [x.get('opendate','') for x in mf[:5]]
        latest_p = float(mf[0].get('trade', 0))
        latest_chg = round(float(mf[0].get('changeratio', 0)) * 100, 2)
        d1 = round(nets[0], 2)
        d1_ratio = round(nets[0] / amts[0] * 100, 1) if amts[0] > 0 else 0
        net3 = round(sum(nets[:3]), 2)
        net5 = round(sum(nets[:5]), 2)
        net20 = round(sum(nets), 2)
        # Consecutive positive days from latest backwards
        consec_in = 0
        for v in nets:
            if v > 0: consec_in += 1
            else: break
        consec_out = 0
        for v in nets:
            if v < 0: consec_out += 1
            else: break
        # Evaluate alerts
        alerts = []
        status = '正常跟踪'
        if pool == 'ACTIVE':
            if d1 <= -3.0 or d1_ratio <= -8.0:
                alerts.append(f'🚨单日大幅流出 {d1:+.2f}亿({d1_ratio:+.1f}%)')
                status = '🚨流出预警'
            elif consec_out >= 3 or net5 <= -2.0:
                alerts.append(f'⚠️连续流出{consec_out}日/5日{net5:+.2f}亿，触发换股评估')
                status = '⚠️换股预警'
            elif d1 >= 3.0 or d1_ratio >= 8.0:
                alerts.append(f'🔥单日大幅流入 {d1:+.2f}亿({d1_ratio:+.1f}%)')
                status = '🔥强势加码'
            else:
                status = '🟢主力锁仓'
        else:
            if consec_in >= 3 and net3 >= 3.0:
                alerts.append(f'🎯连续{consec_in}日主力回流(3日{net3:+.2f}亿)→达标加入追踪!')
                status = '🟢达标归队!'
            elif consec_in == 2 and sum(nets[:2]) >= 1.5:
                alerts.append(f'👀已连买2日({sum(nets[:2]):+.2f}亿)，再买1日即归队!')
                status = '🟡2/3天蓄势'
            elif d1 >= 3.0:
                alerts.append(f'⚡单日大回流 {d1:+.2f}亿，启动3日回流计数(1/3)')
                status = '🟡1/3天初现'
            elif d1 <= -3.0:
                alerts.append(f'🔴今日仍大幅流出 {d1:+.2f}亿，继续回避')
                status = '🔴仍在出逃'
            else:
                status = f'⏳等待回流({consec_in}/3天)'
        return {
            'sym': sym, 'n': name, 'sec': sec, 'pool': pool, 'dt': dates[0],
            'p': round(latest_p, 2), 'chg': latest_chg,
            'd1': d1, 'd1_ratio': d1_ratio, 'net3': net3, 'net5': net5, 'net20': net20,
            'last3': [round(x, 2) for x in nets[:3]],
            'consec_in': consec_in, 'consec_out': consec_out,
            'status': status, 'alerts': alerts, 'catalyst': catalyst
        }
    except Exception as e:
        return {'sym': sym, 'n': name, 'pool': pool, 'err': str(e)}

def main():
    tasks = [(x, 'ACTIVE') for x in ACTIVE_TOP10] + [(x, 'COMEBACK') for x in COMEBACK_WATCH]
    with ThreadPoolExecutor(max_workers=10) as ex:
        results = list(ex.map(lambda t: fetch_flow(t[0], t[1]), tasks))
    active = [r for r in results if r.get('pool') == 'ACTIVE' and 'err' not in r]
    comeback = [r for r in results if r.get('pool') == 'COMEBACK' and 'err' not in r]
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    payload = {
        'dt': active[0]['dt'] if active else '',
        'rules': {
            'outflow_alert': '单日净流出≤-3.0亿(或占比≤-8%) 或 连续3日净流出/5日≤-2.0亿 → 触发异动换股提醒',
            'inflow_surge': '单日净流入≥+3.0亿(或占比≥+8%) → 触发大幅流入异动提醒',
            'comeback_join': '观察池标的利空出尽后连续3日主力净流入且3日累计≥+3.0亿 → 自动触发归队加入追踪!'
        },
        'active_top10': active,
        'comeback_watch': comeback
    }
    with open(OUT_JSON, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print('=== ACTIVE TOP 10 ALERTS ===')
    for r in active:
        print(f"  {r['status']:8s} {r['n']:5s}({r['sym'][2:]}) 今日={r['d1']:+6.2f}亿({r['d1_ratio']:+5.1f}%) 3日={r['net3']:+6.2f}亿 5日={r['net5']:+6.2f}亿 连买={r['consec_in']}天 {r['alerts']}")
    print('=== COMEBACK WATCHLIST (3-DAY RETURN TRACKER) ===')
    for r in comeback:
        print(f"  {r['status']:11s} {r['n']:5s}({r['sym'][2:]}) 今日={r['d1']:+6.2f}亿 3日={r['net3']:+6.2f}亿(近3日:{r['last3']}) 5日={r['net5']:+6.2f}亿 连买={r['consec_in']}/3天")

if __name__ == '__main__':
    main()
