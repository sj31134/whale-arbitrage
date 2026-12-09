"""공개 지수 일봉으로 미리 고정한 타이밍 규칙을 표본 외 비교하고, 관문을 통과한 규칙만 우승으로 남긴다.

2026-12-09에 그날의 특이점(200일선 -18%대 이격, 21일 실현변동성 60~90%, 시장 폭 75% 급반등,
한·미 20일 수익률 괴리)을 가설로 바꿔 처음 실행했다. 매개변수는 문헌 기본값으로 고정하고 적합하지 않는다.

- 신호는 t일 종가까지의 정보로 만들고 t+1일 종가에 체결해 t+2일 수익부터 반영한다.
- 비용은 노출 변화 1당 10bp, 1배 인버스 헤지는 연 0.6% 보수를 뺀다. 현금 수익률은 0으로 둔다.
- 우승은 '표본 외 칼마 개선·샤프 유지 + 표본 내 유지 + 하위 구간 또는 낙폭 개선'을 두 시장 이상에서
  통과한 규칙이다. 샤프 우위의 통계적 유의성은 따로 표시하고 우승 조건에 넣지 않는다.

공개 지수만 받는다. 보유 목록을 원천에 넘기지 않는다.
"""

import json
import math
import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from agents import analyst_feeds, intelligence as intel
from . import discovery

FILE = "signal_tournament.json"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{}?period1=631152000&period2={}&interval=1d"
# (심볼, 이름, 완료 거래일 기준, 표본 외 시작일)
MARKETS = (
    ("069500.KS", "KODEX 200", "KR", "2016-01-01"),
    ("^KS11", "코스피", "KR", "2016-01-01"),
    ("^KQ11", "코스닥", "KR", "2016-01-01"),
    ("^SOX", "필라델피아 반도체", "US", "2016-01-01"),
    ("^GSPC", "S&P 500", "US", "2016-01-01"),
    ("BTC-USD", "비트코인", "UTC", "2020-01-01"),
)
RULES = {
    "TREND200": ("200일선 추세", "종가가 200일선 위면 보유, 아래면 현금 (Faber 2007)"),
    "VOLTGT15": ("변동성 목표 15%", "노출 = min(1, 15% ÷ 21일 실현변동성) (Moreira & Muir 2017)"),
    "TREND_VOL": ("추세 × 변동성 목표", "200일선 위에서만 변동성 목표 노출"),
    "DEEP_MR": ("깊은 이격 역추세", "200일선 대비 -15% 이하면 20거래일 보유"),
    "THRUST": ("하락장 급반등 추종", "200일선 -10% 이하에서 하루 +2.5% 이상이면 20거래일 보유"),
    "HIGHVOL_MR": ("고변동 역발상", "21일 실현변동성 40% 이상이면 20거래일 보유"),
    "HEDGE_INV50": ("1배 인버스 50% 헤지", "200일선 아래·50일선 하락이면 순노출 50%(인버스 보수 차감)"),
    "KRUS_GAP": ("한·미 괴리 회피", "미 20일 -3% 이하이고 한국이 5%p 이상 앞서면 국내 현금"),
}
EVENTS = {
    "DEEP15": "200일선 -15% 이하",
    "THRUST": "200일선 -10% 이하 · 하루 +2.5% 이상",
    "HIGHVOL40": "21일 실현변동성 40% 이상",
}
COST = 0.001
INV_FEE = 0.006 / 252
SUBS = (("2016-01-01", "2019-12-31"), ("2020-01-01", "2022-12-31"), ("2023-01-01", "2099-12-31"))
MIN_MARKETS = 2


