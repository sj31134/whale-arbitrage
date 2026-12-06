"""경보 단계: 시장 신호와 포트폴리오 낙폭으로 정상·주의·경계·위험·한도를 정한다(CLAUDE.md 3절).

시장 신호는 이미 받아 둔 공개 자료만 읽는다. 금리·VIX·하이일드 스프레드(rates), 매크로 일봉(crash_risk),
프로그램매매(market_review), 공개 일정(public_schedule)이다. 여기서 새로 수집하지 않는다.
포트폴리오 낙폭과 보유분 재점검선은 이 Mac의 기록으로만 계산한다. 저장 파일에는 낙폭 수치를 두지만,
명령 출력과 public() 요약에는 단계와 건수만 남긴다(CLAUDE.md 7절).
"""

import bisect
import math
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from agents import intelligence as intel
from . import crash_risk, live_valuation, market_review, price_history, public_schedule, rates, store

FILE = "risk_stage.json"
ORDER = ("정상", "주의", "경계", "위험", "한도")
# 포트폴리오 낙폭(전고점 대비, 실현) 단계. CLAUDE.md 2절.
DRAWDOWN_STEPS = ((-25.0, "한도"), (-20.0, "위험"), (-15.0, "경계"), (-10.0, "주의"))
DRAWDOWN_MIN_DAYS = 5
VIX_LINES = (25.0, 30.0)
# VKOSPI는 공식 원천이 로그인(KRX 정보데이터시스템)이나 공공데이터포털 키를 요구해 받지 않는다.
# 대신 KODEX 200 21일 실현변동성을 쓴다. 내재변동성은 평균적으로 실현변동성보다 높아(변동성 위험
# 프리미엄, Carr & Wu 2009) VKOSPI 선(40·60)의 0.8배를 쓴다.
REALIZED_LINES = (32.0, 48.0)
HY_CHANGE_LINES = (0.50, 1.00)     # %p, 20영업일
HY_TOP_RANK = 90                    # 저장 기간(약 3년) 상위 10%
HY_MIN_DAYS = 250
RATE_CHANGE_LINES = (0.40, 0.60)   # %p, 20거래일
FLOW_MIN_SAMPLES = 60
FLOW_KEEP = 250
FLOW_LINES = (10, 5)               # 최근 1년 분포의 하위 백분위
TREND_ASSETS = (("069500.KS", "KODEX 200"), ("SOXX", "SOXX"), ("BTC-USD", "비트코인"))
HEDGE_DAYS = 60
SCHEDULE_KINDS = ("통화정책", "지표", "실적")
NEAR_PCT = 10.0
HOLDINGS_REUSE = timedelta(hours=36)
NOT_COLLECTED = (
    "VKOSPI (KRX 로그인·공공데이터포털 키 필요, KODEX 200 실현변동성으로 대신)",
    "외국인 수급",
    "코인 펀딩비·미결제약정·청산",
    "금 헤지 상관",
    "실적 추정치 변경",
    "보유 종목 증자·전환사채·감사의견·대주주 매도 공시",
)


def _level(value, lines):
    """값이 클수록 위험한 신호. lines = (주의선, 경계선)."""
    if value is None:
        return "미확인"
    return "경계" if value >= lines[1] else "주의" if value >= lines[0] else "정상"


def _worst(states):
    known = [s for s in states if s in ORDER]
    return max(known, key=ORDER.index) if known else "미확인"


def _signal(name, state, evidence, source):
    return dict(name=name, state=state, evidence=evidence, source=source)


def _dec(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def macro_series(package):
    """crash_risk가 받아 둔 공개 일봉 가운데 종목마다 가장 최근이고 가장 긴 기록을 고른다."""
    try:
        cache = intel.private_json(package, crash_risk.MACRO_SERIES_FILE, {}) if package is not None else {}
    except (OSError, ValueError):
        cache = {}
    best = {}
    for record in cache.values() if isinstance(cache, dict) else ():
        points = record.get("points") or []
        symbol = record.get("symbol")
        if not points or not symbol:
            continue
        rank = (points[-1][0], len(points))
        if symbol not in best or rank > best[symbol][0]:
            best[symbol] = (rank, record)
    return {symbol: [(day, float(close)) for day, close in record["points"]]
            for symbol, (_, record) in best.items()}


def _realized_vol(points, window=21):
    closes = [close for _, close in points]
    if len(closes) < window + 1 or min(closes[-window - 1:]) <= 0:
        return None
    rets = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - window, len(closes))]
    mean = sum(rets) / window
    return math.sqrt(sum((r - mean) ** 2 for r in rets) / (window - 1) * 252) * 100


