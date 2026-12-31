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


# ---- 탑스탁 지침 (사용자 2026-12-15 확정, 근거: 안랩 2026-11-25, 지니언스 2026-11-12) ----
TS_MIN_MCAP = 2000        # 억, 시가총액 2,000억 이상
TS_BIG_MCAP = 10000       # 억, 시총 1조 이상 -> 시총 대비 거래대금 15% 이상
TS_BIG_RATIO = 15.0
TS_SMALL_MCAP = 5000      # 억, 시총 5,000억 미만 -> 80% 이상
TS_SMALL_RATIO = 80.0
TS_MID_RATIO = 40.0       # 5,000억~1조 구간 (사용자 2026-12-15 확정)


def ts_required(mcap):
    if mcap >= TS_BIG_MCAP:
        return TS_BIG_RATIO
    if mcap < TS_SMALL_MCAP:
        return TS_SMALL_RATIO
    return TS_MID_RATIO


LEAD_THEMES = 3     # 테마 상승률 상위 3 (사용자 지침: 섹터 상승률 3위 안)
LEAD_INDS = 3       # 업종 상승률 상위 3
PEER_CHG = 5.0      # 같은 그룹 동반 상승 기준
PEER_MIN = 2        # 본인 제외 동반 상승 종목 수


NARRATIVE_PROMPT = """너는 한국 주식 전략 리서치 보조다. 아래 종목이 오늘 '탑스탁' 후보로 포착됐다.
탑스탁 = 상승 강도와 파급력이 시장 최고인 주도주. 재료의 체급이 커야 한다:
- 통과: 글로벌 대형 이벤트, 섹터 전체를 끌어올리는 현실 세계의 흐름(내러티브), 회사 가치를 다시 매기게 하는 실적 서프라이즈
- 제외: 단순 공급계약, 테마 편입, 루머, 정치 테마, 주식병합·거래재개 같은 일회성 재료
기준 사례: 2026년 11월 해커들이 정부기관부터 증권사·코인거래소까지 연이어 털면서 보안이 국가·금융 전체의 필수 투자로 떠올랐고, 그 섹터의 대장이 안랩과 지니언스였다. 이런 식으로 "어떤 사건/흐름 → 왜 섹터 전체에 돈이 몰리는지 → 이 종목이 왜 대장인지"를 설명해야 한다.

종목: {name}
소속 주도 섹터: {group} ({kind} {chg:+.1f}%, 섹터 내 등락률 {rank}위), 동반 +5% 종목: {peers}
종목 뉴스 제목:
{news}
동반 종목 뉴스 제목:
{peer_news}

아래 형식 그대로, 한자 없이, 뉴스 제목에 근거해서만 답하라. 근거가 부족하면 그렇다고 써라.
체급: 통과 또는 제외
재료: (한 줄, 재료 종류와 체급 판단 이유)
내러티브: (2~3문장. 사건/흐름 → 섹터 전체 수급 → 이 종목이 대장인 이유)"""


def narrative(name, g, nw, peer_news):
    """ANTHROPIC_API_KEY가 있으면 Claude로 재료 체급 판단 + 섹터 내러티브 작성"""
    if not os.environ.get('ANTHROPIC_API_KEY'):
        return None
    try:
        import anthropic
        client = anthropic.Anthropic()
        prompt = NARRATIVE_PROMPT.format(
            name=name, group=g['group'], kind=g['kind'], chg=g['chg'], rank=g.get('rank_in_group', '-'),
            peers=', '.join(g['peer_names']) or '없음',
            news='\n'.join('- ' + n[9:] for n in nw) or '- 없음',
            peer_news='\n'.join('- ' + n[9:] for n in peer_news[:8]) or '- 없음')
        r = client.beta.messages.create(
            model='claude-opus-5-5', max_tokens=2000,
            output_config={'effort': 'low'},
            betas=['server-side-fallback-2026-07-01'], fallbacks='default',
            messages=[{'role': 'user', 'content': prompt}])
        if r.stop_reason == 'refusal':
            return None
        text = ''.join(b.text for b in r.content if b.type == 'text')
        out = {}
        for line in text.splitlines():
            for k, key in (('체급:', 'verdict'), ('재료:', 'material'), ('내러티브:', 'story')):
                if line.strip().startswith(k):
                    out[key] = line.split(':', 1)[1].strip()
        if out.get('verdict', '').startswith('통과'):
            out['verdict'] = '통과'
        elif out.get('verdict', '').startswith('제외'):
            out['verdict'] = '제외'
        return out or None
    except Exception as e:
        print('narrative error', e, file=sys.stderr)
        return None