def parse(raw, last_day):
    """완료 거래일까지의 수정종가. 장중 봉과 결측은 버린다."""
    doc = json.loads(raw)["chart"]["result"][0]
    zone = ZoneInfo(doc["meta"]["exchangeTimezoneName"])
    adjusted = (doc["indicators"].get("adjclose") or [{}])[0].get("adjclose")
    closes = adjusted or doc["indicators"]["quote"][0]["close"]
    series = {}
    for stamp, close in zip(doc["timestamp"], closes):
        if close is None or not close > 0:
            continue
        day = datetime.fromtimestamp(stamp, zone).date().isoformat()
        if day <= last_day:
            series[day] = float(close)
    days = sorted(series)
    return days, [series[d] for d in days]


def features(px):
    """일간 수익률, 200·50일선 이격, 50일선 5일 기울기, 21일 실현변동성(연율)."""
    n = len(px)
    r = [0.0] + [px[i] / px[i - 1] - 1 for i in range(1, n)]
    pre = [0.0]
    for p in px:
        pre.append(pre[-1] + p)
    ma = lambda k, i: (pre[i + 1] - pre[i + 1 - k]) / k if i >= k - 1 else None
    dev = [None if ma(200, i) is None else px[i] / ma(200, i) - 1 for i in range(n)]
    slope = [None if i < 54 else ma(50, i) - ma(50, i - 5) for i in range(n)]
    vol, s, q = [None] * n, 0.0, 0.0
    for i in range(n):
        s += r[i]
        q += r[i] * r[i]
        if i >= 21:
            s -= r[i - 21]
            q -= r[i - 21] * r[i - 21]
            vol[i] = math.sqrt(max(0.0, (q - s * s / 21) / 20) * 252)
    return r, dev, slope, vol


def positions(px, gap=None):
    """규칙별 목표 노출(t일 종가 정보). gap[i]가 참이면 한·미 괴리 신호."""
    r, dev, slope, vol = features(px)
    n = len(px)
    out = {k: [0.0] * n for k in ("BH", *RULES)}
    hold = dict(DEEP_MR=0, THRUST=0, HIGHVOL_MR=0)
    for i in range(n):
        out["BH"][i] = out["KRUS_GAP"][i] = 1.0
        d, v = dev[i], vol[i]
        if d is None or v is None:
            continue
        trend = 1.0 if d > 0 else 0.0
        target = min(1.0, 0.15 / v) if v > 0 else 1.0
        out["TREND200"][i], out["VOLTGT15"][i], out["TREND_VOL"][i] = trend, target, trend * target
        if d <= -0.15:
            hold["DEEP_MR"] = 20
        if d <= -0.10 and r[i] >= 0.025:
            hold["THRUST"] = 20
        if v >= 0.40:
            hold["HIGHVOL_MR"] = 20
        for k in hold:
            out[k][i] = 1.0 if hold[k] else 0.0
            hold[k] = max(0, hold[k] - 1)
        out["HEDGE_INV50"][i] = 0.5 if d < 0 and slope[i] is not None and slope[i] < 0 else 1.0
        if gap is not None and gap[i]:
            out["KRUS_GAP"][i] = 0.0
    if gap is None:
        del out["KRUS_GAP"]
    return r, out


def returns(r, pos, key):
    """이틀 전 신호를 하루 전 종가에 체결한 일별 순수익."""
    eq, prev = [0.0] * len(r), 0.0
    for i in range(2, len(r)):
        p = pos[i - 2]
        eq[i] = p * r[i] - abs(p - prev) * COST - (0.5 * INV_FEE if key == "HEDGE_INV50" and p < 1 else 0.0)
        prev = p
    return eq


def metrics(x):
    if len(x) < 60:
        return None
    mean = sum(x) / len(x)
    sd = math.sqrt(sum((v - mean) ** 2 for v in x) / len(x))
    wealth = peak = 1.0
    mdd = 0.0
    for v in x:
        wealth *= 1 + v
        peak = max(peak, wealth)
        mdd = min(mdd, wealth / peak - 1)
    cagr = wealth ** (252 / len(x)) - 1
    return dict(cagr=cagr, vol=sd * math.sqrt(252), sharpe=mean / sd * math.sqrt(252) if sd else 0.0,
                mdd=mdd, calmar=cagr / -mdd if mdd < 0 else 0.0)


