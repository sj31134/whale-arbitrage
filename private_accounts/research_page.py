"""Local manager queue, feed provenance and prospective investment review."""
from decimal import Decimal
import secrets
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from zoneinfo import ZoneInfo
import re
from html import escape
from urllib.parse import urlencode

from agents import intelligence as intel, market_prices
from agents.equities.daily_bars import BSTOCKS
from agents.portfolio import CASH_NAMES, normalize, portfolio_accounts
from . import evidence_pipeline as evidence, chat_page, crash_risk, discovery, market_review, live_panel, live_valuation, price_history, reports, research_book as book, store, visuals

e = escape


def stamp(value):
    if not value:
        return "기록 없음"
    return value if len(value) == 10 else chat_page.kst_time(value)


def feed_health(package):
    cache = intel.private_json(package, intel.CACHE, {})
    captures = intel.private_json(package, intel.CAPTURE_FILE, {})
    rows, fails, missing = [], 0, 0
    for cat in intel.catalog():
        for source in cat["sources"]:
            if "url" not in source:
                continue
            sid = source["id"]
            hit = cache.get(cat["id"] + "/" + sid, {})
            status = hit.get("status", "미수집")
            fails += int(bool(hit) and status != "수집 완료")
            missing += int(not hit)
            captured = captures.get("dart_recent" if sid == "dart" else sid, {})
            items = hit.get("items", [])
            observed = max((stamp(r["as_of"]) for r in items), default="기록 없음")
            if items and all(intel.outdated(r["as_of"], cat["stale_days"], datetime.now(intel.KST).date())
                             for r in items):
                observed += " · 기준일 경과"
            manual = (f'{stamp(captured["collected"])} · {len(captured["items"])}건'
                      if captured else "없음")
            if sid == "dart" and captured:
                manual += " · 최근공시 목록"
            cells = (source["label"], status, stamp(hit.get("attempt")), stamp(hit.get("collected")),
                     observed, manual)
            rows.append("<tr>" + "".join(f"<td>{e(v)}</td>" for v in cells) + "</tr>")
    return (f"<details><summary>공개 자동 원천 {len(rows)}개 · 최근 시도 실패 {fails} · 미수집 {missing}</summary>"
            '<div class="comparison"><table><thead><tr><th>원천</th><th>최근 시도 상태</th>'
            '<th>시도 시각</th><th>마지막 자동 성공</th><th>자동 자료의 최근 관측</th>'
            '<th>수동 보완 시각·범위</th></tr></thead><tbody>' + "".join(rows) + "</tbody></table></div></details>")


def _fmt_num(val, ccy=""):
    if val is None:
        return "—"
    n = Decimal(val)
    if ccy == "KRW" or abs(n) >= 100:
        return f"{n:,.0f}"
    return f"{n:,.2f}"


def _kor_unit(val, ccy=""):
    if val is None or ccy != "KRW":
        return ""
    n = abs(Decimal(val))
    if n >= Decimal("100000000"):
        return f" (약 {n / Decimal('100000000'):,.2f}억 원)"
    if n >= Decimal("10000"):
        return f" (약 {n / Decimal('10000'):,.0f}만 원)"
    return ""


def _is_tax_sheltered(alias):
    low = (alias or "").lower()
    return any(tok in low for tok in ("isa", "pension", "irp", "연금", "퇴직", "절세"))


def _holding_prefill_href(base, h):
    ccy = h["ccy"]
    fmt = (lambda v: str(round(v))) if ccy == "KRW" else (lambda v: f"{v:.2f}")
    inst = h.get("inst")
    code = inst[1] if inst else h["symbol"]
    prov = h.get("provider", "")
    if prov == "upbit":
        src_url = f"https://upbit.com/exchange?code=CRIX.UPBIT.KRW-{str(code).upper()}"
    elif prov == "binance":
        src_url = f"https://www.binance.com/en/trade/{str(code).upper()}_USDT"
    elif ccy == "KRW":
        src_url = f"https://m.stock.naver.com/domestic/stock/{code}/total"
    else:
        src_url = f"https://stockanalysis.com/stocks/{str(code).lower()}/"
    params = dict(
        asset=f"{h['symbol']} ({code})" if code != h["symbol"] else h["symbol"],
        currency=ccy,
        price_source=src_url,
    )
    if h.get("quote") and h["quote"]["ccy"] == ccy:
        px = float(h["quote"]["price"])
        params.update(entry=fmt(px), bear=fmt(px * 0.90), base=fmt(px * 1.26), bull=fmt(px * 1.48),
                      price_source=h["quote"]["source"])
    return e(base + "/research?" + urlencode(params) + "#create")


def _market_clock(venue, now, windows):
    market = "KR" if venue == "KRX" else "US" if venue in market_prices.AMERICA else None
    if market:
        day, active = windows[market]
        zone = intel.KST if market == "KR" else ZoneInfo("America/New_York")
        close = datetime.combine(date.fromisoformat(day), discovery._session_hours(market, day)[1], zone)
        return market, day, active, close
    close = now.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return None, (close.date() - timedelta(days=1)).isoformat(), None, close


def _cockpit_price(db, key, qb, now, windows, *, completed_only=False):
    if not key:
        return None
    venue, symbol, ccy = key
    market, day, active, end = _market_clock(venue, now, windows)
    if completed_only:
        active = None
    quote_venue = "binance" if venue == "BINANCE_B" else venue
    raw = next((r for r in qb.index.get(normalize(symbol), ())
                if (r["venue"], r["symbol"], r["currency"]) == (quote_venue, symbol, ccy)), None)
    if market:
        candidates = [raw] if raw else []
        if not active and db and db.execute("SELECT 1 FROM sqlite_master WHERE name='session_close'").fetchone():
            close = db.execute("""SELECT closing AS price,source_at AS at,feed,seen
                    FROM session_close WHERE (venue,symbol,currency,day)=(?,?,?,?)""", (*key, day)).fetchone()
            if close:
                candidates.append(dict(close, session="CLOSE", page=1))
        for candidate in candidates:
            if not crash_risk._equity_trade(candidate, key, market, now, day, active):
                continue
            at = datetime.fromisoformat(candidate["at"])
            delay = crash_risk._number(candidate.get("delay") or 0)
            if not active or (delay is not None and 0 <= delay <= 30 and
                              now - at <= timedelta(minutes=4 + float(delay))):
                return dict(price=Decimal(candidate["price"]), ccy=ccy, at=candidate["at"],
                            source=market_prices.origin(candidate["feed"], candidate.get("page", 1)),
                            basis="정규장 체결" if active else "완료 종가")
        if active:
            return None
    else:
        allowed = {"upbit": ("upbit", "upbit_stream", "upbit_sample"), "binance": ("binance", "binance_stream"),
                   "KRAKEN_X": ("kraken_x",), "BINANCE_B": ("binance", "binance_stream",)}
        if venue not in allowed:
            return None
        if not completed_only and raw and raw.get("feed") in allowed[venue]:
            at, seen = (crash_risk._observed(raw.get(k), now) for k in ("at", "seen"))
            price = crash_risk._number(raw.get("price"))
            if at and seen and now - timedelta(minutes=4) <= at <= seen and price and price > 0:
                return dict(price=price, ccy=ccy, at=raw["at"],
                            source=market_prices.origin(raw["feed"], raw.get("page", 1)), basis="거래소 시세")
        # A continuously traded token needs a current quote for today's decision.
        if not completed_only:
            return None
    if db:
        for bar in db.execute(f"""SELECT closing,source,seen FROM price_bar WHERE
                (venue,symbol,currency,day)=(?,?,?,?) AND {price_history.VENUE_BARS} ORDER BY seen DESC""",
                (*key, day)):
            seen = crash_risk._observed(bar["seen"], now)
            price = crash_risk._number(bar["closing"])
            if seen and end <= seen and bar["source"].startswith("https://") and price and price > 0:
                return dict(price=price, ccy=ccy, at=day, source=bar["source"],
                            basis="완료 종가" if market else "UTC 완료 일봉 종가")
    return None


def _tech_snapshot(db, key, now, windows):
    if db is None or not key or key[0] not in ("KRX", *market_prices.AMERICA, "BINANCE_B", "KRAKEN_X", "upbit", "binance"):
        return None
    rows, source = price_history.series(db, key)
    market, day, _, end = _market_clock(key[0], now, windows)
    rows = [r for r in rows if r["day"] <= day and crash_risk._observed(r["seen"], now)]
    if (not source or not source.startswith("https://") or not rows or rows[-1]["day"] != day
            or crash_risk._observed(rows[-1]["seen"], now) < end):
        return None
    series = []
    expected = date.fromisoformat(day)
    for row in reversed(rows[-60:]):
        if row["day"] != expected.isoformat():
            break
        price = crash_risk._number(row["closing"])
        if not price or price <= 0 or not isfinite(float(price)):
            break
        series.append(float(price))
        expected -= timedelta(days=1)
        while market and not market_review.is_session_day(market, expected):
            expected -= timedelta(days=1)
    series.reverse()
    if len(series) < 20:
        return None
    cur = series[-1]
    ma20 = sum(series[-20:]) / 20
    ma60 = sum(series[-60:]) / 60 if len(series) >= 60 else None
    diffs = [b - a for a, b in zip(series[-15:], series[-14:])]
    up = sum(d for d in diffs if d > 0)
    dn = sum(-d for d in diffs if d < 0)
    rsi = 100.0 * up / (up + dn) if up + dn else 50.0
    pct20 = (cur / ma20 - 1) * 100
    pct60 = (cur / ma60 - 1) * 100 if ma60 else None
    dd60 = (cur / max(series) - 1) * 100 if len(series) == 60 else None
    if ma60 and cur >= ma20 and cur >= ma60:
        label = "상승 추세 안착 (20·60일선 위)"
    elif cur >= ma20:
        label = f"단기 반등 전환 (20일선 +{pct20:.1f}% 위)"
    elif rsi is not None and rsi <= 33:
        label = f"심한 과매도 (RSI {rsi:.0f} · 반등 대기)"
    elif rsi is not None and rsi <= 50:
        label = f"바닥 반등 시도 (RSI {rsi:.0f} · 20일선 {pct20:+.1f}%)"
    else:
        label = f"추세선 아래 (20일선 {pct20:+.1f}%)"
    return dict(day=day, source=source, ccy=key[2], cur=cur, ma20=ma20, ma60=ma60,
                pct20=pct20, pct60=pct60, dd60=dd60, rsi=rsi, label=label)


