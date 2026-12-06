"""Daily Macro & Micro Portfolio Crash-Risk Correlation Scanner.

Combines public macro shock series (SOXX, VIX, US10Y, USD/KRW, BTC, KOSPI/SPY)
with in-memory local portfolio factor/custody/concentration exposures so the
dashboard surfaces the top correlated crash drivers without leaking balances.
"""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import csv
import json
import math
import re
from urllib.error import HTTPError
from urllib.parse import quote
from zoneinfo import ZoneInfo

from agents import intelligence as intel, market_anomalies, market_prices
from agents.equities.daily_bars import BSTOCKS
from agents.portfolio import normalize, portfolio_accounts
from . import contrarian, discovery, instruments, live_valuation, local_sources, market_review, price_history, store

FILE = "crash_risk_radar.json"
MACRO_SERIES_FILE = "macro_benchmark_series.json"
BTC_HISTORY = "https://chartexchange.com/symbol/crypto-btcusd/historical/"

MACRO_BENCHMARKS = (
    ("SOXX", "미국 반도체 ETF (SOXX)", -0.20, "AI·반도체 Capex 피크아웃 충격"),
    ("^VIX", "공포지수 (VIX)", +0.40, "변동성 급등 · 강제 반대매매 캐스케이드"),
    ("^TNX", "미 10년물 국채금리", +0.12, "장기금리 상승 · 멀티플 압축"),
    ("KRW=X", "원/달러 환율", +0.05, "원/달러 급등 · 외국인 현물 이탈"),
    ("BTC-USD", "비트코인 (BTC)", -0.25, "암호화폐 · 해외거래소 유동성 쇼크"),
    ("069500.KS", "KODEX 200 (KRX)", -0.15, "코스피 신용 반대매매·동반 급락"),
)

# 포트폴리오 한도 (CLAUDE.md 2절, 2026-12-05 사용자 인터뷰). 바꾸면 CLAUDE.md 표와 README를 같이 고친다.
CASH_FLOOR_PCT = 5                       # 현금 하한 (사용자 결정)
AI_CAUTION_PCT, AI_CAP_PCT = 40, 45      # AI·반도체·전력 룩스루 편중 주의선·한도
TOP1_CAUTION_PCT, TOP1_LIMIT_PCT = 20, 25
TOP3_CAUTION_PCT, TOP3_LIMIT_PCT = 45, 50
TIER3_CAP_PCT = 15                       # 해외거래소·RWA 수탁 한도
AI_TOKENS = frozenset({
    "NVDA", "NVDAX", "NVDAB", "AVGO", "AVGOX", "AVGOB", "MU", "MUX", "MUB", "TSM", "TSMX", "TSMB",
    "ASML", "SMH", "SOXX", "091160", "091230", "005930", "005935", "000660",
    "267260", "010120", "034020", "058470", "240810", "ONTO", "CEG",
    "삼성전자", "삼성전자우", "SK하이닉스", "HD현대일렉트릭", "리노공업", "원익IPS",
})


def _default_get(url):
    return intel.feeds.fetch({"kind": "quotes", "url": url})


def _benchmark_day(sym, now, completed_days=None):
    if sym in ("BTC-USD", "KRW=X"):
        day = now.astimezone(timezone.utc).date() - timedelta(days=1)
        if sym == "KRW=X":
            while day.weekday() >= 5:
                day -= timedelta(days=1)
        return day
    market = "KR" if sym == "069500.KS" else "US"
    if completed_days:
        return date.fromisoformat(completed_days[market])
    return date.fromisoformat(discovery.price_window(market, now)[0])


def _yahoo_closes(sym, url, cutoff, now, get_bytes):
    doc = json.loads(get_bytes(url))
    result = doc["chart"]["result"][0]
    meta = result["meta"]
    if meta.get("symbol") != sym or meta.get("dataGranularity") != "1d":
        return []
    zone = ZoneInfo(meta["exchangeTimezoneName"])
    today = now.astimezone(zone).date()
    session_end = meta.get("currentTradingPeriod", {}).get("regular", {}).get("end")
    ended = (isinstance(session_end, (int, float)) and datetime.fromtimestamp(session_end, zone).date() == today
             and now.timestamp() >= session_end + 1200)
    points = {}
    closes = result["indicators"]["quote"][0]["close"]
    if len(result["timestamp"]) != len(closes):
        raise ValueError("매크로 일봉 시각·종가 개수 불일치")
    for stamp, value in zip(result["timestamp"], closes):
        day = datetime.fromtimestamp(stamp, zone).date()
        if day <= cutoff and (day < today or (day == today and ended)) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
            points[day.isoformat()] = value
    return sorted(points.items())