def volatility(info, series):
    states, parts = [], []
    if info.get("vix") is not None:
        states.append(_level(info["vix"], VIX_LINES))
        parts.append(f'VIX {info["vix"]:.1f}({info["vix_day"]}, Cboe)')
    kospi = series.get("069500.KS") or []
    realized = _realized_vol(kospi)
    if realized is not None:
        states.append(_level(realized, REALIZED_LINES))
        parts.append(f"KODEX 200 21일 실현변동성 {realized:.0f}%({kospi[-1][0]}, VKOSPI 대신)")
    return _signal("변동성 국면", _worst(states), " · ".join(parts) or "자료 없음", "Cboe · 공개 일봉")


def trend(series):
    states, parts = [], []
    for symbol, label in TREND_ASSETS:
        closes = [close for _, close in series.get(symbol) or []]
        if len(closes) < 210:
            parts.append(f"{label} 일봉 {len(closes)}개(200일선 계산 불가)")
            continue
        ma200 = sum(closes[-200:]) / 200
        falling = sum(closes[-50:]) / 50 < sum(closes[-60:-10]) / 50
        below = closes[-1] < ma200
        states.append("경계" if below and falling else "주의" if below else "정상")
        parts.append(f"{label} 200일선 대비 {(closes[-1] / ma200 - 1) * 100:+.1f}%" + (" · 50일선 하락" if falling else ""))
    return _signal("추세 이탈", _worst(states), " · ".join(parts), "공개 일봉")


def credit(info):
    if info.get("hy") is None:
        return _signal("신용", "미확인", "하이일드 스프레드 자료 없음", "FRED(ICE BofA)")
    states = [_level(info["hy_change"], HY_CHANGE_LINES)] if info.get("hy_change") is not None else []
    if info.get("hy_count", 0) >= HY_MIN_DAYS and info.get("hy_rank", 0) >= HY_TOP_RANK:
        states.append("경계")
    change = "미확인" if info.get("hy_change") is None else f'{info["hy_change"]:+.2f}%p'
    return _signal("신용", _worst(states),
                   f'미 하이일드 스프레드 {info["hy"]:.2f}%({info["hy_day"]}) · 20영업일 {change}'
                   f' · {info["hy_count"]}일 중 백분위 {info["hy_rank"]}', "FRED(ICE BofA)")


def rate_move(info):
    if info.get("y10_change") is None:
        return _signal("금리", "미확인", "미 10년 금리 20거래일 변화 자료 없음", "미 재무부·FRED")
    return _signal("금리", _level(info["y10_change"], RATE_CHANGE_LINES),
                   f'미 10년 {info["y10"]:.2f}% · 20거래일 {info["y10_change"]:+.2f}%p({info["day"]})',
                   info.get("origin") or "미 재무부")


def flows(package, history):
    """코스피 프로그램매매 전체 5일 누적 순매수를 쌓아 최근 1년 백분위로 본다. 외국인 수급은 받지 않는다."""
    try:
        rows = market_review.snapshot(package).get("program", []) if package is not None else []
    except (OSError, ValueError, KeyError, TypeError):
        rows = []
    row = next((r for r in rows if r.get("venue") == "KOSPI" and r.get("category") == "전체"
                and r.get("five_day_net") is not None), None)
    if row:
        history[row["day"]] = float(row["five_day_net"]) * (100 if row.get("unit") == "억원" else 1)  # 백만원
    days = sorted(history)[-FLOW_KEEP:]
    history = {day: history[day] for day in days}
    if not days:
        return _signal("수급", "미확인", "프로그램매매 기록 없음 · 외국인 수급 미수집", "프로그램매매 공개 원천"), history
    latest_day = days[-1]
    latest = history[latest_day]
    text = f"코스피 프로그램 5일 누적 {latest / 100:+,.0f}억원({latest_day})"
    if len(days) < FLOW_MIN_SAMPLES:
        return _signal("수급", "미확인", f"{text} · 기록 {len(days)}일(60일부터 판정) · 외국인 수급 미수집",
                       "프로그램매매 공개 원천"), history
    rank = round(sum(v <= latest for v in history.values()) / len(days) * 100)
    state = "경계" if rank <= FLOW_LINES[1] else "주의" if rank <= FLOW_LINES[0] else "정상"
    return _signal("수급", state, f"{text} · {len(days)}일 중 하위 {rank}% · 외국인 수급 미수집",
                   "프로그램매매 공개 원천"), history