def _us_session(now):
    zone = ZoneInfo("America/New_York")
    day = now.astimezone(zone).date()
    while True:
        opening, closing = discovery._session_hours("US", day.isoformat())
        end = datetime.combine(day, closing, zone)
        if market_review.is_session_day("US", day) and now < end:
            return datetime.combine(day, opening, zone).astimezone(intel.KST), end.astimezone(intel.KST)
        day += timedelta(days=1)


def action_cockpit(directory, package, base, quote_book=None, accounts=None, *, limits=None, now=None):
    """Plain-Korean loss post-mortem, market/technical verdict, and per-holding action table."""
    if package is None and directory is None and accounts is None:
        return ""
    now = now or datetime.now(intel.KST)
    windows = {m: discovery.price_window(m, now) for m in ("US", "KR")}
    qb = quote_book if quote_book is not None else live_valuation.read(package)
    accs = accounts if accounts is not None else portfolio_accounts(directory, package, include_pnl=True, quote_book=qb)
    if not any(a.get("marks") for a in accs):
        return '<div id="action-cockpit" data-watch></div>'

    if limits is None:
        limits = crash_risk.cash_limits(directory, package, accs, qb, now=now)
    us_open, us_close = _us_session(now)
    cash_ready = limits["cash_floor"] in ("충족", "미달")
    currency_totals = limits["currency_totals"]

    # Match a registered name or explicit instrument identifier before repricing.
    idea_map = {}
    for row in book.entries(package):
        if row["result"]:
            continue
        a = row["a"]
        info = dict(a=a, due=row["due"])
        idea_map[normalize(a["asset"]).replace(" ", "")] = info
        base_tok = normalize(a["asset"].split("·")[0].split("(")[0]).replace(" ", "")
        if base_tok:
            idea_map[base_tok] = info
        for ex_hit in re.findall(r"(?:NASDAQ|NYSE|AMEX|BINANCE|BINANCE_B|KRX):([0-9A-Z.\-]{1,10})", a["asset"].upper()):
            idea_map[ex_hit] = info
        for par_hit in re.findall(r"\(([0-9A-Z]{1,10})\)", a["asset"].upper()):
            idea_map[par_hit] = info
        url_code = re.search(r"(?:code=|/stock/|symbol=|/krx/)(\d{6})", a["price_source"])
        if url_code:
            idea_map[url_code.group(1)] = info

    ccy_totals = {}
    holdings = []
    with live_valuation.connection(package) as db:
        has_bars = bool(db and db.execute("SELECT 1 FROM sqlite_master WHERE name='price_bar'").fetchone())
        bars = db if has_bars else None
        kr_bench = _tech_snapshot(bars, ("KRX", "069500", "KRW"), now, windows)
        us_bench = _tech_snapshot(bars, ("AMEX", "SPY", "USD"), now, windows)
        for acc in accs:
            prov, alias = acc["provider"], acc["account"]
            for m in acc["marks"]:
                ccy = m["currency"]
                val = Decimal(m["value"]) if m["value"] is not None else None
                gain = Decimal(m["gain"]) if m.get("gain") is not None else None
                is_cash = m["symbol"].upper() in CASH_NAMES or m["state"].startswith("통화 잔액")
                bucket = ccy_totals.setdefault(ccy, dict(val=Decimal(0), net_gain=Decimal(0),
                                                         gross_loss=Decimal(0), losers=[], count=0))
                if val is not None:
                    bucket["val"] += val
                if is_cash:
                    continue
                bucket["count"] += 1
                if gain is not None:
                    bucket["net_gain"] += gain
                    if gain < 0:
                        bucket["gross_loss"] += -gain
                        bucket["losers"].append((gain, m["symbol"]))
                inst = m.get("instrument")
                hist_key = price_history.local_history_key(db if has_bars else None, prov, m) if has_bars else inst
                if not hist_key:
                    raw = qb.match(prov, m["symbol"], ccy, m.get("direct_ids", ()))
                    if raw:
                        hist_key = (raw["venue"], raw["symbol"], raw["currency"])
                quote = _cockpit_price(bars, hist_key, qb, now, windows)
                last_close = (_cockpit_price(bars, hist_key, qb, now, windows, completed_only=True)
                              if not quote and bars else None)
                tech = _tech_snapshot(bars, hist_key, now, windows)
                matched_idea = None
                for k_try in (
                    inst[1].upper() if inst else "",
                    normalize(m["symbol"]).replace(" ", ""),
                    m["symbol"].strip().upper(),
                ):
                    if k_try and k_try in idea_map:
                        matched_idea = idea_map[k_try]
                        break
                registered = matched_idea is not None
                hold_reason = ""
                if matched_idea and matched_idea["due"] < now.astimezone(intel.KST).date().isoformat():
                    hold_reason = "가설 재검토 기한 경과 · " + matched_idea["due"]
                elif not quote:
                    hold_reason = "최신 체결가 갱신 대기" if last_close else "현재 시세·완료 종가 확인 대기"
                elif matched_idea and matched_idea["a"]["currency"] != quote["ccy"]:
                    hold_reason = "시세·평가·가설 통화 대조 필요"
                if matched_idea and not hold_reason:
                    scenario = dict(matched_idea["a"], entry=str(quote["price"]))
                    matched_idea = dict(matched_idea, m=book.metrics(scenario))
                else:
                    matched_idea = None
                qty = Decimal(m["qty"])
                cost_unit = ((val - gain) / qty) if (val is not None and gain is not None and qty > 0) else None
                holdings.append(dict(
                    provider=prov, alias=alias, symbol=m["symbol"], ccy=ccy,
                    price=m["price"], val=val, gain=gain, rate=m.get("rate"),
                    weight=m.get("weight_pct"), breakeven=cost_unit,
                    idea=matched_idea, tech=tech, inst=inst, quote=quote, last_close=last_close,
                    hold_reason=hold_reason, registered=registered,
                    mark_at=m.get("at") or acc.get("as_of"),
                ))

    if not holdings:
        return '<div id="action-cockpit" data-watch></div>'

    # Multi-account & US-stock + Binance-RWA canonical duplicate map
    dup_map = {}
    for h in holdings:
        dkey = (h["ccy"], live_panel._canonical_symbol(h["provider"], h["symbol"]))
        dentry = dup_map.setdefault(dkey, dict(accs=set(), val=Decimal(0), has_rwa=False))
        dentry["accs"].add((h["provider"], h["alias"]))
        if h["provider"] == "binance" and h["symbol"].strip().upper() in BSTOCKS:
            dentry["has_rwa"] = True
        if h["val"] is not None:
            dentry["val"] += h["val"]

    # Build Box 1: Plain-Korean Loss Root-Cause Post-Mortem
    loss_bullets = []
    for ccy, b in sorted(ccy_totals.items()):
        if b["val"] <= 0:
            continue
        rec_pct = (max(-b["net_gain"], Decimal(0)) / b["val"] * 100) if b["val"] > 0 else Decimal(0)
        top_losers = sorted(b["losers"], key=lambda x: x[0])[:3]
        if top_losers and b["gross_loss"] > 0:
            top_share = sum(-g for g, _ in top_losers) / b["gross_loss"] * 100
            names = ", ".join(e(s) for _, s in top_losers)
            loss_bullets.append(
                f"<li><b>{e(ccy)} 계좌 현황:</b> 순평가손익 <b>{_fmt_num(b['net_gain'], ccy)} {e(ccy)}</b>{_kor_unit(b['net_gain'], ccy)} "
                f"(저장된 평가액 기준 원금 복구에 필요한 수익 <b>+{rec_pct:.1f}%</b>) · "
                f"전체 손실의 <b>{top_share:.0f}%</b>가 <b>{names}</b>에서 발생했습니다.</li>"
            )
        else:
            loss_bullets.append(
                f"<li><b>{e(ccy)} 계좌 현황:</b> 보유 {b['count']}개 행</li>"
            )
    loss_bullets.append(
        "<li>손실 원인을 검토할 때에는 하락 이전의 원장과 당시 확인할 수 있었던 경보를 대조합니다.</li>"
    )

    # Build Box 2: Whole-Market & Technical Analysis Verdict
    tech_bullets = []
    if kr_bench:
        kr_phase = ("상승 추세 전환 (2단계)" if (kr_bench["ma60"] and kr_bench["cur"] >= kr_bench["ma60"])
                    else "바닥 반등 시도 중 · 아직 추세선 아래 (1단계 방어·압축 구간)")
        tech_bullets.append(
            f"<li><b>한국 시장 차트(KODEX 200 기준):</b> <b>{kr_phase}</b> · "
            f'<abbr title="최근 20거래일 평균 주가(단기 추세선)">20일선</abbr> 대비 <b>{kr_bench["pct20"]:+.1f}%</b>'
            + (f', <abbr title="최근 60거래일 평균 주가(중기 수급선)">60일선</abbr> 대비 <b>{kr_bench["pct60"]:+.1f}%</b>' if kr_bench["pct60"] is not None else "")
            + (f', <abbr title="0~100 단기 과열·침체 지표 (30 이하 과매도, 70 이상 과열)">RSI</abbr> <b>{kr_bench["rsi"]:.0f}</b>' if kr_bench["rsi"] is not None else "")
            + f' · 완료일 {e(kr_bench["day"])} · <a href="{e(kr_bench["source"])}">일봉 원천</a></li>'
        )
    else:
        tech_bullets.append("<li>한국 지수 완료 일봉과 이동평균선을 확인하는 중입니다.</li>")
    if us_bench:
        tech_bullets.append(
            f'<li><b>미국 시장 차트(SPY 기준):</b> <abbr title="최근 20거래일 평균 주가">20일선</abbr> 대비 <b>{us_bench["pct20"]:+.1f}%</b>'
            + (f', <abbr title="0~100 단기 과열·침체 지표">RSI</abbr> <b>{us_bench["rsi"]:.0f}</b>' if us_bench["rsi"] is not None else "")
            + f' · 완료일 {e(us_bench["day"])} · <a href="{e(us_bench["source"])}">일봉 원천</a></li>'
        )

    # Classify each holding into unmistakable action buckets (Core / Semi-Core Hold / Priority Trim / Watch)
    rows_html = []
    counts = {"core": 0, "semicore": 0, "trim": 0, "watch": 0}
    trim_general_krw = Decimal(0)
    trim_sheltered_krw = Decimal(0)

    def _is_semicore(idea_obj):
        if not idea_obj or idea_obj["m"]["qualifies"]:
            return False
        mi = idea_obj["m"]
        return mi["expected"] >= Decimal("20") and mi["margin"] >= Decimal("15")

    def _is_trend_hold(idea_obj, tech_obj):
        """US 11/27 Post-Mortem Patch (Mistake #3): Never dump 20D/60D bull-aligned winners into Priority Trim solely due to backward-looking safety-margin compression."""
        if not idea_obj or idea_obj["m"]["qualifies"] or _is_semicore(idea_obj) or not tech_obj:
            return False
        ma60 = tech_obj.get("ma60")
        rsi_v = tech_obj.get("rsi")
        return bool(
            ma60
            and tech_obj["cur"] >= tech_obj["ma20"]
            and tech_obj["cur"] >= ma60
            and (rsi_v is None or rsi_v < 78.0)
        )

    def sort_key(h):
        if h["idea"] and h["idea"]["m"]["qualifies"]:
            tier = 0
        elif _is_semicore(h["idea"]) or _is_trend_hold(h["idea"], h["tech"]):
            tier = 1
        elif h["idea"] and not h["idea"]["m"]["qualifies"]:
            tier = 2
        elif h["ccy"] == "KRW":
            tier = 3
        else:
            tier = 4
        loss_rank = float(h["gain"]) if h["gain"] is not None else 0.0
        return (tier, loss_rank, h["symbol"])

    for h in sorted(holdings, key=sort_key):
        idea, tech, ccy = h["idea"], h["tech"], h["ccy"]
        sheltered = _is_tax_sheltered(h["alias"])
        sym_up = h["symbol"].strip().upper()
        is_rwa = h["provider"] == "binance" and sym_up in BSTOCKS
        dkey = (ccy, live_panel._canonical_symbol(h["provider"], h["symbol"]))
        dup = dup_map.get(dkey)
        dup_lbl = "본주+RWA 합산" if (dup and dup["has_rwa"]) else "다계좌"
        dup_badge = (
            f'<br><small class="badge-muted">{dup_lbl} {len(dup["accs"])}곳 합산 {_fmt_num(dup["val"], ccy)} {e(ccy)}</small>'
            if dup and len(dup["accs"]) >= 2
            else ""
        )
        rwa_badge = ""
        rwa_tip = ""
        if is_rwa:
            rwa_badge = ' <span class="badge-info">미국주식 RWA 토큰</span>'
            under = "BRK-B" if sym_up == "BRKBB" else sym_up[:-1]
            base_row = qb.match("kis", under, "USD", (f"stock:US:{under}",))
            underlying = _cockpit_price(None, (base_row["venue"], under, "USD"), qb, now, windows) if base_row else None
            token = h["quote"]
            if token and underlying:
                fx = (Decimal(1) if token["ccy"] == "USD" else
                      crash_risk._conversion(qb.usdt_usd, now - timedelta(minutes=4), now)
                      if token["ccy"] == "USDT" else None)
                if fx:
                    peg = (token["price"] * fx / underlying["price"] - 1) * 100
                    rwa_badge += f' <span class="badge-info">본주 {e(underlying["basis"])} 대비 {peg:+.2f}%</span>'
                    rwa_tip = f' 본주 기준 {e(stamp(underlying["at"]))} · <a href="{e(underlying["source"])}">원천</a>.'
        shelter_badge = ' <span class="badge-info">절세계좌 보호</span>' if sheltered else ""
        extra_badges = shelter_badge + rwa_badge
        gross = ccy_totals.get(ccy, {}).get("gross_loss", Decimal(0))
        loss_share = (f" · 손실비중 {(-h['gain'] / gross * 100):.0f}%"
                      if h["gain"] is not None and h["gain"] < 0 and gross > 0 else "")
        trim_for_cash = False
        if h["hold_reason"]:
            counts["watch"] += 1
            label = h["hold_reason"]
            guide = ("최신 체결가로 현재 가격을 확인하세요."
                     if label == "최신 체결가 갱신 대기" else "오늘 수치 판단 보류.")
            if not h["registered"]:
                guide += (" 가설 미등록 주요 보유주 · 검증 시급." if h.get("weight") is not None
                          and Decimal(h["weight"]) >= 10 else " 가설 미등록.")
                guide += f' <a class="chip" href="{_holding_prefill_href(base, h)}">원클릭 가설 검증 채우기 →</a>'
            badge = f'<span class="badge-info">{e(label)}</span>' + extra_badges
        elif not cash_ready:
            if idea:
                if idea["m"]["qualifies"]:
                    group, label = "core", "등록 가설 · 3관문 충족"
                elif _is_semicore(idea) or _is_trend_hold(idea, tech):
                    group, label = "semicore", "등록 가설 · 준코어·추세 검토"
                else:
                    group, label = "watch", "등록 가설 검토"
                counts[group] += 1
                badge = f'<span class="badge-info">{label}</span>' + extra_badges
                guide = (f"확인 시세 기준 기대수익 {idea['m']['expected']:+.1f}% · "
                         f"안전마진 {idea['m']['margin']:.1f}%. 현재 차트와 철회 조건을 대조하세요.")
            else:
                counts["watch"] += 1
                label = ("가설 미등록 주요 보유주 · 검증 시급"
                         if h.get("weight") is not None and Decimal(h["weight"]) >= 10 else "가설 미등록")
                badge = f'<span class="badge-info">{label}</span>' + extra_badges
                guide = "목표가와 가설을 철회할 조건을 확인하세요."
                if h.get("price") is not None:
                    guide += f' <a class="chip" href="{_holding_prefill_href(base, h)}">원클릭 가설 검증 채우기 →</a>'
        elif idea and idea["m"]["qualifies"]:
            counts["core"] += 1
            badge = '<span class="badge-pass">1순위 · 핵심 집중·보유</span>' + extra_badges
            m_info, a_info = idea["m"], idea["a"]
            native = a_info["currency"]
            close_slot = f"마감 20분 전({us_close - timedelta(minutes=20):%H:%M} KST)" if ccy == "USD" else "15:15 종가"
            open_avoid = f"개장 첫 30분({us_open:%H:%M}~{us_open + timedelta(minutes=30):%H:%M} KST) 호가 왜곡" if ccy == "USD" else "장초반 급등"
            pullback_note = (
                f"20일선({_fmt_num(tech['ma20'], tech['ccy'])} {e(tech['ccy'])}) 눌림(60%) 또는 수급 확인 {close_slot} 선발교체(40%)"
                if tech else f"{close_slot} 수급 확인 또는 눌림목"
            )
            dup_rwa_note = (
                " 단, 증권사 미국 본주와 기초자산이 중복된 상태이므로 추가 집중은 수수료·수탁 측면에서 본주 계좌로 일원화하고 RWA 비중 확대를 자제하세요."
                if (is_rwa and dup and len(dup["accs"]) >= 2) else ""
            )
            guide = (
                f"<b>팔지 말고 집중할 대장주.</b> 내재가치({_fmt_num(a_info['base'], native)} {e(native)}) 대비 저평가"
                f"(기대수익 <b>{m_info['expected']:+.1f}%</b>, "
                f'<abbr title="내재가치 대비 현재 주가 할인율(20% 이상 권장)">안전마진</abbr> {m_info["margin"]:.0f}%). '
                f"{open_avoid} 추격만 피하고, 비핵심주 정리 자금으로 {pullback_note}로 모아 수익을 극대화하세요."
                + dup_rwa_note + rwa_tip
            )
        elif _is_semicore(idea):
            counts["semicore"] += 1
            badge = '<span class="badge-info">준코어 · 반등 추세 유예</span>' + extra_badges
            m_info, a_info = idea["m"], idea["a"]
            native = a_info["currency"]
            if tech:
                res_note = (
                    f"20일선({_fmt_num(tech['ma20'], tech['ccy'])} {e(tech['ccy'])}) 저항 구간"
                    if tech["cur"] < tech["ma20"]
                    else f"20일선({_fmt_num(tech['ma20'], tech['ccy'])} {e(tech['ccy'])}) 지지 유지 · 직전 고점 저항 구간"
                )
            else:
                res_note = "단기 목표 저항 구간"
            guide = (
                f"<b>성급한 조기 매도 금지(11/27 복기 보정).</b> 기대수익(<b>{m_info['expected']:+.1f}%</b>)은 높으나 "
                f"최근 급락 변동성 할인 때문에 안전마진({m_info['margin']:.1f}% vs 기준 20%)만 소폭 미달한 낙폭과대 탄력주입니다. "
                f"수급 유입 시 강한 반등 탄력이 나오므로 2순위 약세주보다 뒤로 미루고, {res_note} 도달 시에만 일부 현금화·실적 목표가 재산정을 진행하세요."
                + rwa_tip
            )
        elif _is_trend_hold(idea, tech):
            counts["semicore"] += 1
            badge = '<span class="badge-pass">추세 보유 · 20일선 트레일링</span>' + extra_badges
            m_info, a_info = idea["m"], idea["a"]
            native = a_info["currency"]
            guide = (
                f"<b>달리는 정배열 승자 조기 매도 금지(11/27 미국장 오답노트 보정).</b> "
                f"확인 시세 기준 안전마진({m_info['margin']:.1f}%)은 주가 상승으로 낮아졌으나, 현재 <b>20일선({_fmt_num(tech['ma20'], tech['ccy'])} {e(tech['ccy'])})과 "
                f"60일선({_fmt_num(tech['ma60'], tech['ccy'])} {e(tech['ccy'])}) 위 정배열 상승 추세</b>를 유지 중인 강세 보유주입니다. "
                "성급히 2순위 현금화 대상으로 팔지 말고 20일선 종가 이탈 전까지 추세 수익을 끝까지 보유하세요."
                + rwa_tip
            )
        elif idea and not idea["m"]["qualifies"]:
            trim_for_cash = True
            counts["trim"] += 1
            badge = '<span class="badge-warn">2순위 · 최우선 현금화</span>' + extra_badges
            m_info, a_info = idea["m"], idea["a"]
            native = a_info["currency"]
            tax_tip = (
                " <b>(절세계좌 유의: 계좌 밖 인출 시 비과세 한도가 줄어드니 출금 대신 계좌 내 핵심주·지수ETF로 교체하세요.)</b>"
                if sheltered else ""
            )
            timing_rule = (
                "신규 추격 매수·패닉 손절은 개장 첫 30분 금지하되, <b>보유 비핵심주의 목표 지정가 매도(전일비 +1.5%↑ 갭업 Limit Ask)는 시초 갭업 유동성에 선제 게시</b>하거나 장 중반 반등 구간에 분할 매도해, 기대값이 더 높은 교체 후보 자금으로 돌리세요(11/27 미국장 오답노트 반영)."
                if ccy == "USD"
                else "장 초반(09:00~09:30) 흔들기는 피하되, 반등일 오후장 또는 외인 수급 가속 시 <b>15:10~15:20 마감 동시호가</b>에 우선 매도해 1순위 대장주 등 기대값이 더 높은 교체 후보 자금으로 돌리세요."
            )
            guide = (
                f"<b>현금 버퍼 최우선 재원.</b> 기준 내재가치({_fmt_num(a_info['base'], native)} {e(native)}) 대비 기대수익({m_info['expected']:+.1f}%)·"
                f"안전마진({m_info['margin']:.1f}%)이 모두 낮고 시장 반등 대비 탄력도 약합니다. "
                + timing_rule + tax_tip + rwa_tip
            )
        elif ccy == "KRW":
            counts["trim"] += 1
            w_dec = Decimal(h["weight"]) if h.get("weight") is not None else Decimal(0)
            prefill_btn = (
                f' <a class="chip" href="{_holding_prefill_href(base, h)}">원클릭 가설 검증 채우기 →</a>'
                if h.get("price") is not None
                else ""
            )
            if w_dec >= Decimal(10):
                badge = '<span class="badge-warn">가설 미등록 주요 보유주 · 검증 시급</span>' + shelter_badge
                guide = (
                    f"계좌 비중 <b>{w_dec:.1f}%</b>를 차지하는 주요 보유주이나 아직 3관문 내재가치 시나리오가 등록되지 않았습니다. "
                    "막연한 보유나 감정적 손절 대신 목표가·철회 조건부터 검증한 뒤 핵심 유지 또는 반등 축소를 결정하세요."
                    + prefill_btn
                )
            else:
                trim_for_cash = h.get("weight") is not None
                badge = '<span class="badge-warn">비중 점검 · 반등 시 축소 검토</span>' + shelter_badge
                ma_txt = f"20일선({_fmt_num(tech['ma20'], tech['ccy'])} {e(tech['ccy'])}) 부근 반등 시 " if tech else "장중 반등 시 "
                tax_tip = " 절세계좌이므로 출금 대신 계좌 내 핵심주 교체가 유리합니다." if sheltered else ""
                guide = (
                    f"핵심 3관문 미확정 소액·분산 종목입니다. 계좌 압축을 위해 {ma_txt}정리하여 "
                    "현금 버퍼 및 1순위 핵심주로 일원화하는 것이 복구에 유리합니다."
                    + tax_tip + prefill_btn
                )
        else:
            counts["watch"] += 1
            badge = '<span class="badge-info">해외·코인 · 추세 확인</span>' + shelter_badge
            us_prefill = (
                f' <a class="chip" href="{_holding_prefill_href(base, h)}">USD 가설 검증 채우기 →</a>'
                if (ccy == "USD" and h["provider"] not in store.CRYPTO and h.get("price") is not None)
                else ""
            )
            if tech:
                guide = (
                    f"{e(tech['label'])}. 20일 평균선({_fmt_num(tech['ma20'], tech['ccy'])} {e(tech['ccy'])}) 회복 전까지 성급한 물타기를 멈추고, "
                    "시초 30분 변동성 진정 및 20일선 안착 확인 후 비중을 결정하세요."
                    + us_prefill
                )
            else:
                guide = "변동성이 큰 해외·디지털 자산입니다. 추가 물타기 없이 현 비중 내에서 추세 회복을 먼저 확인하세요." + us_prefill

        if trim_for_cash and ccy == "KRW" and h["val"] is not None:
            if sheltered:
                trim_sheltered_krw += h["val"]
            else:
                trim_general_krw += h["val"]

        quote = h["quote"] or h["last_close"]
        if quote:
            reference = "참고 · 직전 " if h["last_close"] else ""
            cur_vs_be = (f'{reference}{e(quote["basis"])} {_fmt_num(quote["price"], quote["ccy"])} {e(quote["ccy"])}'
                         f'<br><small>{e(stamp(quote["at"]))} · <a href="{e(quote["source"])}">원천</a></small>')
        else:
            cur_vs_be = "시세 미확인"
        cur_vs_be += f"<br><small>본전 {_fmt_num(h['breakeven'], ccy)} {e(ccy)}</small>"
        pnl_txt = (f"<b>{_fmt_num(h['gain'], ccy)}</b> {e(ccy)}{_kor_unit(h['gain'], ccy)}<br>"
                   f"<small>{h['rate']:+.1f}%{loss_share}</small>"
                   if h["gain"] is not None and h["rate"] is not None
                   else f"{_fmt_num(h['gain'], ccy)} {e(ccy)}")
        pnl_txt += f'<br><small>저장 평가 기준 {e(stamp(h["mark_at"]))}</small>'
        tech_txt = "<small>최근 완료 거래일의 연속 일봉 미확인</small>"
        if tech:
            drawdown = f" · 60일 고점 대비 {tech['dd60']:+.1f}%" if tech["dd60"] is not None else ""
            tech_txt = (f'{e(tech["label"])}<br><small>완료일 {e(tech["day"])} · {e(tech["ccy"])}'
                        f' · <a href="{e(tech["source"])}">일봉 원천</a>{drawdown}</small>')
        rows_html.append(
            f"<tr><td>{badge}</td>"
            f"<td><b>{e(h['symbol'])}</b><br><small>{e(store.PROVIDERS[h['provider']])} · {e(h['alias'])}</small>{dup_badge}</td>"
            f"<td class='num'>{cur_vs_be}</td>"
            f"<td class='num'>{pnl_txt}</td>"
            f"<td>{tech_txt}</td>"
            f"<td class='cockpit-why'>{guide}</td></tr>"
        )

    if cash_ready:
        total, cash = limits["total_krw"], limits["cash_krw"]
        difference = cash - total * Decimal(crash_risk.CASH_FLOOR_PCT) / 100
        label = "하한까지 부족액" if difference < 0 else "하한 대비 여유액"
        cash_summary = (
            f"평가자산의 법정통화 현금 <b>{cash / total * 100:.1f}%</b> · "
            f"원화 환산 {label} <b>{_fmt_num(abs(difference), 'KRW')}원</b>"
        )
        if trim_general_krw or trim_sheltered_krw:
            projected_difference = difference + trim_general_krw
            projected_label = "예상 부족액" if projected_difference < 0 else "예상 여유액"
            cash_summary += (
                f"<br><small>원화 축소 후보 전량 정리 가정 · 일반계좌 평가액 "
                f"{_fmt_num(trim_general_krw, 'KRW')}원 · 전체 현금 하한 대비 {projected_label} "
                f"{_fmt_num(abs(projected_difference), 'KRW')}원. 거래비용·세금·체결가는 미반영입니다."
                f" 절세계좌 내 재배치 검토액 {_fmt_num(trim_sheltered_krw, 'KRW')}원은 별도입니다.</small>"
            )
    else:
        cash_summary = e(" · ".join(limits["reasons"]) or "원장과 평가 근거를 확인하세요.")
    rebalance_html = (
        f'<div class="rebalance-bar" id="cockpit-cash"><b>전체 포트폴리오 현금 하한({crash_risk.CASH_FLOOR_PCT}%) · '
        f'{e(limits["cash_floor"])}</b> · {e(limits["mode"])}<br>{cash_summary}'
        f'<br><small>점검 {e(limits["checked"])} · <a href="{e(base)}/risks">한도 점검 근거</a></small></div>'
    )

    # US Evening Session Readiness Banner (live 24/7 xStocks lead indicators + single-stock token noise filter)
    us_b = ccy_totals.get("USD")
    lead_parts = []
    gap_map = {}
    for x_sym, base_sym, lbl in (("SPYX", "SPY", "S&P500 선행(SPYx)"), ("QQQX", "QQQ", "나스닥100 선행(QQQx)"), ("NVDAX", "NVDA", "엔비디아 선행(NVDAx)")):
        xr = _cockpit_price(None, ("KRAKEN_X", x_sym, "USD"), qb, now, windows)
        br = qb.match("kis", base_sym, "USD", (f"stock:US:{base_sym}",))
        underlying = _cockpit_price(None, (br["venue"], base_sym, "USD"), qb, now, windows) if br else None
        if xr and underlying and underlying["basis"] == "완료 종가":
            xp, bp = xr["price"], underlying["price"]
            gap = (xp / bp - 1) * 100
            gap_map[x_sym] = gap
            lead_parts.append(f'{lbl} <b>${xp:,.2f}</b> ({gap:+.2f}%) · <a href="{e(xr["source"])}">'
                              f'{e(stamp(xr["at"]))}</a> / <a href="{e(underlying["source"])}">'
                              f'본주 {e(stamp(underlying["at"]))}</a>')
    if us_b or lead_parts:
        tag = "조기폐장" if us_close - us_open < timedelta(hours=6) else "마감"
        session_tag = f"{us_open:%m/%d %H:%M} 개장 ~ {us_close:%m/%d %H:%M} {tag} (KST)"
        usd_cash_txt = ""
        usd = currency_totals.get("USD")
        if cash_ready and usd and usd["total"] > 0:
            usd_cash_txt = f" · 달러 평가분의 법정통화 현금 <b>${_fmt_num(usd['cash'], 'USD')}</b>"
        idx_gap = max(abs(gap_map.get("SPYX", Decimal(0))), abs(gap_map.get("QQQX", Decimal(0))))
        nvda_gap = abs(gap_map.get("NVDAX", Decimal(0)))
        token_noise_warn = (
            ' <span class="badge-warn">개별토큰 과열착시 주의 (지수괴리 대비 과장 · 시가 음봉 경계)</span>'
            if {"SPYX", "QQQX"} <= gap_map.keys() and nvda_gap >= Decimal("2.5") and nvda_gap > idx_gap * Decimal("1.35")
            else ""
        )
        lead_line = (("24시간 토큰주가 직전 종가 대비 · " + " · ".join(lead_parts) + token_noise_warn) if lead_parts else "개장 전 선물·반도체(SOXX·NVDA) 호가 점검")
        rebalance_html += (
            '<div class="networth-banner">'
            f'<div><b>저녁 미국장 실전 준비 ({session_tag}):</b> {lead_line}{usd_cash_txt}</div>'
            f'<small><a href="{e(base)}/strategies#mistake-notes">미국장 오답노트</a></small></div>'
        )

    trim_title = "2순위 현금화 검토"
    trim_count = (str(counts["trim"]) + "개 보유 행" if cash_ready else
                  f'<a href="{e(base)}/risks#cash-statement">예수금 입력 후 판정</a>' if limits.get("cash_scenario")
                  else f'<a href="{e(base)}/risks">한도 근거 확인</a>')
    core_title = "1순위 핵심 집중·보유" if cash_ready else "등록 가설 · 3관문 충족"
    semicore_title = "준코어 · 반등 추세 유예" if cash_ready else "등록 가설 · 준코어·추세 검토"
    holding_count = len(holdings)
    return (
        '<section id="action-cockpit" data-watch class="cockpit">'
        '<div class="cockpit-head"><div><h2>한눈에 보는 내 계좌 손실 복기 &amp; 오늘 행동 답안지</h2>'
        '<small>어려운 용어 없이 · 평가손익과 시장 추세 · 현금 한도 · 보유 가설</small></div>'
        f'<a class="btn" href="{e(base)}/discover">내 포트폴리오 외 신규 대장주 발굴 보기 →</a></div>'
        + rebalance_html
        + '<div class="cockpit-grid">'
        '<article class="cockpit-box alert"><h3>1. 내 포트폴리오 손실 원인 복기</h3><ul>'
        + "".join(loss_bullets)
        + '</ul></article>'
        '<article class="cockpit-box"><h3>2. 시장 전체 &amp; 기술적 분석 결론</h3><ul>'
        + "".join(tech_bullets)
        + '</ul></article>'
        + visuals.donut_svg(
            "보유 행 분류 분포",
            [
                (core_title, 100 * counts["core"] / holding_count, "#0b5d46"),
                (semicore_title, 100 * counts["semicore"] / holding_count, "#2b5b84"),
                (trim_title, 100 * counts["trim"] / holding_count, "#b93829"),
                ("관찰·가설 점검", 100 * counts["watch"] / holding_count, "#c26a1b"),
            ],
            "총 행", str(holding_count),
        )
        + '</div>'
        '<div class="kpi-strip">'
        f'<div class="kpi-box pass"><small>{core_title}</small><strong>{counts["core"]}개 보유 행</strong></div>'
        f'<div class="kpi-box info"><small>{semicore_title}</small><strong>{counts["semicore"]}개 보유 행</strong></div>'
        f'<div class="kpi-box warn"><small>{trim_title}</small><strong>{trim_count}</strong></div>'
        f'<div class="kpi-box info"><small>관찰·가설 점검</small><strong>{counts["watch"]}개 보유 행</strong></div>'
        '</div>'
        '<details open><summary>3. 내 보유 전 종목 행동 지침표 (위에서부터 순서대로 대응하세요)</summary>'
        '<div class="comparison"><table class="cockpit-table"><thead><tr>'
        '<th>지금 할 행동</th><th>종목 · 계좌</th><th>현재가 / 본전단가</th><th>현재 평가손익</th>'
        '<th>기술적 차트 위치</th><th>왜 이렇게 해야 하나 &amp; 구체적 매매 타이밍</th>'
        '</tr></thead><tbody>'
        + "".join(rows_html)
        + '</tbody></table></div><small>직접 자동주문은 보류되어 있으며, 위 지침은 실시간 시세·일봉 기술적 지표·내재가치 시나리오를 결합한 로컬 의사결정 가이드입니다.</small></details>'
        '</section>'
    )