def leading_groups():
    """code -> [(그룹명, 그룹 등락률, 동반 +5% 종목 수(본인 제외), 동반 종목명들)]"""
    res = {}
    for kind, n in (('theme', LEAD_THEMES), ('industry', LEAD_INDS)):
        gs = []
        for pg in range(1, 10):
            g = get(f'https://m.stock.naver.com/api/stocks/{kind}?page={pg}&pageSize=100').get('groups', [])
            gs += g
            if len(g) < 100:
                break
        gs = [g for g in gs if g['totalCount'] >= 3]
        gs.sort(key=lambda g: -num(g['changeRate']))
        for g in gs[:n]:
            st = get(f"https://m.stock.naver.com/api/stocks/{kind}/{g['no']}?page=1&pageSize=100").get('stocks', [])
            st.sort(key=lambda x: -num(x['fluctuationsRatio']))
            ups = [(x['itemCode'], x['stockName'], num(x['fluctuationsRatio'])) for x in st if num(x['fluctuationsRatio']) >= PEER_CHG]
            for rank, x in enumerate(st, 1):
                peers = [(c, nm, ch) for c, nm, ch in ups if c != x['itemCode']]
                res.setdefault(x['itemCode'], []).append(
                    {'group': g['name'], 'kind': '테마' if kind == 'theme' else '업종', 'chg': num(g['changeRate']),
                     'rank_in_group': rank, 'peers': len(peers), 'peer_names': [nm for _, nm, _ in peers[:4]],
                     'peer_codes': [c for c, _, _ in peers[:3]]})
    return res


def screen():
    now = dt.datetime.now(KST)
    today, hm = now.strftime('%Y%m%d'), now.strftime('%H%M')
    st = load_state()
    sent = st['sent'].setdefault(today, [])
    first = st.get('first', {})   # 종목별 첫 탑스탁 포착일: 한 번 포착·이튿날 검증하면 끝, 다시 알리지 않음
    idx = {m: index_chg(m) for m in ('KOSPI', 'KOSDAQ')}
    alerts = []
    lead = None
    for mkt in ('KOSPI', 'KOSDAQ'):
        for pg in range(1, 30):
            lst = get(f'https://m.stock.naver.com/api/stocks/up/{mkt}?page={pg}&pageSize=100').get('stocks', [])
            for s in lst:
                code, chg = s['itemCode'], num(s['fluctuationsRatio'])
                if chg <= 0 or s.get('stockEndType') != 'stock' or f'{code}:ts' in sent:
                    continue
                if first.get(code, today) < today:
                    continue                                   # 이미 지난 거래일에 포착·검증한 종목
                if not code.endswith('0') or s['stockName'].endswith(('우', '우B', '우C')):
                    continue                                   # 우선주 제외
                tv = num(s['accumulatedTradingValue']) / 100   # 억
                mcap_prev = num(s['marketValue']) / (1 + chg / 100)
                if mcap_prev < TS_MIN_MCAP:
                    continue
                ratio = tv / mcap_prev * 100
                need = ts_required(mcap_prev)
                if ratio < need:
                    continue
                if lead is None:
                    lead = leading_groups()
                groups = lead.get(code, [])
                if not groups:
                    continue                                   # 상승률 3위 안 섹터 소속이 아니면 제외
                groups.sort(key=lambda g: (g['kind'] != '테마', -g['peers']))
                try:
                    q = quote(code)
                except Exception:
                    continue
                nw = news(code, today)
                peer_news = []
                for pc in groups[0].get('peer_codes', []):
                    peer_news += news(pc, today, 3)
                nar = narrative(q['name'], groups[0], nw, peer_news)
                if nar and nar.get('verdict') == '제외':
                    continue                                   # 재료 체급 미달 (일회성 재료)
                alerts.append({'type': 'ts', 'sector': groups[0], 'index_chg': idx.get(mkt), 'narrative': nar, 'code': code, 'name': q['name'], 'market': mkt, 'chg': chg,
                               'mcap_prev': round(mcap_prev), 'tv': round(tv), 'ratio': round(ratio, 1), 'need': need,
                               'flows_prev': q['flows'], 'price': q['price'],
                               'news': nw, 'dart': dart_recent(code, today)})
            if len(lst) < 100 or (lst and num(lst[-1]['fluctuationsRatio']) <= 0):
                break
    save_state(st)
    out = {'date': today, 'time': hm, 'index': idx, 'alerts': alerts}
    json.dump(out, open(PENDING, 'w'), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))