def hedge(series):
    """원화 투자자에게 달러가 한국 주식 헤지가 되는지: 달러/원과 KODEX 200 일간 수익률의 상관."""
    usd, kospi = dict(series.get("KRW=X") or []), dict(series.get("069500.KS") or [])
    days = sorted(set(usd) & set(kospi))[-(HEDGE_DAYS + 1):]
    if len(days) < 41:
        return _signal("헤지 유효성", "미확인", f"달러/원·KODEX 200 겹치는 일봉 {len(days)}개", "공개 일봉")
    fx = [usd[b] / usd[a] - 1 for a, b in zip(days, days[1:])]
    kr = [kospi[b] / kospi[a] - 1 for a, b in zip(days, days[1:])]
    mf, mk = sum(fx) / len(fx), sum(kr) / len(kr)
    cov = sum((a - mf) * (b - mk) for a, b in zip(fx, kr))
    spread = math.sqrt(sum((a - mf) ** 2 for a in fx) * sum((b - mk) ** 2 for b in kr))
    if spread == 0:
        return _signal("헤지 유효성", "미확인", "수익률 변동이 없어 상관 미확인", "공개 일봉")
    corr = cov / spread
    down = [a for a, b in zip(fx, kr) if b <= -0.02]
    state = "주의" if corr >= 0 else "정상"
    text = f"달러/원과 KODEX 200 {len(fx)}일 상관 {corr:+.2f}"
    if down:
        moved = sum(down) / len(down) * 100
        text += f" · KODEX 200 2%↓ {len(down)}일에 달러/원 평균 {moved:+.2f}%"
        if moved <= 0:
            state = "경계"
    return _signal("헤지 유효성", state, text + " · 금 미수집", "공개 일봉")


def _trading_days_after(day, count):
    out = []
    while len(out) < count:
        day += timedelta(days=1)
        if day.weekday() < 5:
            out.append(day)
    return out


def schedule(package, now):
    today = now.date()
    last = _trading_days_after(today, 3)[-1].isoformat()
    events = [e for e in public_schedule.upcoming(package, now, 10)
              if e.get("kind") in SCHEDULE_KINDS and e.get("day", "") <= last]
    state = "경계" if any(e["day"] == today.isoformat() for e in events) else "주의" if events else "정상"
    text = " · ".join(f'{e["day"][5:]} {e["title"]}' for e in events[:3]) or "3거래일 안 통화정책·지표·실적 일정 없음"
    return _signal("일정", state, text, "공개 일정(공식 일정표에서 확인한 것만)")


def recheck_line(rows):
    """(22거래일 최고가 − 3×ATR(22), 마지막 종가, 마지막 일봉 날짜). 일봉이 23개보다 적거나 값이 비정상이면 None."""
    bars = [(_dec(r["high"]), _dec(r["low"]), _dec(r["closing"])) for r in rows[-23:]]
    if len(bars) < 23 or any(v is None or v <= 0 for bar in bars for v in bar):
        return None
    ranges = [max(h - l, abs(h - prev), abs(l - prev)) for (h, l, _), (_, _, prev) in zip(bars[1:], bars[:-1])]
    return max(h for h, _, _ in bars[1:]) - 3 * sum(ranges) / len(ranges), bars[-1][2], rows[-1]["day"]