def manager_panel(package, base):
    today = datetime.now(intel.KST).date().isoformat()
    ideas = book.entries(package)
    pending = [row for row in ideas if not row["result"]]
    due = sum(row["due"] <= today for row in pending)
    qualifying = sum(book.metrics(row["a"])["qualifies"] for row in pending)
    return (f'<section><h2>오늘의 투자 검토</h2><p><a href="{e(base)}/research">가설 연구장</a>'
            f' · 평가일 도래 {due}건 · 추적 중 {len(pending)}건 (3관문 집중 후보 {qualifying}건) · 평가 완료 {len(ideas)-len(pending)}건</p>'
            f'<div class="chips"><a class="chip" href="{e(base)}/discover">신규 대장주 발굴 (6대 변수)</a>'
            f'<a class="chip" href="{e(base)}/contrarian">역발상·1종목 비대칭 설계</a>'
            f'<a class="chip" href="{e(base)}/strategies#mistake-notes">실전 투자 오답노트</a>'
            f'<a class="chip" href="{e(base)}/research">1. 시나리오·3관문 점검</a>'
            f'<a class="chip" href="{e(base)}/strategies">2. 4대 위기 백테스트·레짐 규칙</a>'
            f'<a class="chip" href="{e(base)}/quant">3. 종목별 변동성·차트 검증</a>'
            f'<a class="chip" href="{e(base)}/portfolio#stress">보유분 하방 스트레스</a>'
            f'<a class="chip" href="{e(base)}/portfolio#performance">입출금 조정 계좌 성과</a></div>'
            + feed_health(package) + "</section>")