def nh50():
    """52주 신고가 + 52주 신고거래량 (사용자 12/30 변경, 이전은 50일). 오늘 고가 > 직전 52주 최고가, 오늘 거래량 > 직전 52주 최대 거래량.
    상장 1년이 안 된 종목은 52주 비교가 안 되므로 제외."""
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
                     f'{(now - dt.timedelta(days=372)).strftime("%Y%m%d")}0000&endDateTime={today}2359')
        except Exception:
            return None
        if len(dd) < 2 or dd[-1]['localDate'] != today:
            return None
        start = (now - dt.timedelta(days=364)).strftime('%Y%m%d')
        if dd[0]['localDate'] > (now - dt.timedelta(days=357)).strftime('%Y%m%d'):
            return None                                    # 상장 1년 미만
        t, past = dd[-1], [x for x in dd[:-1] if x['localDate'] >= start]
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
            st = []
            for spg in range(1, 10):   # 100종목 넘는 업종(반도체 등)은 여러 페이지
                ss = get(f"https://m.stock.naver.com/api/stocks/industry/{g['no']}?page={spg}&pageSize=100").get('stocks', [])
                st += ss
                if len(ss) < 100:
                    break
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


def _eok(n):
    return f"{n / 10000:.2f}조" if n >= 10000 else f"{n:,.0f}억"


def _flows3(a):
    f = (a.get('flows_prev') or [{}])[0]
    if not f:
        return ['· 외국인 : -', '· 기관 : -', '· 개인 : -']
    px = num(f.get('closePrice', 0)) or a.get('price', 0)
    out = []
    for k, nm in (('foreignerPureBuyQuant', '외국인'), ('organPureBuyQuant', '기관'), ('individualPureBuyQuant', '개인')):
        q = num(f.get(k, 0))
        out.append(f"· {nm} : {q * px / 1e8:+,.0f}억 ({q:+,.0f}주)")
    return out, f.get('bizdate', '')


def format_alerts(p):
    hm = p['time'][:2] + ':' + p['time'][2:]
    idx = p['index']
    SEP = '━━━━━━━━━━━━━━'
    L = [f"🚀 <b>탑스탁 포착</b>  |  {p['date'][4:6]}/{p['date'][6:]} {hm}",
         f"코스피 {idx.get('KOSPI') or 0:+.1f}%  ·  코스닥 {idx.get('KOSDAQ') or 0:+.1f}%", '']
    for n, a in enumerate(p['alerts'], 1):
        fl = _flows3(a)
        flines, fday = (fl if isinstance(fl, tuple) else (fl, ''))
        reasons = [_esc(x[9:]) for x in a.get('news', [])[:2]] + [_esc('공시: ' + x[9:]) for x in a.get('dart', [])[:1]]
        L += [SEP, f"<b>{n}. {_esc(a['name'])}</b>", SEP, '',
              f"<b>등락률</b> : {a['chg']:+.2f}%",
              f"<b>시가총액</b> : {_eok(a['mcap_prev'])} (전일 기준)",
              f"<b>시총 대비 거래대금</b> : {a['ratio']}%  (거래대금 {_eok(a['tv'])}, 기준 {a['need']:.0f}% 이상)",
              f"<b>주도 섹터</b> : {_esc(a['sector']['group'])} ({a['sector']['kind']} 상승률 상위, {a['sector']['chg']:+.1f}%)",
              f"   동반 +5% {a['sector']['peers']}종목 : {_esc(', '.join(a['sector']['peer_names']) or '없음')}",
              ] + ([f"<b>재료 체급</b> : {_esc(a['narrative'].get('material', ''))}", '', '<b>섹터 내러티브</b>',
                    _esc(a['narrative'].get('story', ''))] if a.get('narrative') else []) + [
              '', f"<b>수급</b>" + (f" ({fday[4:6]}/{fday[6:]} 확정)" if fday else '')] + flines + \
             ['', '<b>상승 이유</b>'] + ([f"· {r}" for r in reasons] or ['· 관련 뉴스·공시 없음']) + ['']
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


D2_HM = os.environ.get('D2_HM', '0910')      # 사용자 12/23: 2일차 장 시작 10분 이내 검증
D2_OPEN = os.environ.get('D2_OPEN', '0900')  # 새해 첫 거래일 등 늦게 개장하는 날은 D2_OPEN=1000 D2_HM=1010
D2_LOW_PCT = -2.3   # 안랩 11/26(11/25 분출 다음날) 하루 최저가가 전일 종가 대비 -2.3%