def holdings(package, accounts):
    """보유 종목마다 재점검 가격선까지 거리를 잰다.

    건수와 함께 선에 닿거나 다가간 종목 목록(rows)을 돌려준다. rows는 로컬 저장과 이 Mac의 위험 점검
    화면에만 쓰고, public()과 명령 출력에는 건수만 남긴다(CLAUDE.md 7절).
    가설 철회 가격은 연구 원장에 종목별로 있지 않아 기술적 선(22거래일 최고가 − 3×ATR)만 쓴다.
    """
    if accounts is None:
        return None
    counts = dict(checked=0, near=0, breached=0, no_bars=0)
    rows = []
    seen = set()
    with live_valuation.connection(package) as db:
        for account in accounts:
            for mark in account.get("marks", ()):
                symbol = str(mark.get("symbol", "")).strip()
                if not symbol or store.fiat_cash(symbol, mark.get("currency")) or symbol.upper() in ("USDT", "USDC"):
                    continue
                try:
                    key = price_history.local_history_key(db, account.get("provider"), mark)
                except (sqlite3.Error, ValueError, KeyError):
                    key = None
                ident = tuple(key) if key else (account.get("provider"), symbol.upper(), mark.get("currency"))
                if ident in seen:
                    continue
                seen.add(ident)
                found = recheck_line(price_history.series(db, tuple(key))[0]) if key and db is not None else None
                if found is None:
                    counts["no_bars"] += 1
                    continue
                line, close, last_day = found
                # 평가가는 원장 통화로 환산돼 있다. 일봉 통화와 다르면(원화 계좌의 해외 종목 등) 원래 통화의
                # 시세(market_price)를 쓰고, 그것도 없으면 마지막 일봉 종가로 잰다.
                same = key[2] == mark.get("currency")
                price = _dec(mark.get("price") if same else mark.get("market_price")) or close
                counts["checked"] += 1
                state = ("이탈" if price < line else
                         "10% 이내" if price <= line * (1 + Decimal(NEAR_PCT) / 100) else None)
                if state:
                    counts["breached" if state == "이탈" else "near"] += 1
                    rows.append(dict(symbol=symbol, currency=key[2], state=state, day=last_day,
                                     line=format(line.quantize(Decimal("0.0001")).normalize(), "f"),
                                     price=format(price.normalize(), "f"),
                                     gap_pct=round(float((price / line - 1) * 100), 1)))
    counts["rows"] = sorted(rows, key=lambda row: row["gap_pct"])
    return counts


def holding_signal(counts):
    if not counts or not counts.get("checked"):
        return _signal("보유분 재점검선", "미확인", "점검한 보유 종목 없음", "로컬 일봉")
    state = "경계" if counts["breached"] else "주의" if counts["near"] else "정상"
    return _signal("보유분 재점검선", state,
                   f'이탈 {counts["breached"]}건 · 10% 이내 {counts["near"]}건 (점검 {counts["checked"]}건)',
                   "로컬 일봉 · 건수만")


def _unit(row):
    """(수량, 단가, 시세 반영 여부). 시세가 없는 날은 원장 평가액 ÷ 수량을 단가로 쓴다."""
    quantity, price, value = _dec(row["quantity"]), _dec(row["price"]), _dec(row["valuation"])
    if quantity is not None and price is not None:
        return float(quantity), float(price), True
    if quantity and value is not None:
        return float(quantity), float(value / quantity), False
    return None