def form(base, csrf, action, key):
    return (f'<form class="research-form" method="post" action="{e(base)}/desk/manager/{action}">'
            f'<input type="hidden" name="csrf" value="{e(csrf)}">'
            f'<input type="hidden" name="idea" value="{e(key)}">')


def instrument_id(quote):
    return "|".join(quote[k] for k in ("venue", "symbol", "currency"))


def instrument_label(quote):
    return f'{quote.get("name") or quote["symbol"]} ({quote["venue"]}:{quote["symbol"]}) · {quote["currency"]}'


def catalog(package):
    quotes = live_valuation.read(package)
    return {instrument_id(r): r for group in quotes.rows_by_venue.values() for r in group
            if (r.get("feed") in market_prices.SOURCES or r.get("feed") == "upbit_sample")
            and (crash_risk._number(r.get("price")) or 0) > 0}


def linked_quote(quotes, asset, currency):
    if not asset or not currency:
        return None
    identity = re.search(r"\(([^():|]+):([^():|]+)\)(?: · [A-Z]{3,5})?$", asset)
    if identity:
        return quotes.get("|".join((*identity.groups(), currency)))
    matches = [r for r in quotes.values() if r["currency"] == currency and
               asset in (instrument_label(r), r["symbol"], r.get("name"),
                         f'{r.get("name")} ({r["symbol"]})', f'{r.get("name")} ({r["venue"]}:{r["symbol"]})')]
    return matches[0] if len(matches) == 1 else None


