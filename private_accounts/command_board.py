"""종합 상황판. 보유 종목만, 계좌가 달라도 종목별로 합쳐서, 장중 판단에 필요한 것만 보여 준다.

위에서부터 한눈 요약(평가 합계·오늘 변동·시세 신선도), 지금 볼 것(최대 3건), 보유 종목 보드, 배경 세 칸이다.
계산은 이미 읽은 계좌 평가(`accounts`)와 로컬 기록만 쓴다. 새로 받아 오는 것은 없다.
색·크기는 monitor.css의 토큰만 쓰고 막대는 SVG 속성으로 그린다(인라인 스타일 없음).
"""
import hashlib
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from html import escape
from zoneinfo import ZoneInfo

from agents import intelligence as intel

RATE_PAIRS = {"KRW": (), "USD": ("USD/KRW",), "USDT": ("USDT/USD", "USD/KRW")}
LEVELS = ("필수", "권장", "참고")


def _decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _krw(amount, currency, rates):
    """원화로 바꾼다. 환율이 없으면 None."""
    pairs = RATE_PAIRS.get(currency)
    number = _decimal(amount)
    if pairs is None or number is None:
        return None
    for pair in pairs:
        rate = rates.get(pair)
        if rate is None:
            return None
        number *= rate
    return number


US_VENUES = ("NASDAQ", "NYSE", "AMEX")
MAX_GAP_DAYS = 7


def _zone(venue):
    if venue == "KRX":
        return intel.KST
    if venue in US_VENUES:
        return ZoneInfo("America/New_York")
    return ZoneInfo("UTC")


def recent_bars(package, instruments):
    """종목별 최근 일봉 종가 [(날짜, 종가)]. 정규장 일봉(price_bar)만 쓴다.

    시간외·참고 종가(session_close의 KR_REFERENCE 등)는 정규장 종가와 다를 수 있어 쓰지 않는다.
    """
    from . import live_valuation, price_history

    out = {}
    try:
        with live_valuation.connection(package) as db:
            if db is None:
                return out
            for key in instruments:
                rows, _ = price_history.series(db, tuple(key))
                out[tuple(key)] = [(r["day"], _decimal(r["closing"])) for r in rows[-15:] if _decimal(r["closing"])]
    except Exception:
        return {}
    return out


def day_move(mark, bars):
    """현재가를 그 시세의 거래일 직전 정규장 종가와 비교한다. (등락률 %, 비교한 종가의 날짜) 또는 None."""
    instrument, price, at = mark.get("instrument"), _decimal(mark.get("market_price")), mark.get("at")
    if not instrument or price is None or price <= 0 or not at:
        return None
    try:
        quote_day = datetime.fromisoformat(at).astimezone(_zone(instrument[0])).date()
    except (TypeError, ValueError):
        return None
    earlier = [(day, close) for day, close in bars.get(tuple(instrument), ()) if day < quote_day.isoformat() and close > 0]
    if not earlier:
        return None
    day, close = earlier[-1]
    if (quote_day - date.fromisoformat(day)).days > MAX_GAP_DAYS:
        return None          # 일봉이 오래돼 전일 종가로 볼 수 없다
    return (price / close - 1) * 100, quote_day.isoformat()


def _unit_summary(row):
    """계좌를 합친 수량·평균 매입가·현재가(계좌 통화). 통화가 섞였거나 한 줄이라도 빠지면 그 값은 None."""
    out = dict(unit_currency=None, qty=None, avg_cost=None, price_now=None, unit_gain_pct=None)
    if len(row["units"]) != 1 or row["unit_lines"] != row["valued"]:
        return out
    currency, unit = next(iter(row["units"].items()))
    out.update(unit_currency=currency, qty=unit["qty"])
    if unit["costed"] == unit["lines"] and unit["cost"] > 0:
        out["avg_cost"] = unit["cost"] / unit["qty"]
    if unit["listed_qty"]:
        out["price_now"] = unit["listed_value"] / unit["listed_qty"]   # 상장 시장 종가·시세
    elif unit["priced"] == unit["lines"]:
        out["price_now"] = unit["value"] / unit["qty"]       # 계좌마다 같은 시세라면 그 시세와 같다
    if out["avg_cost"] and out["price_now"] is not None:
        out["unit_gain_pct"] = (out["price_now"] / out["avg_cost"] - 1) * 100   # 화면의 두 값으로 검산되는 수익률
    return out


