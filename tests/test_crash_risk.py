from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from zoneinfo import ZoneInfo
from urllib.parse import unquote, urlencode, urlsplit

from agents import intelligence as intel
from private_accounts import crash_risk, crash_risk_page, live_valuation, local_sources, price_history, store


NOW = datetime(2026, 11, 29, 11, 30, tzinfo=intel.KST)


def test_public_warnings_remain_visible_with_incomplete_account_inputs():
    day = "2026-11-27"
    limits = {"market_days": {"US": day}, "cash_floor": "미확인"}
    rows = [dict(symbol="^TNX", cur=4.94, current_series=True, as_of=day, target_day=day),
            dict(symbol="^VIX", cur=31, current_series=False, as_of="2026-11-25", target_day=day)]
    html = crash_risk_page._public_alerts({"macro_stats": rows}, limits)
    assert day in html and "4.94% (주의)" in html and "공포지수" not in html
    assert crash_risk_page._public_alerts({"macro_stats": rows}, {"market_days": {"US": "2026-11-30"}}) == ""


def _fake_macro_yahoo(url):
    sym = unquote(urlsplit(url).path.split("/")[-1])
    day = crash_risk._benchmark_day(sym, NOW)
    closes = [100.0 * math.exp(-0.002 * i) for i in range(140)]
    last = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
    ts = [(last - timedelta(days=i)).timestamp() for i in reversed(range(140))]
    result = dict(meta=dict(symbol=sym, exchangeTimezoneName="UTC", dataGranularity="1d"), timestamp=ts,
                  indicators=dict(quote=[dict(close=closes)]))
    return json.dumps({"chart": {"result": [result]}}).encode()


