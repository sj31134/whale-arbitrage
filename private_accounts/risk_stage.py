"""경보 단계: 시장 신호와 포트폴리오 낙폭으로 정상·주의·경계·위험·한도를 정한다(CLAUDE.md 3절).

시장 신호는 이미 받아 둔 공개 자료만 읽는다. 금리·VIX·하이일드 스프레드(rates), 매크로 일봉(crash_risk),
프로그램매매(market_review), 공개 일정(public_schedule)이다. 여기서 새로 수집하지 않는다.
포트폴리오 낙폭과 보유분 재점검선은 이 Mac의 기록으로만 계산한다. 저장 파일에는 낙폭 수치를 두지만,
명령 출력과 public() 요약에는 단계와 건수만 남긴다(CLAUDE.md 7절).
"""

import bisect
import math
import re
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from agents import intelligence as intel
from . import evidence_pipeline, filing_calendar
from . import crash_risk, live_valuation, market_review, price_history, public_schedule, rates, store

FILE = "risk_stage.json"
ORDER = ("정상", "주의", "경계", "위험", "한도")
# 포트폴리오 낙폭(전고점 대비, 실현) 단계와 한도 비율. CLAUDE.md 2·4절.
DRAWDOWN_STEPS = ((-25.0, "한도"), (-20.0, "위험"), (-15.0, "경계"), (-10.0, "주의"))
DRAWDOWN_LIMIT = 0.25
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
HEDGE_RELEASE = (
    "경보 단계가 주의 이하로 완화(시장 경계 1개 이하 및 실현 낙폭 -15% 이내)",
    "3거래일 내 주요 일정(FOMC·CPI 등) 통과 후 변동성 안정(VIX < 25 · KODEX 200 21일 실현변동성 < 32%) 확인 시 단계적 해제",
)
HEDGE_INVALIDATE = (
    "지수가 급락 대신 박스권 등락을 반복해 1배 인버스 변동성 끌림(연 ≈ -σ², 월 ≈ -σ²/12) 누적이 방어 효과를 넘을 때",
    "지수는 버티고 보유 개별 종목 악재로만 하락해 지수 인버스 상관이 깨질 때(개별 재점검선·교체로 전환)",
    "원화 강세·선물 롤오버·합성 스왑 비용으로 인버스 추적 괴리가 확대될 때",
)
NOT_COLLECTED = (
    "VKOSPI (KRX 로그인·공공데이터포털 키 필요, KODEX 200 실현변동성으로 대신)",
    "외국인 수급",
    "코인 펀딩비·미결제약정·청산",
    "금 헤지 상관",
    "실적 추정치 변경",
    "해외 보유분 공시 및 제목으로 확인되지 않는 공시 본문 사건",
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


def filing_signal(package, accounts, book, now, directory=None):
    """DART 최근 50건 RSS에서 보존한 접수번호를 국내 보유 발행사와 대조한다."""
    from agents.portfolio import portfolio_accounts

    source = "DART 최근 50건 RSS · 로컬 대조"
    unknown = _signal("보유분 공시", "미확인", "대조 자료 부족", source)
    try:
        doc = evidence_pipeline.read(package)
        checked = datetime.fromisoformat(doc["risk_checked"])
        if not timedelta(0) <= now - checked <= HOLDINGS_REUSE:
            return unknown
        if accounts is None and directory is not None:
            book = live_valuation.read(package)
            accounts = portfolio_accounts(directory, package, quote_book=book)
        if not accounts:
            return unknown
        if book is None:
            book = live_valuation.read(package)
        names = set()
        complete = doc.get("status") == "수신" and doc.get("risk_complete") is True
        for account in accounts:
            if account.get("provider") not in store.BROKERS:
                continue
            if "marks" not in account:
                complete = False
            for mark in account.get("marks", ()):
                symbol = mark["symbol"]
                if store.fiat_cash(symbol, mark.get("currency")):
                    continue
                instrument = mark.get("instrument")
                if instrument and instrument[0] != "KRX":
                    continue
                if not instrument and mark.get("currency") != "KRW":
                    continue
                quote = book.match(account["provider"], symbol, mark["currency"], mark.get("direct_ids", ()))
                if quote and quote["venue"] == "KRX" and quote.get("name"):
                    names.add(filing_calendar._plain(quote["name"]))
                elif not quote or quote["venue"] == "KRX":
                    complete = False
                    if not mark.get("direct_ids") and re.search("[가-힣]", symbol):
                        names.add(filing_calendar._plain(symbol))
        matched = sum(filing_calendar._plain(row["company"]) in names
                      and timedelta(0) <= now - datetime.fromisoformat(row["published"]) <= evidence_pipeline.FILING_WINDOW
                      for row in doc["risk_filings"].values())
    except (OSError, sqlite3.Error, KeyError, ValueError, TypeError):
        return unknown
    if not matched and not complete:
        return unknown
    return _signal("보유분 공시", "경계" if matched else "정상", f"위험 공시 {matched}건", source)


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


def loss_room(drawdown_pct):
    """기록 고점 대비 낙폭 비율 d(양수)와 한도(-25%)까지 남은 손실 여유 R = (0.25 - d) / (1 - d)."""
    if drawdown_pct is None:
        return None, None
    d = max(0.0, -float(drawdown_pct) / 100.0)
    room = max(0.0, (DRAWDOWN_LIMIT - d) / (1.0 - d)) if d < 1.0 else 0.0
    return d, room


def volatility_drag(vol_pct):
    """-1배 일일 재조정 인버스의 예상 변동성 끌림(Cheng & Madhavan 2009): 연 ≈ -σ², 월 ≈ -σ²/12."""
    if vol_pct is None or vol_pct < 0:
        return None, None
    sigma = float(vol_pct) / 100.0
    return -round(sigma * sigma * 100.0, 1), -round(sigma * sigma / 12.0 * 100.0, 1)


def _is_1x_inverse(symbol, name, english=""):
    from . import instruments
    text = f"{name or ''} {english or ''}"
    if "롱" in (name or "") or re.search(r"\bLONG\b", english or "", re.IGNORECASE):
        return None
    if re.search(r"(?:[1-9]\.\d+|[2-9])\s*(?:X|배)|ULTRA\s*SHORT", text, re.IGNORECASE):
        return None
    prof = instruments.lookup(symbol, name)
    if prof["kind"] == "leveraged" and prof["multiplier"] == -1 and prof["index"]:
        return prof["underlying"]
    return None


def inverse_instruments(package, series):
    """노출과 맞는 1배 인버스(코스피200·나스닥100·반도체)의 공개 상장 여부와 변동성 끌림을 계산한다."""
    from . import monitor
    shocks = monitor.STRESS_PRESETS["combined"][1]
    listed = {}
    bar_series = {}
    try:
        with live_valuation.connection(package) as db:
            if db is not None:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='quote'").fetchone():
                    rows = db.execute(
                        "SELECT venue, symbol, name, english FROM quote "
                        "WHERE venue IN ('KRX','NASDAQ','NYSE','AMEX') "
                        "AND (name LIKE '%인버스%' OR english LIKE '%INVERSE%' OR english LIKE '%SHORT%') "
                        "ORDER BY CASE WHEN upper(name) LIKE '%ETN%' THEN 1 ELSE 0 END, venue, symbol"
                    ).fetchall()
                    for row in rows:
                        under = _is_1x_inverse(row["symbol"], row["name"], row["english"])
                        if under:
                            label = f'{row["symbol"]} {row["name"]}'.strip() if row["name"] else row["symbol"]
                            listed.setdefault(under, []).append(label)
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='price_bar'").fetchone():
                    for key in (("KRX", "069500", "KRW"), ("NASDAQ", "QQQ", "USD"),
                                ("KRX", "133690", "KRW"), ("NASDAQ", "SOXX", "USD")):
                        bars, _ = price_history.series(db, key)
                        pts = [(r["day"], float(r["closing"])) for r in bars[-30:] if _dec(r["closing"])]
                        if len(pts) >= 22:
                            bar_series[key] = pts
    except sqlite3.Error:
        pass

    def vol_for(candidates):
        for pts, basis in candidates:
            vol = _realized_vol(pts or [])
            if vol is not None:
                return round(vol, 1), pts[-1][0], basis
        return None, None, None

    kospi_items = listed.get("KOSPI200") or ["114800 KODEX 인버스", "123310 TIGER 인버스"]
    ndx_kr = listed.get("NDX") or []
    ndx_items = ([*ndx_kr[:1], "PSQ"] if "PSQ" not in " ".join(ndx_kr) else ndx_kr[:2])
    us_semi, kr_semi = listed.get("SOX") or [], listed.get("KR_SEMI") or []
    if not us_semi and not kr_semi:
        semi_avail, semi_prod = False, "없음"
    elif us_semi and not kr_semi:
        semi_avail, semi_prod = True, f"{us_semi[0]} (국내반도체 1배 없음)"
    elif kr_semi and not us_semi:
        semi_avail, semi_prod = True, f"{kr_semi[0]} (미국반도체 1배 없음)"
    else:
        semi_avail, semi_prod = True, f"{kr_semi[0]} · {us_semi[0]}"

    specs = (
        ("kospi200", "코스피200", True, " · ".join(kospi_items[:2]), float(shocks["equities_krw"]),
         ((series.get("069500.KS"), "KODEX 200 21일"), (bar_series.get(("KRX", "069500", "KRW")), "KODEX 200 21일"))),
        ("ndx", "나스닥100", True, " · ".join(ndx_items), float(shocks["equities"]),
         ((series.get("QQQ"), "QQQ 21일"), (bar_series.get(("NASDAQ", "QQQ", "USD")), "QQQ 21일"),
          (bar_series.get(("KRX", "133690", "KRW")), "TIGER 미국나스닥100 21일(환노출)"))),
        ("semi", "반도체", semi_avail, semi_prod, float(shocks["equities_ai"]),
         ((series.get("SOXX"), "SOXX 21일"), (bar_series.get(("NASDAQ", "SOXX", "USD")), "SOXX 21일"))),
    )
    out = []
    for key, label, available, product, shock_pct, vol_sources in specs:
        vol_pct, vol_day, vol_basis = vol_for(vol_sources)
        annual_drag, monthly_drag = volatility_drag(vol_pct)
        out.append(dict(
            key=key, index=label, available=available, product=product, shock_pct=shock_pct,
            vol_pct=vol_pct, vol_day=vol_day, vol_basis=vol_basis,
            annual_drag_pct=annual_drag, monthly_drag_pct=monthly_drag,
        ))
    return out


def portfolio_stress(package, accounts, quote_book, series, now):
    """로컬 계좌 보유분으로 복합 위기 손실(C), 약세 시나리오 합계, 지수별 노출을 계산한다."""
    if accounts is None:
        return None
    if not accounts:
        return dict(ok=False, reason="보유 계좌 자료 없음", at=now.isoformat(timespec="seconds"))
    from agents import portfolio as port_mod
    from . import command_board, instruments, live_panel, local_sources, monitor, research_book

    qb = quote_book if quote_book is not None else (live_valuation.read(package) if package is not None else None)
    usd_krw = _dec((getattr(qb, "fx", None) or {}).get("price"))
    if (usd_krw is None or usd_krw <= 0) and series.get("KRW=X"):
        usd_krw = _dec(series["KRW=X"][-1][1])
    usdt_usd = _dec((getattr(qb, "usdt_usd", None) or {}).get("price"))

    def rate_krw(ccy):
        if ccy == "KRW":
            return Decimal(1)
        if ccy == "USD":
            return usd_krw if usd_krw and usd_krw > 0 else None
        if ccy == "USDT":
            return usd_krw * usdt_usd if usd_krw and usd_krw > 0 and usdt_usd and usdt_usd > 0 else None
        return None

    try:
        roles = port_mod.load_roles(package) if package is not None else {}
    except (OSError, ValueError):
        roles = {}
    try:
        supplemental = local_sources.cash_observations(package, now) if package is not None else {}
    except (OSError, ValueError):
        supplemental = {}
    tags_map = getattr(qb, "tags", None)
    if not tags_map and package is not None:
        try:
            tags_map = intel.private_json(package, intel.NOTES, {}).get("tags", {})
        except (OSError, ValueError):
            tags_map = {}
    tags_map = tags_map or {}
    try:
        ideas = sorted((r for r in research_book.entries(package) if r.get("result") is None),
                       key=lambda r: r.get("created", ""), reverse=True) if package is not None else []
    except (OSError, ValueError, sqlite3.Error):
        ideas = []

    _, shocks = monitor.STRESS_PRESETS["combined"]
    positions, bucket_krw = [], {}
    total_krw = cash_krw = Decimal(0)
    track_exposure = {k: Decimal(0) for k in ("kospi200", "ndx", "semi", "other")}
    track_loss = {k: Decimal(0) for k in ("kospi200", "ndx", "semi", "other")}
    groups = {}
    missing_cash_accounts = 0

    for acc in accounts:
        prov = acc.get("provider") or "kis"
        alias = acc.get("account") or "main"
        when = acc.get("as_of") or ""
        try:
            ledger_dt = datetime.fromisoformat(when) if when else None
        except ValueError:
            ledger_dt = None
        marks = [dict(m) for m in acc.get("marks", ())]
        for (sp_prov, sp_alias, sp_ccy), (obs_dt, cash_amt) in supplemental.items():
            if (sp_prov, sp_alias) != (prov, alias):
                continue
            has_fiat = any(m.get("currency") == sp_ccy and store.fiat_cash(m.get("symbol", ""), sp_ccy) for m in marks)
            if not has_fiat or (ledger_dt and obs_dt > ledger_dt):
                marks = [m for m in marks if not (m.get("currency") == sp_ccy and store.fiat_cash(m.get("symbol", ""), sp_ccy))]
                marks.append(dict(symbol=sp_ccy, currency=sp_ccy, qty=str(cash_amt), value=str(cash_amt), price="1"))
        req_ccys = {"USD" if m.get("currency") == "USDT" else m.get("currency")
                    for m in marks if not store.fiat_cash(m.get("symbol", ""), m.get("currency"))} & {"KRW", "USD"}
        present_fiat = {m.get("currency") for m in marks if store.fiat_cash(m.get("symbol", ""), m.get("currency"))}
        if req_ccys - present_fiat:
            missing_cash_accounts += 1

        by_ccy = {}
        for m in marks:
            sym = str(m.get("symbol", "")).strip()
            ccy = m.get("currency")
            if not sym or not ccy:
                continue
            if "환율 미확인" in str(m.get("state", "")):
                return dict(ok=False, reason="보유 종목 평가액 또는 환율 미확인", at=now.isoformat(timespec="seconds"))
            val = _dec(m.get("value"))
            if val is None:
                qty, px = _dec(m.get("qty")), _dec(m.get("price"))
                val = qty * px if qty is not None and px is not None else None
            fx = rate_krw(ccy)
            if val is None or val < 0 or fx is None:
                return dict(ok=False, reason="보유 종목 평가액 또는 환율 미확인", at=now.isoformat(timespec="seconds"))
            by_ccy.setdefault(ccy, []).append((m, sym, val, fx))

        for ccy, items in by_ccy.items():
            bucket_native = sum((val for _, _, val, _ in items), Decimal(0))
            if bucket_native <= 0:
                continue
            key = (prov, alias, ccy)
            bucket_krw[key] = bucket_krw.get(key, Decimal(0)) + bucket_native * items[0][3]
            for m, sym, val, fx in items:
                v_krw = val * fx
                total_krw += v_krw
                w_pct = format(val / bucket_native * Decimal(100), "f")
                explicit_role = roles.get((prov, alias, sym))
                tasks = port_mod.responsibilities(prov, sym, explicit_role)
                positions.append(dict(provider=prov, account=alias, currency=ccy, symbol=sym,
                                      weight_pct=w_pct, role=explicit_role, tasks=tasks, as_of=when))
                if store.fiat_cash(sym, ccy):
                    cash_krw += v_krw
                    continue
                eff_role = "equities" if explicit_role == "us_small_cap_high_beta" else explicit_role
                if not eff_role:
                    if sym.upper() in port_mod.CASH_NAMES:
                        eff_role = "cash"
                    elif "crypto" in tasks:
                        eff_role = "crypto"
                    elif "real_estate" in tasks:
                        eff_role = "real_estate"
                    elif "equities" in tasks:
                        eff_role = "equities"
                if sym.upper() in ("USDT", "USDC"):
                    row_shock = -5
                elif eff_role == "equities":
                    row_shock = monitor._equity_shock(shocks, sym, ccy)
                else:
                    row_shock = shocks.get(eff_role, 0)

                inst = m.get("instrument")
                code = (inst[1] if inst else sym).upper()
                kind = instruments.lookup(code, sym)
                pid = intel.position_id(prov, alias, sym, ccy)
                row_tags = set(tags_map.get(pid, ()))
                if sym.upper() in ("USDT", "USDC") or eff_role != "equities" or kind["kind"] == "gold":
                    track, exp_delta = "other", v_krw
                elif kind["kind"] == "leveraged":
                    mult = Decimal(kind["multiplier"])
                    under = kind["underlying"]
                    if under in instruments.AI_INDEXES or under in crash_risk.AI_TOKENS:
                        track = "semi"
                    elif under in ("KOSPI200", "KOSDAQ150", "KR_INDEX"):
                        track = "kospi200"
                    elif under in ("NDX", "SPX"):
                        track = "ndx"
                    else:
                        track = "kospi200" if ccy == "KRW" else "ndx"
                    exp_delta = v_krw * mult
                elif ("factor:ai_semi" in row_tags and "factor:non_ai_semi" not in row_tags) or (
                    "factor:non_ai_semi" not in row_tags and (
                        code in crash_risk.AI_TOKENS or sym.upper() in crash_risk.AI_TOKENS or "반도체" in sym.upper()
                    )
                ):
                    track, exp_delta = "semi", v_krw
                elif ccy == "KRW":
                    track, exp_delta = "kospi200", v_krw
                else:
                    track, exp_delta = "ndx", v_krw
                track_exposure[track] += exp_delta
                track_loss[track] += -v_krw * Decimal(row_shock) / Decimal(100)

                canon = live_panel._canonical_symbol(prov, sym)
                grp = groups.setdefault(canon, dict(key=canon, value=Decimal(0), prices=set(), instrument=None))
                grp["value"] += v_krw
                grp["instrument"] = grp["instrument"] or inst
                px = _dec(m.get("market_price")) or _dec(m.get("price"))
                px_ccy = m.get("market_currency") or ccy
                if px is not None and px > 0 and px_ccy:
                    grp["prices"].add((px, px_ccy))

    if total_krw <= 0:
        return dict(ok=False, reason="양의 포트폴리오 평가액 없음", at=now.isoformat(timespec="seconds"))

    buckets = monitor.stress_buckets(positions, shocks, is_combined=True)
    crisis_change_krw = sum((bucket_krw[k] * buckets[k]["conservative"] / Decimal(100)
                             for k in bucket_krw if k in buckets), Decimal(0))
    crisis_loss_krw = max(Decimal(0), -crisis_change_krw)

    matched, bear_loss_krw = 0, Decimal(0)
    for grp in groups.values():
        idea = command_board.idea_for(grp, ideas) if ideas else None
        if not idea:
            continue
        bear_px = _dec(idea["a"].get("bear"))
        idea_ccy = idea["a"].get("currency")
        same_px = next((px for px, ccy in grp["prices"] if ccy == idea_ccy), None)
        if bear_px is None or same_px is None or same_px <= 0:
            continue
        matched += 1
        bear_loss_krw += grp["value"] * max(Decimal(0), Decimal(1) - bear_px / same_px)

    non_cash = len(groups)
    if non_cash > 0 and matched == non_cash:
        bear = dict(complete=True, matched=matched, total=non_cash,
                    loss_pct=round(float(bear_loss_krw / total_krw * 100), 1),
                    loss_krw=round(float(bear_loss_krw)))
    else:
        bear = dict(complete=False, matched=matched, total=non_cash,
                    known_loss_pct=round(float(bear_loss_krw / total_krw * 100), 1) if matched else None,
                    known_loss_krw=round(float(bear_loss_krw)) if matched else None)

    return dict(
        ok=True,
        at=now.isoformat(timespec="seconds"),
        total_krw=float(total_krw),
        cash_krw=float(cash_krw),
        crisis_loss_krw=float(crisis_loss_krw),
        crisis_loss_ratio=float(crisis_loss_krw / total_krw),
        track_exposure_krw={k: float(v) for k, v in track_exposure.items()},
        track_loss_krw={k: float(v) for k, v in track_loss.items()},
        missing_cash_accounts=missing_cash_accounts,
        bear=bear,
    )


def hedge_review(portfolio_dd, basis, instruments):
    """낙폭 여유(R), 복합 위기 손실(C), 필요분(C - R), 1배 인버스 규모를 합쳐 로컬 문서를 만든다."""
    d, room = loss_room((portfolio_dd or {}).get("drawdown_pct"))
    base_rows = [dict(inst, exposure_pct=None, size_pct=None, size_krw=None, split_pct=None, split_krw=None)
                 for inst in instruments]
    meta = dict(
        cash_floor_pct=crash_risk.CASH_FLOOR_PCT,
        release=list(HEDGE_RELEASE),
        invalidate=list(HEDGE_INVALIDATE),
    )
    if room is None:
        return dict(calculated=False, reason="포트폴리오 낙폭 미확인 (일별 평가 기록 5일 미만)",
                    instruments=base_rows, basis=basis, **meta)
    if not basis or not basis.get("ok"):
        reason = (basis or {}).get("reason") or "보유 평가 미확인 (계좌 대조 필요)"
        return dict(calculated=False, reason=reason, room_pct=round(room * 100.0, 1),
                    instruments=base_rows, basis=basis, **meta)

    total_krw = basis["total_krw"]
    cash_krw = basis["cash_krw"]
    c_ratio = max(0.0, basis["crisis_loss_ratio"])
    need_ratio = max(0.0, c_ratio - room)
    cash_pct = round(cash_krw / total_krw * 100.0, 1)
    cash_excess_krw = max(0.0, cash_krw - total_krw * (crash_risk.CASH_FLOOR_PCT / 100.0))
    avail_eq_loss = sum(max(0.0, basis["track_loss_krw"].get(inst["key"], 0.0))
                        for inst in instruments if inst["available"])

    rows = []
    for inst in instruments:
        shock_abs = abs(inst["shock_pct"]) / 100.0
        exp_krw = max(0.0, basis["track_exposure_krw"].get(inst["key"], 0.0))
        exp_ratio = exp_krw / total_krw
        row = dict(inst, exposure_pct=round(exp_ratio * 100.0, 1),
                   size_pct=None, size_krw=None, split_pct=None, split_krw=None)
        if inst["available"] and shock_abs > 0:
            size_ratio = need_ratio / shock_abs
            if need_ratio > 0 and avail_eq_loss > 0:
                share = max(0.0, basis["track_loss_krw"].get(inst["key"], 0.0)) / avail_eq_loss
                split_ratio = min(exp_ratio, (need_ratio * share) / shock_abs)
            else:
                split_ratio = 0.0
            row.update(
                size_pct=round(size_ratio * 100.0, 1),
                size_krw=round(total_krw * size_ratio),
                split_pct=round(split_ratio * 100.0, 1),
                split_krw=round(total_krw * split_ratio),
            )
        rows.append(row)

    other_loss_pct = round(max(0.0, basis["track_loss_krw"].get("other", 0.0)) / total_krw * 100.0, 1)
    return dict(
        calculated=True,
        reason=None,
        drawdown_pct=round(-d * 100.0, 1),
        room_pct=round(room * 100.0, 1),
        crisis_loss_pct=round(c_ratio * 100.0, 1),
        crisis_loss_krw=round(basis["crisis_loss_krw"]),
        need_pct=round(need_ratio * 100.0, 1),
        need_krw=round(total_krw * need_ratio),
        cash_pct=cash_pct,
        cash_excess_pct=round(cash_excess_krw / total_krw * 100.0, 1),
        cash_excess_krw=round(cash_excess_krw),
        missing_cash_accounts=basis.get("missing_cash_accounts", 0),
        other_crisis_loss_pct=other_loss_pct,
        bear=basis.get("bear"),
        instruments=rows,
        basis=basis,
        **meta,
    )


def public_hedge(hedge_doc):
    """채팅·명령 출력용 헤지 요약. 계산 여부와 공개 비용 추정만 넣고 규모·금액·비중·낙폭 여유는 빼 둔다."""
    h = hedge_doc or {}
    items = []
    for row in h.get("instruments", ()):
        vol = (f'{row["vol_pct"]:.1f}%({row["vol_day"]}, {row["vol_basis"]})'
               if row.get("vol_pct") is not None else "미확인")
        drag = (f'연 {row["annual_drag_pct"]:+.1f}% · 월 {row["monthly_drag_pct"]:+.1f}%'
                if row.get("monthly_drag_pct") is not None else "미확인")
        items.append({
            "지수": row["index"],
            "상품": row["product"],
            "위기 충격": f'{row["shock_pct"]:+.0f}%',
            "실현변동성": vol,
            "예상 변동성 끌림": drag,
        })
    done = bool(h.get("calculated"))
    state = ("계산 완료 · 규모·금액·비중은 로컬(.local/risk_stage.json · /risks#hedge-review) 전용"
             if done else f'계산 보류 · {h.get("reason") or "자료 대기"}')
    return {
        "계산 완료": done,
        "상태": state,
        "수단": items,
        "원칙": "1배 인버스만 사용(2배 이상 기본 제외) · 변동성 끌림 ≈ -실현변동성²(연), -실현변동성²/12(월)",
    }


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


def refresh(package, *, accounts=None, quote_book=None, now=None, filing_directory=None):
    """신호와 헤지 검토안을 다시 계산해 저장하고 문서를 돌려준다. accounts가 없으면 36시간 안의 보유분 기록을 다시 쓴다."""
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
    signals.append(filing_signal(package, accounts, quote_book, now, filing_directory))
    market = market_stage(signals)
    portfolio = drawdown(package, series.get("KRW=X") or []) or dict(stage="미확인", days=0)
    basis = portfolio_stress(package, accounts, quote_book, series, now)
    if basis is None:
        prior_basis = ((old.get("hedge") or {}).get("basis")) or {}
        if prior_basis.get("at") and now - datetime.fromisoformat(prior_basis["at"]) <= HOLDINGS_REUSE:
            basis = prior_basis
    hedge_doc = hedge_review(portfolio, basis, inverse_instruments(package, series))
    doc = dict(
        checked=now.isoformat(timespec="seconds"),
        stage=_worst([market, portfolio["stage"]]),
        market=dict(stage=market, alert=sum(s["state"] == "경계" for s in signals),
                    caution=sum(s["state"] == "주의" for s in signals)),
        portfolio=portfolio,
        signals=signals,
        holdings=counts,
        hedge=hedge_doc,
        flow_history=flow_history,
        not_collected=list(NOT_COLLECTED),
    )
    if package is not None:
        intel.update_json(package, FILE, {}, lambda _: doc)
    return doc


def public(doc):
    """채팅·명령 출력용 요약. 포트폴리오 낙폭·헤지 규모·보유 비중과 고점 날짜, 수급 기록은 넣지 않는다."""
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
        "헤지 검토": public_hedge(doc.get("hedge")),
        "미수집": doc.get("not_collected", []),
    }