def merge(accounts, rates, bars=None):
    """계좌별 평가 행을 종목별로 합친다. 현금은 따로 더한다. 원화 환산이 안 되는 행은 금액 합계에서 뺀다.

    오늘 등락은 전일 정규장 종가 대비다(`bars`). 평가 행의 `change`는 원장 저장 시점 대비 누적 변동이라 쓰지 않는다.
    """
    bars = bars or {}
    from agents.portfolio import CASH_NAMES
    from .live_panel import _canonical_symbol

    rows, cash, unvalued = {}, Decimal(0), 0
    for account in accounts or ():
        for mark in account.get("marks", ()):
            symbol = str(mark["symbol"]).strip()
            value = _krw(mark.get("value"), mark["currency"], rates) if "환율 미확인" not in mark.get("state", "") else None
            if symbol.upper() in CASH_NAMES or mark.get("state", "").startswith("통화 잔액"):
                cash += value or 0
                continue
            key = _canonical_symbol(account["provider"], symbol)
            row = rows.setdefault(key, dict(key=key, name=symbol, accounts=set(), value=Decimal(0), valued=0, lines=0,
                                            change=Decimal(0), changed=0, moved_value=Decimal(0), gain=Decimal(0), gained=0,
                                            prices=set(), stale=False, instrument=None, latest=None, session_days=set(),
                                            units={}, unit_lines=0))
            row["accounts"].add((account["provider"], account["account"]))
            row["lines"] += 1
            if value is None:
                unvalued += 1
                continue
            row["value"] += value
            row["valued"] += 1
            # 평균 매입가·현재가는 계좌 통화 그대로 합친다: 매입금액(평가액-손익)과 수량을 각각 더해 나눈다.
            qty, native, native_gain = _decimal(mark.get("qty")), _decimal(mark.get("value")), _decimal(mark.get("gain"))
            if qty is not None and qty > 0 and native is not None:
                unit = row["units"].setdefault(mark["currency"], dict(qty=Decimal(0), value=Decimal(0), cost=Decimal(0),
                                                                     costed=0, priced=0, lines=0,
                                                                     listed_qty=Decimal(0), listed_value=Decimal(0)))
                unit["qty"] += qty
                unit["value"] += native
                unit["lines"] += 1
                if native_gain is not None:
                    unit["cost"] += native - native_gain
                    unit["costed"] += 1
                if _decimal(mark.get("price")) is not None:
                    unit["priced"] += 1
                    if mark.get("instrument") and mark["instrument"][0] in ("KRX",) + US_VENUES:
                        unit["listed_qty"] += qty           # 상장 시장 가격. 같은 종목의 토큰(24시간 거래)과 섞지 않는다
                        unit["listed_value"] += native
                row["unit_lines"] += 1
            part = _krw(mark.get("gain"), mark["currency"], rates)
            if part is not None:
                row["gain"] += part
                row["gained"] += 1
            move = day_move(mark, bars)
            if move is not None:
                pct, session_day = move
                row["change"] += value - value / (1 + pct / 100)
                row["moved_value"] += value
                row["changed"] += 1
                row["session_days"].add(session_day)
            if mark.get("market_price") is not None:
                row["prices"].add((str(mark["market_price"]), mark.get("market_currency") or mark["currency"]))
            if any(word in mark.get("state", "") for word in ("저장값", "미확인", "지연")):
                row["stale"] = True
            row["instrument"] = row["instrument"] or mark.get("instrument")
            if mark.get("at") and (row["latest"] is None or mark["at"] > row["latest"]):
                row["latest"] = mark["at"]
    total = sum(row["value"] for row in rows.values()) + cash
    out = []
    for row in rows.values():
        base_day = row["moved_value"] - row["change"]
        base_cost = row["value"] - row["gain"]
        unit = _unit_summary(row)
        row.update(
            unit,
            weight=(row["value"] / total * 100) if total > 0 and row["valued"] else None,
            # 전일 종가가 있는 줄(상장 시장)만으로 낸다. 같은 종목이면 등락률이 같고, 토큰 줄에는 전일 종가가 없다.
            day_pct=(row["change"] / base_day * 100) if row["changed"] and base_day > 0 else None,
            gain_pct=(row["gain"] / base_cost * 100) if row["gained"] and row["gained"] == row["valued"] and base_cost > 0 else None)
        out.append(row)
    out.sort(key=lambda r: (-(r["value"]), r["key"]))
    moved = [r for r in out if r["day_pct"] is not None]
    return dict(rows=out, cash=cash, total=total, unvalued=unvalued,
                change=sum(r["change"] for r in moved), moved_value=sum(r["value"] for r in moved),
                moved_rows=len(moved), gain=sum(r["gain"] for r in out))


