#!/usr/bin/env python3
"""탑스탁 스크리너. 기준값은 안랩(053800)·지니언스(263860) 2026-10~11 발산일 실측치에서 가져옴.
필요 환경변수: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, DART_API_KEY (비밀값은 파일에 두지 않음)
사용: python3 screen.py            -> 신규 알림 후보를 pending.json 에 쓰고 출력
      python3 screen.py --send FILE -> FILE 내용을 텔레그램으로 보내고 pending 을 '보냄'으로 기록
"""
import json, os, sys, time, datetime as dt, urllib.request, urllib.parse

BASE = os.path.dirname(os.path.abspath(__file__))
TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '')
CHAT = os.environ.get('TELEGRAM_CHAT_ID', '7493992138')
DART = os.environ.get('DART_API_KEY', '')
STATE = os.path.join(BASE, 'state.json')
PENDING = os.path.join(BASE, 'pending.json')
KST = dt.timezone(dt.timedelta(hours=9))

# ---- 실측 기반 기준 ----
MIN_CHG = 20.0          # 실측: 통과 +29~30%, 실패 +15%. 장중 포착 위해 20%로 둠(선택값)
MIN_TV_ABS = 1000       # 억. 실측: 통과 2,517~2,733억, 실패 558~660억 사이값(선택값)
MIN_MCAP = 2000         # 억. 실측: 통과 종목 전일 시총 최저 2,342억
ONLY_S = True           # B급은 보내지 않음(사용자 요청)
MIN_TV_MCAP = 7.0       # 거래대금/전일시총 최저 실측 7.6%
MIN_TV_X20 = 3.8        # 20일 평균 대비 최저 실측 3.8배
MIN_NEAR_HIGH60 = 0.95  # 60일 고가 대비 현재가 최저 실측 0.95
S_CLOSE_POS = 0.90      # 검증 통과 사례: 일중 위치 94~100%
S_WICK = 2.0            # 검증 통과 사례: 윗꼬리 0~1.1%
GAP_FADE = 15.0         # 실패 사례: 시가 +19~21% 출발 후 밀림
D2_LOW = -5.5           # 통과 사례 D+1 저가 -2.3~-5.4%
D2_TV = 0.9             # 통과 사례 D+1 거래대금 0.90~0.99배 (실패 0.28~0.31배)
D2_FAIL = -6.0          # 실패 사례 D+1 종가 -5.9~-14.9%


def get(url, tries=3):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            return json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(1.5)


def num(s):
    s = str(s).replace(',', '').replace('+', '').strip()
    try:
        return float(s)
    except ValueError:
        return 0.0


def tv_eok(s):
    """'1,446억' / '1조 2,345억' -> 억 단위 float"""
    s = str(s).replace(',', '').replace(' ', '')
    total = 0.0
    if '조' in s:
        a, s = s.split('조', 1)
        total += num(a) * 10000
    return total + num(s.replace('억', ''))


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {'sent': {}, 'd1': {}, 'verified': {}}