def hidden_values(fields):
    return "".join(f'<input type="hidden" name="{e(k)}" value="{e(str(v))}">' for k, v in fields.items())


def new_form(ledger, base, csrf, query=None, package=None, quotes=None, history=()):
    q = query or {}
    quotes = catalog(package) if quotes is None else quotes
    target = (quotes.get(q["instrument"]) if "instrument" in q else
              linked_quote(quotes, q.get("asset", ""), q.get("currency", "")))
    picker = chat_page.selection
    target_key = instrument_id(target) if target else ""
    venues = sorted({r["venue"] for r in quotes.values()})
    venue = q.get("venue") or (target["venue"] if target else "")
    if venue not in venues:
        venue = ""
    selector = ('<form action="#create">' + hidden_values({"open": "create"})
                + picker("venue", "거래소", ((v, v) for v in venues), venue, prompt="거래소 선택")
                + '<button>종목 목록 보기</button></form>')
    if not quotes:
        selector += "<p>선택할 공개 시세가 없습니다.</p>"
    if venue:
        options = sorted(((k, instrument_label(r)) for k, r in quotes.items() if r["venue"] == venue),
                         key=lambda pair: pair[1])
        selector += ('<form action="#create">' + hidden_values({"open": "create", "venue": venue})
                     + picker("instrument", "분석 종목", options, target_key, prompt="종목 선택")
                     + '<button>종목 불러오기</button></form>')
    if not target or target["venue"] != venue:
        preview = ""
        if all(q.get(k) for k in ("entry", "bear", "base", "bull")):
            try:
                scenario = dict(q, fees=q.get("fees", "0"), slip=q.get("slip", "0"))
                preview = (f'<h3>{e(q.get("asset", ""))} · 자동 채움 시나리오 3관문 사전 시뮬레이션</h3>'
                           + gate_cards(book.metrics(scenario)))
            except (ValueError, ArithmeticError):
                pass
        return selector + preview + "<p>저장된 시세에서 분석 종목을 선택하세요.</p>"
    ccy = target["currency"]
    at = datetime.fromisoformat(target["at"])
    bench_options = sorted(((k, instrument_label(r)) for k, r in quotes.items() if k != target_key
                            and r["currency"] == ccy and datetime.fromisoformat(r["at"]) == at),
                           key=lambda pair: pair[1])
    preferred = "069500" if ccy == "KRW" else "SPY" if ccy == "USD" else ""
    default = next((k for k, _ in bench_options if quotes[k]["symbol"] == preferred
                    and quotes[k]["venue"] in ("KRX", *market_prices.AMERICA)), "")
    ref_key = q.get("reference", default)
    if ref_key not in dict(bench_options):
        ref_key = ""
    from_link = bool(q.get("asset") and target is linked_quote(quotes, q["asset"], ccy))
    incoming = {k: q[k] for k in ("asset", "entry", "bear", "base", "bull", "catalyst", "invalidate", "due")
                if q.get(k) and from_link}
    selector += f'<p>{e(instrument_label(target))} · 관측가 {e(str(target["price"]))} · {e(stamp(target["at"]))}</p>'
    today = datetime.now(intel.KST).date()
    px = Decimal(str(target["price"]))
    target_label = instrument_label(target)
    presets = [r["a"] for r in history if linked_quote(quotes, r["a"]["asset"], r["a"]["currency"]) is target]
    if incoming.get("entry") and crash_risk._number(incoming["entry"]) == px and all(
            crash_risk._number(incoming.get(k)) and crash_risk._number(incoming[k]) > 0 for k in ("bear", "base", "bull")):
        presets.insert(0, incoming)
    scenario_fields = []
    scenario = {}
    for key, label, multiplier in (("bear", "약세", "0.90"), ("base", "기준", "1.26"), ("bull", "강세", "1.48")):
        values = {str(p[key]): "기존 가설·후보" for p in presets if p.get(key)}
        values.setdefault(format(px * Decimal(multiplier), "f"), f"보유 가설 가정 · 진입가 × {multiplier}")
        discovery_multiplier = {"bear": "0.92", "base": "1.25", "bull": "1.475"}[key]
        values.setdefault(format(px * Decimal(discovery_multiplier), "f"),
                          f"발굴 기본 가정 · 진입가 × {discovery_multiplier}")
        selected = q.get("set_" + key)
        scenario[key] = selected if selected in values else next(iter(values))
        scenario_fields.append(picker("set_" + key, f"{label} 시나리오 가격",
                                     ((v, f"{v} · {desc}") for v, desc in values.items()), scenario[key]))
    fees, slip = ("28", "12") if ccy == "KRW" else ("10", "10")
    scenario.update(entry=str(px), fees=fees, slip=slip)
    state = dict(instrument=target_key, currency=ccy, **incoming)
    for key, label, default in (("fees", "왕복 수수료·세금 (bp)", fees), ("slip", "왕복 슬리피지 (bp)", slip)):
        values = dict.fromkeys([default, *(p[key] for p in presets if p.get(key)), "10", ("28" if key == "fees" else "12")])
        selected = q.get("set_" + key, default)
        scenario[key] = selected if selected in values else default
        scenario_fields.append(picker("set_" + key, label, ((v, v) for v in values), scenario[key]))
    selector += ('<form action="#create">' + hidden_values(dict(state, reference=ref_key, report=q.get("report", "")))
                 + "".join(scenario_fields) + '<button>시나리오 계산</button></form>'
                 + '<h3>자동 채움 시나리오 3관문 사전 시뮬레이션</h3>' + gate_cards(book.metrics(scenario)))
    state.update({"set_" + k: scenario[k] for k in ("bear", "base", "bull", "fees", "slip")})
    if not bench_options:
        return selector + "<p>같은 통화·동일 관측시각의 비교 가격을 기다리고 있습니다.</p>"
    selector += ('<form action="#create">' + hidden_values(state)
                 + picker("reference", "비교 대상", bench_options, ref_key, prompt="같은 시각의 비교 대상 선택")
                 + '<button>비교 대상 적용</button></form>')
    ref = quotes.get(ref_key)
    if not ref:
        return selector
    eligible = sorted((r for r in ledger.values() if r["sources"]), key=lambda r: r["as_of"], reverse=True)
    if not eligible:
        return selector + "<p>원문 근거가 있는 분야 보고서를 게시하면 가설을 등록할 수 있습니다.</p>"
    chosen_report = next((r for r in eligible if r["id"] == q.get("report")), eligible[0])
    selector += ('<form action="#create">' + hidden_values(dict(state, reference=ref_key))
                 + picker("report", "근거 보고서", ((r["id"], r["title"]) for r in eligible), chosen_report["id"])
                 + '<button>보고서 적용</button></form>')
    fixed = dict(asset=target_label, currency=ccy, entry=str(px), observed=target["at"],
                 benchmark=instrument_label(ref), benchmark_entry=ref["price"],
                 price_source=market_prices.origin(target["feed"], target.get("page", 1)),
                 benchmark_source=market_prices.origin(ref["feed"], ref.get("page", 1)))
    if (ref["venue"], ref["symbol"], ccy) == ("KRX", "069500", "KRW"):
        fixed["benchmark"] = "KODEX 200 (069500)"
    selector += f'<p>대상 가격 원문 {chat_page.source_link(fixed["price_source"])}</p>'
    output = [selector, form(base, csrf, "idea", secrets.token_hex(16)), hidden_values(fixed),
              f'<p>비교 대상 {e(fixed["benchmark"])} · {e(str(ref["price"]))} · {chat_page.source_link(fixed["benchmark_source"])}</p>',
              hidden_values({"report": chosen_report["id"]}),
              hidden_values({k: v for k, v in scenario.items() if k != "entry"})]
    for key, label, fallback in (("catalyst", "예상 촉매와 근거", "conclusion"), ("invalidate", "철회 조건", "revisit")):
        values = list(dict.fromkeys([p[key] for p in presets if p.get(key)] +
                                    [chosen_report[fallback][:300]]))
        output.append(picker(key, label, ((v, v) for v in values), prompt="해당 종목에 적용할 근거 선택"))
    dates = [(today + timedelta(days=n)).isoformat() for n in (7, 14, 30, 90, 180, 365)]
    if incoming.get("due") and incoming["due"] > today.isoformat():
        dates.append(incoming["due"])
    output.append(picker("due", "평가 예정일", ((v, v) for v in dict.fromkeys(dates)), incoming.get("due") or dates[4]))
    chains = [(r["id"], r["a"]["chain"]) for r in history if r["a"].get("chain")
              and linked_quote(quotes, r["a"]["asset"], r["a"]["currency"]) is target]
    output.append('<details><summary>현금흐름 경로와 중간 점검</summary>')
    output.append(picker("chain_template", "경로 등록 방식", [("none", "미등록"), ("new", "근거 문구 선택")] +
                         [(key, f'{c["payer"]} · {c["margin_path"]} · {c["factor"]}') for key, c in chains]))
    snippets = [src["label"] for src in chosen_report["sources"]]
    for key in ("conclusion", "downside", "revisit"):
        snippets.extend(t.strip() for t in chosen_report[key].splitlines() if 0 < len(t.strip()) <= 300)
    for key, label in evidence.CHAIN.items():
        if key == "checkpoint":
            continue
        values = ((*evidence.FACTORS, "기타") if key == "factor" else
                  dict.fromkeys([*(c[key] for _, c in chains), *snippets]))
        choices = "".join(f'<option value="{e(v)}">{e(v)}</option>' for v in values)
        output.append(f'<label>{e(label)}<select name="chain_{key}"><option value="">선택</option>{choices}</select></label>')
    output.append(picker("chain_day", "경로 중간 점검일", ((v, v) for v in dates)) + "</details>")
    output.append('<button>가설과 최초 가정 저장</button></form>')
    return "".join(output)


