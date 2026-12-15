"""수급관측소 리포트 (전일 확정 수급, 네이버 증권 공개 데이터)

- 대상: 코스피·코스닥 보통주. ETF·ETN·스팩·우선주 제외.
- 수급: KRX 확정 외국인/기관/개인 순매수 수량 (네이버 front-api trend).
  금액(억) = 순매수 수량 x 그날 종가 로 추정.
- 순위: 순매수 금액 / 전일 시가총액 (%) 상위.
- 기관 진입 신호: 기관 5거래일 누적 순매수 금액이, 그날 기준 최근 6개월의 5일 누적 값들 중
  상위 10% 밖(>10%)에서 안(<=10%)으로 들어온 날.
"""
import calendar
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from screen import get, num, _esc, _eok, send_text, KST, BASE, index_chg

CACHE = os.environ.get('FLOW_CACHE', os.path.join(BASE, 'flow_cache.json'))
OUT = os.path.join(BASE, 'flow_msg.html')
TREND = 'https://m.stock.naver.com/front-api/stock/domestic/trend?code={code}&size={size}'
BUY_N, SELL_N, ENTRY_N = 10, 5, 15
ACTORS = [('organization', '기관'), ('foreign', '외국인'), ('individual', '개인')]


def universe():
    out = {}
    for m in ('KOSPI', 'KOSDAQ'):
        page = 1
        while True:
            d = get(f'https://m.stock.naver.com/api/stocks/marketValue/{m}?page={page}&pageSize=100')
            for s in d.get('stocks', []):
                code, name = s['itemCode'], s['stockName']
                if s.get('stockEndType') != 'stock' or not code.endswith('0'):
                    continue
                if name.endswith(('우', '우B', '우C')) or '스팩' in name or '리츠' in name:
                    continue
                out[code] = dict(code=code, name=name, market=m,
                                 cap=num(s.get('marketValueRaw')) / 1e8 if s.get('marketValueRaw') else num(s.get('marketValue')),
                                 close=num(s.get('closePriceRaw') or s.get('closePrice')),
                                 chg=num(s.get('fluctuationsRatio')))
            if page * 100 >= d.get('totalCount', 0) or not d.get('stocks'):
                break
            page += 1
    return out


def history(code):
    rows, cursor = [], None
    for size in (100, 60):
        url = TREND.format(code=code, size=size) + (f'&cursor={cursor}' if cursor else '')
        r = get(url).get('result') or {}
        for it in r.get('items', []):
            k = it.get('krx') or {}
            c = num(k.get('closingPrice'))
            rows.append(dict(day=it['localTradedAt'], close=c, chg=num(k.get('changeRate')),
                             **{a: num(k.get(f'{a}NetVolume')) * c / 1e8 for a, _ in ACTORS}))
        cursor = r.get('cursor')
        if not r.get('hasNext') or not cursor:
            break
    return sorted(rows, key=lambda x: x['day'])


def six_months_before(day):
    d = dt.date.fromisoformat(day)
    m = d.year * 12 + d.month - 1 - 6
    y, mm = divmod(m, 12)
    return dt.date(y, mm + 1, min(d.day, calendar.monthrange(y, mm + 1)[1])).isoformat()


def entry(rows):
    """기관 5일 누적 순매수의 6개월 상위 % 와, 마지막 날 진입 여부"""
    days = [r['day'] for r in rows]
    if len(days) < 30:
        return None
    sums = {days[i]: sum(r['organization'] for r in rows[i - 4:i + 1]) for i in range(4, len(days))}

    def top(d):
        cut = six_months_before(d)
        if sum(x < cut for x in days) < 4:
            return None
        samples = [v for x, v in sums.items() if cut <= x <= d]
        cur = sums.get(d)
        if cur is None or len(samples) < 2:
            return None
        return sum(v >= cur for v in samples) / len(samples) * 100

    cur, prev = top(days[-1]), top(days[-2])
    return dict(top=cur, prev=prev, sum5=sums.get(days[-1]),
                hit=cur is not None and prev is not None and prev > 10 and cur <= 10)


