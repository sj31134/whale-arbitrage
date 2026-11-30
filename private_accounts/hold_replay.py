"""Compare a registered research decision with the desk's fixed cash rule, locally."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from html import escape
import re
from urllib.parse import urlencode
import sqlite3
from zoneinfo import ZoneInfo

from agents import intelligence, market_prices
from agents.equities import daily_bars
from agents.equities import cash_review
from . import (chat_page, daily_review, discovery, live_valuation, market_review, price_history,
               quant, reports, research_book, strategy_registry)


RULE_DAY = date(2026, 11, 24)
IDENTIFIER = re.compile(r"(?<![\w:])(KRX|NYSE|NASDAQ|AMEX):([A-Z0-9][A-Z0-9.\-]{0,14})(?![\w.\-])")


def instrument(idea):
    matches = set(IDENTIFIER.findall(idea["a"]["asset"]))
    if len(matches) != 1:
        return None
    venue, symbol = matches.pop()
    currency = idea["a"]["currency"]
    if currency != ("KRW" if venue == "KRX" else "USD"):
        return None
    return venue, symbol, currency


def _instant(raw):
    try:
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo is not None else None


def _time_label(stamp):
    return stamp.astimezone(intelligence.KST).strftime("%Y-%m-%d %H:%M:%S KST")


def compare(bars, venue, decision, due):
    zone = intelligence.KST if venue == "KRX" else ZoneInfo("America/New_York")
    # Due is the inclusive KST date stored at registration; US closes occur next KST day.
    last_day = due if venue == "KRX" else due - timedelta(days=1)
    bars = [b for b in bars if b["day"] <= last_day.isoformat()]
    earliest = decision.astimezone(zone).date().isoformat()
    start = next((i for i, b in enumerate(bars) if b["day"] > earliest), len(bars))
    if start == len(bars):
        return {"reason": "판단일 이후의 검증된 완료 일봉 대기"}
    if start < 61:
        return {"reason": "판단 직후 거래일부터 연결된 준비 종가 61개가 필요합니다."}
    if any(b.get("open") is None for b in bars[start:]):
        return {"reason": "비교 기간 중 시가 누락 · 다음 거래일 체결 검증 보류"}
    window = len(bars) - start
    hold = cash_review.replay(bars, venue, "hold", window=window, detail=True, initially_held=True)
    trend = cash_review.replay(bars, venue, "trend", window=window, detail=True, initially_held=True)
    executions = [{
        "signal": bars[signal]["day"], "day": bars[trade]["day"], "action": action,
    } for signal, trade, action in trend["trades"] if signal is not None]
    return dict(first=bars[start]["day"], last=bars[-1]["day"], n=window, hold=hold, trend=trend,
                first_warning=next(iter(trend["signal_days"]), None), executions=executions)


def _close(venue, day):
    session = date.fromisoformat(day)
    if venue == "KRX":
        return datetime.combine(session, time(15, 30), intelligence.KST)
    hour = 13 if day in market_review.US_EARLY_CLOSE else 16
    return datetime.combine(session, time(hour), ZoneInfo("America/New_York"))


def _public_closes(package):
    """Read independent observations gathered from public candidate and strategy populations."""
    records = {}
    for name, data in intelligence.private_json(package, strategy_registry.PRICE_PROOFS, {}).items():
        rows = data.get("bars") or []
        if rows and data.get("checked") and data.get("url"):
            records.setdefault(name, []).append((data["url"], data["checked"], [(r[0], r[4]) for r in rows]))
    disc = discovery.read(package)
    for symbol, bars in disc.get("us_volume_bars", {}).items():
        checked = disc.get("us_volume_checked", {}).get(symbol)
        if not checked or not bars:
            continue
        for venue in daily_bars.US:
            url = f"https://chartexchange.com/symbol/{venue.lower()}-{symbol.lower()}/historical/"
            if bars[-1].get("source") == url:
                values = [(r["day"], r["close"]) for r in bars if r.get("source") == url]
                records.setdefault("/".join((venue, symbol, "USD")), []).append((url, checked, values))
    return records


def _corroboration(db, key, now, public=None):
    # The separate listing crawl supplies a stamped regular close. Reject after-hours.
    allowed = {*market_prices.KOREA, "etf", key[1]} if key[0] == "KRX" else {key[0]}
    proof = {}
    for row in db.execute(
        "SELECT day,closing,feed,source_at,seen FROM session_close WHERE (venue,symbol,currency)=(?,?,?)", key
    ):
        at, seen = _instant(row["source_at"]), _instant(row["seen"])
        day, feed = row["day"], row["feed"]
        if feed not in allowed or not at or not seen or not at <= seen <= now:
            continue
        end = _close(key[0], day)
        if not end <= at < end + timedelta(minutes=1):
            continue
        proof.setdefault(day, []).append(dict(close=row["closing"], at=row["source_at"], seen=row["seen"],
                                              feed=feed, provider="Naver 거래소 목록"))
    venue, symbol, _ = key
    urls = ([f"https://stockanalysis.com/quote/{board}/{symbol}/history/" for board in ("krx", "kosdaq")]
            if venue == "KRX" else [f"https://stockanalysis.com/{kind}/{symbol.lower()}/history/" for kind in ("stocks", "etf")])
    providers = {url: "Stock Analysis 거래소별 일별 시세" for url in urls}
    if venue in daily_bars.US:
        providers[f"https://chartexchange.com/symbol/{venue.lower()}-{symbol.lower()}/historical/"] = "ChartExchange 거래소별 일별 시세"
    for url, provider in providers.items():
        for row in db.execute(
            "SELECT day,closing,seen FROM price_bar WHERE (venue,symbol,currency,source)=(?,?,?,?)",
            (*key, url),
        ):
            day, seen = row["day"], _instant(row["seen"])
            if seen and _close(venue, day) <= seen <= now:
                proof.setdefault(day, []).append(dict(close=row["closing"], at=None, seen=row["seen"], feed=url,
                                                      provider=provider))
    for url, stamp, values in (public or {}).get("/".join(key), []):
        seen = _instant(stamp)
        if url not in providers or not seen or seen > now:
            continue
        for day, value in values:
            if _close(venue, day) <= seen:
                proof.setdefault(day, []).append(dict(close=str(value), at=None, seen=stamp, feed=url, provider=providers[url]))
    return proof


def _capture_series(db, key, sessions, now, public=None):
    # Use one provider and one exchange/currency throughout. Preserve its reviewed inputs in full.
    market = key[0]
    sources = {daily_bars.endpoint((*key, feed)) for feed in
               (market_prices.KOREA if market == "KRX" else [market])}
    proofs = _corroboration(db, key, now, public)
    best = None
    for source in sorted(sources):
        rows = [dict(r) for r in db.execute(
            "SELECT day,opening,closing,revisions,seen FROM price_bar "
            "WHERE (venue,symbol,currency,source)=(?,?,?,?) ORDER BY day", (*key, source))]
        for idx in range(len(rows) - 1, 60, -1):
            day = rows[idx]["day"]
            if day not in proofs or day not in sessions:
                continue
            close = Decimal(rows[idx]["closing"])
            tol = Decimal(0) if market == "KRX" else Decimal(".005" if close >= 1 else ".00005")
            if any(abs(close - Decimal(check["close"])) > tol for check in proofs[day]):
                continue
            prefix = rows[:idx + 1]
            calendar = sorted(d for d in sessions if prefix[0]["day"] <= d <= day)
            if any(not (seen := _instant(r["seen"])) or not _close(market, r["day"]) <= seen <= now
                   for r in prefix):
                continue
            bars, _ = quant.prepare(prefix, calendar, market, recover=True)
            if len(bars) < 62 or [b["day"] for b in bars] != calendar[-len(bars):]:
                continue
            data = dict(key=list(key), rows=prefix, sessions=calendar, source=source,
                        verification=proofs[day][0], day=day, confirmations=proofs[day])
            if best is None or (day, len(bars)) > (best["day"], best["length"]):
                best = dict(day=day, length=len(bars), data=data)
            break
    return best["data"] if best else None


PRICE_INDEX = "hold_replay_index.json"


def refresh_prices(package):
    """Freeze independently corroborated inputs from two existing public feeds. No requests."""
    keys = {k for idea in research_book.entries(package) if (k := instrument(idea))}
    public = _public_closes(package)
    now = datetime.now(intelligence.KST)
    updates = {}
    with live_valuation.connection(package) as db:
        if db is None or any(not db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone()
                             for name in ("price_bar", "session_close")):
            return 0
        calendars = {market: price_history.known_sessions(db, market) for market in ("KRX", "NYSE")}
        for key in sorted(keys):
            source = _capture_series(db, key, calendars["KRX" if key[0] == "KRX" else "NYSE"], now, public)
            name = "/".join(key)
            if not source:
                updates[name] = dict(available=False, captured=now.isoformat())
                continue
            digest = strategy_registry.digest(source)
            intelligence.update_json(package, f"hold_replay_{digest}.json", {}, lambda old: old or source)
            updates[name] = dict(available=True, digest=digest, day=source["day"], captured=now.isoformat())
    def advance(old):
        for key, update in updates.items():
            previous = old.get(key, {})
            if update["captured"] >= previous.get("captured", ""):
                old[key] = dict(previous, **update)
        return old
    if updates:
        intelligence.update_json(package, PRICE_INDEX, {}, advance)
    return sum(entry["available"] for entry in updates.values())


def _frozen_prices(package, key, requested):
    stored = intelligence.private_json(package, PRICE_INDEX, {}).get("/".join(key), {})
    if not requested and not stored.get("available", True):
        return None
    digest = requested or stored.get("digest", "")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    source = intelligence.private_json(package, f"hold_replay_{digest}.json", {})
    if (tuple(source.get("key", [])) != key or strategy_registry.digest(source) != digest):
        return None
    bars, _ = quant.prepare(source["rows"], source["sessions"], key[0], recover=True)
    return dict(digest=digest, source=source["source"], market_day=source["day"], bars=bars,
                proof=source["verification"], run=digest)


def _watch_history(history, key, cutoff):
    """Each row is what the local review actually saved, ordered by availability."""
    timeline = []
    for review in history.values():
        for record in review.get("price_watch_revisions") or [review]:
            generated = _instant(record.get("generated"))
            if not generated or generated > cutoff:
                continue
            sample = record.get("price_watch", {})
            found = next((row for row in sample.get("rows", [])
                          if (row.get("venue"), row.get("symbol")) == key[:2]), {})
            day = found.get("day")
            if day and _close(key[0], day) > generated:
                day = None
            status = found.get("status") if day else "해당 종목 원천 미확인"
            timeline.append((generated, day, status))
    return sorted(timeline, key=lambda entry: entry[0])


def _watch_at(timeline, cutoff):
    available = [r for r in timeline if r[0] <= cutoff]
    if not available:
        return None
    latest, day, state = available[-1]
    first = latest
    for stamp, prev_day, prev_state in reversed(available[:-1]):
        if (day, state) != (prev_day, prev_state):
            break
        first = stamp
    return dict(day=day, status=state, first=first, latest=latest)


def report_response(report, key, warning):
    """A dated source label is an explicit analyst acknowledgement, never inferred from prose."""
    if not warning or warning["status"] != "위험 재검토":
        return "발동 경보와 보고서 사이의 명시 연결 미확인"
    day, generated = warning["day"], warning["first"]
    venue, symbol, _ = key
    labels = set()
    cutoff = min(_instant(report["as_of"]), _instant(report["published"]))
    for src in report["sources"]:
        seen = _instant(src.get("as_of"))
        if seen and generated <= seen <= cutoff:
            labels.add(src["label"])
    outcomes = [state for state in ("반영", "검토 후 유지", "미반영")
                if f"가격경보 {state} {venue}:{symbol} {day}" in labels]
    return outcomes[0] if len(outcomes) == 1 else "판단 보류 · 일치하는 명시 기록이 없거나 충돌"


def audit(package, idea, requested=None):
    ledger = reports.read(package)
    report = ledger.get(idea["report"])
    if not report:
        return {"reason": "가설에 연결된 원본 보고서 대기"}
    timestamps = [_instant(report.get(k)) for k in ("as_of", "published")]
    created = _instant(idea["created"])
    if not all(timestamps) or not created:
        return {"reason": "가설 등록·보고서 기준·게시시각 검증 보류"}
    as_of, published = timestamps
    if as_of > published or published > created:
        return {"reason": "보고서 기준·게시·가설 등록시각 순서 검증 보류"}
    key = instrument(idea)
    if not key:
        return {"reason": "가설에 단일 거래소:종목코드와 해당 시장 통화가 필요합니다."}
    history = intelligence.private_json(package, daily_review.FILE, {})
    timeline = _watch_history(history, key, datetime.now(intelligence.KST))
    warning = _watch_at(timeline, as_of)
    # Only an explicit contemporaneous asset link permits replay from the earlier report.
    hold_label = f"보유 판단 {key[0]}:{key[1]}"
    original_hold = any(s["label"] == hold_label and _instant(s["as_of"])
                        and _instant(s["as_of"]) <= as_of for s in report["sources"])
    decision = published if original_hold else created
    result = dict(key=key, title=report["title"], report_id=idea["report"],
                  as_of=_time_label(as_of), published=_time_label(published), registered=_time_label(created),
                  conclusion=report["conclusion"], original_hold=original_hold,
                  due=idea["due"], known=warning, response=report_response(report, key, warning),
                  rule_known=decision.astimezone(intelligence.KST).date() > RULE_DAY)
    market = "KR" if key[0] == "KRX" else "US"
    row = _frozen_prices(package, key, requested)
    if requested and row is None and not re.fullmatch(r"[0-9]{8}T[0-9]{6}", requested):
        return dict(result, reason="요청한 가격 판본을 확인할 수 없습니다.")
    if not requested or row is None:
        try:
            run, meta, groups = strategy_registry.read_panel(package, requested=key, run=requested)
            panel_day = meta["days"][market]
            panel = next(iter(groups[market]), {})
            if panel.get("bars") and (not row or panel_day >= row["market_day"]):
                row = dict(panel, run=run, market_day=panel_day)
            if not row:
                return dict(result, run=run, market_day=panel_day,
                            reason=panel.get("reason", "해당 종목의 독립 검증 일봉 대기"))
        except (OSError, ValueError, sqlite3.Error):
            if not row:
                return dict(result, reason="독립 검증된 공개 일봉과 원문 대기")
    result.update({k: v for k, v in row.items() if k != "bars"})
    result.update(compare(row["bars"], key[0], decision, date.fromisoformat(idea["due"])))
    if "first" in result:
        first_close = result["first_warning"]
        result["saved_for_signal"] = next((t for t, day, status in timeline
                                           if day == first_close and status == "위험 재검토"
                                           and day is not None), None)
    return result


def render(package, base, query, css):
    """Authenticated local page. Inputs are registered ideas, never present-day holding rows."""
    e = escape
    ideas = research_book.entries(package) if package else []
    selected = query.get("idea") or (ideas[0]["id"] if ideas else "")
    idea = next((i for i in ideas if i["id"] == selected), None)
    page = ['<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
            '<meta name="referrer" content="no-referrer"><title>홀드 판단 복기</title><style>',
            css, '</style>', chat_page.navigation(base, "hold-replay"), '<main><h1>홀드 판단 복기</h1>',
            '<p>가설을 등록한 뒤 계속 보유한 경우와, 종가 경보에 따라 현금화하고 재진입한 경우를 같은 기간·비용으로 비교합니다. 실제 매매 내역은 사용하지 않습니다.</p>']
    if not ideas:
        page.append('<p>근거 보고서와 연결된 등록 가설이 없습니다.</p>')
    else:
        page.append('<form method="get"><label>등록 가설 <select name="idea">')
        for i in ideas:
            page.append(f'<option value="{e(i["id"])}" {"selected" if i["id"] == selected else ""}>'
                        f'{e(i["a"]["asset"])} · {e(i["created"][:10])}</option>')
        page.append('</select></label> <button>복기 조회</button></form>')
    if idea:
        from .evidence_pipeline import chain_panel
        if idea["a"].get("chain"):
            page.append(chain_panel(idea["a"]["chain"]))
        for check in research_book.checkpoints(package,idea["id"]):
            page.append(f'<p>중간 점검 {e(check["recorded"])} · {e(check["decision"])} · {e(check["actual"])} · {e(check["reason"])}'
                        f' · <a href="{e(check["source"])}">원문</a> {e(check["as_of"])} · 다음 점검 {e(check["next_check"])}</p>')
        result = audit(package, idea, query.get("run"))
        if "report_id" in result:
            w = result["known"]
            warning = (f'{w["day"] or "원천일 미확인"} · {w["status"]} · 확인 {_time_label(w["latest"])}'
                       if w else "저장 기록 미확인")
            anchor = ("원본 보고서에 해당 종목의 보유 판단이 명시되어 게시일을 기준으로 비교합니다."
                      if result["original_hold"] else "보고서에 종목별 보유 판단 표지가 없어 가설 등록일을 기준으로 가정 비교합니다.")
            page.extend(['<section><h2>당시 판단 근거</h2>',
                         f'<p>{e(result["title"])} · 보고서 <code>{e(result["report_id"])}</code></p>',
                         f'<p>보고서 기준 {e(result["as_of"])} · 게시 {e(result["published"])}<br>'
                         f'가설 등록 {e(result["registered"])} · 가설 등록 시 정한 성과 집계 상한 {e(result["due"])} KST</p>',
                         f'<details><summary>원본 보고서 결론</summary><p>{e(result["conclusion"])}</p></details>',
                         f'<p>{anchor}</p><p>보고서 기준시각에 보존된 종목 점검 상태 · {e(warning)}<br>'
                         f'원본 보고서의 경보 처리 · <b>{e(result["response"])}</b></p></section>'])
        if result.get("reason"):
            page.append(f'<section><h2>성과 비교 보류</h2><p>{e(result["reason"])}</p></section>')
        else:
            saved = result["saved_for_signal"]
            if result["first_warning"]:
                page.append('<p>최초 재현 경보일에 해당하는 실제 저장 기록 · '
                            + (e(_time_label(saved)) if saved else "저장 시각 미확인") + '</p>')
            page.append(f'<section><h2>비용 후 모의 성과</h2><p>{result["first"]} ~ {result["last"]} '
                        f'· {result["n"]}거래일 · 최초 재현 경보 {result["first_warning"] or "없음"}</p>'
                        '<table><thead><tr><th>시나리오</th><th>누적 수익률</th><th>최대낙폭</th><th>최초 원금 하회 후 회복</th></tr></thead><tbody>')
            for label, r in (("계속 보유", result["hold"]), ("경보 후 현금화·재진입", result["trend"])):
                page.append(f'<tr><td>{label}</td><td>{r["net"]:+.2%}</td><td>{r["drawdown"]:.2%}</td><td>{e(r["recovery"])}</td></tr>')
            gap = (result["trend"]["net"] - result["hold"]["net"]) * 100
            dd_gap = (result["trend"]["drawdown"] - result["hold"]["drawdown"]) * 100
            page.append(f'</tbody></table><p>현금화 시나리오의 보유 대비 수익률 차이 {gap:+.2f}%p · 최대낙폭 차이 {dd_gap:+.2f}%p</p>')
            if result["executions"]:
                page.append('<details><summary>경보·재진입 신호와 다음 시가 체결일</summary><ul>')
                for fill in result["executions"]:
                    page.append(f'<li>{fill["signal"]} 종가 신호 → {fill["day"]} 시가 {fill["action"]}</li>')
                page.append('</ul></details>')
            fee = quant.costs(result["key"][0])
            page.append(f'<p>편도 수수료 {fee.commission}bp · 반스프레드 {fee.half_spread}bp · 슬리피지 {fee.slippage}bp · 매도 모형세 {fee.sell_tax}bp. '
                        '현금이자·배당·환율·개인별 세금은 제외합니다.</p></section>')
        if result.get("run"):
            page.append(f'<p><a href="?{e(urlencode(dict(idea=selected, run=result["run"])))}">이 가격 판본 고정 링크</a> · 검증판 마지막 거래일 {e(result["market_day"])}</p>')
        if result.get("digest"):
            page.append(f'<p>일봉 원문 {e(result["source"])} · 입력 해시 <code>{e(result["digest"])}</code></p>')
        if result.get("proof"):
            proof = result["proof"]
            observed = " · 원문 체결시각 " + e(proof["at"]) if proof["at"] else ""
            page.append(f'<p>독립 종가 확인 · {e(proof["provider"])}{observed} · 수집 {e(proof["seen"])}. '
                        '단일 일봉 원천과 별도 시세의 마지막 종가를 대조했습니다. 기업행동은 가격 연속성 검사 범위에서만 반영됩니다.</p>')
        if result.get("rule_known") is False:
            page.append('<p>이 판단 시점에는 비교 규칙의 사전 문서화가 확인되지 않아 탐색적 비교로만 표시합니다.</p>')
    elif selected:
        page.append('<p>선택한 가설을 찾을 수 없습니다.</p>')
    page.append('<details open><summary>비교 규칙과 해석</summary>'
                '<p>2026-11-24 주식 담당의 현금 대안 검토 규칙을 사용합니다. 두 시나리오는 판단 기준일 다음 시장 거래일 시가에 같은 가상의 주식을 이미 보유한 상태에서 출발하며 과거 매수비용을 중복 차감하지 않습니다. 첫 시가 직전 완료 종가에서 발생한 경보도 적용합니다. '
                '종가가 이틀 연속 60일선 아래이고 60거래일 최고 종가 대비 10% 이상 하락하면 다음 시가에 현금화합니다. '
                '현금 보유 중 종가가 이틀 연속 20일선을 넘으면 다음 시가에 재진입합니다. 마지막 미체결 신호는 수익률에 반영되지 않습니다.</p>'
                '<p>수익률·낙폭의 분모는 첫 거래일 시가에 두 대안이 공유하는 자국통화 평가액입니다. 낙폭은 그 출발점과 이후 거래일 종가 평가액의 직전 고점에서 측정합니다. 성과는 검증본의 가격으로 재현한 결과입니다. 당시 모든 일봉의 최초 발표값, 실제 보유 지시와 체결 성과는 이 비교로 확정할 수 없습니다. '
                '원본 보고서의 경보 처리는 당시 저장된 경보일·종목과 일치하는 근거 표지가 있을 때만 확인합니다.</p></details></main></html>')
    return "".join(page).encode()