def outcome_form(row, base, csrf, quotes, report):
    a = row["a"]
    opening = not row["start"]
    label = "모의 추적 시작" if opening else "관측 결과로 평가 종료"
    target = linked_quote(quotes, a["asset"], a["currency"])
    ref = linked_quote(quotes, a["benchmark"], a["currency"])
    if ref is None and a["benchmark"] in ("KODEX 200 (069500)", "SPDR S&P 500 ETF (SPY)"):
        ref = linked_quote(quotes, "069500" if a["currency"] == "KRW" else "SPY", a["currency"])
    previous = row["created"] if opening else row["start"]["observed"]
    if (not target or not ref or datetime.fromisoformat(target["at"]) != datetime.fromisoformat(ref["at"])
            or datetime.fromisoformat(target["at"]) <= datetime.fromisoformat(previous)):
        return f'<p>{label} · 등록 이후 두 종목의 동일 시각 관측 대기</p>'
    values = dict(exit=target["price"], benchmark_exit=ref["price"], observed=target["at"],
                  source=market_prices.origin(target["feed"], target.get("page", 1)),
                  benchmark_source=market_prices.origin(ref["feed"], ref.get("page", 1)))
    controls = ""
    if not opening:
        reasons = [a["catalyst"], a["invalidate"]]
        if report:
            reasons += [report[k][:800] for k in ("conclusion", "revisit")]
        controls = (chat_page.selection("verdict", "판정", ((v, v) for v in book.VERDICTS), prompt="선택")
                    + chat_page.selection("reason", "판단 근거", ((v, v) for v in dict.fromkeys(reasons)), prompt="선택"))
    return (f'<details><summary>{label}</summary>' + form(base, csrf, "start" if opening else "assess", row["id"])
            + hidden_values(values) + f'<p>{e(stamp(target["at"]))} · 대상 {e(str(target["price"]))} · '
            f'비교 {e(str(ref["price"]))}</p>' + controls + f'<button>{label}</button></form></details>')


