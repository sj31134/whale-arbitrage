from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import http.client
import json
import threading
from urllib.parse import urlsplit

from agents import desk_variables, intelligence, market_prices, public_variables
from agents.portfolio import portfolio_accounts
from private_accounts import live_panel, live_valuation as live, monitor, store, view


def inputs(tmp_path):
    package, directory = tmp_path.resolve() / "project", tmp_path.resolve() / "vault"
    package.mkdir()
    when = datetime.now(timezone.utc) - timedelta(days=1)
    with store.database(directory, True) as db:
        store.save(db, "upbit", "fixture", when.isoformat(), [("ALPHA", "KRW", "2", "20"), ("KRW", "KRW", "20", "20")])
        store.save(db, "kis", "fixture", when.isoformat(), [("US-ALPHA", "KRW", "1", "1234")])
    return package, directory, when


def test_two_ticks_update_cache_account_weights_stress_and_http(tmp_path, dashboard_http):
    package, directory, when = inputs(tmp_path)
    now = datetime.now(timezone.utc)
    ms = int(now.timestamp()*1000)
    price = 20

    def fetch(src):
        if src["url"] == market_prices.endpoint("upbit"):
            return json.dumps([dict(market="KRW-ALPHA", trade_timestamp=ms, trade_price=price)]).encode()
        if src["url"] == market_prices.endpoint("NASDAQ"):
            return json.dumps(dict(totalCount=1, stocks=[dict(symbolCode="ALPHA", closePrice="2",
                              localTradedAt=now.isoformat())])).encode()
        if src["url"] == market_prices.endpoint("fx"):
            return json.dumps(dict(reutersCode="FX_USDKRW", closePrice="1,300", localTradedAt=now.isoformat())).encode()
        raise OSError

    live.refresh(package, fetch)
    b = intelligence.board(directory, package, quote_book=live.read(package))
    account = next(a for a in b["accounts"] if a["provider"] == "upbit")
    assert account["marks"][0]["weight_pct"] == "66.6667"
    assert next(a for a in b["accounts"] if a["provider"] == "kis")["totals"]["KRW"] == "2600"
    assert "금리" in live_panel.panel(directory, package)
    assert "-13.33%p" in monitor.stress_panel(b["positions"], "/fixture", "pullback")

    with dashboard_http(directory, package) as (url, client):
        def get(suffix, headers=None):
            client.request("GET", urlsplit(url).path + suffix, headers=headers or {})
            response = client.getresponse()
            return response.status, response.read().decode()
        s, page = get("/desk/manager")
        assert s == 200 and "live.js" in page and "66.67%" in page
        price, ms = 40, ms + 2
        live.refresh(package, fetch)
        s, fragment = get("/desk/manager", {"X-Live-Sections": "1"})
        assert s == 200 and "80%" in fragment and 'id="live-values"' in fragment
        s, research_update = get("/desk/manager?screen=US", {"X-Live-Sections":"1", "X-Research-Sections":"1"})
        assert s == 200 and "80%" in research_update
        assert research_update.count('class="analyst-link"') == len(intelligence.DOMAINS)
        assert research_update.count('class="category-link"') == len(intelligence.catalog())
        assert "-16.00%p" in get("/portfolio")[1]
        assert "80%" in get("/accounts")[1]
        assert get("/live.js")[0] == 200
    # Changing price must never rewrite the accountant's recorded snapshot.
    assert next(a for a in portfolio_accounts(directory, package) if a["provider"] == "upbit")["totals"]["KRW"] == "40"
    price, ms = 3, ms - 5000
    live.refresh(package, fetch)
    book = live.read(package)
    assert book.match("upbit", "ALPHA", "KRW")["price"] == "40"
    def failed(_):
        raise OSError
    live.refresh(package, failed)
    assert live.read(package).match("upbit", "ALPHA", "KRW")["price"] == "40"
    assert live.read(package).sources["upbit"]["status"] != "수집 완료"