def d2():
    """전일 탑스탁 알림 종목 이튿날 검증 (09:10 기준, 한 종목당 한 번)"""
    now = dt.datetime.now(KST)
    today = now.strftime('%Y%m%d')
    st = load_state()
    prev = sorted(k for k in st['d1'] if k < today)
    if not prev or not st['d1'][prev[-1]]:
        print('no d1'); return
    pday = prev[-1]
    # 직전 거래일에 첫 포착된 종목만 검증 (그 사이 거래일이 있었으면 이미 검증이 끝난 것)
    days = [x['localDate'] for x in get(f'https://api.stock.naver.com/chart/domestic/item/005930/day?startDateTime={pday}&endDateTime={today}')]
    if [d for d in days if pday < d < today]:
        print('no d1 (already verified)'); return
    rows = []
    for code, c in st['d1'][pday].items():
        if st.get('first', {}).get(code, pday) < pday:
            continue                                   # 첫 포착일 다음 거래일에만 검증
        m = get(f'https://api.stock.naver.com/chart/domestic/item/{code}/minute?startDateTime={today}{D2_OPEN}&endDateTime={today}{D2_HM}')
        m = [x for x in m if x['localDateTime'][8:12] <= D2_HM]
        q = quote(code)
        if not m:
            continue
        pc = q['prev']
        op = m[0]['openPrice']
        now_px = m[-1]['currentPrice']
        hi = max(x['highPrice'] for x in m)
        lo = min(x['lowPrice'] for x in m)
        ok = now_px >= pc * (1 + D2_LOW_PCT / 100) and now_px >= op
        rows.append({'code': code, 'name': q['name'], 'ok': ok, 'open': (op / pc - 1) * 100, 'now': (now_px / pc - 1) * 100,
                     'hi': (hi / pc - 1) * 100, 'lo': (lo / pc - 1) * 100})
        if ok:
            st['verified'][code] = {'name': q['name'], 'since': today, 'peak': 0}
    save_state(st)
    if not rows:
        print('no rows'); return
    SEP = '━━━━━━━━━━━━━━'
    L = [f"🔎 <b>탑스탁 이튿날 검증</b>  |  {today[4:6]}/{today[6:]} {D2_HM[:2]}:{D2_HM[2:]} 기준",
         f"대상 : {pday[4:6]}/{pday[6:]} 탑스탁 알림 종목", '',
         '통과 조건 (둘 다 충족)',
         f'· {D2_HM[:2]}:{D2_HM[2:]} 주가가 전일 종가 대비 {D2_LOW_PCT}% 이상',
         f'· {D2_HM[:2]}:{D2_HM[2:]} 주가가 시가 이상 (밀리지 않고 위로 가는 중)', '']
    for r in sorted(rows, key=lambda r: not r['ok']):
        L += [SEP, f"{'✅ 통과' if r['ok'] else '❌ 탑스탁 제외'}  <b>{_esc(r['name'])}</b>", SEP,
              f"· 시가 : {r['open']:+.1f}%",
              f"· {D2_HM[:2]}:{D2_HM[2:]} : {r['now']:+.1f}%",
              f"· 장 초반 고가 / 저가 : {r['hi']:+.1f}% / {r['lo']:+.1f}%", '']
    path = os.path.join(BASE, 'd2_msg.html')
    open(path, 'w').write('\n'.join(L).strip())
    send_text(path)


def _chunks(text, limit=3800):
    """줄 단위로 나눠 HTML 태그가 잘리지 않게 함"""
    out, cur = [], ''
    for line in text.split('\n'):
        if cur and len(cur) + len(line) + 1 > limit:
            out.append(cur); cur = line
        else:
            cur = cur + '\n' + line if cur else line
    if cur:
        out.append(cur)
    return out


def send_text(path):
    if not TOKEN:
        sys.exit('TELEGRAM_BOT_TOKEN 환경변수가 없습니다')
    text = open(path).read().strip()
    for chunk in _chunks(text):
        data = urllib.parse.urlencode({'chat_id': CHAT, 'text': chunk, 'parse_mode': 'HTML',
                                       'disable_web_page_preview': 'true'}).encode()
        r = json.loads(urllib.request.urlopen(f'https://api.telegram.org/bot{TOKEN}/sendMessage', data, timeout=20).read())
        if not r.get('ok'):
            sys.exit('telegram error: ' + str(r))
    print('sent text')


def send(path):
    if not TOKEN:
        sys.exit('TELEGRAM_BOT_TOKEN 환경변수가 없습니다')
    text = open(path).read().strip()
    for chunk in _chunks(text):
        data = urllib.parse.urlencode({'chat_id': CHAT, 'text': chunk, 'parse_mode': 'HTML',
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
        if a['type'] in ('first', 'ts'):
            st.setdefault('first', {}).setdefault(a['code'], today)
            st['d1'].setdefault(today, {})[a['code']] = {'name': a['name'], 'alert_price': a.get('price', a.get('close')),
                                                         'time': p.get('time'), 'chg': a.get('chg'),
                                                         'sector': (a.get('sector') or {}).get('group'),
                                                         'peers': (a.get('sector') or {}).get('peer_names', []),
                                                         'news': [n[9:] for n in a.get('news', [])[:4]]}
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
    elif len(sys.argv) > 1 and sys.argv[1] == '--d2':
        d2()
    elif len(sys.argv) > 1 and sys.argv[1] == '--auto':
        auto()
    elif len(sys.argv) > 1 and sys.argv[1] == '--sectors':
        sectors()
    elif len(sys.argv) > 1 and sys.argv[1] == '--nh50':
        nh50()
    else:
        screen()