def bootstrap_worse(a, b, *, reps=300, block=20, seed=0):
    """원형 블록 부트스트랩에서 규칙 샤프가 매수보유 이하인 비율."""
    n = len(a)
    if n < block * 3:
        return None
    rng = random.Random(seed)

    def prefix(xs):
        out = [0.0]
        for v in xs + xs[:block]:
            out.append(out[-1] + v)
        return out

    pa, qa = prefix(a), prefix([v * v for v in a])
    pb, qb = prefix(b), prefix([v * v for v in b])
    blocks, worse = n // block, 0
    m = blocks * block

    def sharpe(s, q):
        var = q / m - (s / m) ** 2
        return (s / m) / math.sqrt(var) if var > 0 else 0.0

    for _ in range(reps):
        sa = sqa = sb = sqb = 0.0
        for _ in range(blocks):
            j = rng.randrange(n)
            sa += pa[j + block] - pa[j]
            sqa += qa[j + block] - qa[j]
            sb += pb[j + block] - pb[j]
            sqb += qb[j + block] - qb[j]
        if sharpe(sa, sqa) - sharpe(sb, sqb) <= 0:
            worse += 1
    return worse / reps


def _window(days, xs, lo, hi="9999"):
    return [x for d, x in zip(days, xs) if lo <= d <= hi]


def gates(rule, base):
    """우승 관문 세 가지. 표본 외 개선, 2016년 이전 붕괴 없음, 하위 구간 또는 낙폭 개선."""
    o, b = rule["oos"], base["oos"]
    g1 = o["calmar"] > b["calmar"] and o["sharpe"] >= b["sharpe"] - 0.02
    g2 = bool(rule["is_"] and base["is_"] and rule["is_"]["sharpe"] >= base["is_"]["sharpe"] - 0.05)
    g3 = rule["sub_wins"] >= 2 or o["mdd"] >= 0.7 * b["mdd"]
    return dict(oos=g1, in_sample=g2, robust=g3, passed=g1 and g2 and g3)


def evaluate(days, px, oos, gap=None, *, reps=300):
    r, pos = positions(px, gap)
    base_eq = returns(r, pos["BH"], "BH")
    rules = {}
    for key, p in pos.items():
        eq = returns(r, p, key)
        subs = [(metrics(_window(days, eq, a, z)), metrics(_window(days, base_eq, a, z))) for a, z in SUBS]
        held = _window(days, p, oos)
        rules[key] = dict(
            oos=metrics(_window(days, eq, oos)), is_=metrics([x for d, x in zip(days, eq) if d < oos]),
            sub_wins=sum(1 for s, t in subs if s and t and s["sharpe"] > t["sharpe"]),
            exposure=sum(held) / max(1, len(held)), now=p[-1],
            p_worse=None if key == "BH" else bootstrap_worse(_window(days, eq, oos), _window(days, base_eq, oos),
                                                             reps=reps, seed=len(days)))
    for key, rule in rules.items():
        if key != "BH":
            rule["gates"] = gates(rule, rules["BH"])
    return rules


def event_study(px, h=20):
    """특이점 조건이 처음 켜진 날 다음 종가에 들어가 h거래일 보유한 수익과 전체 평균의 비교."""
    r, dev, _, vol = features(px)
    conds = {
        "DEEP15": lambda i: dev[i] is not None and dev[i] <= -0.15,
        "THRUST": lambda i: dev[i] is not None and dev[i] <= -0.10 and r[i] >= 0.025,
        "HIGHVOL40": lambda i: (vol[i] or 0) >= 0.40,
    }
    base = [px[i + 1 + h] / px[i + 1] - 1 for i in range(200, len(px) - h - 1)]
    mb = sum(base) / len(base) if base else 0.0
    out = {}
    for key, cond in conds.items():
        hits, last = [], -h
        for i in range(200, len(px) - h - 1):
            if cond(i) and i - last >= h:
                hits.append(px[i + 1 + h] / px[i + 1] - 1)
                last = i
        if len(hits) < 2:
            out[key] = dict(n=len(hits))
            continue
        m = sum(hits) / len(hits)
        sd = math.sqrt(sum((x - m) ** 2 for x in hits) / (len(hits) - 1))
        out[key] = dict(n=len(hits), mean=m, base=mb, hit=sum(x > 0 for x in hits) / len(hits),
                        t=(m - mb) / (sd / math.sqrt(len(hits))) if sd else None, worst=min(hits))
    return out