def _btc_closes(raw, cutoff):
    html = raw.decode("utf-8")
    table = market_anomalies.Table()
    table.feed(html)
    if "btcusd historical prices" not in re.sub(r"<[^>]+>", " ", html).lower():
        raise ValueError("BTC/USD 원문 표제 미확인")
    header = next((i for i, row in enumerate(table.rows)
                   if len(row) >= 5 and re.sub(r"\s", "", row[0]).lower() == "date(utc)"
                   and [v.lower() for v in row[1:5]] == ["open", "high", "low", "close"]), None)
    if header is None:
        raise ValueError("BTC/USD UTC 일봉 열 미확인")
    points = {}
    for row in table.rows[header + 1:]:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", row[0]):
            break
        day = date.fromisoformat(row[0])
        if day <= cutoff:
            o, h, l, c = (float(col.replace(",", "")) for col in row[1:5])
            if not all(math.isfinite(v) and v > 0 for v in (o, h, l, c)) or not l <= min(o, c) <= max(o, c) <= h:
                raise ValueError("BTC/USD 봉 범위 오류")
            if row[0] in points:
                raise ValueError("BTC/USD 관측일 중복")
            points[row[0]] = c
    days = sorted(points)
    if days and (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days + 1 != len(days):
        raise ValueError("BTC/USD UTC 일봉 누락")
    return sorted(points.items())


def _corr(series_a, series_b):
    da = dict(series_a)
    db = dict(series_b)
    common = sorted(set(da) & set(db))
    if len(common) < 25:
        return None
    ra = [math.log(da[common[i]] / da[common[i - 1]]) for i in range(1, len(common))]
    rb = [math.log(db[common[i]] / db[common[i - 1]]) for i in range(1, len(common))]
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((a - ma) * (b - mb) for a, b in zip(ra, rb))
    va = sum((a - ma) ** 2 for a in ra)
    vb = sum((b - mb) ** 2 for b in rb)
    if va <= 0 or vb <= 0:
        return None
    return round(max(-1.0, min(1.0, cov / math.sqrt(va * vb))), 3)


def _observed(stamp, now):
    try:
        observed = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        return None
    return observed if observed.tzinfo and observed <= now else None


def _cash_current(stamp, currency, now, windows=None):
    market = "US" if currency == "USD" else "KR"
    zone = ZoneInfo("America/New_York") if market == "US" else intel.KST
    closed, active = windows[market] if windows else discovery.price_window(market, now)
    day = active or closed
    opening, closing = discovery._session_hours(market, day)
    cutoff = datetime.combine(date.fromisoformat(day), opening if active else closing, zone)
    when = _observed(stamp, now)
    return bool(when and when >= cutoff)


def _cash_evidence(accounts, package, now, windows, db, snapshots, supplemental, targets=None):
    """Reconcile explicit cash by account/currency while preserving quantity statement dates."""
    workbook = None
    prepared = []
    coverage = dict(accounts=len(accounts), expected=0, missing=0, stale=0, missing_accounts=0)
    cash_times = []
    for account in accounts:
        who = (account.get("provider"), account.get("account"))
        when = account.get("as_of")
        ledger_time = _observed(when, now)
        marks = list(account.get("marks", ()))
        required = {"USD" if m.get("currency") == "USDT" else m.get("currency") for m in marks}
        present = {m["currency"] for m in marks if store.fiat_cash(m.get("symbol", ""), m.get("currency"))}
        recorded = set(present)
        additions = {k[2]: row for k, row in supplemental.items() if k[:2] == who}
        if not required or required - present or additions:
            if account.get("source") == "snapshot" and who in snapshots:
                sid, stamp = snapshots[who]
                if stamp == when:
                    recorded.update(store.zero_cash_currencies(db, sid))
            elif account.get("source") == "workbook" and package:
                if workbook is None:
                    try:
                        workbook = local_sources.workbook_accounts(package / "accounts_stocks.xlsx")
                    except FileNotFoundError:
                        workbook = (None, {})
                stamp, books = workbook
                if stamp == when and who in books:
                    recorded.update(ccy for sym, ccy, *_ in books[who]["rows"] if store.fiat_cash(sym, ccy))
        times = {ccy: when for ccy in recorded}
        for ccy, (observed, amount) in additions.items():
            if ccy in recorded and ledger_time and observed <= ledger_time:
                if observed == ledger_time:
                    values = [_number(m.get("value")) for m in marks
                              if m.get("currency") == ccy and store.fiat_cash(m.get("symbol", ""), ccy)]
                    if any(v is None for v in values) or amount != sum(values, Decimal(0)):
                        raise ValueError("같은 기준시각의 원장과 예수금 입력이 일치하지 않습니다.")
                continue
            marks = [m for m in marks if not (m.get("currency") == ccy and store.fiat_cash(m.get("symbol", ""), ccy))]
            times[ccy] = observed.isoformat()
            marks.append(dict(symbol=ccy, currency=ccy, qty=str(amount), value=str(amount), cash_as_of=times[ccy]))
        required.update(times)
        if targets is not None and all(who):
            for ccy in (required or {"KRW", "USD"}) & {"KRW", "USD"}:
                stamp = times.get(ccy)
                status = "미기재" if stamp is None else (
                    "확인" if _cash_current(stamp, ccy, now, windows) else "기준시각 경과")
                values = [_number(m.get("value")) for m in marks
                          if m.get("currency") == ccy and store.fiat_cash(m.get("symbol", ""), ccy)]
                amount = sum(values, Decimal(0)) if stamp and None not in values else None
                targets[(*who, ccy)] = (status, _observed(stamp, now), amount)
        absent = required - times.keys()
        coverage["expected"] += len(required)
        coverage["missing"] += len(absent)
        coverage["missing_accounts"] += bool(absent or not required)
        coverage["stale"] += sum(not _cash_current(t, ccy, now, windows) for ccy, t in times.items())
        cash_times.extend(t for t in times.values() if _observed(t, now))
        prepared.append(dict(account, marks=marks))
    return prepared, coverage, sorted(_observed(t, now).astimezone(intel.KST).isoformat(timespec="seconds") for t in cash_times)


def _cash_coverage(accounts, package, now, windows=None, *, db=None, snapshots=None):
    _, coverage, _ = _cash_evidence(accounts, package, now, windows, db, snapshots or {}, {})
    return not (coverage["missing_accounts"] or coverage["stale"])


def _number(raw):
    try:
        val = Decimal(str(raw))
    except InvalidOperation:
        return None
    return val if val.is_finite() else None


def _conversion(row, cutoff, now):
    if not row:
        return None
    seen = _observed(row.get("seen"), now)
    when = _observed(row.get("at"), now)
    value = _number(row.get("price"))
    if seen and when and cutoff <= when <= seen and value is not None and value > 0:
        return value
    return None


def _equity_trade(row, inst, market, now, completed, active):
    if not row:
        return None
    venue, symbol, native = inst
    feed = row.get("feed")
    kr_feed = feed in (*market_prices.KOREA, "etf") or (feed == symbol and symbol in market_prices.ETF_SAMPLE)
    if not (kr_feed if market == "KR" else feed == venue):
        return None
    at, seen = (_observed(row.get(key), now) for key in ("at", "seen"))
    if not at or not seen or at > seen:
        return None
    picked = discovery.candidate_price(row, (), market, now, completed_day=None if active else completed)
    if (picked and picked["price_source"].startswith("https://")
            and picked["price_session"] == ("intraday" if active else "close")):
        return Decimal(row["price"]), native, picked["price_as_of"], inst
    return None


def _verified_price(db, has_bars, provider, m, qb, windows, now):
    """Select the actual regular-session quote or a completed, dated, same-instrument bar."""
    inst = price_history.local_history_key(db if has_bars else None, provider, m)
    if not inst:
        return None, "시장·상품 식별 미확인 · 원장의 시장 및 종목코드를 확인하세요."
    venue, symbol, native_ccy = inst
    market = "KR" if venue == "KRX" else "US" if venue in market_prices.AMERICA else None
    raw = next((q for q in getattr(qb, "index", {}).get(normalize(symbol), ())
                if (q["venue"], q["symbol"], q["currency"]) == inst), None)
    if market:
        completed, active = windows[market]
        zone = intel.KST if market == "KR" else ZoneInfo("America/New_York")
        end = datetime.combine(date.fromisoformat(completed), discovery._session_hours(market, completed)[1], zone)
        trade = _equity_trade(raw, inst, market, now, completed, active)
        if trade:
            return trade, None
        if active:
            return None, f"{market} {active} 정규장 시세 미확인 · 해당 시장의 장중 체결 자료를 갱신하세요."
        if has_bars:
            row = db.execute("""SELECT closing,source_at,seen,feed FROM session_close WHERE
                    (venue,symbol,currency,day)=(?,?,?,?)""", (*inst, completed)).fetchone()
            if row:
                raw = dict(price=row["closing"], at=row["source_at"], seen=row["seen"],
                           session="CLOSE", feed=row["feed"], page=1)
                trade = _equity_trade(raw, inst, market, now, completed, False)
                if trade:
                    return trade, None
    elif venue in ("KRAKEN_X", "BINANCE_B", "binance", "upbit"):
        end = datetime.combine(now.astimezone(timezone.utc).date(), time.min, timezone.utc)
        completed = (end.date() - timedelta(days=1)).isoformat()
        if any(active for _, active in windows.values()) and raw:
            at = _observed(raw.get("at"), now)
            px = _number(raw.get("price"))
            seen = _observed(raw.get("seen"), now)
            if seen and at and end <= at <= seen and px and px > 0:
                return (px, native_ccy, raw["at"], inst), None
    else:
        return None, "거래소 미확인 · 원장의 시장 식별자를 확인하세요."
    # Same-day backfills must have been seen after this venue's close and by this review.
    if has_bars:
        rows = db.execute(f"""SELECT closing,source,seen FROM price_bar WHERE venue=? AND symbol=? AND currency=?
                AND day=? AND {price_history.VENUE_BARS} ORDER BY seen DESC""", (*inst, completed))
        for bar in rows:
            seen = _observed(bar["seen"], now)
            px = _number(bar["closing"])
            if seen and seen >= end and bar["source"].startswith("https://") and px and px > 0:
                return (px, native_ccy, completed, inst), None
    return None, f"{market or 'UTC'} {completed} 정규 종가·완료 일봉 미확인 · 해당 거래일 원천을 갱신하세요."


def cash_limits(directory, package, accounts=None, quote_book=None, now=None, *, completed_days=None):
    """Read-only current cash and factor limits; detailed totals stay in the local caller."""
    return _portfolio_check(directory, package, now or datetime.now(intel.KST), completed_days,
                            accounts=accounts, quote_book=quote_book)[0]


def record_cash_statement(directory, package, fields, now=None):
    now = now or datetime.now(intel.KST)
    key = tuple(fields.get("cash_key", "").split("|"))
    targets = cash_limits(directory, package, now=now)["cash_targets"]
    if key not in targets:
        raise ValueError("현재 계좌 원장에서 입력할 계좌와 통화를 선택하세요.")
    try:
        when = datetime.fromisoformat(fields.get("as_of", ""))
    except ValueError:
        raise ValueError("예수금을 확인한 날짜와 시각을 입력하세요.") from None
    if when.tzinfo is None:
        when = when.replace(tzinfo=intel.KST)
    value = store.number(fields.get("balance", ""))
    _, previous, amount = targets[key]
    if previous and (when < previous or (when == previous and amount != value)):
        raise ValueError("기존 예수금 기록 이후의 잔고 기준시각을 입력하세요.")
    local_sources.save_cash_observation(package, key, value, when, now)


def _market_windows(package, now, completed_days):
    saved_scan = intel.private_json(package, market_review.FILE, {}) if package and not completed_days else {}
    scanned_at = _observed(saved_scan.get("at"), now)
    windows = {}
    for market in ("KR", "US"):
        current = discovery.price_window(market, now)
        target = (completed_days or {}).get(market)
        if not target and not current[1] and scanned_at and discovery.price_window(market, scanned_at) == current:
            target = saved_scan.get("days", {}).get(market)
        windows[market] = discovery.price_window(market, now, target) if target else current
    return windows


def _portfolio_check(directory, package, now, completed_days, *, accounts=None, quote_book=None,
                     history=False, windows=None):
    windows = windows or _market_windows(package, now, completed_days)
    check = dict(checked=now.astimezone(intel.KST).isoformat(timespec="seconds"), cash_floor="미확인",
                 ai_cap="미확인", concentration="미확인", mode="확인 대기", reasons=[], total_krw=None, cash_krw=None,
                 currency_totals={}, account_totals={}, tier3_pct=None, price_dates={}, balance_dates=[],
                 fx_at=None, usdt_at=None, cash_dates=[], cash_coverage={}, cash_targets={}, cash_scenario=None,
                 market_days={m: w[0] for m, w in windows.items()})
    reasons = set()
    missing_cash = None
    if directory is None:
        check["reasons"] = ["계좌 원장 미확인 · 현재 보유 및 예수금 자료를 갱신하세요."]
        return check, None
    qb = quote_book if quote_book is not None else live_valuation.read(package)
    accounts = accounts if accounts is not None else portfolio_accounts(directory, package, quote_book=qb)
    if not accounts:
        reasons.add("계좌 원장 미확인 · 현재 보유 및 예수금 자료를 갱신하세요.")
    balance_times = []
    for account in accounts:
        when = _observed(account.get("as_of"), now)
        if not when or account.get("source") not in ("snapshot", "workbook"):
            reasons.add("원장 출처·기준시각 미확인 · 계좌 스냅샷 또는 원장 파일을 갱신하세요.")
        else:
            balance_times.append(when.astimezone(intel.KST).isoformat(timespec="seconds"))
    if balance_times:
        check["balance_dates"] = [min(balance_times), max(balance_times)]
    present = {(a.get("provider"), a.get("account")) for a in accounts}
    with store.database(directory) as db:
        profiles = store.profiles(db)
        snapshots = {(p, a): (sid, stamp) for p, a, _, sid, stamp in profiles if sid is not None}
        try:
            supplemental = local_sources.cash_observations(package, now)
            if any(key[:2] not in present for key in supplemental):
                raise ValueError("예수금 입력의 계좌 원장이 없습니다.")
            targets = {}
            accounts, coverage, cash_times = _cash_evidence(accounts, package, now, windows, db, snapshots,
                                                           supplemental, targets)
            check["cash_coverage"] = coverage
            check["cash_targets"] = targets
            if cash_times:
                check["cash_dates"] = [cash_times[0], cash_times[-1]]
            if coverage["missing_accounts"]:
                missing_cash = (f"현금 기재 미확인 · {coverage['missing_accounts']}개 계좌의 예수금 입력이 필요합니다"
                                f" (미기재 계좌·통화 {coverage['missing']}건). 실제 0도 입력하세요.")
                reasons.add(missing_cash)
            if coverage["stale"]:
                reasons.add("현금 기준시각 미확인 · 해당 정규장 개장 또는 마감 이후의 예수금 원장을 갱신하세요.")
        except (OSError, ValueError, csv.Error):
            reasons.add("예수금 보조 원장 미확인 · cash_balances.csv의 계좌·통화·금액·기준시각을 확인하세요.")
        if any(registered and (provider, alias) not in present
               for provider, alias, registered, _, _ in profiles):
            reasons.add("등록 계좌 잔액 미수신 · 누락된 계좌 원장을 갱신하세요.")
    active = any(w[1] for w in windows.values())
    # FX is an independently timestamped reference, not an exchange closing trade.
    kr_day = date.fromisoformat(windows["KR"][0])
    fx_cutoff = datetime.combine(kr_day, time(15, 30), intel.KST)
    if windows["KR"][1]:
        fx_cutoff = datetime.combine(date.fromisoformat(windows["KR"][1]), time.min, intel.KST)
    fx = getattr(qb, "fx", None)
    fx_dec = _conversion(fx, fx_cutoff, now)
    usdt = getattr(qb, "usdt_usd", None)
    usdt_dec = _conversion(usdt, fx_cutoff, now)
    currency_totals = {}
    account_totals = {}
    observed_prices = {}
    ai_tokens = AI_TOKENS
    total_krw = Decimal(0)
    cash_krw = ai_krw = kr_krw = us_krw = crypto_krw = tier3_krw = g2_krw = Decimal(0)
    unknown_ai = Decimal(0)
    by_sym_krw = {}
    held = set()
    weighted_bars = []

    with live_valuation.connection(package) as db:
        has_bars = bool(db and db.execute("SELECT 1 FROM sqlite_master WHERE name='price_bar'").fetchone())
        for acc in accounts:
            prov = acc.get("provider")
            if not prov or not acc.get("account"):
                reasons.add("계좌 출처 미확인 · 원장의 계좌 식별 정보를 확인하세요.")
                continue
            for m in acc.get("marks", ()):
                ccy = m.get("currency")
                if ccy not in ("USD", "KRW", "USDT"):
                    reasons.add("평가통화 미확인 · 지원 통화 및 원화 환산 원천을 확인하세요.")
                    continue
                sym = m.get("symbol", "").strip()
                if not sym:
                    reasons.add("상품 식별 미확인 · 원장에 기록된 자산 이름을 확인하세요.")
                    continue
                up = sym.upper()
                is_cash = store.fiat_cash(sym, ccy)
                inst = m.get("instrument")
                val = _number(m.get("value"))
                if is_cash:
                    if not _cash_current(m.get("cash_as_of") or acc.get("as_of"), ccy, now, windows):
                        reasons.add("현금 기준시각 미확인 · 해당 정규장 개장 또는 마감 이후의 예수금 원장을 갱신하세요.")
                else:
                    qty = _number(m.get("qty"))
                    if qty is None or qty < 0:
                        reasons.add("수량 미확인 · 원장에 기록된 자산 수량을 확인하세요.")
                    if prov == "binance" and up == "USDT" and ccy in ("USDT", "USD"):
                        # Cash-equivalent tokens are priced independently and never enter the fiat numerator.
                        inst = ("binance", "USDT", ccy)
                        unit = usdt_dec if ccy == "USD" else Decimal(1)
                        price_ref = (unit, ccy, usdt["at"], inst) if usdt_dec else None
                        if usdt_dec:
                            check["usdt_at"] = usdt["at"]
                        missing = None if usdt_dec else "USDT/USD 환율 미확인 · 기준시각 있는 스테이블코인 환율을 갱신하세요."
                    else:
                        price_ref, missing = _verified_price(db, has_bars, prov, m, qb, windows, now)
                    if missing:
                        reasons.add(missing)
                    if price_ref:
                        px, native, observed, inst = price_ref
                        market = "KR" if inst[0] == "KRX" else "US" if inst[0] in market_prices.AMERICA else "UTC"
                        observed_prices.setdefault(market, set()).add(observed)
                        val = qty * px if qty is not None and qty >= 0 else None
                        if native != ccy:
                            rate = fx_dec if (native, ccy) == ("USD", "KRW") else (
                                usdt_dec if (native, ccy) == ("USDT", "USD") else None)
                            if not rate:
                                reasons.add("가격 환산 환율 미확인 · 원통화와 평가통화의 기준시각 있는 환율을 갱신하세요.")
                            val = val * rate if val is not None and rate else None
                            if rate and native == "USDT":
                                check["usdt_at"] = usdt["at"]
                            if rate and native == "USD":
                                check["fx_at"] = fx["at"]
                    else:
                        val = None
                if ccy == "USDT" and usdt_dec is None:
                    reasons.add("USDT/USD 환율 미확인 · 기준시각 있는 스테이블코인 환율을 갱신하세요.")
                if ccy in ("USD", "USDT") and fx_dec is None:
                    reasons.add("원/달러 환율 미확인 · 평가 기준일의 환율과 관측시각을 갱신하세요.")
                    continue
                if ccy == "USDT" and usdt_dec is None:
                    continue
                if val is None or val < 0:
                    if is_cash:
                        reasons.add("현금 평가액 미확인 · 원장에 기재된 예수금을 확인하세요.")
                    continue
                if ccy in ("USD", "USDT"):
                    check["fx_at"] = fx["at"]
                if ccy == "USDT":
                    check["usdt_at"] = usdt["at"]
                for totals, key in ((currency_totals, ccy), (account_totals, (prov, acc["account"], ccy))):
                    amounts = totals.setdefault(key, {"total": Decimal(0), "cash": Decimal(0)})
                    amounts["total"] += val
                    if is_cash:
                        amounts["cash"] += val
                v_krw = val if ccy == "KRW" else val * fx_dec
                if ccy == "USDT":
                    v_krw *= usdt_dec
                total_krw += v_krw
                if is_cash:
                    cash_krw += v_krw
                else:
                    code = (inst[1] if inst else up).upper()
                    kind = instruments.lookup(code, sym)
                    key = instruments.holding_key(sym, code)
                    held.add(key)
                    # 분산 ETF·금·지수 레버리지·인버스는 단일 종목 집중에서 빼고,
                    # 단일종목 레버리지·인버스는 기초 종목 노출 × 배율로 센다.
                    if kind["kind"] == "stock":
                        by_sym_krw[key] = by_sym_krw.get(key, Decimal(0)) + v_krw
                    elif kind["kind"] == "leveraged" and not kind["index"]:
                        base = kind["underlying"]
                        by_sym_krw[base] = by_sym_krw.get(base, Decimal(0)) + v_krw * kind["multiplier"]
                    is_rwa = prov == "binance" and up in BSTOCKS
                    if prov in ("upbit", "binance") and not is_rwa:
                        crypto_krw += v_krw
                    elif ccy == "USD" or is_rwa:
                        us_krw += v_krw
                    else:
                        kr_krw += v_krw
                    if prov == "binance":
                        tier3_krw += v_krw
                    pid = intel.position_id(prov, acc["account"], sym, ccy)
                    tags = set(getattr(qb, "tags", {}).get(pid, ()))
                    levered = kind["kind"] == "leveraged"
                    if levered and (kind["underlying"] in instruments.AI_INDEXES or kind["underlying"] in ai_tokens):
                        ai_krw += v_krw * kind["multiplier"]      # 인버스면 AI 노출을 줄인다
                    elif levered or kind["kind"] == "gold":
                        pass                                       # 지수 레버리지·인버스와 금은 AI 팩터 밖
                    elif "factor:ai_semi" in tags and "factor:non_ai_semi" in tags:
                        unknown_ai += v_krw
                    elif "factor:ai_semi" in tags or code in ai_tokens or up in ai_tokens or "반도체" in up:
                        ai_krw += v_krw
                    elif "factor:non_ai_semi" not in tags and up not in ("USDT", "USDC"):
                        unknown_ai += v_krw
                    if contrarian.GOVERNANCE_AUDIT.get(code, ("G1",))[0] == "G2":
                        g2_krw += v_krw
                    if history and has_bars and inst:
                        rows, _ = price_history.series(db, inst)
                        if len(rows) >= 30:
                            weighted_bars.append((float(v_krw), [(r["day"], float(r["closing"])) for r in rows[-120:]]))
    check["price_dates"] = {market: [min(points), max(points)] for market, points in observed_prices.items()}
    if not reasons and total_krw <= 0:
        reasons.add("평가 분모 미확인 · 양의 자산 평가액이 있는지 확인하세요.")
    if reasons:
        if reasons == {missing_cash} and total_krw > 0:
            # Solve (known_cash + x) / (known_total + x) >= floor for unreported fiat.
            floor = Decimal(CASH_FLOOR_PCT) / 100
            gap = max(Decimal(0), (floor * total_krw - cash_krw) / (1 - floor))
            check["cash_scenario"] = dict(invested_krw=total_krw - cash_krw,
                                          needed_krw=gap.to_integral_value(rounding=ROUND_CEILING))
        check["reasons"] = sorted(reasons)
        return check, None

    pct = lambda x: round(float(x / total_krw * 100), 1)
    top_vals = sorted((v for v in by_sym_krw.values() if v > 0), reverse=True)
    top1 = pct(top_vals[0]) if top_vals else 0.0
    top3 = pct(sum(top_vals[:3])) if top_vals else 0.0

    # Aggregate portfolio synthetic daily return index (when price bars exist)
    port_series = []
    if weighted_bars:
        all_days = sorted(set.intersection(*(set(dict(s).keys()) for _, s in weighted_bars)))[-90:]
        if len(all_days) >= 25:
            tot_w = sum(w for w, _ in weighted_bars) or 1.0
            maps = [(w / tot_w, dict(s)) for w, s in weighted_bars]
            level = 100.0
            port_series.append((all_days[0], level))
            for i in range(1, len(all_days)):
                d0, d1 = all_days[i - 1], all_days[i]
                ret = sum(w * (mp[d1] / mp[d0] - 1.0) for w, mp in maps if mp[d0] > 0)
                level *= (1.0 + ret)
                port_series.append((d1, level))

    known_ai, possible_ai = ai_krw * 100, (ai_krw + unknown_ai) * 100
    top1_x100 = top_vals[0] * 100 if top_vals else Decimal(0)
    top3_x100 = sum(top_vals[:3]) * 100 if top_vals else Decimal(0)
    exposure = dict(
        cash_pct=pct(cash_krw),
        cash_floor=("충족" if cash_krw * 100 >= total_krw * CASH_FLOOR_PCT else "미달"),
        # 미분류 자산이 한도를 넘길 수 있으면 미확인, 주의선만 넘길 수 있으면 보수적으로 주의.
        ai_cap=("초과" if known_ai > total_krw * AI_CAP_PCT else
                "미확인" if possible_ai > total_krw * AI_CAP_PCT else
                "주의" if possible_ai > total_krw * AI_CAUTION_PCT else "충족"),
        concentration=("초과" if top1_x100 > total_krw * TOP1_LIMIT_PCT or top3_x100 > total_krw * TOP3_LIMIT_PCT else
                       "주의" if top1_x100 > total_krw * TOP1_CAUTION_PCT or top3_x100 > total_krw * TOP3_CAUTION_PCT
                       else "충족"),
        unclassified_pct=pct(unknown_ai),
        ai_semi_pct=pct(ai_krw),
        kr_eq_pct=pct(kr_krw),
        us_rwa_pct=pct(us_krw),
        crypto_pct=pct(crypto_krw),
        tier3_pct=min(100.0, pct(tier3_krw)),
        top1_pct=top1,
        top3_pct=top3,
        g2_pct=pct(g2_krw),
        count=len(held),
        series=port_series,
    )
    check.update(mode="장중 추정" if active else "마감 확정", cash_floor=exposure["cash_floor"],
                 ai_cap=exposure["ai_cap"], concentration=exposure["concentration"], total_krw=total_krw, cash_krw=cash_krw,
                 tier3_pct=exposure["tier3_pct"], currency_totals=currency_totals, account_totals=account_totals)
    if any(m.get("cash_as_of") for a in accounts for m in a.get("marks", ())) and any(
        not _cash_current(a.get("as_of"), m.get("currency"), now, windows) for a in accounts for m in a.get("marks", ())
        if not store.fiat_cash(m.get("symbol", ""), m.get("currency"))
    ):
        check["mode"] = "기존 보유수량 기준 추정"
    if check["ai_cap"] == "미확인":
        check["reasons"].append("AI·반도체 분류 미확인 · 미분류 상품의 팩터 근거를 확인하세요.")
    return check, exposure


def _save_macro_series(package, received):
    if package is None or not received:
        return

    def merge(old):
        for record in received:
            key = record["source"]
            prior = old.get(key)
            if not prior or (record["points"][-1][0], record["checked"]) >= (prior["points"][-1][0], prior["checked"]):
                old[key] = record
        return old

    intel.update_json(package, MACRO_SERIES_FILE, {}, merge)


def refresh_macro(package, *, fetcher=None, now=None, completed_days=None, force=False):
    """Return verified public closes for each target session, independently of private valuation."""
    stamp_dt = now or datetime.now(intel.KST)
    get_bytes = fetcher or _default_get
    cache = intel.private_json(package, MACRO_SERIES_FILE, {})
    previous = {r["symbol"]: r for r in read(package).get("macro_stats", []) if r.get("as_of")}
    received = []
    series = {}
    stats = []
    for sym, title, shock, desc in MACRO_BENCHMARKS:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym, safe='')}?range=1y&interval=1d"
        cutoff = _benchmark_day(sym, stamp_dt, completed_days)
        target = cutoff.isoformat()
        stored = []
        for record in cache.values():
            if record["symbol"] != sym or not _observed(record["checked"], stamp_dt):
                continue
            points = [point for point in record["points"] if point[0] <= target]
            if len(points) >= 60:
                stored.append(dict(record, points=points))
        best = max(stored, key=lambda r: (r["points"][-1][0], r["checked"]), default=None)
        fresh = False
        fetch_status = "기준일 저장본 재사용"
        attempts = {}
        if force or not best or best["points"][-1][0] != target:
            endpoints = (url, BTC_HISTORY) if sym == "BTC-USD" else (url,)
            for endpoint in endpoints:
                try:
                    pts = (_btc_closes(get_bytes(endpoint), cutoff) if endpoint == BTC_HISTORY
                           else _yahoo_closes(sym, endpoint, cutoff, stamp_dt, get_bytes))
                    if len(pts) < 60:
                        raise ValueError("완료 일봉 60개 미만")
                    receipt = dict(symbol=sym, source=endpoint, points=pts,
                                   checked=(now or datetime.now(intel.KST)).isoformat(timespec="seconds"))
                    received.append(receipt)
                    if not best or pts[-1][0] >= best["points"][-1][0]:
                        best, fresh = receipt, True
                    fetch_status = "수신" if pts[-1][0] == target else "관측일 지연"
                except HTTPError as exc:
                    fetch_status = f"HTTP {exc.code}"
                except OSError:
                    fetch_status = "연결 실패"
                except (ValueError, KeyError, TypeError, IndexError, OverflowError, AttributeError):
                    fetch_status = "원천 형식·일봉 수 미확인"
                attempts[endpoint] = fetch_status
                if fetch_status == "수신":
                    break

        row = dict(symbol=sym, title=title, shock=shock, desc=desc, source=url, target_day=target,
                   cur=None, pct60=None, rv21=None, as_of=None, checked=None, state="미관측",
                   current_series=False, fetch_status=fetch_status, attempts=attempts)
        if best:
            pts = best["points"]
            cl = [c for _, c in pts]
            cur = cl[-1]
            rets = [cl[i] / cl[i - 1] - 1 for i in range(-21, 0)]
            current = pts[-1][0] == target
            row.update(cur=round(cur, 2), pct60=round((cur / (sum(cl[-60:]) / 60) - 1) * 100, 1),
                       rv21=round(math.sqrt(sum(r * r for r in rets) / 21 * 252) * 100, 1),
                       as_of=pts[-1][0], checked=best["checked"], source=best["source"], current_series=current,
                       state=("완료 일봉" if current else "관측일 지연") if fresh else "이전 관측")
            if current:
                series[sym] = pts
        prior = previous.get(sym)
        if prior and (row["as_of"] or "") < prior["as_of"] <= target and _observed(prior.get("checked"), stamp_dt):
            row.update({k: prior[k] for k in ("cur", "pct60", "rv21", "as_of", "checked", "source")})
            row["state"] = "이전 관측"
        stats.append(row)
    _save_macro_series(package, received)
    return stats, series