def _ideas(package):
    from . import research_book
    try:
        return [row for row in research_book.entries(package) if row.get("result") is None]
    except Exception:
        return []


def idea_for(row, ideas):
    """가설의 대상 이름에 이 종목이 들어 있으면 그 가설을 돌려준다. 여러 건이면 가장 최근에 등록한 것."""
    from .live_panel import _canonical_symbol
    names = {row["key"]}
    if row["instrument"]:
        names.add(str(row["instrument"][1]).upper())
    for idea in sorted(ideas, key=lambda i: i.get("created") or "", reverse=True):  # 같은 종목이면 가장 최근 가정을 쓴다.
        asset = str(idea["a"].get("asset", ""))
        head, _, tail = asset.rpartition(" (")
        candidates = {_canonical_symbol("", head or asset)}
        if tail.endswith(")"):
            listed = tail[:-1].upper()
            ticker = listed.rpartition(":")[2]  # "NASDAQ:AAPL", "BINANCE:AAPLB"처럼 거래소를 붙여 적은 가설도 잇는다.
            candidates |= {listed, ticker, _canonical_symbol("binance" if listed.startswith("BINANCE:") else "", ticker)}
        if names & candidates:
            return idea
    return None


def _track(row, idea):
    """약세~강세 구간에서 현재가의 위치(0~100). 통화가 다르거나 값이 없으면 None."""
    if not idea or len(row["prices"]) != 1:
        return None
    price, currency = next(iter(row["prices"]))
    a = idea["a"]
    bear, entry, bull, now = (*(_decimal(a.get(k)) for k in ("bear", "entry", "bull")), _decimal(price))
    if currency != a.get("currency") or None in (bear, entry, bull, now) or bull <= bear:
        return None
    spot = lambda value: float(max(Decimal(0), min(Decimal(100), (value - bear) / (bull - bear) * 100)))
    return dict(now=spot(now), entry=spot(entry), below=now < bear, above=now > bull, due=idea["due"])


def session(now):
    """정규 거래 시간대인지. 휴장일은 반영하지 않는다."""
    def open_at(zone, start, end):
        local = now.astimezone(zone)
        return local.weekday() < 5 and start <= (local.hour, local.minute) < end
    return dict(KR=open_at(intel.KST, (9, 0), (15, 30)), US=open_at(ZoneInfo("America/New_York"), (9, 30), (16, 0)))


def _won(value):
    return f"{value:,.0f}원"


def _signed_won(value):
    return f"{value:+,.0f}원"


def _pct(value, digits=2):
    return "미확인" if value is None else f"{value:+.{digits}f}%"


def _tone(value):
    return "flat" if value is None or value == 0 else ("up" if value > 0 else "down")


def _bar(share, tone="accent"):
    width = max(0.0, min(100.0, float(share)))
    return (f'<svg class="bar bar-{tone}" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">'
            f'<rect class="bar-track" width="100" height="6"/><rect class="bar-fill" width="{width:.2f}" height="6"/></svg>')


def _revision(html):
    return hashlib.sha256(html.encode()).hexdigest()[:16]


def _section(name, body, extra=""):
    return f'<section id="{name}" class="board-block{extra}" data-watch data-revision="{_revision(body)}">{body}</section>'