def save_state(s):
    tmp = STATE + '.tmp'
    json.dump(s, open(tmp, 'w'), ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


def tvf(x):
    return x['accumulatedTradingVolume'] * (x['openPrice'] + x['highPrice'] + x['lowPrice'] + x['closePrice']) / 4 / 1e8


def daily(code, today):
    s = (dt.datetime.strptime(today, '%Y%m%d') - dt.timedelta(days=200)).strftime('%Y%m%d')
    d = get(f'https://api.stock.naver.com/chart/domestic/item/{code}/day?startDateTime={s}0000&endDateTime={today}2359')
    return [r for r in d if r['localDate'] < today]


def ranking(market):
    out = []
    for p in range(1, 6):
        st = get(f'https://m.stock.naver.com/api/stocks/up/{market}?page={p}&pageSize=100').get('stocks', [])
        out += st
        if not st or num(st[-1]['fluctuationsRatio']) < MIN_CHG:
            break
    return out


def index_chg(m):
    try:
        return num(get(f'https://m.stock.naver.com/api/index/{m}/basic')['fluctuationsRatio'])
    except Exception:
        return None


def quote(code):
    j = get(f'https://m.stock.naver.com/api/stock/{code}/integration')
    t = {x['code']: x['value'] for x in j['totalInfos']}
    b = get(f'https://m.stock.naver.com/api/stock/{code}/basic')
    return {'name': j['stockName'], 'price': num(b['closePrice']), 'chg': num(b['fluctuationsRatio']),
            'open': num(t.get('openPrice')), 'high': num(t.get('highPrice')), 'low': num(t.get('lowPrice')),
            'prev': num(t.get('lastClosePrice')), 'tv': tv_eok(t.get('accumulatedTradingValue', '0')),
            'flows': (j.get('dealTrendInfos') or [])[:3]}


def news(code, today, n=6):
    since = (dt.datetime.strptime(today, '%Y%m%d') - dt.timedelta(days=3)).strftime('%Y%m%d')
    try:
        out = []
        for g in get(f'https://m.stock.naver.com/api/news/stock/{code}?pageSize=15&page=1'):
            for it in g.get('items', []):
                if it['datetime'][:8] >= since:
                    out.append(it['datetime'][4:12] + ' ' + it['title'].replace('&quot;', '"'))
        return list(dict.fromkeys(out))[:n]
    except Exception:
        return []


_dart_cache = None


def dart_recent(code, today):
    global _dart_cache
    if not DART:
        return []
    if _dart_cache is None:
        _dart_cache = []
        try:
            s = (dt.datetime.strptime(today, '%Y%m%d') - dt.timedelta(days=2)).strftime('%Y%m%d')
            for p in range(1, 40):
                j = get(f'https://opendart.fss.or.kr/api/list.json?crtfc_key={DART}&bgn_de={s}&end_de={today}&page_no={p}&page_count=100')
                _dart_cache += j.get('list', [])
                if p >= j.get('total_page', 1):
                    break
        except Exception:
            pass
    return [f"{x['rcept_dt']} {x['report_nm'].strip()}" for x in _dart_cache if x.get('stock_code') == code][:5]


def screen():
    now = dt.datetime.now(KST)
    today, hm = now.strftime('%Y%m%d'), now.strftime('%H%M')
    st = load_state()
    sent = st['sent'].setdefault(today, [])
    idx = {m: index_chg(m) for m in ('KOSPI', 'KOSDAQ')}
    alerts = []

    # 1) 첫 발산 후보
    for mkt in ('KOSPI', 'KOSDAQ'):
        for s in ranking(mkt):
            chg = num(s['fluctuationsRatio'])
            code = s['itemCode']
            if chg < MIN_CHG or s.get('stockEndType') != 'stock' or f'{code}:first' in sent \
                    or not code.endswith('0') or s['stockName'].endswith(('우', '우B', '우C')):   # 우선주 제외
                continue
            tv = num(s['accumulatedTradingValue']) / 100          # 백만원 -> 억
            mcap_prev = num(s['marketValue']) / (1 + chg / 100)    # 억
            if mcap_prev < MIN_MCAP or tv < MIN_TV_ABS or tv / mcap_prev * 100 < MIN_TV_MCAP:
                continue
            try:
                d = daily(code, today)
                if len(d) < 61:
                    continue
                q = quote(code)
            except Exception:
                continue
            a20 = sum(tvf(x) for x in d[-20:]) / 20
            h60 = max(x['highPrice'] for x in d[-60:])
            x20 = tv / a20 if a20 else 99
            if x20 < MIN_TV_X20 or q['price'] < MIN_NEAR_HIGH60 * h60:
                continue
            rng = (q['high'] - q['low']) or 1
            pos = (q['price'] - q['low']) / rng
            wick = (q['high'] - q['price']) / q['price'] * 100
            gap = (q['open'] / q['prev'] - 1) * 100 if q['prev'] else 0
            if ONLY_S and not (pos >= S_CLOSE_POS and wick <= S_WICK):
                continue
            alerts.append({'type': 'first', 'code': code, 'name': q['name'], 'market': mkt,
                           'grade': 'S' if pos >= S_CLOSE_POS and wick <= S_WICK else 'B',
                           'chg': chg, 'tv': round(tv), 'tv_mcap': round(tv / mcap_prev * 100, 1), 'x20': round(x20, 1), 'avg20': round(a20),
                           'near_high60': round(q['price'] / h60, 2), 'new_high60': q['price'] > h60,
                           'day_pos': round(pos * 100), 'wick': round(wick, 1), 'gap_open': round(gap, 1),
                           'gap_fade_warn': gap >= GAP_FADE and pos < S_CLOSE_POS,
                           'ret20': round((q['prev'] / d[-21]['closePrice'] - 1) * 100),
                           'ret60': round((q['prev'] / d[-61]['closePrice'] - 1) * 100),
                           'mcap_prev': round(mcap_prev), 'index_chg': idx.get(mkt), 'flows_prev': q['flows'],
                           'news': news(code, today), 'dart': dart_recent(code, today), 'close': q['price']})

    # 2) 이튿날 검증 (직전 거래일 첫 발산 종목)
    prev_days = sorted(k for k in st['d1'] if k < today)
    if prev_days:
        pday = prev_days[-1]
        for code, c in st['d1'][pday].items():
            try:
                q = quote(code)
            except Exception:
                continue
            low_vs = (q['low'] / c['close'] - 1) * 100 if q['low'] else 0
            tv_ratio = q['tv'] / c['tv'] if c['tv'] else 0
            base = {'code': code, 'name': q['name'], 'd1_date': pday, 'chg': q['chg'], 'low_vs_d1': round(low_vs, 1),
                    'tv_vs_d1': round(tv_ratio, 2), 'tv': round(q['tv']), 'grade_d1': c.get('grade'),
                    'news': news(code, today, 4)}
            if f'{code}:d2pass' not in sent and q['chg'] >= 0 and low_vs >= D2_LOW and tv_ratio >= D2_TV:
                alerts.append(dict(base, type='d2pass'))
            elif f'{code}:d2fail' not in sent and (q['chg'] <= D2_FAIL or (hm >= '1530' and tv_ratio < 0.35)):
                alerts.append(dict(base, type='d2fail'))

    # 3) 검증 통과 종목 낙폭과대 (고점 대비 -20~30%)
    for code, v in list(st['verified'].items()):
        try:
            q = quote(code)
        except Exception:
            continue
        v['peak'] = max(v.get('peak', 0), q['high'])
        dd = (q['price'] / v['peak'] - 1) * 100
        if -30 <= dd <= -20 and f'{code}:dip' not in sent:
            alerts.append({'type': 'dip', 'code': code, 'name': q['name'], 'drawdown': round(dd, 1), 'peak': v['peak'],
                           'price': q['price'], 'target': round(q['price'] + (v['peak'] - q['price']) / 2),
                           'news': news(code, today, 4)})
        if dd < -40:
            st['verified'].pop(code)
    save_state(st)
    out = {'date': today, 'time': hm, 'index': idx, 'alerts': alerts}
    json.dump(out, open(PENDING, 'w'), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


def nh50():
    """50일 신고가 + 50일 신고거래량 (스터디 선배 조건). 오늘 고가 > 직전 50일 최고가, 오늘 거래량 > 직전 50일 최대 거래량."""
    from concurrent.futures import ThreadPoolExecutor
    now = dt.datetime.now(KST)
    today = now.strftime('%Y%m%d')
    cands = []
    for mkt in ('KOSPI', 'KOSDAQ'):
        for p in range(1, 30):
            st = get(f'https://m.stock.naver.com/api/stocks/up/{mkt}?page={p}&pageSize=100').get('stocks', [])
            st = [x for x in st if num(x['fluctuationsRatio']) > 0]
            cands += [dict(x, market=mkt) for x in st if x.get('stockEndType') == 'stock']
            if len(st) < 100:
                break

    def check(s):
        code = s['itemCode']
        try:
            dd = get(f'https://api.stock.naver.com/chart/domestic/item/{code}/day?startDateTime='
                     f'{(now - dt.timedelta(days=110)).strftime("%Y%m%d")}0000&endDateTime={today}2359')
        except Exception:
            return None
        if len(dd) < 51 or dd[-1]['localDate'] != today:
            return None
        t, past = dd[-1], dd[-51:-1]
        if t['highPrice'] > max(x['highPrice'] for x in past) and \
           t['accumulatedTradingVolume'] > max(x['accumulatedTradingVolume'] for x in past):
            return {'code': code, 'name': s['stockName'], 'market': s['market'], 'chg': num(s['fluctuationsRatio']),
                    'tv': round(num(s['accumulatedTradingValue']) / 100), 'mcap': round(num(s['marketValue']))}
        return None

    with ThreadPoolExecutor(8) as ex:
        hits = [h for h in ex.map(check, cands) if h]
    hits.sort(key=lambda h: -h['chg'])
    for h in hits:
        h['news'] = news(h['code'], today, 5)
        h['dart'] = dart_recent(h['code'], today)
    out = {'date': today, 'time': now.strftime('%H%M'), 'scanned': len(cands), 'index': {m: index_chg(m) for m in ('KOSPI', 'KOSDAQ')}, 'hits': hits}
    json.dump(out, open(os.path.join(BASE, 'nh50.json'), 'w'), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


def sectors(top=3, per=5):
    """네이버 증권 테마 상승률 상위 3개 + 테마 내 등락률 상위 5종목"""
    now = dt.datetime.now(KST)
    today = now.strftime('%Y%m%d')
    allg = []
    for pg in range(1, 10):
        gs = get(f'https://m.stock.naver.com/api/stocks/industry?page={pg}&pageSize=100').get('groups', [])
        allg += gs
        if len(gs) < 100:
            break
    allg = [g for g in allg if g['totalCount'] >= 3]
    allg.sort(key=lambda g: -num(g['changeRate']))

    def build(groups, rising):
        out = []
        for g in groups:
            st = get(f"https://m.stock.naver.com/api/stocks/industry/{g['no']}?page=1&pageSize=100").get('stocks', [])
            st = [x for x in st if x.get('stockEndType') == 'stock']
            st.sort(key=lambda x: -num(x['fluctuationsRatio']) if rising else num(x['fluctuationsRatio']))
            out.append({'theme': g['name'], 'chg': num(g['changeRate']), 'rise': g['riseCount'], 'fall': g['fallCount'],
                        'total': g['totalCount'],
                        'stocks': [{'code': x['itemCode'], 'name': x['stockName'], 'chg': num(x['fluctuationsRatio']),
                                    'tv': round(num(x['accumulatedTradingValue']) / 100), 'news': news(x['itemCode'], today, 3)}
                                   for x in st[:per]]})
        return out
    res = {'date': today, 'time': now.strftime('%H%M'), 'index': {m: index_chg(m) for m in ('KOSPI', 'KOSDAQ')},
           'rising': build(allg[:top], True), 'falling': build(allg[::-1][:top], False)}
    print(json.dumps(res, ensure_ascii=False, indent=1))


def _reason(a):
    """뉴스·공시 제목으로 만든 자동 사유 (Claude 요약 없이 GitHub Actions에서 사용)"""
    items = [n[9:] for n in a.get('news', [])[:2]] + a.get('dart', [])[:1]
    return ' / '.join(items) if items else '관련 뉴스·공시 없음'


def _esc(t):
    import re
    t = str(t).replace('株', '주').replace('比', '대비').replace('美', '미국').replace('中', '중국').replace('日', '일본').replace('韓', '한국').replace('北', '북한')
    t = re.sub(r'[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]', '', t)
    return t.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def _flow(a):
    f = (a.get('flows_prev') or [{}])[0]
    if not f:
        return None
    return f"전일 수급 외국인 {f.get('foreignerPureBuyQuant','-')}주 / 기관 {f.get('organPureBuyQuant','-')}주"


def _ck(ok):
    return '✅' if ok else '❌'


def format_alerts(p):
    hm = p['time'][:2] + ':' + p['time'][2:]
    idx = p['index']
    SEP = '━━━━━━━━━━━━━━'
    L = [f"🚀 <b>탑스탁 포착</b>  |  {p['date'][4:6]}/{p['date'][6:]} {hm}",
         f"코스피 {idx.get('KOSPI') or 0:+.1f}%  ·  코스닥 {idx.get('KOSDAQ') or 0:+.1f}%", '']
    n = 0
    for a in p['alerts']:
        n += 1
        nm = _esc(a['name'])
        reasons = [_esc(x[9:]) for x in a.get('news', [])[:2]] + [_esc('공시: ' + x[9:]) for x in a.get('dart', [])[:1]]
        if a['type'] == 'first':
            L += [SEP, f"<b>{n}. {nm} ({a['chg']:+.1f}%)</b>  첫 발산", SEP, '', '<b>[탑스탁 조건 체크]</b>',
                  f"{_ck(a['chg'] >= MIN_CHG)} 등락률 +{MIN_CHG:.0f}% 이상 : {a['chg']:+.1f}%",
                  f"{_ck(a['mcap_prev'] >= MIN_MCAP)} 시총 {MIN_MCAP:,}억 이상 : {a['mcap_prev']:,}억 (전일)",
                  f"{_ck(a['tv'] >= MIN_TV_ABS)} 거래대금 {MIN_TV_ABS:,}억 이상 : {a['tv']:,}억",
                  f"{_ck(a['tv_mcap'] >= MIN_TV_MCAP)} 시총 대비 거래대금 {MIN_TV_MCAP:.0f}% 이상 : {a['tv_mcap']}%",
                  f"{_ck(a['x20'] >= MIN_TV_X20)} 20일 평균 대비 {MIN_TV_X20}배 이상 : {a['x20']}배 (평균 {a.get('avg20', 0):,}억)",
                  f"{_ck(a['near_high60'] >= MIN_NEAR_HIGH60)} 60일 고가 부근 : {'신고가 돌파' if a['new_high60'] else str(int(a['near_high60'] * 100)) + '% 수준'}",
                  f"{_ck(a['day_pos'] >= S_CLOSE_POS * 100)} 고가권 유지 (일중 위치 90% 이상) : {a['day_pos']}%",
                  f"{_ck(a['wick'] <= S_WICK)} 윗꼬리 {S_WICK:.0f}% 이하 : {a['wick']}%",
                  '', '<b>[참고]</b>',
                  f"· 시가 출발 {a['gap_open']:+.1f}%  ·  직전 20일 {a['ret20']:+d}%"]
            if a.get('gap_fade_warn'):
                L.append('· ⚠️ 시가 +15% 이상 갭 출발 후 밀림 (실패 사례 패턴)')
            if _flow(a):
                L.append('· ' + _flow(a))
        elif a['type'] in ('d2pass', 'd2fail'):
            title = '이튿날 검증 통과' if a['type'] == 'd2pass' else '이튿날 검증 실패'
            L += [SEP, f"<b>{n}. {nm} ({a['chg']:+.1f}%)</b>  {title}", SEP, '',
                  f"<b>[이튿날 검증]</b>  발산일 {a['d1_date'][4:6]}/{a['d1_date'][6:]}",
                  f"{_ck(a['chg'] >= 0)} 등락률 0% 이상 : {a['chg']:+.1f}%",
                  f"{_ck(a['low_vs_d1'] >= D2_LOW)} 저가가 발산일 종가 대비 {D2_LOW}% 이내 : {a['low_vs_d1']:+.1f}%",
                  f"{_ck(a['tv_vs_d1'] >= D2_TV)} 거래대금 발산일의 {D2_TV}배 이상 : {a['tv_vs_d1']}배"]
        else:
            L += [SEP, f"<b>{n}. {nm}</b>  낙폭과대 (탑스탁 눌림)", SEP, '',
                  f"· 고점 {a['peak']:,.0f}원 → 현재 {a['price']:,.0f}원 ({a['drawdown']}%)",
                  f"· 반등 목표 (낙폭 절반) : {a['target']:,}원, 1회만"]
        L += ['', '<b>[상승 이유]</b>' if a['type'] != 'dip' else '<b>[관련 뉴스]</b>']
        L += [f"· {r}" for r in reasons] or ['· 관련 뉴스·공시 없음']
        L.append('')
    return '\n'.join(L).strip()


def auto():
    """스캔 → 자동 포맷 → 발송 (GitHub Actions용)"""
    import io, contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        screen()
    p = json.load(open(PENDING))
    if not p['alerts']:
        print('no alerts'); return
    path = os.path.join(BASE, 'auto_msg.html')
    open(path, 'w').write(format_alerts(p))
    send(path)


def send_text(path):
    if not TOKEN:
        sys.exit('TELEGRAM_BOT_TOKEN 환경변수가 없습니다')
    text = open(path).read().strip()
    for i in range(0, len(text), 3800):
        data = urllib.parse.urlencode({'chat_id': CHAT, 'text': text[i:i + 3800], 'parse_mode': 'HTML',
                                       'disable_web_page_preview': 'true'}).encode()
        r = json.loads(urllib.request.urlopen(f'https://api.telegram.org/bot{TOKEN}/sendMessage', data, timeout=20).read())
        if not r.get('ok'):
            sys.exit('telegram error: ' + str(r))
    print('sent text')


def send(path):
    if not TOKEN:
        sys.exit('TELEGRAM_BOT_TOKEN 환경변수가 없습니다')
    text = open(path).read().strip()
    for i in range(0, len(text), 3800):
        data = urllib.parse.urlencode({'chat_id': CHAT, 'text': text[i:i + 3800], 'parse_mode': 'HTML',
                                       'disable_web_page_preview': 'true'}).encode()
        r = json.loads(urllib.request.urlopen(f'https://api.telegram.org/bot{TOKEN}/sendMessage', data, timeout=20).read())
        if not r.get('ok'):
            sys.exit('telegram error: ' + str(r))
    p = json.load(open(PENDING))
    st = load_state()
    today = p['date']
    sent = st['sent'].setdefault(today, [])
    for a in p['alerts']:
        sent.append(f"{a['code']}:{a['type']}")
        if a['type'] == 'first':
            st['d1'].setdefault(today, {})[a['code']] = {'close': a['close'], 'tv': a['tv'], 'grade': a['grade'], 'name': a['name']}
        elif a['type'] == 'd2pass':
            st['verified'][a['code']] = {'name': a['name'], 'since': today, 'peak': 0}
    for k in ('sent', 'd1'):
        for day in sorted(st[k])[:-10]:
            st[k].pop(day)
    save_state(st)
    json.dump({'date': today, 'alerts': []}, open(PENDING, 'w'))
    print('sent', len(p['alerts']))


if __name__ == '__main__':
    if len(sys.argv) > 2 and sys.argv[1] == '--send':
        send(sys.argv[2])
    elif len(sys.argv) > 2 and sys.argv[1] == '--send-text':
        send_text(sys.argv[2])
    elif len(sys.argv) > 1 and sys.argv[1] == '--auto':
        auto()
    elif len(sys.argv) > 1 and sys.argv[1] == '--sectors':
        sectors()
    elif len(sys.argv) > 1 and sys.argv[1] == '--nh50':
        nh50()
    else:
        screen()
