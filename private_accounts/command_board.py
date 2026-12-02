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
BIG_MOVE = Decimal("3")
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
                                            prices=set(), stale=False, instrument=None, latest=None, session_days=set()))
            row["accounts"].add((account["provider"], account["account"]))
            row["lines"] += 1
            if value is None:
                unvalued += 1
                continue
            row["value"] += value
            row["valued"] += 1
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
        row.update(
            weight=(row["value"] / total * 100) if total > 0 and row["valued"] else None,
            day_pct=(row["change"] / base_day * 100) if row["changed"] and row["changed"] == row["valued"] and base_day > 0 else None,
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
    """가설의 대상 이름에 이 종목이 들어 있으면 그 가설을 돌려준다."""
    from .live_panel import _canonical_symbol
    names = {row["key"]}
    if row["instrument"]:
        names.add(str(row["instrument"][1]).upper())
    for idea in ideas:
        asset = str(idea["a"].get("asset", ""))
        head, _, tail = asset.rpartition(" (")
        candidates = {_canonical_symbol("", head or asset)}
        if tail.endswith(")"):
            candidates.add(tail[:-1].upper())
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


def _move_bar(pct):
    """가운데에서 좌우로 뻗는 등락 막대. ±5%에서 끝까지 찬다."""
    if pct is None:
        return '<svg class="move" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect class="bar-track" width="100" height="6"/></svg>'
    size = min(50.0, abs(float(pct)) * 10)
    x = 50 if pct >= 0 else 50 - size
    return (f'<svg class="move move-{_tone(pct)}" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true">'
            f'<rect class="bar-track" width="100" height="6"/><rect class="bar-fill" x="{x:.2f}" width="{size:.2f}" height="6"/>'
            '<rect class="bar-axis" x="49.6" width="0.8" height="6"/></svg>')


def _track_svg(track):
    return ('<svg class="track" viewBox="0 0 100 10" preserveAspectRatio="none" aria-hidden="true">'
            '<rect class="bar-track" y="3" width="100" height="4"/>'
            f'<rect class="track-entry" x="{track["entry"] - 0.5:.2f}" y="1" width="1" height="8"/>'
            f'<rect class="track-now" x="{max(0.0, min(98.4, track["now"] - 0.8)):.2f}" y="0" width="1.6" height="10" rx="0.8"/></svg>')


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


def holdings(merged, ideas, base):
    rows = merged["rows"]
    head = (f'<div class="spread"><h2>보유 종목</h2><small>{len(rows)}종목 · 계좌가 달라도 종목별로 합침 · 비중 큰 순</small></div>')
    if not rows:
        return _section("board-holdings", head + '<p class="board-empty">평가할 보유 종목이 없습니다. 원장과 시세 수신을 확인하세요.</p>')
    out = [head, '<ol class="hold-list">']
    for row in rows:
        chips = []
        if len(row["accounts"]) > 1:
            chips.append(f'<span class="chip">{len(row["accounts"])}개 계좌 합산</span>')
        if row["day_pct"] is not None and abs(row["day_pct"]) >= BIG_MOVE:
            chips.append(f'<span class="chip chip-{_tone(row["day_pct"])}">오늘 {abs(row["day_pct"]):.1f}% {"상승" if row["day_pct"] > 0 else "하락"}</span>')
        if row["stale"] or row["valued"] < row["lines"]:
            chips.append('<span class="chip chip-warn">시세 확인 필요</span>')
        idea = idea_for(row, ideas)
        track = _track(row, idea)
        idea_html = ""
        if idea:
            if track:
                state = "약세 값 아래" if track["below"] else "강세 값 위" if track["above"] else "구간 안"
                idea_html = (f'<div class="hold-idea"><small>가설 · 약세↔강세 · {state} · 평가 {escape(track["due"])}</small>'
                             f'{_track_svg(track)}</div>')
                if track["below"]:
                    chips.append('<span class="chip chip-down">가설 철회 조건 도달</span>')
            else:
                chips.append(f'<span class="chip">가설 진행 중 · 평가 {escape(idea["due"])}</span>')
        price = ""
        if len(row["prices"]) == 1:
            value, currency = next(iter(row["prices"]))
            number = _decimal(value)
            if number is not None:
                price = f'{number:,.2f} {escape(currency)}' if currency != "KRW" else f"{number:,.0f}원"
        key = escape(row["key"])
        day_value = "" if row["day_pct"] is None else format(row["day_pct"], ".2f")
        weight_text = "미확인" if row["weight"] is None else format(row["weight"], ".1f") + "%"
        days = sorted(row["session_days"])
        day_note = ("전일 종가 대비" if days == [datetime.now(intel.KST).date().isoformat()] or not days
                    else f"{days[-1][5:].replace('-', '.')} 거래일 기준")
        if row["day_pct"] is None:
            day_note = "전일 종가 미확인"
        out.append(
            f'<li class="hold tone-{_tone(row["day_pct"])}" data-key="{key}">'
            f'<div class="hold-name"><b>{escape(row["name"])}</b><span>{price or "현재가 미확인"}</span></div>'
            f'<div class="hold-day"><b data-tick data-key="{key}:day" data-value="{day_value}">{_pct(row["day_pct"])}</b>'
            f'{_move_bar(row["day_pct"])}<small>{escape(day_note)}</small></div>'
            f'<div class="hold-weight"><small>비중 {weight_text}</small>{_bar(row["weight"] or 0)}</div>'
            f'<div class="hold-gain tone-{_tone(row["gain_pct"])}"><small>평가손익</small><b>{_pct(row["gain_pct"], 1)}</b></div>'
            f'<div class="hold-chips">{"".join(chips)}</div>{idea_html}</li>')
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
    from . import public_schedule, rates, reports

    tiles = []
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
                        ("board-actions", lambda: actions(items, base)),
                        ("board-holdings", lambda: holdings(merged, _ideas(package), base)),
                        ("board-context", lambda: context(package, now, base))):
        try:
            parts.append(build())
        except Exception:
            parts.append(f'<section id="{name}" class="board-block" data-watch><p class="board-empty">이 구역의 자료를 읽지 못했습니다.</p></section>')
    return '<div class="command-board">' + "".join(parts) + "</div>"