def hero(book_state, merged, now, quote_at):
    live = session(now)
    chips = "".join(f'<span class="chip chip-{"on" if live[m] else "off"}">{label} {"장중" if live[m] else "장외"}</span>'
                    for m, label in (("KR", "국내"), ("US", "미국")))
    base_day = merged["moved_value"] - merged["change"]
    day_pct = merged["change"] / base_day * 100 if base_day > 0 and merged["moved_rows"] else None
    coverage = (f'전일 종가 대비 · {merged["moved_rows"]}/{len(merged["rows"])}종목'
                if merged["rows"] else "전일 종가 대비")
    cash_pct = merged["cash"] / merged["total"] * 100 if merged["total"] > 0 else None
    age = ""
    if quote_at:
        try:
            seconds = max(0, int((now - datetime.fromisoformat(quote_at)).total_seconds()))
            age = (f"{seconds}초 전" if seconds < 90 else f"{seconds // 60}분 전" if seconds < 5400 else f"{seconds // 3600}시간 전")
            fresh = seconds < 300
        except (TypeError, ValueError):
            fresh = False
    else:
        fresh = False
    pulse = (f'<span class="pulse pulse-{"live" if fresh else "idle"}" aria-hidden="true"></span>'
             f'<small>최근 시세 {escape(age) if age else "시각 미확인"}</small>')
    note = f' · 환산 못 한 행 {merged["unvalued"]}건 제외' if merged["unvalued"] else ""
    body = (
        f'<div class="hero-top"><div class="hero-chips">{chips}</div><div class="hero-fresh">{pulse}</div></div>'
        '<div class="hero-grid">'
        f'<div class="hero-main"><small>평가 합계 (원화 환산 참고치{note})</small>'
        f'<strong data-tick data-key="total" data-value="{merged["total"]:.0f}">{_won(merged["total"])}</strong></div>'
        f'<div class="hero-stat tone-{_tone(merged["change"])}"><small>오늘 변동 ({coverage})</small>'
        f'<b data-tick data-key="day" data-value="{merged["change"]:.0f}">{_signed_won(merged["change"]) if merged["moved_rows"] else "미확인"}</b>'
        f'<span>{_pct(day_pct)}</span></div>'
        f'<div class="hero-stat tone-{_tone(merged["gain"])}"><small>평가손익 확인분</small><b>{_signed_won(merged["gain"])}</b></div>'
        f'<div class="hero-stat"><small>현금 비중</small><b>{"미확인" if cash_pct is None else f"{cash_pct:.1f}%"}</b>'
        f'{_bar(cash_pct or 0, "muted")}</div>'
        '</div>')
    return _section("board-hero", body)


def rules(package, base, now, merged=None):
    """오늘의 규칙 점검표. 저장된 경보·한도·검증 결과와, 보유 종목별 가설의 현재가 기준 기대값을 읽는다."""
    from . import rule_checklist
    priced = []
    if merged:
        ideas = _ideas(package)
        for row in merged["rows"]:
            if row["value"] <= 0:
                continue
            idea = idea_for(row, ideas)
            want = idea["a"].get("currency") if idea else None
            # 여러 계좌에 나뉘어 있으면 가설 통화와 같은 시세를 먼저, 없으면 스테이블코인 시세를 쓴다.
            prices = sorted(row["prices"], key=lambda p: (p[1] != want, p[1] not in rule_checklist.STABLE, p))
            priced.append(dict(name=row["name"], price=prices[0] if prices else None, idea=idea))
    return _section("board-rules", rule_checklist.render(package, base, now, priced))


def actions(items, base):
    order = sorted(items, key=lambda item: LEVELS.index(item["level"]) if item["level"] in LEVELS else 9)
    top, rest = order[:3], len(order) - 3
    head = f'<div class="spread"><h2>지금 볼 것</h2><small>{"남은 일 없음" if not order else f"{len(order)}건 중 {len(top)}건"}</small></div>'
    if not top:
        body = head + '<p class="board-empty">입력이 비어 있거나 기한이 온 항목이 없습니다.</p>'
    else:
        tone = {"필수": "warn", "권장": "info", "참고": "muted"}
        cards = "".join(
            f'<a class="act act-{tone.get(item["level"], "muted")}" href="{escape(item["link"])}">'
            f'<span class="badge-{tone.get(item["level"], "muted")}">{escape(item["level"])}</span>'
            f'<b>{escape(item["title"])}</b><p>{escape(item["detail"])}</p></a>' for item in top)
        more = f'<a class="act-more" href="#today-actions" data-open-detail>외 {rest}건 보기</a>' if rest > 0 else ""
        body = head + f'<div class="act-grid">{cards}</div>{more}'
    return _section("board-actions", body)


def _money(value, currency):
    if value is None:
        return "미확인"
    if currency == "KRW":
        return f"{value:,.0f}원"
    digits = 2 if abs(value) >= 1 else 6
    text = f"{value:,.{digits}f}"
    return "$" + text if currency == "USD" else f"{text} {escape(currency)}"