def checkpoint_form(row, base, csrf, observations):
    today = datetime.now(intel.KST).date()
    due = date.fromisoformat(row["due"])
    if due < today or not observations:
        return "<p>중간 점검 · 평가기한 내 선택 가능한 공개 근거 대기</p>"
    dates = sorted({min(today + timedelta(days=n), due).isoformat() for n in (0, 7, 14, 30, 90, 180)})
    a = row["a"]
    return ('<details><summary>중간 점검 기록</summary>' + form(base, csrf, "checkpoint", row["id"])
            + hidden_values({"submission": secrets.token_hex(16)})
            + chat_page.selection("observation", "관측 원문", ((k, f'{r["subject"]} · {r["value"]} {r["unit"]} · {r["first_public"]}')
                                  for k, r in observations.items()), prompt="관측 선택")
            + chat_page.selection("decision", "판정", ((v, v) for v in ("유지", "재검토", "철회")), prompt="판정 선택")
            + chat_page.selection("reason", "대조한 가정", ((a[k], a[k]) for k in ("catalyst", "invalidate")), prompt="가정 선택")
            + chat_page.selection("next_check", "다음 점검일", ((v, v) for v in dates))
            + '<button>점검 기록 저장</button></form></details>')


def price_gauge(a, m):
    vals = [float(Decimal(a[k])) for k in ("bear", "entry", "base", "bull")]
    lo, hi = min(vals), max(vals)
    if hi <= lo:
        return ""

    def x(v):
        return 26 + 548 * (v - lo) / (hi - lo)

    xb, xe, xbase, xbull = (x(v) for v in vals)
    down_left, down_w = min(xb, xe), abs(xe - xb)
    up_left, up_w = min(xe, xbull), abs(xbull - xe)
    svg = (
        '<svg viewBox="0 0 600 46" role="img" aria-label="시나리오 가격 범위">'
        '<rect x="26" y="20" width="548" height="8" rx="4" fill="#e5ecef"/>'
        f'<rect x="{down_left:.1f}" y="20" width="{down_w:.1f}" height="8" rx="4" fill="#df7a67"/>'
        f'<rect x="{up_left:.1f}" y="20" width="{up_w:.1f}" height="8" rx="4" fill="#7fc8b2"/>'
        f'<circle cx="{xb:.1f}" cy="24" r="6" fill="#c4493a"><title>약세 {e(a["bear"])}</title></circle>'
        f'<circle cx="{xe:.1f}" cy="24" r="7" fill="#17223b"><title>기준가 {e(a["entry"])}</title></circle>'
        f'<circle cx="{xbase:.1f}" cy="24" r="6" fill="#0d7a5f"><title>내재가치 {e(a["base"])}</title></circle>'
        f'<circle cx="{xbull:.1f}" cy="24" r="6" fill="#0b5cab"><title>강세 {e(a["bull"])}</title></circle>'
        "</svg>"
    )
    return (
        '<div class="price-gauge">' + svg + '<div class="gauge-legend">'
        f'<span>약세(20%) <b>{e(a["bear"])}</b> ({m["bear"]:+.1f}%)</span>'
        f'<span>진입 기준가 <b>{e(a["entry"])}</b></span>'
        f'<span>기준 내재가치(50%) <b>{e(a["base"])}</b></span>'
        f'<span>강세(30%) <b>{e(a["bull"])}</b></span></div>'
        '<small>약세선은 기계적 자동 손절선이 아니라 현금 버퍼 및 기업 가설 훼손 공시 점검선입니다.</small></div>'
    )


def gate_cards(m):
    exp_ok = m["expected"] >= 12
    pay_ok = m["payoff"] is not None and m["payoff"] >= 3
    mar_ok = m["margin"] >= 20
    payoff = f'{m["payoff"]:.2f}배' if m["payoff"] is not None else "산정 보류"
    items = (
        ("관문 1 · 기대수익률 (≥12%)", f'{m["expected"]:+.2f}%', exp_ok),
        ("관문 2 · 손익비 (≥3.0배)", payoff, pay_ok),
        ("관문 3 · 안전마진 (≥20%)", f'{m["margin"]:.2f}%', mar_ok),
    )
    cards = "".join(
        f'<div class="gate-card {"ok" if ok else "ng"}"><small>{label}</small>'
        f'<b>{val}</b><span class="{"badge-pass" if ok else "badge-warn"}">{"통과" if ok else "기준 미달"}</span></div>'
        for label, val, ok in items
    )
    return f'<div class="gate-grid">{cards}</div>'


def show(row, ledger, base, csrf, quotes, observations):
    a, result = row["a"], row["result"]
    m = book.metrics(a)
    report = ledger.get(row["report"])
    badge = ('<span class="badge-pass">집중 후보 · 3관문 통과</span>'
             if m["qualifies"] else '<span class="badge-warn">축소·관망 · 기준 미달</span>')
    if m["qualifies"] and not (a.get("chain") and report and any(src.get("kind") for src in report.get("sources", []))):
        badge = '<span class="badge-warn">수치 3관문 통과 · 전달 근거 보완</span>'
    out = [f'<article class="investment-report"><h3>{e(a["asset"])} · {e(a["currency"])} {badge}</h3>'
           f'<p>등록 {e(stamp(row["created"]))} · 평가 예정 {e(row["due"])} · 비교 대상 {e(a["benchmark"])}</p>']
    if a.get("chain"):
        out.append(evidence.chain_panel(a["chain"]))
    else:
        out.append("<p>현금흐름 경로 미등록 · 근거 보완 대기</p>")
    if report:
        out.append(f'<a href="{e(base)}/desk/{e(report["desk"])}?all=1#report-{e(report["id"])}">{e(report["title"])}</a>')
    else:
        out.append("<strong>참조 보고서 확인 필요</strong>")
    out.append(f'<p><a href="{e(base)}/hold-replay?idea={e(row["id"])}">이 가설의 홀드 판단 복기</a></p>')
    if not result:
        out.append(checkpoint_form(row, base, csrf, observations))
    payoff = f'{m["payoff"]:.2f}배' if m["payoff"] is not None else "산정 보류"
    gate = "세 수치 기준 충족" if m["qualifies"] else "미충족 또는 산정 보류"
    out.append(gate_cards(m) + price_gauge(a, m))
    out.append(f'<details><summary>촉매 · 철회 조건 · 최초 가정과 가격 원문 ({gate})</summary>'
               f'<p>비용 후 기대수익률 <b>{m["expected"]:+.2f}%</b> · 약세 {m["bear"]:+.2f}% · '
               f'손익비 {payoff} · 안전마진 {m["margin"]:.2f}% · {gate}</p>'
               f'<p>촉매 · {e(a["catalyst"])}<br>철회 조건 · {e(a["invalidate"])}</p>'
               f'<p>{e(stamp(a["observed"]))} · '
               f'대상 {e(a["entry"])} / 지수 {e(a["benchmark_entry"])} · 약세/기준/강세 '
               f'{e(a["bear"])} / {e(a["base"])} / {e(a["bull"])} · 수수료·세금 {e(a["fees"])}bp, '
               f'체결 비용 {e(a["slip"])}bp</p>대상 {chat_page.source_link(a["price_source"])} · '
               f'지수 {chat_page.source_link(a["benchmark_source"])}</details>')
    if row["start"]:
        start = row["start"]
        out.append(f'<p>모의 추적 시작 · {e(stamp(start["observed"]))} · 대상 {e(start["exit"])} '
                   f'{chat_page.source_link(start["source"])} / 지수 {e(start["benchmark_exit"])} '
                   f'{chat_page.source_link(start["benchmark_source"])}</p>')
    if result:
        net, bench, excess = book.performance(row)
        verdict_cls = "badge-pass" if result["verdict"] == "가설 지지" else "badge-warn"
        out.append(f'<p><span class="{verdict_cls}">{e(result["verdict"])}</span> · 평가 {e(stamp(result["observed"]))} · '
                   f'대상 순수익률 {net:+.2f}% / 지수 {bench:+.2f}% / 초과 {excess:+.2f}%p</p>'
                   f'<p>{e(result["reason"])} · 대상 {e(result["exit"])} {chat_page.source_link(result["source"])} · '
                   f'지수 {e(result["benchmark_exit"])} {chat_page.source_link(result["benchmark_source"])}</p>')
    else:
        out.append(outcome_form(row, base, csrf, quotes, report))
    return "".join(out) + "</article>"