def completed_days(now):
    days = {m: discovery.price_window(m, now)[0] for m in ("KR", "US")}
    days["UTC"] = (now.astimezone(timezone.utc).date() - timedelta(days=1)).isoformat()
    return days


def board(markets):
    rows = []
    for key, (label, rule) in RULES.items():
        passed, deltas = [], []
        for sym, m in markets.items():
            v = m["rules"].get(key)
            if not v:
                continue
            base = m["rules"]["BH"]["oos"]
            deltas.append((v["oos"]["mdd"] - base["mdd"], v["oos"]["sharpe"] - base["sharpe"],
                           v["oos"]["calmar"] - base["calmar"]))
            if v["gates"]["passed"]:
                passed.append(sym)
        if not deltas:
            continue
        mean = lambda k: sum(d[k] for d in deltas) / len(deltas)
        rows.append(dict(key=key, label=label, rule=rule, passed=passed, tested=len(deltas),
                         mdd_change=mean(0), sharpe_change=mean(1), calmar_change=mean(2),
                         significant=[s for s in passed if (markets[s]["rules"][key]["p_worse"] or 1) < 0.10]))
    rows.sort(key=lambda x: (-len(x["passed"]), -x["mdd_change"], -x["sharpe_change"]))
    return rows


def _gaps(days, px, us20, us_keys):
    """한국 t일에는 그보다 앞선 미국 마감까지만 쓴다."""
    gap, j = [False] * len(days), -1
    for i, d in enumerate(days):
        while j + 1 < len(us_keys) and us_keys[j + 1] < d:
            j += 1
        if i >= 20 and j >= 0:
            us = us20[us_keys[j]]
            gap[i] = us < -0.03 and px[i] / px[i - 20] - 1 - us > 0.05
    return gap


def run(package, *, fetcher=analyst_feeds.fetch, now=None, reps=300):
    now = now or datetime.now(intel.KST)
    cutoff = completed_days(now)
    end = int(now.timestamp()) + 86400
    loaded = {}
    for sym, _, market, _ in MARKETS:
        url = URL.format(sym, end)
        loaded[sym] = (*parse(fetcher(dict(kind="quotes", url=url)), cutoff[market]), url)
    us_days, us_px, _ = loaded["^GSPC"]
    us20 = {us_days[i]: us_px[i] / us_px[i - 20] - 1 for i in range(20, len(us_px))}
    us_keys = sorted(us20)
    markets = {}
    for sym, label, market, oos in MARKETS:
        days, px, url = loaded[sym]
        if len(px) < 400 or days[0] >= oos:
            continue
        gap = _gaps(days, px, us20, us_keys) if market == "KR" else None
        r, dev, _, vol = features(px)
        markets[sym] = dict(
            label=label, market=market, first=days[0], last=days[-1], bars=len(days), oos_from=oos, source=url,
            now=dict(dev200=dev[-1], rv21=vol[-1], ret1=r[-1], krus_gap=bool(gap[-1]) if gap else None),
            rules=evaluate(days, px, oos, gap, reps=reps), events=event_study(px))
    table = board(markets)
    top = table[0] if table and len(table[0]["passed"]) >= MIN_MARKETS else None
    champion = dict(top, positions={s: markets[s]["rules"][top["key"]]["now"] for s in top["passed"]}) if top else None
    checked = now.astimezone(intel.KST).isoformat(timespec="seconds")
    days = {s: m["last"] for s, m in markets.items()}
    doc = dict(checked=checked, days=days, markets=markets, board=table, champion=champion,
               assumptions=dict(cost_bp=10, inverse_fee_pct=0.6, cash_return=0, lag_days=1, bootstrap_reps=reps))

    def merge(old):
        if old.get("checked", "") > checked:
            return old
        live = [x for x in old.get("live", []) if x.get("days") != days][-499:]
        live.append(dict(checked=checked, days=days,
                         positions={s: {k: v["now"] for k, v in m["rules"].items()} for s, m in markets.items()}))
        tracked = {s: {k: forward(live, s, k, *loaded[s][:2]) for k in m["rules"] if k != "BH"}
                   for s, m in markets.items()}
        return dict(doc, live=live, forward=tracked)

    intel.update_json(package, FILE, {}, merge)
    return read(package)