def _quantity(row):
    qty = row.get("qty")
    if qty is None:
        return ""
    stock = row.get("instrument") and row["instrument"][0] in ("KRX",) + US_VENUES
    text = f"{qty:,.0f}" if qty == qty.to_integral_value() else f"{qty.normalize():,f}"
    return f"총 {text}{'주' if stock else ''}"


def holdings(merged, ideas, base):
    rows = merged["rows"]
    head = (f'<div class="spread"><h2>보유 종목</h2><small>{len(rows)}종목 · 계좌가 달라도 종목별로 합침 · 평가액 큰 순</small></div>')
    if not rows:
        return _section("board-holdings", head + '<p class="board-empty">평가할 보유 종목이 없습니다. 원장과 시세 수신을 확인하세요.</p>')
    out = [head, '<ol class="hold-list">']
    for row in rows:
        chips = []
        if row["stale"] or row["valued"] < row["lines"]:
            chips.append('<span class="chip chip-warn">시세 확인 필요</span>')
        idea = idea_for(row, ideas)
        track = _track(row, idea) if idea else None
        if track and track["below"]:
            chips.append('<span class="chip chip-down">가설 철회 조건 도달</span>')
        key = escape(row["key"])
        currency = row["unit_currency"]
        gain_pct = row["unit_gain_pct"] if row["unit_gain_pct"] is not None else row["gain_pct"]
        accounts = len(row["accounts"])
        sub = " · ".join(part for part in (f"{accounts}개 계좌 합산" if accounts > 1 else "1개 계좌", _quantity(row)) if part)
        days = sorted(row["session_days"])
        if row["day_pct"] is None:
            day_note = "전일 종가 미확인"
        elif days == [datetime.now(intel.KST).date().isoformat()] or not days:
            day_note = "전일 종가 대비"
        else:
            day_note = f"{days[-1][5:].replace('-', '.')} 거래일 기준"
        day_tone = _tone(row["day_pct"])
        arrow = {"up": "▲", "down": "▼"}.get(day_tone, "")
        day_value = "" if row["day_pct"] is None else format(row["day_pct"], ".2f")
        day_text = "미확인" if row["day_pct"] is None else f"{arrow} {abs(row['day_pct']):.2f}%".strip()
        out.append(
            f'<li class="hold tone-{day_tone}" data-key="{key}">'
            f'<div class="hold-name"><b>{escape(row["name"])}</b><small>{escape(sub)}</small></div>'
            '<dl class="hold-stats">'
            f'<div><dt>평균 매입가</dt><dd>{_money(row["avg_cost"], currency)}</dd></div>'
            f'<div><dt>현재가</dt><dd>{_money(row["price_now"], currency)}</dd></div>'
            f'<div class="tone-{_tone(gain_pct)}"><dt>수익률</dt><dd class="hold-big">{_pct(gain_pct, 2)}</dd></div>'
            f'<div class="hold-today tone-{day_tone}"><dt>오늘</dt>'
            f'<dd><span class="day-pill" data-tick data-key="{key}:day" data-value="{day_value}">{day_text}</span></dd>'
            f'<small>{escape(day_note)}</small></div>'
            '</dl>'
            f'<div class="hold-chips">{"".join(chips)}</div></li>')
    out.append("</ol>")
    return _section("board-holdings", "".join(out))


def _latest_attempt(package, market, day):
    try:
        doc = intel.private_json(package, f"market_slots_{market}_{day}.json", {})
    except (OSError, ValueError):
        return None
    attempts = [a for slot in sorted(doc) for a in doc[slot] if isinstance(a, dict)]
    return attempts[-1] if attempts else None