def market_triggers(rows, us_day):
    """Use dated public benchmark closes even when account cash coverage is incomplete."""
    rules = {"^TNX": ("미 10년물 금리", "4.85%↑ 주의 · 5.00%↑ 경보", 4.85, 5.0, ".2f", "%"),
             "^VIX": ("공포지수 (VIX)", "25↑ 주의 · 30↑ 경보", 25, 30, ".1f", "")}
    found = {row["symbol"]: row for row in rows if row.get("current_series")
             and row.get("as_of") == us_day and row.get("target_day") == us_day and row.get("cur") is not None}
    result = []
    for symbol, (name, rule, warn, alert, precision, unit) in rules.items():
        if symbol in found:
            value = found[symbol]["cur"]
            state = "red" if value >= alert else "amber" if value >= warn else "green"
            result.append(dict(name=name, rule=rule, val=format(value, precision) + unit, state=state))
    return result


def refresh(package, directory=None, *, fetcher=None, now=None, completed_days=None, macro_snapshot=None):
    """Fetch public macro shock benchmarks and rank correlated macro/micro crash risks."""
    stamp_dt = now or datetime.now(intel.KST)
    stamp = stamp_dt.astimezone(intel.KST).isoformat(timespec="seconds")
    windows = _market_windows(package, stamp_dt, completed_days)
    days = {market: window[0] for market, window in windows.items()}
    macro_stats, macro_series = (macro_snapshot if macro_snapshot is not None else
                                 refresh_macro(package, fetcher=fetcher, now=now, completed_days=days))
    limits, exp = _portfolio_check(directory, package, stamp_dt, completed_days, history=True, windows=windows)
    port_series = exp.pop("series", []) if exp else []
    overnight = market_review.overnight_watch(package, stamp_dt, completed_day=days["US"])
    check = {k: limits[k] for k in ("checked", "cash_floor", "ai_cap", "concentration", "mode", "reasons", "market_days", "price_dates", "balance_dates", "cash_dates", "cash_coverage", "fx_at", "usdt_at")}
    check.update(us_day=overnight["day"], us_alert=overnight["state"])

    # A missing overlap or a constant series has no observable Pearson correlation.
    hm_syms = [m["symbol"] for m in macro_stats]
    matrix = [[_corr(macro_series.get(a, ()), macro_series.get(b, ())) for b in hm_syms] for a in hm_syms]

    doc = dict(updated=stamp, exposures=exp, macro_stats=macro_stats, limits=check, risks=[],
               heatmap=dict(labels=hm_syms, matrix=matrix, observed_only=True))
    if not exp or len(macro_series) != len(MACRO_BENCHMARKS):
        return _save(package, doc)

    # Portfolio correlation to each macro driver (live price series if aligned, else structural factor-beta ρ)
    ai_w = exp["ai_semi_pct"]
    kr_w = exp["kr_eq_pct"]
    us_w = exp["us_rwa_pct"]
    cry_w = exp["crypto_pct"]
    cash_w = exp["cash_pct"]
    eq_w = max(0.0, 100.0 - cash_w)

    observed_correlations = set()

    def _est_port_corr(sym, analytical_rho):
        if port_series and sym in macro_series:
            c = _corr(port_series, macro_series[sym])
            if c is not None:
                observed_correlations.add(sym)
                return c
        return round(analytical_rho, 2)

    soxx_rho = _est_port_corr("SOXX", min(0.95, 0.25 + 0.011 * ai_w + 0.002 * us_w))
    vix_rho = _est_port_corr("^VIX", -min(0.92, 0.20 + 0.008 * eq_w))
    tnx_rho = _est_port_corr("^TNX", -min(0.85, 0.15 + 0.006 * ai_w + 0.004 * us_w))
    fx_rho = _est_port_corr("KRW=X", -min(0.80, 0.10 + 0.007 * kr_w - 0.002 * us_w))
    kr_rho = _est_port_corr("069500.KS", min(0.95, 0.20 + 0.0085 * kr_w))
    btc_rho = _est_port_corr("BTC-USD", min(0.90, 0.10 + 0.014 * cry_w + 0.006 * exp["tier3_pct"]))

    # Construct Macro + Micro Ranked Crash Risks
    metrics = {row["symbol"]: row for row in macro_stats}
    tnx_cur = metrics["^TNX"]["cur"]
    vix_cur = metrics["^VIX"]["cur"]
    soxx_ma = metrics["SOXX"]["pct60"]
    fx_cur = metrics["KRW=X"]["cur"]

    risks = [
        dict(
            id="MACRO-AI-SOXX", kind="매크로", title="AI·반도체 Capex 피크아웃 (SOXX 급락)",
            corr=soxx_rho, exposure_pct=ai_w,
            stress_loss_pct=round(-(0.20 * max(15.0, ai_w * 0.95 + us_w * 0.25) * (0.7 + abs(soxx_rho) * 0.5)), 1),
            trigger=f"SOXX 60일선 {soxx_ma:+.1f}% · 확인한 AI·반도체 노출 {ai_w:.1f}% 이상",
            status={"초과": "발동 경보", "미확인": "미확인", "주의": "주의", "충족": "관찰"}[exp["ai_cap"]],
            action=(f"{AI_CAP_PCT}% 초과 시 반도체·나스닥100 1배 인버스 헤지 검토안 · {AI_CAUTION_PCT}% 넘으면 "
                    "AI 신규 편입은 한도까지 남은 폭 안에서만, 신규는 SOXX 상관 낮은 비AI 자산 우선"),
        ),
        dict(
            id="MACRO-VIX-LIQ", kind="매크로", title="VIX 30↑ 변동성 폭증 · 신용 반대매매",
            corr=vix_rho, exposure_pct=round(eq_w, 1),
            stress_loss_pct=round(-(0.18 * eq_w * (0.75 + abs(vix_rho) * 0.4)), 1),
            trigger=f"VIX {vix_cur:.1f}",
            status=("발동 경보" if vix_cur >= 30.0 else "주의" if vix_cur >= 25.0 else "관찰"),
            action=("VIX 25↑ 주의·30↑ 경계: 지수 1배 인버스 헤지 검토안(변동성 끌림 비용 병기) · "
                    "신규 편입은 매수 기준 3개를 모두 넘고 1R 안일 때만"),
        ),
        dict(
            id="MACRO-TNX-5PCT", kind="매크로", title="미 10년물 국채금리 5.0%↑ 재돌파",
            corr=tnx_rho, exposure_pct=round(ai_w + us_w * 0.5, 1),
            stress_loss_pct=round(-(0.14 * (ai_w * 0.8 + us_w * 0.4) * (0.65 + abs(tnx_rho) * 0.4)), 1),
            trigger=f"US 10Y {tnx_cur:.2f}% (경계선 5.00%)",
            status=("발동 경보" if tnx_cur >= 4.90 else "관찰"),
            action="5.0% 돌파 시 고PER 보유분 기대값 재평가(할인율 상향) · 나스닥100 1배 인버스 헤지 검토안",
        ),
        dict(
            id="MACRO-KR-FX", kind="매크로", title="원/달러 1,400원↑ · 외국인 현물 이탈",
            corr=fx_rho, exposure_pct=kr_w,
            stress_loss_pct=round(-(0.15 * kr_w * (0.65 + abs(kr_rho) * 0.4)), 1),
            trigger=f"USD/KRW {fx_cur:,.1f}원 · KODEX200 60일선 하회",
            status=("주의" if kr_w >= 50.0 else "관찰"),
            action="장 초반 09:00~09:30 투매 금지 · 외국인 3일 순매수 확인 전 신규 편입 보류 · 코스피200 1배 인버스 헤지 검토",
        ),
        dict(
            id="MICRO-CASH-ZERO", kind="마이크로", title="현금(D+0) 버퍼 고갈 · 하락장 탄약 부재",
            corr=-0.92 if exp["cash_floor"] == "미달" else -0.45,
            exposure_pct=round(max(0.0, CASH_FLOOR_PCT - cash_w), 1),
            stress_loss_pct=round(-max(3.0, (CASH_FLOOR_PCT - cash_w) * 0.45), 1),
            trigger=f"실현금 {cash_w:.1f}% vs 하한 {CASH_FLOOR_PCT:.1f}% (부족 {max(0.0, CASH_FLOOR_PCT - cash_w):.1f}%p)",
            status=("발동 경보" if exp["cash_floor"] == "미달" else "안전"),
            action=(f"{CASH_FLOOR_PCT}% 미만이면 신규 입금이나 기대값 재평가 교체분으로 채우는 안 검토 "
                    "(자동 매도 없음) · 대기 현금은 RP(3.25%)·SGOV(4.5%)"),
        ),
        dict(
            id="MICRO-CONCENTRATION", kind="마이크로", title="상위 1~3종목 과집중 · 위기 시 ρ→1 동반하락",
            corr=round(min(0.95, 0.35 + exp["top3_pct"] * 0.008), 2), exposure_pct=exp["top3_pct"],
            stress_loss_pct=round(-(exp["top3_pct"] * 0.25), 1),
            trigger=f"상위 1종목 {exp['top1_pct']:.1f}% · 상위 3종목 {exp['top3_pct']:.1f}%",
            status={"초과": "발동 경보", "주의": "주의", "충족": "안전"}[exp["concentration"]],
            action=(f"단일 {TOP1_LIMIT_PCT}%·상위 3종목 {TOP3_LIMIT_PCT}% 한도(주의 {TOP1_CAUTION_PCT}%·"
                    f"{TOP3_CAUTION_PCT}%) · 초과분은 기대값 재평가로 교체 후보 검토 · 비AI 역상관 자산으로 분산"),
        ),
        dict(
            id="MICRO-TIER3-RWA", kind="마이크로", title="해외거래소(Tier 3)·RWA 괴리/페그 이탈",
            corr=btc_rho, exposure_pct=exp["tier3_pct"],
            stress_loss_pct=round(-(exp["tier3_pct"] * 0.30), 1),
            trigger=f"Tier 3 해외·RWA 비중 {exp['tier3_pct']:.1f}% vs 한도 ≤{TIER3_CAP_PCT:.1f}%",
            status=("발동 경보" if exp["tier3_pct"] > TIER3_CAP_PCT else "안전"),
            action=f"{TIER3_CAP_PCT}% 초과 시 RWA 추가 매수 차단 → 제도권 증권사 본주로 이관 · 본장 전 +1.5%↑ 매수금지",
        ),
        dict(
            id="MICRO-FUND-GOV", kind="마이크로", title="실적 감속(Piotroski≤2)·버블칼날·G2 거버넌스",
            corr=0.68 if exp["g2_pct"] > 0 else 0.35, exposure_pct=exp["g2_pct"],
            stress_loss_pct=round(-(max(3.0, exp["g2_pct"] * 0.30)), 1),
            trigger=f"G2 고위험 노출 {exp['g2_pct']:.1f}% (오너사익·중대재해·종전 피크아웃)",
            status=("발동 경보" if exp["g2_pct"] > 25.0 else ("주의" if exp["g2_pct"] > 0 else "안전")),
            action="3M 숫자 점검·6M Time-Stop 및 COT-ERR-04 버블/칼날 차단(현대모비스·풍산형 배제)",
        ),
    ]

    correlation_sources = {"MACRO-AI-SOXX": "SOXX", "MACRO-VIX-LIQ": "^VIX", "MACRO-TNX-5PCT": "^TNX",
                           "MACRO-KR-FX": "KRW=X", "MICRO-TIER3-RWA": "BTC-USD"}
    for r in risks:
        r["corr_basis"] = ("확보 일봉 합성" if correlation_sources.get(r["id"]) in observed_correlations
                           else "모형 추정")
        r["score"] = round(min(100.0, abs(r["corr"]) * 40.0 + abs(r["stress_loss_pct"]) * 2.4 + (15.0 if r["status"] == "발동 경보" else 0.0)), 1)
    risks.sort(key=lambda r: (-r["score"], r["stress_loss_pct"]))

    # Composite Portfolio Crash Score (0..100)
    top3_avg = sum(r["score"] for r in risks[:3]) / 3.0
    alert_cnt = sum(1 for r in risks if r["status"] == "발동 경보")
    composite_score = round(min(98.0, top3_avg * 0.85 + alert_cnt * 4.0), 1)
    worst_combo_dd = round(max(-45.0, sum(r["stress_loss_pct"] for r in risks[:3]) * 0.55), 1)

    triggers = market_triggers(macro_stats, days["US"]) + [
        dict(name="AI·반도체 편중", val=exp["ai_cap"], rule=f"IPS 한도 ≤{AI_CAP_PCT}% · 주의 {AI_CAUTION_PCT}%",
             state={"초과": "red", "미확인": "amber", "주의": "amber", "충족": "green"}[exp["ai_cap"]]),
        dict(name="종목 집중", val=exp["concentration"],
             rule=f"단일 ≤{TOP1_LIMIT_PCT}% · 상위 3종목 ≤{TOP3_LIMIT_PCT}%",
             state={"초과": "red", "주의": "amber", "충족": "green"}[exp["concentration"]]),
        dict(name="실현금 버퍼", val=exp["cash_floor"], rule=f"현금 하한 {CASH_FLOOR_PCT}%",
             state={"미달": "red", "미확인": "amber", "충족": "green"}[exp["cash_floor"]]),
    ]

    doc.update(
        composite_score=composite_score,
        worst_combo_dd=worst_combo_dd,
        alert_count=alert_cnt,
        exposures=exp,
        triggers=triggers,
        macro_stats=macro_stats,
        heatmap=dict(labels=hm_syms, matrix=matrix, observed_only=True),
        risks=risks,
    )
    return _save(package, doc)


