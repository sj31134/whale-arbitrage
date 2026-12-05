"""Private, server-rendered valuation and market variable panels."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
from html import escape

from agents import intelligence as intel, market_prices
from agents.portfolio import portfolio_accounts
from . import crash_risk, live_valuation, store


def e(value):
    return escape(str(value), quote=True)


def fmt(value):
    if value is None:
        return "—"
    n = Decimal(value)
    digits = 2 if abs(n) >= 1 else 8
    return f"{n:,.{digits}f}".rstrip("0").rstrip(".") if n else "0"


def signed(value):
    if value is None:
        return "—"
    direction = "gain" if value > 0 else "loss" if value < 0 else "flat"
    return f'<span class="amount-{direction}">{"+" if value > 0 else ""}{fmt(value)}</span>'


def time(value):
    if not value:
        return "기록 없음"
    if len(value) == 10:
        return e(value)
    return e(datetime.fromisoformat(value).astimezone(intel.KST).strftime("%Y.%m.%d %H:%M:%S KST"))


def script(base):
    return f'<script defer src="{e(base)}/live.js"></script>'


def _reference_rates(book):
    rates = {}
    now = datetime.now(intel.KST)
    for pair, field in (("USD/KRW", "fx"), ("USDT/USD", "usdt_usd")):
        row = getattr(book, field, None) or {}
        try:
            rate = Decimal(str(row.get("price")))
            at = datetime.fromisoformat(row["at"])
            valid = rate.is_finite() and rate > 0 and at.utcoffset() is not None and at <= now
        except (KeyError, InvalidOperation, TypeError, ValueError):
            valid = False
        rates[pair] = (rate, f'{pair} {fmt(rate)} · 기준 {time(row["at"])}') if valid else (
            None, f"{pair} 환율·기준시각 미확인")
    return rates


def _krw_subtotal(marks, rates):
    total = gain = Decimal(0)
    valued = gains = 0
    notes = set()
    for mark in marks:
        ccy = mark["currency"]
        multiplier = Decimal(1)
        pairs = {"KRW": (), "USD": ("USD/KRW",), "USDT": ("USDT/USD", "USD/KRW")}.get(ccy)
        if pairs is None:
            notes.add(f"{e(ccy)} 원화 환산 미지원")
            continue
        for pair in pairs:
            rate, note = rates[pair]
            notes.add(note)
            if rate is None:
                multiplier = None
            elif multiplier is not None:
                multiplier *= rate
        if "환율 미확인" in mark.get("state", ""):
            notes.add("평가통화 환산 환율 미확인")
            continue
        if mark.get("value") is None:
            notes.add("평가액 미확인")
            continue
        if multiplier is None:
            continue
        total += Decimal(mark["value"]) * multiplier
        valued += 1
        if mark.get("gain") is not None:
            gain += Decimal(mark["gain"]) * multiplier
            gains += 1
    return total, gain, valued, gains, notes


def networth_reference(accounts, book, limits=None):
    """Show the coverage and quote timestamps for a KRW reference valuation."""
    marks = [m for a in accounts for m in a.get("marks", ())]
    if not marks:
        return ""
    rates = _reference_rates(book)
    total, gain, valued, gains, notes = _krw_subtotal(marks, rates)
    if limits and limits["cash_krw"] is None:
        notes.update(e(reason) for reason in limits["reasons"])
    complete = valued == len(marks) and (limits is None or limits["cash_krw"] is not None)
    label = "수신 계좌 원화 환산 합계" if complete else "원화 환산 가능분 소계"
    amount = f"{fmt(total)}원" if valued else "산출 보류"
    gain_txt = f" · 평가손익 확인분 {signed(gain)}원 ({gains}/{len(marks)}행)" if gains else ""
    premium = ""
    up_btc = book.match("upbit", "BTC", "KRW") if book else None
    bn_btc = book.match("binance", "BTC", "USDT") if book else None
    if up_btc and bn_btc:
        fx, fx_note = rates["USD/KRW"]
        usdt, usdt_note = rates["USDT/USD"]
        notes.update((fx_note, usdt_note))
        if fx is None or usdt is None:
            premium = ' <span class="badge-info">BTC 김치프리미엄 환산 보류</span>'
        elif Decimal(bn_btc["price"]) > 0 and Decimal(up_btc["price"]) > 0:
            fair_krw = Decimal(bn_btc["price"]) * usdt * fx
            kimp = (Decimal(up_btc["price"]) / fair_krw - 1) * 100
            premium = f' <span class="badge-info">BTC 김치프리미엄 {kimp:+.2f}%</span>'
    detail = " · " + " · ".join(sorted(notes)) if notes else ""
    return (
        '<div class="networth-banner">'
        f'<div><small>{label} · 평가 {valued}/{len(marks)}행</small> '
        f'<strong>{amount}</strong>{gain_txt}{premium}</div>'
        f'<small>원장·수신 시세 기준 참고치{detail}</small></div>'
    )


def _canonical_symbol(provider, sym):
    from agents.equities.daily_bars import BSTOCKS
    from agents.portfolio import normalize
    up = sym.strip().upper()
    if provider == "binance" and up in BSTOCKS and len(up) >= 3:
        up = up[:-1]
    if up == "GOOGL":
        return "GOOG"
    return normalize(up).replace(" ", "") or up


def multi_account_overlap(accounts, book=None):
    """Highlight non-cash symbols (including US stock + Binance RWA bStock pairs and cross-venue BTC) split across 2+ accounts."""
    from agents.equities.daily_bars import BSTOCKS
    from agents.portfolio import CASH_NAMES
    grouped = {}
    btc_marks = []
    btc_accounts = set()
    for a in accounts or ():
        for m in a.get("marks", ()):
            sym = m["symbol"].strip()
            if sym.upper() in CASH_NAMES or m["state"].startswith("통화 잔액"):
                continue
            account = (a["provider"], a["account"])
            if sym.upper() == "BTC":
                btc_accounts.add(account)
                btc_marks.append(m)
            key = (m["currency"], _canonical_symbol(a["provider"], sym))
            entry = grouped.setdefault(key, dict(symbols=[], values=[], accs=set(), has_rwa=False))
            if sym not in entry["symbols"]:
                entry["symbols"].append(sym)
            entry["values"].append(m["value"] if "환율 미확인" not in m["state"] else None)
            entry["accs"].add(account)
            if a["provider"] == "binance" and sym.upper() in BSTOCKS:
                entry["has_rwa"] = True
    overlaps = []
    if len(btc_accounts) >= 2:
        total, _, valued, _, notes = _krw_subtotal(btc_marks, _reference_rates(book))
        label = "환산 합계" if valued == len(btc_marks) else "환산 가능분 소계"
        amount = f"{fmt(total)}원" if valued else "산출 보류"
        detail = " · " + " · ".join(sorted(notes)) if notes else ""
        overlaps.append(f'<b>BTC (거래소·통화 통합)</b> {len(btc_accounts)}개 계좌 {label} {amount} '
                        f'(평가 {valued}/{len(btc_marks)}행){detail}')
    for (ccy, _), entry in sorted(grouped.items()):
        if len(entry["accs"]) < 2:
            continue
        values = [Decimal(v) for v in entry["values"] if v is not None]
        coverage = f' ({len(values)}/{len(entry["values"])}행)' if len(values) < len(entry["values"]) else ""
        label = "평가 가능분 소계" if coverage else "합산"
        amount = f"{fmt(sum(values))} {e(ccy)}" if values else "산출 보류"
        badge = ' <span class="badge-warn">본주+RWA 기초자산 중복</span>' if entry["has_rwa"] else ""
        overlaps.append(f'<b>{e(" + ".join(entry["symbols"]))}</b> {len(entry["accs"])}개 계좌 '
                        f'{label} {amount}{coverage}{badge}')
    if not overlaps:
        return ""
    return (
        '<div class="networth-banner"><small>다계좌·본주+RWA·이종통화 중복 보유 합산 참고: '
        + " · ".join(overlaps[:6])
        + "</small></div>"
    )


def institutional_risk_strip(limits):
    """Display the same checked portfolio limits as the risk radar."""
    cash_state = limits["cash_floor"]
    ai_state = limits["ai_cap"]
    ai_tone = {"충족": "pass", "초과": "warn"}.get(ai_state, "info")  # 주의·미확인은 info
    cash_tone = {"충족": "pass", "미달": "warn"}.get(cash_state, "info")
    details = [e(reason) for reason in limits["reasons"]]
    cash = limits["cash_krw"]
    if cash is not None:
        total = limits["total_krw"]
        details.append(f"전체 법정통화 현금 {fmt(cash)}원 · 원화 환산 평가액 {fmt(total)}원")
        by_currency = limits["currency_totals"]
        if "USD" in by_currency:
            details.append(f"달러 현금 {fmt(by_currency['USD']['cash'])} USD")
        if by_currency and by_currency.keys() <= {"KRW", "USD"}:
            won = by_currency.get("KRW", {}).get("cash", Decimal(0))
            estimate = won * Decimal("0.0325") + (cash - won) * Decimal("0.045")
            if estimate >= Decimal(10000):
                details.append(f"연 수익 단순 가정 {fmt(estimate / Decimal(10000))}만 원 "
                               "(원화 RP 3.25% · 달러 SGOV 4.5% 가정, 세금·비용 전)")
    custody = limits.get("tier3_pct")
    if custody is not None:
        details.append(f"해외거래소·RWA 수탁 {custody:.1f}% · 권고 한도 {crash_risk.TIER3_CAP_PCT}%")
    focus = limits.get("concentration", "미확인")
    focus_tone = {"충족": "pass", "초과": "warn"}.get(focus, "info")
    return (
        '<div class="networth-banner"><div><b>포트폴리오 한도 점검</b> · '
        f'{e(limits["mode"])} · {time(limits["checked"])} '
        f'<span class="badge-{cash_tone}">현금 하한({crash_risk.CASH_FLOOR_PCT}%) {e(cash_state)}</span> '
        f'<span class="badge-{ai_tone}">IPS 팩터 상한({crash_risk.AI_CAP_PCT}%) {e(ai_state)}</span> '
        f'<span class="badge-{focus_tone}">종목 집중(단일 {crash_risk.TOP1_LIMIT_PCT}%·상위 3 '
        f'{crash_risk.TOP3_LIMIT_PCT}%) {e(focus)}</span></div>'
        f'<small>{" · ".join(details)}</small></div>'
    )


def networth_and_cards(accounts, book, limits):
    return (
        networth_reference(accounts, book, limits)
        + multi_account_overlap(accounts, book)
        + institutional_risk_strip(limits)
        + currency_cards(accounts)
    )


def currency_cards(accounts):
    buckets = {}
    for account in accounts:
        for m in account["marks"]:
            buckets.setdefault(m["currency"], []).append(m)
    out = ['<div class="value-grid">']
    for currency, marks in sorted(buckets.items()):
        complete = all(m["value"] is not None for m in marks)
        total = sum(m["value"] for m in marks if m["value"] is not None)
        gains = [m["gain"] for m in marks if m["gain"] is not None]
        label = "평가금액" if complete else "평가 가능분"
        gain = sum(gains) if gains else None
        live = sum(m["price"] is not None for m in marks)
        changes = [m["change"] for m in marks if m["change"] is not None]
        out.append(f'<article class="balance-tile"><small>{e(currency)} · {label}</small>'
                   f'<strong>{fmt(total) if any(m["value"] is not None for m in marks) else "—"}</strong>'
                   f'<div>평가손익 <b>{signed(gain)}</b></div>'
                   f'<div class="mark-change">원장 대비 변동 {signed(sum(changes) if changes else None)} · 계산 {len(changes)}행</div><small>손익 산출 {len(gains)}/{len(marks)}행'
                   f' · 시세 반영 {live}/{len(marks)}행</small></article>')
    if not buckets:
        out.append('<p>수량과 평가통화가 있는 계좌 자료를 기다리고 있습니다.</p>')
    return "".join(out) + "</div>"


def allocation(accounts):
    bars = []
    for a in accounts:
        by_ccy = {}
        for m in a["marks"]:
            if m["weight_pct"] is not None:
                group = by_ccy.setdefault(m["currency"], [])
                group.append(m)
        for ccy, members in sorted(by_ccy.items()):
            top = max(members, key=lambda m: Decimal(m["weight_pct"]))
            w = Decimal(top["weight_pct"])
            bars.append(f'<div class="allocation-line"><small>{e(store.PROVIDERS[a["provider"]])} · '
                        f'{e(a["account"])} · {e(ccy)}</small><div><b>{e(top["symbol"])}</b>'
                        f'<span>{w:.1f}%</span></div><progress value="{w}" max="100" '
                        f'aria-label="최대 보유 비중">{w}%</progress></div>')
    return ('<div class="allocations">' + "".join(bars[:4]) + '</div>') if bars else '<small>비중 산출 대기</small>'


def variables(package):
    cache = intel.private_json(package, intel.CACHE, {})
    captures = intel.private_json(package, intel.CAPTURE_FILE, {})
    out = ['<div class="market-strip">']
    for key, label in (("financial_conditions/DGS10", "미국 10년 금리"), ("financial_conditions/DEXKOUS", "달러·원"),
                       ("financial_conditions/BAMLH0A0HYM2", "하이일드 스프레드"), ("market_flow/VIXCLS", "VIX")):
        hit = cache.get(key, {})
        rows = hit.get("items", [])
        latest = max(rows, key=lambda row: row["as_of"]) if rows else {}
        capture = captures.get(key.split("/")[-1], {})
        manual = max(capture.get("items", []), key=lambda row: row["as_of"], default={})
        status = hit.get("status", "미수집")
        checked = hit.get("collected")
        if manual and (manual["as_of"], capture["collected"]) >= (latest.get("as_of", ""), hit.get("collected", "")):
            latest = manual
            checked = capture["collected"]
            status = "원문 확인 · 자동 " + status
        points = latest.get("history", [])
        spark = ""
        if len(points) >= 2:
            vals = [Decimal(v) for _, v in points]
            lo, hi = min(vals), max(vals)
            bars = "".join(f'<i style="height:{int(15 + 85*(v-lo)/(hi-lo)) if hi>lo else 50}%"></i>' for v in vals)
            spark = f'<span class="mini-chart" title="{e(points[0][0])} ~ {e(points[-1][0])}">{bars}</span>'
        out.append(f'<article><small>{label}</small><strong>{e(latest.get("value", "—"))}</strong>{spark}'
                   f'<small>{e(latest.get("as_of", "관측 대기"))} · {e(status)}</small><small>선택 자료 수집·확인 {time(checked)}</small></article>')
    return "".join(out) + "</div>"


def panel(directory, package, book=None, accounts=None, *, manager_base=None, detail_base=None, limits=None):
    from .history_panel import eligible
    if book is None:
        book = live_valuation.read(package)
    if accounts is None:
        accounts = portfolio_accounts(directory, package, quote_book=book)
    good = sum(r["status"] == "수집 완료" for r in book.sources.values())
    stock_feeds = (*market_prices.KOREA,*market_prices.AMERICA)
    now = datetime.now(intel.KST)
    recent = [book.sources[feed] for feed in stock_feeds
              if live_valuation.recent_receipt(book.sources.get(feed, {}), now)]
    partial = sum(state["status"] != "수집 완료" for state in recent)
    if len(recent) == len(stock_feeds) and not partial:
        badge,tone = "국내·미국 주식 시세 수집 중","ok"
    elif recent:
        badge,tone = f"주식 원천 {len(recent)}/{len(stock_feeds)} 최근 수신","pending"
        if partial:
            badge += f" · {partial}곳 일부 누락"
    else:
        badge,tone = ("주식 시세 갱신 대기 · 저장값 표시" if book.sources else "주식 시세 연결 대기"),"pending"
    if limits is None:
        limits = crash_risk.cash_limits(directory, package, accounts=accounts, quote_book=book, now=now)
    manager = manager_base is not None
    title = "내 포트폴리오" if manager else "계좌 평가"
    out = ['<section id="live-values" data-watch class="live-values"><div class="value-head">'
           f'<h2>{title}</h2><span class="live-badge {tone}">{badge}</span></div>',
           networth_and_cards(accounts, book, limits)]
    books = [a["as_of"] for a in accounts if a["source"] == "workbook"]
    ticks = [m["at"] for a in accounts for m in a["marks"] if m.get("at")]
    out.append('<div class="valuation-dates"><span>화면 자료 조회 <b>' + time(now.isoformat())
               + '</b></span><span>엑셀 수정 <b>' + time(max(books, default=None))
               + '</b></span><span>최근 연결 시세 <b>' + time(max(ticks, key=datetime.fromisoformat, default=None)) + '</b></span></div>')
    context = ('<div class="live-split"><div><h3>계좌별 최대 비중</h3>' + allocation(accounts)
               + '</div><div><h3>시장 변수</h3>' + variables(package) + '</div></div>')
    if not manager:
        out.append(context)
    out.append('<details id="live-positions"' + (' open' if manager else '') +
               '><summary>종목별 현재가·손익</summary><div class="comparison"><table><thead><tr>')
    core_columns = ("계좌", "종목", "시장 단가", "평가통화", "수량", "평가 단가", "평가금액", "평가손익", "수익률", "비중", "상태")
    if manager:
        core_columns = ("종목", "시장 단가", "평가금액", "평가손익", "수익률", "비중", "상태", "평가통화", "계좌", "수량", "평가 단가")
    columns = (*core_columns, "원천 · 가격 기준시각", "해당 시세 마지막 수신·확인", "환율 기준 / 수신", "수량 기준")
    out.extend(f'<th>{label}</th>' for label in columns)
    out.append("</tr></thead><tbody>")
    for a in accounts:
        for m in a["marks"]:
            name = "업비트 공개 표본" if m["feed"] == "upbit_sample" else market_prices.SOURCES.get(m["feed"])
            source = (f'<a rel="noreferrer" target="_blank" href="{e(market_prices.origin(m["feed"], m["page"]))}">'
                      f'{e(name)}</a> · ' if name else "")
            state = m["state"]
            if m["price"] is None and state != "통화 잔액":
                state += " · 원장 평가액" if m["value"] is not None else " · 평가 불가"
            if m["delay"] and m["delay"] != "0":
                state += " · 원천 지연 " + m["delay"] + "분"
            symbol = e(m["symbol"])
            if manager or detail_base:
                pid = intel.position_id(a["provider"], a["account"], m["symbol"], m["currency"])
                position_url = f"{e(manager_base or detail_base)}/portfolio?position={pid}"
                symbol = f'<a href="{position_url}#position">{symbol}</a>'
                if eligible(a["provider"], m):
                    symbol += (f' <a class="price-link" href="{position_url}#price-history" aria-label="{e(m["symbol"])} 가격 차트">차트</a>'
                               f' <a class="price-link" href="{e(manager_base or detail_base)}/quant?position={pid}">퀀트 연구</a>')
            cells = {"시장 단가": fmt(m.get("market_price")) + " <small>" + e(m.get("market_currency") or "") + "</small>",
                     "종목": symbol, "계좌": e(store.PROVIDERS[a["provider"]] + " · " + a["account"]),
                     "평가통화": e(m["currency"]), "수량": e(m["qty"]), "평가 단가": fmt(m["price"]),
                     "평가금액": fmt(m["value"]), "평가손익": fmt(m["gain"]), "상태": e(state),
                     "수익률": fmt(m["rate"]) + "%" if m["rate"] is not None else "—",
                     "비중": fmt(m["weight_pct"]) + "%" if m["weight_pct"] is not None else "—"}
            out.append("<tr>" + "".join(f"<td>{cells[column]}</td>" for column in core_columns)
                + f'<td>{source}{time(m["at"])}</td><td>{time(m.get("seen"))}</td>'
                + f'<td>{time(m["fx_at"]) + " / " + time(m.get("fx_seen")) if m["fx_at"] else "—"}</td>'
                + f'<td>{time(a["as_of"])}</td></tr>')
    if not any(a["marks"] for a in accounts):
        out.append(f'<tr><td colspan="{len(columns)}">표시할 보유 행이 없습니다. 계좌 원천과 기준시각을 확인하세요.</td></tr>')
    out.append('</tbody></table></div><small>시세 미연결 행은 원장 평가액을 사용합니다. '
               '외화 단가는 평가통화 환산 기준입니다. 원가는 원장의 같은 통화 평가액에서 손익을 빼거나 수량에 같은 통화 매입단가를 곱해 구합니다. 매도 비용은 제외합니다. 이전 수집기에서 기록한 수신 시각은 수집 시작 시각입니다.</small></details>')
    if manager:
        out.append(context)
    out.append(f'<details id="quote-health"><summary>시세 원천 최근 시도 성공 {good}/{len(market_prices.SOURCES)}</summary>'
               '<div class="comparison"><table><tr><th>원천</th><th>상태</th><th>시도</th><th>마지막 성공</th></tr>')
    for k, label in market_prices.SOURCES.items():
        s = book.sources.get(k, {})
        out.append(f'<tr><td>{e(label)}</td><td>{e(s.get("status", "수집 대기"))}</td>'
                   f'<td>{time(s.get("attempt"))}</td><td>{time(s.get("success"))}</td></tr>')
    return "".join(out) + '</table></div></details><small data-poll-status></small></section>'