def forward(live, sym, key, days, px):
    """기록해 둔 노출로만 계산한 실전 성과. 신호일 t의 노출은 t+1 종가에 체결해 t+2 수익부터 받는다.

    기록이 빈 날은 마지막으로 기록한 노출을 그대로 들고 간다. 매수보유와 같은 날짜 구간을 비교한다.
    """
    latest = {}
    for x in live:  # 같은 거래일을 여러 번 기록했으면 가장 늦은 기록을 쓴다.
        if sym in x.get("days", {}) and key in x.get("positions", {}).get(sym, {}):
            latest[x["days"][sym]] = x["positions"][sym][key]
    marks = sorted(latest.items())
    if not marks:
        return None
    rule = base = 1.0
    held, prev, n, j = None, 0.0, 0, -1
    for i in range(2, len(days)):
        while j + 1 < len(marks) and marks[j + 1][0] <= days[i - 2]:
            j += 1
        if j < 0:
            continue
        held = marks[j][1]
        if prev is None or n == 0:
            prev = held
        r = px[i] / px[i - 1] - 1
        rule *= 1 + held * r - abs(held - prev) * COST - (0.5 * INV_FEE if key == "HEDGE_INV50" and held < 1 else 0.0)
        base *= 1 + r
        prev, n = held, n + 1
    return dict(since=marks[0][0], records=len(marks), days=n, rule=rule - 1, hold=base - 1, now=marks[-1][1])


def due(package, now, hours=6):
    """마지막 점검에서 hours 시간이 지났으면 다시 돌린다."""
    checked = read(package).get("checked")
    return not checked or now - datetime.fromisoformat(checked) >= timedelta(hours=hours)


def read(package):
    return intel.private_json(package, FILE, {}) if package is not None else {}


def drawdown(change):
    """최대낙폭 변화(음수 낙폭의 차)를 축소·확대로 읽히게 쓴다."""
    return f"{abs(change) * 100:.0f}%p " + ("축소" if change >= 0 else "확대")


def summary(doc, *, short=False):
    """카드 한 줄: (제목, 본문). short는 홈 배경 칸용."""
    if not doc.get("markets"):
        return "검증 자료 대기", "signal-tournament 실행 후 표시"
    champ = doc.get("champion")
    if not champ:
        return "우승 없음", f'{len(doc["board"])}개 규칙 모두 두 시장 이상 관문 미통과 · {doc["checked"][:10]}'
    now = " · ".join(f'{doc["markets"][s]["label"]} {champ["positions"][s]:.0%}' for s in champ["passed"])
    if short:
        return champ["label"], f'노출 {now} · 낙폭 {drawdown(champ["mdd_change"])} · {doc["checked"][5:10].replace("-", ".")}'
    return (champ["label"],
            f'{len(champ["passed"])}/{champ["tested"]}개 시장 통과 · 평균 최대낙폭 {drawdown(champ["mdd_change"])}'
            f' · 샤프 {champ["sharpe_change"]:+.2f} · 현재 노출 {now}')