def comparison(rows):
    groups = {}
    for row in rows:
        a = row["a"]
        if not row["result"]:
            key = (a["currency"], a["benchmark"], a["observed"], a["benchmark_entry"], row["due"])
            groups.setdefault(key, []).append((a["asset"], book.metrics(a)))
    out = []
    for (currency, benchmark, observed, entry, due), members in groups.items():
        if len(members) < 2:
            continue
        peak = max(abs(float(m["expected"])) for _, m in members) or 1.0
        out.append(f'<h3>{e(benchmark)} · {e(currency)}</h3><p>{e(stamp(observed))} '
                   f'기준 {e(entry)} · {e(due)} 평가 예정 · 기대수익률 높은 순 정렬</p><div class="comparison"><table><thead><tr>'
                   '<th>후보</th><th>판정</th><th>비용 후 기대수익률</th><th>약세 수익률</th><th>안전마진</th></tr></thead><tbody>')
        for name, m in sorted(members, key=lambda item: item[1]["expected"], reverse=True):
            width = min(100.0, max(4.0, 100.0 * abs(float(m["expected"])) / peak))
            cls = " neg" if m["expected"] < 0 else ""
            status = ('<span class="badge-pass">집중 후보</span>'
                      if m["qualifies"] else '<span class="badge-warn">기준 미달</span>')
            bar = f'<span class="inline-meter"><i class="{cls.strip()}" style="width:{width:.0f}%"></i></span>'
            out.append(f'<tr><td><b>{e(name)}</b></td><td>{status}</td><td>{bar}{m["expected"]:+.2f}%</td>'
                       f'<td>{m["bear"]:+.2f}%</td><td>{m["margin"]:.2f}%</td></tr>')
        out.append("</tbody></table></div>")
    return "<section><h2>동일 조건 후보 비교</h2>" + "".join(out) + "</section>" if out else ""


def archive_controls(package, base, csrf):
    if package is None:
        return ""
    root = package / ".local"
    folder = root / "research-archives"
    saved = (sorted((p.name for p in folder.iterdir() if re.fullmatch(r"\d{8}-\d{6}-\d{6}", p.name)
                     and not p.is_symlink() and p.is_dir()), reverse=True)
             if not folder.is_symlink() and folder.is_dir() else [])
    def start(action):
        return (f'<form method="post" action="{e(base)}/desk/manager/{action}">'
                f'<input type="hidden" name="csrf" value="{e(csrf)}">')
    recovery = ""
    if saved:
        recovery = (start("recover") + '<label>독립 복구할 스냅샷<select name="snapshot_id">'
                    + "".join(f'<option>{s}</option>' for s in saved)
                    + "</select></label><button>복구본 생성 및 검증</button></form>")
    days = sorted(intel.private_json(package, chat_page.daily_review.FILE, {}), reverse=True)
    return ('<details id="archives"><summary>연구 백업과 공개 수급 노트</summary>'
            '<p>연구 스냅샷에는 가설·모의 결과·게시 보고서가 들어갑니다. '
            '복구 시 별도 폴더에 사본을 만들고 보고서 연결을 검사합니다.</p>'
            + start("snapshot") + '<button>연구 스냅샷 저장</button></form>' + recovery
            + start("market-note") + chat_page.selection("day", "공개 수급 노트 날짜", ((d, d) for d in days), prompt="저장된 검토일 선택") +
            '<button>로컬 Markdown 저장</button></form><small>공개 노트 폴더 · private_accounts/.local/market-notes</small></details>')


def render(package, base, csrf, css, done=None, query=None):
    q = query or {}
    quotes = catalog(package)
    observations = evidence.read(package).get("observations", {})
    ledger = reports.read(package)
    rows = book.entries(package)
    today = datetime.now(intel.KST).date().isoformat()
    groups = [("평가일 도래", [r for r in rows if not r["result"] and r["due"] <= today]),
              ("추적 중", [r for r in rows if not r["result"] and r["due"] > today]),
              ("평가 완료", [r for r in rows if r["result"]])]
    pending_rows = groups[0][1] + groups[1][1]
    qualifying = sum(book.metrics(r["a"])["qualifies"] for r in pending_rows)
    closed = groups[-1][1]
    wins = sum(book.performance(r)[2] > 0 for r in closed)
    guide = (
        '<div class="guide-banner"><h2>초보자용 가설 연구장 활용법 · 왜 투자 전에 시나리오를 적나요?</h2>'
        '<div class="step-flow">'
        '<div class="step-box"><b><span class="step-num">1</span>시나리오 고정</b>'
        '<small>약세(20%)·내재가치(50%)·강세(30%) + 철회 조건 기록</small></div>'
        '<div class="step-box"><b><span class="step-num">2</span>3대 관문 선별</b>'
        '<small>기대수익 ≥12% · 손익비 ≥3x · 안전마진 ≥20% 통과</small></div>'
        '<div class="step-box"><b><span class="step-num">3</span>현금 버퍼·채점</b>'
        '<small>기계적 손절 배제 · 만기 시 지수와 초과수익 채점</small></div>'
        '</div></div>'
    )
    kpis = (
        '<div class="kpi-strip">'
        f'<div class="kpi-box info"><small>전체 등록 가설</small><strong>{len(rows)}건</strong></div>'
        f'<div class="kpi-box pass"><small>3관문 통과 · 집중 후보</small><strong>{qualifying}건</strong></div>'
        f'<div class="kpi-box warn"><small>기준 미달 · 축소·대기</small><strong>{len(pending_rows) - qualifying}건</strong></div>'
        f'<div class="kpi-box info"><small>검증 완료 (지수 초과)</small><strong>{len(closed)}건 ({wins}건)</strong></div>'
        '</div>'
    )
    open_attr = " open" if (q.get("open") == "create" or q.get("asset") or q.get("instrument")) else ""
    out = [f'<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" '
           f'content="width=device-width,initial-scale=1"><title>가설 연구장</title><style>{css}</style></head><body>'
           '<header><div><strong>Whale Tracking</strong><small>로컬 투자 관리 · 가설 연구장</small></div></header>',
           chat_page.navigation(base, "research"), '<main class="desk-main"><h1>가설 연구장</h1>'
           '<p>현금 매수 가정의 가격수익률을 같은 통화·기간의 지수와 비교합니다. '
           '배당·이자·임대료를 제외하며, 분할·병합은 양 시점에 같은 조정 기준을 적용하세요.</p>',
           guide, kpis, evidence.panel(package),
           f'<p>검증 완료 {len(closed)}건 · 비교지수 초과 {wins}건 · 전체 등록 {len(rows)}건</p>',
           f'<details id="create"{open_attr}><summary>새 투자 가설 등록 (비교지수·수수료 자동 채움 지원)</summary>'
           '<p>기대수익률 12%는 입력한 평가기간 기준입니다. 약세 손실과 기준 이익이 있는 경우 '
           '확률가중 손익비 3배를 검사하며 안전마진 기준은 20%입니다. 등록한 가정은 결과와 함께 보존합니다.</p>',
           new_form(ledger, base, csrf, query=q, package=package, history=rows, quotes=quotes), "</details>", comparison(rows)]
    for name, group in groups:
        out.append(f"<section><h2>{name} · {len(group)}건</h2>")
        out.extend(show(r, ledger, base, csrf, quotes, observations) for r in group)
        out.append("</section>")
    messages = {"snapshot": "연구 스냅샷을 저장하고 연결을 검증했습니다.",
                "recover": "운영 원장과 별도로 복구 사본을 검증했습니다.",
                "market-note": "공개 수급 노트를 저장했습니다."}
    if done in messages:
        out.append(f'<p role="status">{messages[done]}</p>')
    return ("".join(out) + archive_controls(package, base, csrf) + "</main></body></html>").encode()