def _save(package, doc):
    # Merge under the existing private JSON lock: a delayed scan cannot replace a newer check.
    def merge(old):
        def history_key(row):
            return row["checked"][:10], row.get("mode", "")
        checks = {history_key(row): row for row in old.get("limit_history", ())}
        key = history_key(doc["limits"])
        if key not in checks or checks[key]["checked"] <= doc["updated"]:
            checks[key] = doc["limits"]
        latest, earlier = (old, doc) if old.get("updated", "") > doc["updated"] else (doc, old)
        previous = {r["symbol"]: r for r in earlier.get("macro_stats", []) if r.get("as_of")}
        rows = []
        for row in latest["macro_stats"]:
            prior = previous.get(row["symbol"])
            if prior and prior["as_of"] <= row.get("target_day", prior["as_of"]) and (
                prior["as_of"], prior.get("checked") or ""
            ) > (row.get("as_of") or "", row.get("checked") or ""):
                # A concurrent summary preserves its real receipt; only this run's verified
                # point series is eligible for the correlation matrix.
                keep = {k: prior[k] for k in ("as_of", "checked", "cur", "pct60", "rv21", "source")}
                row = dict(row, **keep, state="이전 관측")
            rows.append(row)
        return dict(latest, macro_stats=rows, limit_history=sorted(checks.values(), key=lambda row: row["checked"]))

    if package is None:
        return merge({})
    intel.update_json(package, FILE, {}, merge)
    return read(package)


def read(package):
    if package is None:
        return {}
    return intel.private_json(package, FILE, {})