def test_lots_and_cost_currency_missing_values_and_ambiguous_identity():
    now = datetime.now(timezone.utc)
    before = (now - timedelta(days=1)).isoformat()
    row = dict(venue="KRX", symbol="000001", currency="KRW", name="테스트", english="", price="15",
               at=now.isoformat(), session="OPEN", delay="", feed="KOSPI", page=1)
    book = live.QuoteBook([row])
    raw = [("테스트", "KRW", "1", "10"), ("테스트", "KRW", "2", "20"), ("B", "KRW", "1", None)]
    marks = live.mark_account(book, "kis", raw, {("테스트", "KRW"): Decimal(6)}, before)
    m = next(m for m in marks if m["symbol"] == "테스트")
    assert (m["value"], m["gain"], m["rate"], m["weight_pct"]) == (45, 21, Decimal("87.5"), None)
    assert live.QuoteBook([row, dict(row, symbol="000002")]).match("kis", "테스트", "KRW") is None
    m, = live.mark_account(book, "kis", raw[:1], {}, (now+timedelta(hours=1)).isoformat())
    assert m["value"] == 10 and m["price"] is None and m["gain"] is None
    wrong = dict(row, venue="NASDAQ", currency="USD")
    assert live.mark_account(live.QuoteBook([wrong]), "kis", raw[:1], {}, before)[0]["state"] == "환율 미확인"


def test_public_crypto_variables_and_streams(tmp_path):
    package, _, _ = inputs(tmp_path)
    ms = int((datetime.now(timezone.utc)-timedelta(seconds=1)).timestamp()*1000)
    def fetch(s):
        if "orderbook" in s["url"]:
            level = dict(bid_size=2, bid_price=10, ask_size=1, ask_price=12)
            return json.dumps([dict(market="KRW-"+a, timestamp=ms, orderbook_units=[level]*5)
                               for a in public_variables.SAMPLE]).encode()
        asset = "BTC" if "BTCUSDT" in s["url"] else "ETH"
        obj = dict(symbol=asset+"USDT", openInterest="1234", time=ms)
        if "fundingRate" in s["url"]:
            obj = [dict(symbol=asset+"USDT", fundingRate="-0.0002", fundingTime=ms)]
        return json.dumps(obj).encode()
    public_variables.refresh(package, fetch)
    rows = desk_variables.read(package, "crypto")
    assert len(rows) == 6 and any("매수 100 / 매도 60" in r["value"] for r in rows)
    assert any(r["key"] == "funding" and Decimal(r["value"].split()[0]) == Decimal("-0.02") for r in rows)
    raw = dict(type="ticker", code="KRW-ALPHA", trade_price=13, trade_timestamp=ms)
    assert market_prices.stream_rows("upbit_stream", json.dumps(raw))[0]["symbol"] == "ALPHA"
    raw = [dict(e="24hrMiniTicker", s="ALPHAUSDT", c="12", v="1", E=ms)]
    assert market_prices.stream_rows("binance_stream", json.dumps(raw))[0]["price"] == "12"
    assert not market_prices.stream_rows("binance_stream", "[]")