def context(package, now, base):
    from . import discovery, program_flow, public_schedule, rates, reports, risk_stage

    tiles = []
    stage = risk_stage.read(package)
    if stage.get("stage"):
        raised = [s for s in stage.get("signals", []) if s.get("state") in ("경계", "주의")]
        raised.sort(key=lambda s: s["state"] != "경계")
        portfolio = stage.get("portfolio") or {}
        sub = " · ".join(f'{s["name"]} {s["state"]}' for s in raised[:2]) or "주의 신호 없음"
        if portfolio.get("drawdown_pct") is not None:
            sub += f' · 기록 고점 대비 {portfolio["drawdown_pct"]:+.1f}%'
        tiles.append(('경보 단계', stage["stage"], sub, f"{base}/risks#risk-stage"))
    target, _ = discovery.price_window("KR", now)
    flow, note, _ = program_flow.display(package, target)
    tiles.append(("국내 프로그램 수급", flow, note, f"{base}/desk/manager?screen=KR#flow-evidence"))
    from . import signal_tournament
    rule, note = signal_tournament.summary(signal_tournament.read(package), short=True)
    tiles.append(("검증 전략 우승", rule, note, f"{base}/tournament#signal-bracket"))
    info = rates.summary(rates.read(package))
    if info["day"]:
        tiles.append(('금리·변동성', f'미 10년 {info["y10"]:.2f}% · 2년 {info["y2"]:.2f}%',
                      f'기울기 {info["slope"]:+.2f}%p' + (f' · VIX {info["vix"]:.1f}' if info["vix"] is not None else "")
                      + f' · {info["day"]}', f"{base}/risks#rates-panel"))
    else:
        tiles.append(('금리·변동성', "자료 대기", "예약 수집이 돌면 채워집니다", f"{base}/risks#rates-panel"))
    events = public_schedule.upcoming(package, now, 14)[:2]
    if events:
        first = events[0]
        left = (date.fromisoformat(first["day"]) - now.date()).days
        tiles.append(('다음 일정', f'{"오늘" if left == 0 else f"{left}일 뒤"} · {first["title"]}',
                      " / ".join(f'{e["day"][5:]} {e["title"]}' for e in events[1:]) or first["day"], "#public-schedule"))
    else:
        tiles.append(('다음 일정', "적어 둔 일정 없음", "공식 일정표에서 확인한 날짜를 넣습니다", "#public-schedule"))
    states = []
    for market, label in (("KR", "국내"), ("US", "미국")):
        attempt = _latest_attempt(package, market, now.date().isoformat())
        if not attempt:
            states.append(f"{label} 오늘 기록 없음")
        elif attempt.get("state") != "finished":
            states.append(f"{label} 진행 중")
        else:
            states.append(f'{label} {"완료" if attempt.get("exit_code") == 0 else "일부 미완료"}')
    tiles.append(('자동 수집·분석', " · ".join(states), "사유와 다시 실행은 상세에서", "#market-batches"))
    briefing = None
    try:
        rows = sorted(reports.read(package).values(), key=lambda r: r["as_of"], reverse=True)
        briefing = next((r for r in rows if str(r.get("title", "")).startswith("아침 브리핑")), None)
    except Exception:
        briefing = None
    if briefing:
        first_line = str(briefing["conclusion"]).split("\n", 1)[0][:90]
        tiles.append(('아침 브리핑', briefing["title"][:40], first_line, f"{base}/desk/equities"))
    body = '<div class="ctx-grid">' + "".join(
        f'<a class="ctx" href="{escape(link)}"{" data-open-detail" if link.startswith("#") else ""}><small>{escape(label)}</small>'
        f'<b>{escape(main)}</b><span>{escape(sub)}</span></a>' for label, main, sub, link in tiles) + '</div>'
    return _section("board-context", body)


def render(package, accounts, book, items, base, *, now=None):
    """종합 상황판의 네 구역. 오류가 나도 홈이 죽지 않도록 구역별로 감싼다."""
    from .live_panel import _reference_rates

    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    rates = {pair: value for pair, (value, _) in _reference_rates(book).items()}
    instruments = {tuple(m["instrument"]) for a in accounts or () for m in a.get("marks", ()) if m.get("instrument")}
    merged = merge(accounts, rates, recent_bars(package, instruments))
    quote_at = max((row["latest"] for row in merged["rows"] if row["latest"]), default=None)
    parts = []
    for name, build in (("board-hero", lambda: hero(book, merged, now, quote_at)),
                        ("board-rules", lambda: rules(package, base, now, merged)),
                        ("board-actions", lambda: actions(items, base)),
                        ("board-holdings", lambda: holdings(merged, _ideas(package), base)),
                        ("board-context", lambda: context(package, now, base))):
        try:
            parts.append(build())
        except Exception:
            parts.append(f'<section id="{name}" class="board-block" data-watch><p class="board-empty">이 구역의 자료를 읽지 못했습니다.</p></section>')
    return '<div class="command-board">' + "".join(parts) + "</div>"