def collect(today):
    try:
        c = json.load(open(CACHE))
        if c.get('date') == today:
            return c
    except Exception:
        pass
    uni = universe()

    def work(code):
        try:
            return code, history(code)
        except Exception:
            return code, None

    with ThreadPoolExecutor(12) as ex:
        hist = dict(ex.map(work, list(uni)))
    flow_day = max((h[-1]['day'] for h in hist.values() if h), default=None)
    rows = []
    for code, h in hist.items():
        if not h or h[-1]['day'] != flow_day:
            continue
        u, last = uni[code], h[-1]
        cap = u['cap'] * last['close'] / u['close'] if u['close'] else u['cap']   # 수급일 종가 기준 시총(억)
        rows.append(dict(code=code, name=u['name'], market=u['market'], cap=cap, dchg=last['chg'],
                         flows={a: last[a] for a, _ in ACTORS}, entry=entry(h)))
    c = dict(date=today, flow_day=flow_day, rows=rows, n=len(uni), ok=len(rows))
    json.dump(c, open(CACHE, 'w'), ensure_ascii=False)
    return c


def live_chg():
    out = {}
    for m in ('KOSPI', 'KOSDAQ'):
        for kind in ('up', 'down'):
            for p in range(1, 20):
                d = get(f'https://m.stock.naver.com/api/stocks/{kind}/{m}?page={p}&pageSize=100')
                for s in d.get('stocks', []):
                    out[s['itemCode']] = num(s.get('fluctuationsRatio'))
                if p * 100 >= d.get('totalCount', 0) or not d.get('stocks'):
                    break
    return out


def _ix(m):
    v = index_chg(m)
    return _pct(v) if v is not None else '-'


def _pct(x):
    return f"{x:+.1f}%"


def build(now=None):
    now = now or dt.datetime.now(KST)
    today = now.strftime('%Y-%m-%d')
    c = collect(today)
    rows, fd = c['rows'], c['flow_day']
    try:
        live = live_chg()
    except Exception:
        live = {}
    fdm = f"{fd[5:7]}/{fd[8:10]}"

    def line(i, r, v):
        lc = live.get(r['code'])
        lc = f" / 오늘 {_pct(lc)}" if lc is not None else ''
        return (f"{i}. <b>{_esc(r['name'])}</b> {abs(v) / r['cap'] * 100:.2f}% · {_eok(abs(v))}\n"
                f"   전일 {_pct(r['dchg'])}{lc} · 시총 {_eok(r['cap'])}")

    L = [f"🏦 <b>수급관측소</b> | {now:%m/%d %H:%M}",
         f"{fdm} 확정 수급 · ETF·ETN 제외",
         "숫자 = 시총 대비 순매수 비율 · 순매수 금액",
         f"코스피 {_ix('KOSPI')} / 코스닥 {_ix('KOSDAQ')}"]
    for key, name in ACTORS:
        valid = [r for r in rows if r['cap'] > 0]
        buy = sorted([r for r in valid if r['flows'][key] > 0], key=lambda r: -r['flows'][key] / r['cap'])[:BUY_N]
        sell = sorted([r for r in valid if r['flows'][key] < 0], key=lambda r: r['flows'][key] / r['cap'])[:SELL_N]
        L += ['', '━━━━━━━━━━━━━━', f"<b>{name} 순매수 상위</b>"]
        L += [line(i, r, r['flows'][key]) for i, r in enumerate(buy, 1)]
        L += ['', f"<b>{name} 순매도 상위</b>"]
        L += [line(i, r, r['flows'][key]) for i, r in enumerate(sell, 1)]
    hits = [r for r in rows if r['entry'] and r['entry']['hit'] and r['cap'] > 0]
    hits.sort(key=lambda r: -r['entry']['sum5'] / r['cap'])
    L += ['', '━━━━━━━━━━━━━━', '<b>🔔 기관 진입 신호</b>',
          '기관 5일 누적 순매수가 최근 6개월 중 상위 10% 안으로 새로 진입']
    if not hits:
        L.append('해당 종목 없음')
    for i, r in enumerate(hits[:ENTRY_N], 1):
        e = r['entry']
        lc = live.get(r['code'])
        lc = f" / 오늘 {_pct(lc)}" if lc is not None else ''
        L.append(f"{i}. <b>{_esc(r['name'])}</b> 5일 {_eok(e['sum5'])} (시총 대비 {e['sum5'] / r['cap'] * 100:.2f}%)\n"
                 f"   6개월 상위 {e['prev']:.0f}% → {e['top']:.0f}% · 전일 {_pct(r['dchg'])}{lc}")
    if len(hits) > ENTRY_N:
        L.append(f"외 {len(hits) - ENTRY_N}종목")
    L += ['', f"집계 {c['ok']:,}종목 · 금액은 순매수 수량×종가로 계산",
          '기관 = 금융투자·투신·연기금 등 합계 (세부 구분 미제공)']
    return '\n'.join(L)


if __name__ == '__main__':
    msg = build()
    open(OUT, 'w').write(msg)
    print(msg)
    if '--send' in sys.argv:
        send_text(OUT)