def drawdown(package, fx_points):
    """mark_day로 보유기간 수익률 지수를 만들고 기록 고점 대비 낙폭을 낸다(입출금 영향 제외).

    전날 수량을 오늘 가격으로 다시 평가하므로 입금·출금·매매로 수량이 바뀐 날도 수익률에 섞이지 않는다.
    현금은 수량 = 금액, 단가 1로 기록되므로 입금이 수익으로 잡히지 않고 비중만큼 낙폭을 희석한다.
    달러·USDT는 그날의 원/달러 종가(없으면 직전 값)로 원화 환산한다. 그 밖의 통화는 뺀다.
    """
    try:
        with live_valuation.connection(package, account_history=True) as db:
            if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='mark_day'").fetchone():
                return None
            rows = db.execute("SELECT day,pid,currency,quantity,price,valuation FROM mark_day ORDER BY day").fetchall()
    except sqlite3.Error:
        return None
    by_day = {}
    for row in rows:
        unit = _unit(row)
        if unit:
            by_day.setdefault(row["day"], {})[row["pid"]] = (row["currency"], *unit)
    days = sorted(by_day)[-400:]
    fx_days = [day for day, _ in fx_points]

    def rate(currency, day):
        if currency == "KRW":
            return 1.0
        if currency not in ("USD", "USDT"):
            return None
        at = bisect.bisect_right(fx_days, day) - 1
        return fx_points[at][1] if at >= 0 else None

    index = peak = 1.0
    peak_day, used = (days[0] if days else None), 0
    for d0, d1 in zip(days, days[1:]):
        before = after = 0.0
        for pid, (currency, quantity, price0, priced) in by_day[d0].items():
            later = by_day[d1].get(pid)
            f0, f1 = rate(currency, d0), rate(currency, d1)
            # 한쪽 날만 시세가 있으면 시세와 원장 평가액의 차이가 수익률처럼 보이므로 그 쌍은 뺀다.
            if later is None or later[3] != priced or not f0 or not f1:
                continue
            before += quantity * price0 * f0
            after += quantity * later[2] * f1
        if before <= 0:
            continue
        index *= after / before
        used += 1
        if index > peak:
            peak, peak_day = index, d1
    if len(days) < DRAWDOWN_MIN_DAYS or used < DRAWDOWN_MIN_DAYS - 1:
        return dict(stage="미확인", days=len(days))
    pct = round((index / peak - 1) * 100, 1)
    stage = next((name for line, name in DRAWDOWN_STEPS if pct <= line), "정상")
    return dict(stage=stage, drawdown_pct=pct, peak_day=peak_day, days=len(days), first_day=days[0], last_day=days[-1])


def market_stage(signals):
    alert = sum(s["state"] == "경계" for s in signals)
    caution = sum(s["state"] == "주의" for s in signals)
    if alert >= 3:
        return "위험"
    if alert == 2:
        return "경계"
    return "주의" if alert == 1 or caution >= 2 else "정상"


def read(package):
    try:
        doc = intel.private_json(package, FILE, {}) if package is not None else {}
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def refresh(package, *, accounts=None, now=None):
    """신호를 다시 계산해 저장하고 문서를 돌려준다. accounts가 없으면 36시간 안의 보유분 건수를 다시 쓴다."""
    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    old = read(package)
    info = rates.summary(rates.read(package)) if package is not None else rates.summary({})
    series = macro_series(package)
    flow_signal, flow_history = flows(package, dict(old.get("flow_history") or {}))
    signals = [volatility(info, series), trend(series), credit(info), rate_move(info), flow_signal,
               hedge(series), schedule(package, now)]
    counts = holdings(package, accounts)
    if counts is not None:
        counts["at"] = now.isoformat(timespec="seconds")
    else:
        prior = old.get("holdings") or {}
        if prior.get("at") and now - datetime.fromisoformat(prior["at"]) <= HOLDINGS_REUSE:
            counts = prior
    signals.append(holding_signal(counts))
    market = market_stage(signals)
    portfolio = drawdown(package, series.get("KRW=X") or []) or dict(stage="미확인", days=0)
    doc = dict(
        checked=now.isoformat(timespec="seconds"),
        stage=_worst([market, portfolio["stage"]]),
        market=dict(stage=market, alert=sum(s["state"] == "경계" for s in signals),
                    caution=sum(s["state"] == "주의" for s in signals)),
        portfolio=portfolio,
        signals=signals,
        holdings=counts,
        flow_history=flow_history,
        not_collected=list(NOT_COLLECTED),
    )
    if package is not None:
        intel.update_json(package, FILE, {}, lambda _: doc)
    return doc


def public(doc):
    """채팅·명령 출력용 요약. 포트폴리오 낙폭 수치와 고점 날짜, 수급 기록은 넣지 않는다."""
    counts = doc.get("holdings") or {}
    return {
        "기준시각": doc.get("checked"),
        "단계": doc.get("stage", "미확인"),
        "시장 단계": (doc.get("market") or {}).get("stage", "미확인"),
        "포트폴리오 단계": (doc.get("portfolio") or {}).get("stage", "미확인"),
        "신호": [{"이름": s["name"], "상태": s["state"], "근거": s["evidence"], "출처": s["source"]}
                 for s in doc.get("signals", [])],
        "보유분": {"점검": counts.get("checked", 0), "재점검선 이탈": counts.get("breached", 0),
                 "재점검선 10% 이내": counts.get("near", 0), "일봉 부족": counts.get("no_bars", 0)},
        "미수집": doc.get("not_collected", []),
    }