def _fx(pkg, when):
    with live_valuation.connection(pkg, write=True) as db:
        db.execute("INSERT INTO quote VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("fx", "USD/KRW", "KRW", "", "", "1300", when.isoformat(), "", "", "fx", 1, when.isoformat()))


def _bar(package, inst, day, price, seen):
    with live_valuation.connection(package, write=True) as db:
        price_history.install(db)
        price_history.persist(db, inst, "https://example.org/daily", [(day, *([str(price)] * 4))], seen.isoformat())


def test_crash_risk_correlation_and_privacy_isolation(tmp_path, monkeypatch):
    pkg = tmp_path.resolve() / "project"
    directory = tmp_path.resolve() / "vault"
    pkg.mkdir()
    now = datetime(2026, 11, 29, 11, 30, tzinfo=intel.KST)

    # Local portfolio overloaded in AI/Semis + Tier 3 RWA + 0% cash
    with store.database(directory, True) as db:
        store.save(db, "kis", "main", now.isoformat(), [("NVDA", "USD", "10", "150"), ("005930", "KRW", "5", "180000"), ("USD", "USD", "1", "1"), ("KRW", "KRW", "1", "1")])
        store.save(db, "binance", "main", now.isoformat(), [("NVDAB", "USD", "10", "150"), ("USD", "USD", "1", "1")])

    _fx(pkg, now)
    _bar(pkg, ("KRX", "005930", "KRW"), "2026-11-27", 36000, now)
    _bar(pkg, ("NASDAQ", "NVDA", "USD"), "2026-11-27", 15, now)
    _bar(pkg, ("BINANCE_B", "NVDAB", "USDT"), "2026-11-28", 15, now)
    with live_valuation.connection(pkg, write=True) as db:
        db.execute("INSERT INTO quote VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("fx", "USDT/USD", "USD", "", "", "1", now.isoformat(), "", "", "usdt_usd", 1, now.isoformat()))
    doc = crash_risk.refresh(pkg, directory, fetcher=_fake_macro_yahoo, now=now)
    assert doc["exposures"]["ai_semi_pct"] > 45.0
    assert doc["exposures"]["cash_pct"] < 35
    assert doc["exposures"]["tier3_pct"] > 15.0
    assert doc["alert_count"] >= 2
    assert len(doc["risks"]) == 8
    assert doc["risks"][0]["score"] >= doc["risks"][-1]["score"]
    assert doc["limits"]["ai_cap"] == "초과" and doc["limits"]["cash_floor"] == "미달"
    assert doc["worst_combo_dd"] < 0.0
    limits_at_review = crash_risk.cash_limits(directory, pkg, now=now)
    monkeypatch.setattr(crash_risk, "cash_limits", lambda *_: limits_at_review)
    assert crash_risk_page.render(directory, pkg, "/sample", "fixture", {}, "").count(b"<svg") >= 4
    assert len(doc["heatmap"]["matrix"]) == 6
    assert doc["heatmap"]["observed_only"] and all(r["corr_basis"] == "모형 추정" for r in doc["risks"])

    # Verify zero private balance amounts or alias strings persisted in public radar json
    saved_text = (pkg / ".local" / crash_risk.FILE).read_text()
    assert "180000" not in saved_text and "main" not in saved_text


def test_risks_http_route_csrf_and_visual_charts_across_pages(tmp_path, dashboard_http, monkeypatch):
    pkg = tmp_path.resolve() / "project"
    directory = tmp_path.resolve() / "vault"
    pkg.mkdir()
    with store.database(directory, True) as db:
        store.save(db, "kis", "fixture", NOW.isoformat(), [("005930", "KRW", "1", "65")])
    monkeypatch.setattr(crash_risk, "_default_get", _fake_macro_yahoo)

    with dashboard_http(directory, pkg) as (url, client):
        u = urlsplit(url)

        def req(method, path, fields=None):
            headers = {"Origin": "http://" + u.netloc, "Content-Type": "application/x-www-form-urlencoded"}
            client.request(method, u.path + path, urlencode(fields) if fields else None, headers)
            resp = client.getresponse()
            return resp.status, resp.read().decode(), resp.getheader("Location")

        code, page, _ = req("GET", "/risks")
        assert code == 200 and "포트폴리오 폭락 리스크 레이더" in page
        assert "복합충격 순위 산정을 보류" in page
        csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
        assert 'id="cash-statement"' in page and "kis|fixture|KRW" in page
        assert "setInterval(" not in page
        action = "/desk/manager/cash-statement"
        fields = dict(csrf=csrf, cash_key="kis|fixture|KRW", balance="0",
                      as_of=datetime.now(intel.KST).strftime("%Y-%m-%dT%H:%M:%S"))
        assert req("POST", action, dict(fields, csrf="bad"))[0] == 403
        assert req("POST", action, dict(fields, cash_key="kis|unused|KRW"))[0] == 400
        assert req("POST", action, dict(fields, balance=""))[0] == 400
        assert req("POST", action, dict(fields, as_of="2099-01-01T00:00"))[0] == 400
        assert not (pkg / ".local" / local_sources.CASH_FILE).exists()
        for _ in range(2):
            code, _, location = req("POST", action, fields)
            assert code == 303 and location.endswith("/risks?done=cash#cash-statement")
        obs = local_sources.cash_observations(pkg, datetime.now(intel.KST))
        assert obs["kis", "fixture", "KRW"] == (datetime.fromisoformat(fields["as_of"]).replace(tzinfo=intel.KST), 0)
        assert req("POST", "/desk/manager/risks-run", {"csrf": "bad"})[0] == 403

        st, _, loc = req("POST", "/desk/manager/risks-run", {"csrf": csrf})
        assert st == 303 and loc.endswith("/risks?done=refreshed")
        code2, page2, _ = req("GET", "/risks?done=refreshed")
        assert code2 == 200 and "폭락 리스크 스캔을 갱신" in page2

        # Check manager dashboard includes Top-3 Risk Strip + SVG charts on core pages
        code_mgr, page_mgr, _ = req("GET", "/desk/manager")
        assert code_mgr == 200 and 'id="risk-alert-strip"' in page_mgr
        code_str, page_str, _ = req("GET", "/strategies")
        assert code_str == 200 and "<svg" in page_str


def test_missing_stale_and_legacy_sources_never_produce_current_limits(tmp_path):
    pkg, directory = tmp_path / "project", tmp_path / "vault"
    pkg.mkdir()
    with store.database(directory.resolve(), True) as db:
        store.save(db, "kis", "fixture", NOW.isoformat(), [("USD", "USD", "1", "1")])

    def offline(_):
        raise OSError

    intel.update_json(pkg, crash_risk.FILE, {}, lambda _: dict(macro_stats=[dict(symbol="^VIX", cur=42)]))
    pending = crash_risk.refresh(pkg, directory.resolve(), fetcher=offline, now=NOW)
    assert pending["limits"]["ai_cap"] == pending["limits"]["cash_floor"] == "미확인"
    assert not pending["risks"]
    assert all(value is None for row in pending["heatmap"]["matrix"] for value in row)
    assert all(row["cur"] is None and row["as_of"] is None for row in pending["macro_stats"])
    _fx(pkg, NOW - timedelta(days=10))
    assert crash_risk.refresh(pkg, directory.resolve(), fetcher=offline, now=NOW)["exposures"] is None
    fresh = crash_risk.refresh(pkg, directory.resolve(), fetcher=_fake_macro_yahoo, now=NOW)
    later = crash_risk.refresh(pkg, directory.resolve(), fetcher=offline, now=NOW + timedelta(days=1))
    assert [r["as_of"] for r in later["macro_stats"]] == [r["as_of"] for r in fresh["macro_stats"]]
    assert all(r["state"] == "이전 관측" and r["checked"] == fresh["updated"] for r in later["macro_stats"])
    assert len(later["limit_history"]) == 2
    assert crash_risk.refresh(pkg, directory.resolve(), fetcher=offline, now=NOW)["updated"] == later["updated"]


def test_macro_recovery_reuses_only_verified_target_closes(tmp_path):
    def offline(url):
        calls.append(url)
        raise OSError

    calls = []
    first, full = crash_risk.refresh_macro(tmp_path, fetcher=_fake_macro_yahoo, now=NOW)
    assert len(full) == 6 and all(r["state"] == "완료 일봉" and r["current_series"] for r in first)
    reused, series = crash_risk.refresh_macro(tmp_path, fetcher=offline, now=NOW + timedelta(minutes=1))
    assert not calls and {k: dict(v) for k,v in series.items()} == {k: dict(v) for k,v in full.items()}
    assert all(r["state"] == "이전 관측" and r["checked"] == first[0]["checked"] for r in reused)
    forced, _ = crash_risk.refresh_macro(tmp_path, fetcher=offline, now=NOW + timedelta(minutes=2), force=True)
    assert len(calls) == 7 and all(r["current_series"] and r["fetch_status"] == "연결 실패" for r in forced)
    calls.clear()
    later, series = crash_risk.refresh_macro(tmp_path, fetcher=offline, now=NOW + timedelta(days=1))
    assert len(calls) == 2 and "/chart/BTC-USD?" in calls[0] and calls[1] == crash_risk.BTC_HISTORY
    assert len(series) == 5
    btc = next(r for r in later if r["symbol"] == "BTC-USD")
    assert not btc["current_series"] and btc["fetch_status"] == "연결 실패" and btc["as_of"] < btc["target_day"]


def test_btc_fallback_records_actual_provider_and_excludes_open_utc_day(tmp_path):
    def get(url):
        if url == crash_risk.BTC_HISTORY:
            today = NOW.astimezone(timezone.utc).date()
            header = "<tr><th>Date<br>(UTC)</th><th>Open</th><th>High</th><th>Low</th><th>Close</th></tr>"
            body = "".join(f"<tr><td>{today-timedelta(days=i)}</td><td>2</td><td>3</td><td>1</td><td>2</td></tr>"
                           for i in range(91))
            return f"<h2>BTCUSD Historical Prices</h2><table>{header}{body}</table>".encode()
        if "/BTC-USD?" in url:
            raise OSError
        return _fake_macro_yahoo(url)

    rows, series = crash_risk.refresh_macro(tmp_path, fetcher=get, now=NOW)
    btc = next(r for r in rows if r["symbol"] == "BTC-USD")
    assert btc["current_series"] and btc["source"] == crash_risk.BTC_HISTORY
    assert btc["attempts"][crash_risk.BTC_HISTORY] == "수신" and "연결 실패" in btc["attempts"].values()
    assert len(series["BTC-USD"]) == 90 and series["BTC-USD"][-1][0] == btc["target_day"]


def test_unrounded_limits_and_unclassified_factor_bounds(tmp_path):
    pkg, directory = tmp_path / "project", tmp_path / "vault"
    pkg.mkdir()
    def check(minutes, rows):
        stamp = NOW + timedelta(minutes=minutes)
        with store.database(directory.resolve(), True) as db:
            store.save(db, "kis", "fixture", stamp.isoformat(), rows)
        return crash_risk.refresh(pkg, directory.resolve(), fetcher=_fake_macro_yahoo, now=stamp)["limits"]
    for symbol in ("005930", "OTHER", "NONAI"):
        _bar(pkg, ("KRX", symbol, "KRW"), "2026-11-27", 1, NOW)
    pid = intel.position_id("kis", "fixture", "NONAI", "KRW")
    intel.update_json(pkg, intel.NOTES, {}, lambda _: {"tags": {pid: ["factor:non_ai_semi"]}})
    def row(sym, v):
        return (sym, "KRW", str(v), str(v))
    # CLAUDE.md 2절: 현금 하한 5%, AI·반도체 주의 40% · 한도 45%.
    exact = check(0, [row("005930", 40), row("KRW", 5), row("NONAI", 55)])
    assert (exact["ai_cap"], exact["cash_floor"]) == ("충족", "충족")
    caution = check(1, [row("005930", "40.01"), row("KRW", "4.99"), row("NONAI", 55)])
    assert (caution["ai_cap"], caution["cash_floor"]) == ("주의", "미달")
    over = check(2, [row("005930", "45.01"), row("KRW", 5), row("NONAI", "49.99")])
    assert (over["ai_cap"], over["cash_floor"]) == ("초과", "충족")
    ambiguous = check(3, [row("OTHER", 96), row("KRW", 4)])
    assert (ambiguous["ai_cap"], ambiguous["cash_floor"]) == ("미확인", "미달")
    assert len(crash_risk.read(pkg)["limit_history"]) == 1


def test_concentration_lines_use_unrounded_single_and_top3_weights(tmp_path):
    pkg, directory = tmp_path / "project", (tmp_path / "vault").resolve()
    pkg.mkdir()
    names = ("C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8")
    for symbol in names:
        _bar(pkg, ("KRX", symbol, "KRW"), "2026-11-27", 1, NOW)
    def check(minutes, values):
        stamp = NOW + timedelta(minutes=minutes)
        rows = [(s, "KRW", v, v) for s, v in zip(names, values)] + [("KRW", "KRW", "10", "10")]
        with store.database(directory, True) as db:
            store.save(db, "kis", "fixture", stamp.isoformat(), rows)
        return crash_risk.refresh(pkg, directory, fetcher=_fake_macro_yahoo, now=stamp)
    # 현금 10 + 보유 90. 단일 주의 20 · 한도 25, 상위 3종목 주의 45 · 한도 50 (경계값은 넘지 않은 것으로 본다).
    calm = check(0, ["20", "13", "12", "12", "12", "11", "5", "5"])
    assert calm["limits"]["concentration"] == "충족"
    single_edge = check(1, ["25", "10", "10", "10", "10", "10", "10", "5"])
    assert single_edge["limits"]["concentration"] == "주의"
    single_over = check(2, ["25.01", "10", "10", "10", "10", "10", "9.99", "5"])
    assert single_over["limits"]["concentration"] == "초과"
    top3_over = check(3, ["20", "20", "10.01", "10", "10", "10", "4.99", "5"])
    assert top3_over["limits"]["concentration"] == "초과"
    rule, = (t for t in top3_over["triggers"] if t["name"] == "종목 집중")
    assert rule["val"] == "초과" and rule["state"] == "red"
    row, = (r for r in top3_over["risks"] if r["id"] == "MICRO-CONCENTRATION")
    assert row["status"] == "발동 경보"


def test_cash_omission_blocks_both_limits_and_empty_get_uses_no_network(tmp_path, monkeypatch):
    pkg, vault = tmp_path / "project", (tmp_path / "vault").resolve()
    pkg.mkdir()
    with store.database(vault, True) as db:
        store.save(db, "kis", "fixture", NOW.isoformat(), [("SOXX", "KRW", "1", "1")])
    def should_not_fetch(_):
        raise AssertionError("unexpected network request")
    monkeypatch.setattr(crash_risk, "_default_get", should_not_fetch)
    assert "기록 대기" in crash_risk_page.render(vault, pkg, "/sample", "fixture", {}, "").decode()
    assert "순위 산정 대기" in crash_risk_page.alert_strip(vault, pkg, "/sample")
    assert not (pkg / ".local" / crash_risk.FILE).exists()
    doc = crash_risk.refresh(pkg, vault, fetcher=_fake_macro_yahoo, now=NOW)
    assert doc["limits"]["ai_cap"] == doc["limits"]["cash_floor"] == "미확인"

def test_explicit_zero_cash_evidence_in_workbook_is_dated_and_currency_specific(monkeypatch):
    account = dict(provider="kis", account="fixture", source="workbook", as_of=NOW.isoformat(),
                   marks=[dict(symbol="STOCK", currency="KRW")])
    by_account = {("kis", "fixture"): dict(rows=[("KRW", "KRW", "0", "0")])}
    monkeypatch.setattr(crash_risk.local_sources, "workbook_accounts",
                        lambda _: (account["as_of"], by_account))
    path = Path("project")
    assert crash_risk._cash_coverage([account], path, NOW)
    assert not crash_risk._cash_coverage([account], path, NOW + timedelta(days=5))
    by_account[("kis", "fixture")]["rows"] = [("USD", "USD", "0", "0")]
    assert not crash_risk._cash_coverage([account], path, NOW)


def _quote(venue, symbol, currency, at, session, *, price="200", seen=None):
    feed = "KOSPI" if venue == "KRX" else venue
    return dict(venue=venue, symbol=symbol, currency=currency, feed=feed, page=1,
                price=price, at=at.isoformat(), seen=(seen or at).isoformat(), session=session)


def test_intraday_quote_and_cash_require_separate_closing_evidence(tmp_path):
    pkg, vault = tmp_path / "project", (tmp_path / "vault").resolve()
    pkg.mkdir()
    opens = datetime(2026, 11, 30, 9, 5, tzinfo=intel.KST)
    close = opens.replace(hour=15, minute=30)
    review = opens.replace(hour=16, minute=40)
    instrument = ("KRX", "005930", "KRW")
    stock = dict(symbol="005930", instrument=instrument, currency="KRW", qty="2", value="1")
    cash = dict(symbol="KRW", currency="KRW", qty="600", value="600")
    account = dict(provider="kis", account="fixture", source="workbook", as_of=opens.isoformat(), marks=[stock, cash])
    def check(now, row):
        qb = live_valuation.QuoteBook([row])
        return crash_risk.cash_limits(vault, pkg, [account], qb, now)

    morning = _quote(*instrument, opens, "OPEN")
    early = check(opens + timedelta(minutes=1), morning)
    assert early["mode"] == "장중 추정" and early["cash_floor"] == "충족"
    assert early["total_krw"] == Decimal("1000") and early["cash_krw"] == Decimal("600")
    assert early["price_dates"]["KR"] == [opens.isoformat()] * 2

    late = check(review, morning)
    assert late["mode"] == "확인 대기" and late["total_krw"] is None
    assert any("종가" in r for r in late["reasons"]) and any("예수금" in r for r in late["reasons"])
    closing = _quote(*instrument, close, "CLOSE", price="210")
    cash_missing = check(review, closing)
    assert cash_missing["cash_floor"] == "미확인" and len(cash_missing["reasons"]) == 1
    account["as_of"] = review.isoformat()
    verified = check(review, closing)
    assert verified["mode"] == "마감 확정" and not verified["reasons"]
    assert verified["total_krw"] == Decimal("1020")
    assert verified["account_totals"][("kis", "fixture", "KRW")]["cash"] == Decimal("600")
    assert verified["market_days"] == {"US": "2026-11-27", "KR": "2026-11-30"}
    for invalid in (_quote(*instrument, close - timedelta(minutes=1), "CLOSE"),
                    _quote(*instrument, close, "OPEN"), _quote(*instrument, close, "CLOSE", seen=opens),
                    _quote(*instrument, close - timedelta(days=3), "CLOSE"),
                    _quote(*instrument, close, "CLOSE", seen=review + timedelta(seconds=1))):
        assert check(review, invalid)["cash_floor"] == "미확인"

    _bar(pkg, instrument, "2026-11-30", 300, opens)
    assert check(review, morning)["mode"] == "확인 대기"
    _bar(pkg, instrument, "2026-11-30", 210, review)
    assert check(review, morning)["mode"] == "마감 확정"


def test_short_us_session_fx_and_venue_are_independently_verified(tmp_path):
    pkg, vault = tmp_path / "project", (tmp_path / "vault").resolve()
    pkg.mkdir()
    zone = ZoneInfo("America/New_York")
    close = datetime(2026, 11, 27, 13, tzinfo=zone)
    now = close + timedelta(hours=4)
    instrument = ("NASDAQ", "NVDA", "USD")
    account = dict(provider="kis", account="fixture", source="snapshot", as_of=now.isoformat(), marks=[
        dict(symbol="NVDA", instrument=instrument, currency="USD", qty="1", value="0"),
        dict(symbol="USD", currency="USD", qty="300", value="300")])
    fx = dict(venue="fx", symbol="USD/KRW", currency="KRW", at=close.isoformat(), seen=now.isoformat(),
              price="1300", feed="fx", page=1)
    def check(quote, fx_row):
        return crash_risk.cash_limits(vault, pkg, [account], live_valuation.QuoteBook([quote, fx_row]), now)
    regular = _quote(*instrument, close, "CLOSE")
    complete = check(regular, fx)
    assert complete["mode"] == "마감 확정" and complete["fx_at"] == fx["at"]
    assert check(_quote(*instrument, close.replace(hour=16), "CLOSE"), fx)["total_krw"] is None
    assert check(dict(regular, venue="NYSE"), fx)["cash_floor"] == "미확인"
    stale_fx = dict(fx, at=(close - timedelta(days=5)).isoformat())
    assert any("환율" in reason for reason in check(regular, stale_fx)["reasons"])
    assert check(regular, dict(fx, seen=(close - timedelta(seconds=1)).isoformat()))["total_krw"] is None
    assert complete["cash_krw"] == Decimal("390000")


def test_explicit_snapshot_zero_and_holiday_cutoff_are_preserved(tmp_path):
    pkg, vault = tmp_path / "project", (tmp_path / "vault").resolve()
    pkg.mkdir()
    previous = datetime(2026, 11, 25, 16, tzinfo=ZoneInfo("America/New_York"))
    review = previous + timedelta(days=1, hours=1)
    with store.database(vault, True) as db:
        store.save(db, "kis", "fixture", review.isoformat(),
                   [("NVDA", "USD", "1", "20"), ("USD", "USD", "0", "0")])
    _bar(pkg, ("NASDAQ", "NVDA", "USD"), "2026-11-25", 20, review)
    _fx(pkg, review)
    days = {"KR": "2026-11-26", "US": "2026-11-25"}
    automatic = crash_risk.cash_limits(vault, pkg, now=review)
    assert automatic["market_days"] == days and automatic["cash_floor"] == "미달"
    checked = crash_risk.cash_limits(vault, pkg, now=review, completed_days=days)
    assert checked["cash_floor"] == "미달" and checked["cash_krw"] == 0
    assert checked["market_days"] == days and checked["mode"] == "마감 확정"



def test_stablecoin_denominator_needs_both_rates_and_separate_fiat_evidence(tmp_path):
    pkg, vault = tmp_path / "project", (tmp_path / "vault").resolve()
    pkg.mkdir()
    ccy = dict(symbol="USDT", currency="USDT", qty="100", value="100")
    usd = dict(symbol="USD", currency="USD", qty="4", value="4")
    account = dict(provider="binance", account="fixture", source="snapshot", as_of=NOW.isoformat(), marks=[ccy, usd])
    fx = dict(venue="fx", symbol="USD/KRW", currency="KRW", at=NOW.isoformat(), seen=NOW.isoformat(), price="1000")
    usdt = dict(fx, symbol="USDT/USD", currency="USD", price="0.90")
    def check(rows):
        return crash_risk.cash_limits(vault, pkg, [account], live_valuation.QuoteBook(rows), NOW)

    result = check([fx, usdt])
    # 달러 현금 4,000원 / 분모 94,000원(USDT 포함) = 4.3%로 하한 5% 미달. USDT를 현금으로 셌다면 충족이 된다.
    assert result["cash_krw"] == 4000 and result["total_krw"] == 94000
    assert result["currency_totals"]["USDT"]["cash"] == 0
    assert result["cash_floor"] == "미달" and result["usdt_at"] == usdt["at"]
    assert check([fx])["cash_floor"] == "미확인"
    absent = check([])
    assert any("원/달러" in r for r in absent["reasons"]) and any("USDT/USD" in r for r in absent["reasons"])
    account["marks"] = [ccy]
    assert check([fx, usdt])["cash_floor"] == "미확인"


def test_unobservable_correlation_has_no_numeric_fallback():
    series = [(str(i), 100) for i in range(40)]
    assert crash_risk._corr(series, series) is None
    assert crash_risk._corr(series, series[:10]) is None
    svg = crash_risk_page.visuals.heatmap_svg("공개 종가", ["A"], ["B"], [[None]])
    assert "미확인" in svg and "+0.00" not in svg


def test_separate_cash_statement_updates_fiat_once_preserving_quantities_and_times(tmp_path):
    from private_accounts import local_sources

    pkg, vault = tmp_path / "project", tmp_path / "vault"
    (pkg / ".local").mkdir(parents=True, mode=0o700)
    csv = pkg / ".local" / local_sources.CASH_FILE
    equity = ("NASDAQ", "NVDA", "USD")
    last_balance = NOW - timedelta(days=8)
    close = datetime(2026, 11, 27, 13, tzinfo=ZoneInfo("America/New_York"))
    position = dict(symbol="NVDA", currency="USD", qty="2", value="20", instrument=equity)
    old_cash = dict(symbol="USD", currency="USD", qty="3", value="3")
    account = dict(provider="kis", account="fixture", source="snapshot", as_of=last_balance.isoformat(),
                   marks=[position, old_cash])
    quote = _quote(*equity, close, "CLOSE", price="10")
    fx = dict(venue="fx", symbol="USD/KRW", currency="KRW", at=close.isoformat(), seen=NOW.isoformat(), price="1000")
    book = live_valuation.QuoteBook([quote, fx])
    def limits():
        return crash_risk.cash_limits(vault, pkg, [account], book, NOW)
    def write_rows(*lines):
        csv.write_text("provider,account,currency,balance,as_of\n" + "\n".join(lines))
    write_rows("kis,fixture,USD,,")
    assert limits()["cash_floor"] == "미확인"
    write_rows(f"kis,fixture,USD,50,{NOW.isoformat()}")
    result = limits()
    assert result["cash_krw"] == 50000 and result["total_krw"] == 70000
    assert result["cash_coverage"] == dict(accounts=1, expected=1, missing=0, stale=0, missing_accounts=0)
    assert result["balance_dates"] == [last_balance.isoformat()] * 2
    assert result["cash_dates"] == [NOW.isoformat()] * 2
    assert result["mode"] == "기존 보유수량 기준 추정"
    assert account["marks"] == [position, old_cash] and account["as_of"] == last_balance.isoformat()
    write_rows(f"kis,fixture,USD,0,{NOW.isoformat()}")
    assert limits()["cash_floor"] == "미달" and limits()["cash_krw"] == 0
    for line in [f"kis,fixture,USD,0,{(NOW + timedelta(seconds=1)).isoformat()}",
                 "kis,fixture,USD,0,", f"kis,other,USD,0,{NOW.isoformat()}",
                 f"kis,fixture,USD,0,{NOW.isoformat()}\nkis,fixture,USD,4,{NOW.isoformat()}"]:
        write_rows(line)
        assert limits()["total_krw"] is None


def test_cash_only_gap_exposes_verified_subtotal_without_promoting_incomplete_limits(tmp_path):
    pkg, directory = tmp_path / "project", tmp_path / "vault"
    pkg.mkdir()
    with store.database(directory, True) as db:
        store.save(db, "kis", "fixture", NOW.isoformat(), [("005930", "KRW", "65", "65")])
    assert crash_risk.cash_limits(directory, pkg, now=NOW)["cash_scenario"] is None
    _bar(pkg, ("KRX", "005930", "KRW"), "2026-11-27", 1, NOW)
    limits = crash_risk.cash_limits(directory, pkg, now=NOW)
    # 하한 5%: (0 + x) / (65 + x) >= 5%를 만족하는 가장 작은 정수 x = 4 (3이면 4.4%로 미달).
    assert limits["cash_scenario"] == dict(invested_krw=65, needed_krw=4)
    assert limits["total_krw"] is None and limits["cash_floor"] == "미확인"
    doc = crash_risk.refresh(pkg, directory, fetcher=_fake_macro_yahoo, now=NOW)
    assert "cash_scenario" not in doc["limits"] and "cash_targets" not in doc["limits"]
    crash_risk.record_cash_statement(directory, pkg, dict(cash_key="kis|fixture|KRW", balance="4",
                                     as_of=NOW.isoformat()), NOW)
    after = crash_risk.cash_limits(directory, pkg, now=NOW)
    assert after["cash_scenario"] is None and after["cash_floor"] == "충족" and after["total_krw"] == 69


def test_simultaneous_cash_updates_preserve_other_statements_and_blanks(tmp_path):
    pkg = tmp_path / "project"
    (pkg / ".local").mkdir(mode=0o700, parents=True)
    path = pkg / ".local" / local_sources.CASH_FILE
    path.write_text("provider,account,currency,balance,as_of\nkis,other,USD,,\n")
    keys = [("kis", "fixture", "KRW"), ("kis", "fixture", "USD")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda key: local_sources.save_cash_observation(pkg, key, "0", NOW, NOW), keys))
    assert path.stat().st_mode & 0o777 == 0o600
    assert "kis,other,USD,," in path.read_text()
    assert local_sources.cash_observations(pkg, NOW) == {key: (NOW, Decimal(0)) for key in keys}


def test_meritz_deposit_uses_current_krw_and_preserves_failure(tmp_path, monkeypatch):
    from private_accounts import exchanges, local_sources
    from decimal import Decimal
    import pytest

    key = ("meritz", "general", "KRW")
    monkeypatch.setattr(local_sources, "workbook_accounts", lambda path: (None, {key[:2]: {"label": "일반"}}))
    monkeypatch.setattr(local_sources, "credential_groups",
                        lambda path: {"meritz_general": {"key": "dummy", "secret": "dummy"}})
    reply = dict(rsp_cd="5766", tr_cont="0", data=dict(tfam=0, d2_aft_tfam=50, oder_able_cash_amt=70))
    monkeypatch.setattr(exchanges, "meritz_deposit", lambda pair: exchanges.meritz_deposit_value(reply))
    exchanges.sync_meritz_deposit(tmp_path)
    ledger = tmp_path / ".local" / local_sources.CASH_FILE
    saved = ledger.read_bytes()
    assert exchanges.meritz_deposit_value(reply) == Decimal(0)
    for invalid in (dict(tfam=None), dict(d2_aft_tfam=5), dict(tfam=True), dict(tfam=-1)):
        reply["data"] = invalid
        with pytest.raises(ValueError):
            exchanges.sync_meritz_deposit(tmp_path)
        assert ledger.read_bytes() == saved


def test_index_etfs_leave_concentration_and_leverage_counts_through_underlying(tmp_path):
    pkg, directory = tmp_path / "project", (tmp_path / "vault").resolve()
    pkg.mkdir()
    names = ("069500", "NVDL", "NVDA", "C1", "C2", "005930", "SOXS")
    for symbol in names:
        _bar(pkg, ("KRX", symbol, "KRW"), "2026-11-27", 1, NOW)

    def check(minutes, values):
        stamp = NOW + timedelta(minutes=minutes)
        rows = [(s, "KRW", str(v), str(v)) for s, v in values] + [("KRW", "KRW", "10", "10")]
        with store.database(directory, True) as db:
            store.save(db, "kis", "fixture", stamp.isoformat(), rows)
        return crash_risk.refresh(pkg, directory, fetcher=_fake_macro_yahoo, now=stamp)

    # 분산 ETF 60%는 단일 종목이 아니다. 남은 종목은 20%·10%라 한도 안.
    etf = check(0, [("069500", 60), ("C1", 20), ("C2", 10)])
    assert etf["limits"]["concentration"] == "충족"
    assert etf["exposures"]["top1_pct"] == 20.0
    # 2배 단일종목 레버리지 10%는 기초 종목 20%로 세어 원주 6%와 합친다 → 26% > 25%.
    levered = check(1, [("069500", 54), ("NVDL", 10), ("NVDA", 6), ("C1", 20)])
    assert levered["limits"]["concentration"] == "초과"
    assert levered["exposures"]["top1_pct"] == 26.0
    # 반도체 3배 인버스 10%는 AI 노출을 30%p 줄인다 → 50 - 30 = 20%. C1은 비AI로 분류해 둔다.
    pid = intel.position_id("kis", "fixture", "C1", "KRW")
    intel.update_json(pkg, intel.NOTES, {}, lambda _: {"tags": {pid: ["factor:non_ai_semi"]}})
    hedged = check(2, [("005930", 50), ("SOXS", 10), ("C1", 30)])
    assert hedged["exposures"]["ai_semi_pct"] == 20.0
    assert hedged["limits"]["ai_cap"] == "충족"