def test_delayed_public_variable_response_survives_newer_failure(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import socket
    from urllib.error import URLError

    package = tmp_path.resolve()
    key = "funding_BTC"
    monkeypatch.setattr(public_variables, "URLS", {key: public_variables.URLS[key]})
    stamp = int((datetime.now(timezone.utc) - timedelta(seconds=3)).timestamp()) * 1000
    def response(ms):
        return json.dumps([dict(symbol="BTCUSDT", fundingRate="0.0002", fundingTime=ms)])
    def dns(_):
        raise URLError(socket.gaierror("private diagnostics"))
    block = threading.Event()
    release = threading.Event()
    def delayed(_):
        block.set()
        assert release.wait(10)
        return response(stamp)

    with ThreadPoolExecutor(max_workers=1) as worker:
        pending = worker.submit(public_variables.refresh, package, delayed)
        try:
            assert block.wait(10)
            assert public_variables.refresh(package, dns)[key] == "원천 도메인 이름 조회 실패(DNS)"
            failure = intelligence.private_json(package, public_variables.CACHE, {})[key]
        finally:
            release.set()
        assert pending.result()[key] == "수집 완료"
    state = intelligence.private_json(package, public_variables.CACHE, {})[key]
    assert (state["attempt"], state["status"]) == (failure["attempt"], failure["status"])
    row, = state["rows"]
    assert row["checked"] == state["success"] and state["success"] >= failure["attempt"]
    assert datetime.fromisoformat(row["observed"]).timestamp() == stamp / 1000

    public_variables.refresh(package, lambda _: response(stamp-1000))
    later = intelligence.private_json(package, public_variables.CACHE, {})[key]
    assert later["rows"] == state["rows"] and later["success"] >= state["success"]



def test_independent_capture_and_provider_schema(tmp_path):
    package, _, _ = inputs(tmp_path)
    now = datetime.now(timezone.utc)
    at = (now-timedelta(seconds=1)).isoformat()
    obj = {"exchangeInfo": dict(reutersCode="FX_USDKRW", localTradedAt=at, closePrice="1,300.1")}
    quotes, pages = market_prices.parse("fx", json.dumps(obj))
    assert pages == 1 and quotes[0]["price"] == "1300.1"
    intelligence.import_capture(package, "FX_USDKRW", now.isoformat(), [dict(at=at, price="1300.1")])
    intelligence.import_capture(package, "upbit_sample", now.isoformat(), [dict(
        market="KRW-BTC", trade_price="100", trade_timestamp=int((now.timestamp()-2)*1000), signed_change_rate="0")])
    b = live.read(package)
    assert b.fx["manual"] and b.match("upbit", "BTC", "KRW")["price"] == "100"
    assert "upbit" not in b.sources
    day = now.date().isoformat()
    intelligence.import_capture(package, "DGS10", now.isoformat(), [dict(day=day, value="4.9")])
    assert "4.9 %" in live_panel.variables(package) and "원문 확인" in live_panel.variables(package)


def test_authenticated_server_releases_fixed_listener_for_update(tmp_path, listener):
    from private_accounts import dashboard_launcher as launcher
    package, directory, _ = inputs(tmp_path)
    key = launcher.identity(package)
    server, _ = listener(directory, port=0, package=package, identity_key=key)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        assert launcher.running(key, port=server.server_port, build=launcher.build_id(package))
        assert launcher.running(key, port=server.server_port, request_stop=True)
        worker.join(timeout=3)
        assert not worker.is_alive()
    finally:
        server.shutdown()
        server.server_close()

def test_workbook_price_then_fx_revalues_both_weights_and_screen(tmp_path):
    import os
    from openpyxl import Workbook
    from private_accounts import local_sources

    package = tmp_path.resolve() / "project"
    package.mkdir()
    directory = tmp_path.resolve() / "vault"
    path = package / "accounts_stocks.xlsx"
    wb = Workbook()
    sheet = wb.active
    sheet.append([*local_sources.FIELDS, "시장", "종목코드"])
    for name, qty, value, cost, market, code in (
        ("합성 주식", 2, 200, 80, "US", "FIXTURE"),
        ("KRW", 100, 100, 1, None, None),
    ):
        sheet.append(["한국투자증권", "fixture", name, None, None, qty, value, cost, None, market, code])
        for col in (7, 8):
            sheet.cell(sheet.max_row, col).number_format = '"₩"#,##0'
    wb.save(path)
    path.chmod(0o600)
    now = datetime.now(timezone.utc)
    os.utime(path, (now.timestamp()-3600,)*2)
    def check(price, fx, expected):
        def fetch(src):
            when = now.isoformat()
            if src["url"] == market_prices.endpoint("NASDAQ"):
                return json.dumps(dict(totalCount=1, stocks=[dict(symbolCode="FIXTURE",
                    closePrice=price, localTradedAt=when, marketStatus="OPEN")])).encode()
            if src["url"] == market_prices.endpoint("fx"):
                return json.dumps(dict(reutersCode="FX_USDKRW", closePrice=fx, localTradedAt=when)).encode()
            raise OSError
        live.refresh(package, fetch)
        book = live.read(package)
        accounts = portfolio_accounts(directory, package, quote_book=book)
        cash, stock = accounts[0]["marks"]
        assert (stock["value"], stock["gain"], stock["rate"], stock["weight_pct"], cash["weight_pct"]) == expected
        page = live_panel.panel(directory, package, book, accounts)
        assert all(cell in page for cell in (f'<td>{live_panel.fmt(stock["value"])}</td>',
                   live_panel.signed(stock["gain"]), f'<td>{live_panel.fmt(cash["weight_pct"])}%</td>',
                   "해당 시세 마지막 수신", "화면 자료 조회"))
    check(10, 10, (200, 40, 25, "66.6667", "33.3333"))
    check(15, 10, (300, 140, Decimal("87.5"), "75", "25"))
    check(15, 20, (600, 440, 275, "85.7143", "14.2857"))


def test_quote_quality_keeps_instrument_basis_and_market_dates():
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    older = (now - timedelta(days=5)).isoformat()
    ledger = (now - timedelta(days=10)).isoformat()
    row = dict(venue="NASDAQ", symbol="ALPHA", currency="USD", name="fixture", english="",
               price="10", at=older, seen=stamp, session="CLOSED", delay="", feed="NASDAQ", page=1)
    token = dict(row, venue="KRAKEN_X", symbol="ALPHAX", at=stamp, price="12", session="", feed="kraken_x")
    book = live.QuoteBook([row, token, dict(row, symbol="BETA", at=stamp)],
                          [dict(feed="NASDAQ", status="일부 누락")])
    assert book.match("kis", "ALPHA", "USD", ["underlying:US:ALPHA"]) is None
    assert book.match("kis", "ALPHA", "USD", ["invalid:workbook"]) is None
    marked, = live.mark_account(book, "kis", [("ALPHA", "USD", "1", "8")], {}, ledger)
    assert "종가" in marked["state"] and "지연" in marked["state"] and "저장값" in marked["state"]
    assert marked["seen"] == stamp and marked["at"] == older
    tagged = {("ALPHA", "USD"): ["underlying:US:ALPHA", "token:XT:ALPHAX"]}
    marked, = live.mark_account(book, "kis", [("ALPHA", "USD", "1", "8")], {}, ledger, identifiers=tagged)
    assert marked["value"] == 12 and "토큰 자체 가격" in marked["state"]
    halted = live.QuoteBook([dict(row, session="HALT")])
    marked, = live.mark_account(halted, "kis", [("ALPHA", "USD", "1", "8")], {}, ledger)
    assert "거래 정지" in marked["state"]


def test_binance_usdt_to_usd_conversion_and_identifier_suggestions():
    now = datetime.now(timezone.utc)
    stamp = now.isoformat()
    ledger = (now - timedelta(days=1)).isoformat()
    usdt_payload = json.dumps({"error": [], "result": {"USDTZUSD": {"c": ["0.998", "10"], "v": ["5", "100"]}}})
    (fx_row,), _ = market_prices.parse("usdt_usd", usdt_payload)
    assert fx_row["venue"] == "fx" and fx_row["symbol"] == "USDT/USD" and fx_row["price"] == "0.998"
    coin = dict(venue="binance", symbol="ALPHA", currency="USDT", name="", english="",
                price="10", at=stamp, seen=stamp, session="", delay="", feed="binance", page=1)
    krx = dict(venue="KRX", symbol="138040", currency="KRW", name="메리츠금융지주", english="",
               price="123000", at=stamp, seen=stamp, session="OPEN", delay="", feed="KOSPI", page=1)
    no_fx_book = live.QuoteBook([coin, krx])
    assert live.mark_account(no_fx_book, "binance", [("ALPHA", "USD", "2", "18")], {}, ledger)[0]["state"] == "환율 미확인"
    book = live.QuoteBook([{**fx_row, "seen": stamp, "feed": "usdt_usd", "page": 1}, coin, krx],
                          [dict(feed="binance", status="수집 완료"), dict(feed="usdt_usd", status="수집 완료")])
    marked, = live.mark_account(book, "binance", [("ALPHA", "USD", "2", "18")], {("ALPHA", "USD"): Decimal("2")}, ledger)
    assert marked["value"] == Decimal("19.96") and marked["gain"] == Decimal("3.96") and marked["state"] == "시세 반영"
    cands = live.suggest_identifiers(book, "kis", "메리금융지주", "KRW")
    assert cands == [("stock:KR:138040", "메리츠금융지주")]


def test_last_close_and_receipt_age_use_market_session_and_each_rows_receipt():
    # Friday was the US early close following Thanksgiving. Monday is still premarket.
    now = datetime.fromisoformat("2026-11-30T05:10:00+00:00")
    before = (now - timedelta(days=10)).isoformat()
    row = dict(venue="NASDAQ", symbol="ALPHA", currency="USD", name="", english="", price="10",
               at="2026-11-27T13:00:00-05:00", seen=now.isoformat(), session="CLOSE",
               delay="0", feed="NASDAQ", page=2)
    success = dict(feed="NASDAQ", status="일부 실패 · 일부 누락", success=now.isoformat())
    def state(row, source, when=now):
        book = live.QuoteBook([row], [source])
        mark, = live.mark_account(book, "kis", [("ALPHA", row["currency"], "1", "8")], {}, before, now=when)
        assert mark["at"] == row["at"] and mark["seen"] == row["seen"]
        return mark["state"]
    assert state(row, success) == "종가 · 최근 완료 거래일"
    assert state(row, success, now + timedelta(hours=10)).startswith("직전 종가 · 당일 장중 시세 대기")
    assert state(dict(row, at="2026-11-25T16:00:00-05:00"), success) == "종가 · 최근 완료 거래일보다 지연"
    earlier = (now - timedelta(minutes=12)).isoformat()
    open_row = dict(row, venue="KRX", currency="KRW", session="OPEN", at=earlier, feed="KOSPI")
    success = dict(success, feed="KOSPI")
    assert state(open_row, success) == "최근 수신 · 가격 기준 12분 전"
    old = dict(open_row, seen=earlier)
    assert state(old, success) == "시장 목록 수신 중 · 종목 수신 12분 전 · 저장값"
    failed = dict(success, attempt=now.isoformat(), success=earlier, status="HTTP 429")
    assert state(old, failed) == "시세 수신 지연 · 저장값"
    assert not live.recent_receipt(dict(success, attempt=(now + timedelta(seconds=1)).isoformat()), now)
    assert not live.recent_receipt(dict(success, success=(now + timedelta(seconds=1)).isoformat()), now)


def test_public_listing_rotation_bounds_rate_limits_and_skips_closed_venues():
    from urllib.error import HTTPError
    from urllib.parse import parse_qs
    when = datetime.now(timezone.utc).isoformat()
    def fetch(src):
        url = src["url"]
        page = int(parse_qs(urlsplit(url).query)["page"][0])
        if "KOSPI" in url and page == 4:
            raise HTTPError(url, 429, "Rate limited", {}, None)
        row = dict(itemCode="000001", symbolCode="ALPHA", closePrice="10", localTradedAt=when,
                   marketStatus="CLOSE" if "NYSE" in url else "OPEN")
        return json.dumps({"totalCount": 1800, "stocks": [row]}).encode()
    selected = ("KOSPI", "KOSDAQ", "NYSE")
    samples = market_prices.collect({feed: 2 for feed in selected}, fetch, selected=selected)
    pages = {feed: [row[1] for row in samples if row[0] == feed] for feed in selected}
    assert pages == {"KOSPI": [1, 2, 3, 4], "KOSDAQ": [1, 2, 3, 4], "NYSE": [1, 2]}
    samples = market_prices.collect({"KOSDAQ": 10}, fetch, selected=("KOSDAQ",))
    assert [r[1] for r in samples] == [1, *range(10, 10 + market_prices.ACTIVE_LISTING_PAGES)]


def test_page_receipts_and_retry_survive_a_later_successful_page(tmp_path):
    from urllib.parse import parse_qs
    when = datetime.now(timezone.utc).isoformat()
    def fetch(src):
        page = int(parse_qs(urlsplit(src["url"]).query)["page"][0])
        rows = [dict(itemCode=f"{page:06d}", closePrice="10", localTradedAt=when, marketStatus="OPEN")]
        if page == 3:
            rows.append({})
        return json.dumps({"totalCount": 240, "stocks": rows}).encode()
    for next_page in (3, 2):
        assert live.refresh(tmp_path, fetch, selected=("KOSDAQ",)) == {"KOSDAQ": "일부 실패 · 일부 누락"}
        with live.connection(tmp_path) as db:
            source = db.execute("SELECT * FROM source").fetchone()
            pages = dict(db.execute("SELECT page,seen FROM quote"))
        assert pages[1] < pages[4] == source["success"]
        assert source["attempt"] <= pages[1]
        assert source["next_page"] == next_page


def test_krx_quote_after_the_regular_close_uses_the_regular_session_close():
    """2026-12-04 실제 사례: 20:20에 받은 네이버 목록 가격은 넥스트레이드 시간외 체결가(190,900)였고
    거래소 정규장 종가는 188,800이었다. 정규장 일봉이 있으면 그 값을 현재가로 쓴다."""
    ledger = "2026-11-22T05:00:00+00:00"
    row = dict(venue="KRX", symbol="000001", currency="KRW", name="가나전자", english="", price="190900",
               at="2026-12-04T11:20:24+00:00", seen="2026-12-04T11:20:30+00:00", session="CLOSE", delay="", feed="KOSPI", page=1)
    bars = {("KRX", "000001", "KRW"): [("2026-12-03", "201000"), ("2026-12-04", "188800")]}
    ids = {("가나전자", "KRW"): ["stock:KR:000001"]}
    book = live.QuoteBook([row], [dict(feed="KOSPI", status="수집 완료", success="2026-12-04T11:20:30+00:00")])
    book.regular_bars = lambda key: bars.get(tuple(key), [])
    marked, = live.mark_account(book, "kis", [("가나전자", "KRW", "10", "1900000")], {}, ledger, identifiers=ids)
    assert marked["price"] == 188800 and marked["value"] == 1888000 and marked["market_price"] == "188800"
    assert "12.04 정규장 종가" in marked["state"]
    # 오늘 정규장 일봉이 아직 없으면 받은 값을 그대로 둔다
    book.regular_bars = lambda key: [("2026-12-03", "201000")]
    marked, = live.mark_account(book, "kis", [("가나전자", "KRW", "10", "1900000")], {}, ledger, identifiers=ids)
    assert marked["price"] == 190900 and "정규장 종가" not in marked["state"]
    # 장중 시세는 그대로
    live_row = dict(row, at="2026-12-04T05:00:00+00:00", price="189500")
    book = live.QuoteBook([live_row], [dict(feed="KOSPI", status="수집 완료", success="2026-12-04T05:00:10+00:00")])
    book.regular_bars = lambda key: bars.get(tuple(key), [])
    marked, = live.mark_account(book, "kis", [("가나전자", "KRW", "10", "1900000")], {}, ledger, identifiers=ids)
    assert marked["price"] == 189500
    # 개장 전(넥스트레이드 프리마켓) 시세는 직전 정규장 종가
    early = dict(row, at="2026-12-07T23:30:00+00:00", price="187000")   # 12/08 08:30 KST
    book = live.QuoteBook([early], [dict(feed="KOSPI", status="수집 완료", success="2026-12-07T23:30:10+00:00")])
    book.regular_bars = lambda key: bars.get(tuple(key), [])
    marked, = live.mark_account(book, "kis", [("가나전자", "KRW", "10", "1900000")], {}, ledger, identifiers=ids)
    assert marked["price"] == 188800
