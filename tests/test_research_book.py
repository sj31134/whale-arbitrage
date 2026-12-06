import json
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from agents import intelligence as intel
from private_accounts import (daily_review, monitor, reports, research_archive as archive,
                              research_book as book, research_page as page)


@pytest.fixture
def journal(tmp_path, monkeypatch):
    package = tmp_path.resolve() / "workspace"
    package.mkdir()
    class Clock(datetime):
        instant = datetime(2024, 1, 2, 10, tzinfo=intel.KST)
        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)
    monkeypatch.setattr(book, "datetime", Clock)
    src = {"url": "https://example.org/filing", "label": "공시", "as_of": "2024-01-02T09:00:00+09:00"}
    rid = reports.publish(package, "equities", dict(title="원문 연구", conclusion="관찰", revisit="매출 감소",
        downside="수요 감소", as_of=src["as_of"], status="관찰", sources=[src]))
    f = dict(idea="a"*32, asset="sample <A>", benchmark="index", currency="USD", report=rid,
             observed=src["as_of"], entry="80", benchmark_entry="1000", bear="60", base="100", bull="140",
             fees="10", slip="20", catalyst="실적 공시", invalidate="매출 감소", due="2024-01-12",
             price_source=src["url"], benchmark_source="https://example.org/index")
    return package, Clock, f


def test_forward_marks_archive_and_idempotence(journal):
    package, clock, fields = journal
    assert book.entries(package) == []
    assert not (package/".local"/book.DB).exists()
    book.record(package, fields)
    book.record(package, fields)
    assert len(book.entries(package)) == 1
    a = book.entries(package)[0]["a"]
    m = book.metrics(a)
    assert m["expected"] == Decimal("29.70") and m["margin"] == 20 and m["qualifies"]
    with pytest.raises(ValueError):
        book.record(package, dict(fields, fees="11"))
    with pytest.raises(ValueError):
        book.record(package, dict(fields, idea="b"*32, fees="NaN"))
    mark = dict(idea=fields["idea"], exit="100", benchmark_exit="1000", observed=fields["observed"],
                source=fields["price_source"], benchmark_source=fields["benchmark_source"])
    with pytest.raises(ValueError):
        book.mark(package, mark, opening=True)
    mark["observed"] = (clock.instant + timedelta(minutes=5)).isoformat()
    clock.instant += timedelta(minutes=6)
    book.mark(package, mark, opening=True)
    book.mark(package, mark, opening=True)
    end = dict(mark, verdict="가설 지지", reason="수요 확인", exit="110", benchmark_exit="1040")
    with pytest.raises(ValueError):
        book.mark(package, end)
    end["observed"] = (clock.instant + timedelta(days=10)).isoformat()
    clock.instant += timedelta(days=11)
    book.mark(package, end)
    book.mark(package, end)
    with pytest.raises(ValueError):
        book.mark(package, dict(end, exit="120"))
    row, = book.entries(package)
    assert book.performance(row) == (Decimal("9.7"), Decimal("4.0"), Decimal("5.7"))
    rendered = page.render(package, "/test", "test", "").decode()
    assert "sample &lt;A&gt;" in rendered and "+5.70%p" in rendered
    assert "초보자용 가설 연구장 활용법" in rendered and "시나리오 가격 범위" in rendered
    backup = archive.snapshot(package)
    recovered = archive.recover(package, backup)
    assert book.entries(recovered) == [row] and reports.read(recovered) == reports.read(package)
    assert set(p.name for p in (recovered/".local").iterdir()) == set(archive.FILES)
    with pytest.raises(ValueError):
        archive.recover(package, backup)
    damaged = package/".local"/"research-archives"/backup/reports.FILE
    damaged.write_bytes(b"{}")
    with pytest.raises(ValueError, match="체크섬"):
        archive.recover(package, backup)


def test_comparison_status_and_export_allowlist(journal):
    package, _, f = journal
    book.record(package, f)
    book.record(package, dict(f, idea="b"*32, asset="SECOND", bull="190"))
    cmp = page.comparison(book.entries(package))
    assert cmp.index("SECOND") < cmp.index("sample")
    mixed = book.entries(package)
    mixed[0]["a"]["currency"] = "KRW"
    assert not page.comparison(mixed)
    intel.update_json(package, intel.CACHE, {}, lambda _: {"financial_conditions/DGS10": dict(
        status="네트워크 오류", attempt="2024-01-04T18:00:00+09:00", collected="2024-01-03T10:00:00+09:00",
        items=[dict(as_of="2024-01-02")])})
    panel = page.feed_health(package)
    assert all(x in panel for x in ["네트워크 오류","2024-01-03 10:00", "2024-01-02"])
    flow = dict(market="market", period="day", as_of="2024-01-02", metric="net", unit="unit",
                theme="theme", net="+5", source="https://example.org/data")
    day = "2024-01-03"
    intel.update_json(package, daily_review.FILE, {}, lambda _: {day: dict(generated=f["observed"],
        flows=[flow], account_dates=["private-sentinel"], observations=["private-observation"])})
    archive.market_note(package, day)
    note = (package/".local"/"market-notes"/(day+".md")).read_text()
    assert "private-" not in note and flow["source"] in note
    with pytest.raises(ValueError):
        archive.market_note(package, "2024-01-04")


def test_stress_does_not_duplicate_overlapping_roles():
    pos = dict(provider="kis", account="fake", currency="USD", role=None, as_of="2024-01-02T00:00:00+00:00")
    rows = [dict(pos, symbol="A", tasks={"equities":"보유 분석", "us_small_cap_high_beta":"검증"}, weight_pct="50"),
            dict(pos, symbol="USD", tasks={}, weight_pct="40"),
            dict(pos, symbol="B", tasks={"equities":"증권 계좌 상품 유형 확인"}, weight_pct="10")]
    html = monitor.stress_panel(rows, "/test", "severe")
    assert "90.00%" in html and "-15.00%p" in html and "1행" in html
    assert "산정 보류" in monitor.stress_panel([dict(rows[0], weight_pct=None)], "/test", "severe")
    limits = dict(cash_floor="충족", mode="마감 확정", reasons=[],
                  account_totals={("kis", "fake", "USD"): dict(total=Decimal(100), cash=Decimal(40))})
    conc = monitor.concentration_panel(rows, None, "/test", limits)
    assert "소수 집중 · 현금 버퍼 실전 점검" in conc and "40.0%" in conc and "충족" in conc
    pending = monitor.concentration_panel(rows, None, "/test", dict(
        cash_floor="미확인", mode="확인 대기", reasons=["예수금 행 확인"], account_totals={}))
    assert "예수금 행 확인" in pending and "40.0%" not in pending
    fake_accs = [
        dict(provider="kis", account="main", marks=[
            dict(symbol="A", currency="KRW", qty="2", price=Decimal("80"), value=Decimal("160"),
                 gain=Decimal("-40"), rate=Decimal("-20"), weight_pct="80", state="시세 반영", instrument=("KRX", "005935", "KRW")),
            dict(symbol="KRW", currency="KRW", qty="40", price=Decimal("1"), value=Decimal("40"),
                 gain=Decimal("0"), rate=Decimal("0"), weight_pct="20", state="통화 잔액", instrument=None),
        ]),
        dict(provider="mirae", account="isa", marks=[
            dict(symbol="A", currency="KRW", qty="1", price=Decimal("80"), value=Decimal("80"),
                 gain=Decimal("-10"), rate=Decimal("-11.1"), weight_pct="100", state="시세 반영", instrument=("KRX", "005935", "KRW")),
        ]),
    ]
    cockpit = page.action_cockpit(None, None, "/test", quote_book=monitor.live_valuation.QuoteBook(), accounts=fake_accs)
    assert "한눈에 보는 내 계좌 손실 복기" in cockpit and "본전 100" in cockpit and "행동 지침표" in cockpit
    # The second account has no evidence for its cash balance.
    assert "전체 포트폴리오 현금 하한(5%) · 미확인" in cockpit
    assert all(word not in cockpit for word in ("추가 현금화 필요", "하한까지 부족액", "재배치 검토액", "하한 대비 여유액"))
    assert "절세계좌 보호" in cockpit and "다계좌 2곳 합산" in cockpit
    assert "가설 미등록 주요 보유주" in cockpit and "원클릭 가설 검증 채우기" in cockpit
    assert "등록 가설 · 준코어·추세 검토" in cockpit


def test_cockpit_uses_shared_limits_including_explicit_zero():
    qb = monitor.live_valuation.QuoteBook()
    m = dict(symbol="DEMO", currency="KRW", qty="1", price=Decimal(100), value=Decimal(100),
             gain=None, rate=None, weight_pct=100, state="시세 반영", instrument=None)
    accounts = [dict(provider="kis", account="demo", marks=[m])]
    limits = dict(checked="2026-11-27T16:00:00+09:00", mode="확인 대기", reasons=["예수금 근거 누락", "환율 원문 확인"],
                  ai_cap="미확인", cash_floor="미확인", total_krw=None, cash_krw=None, currency_totals={})

    def render(check):
        return page.action_cockpit(None, None, "/test", quote_book=qb, accounts=accounts, limits=check)

    incomplete = render(limits)
    assert 'id="action-cockpit" data-watch' in page.action_cockpit(None, None, "/test", quote_book=qb, accounts=[])
    assert all(text in incomplete for text in ("현금 하한(5%) · 미확인", "예수금 근거 누락", "환율 원문 확인"))
    assert 'id="action-cockpit" data-watch' in incomplete
    assert not any(text in incomplete for text in ("하한까지 부족액", "하한 대비 여유액", "예상 부족액", "예상 여유액"))

    # The account list passed to the renderer is deliberately unsuitable for independent aggregation.
    # 하한 5%: 평가액 200원이면 하한 10원.
    for cash, state, mode, amount_label, amount in (
        (0, "미달", "마감 확정", "하한까지 부족액", 10),
        (100, "충족", "장중 추정", "하한 대비 여유액", 90),
    ):
        complete = dict(limits, mode=mode, cash_floor=state, reasons=[], total_krw=Decimal(200),
                        cash_krw=Decimal(cash), currency_totals={"KRW": dict(total=Decimal(200), cash=Decimal(cash))})
        html = render(complete)
        assert f"현금 하한(5%) · {state}" in html and mode in html
        assert f"{amount_label} <b>{amount}원" in html
        assert "예수금 근거 누락" not in html
        if not cash:
            smaller = [dict(accounts[0], marks=[dict(m, weight_pct=5, value=Decimal(10))])]
            missing = page.action_cockpit(None, None, "/test", quote_book=qb, accounts=smaller, limits=complete)
            assert "전량 정리 가정" not in missing and "오늘 수치 판단 보류" in missing
            close = "2026-11-27T15:30:00+09:00"
            verified = monitor.live_valuation.QuoteBook([dict(venue="KRX", symbol="DEMO", currency="KRW",
                        price="10", feed="KOSPI", page=1, session="CLOSE", at=close, seen=close)])
            scenario = page.action_cockpit(None, None, "/test", quote_book=verified, accounts=smaller,
                                           limits=complete, now=datetime.fromisoformat(limits["checked"]))
            # 부족액 10원에 축소 후보 10원을 정리하면 하한과 같아진다.
            assert "전량 정리 가정" in scenario and "현금 하한 대비 예상 여유액 0원" in scenario


def test_voc_prefill_crypto_form_url_and_networth_banner(journal, tmp_path):
    from private_accounts import chat_page, live_panel, live_valuation
    package, _, _ = journal
    prefilled = page.render(
        package, "/test", "csrf-tok", "", query=dict(
            asset="한화에어로스페이스 (012450)", currency="KRW",
            entry="650000", bear="598000", base="950000", bull="1120000",
            price_source="https://m.stock.naver.com/domestic/stock/012450/total",
            catalyst="방산 수주", invalidate="수주 취소",
        )
    ).decode()
    assert '<details id="create" open>' in prefilled
    assert "자동 채움 시나리오 3관문 사전 시뮬레이션" in prefilled
    assert "한화에어로스페이스 (012450)" in prefilled

    crypto_desk = chat_page.render(tmp_path.resolve() / "empty-vault", package, "/tok", "csrf-tok", "crypto", "").decode()
    assert "?entry=variable#variable-form" in crypto_desk
    entry = chat_page.render(tmp_path.resolve() / "empty-vault", package, "/tok", "csrf-tok", "crypto", "",
                             filters={"entry": "variable"}).decode()
    assert 'action="/tok/desk/crypto/variable"' in entry

    qb = live_valuation.QuoteBook(
        rows=[
            dict(venue="upbit", symbol="BTC", currency="KRW", name="비트코인", english="Bitcoin",
                 price="138000000", at="2026-11-27T10:00:00+09:00", session="OPEN", delay="0", feed="upbit", page=1, seen="2026-11-27T10:00:00+09:00"),
            dict(venue="binance", symbol="BTC", currency="USDT", name="Bitcoin", english="Bitcoin",
                 price="98000", at="2026-11-27T10:00:00+09:00", session="OPEN", delay="0", feed="binance", page=1, seen="2026-11-27T10:00:00+09:00"),
            dict(venue="fx", symbol="USD/KRW", currency="KRW", name="달러원", english="USD/KRW",
                 price="1395", at="2026-11-27T10:00:00+09:00", session="OPEN", delay="0", feed="fx", page=1, seen="2026-11-27T10:00:00+09:00"),
            dict(venue="fx", symbol="USDT/USD", currency="USD", name="테더", english="USDT/USD",
                 price="1.0005", at="2026-11-27T10:00:00+09:00", session="OPEN", delay="0", feed="usdt_usd", page=1, seen="2026-11-27T10:00:00+09:00"),
            dict(venue="NASDAQ", symbol="NVDA", currency="USD", name="NVIDIA", english="NVIDIA",
                 price="149.30", at="2026-11-25T16:00:00-05:00", session="CLOSE", delay="0", feed="NASDAQ", page=1, seen="2026-11-26T00:00:00+00:00"),
            dict(venue="KRAKEN_X", symbol="NVDAX", currency="USD", name="NVDAx", english="NVDAx",
                 price="155.26", at="2026-11-27T07:25:00+00:00", session="OPEN", delay="0", feed="kraken_x", page=1, seen="2026-11-27T07:25:00+00:00"),
        ]
    )
    accs = [
        dict(provider="upbit", account="spot", marks=[
            dict(symbol="BTC", currency="KRW", qty="1", price=Decimal("138000000"), value=Decimal("138000000"),
                 gain=Decimal("8000000"), rate=Decimal("6.15"), weight_pct="100", state="시세 반영", instrument=None),
        ]),
        dict(provider="binance", account="spot", marks=[
            dict(symbol="BTC", currency="USD", qty="1", price=Decimal("98049"), value=Decimal("98049"),
                 gain=Decimal("-1951"), rate=Decimal("-1.95"), weight_pct="80", state="시세 반영", instrument=None),
            dict(symbol="NVDAB", currency="USD", qty="100", price=Decimal("155.26"), value=Decimal("15526"),
                 gain=Decimal("526"), rate=Decimal("3.5"), weight_pct="20", state="시세 반영", instrument=("Binance", "NVDAB", "USDT")),
        ]),
        dict(provider="kis", account="us", marks=[
            dict(symbol="NVDA", currency="USD", qty="50", price=Decimal("149.30"), value=Decimal("7465"),
                 gain=Decimal("-535"), rate=Decimal("-6.7"), weight_pct="100", state="시세 반영", instrument=("NASDAQ", "NVDA", "USD")),
        ]),
    ]
    banner = live_panel.networth_reference(accs, qb)
    assert "수신 계좌 원화 환산 합계" in banner and "BTC 김치프리미엄" in banner
    overlap = live_panel.multi_account_overlap(accs)
    assert "본주+RWA 기초자산 중복" in overlap
    us_cockpit = page.action_cockpit(None, None, "/test", quote_book=qb, accounts=accs,
                                     now=datetime.fromisoformat("2026-11-27T07:26:00+00:00"))
    assert "저녁 미국장 실전 준비" in us_cockpit and "엔비디아 선행(NVDAx)" in us_cockpit and "+3.99%" in us_cockpit
    assert "본주+RWA 합산 2곳" in us_cockpit



def test_dashboard_journal_workflow(journal, tmp_path, dashboard_http):
    import http.client
    import re
    import threading
    from urllib.parse import urlencode, urlsplit
    from private_accounts import view

    package, clock, f = journal
    with dashboard_http(tmp_path.resolve()/"fake-accounts", package) as (url, client):
        u = urlsplit(url)
        def request(method, path, fields=None):
            headers = {"Origin": "http://" + u.netloc, "Content-Type": "application/x-www-form-urlencoded"}
            client.request(method, u.path + path, urlencode(fields) if fields else None, headers)
            response = client.getresponse()
            return response.status, response.read().decode()

        status, home = request("GET", "")
        assert status == 200 and "오늘의 투자 검토" in home
        status, html = request("GET", "/research")
        assert status == 200
        csrf = re.search(r'name="csrf" value="([^"]+)"', html)[1]
        f["observed"] = "2024-01-02T09:00:00"
        assert request("POST", "/desk/manager/idea", dict(f, csrf="bad"))[0] == 403
        assert request("POST", "/desk/manager/idea", dict(f, csrf=csrf))[0] == 303
        journal_html = request("GET", "/research")[1]
        replay_path = "/hold-replay?idea=" + f["idea"]
        assert "모의 추적 시작" in journal_html and u.path + replay_path in journal_html
        assert request("GET", replay_path)[0] == 200
        client.request("GET", replay_path)
        outside = client.getresponse()
        assert outside.status == 404
        outside.read()
        m = dict(idea=f["idea"], csrf=csrf, exit="100", benchmark_exit="1000",
                 source=f["price_source"], benchmark_source=f["benchmark_source"])
        clock.instant += timedelta(hours=1)
        assert request("POST", "/desk/manager/start", dict(m, observed="2024-01-02T10:45:00"))[0] == 303
        clock.instant += timedelta(days=10)
        end = dict(m, exit="104", observed="2024-01-12T10:40:00", verdict="가설 기각", reason="공시 대조")
        assert request("POST", "/desk/manager/assess", end)[0] == 303
        assert "+3.70%p" in request("GET", "/research")[1]
        assert request("POST", "/desk/manager/snapshot", dict(csrf=csrf))[0] == 303
        key, = (package/".local"/"research-archives").iterdir()
        assert request("POST", "/desk/manager/recover", dict(csrf=csrf, snapshot_id=key.name))[0] == 303
        assert request("POST", "/desk/manager/market-note", dict(csrf=csrf, day="2001-04-01"))[0] == 400


def test_cash_flow_reconciliation_is_explicit_and_auditable(journal):
    from private_accounts import account_performance as perf
    package, _, _ = journal
    a = dict(provider="kis", account="sample", source="snapshot", currency="USD",
             as_of="2024-01-01T00:00:00+09:00", value="1000")
    b = dict(a, value="1600", as_of="2024-01-11T00:00:00+09:00")
    intel.update_json(package, daily_review.FILE, {}, lambda _: {
        "2023-12-31": {}, "2024-01-01":{"valuations":[a]},
        "2024-01-11":{"valuations":[b,dict(b,currency="KRW",value="900")]}})
    token, = perf.intervals(package)
    fields = dict(interval=token, confirmed="yes", begin=a["as_of"], end=b["as_of"],
                  flows="2024-01-06T00:00:00, +500")
    with pytest.raises(ValueError):
        perf.save(package, dict(fields, flows=""))
    perf.save(package, fields)
    perf.save(package, fields)
    saved = intel.private_json(package, perf.FILE, {})[token]
    assert len(saved) == 1 and saved[0]["data"]["gain"] == "100" and saved[0]["data"]["rate"] == "8"
    with pytest.raises(ValueError):
        perf.save(package, dict(fields, flows="없음"))
    perf.save(package, dict(fields, flows="없음", revision="1"))
    assert len(intel.private_json(package, perf.FILE, {})[token]) == 2
    assert "+60.00%" in perf.panel(package, "/test", "test")
    with pytest.raises(ValueError):
        perf.save(package, dict(fields, flows="2024-01-12T00:00:00, +1"))
    zero, end = datetime.fromisoformat(a["as_of"]), datetime.fromisoformat(b["as_of"])
    assert perf.calculate("0","50",zero,end,[]) == (50,None)


def test_research_cli_retry(journal, tmp_path, monkeypatch, capsys):
    import io
    import sys
    from private_accounts.__main__ import run
    package, clock, fields = journal
    project = tmp_path.resolve()/"project"
    project.mkdir()
    package.rename(project/"private_accounts")
    payload = {k:v for k,v in fields.items() if k != "idea"}
    def call(args, doc):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(doc)))
        run(args, tmp_path.resolve()/"unused", project)
        return capsys.readouterr().out.strip()
    key = call(["research-register"], payload)
    assert len(key) == 32 and call(["research-register"], payload) == key
    clock.instant += timedelta(days=1)
    quote = dict(observed="2024-01-03T09:00:00+09:00", exit="90", benchmark_exit="1000",
                 source=fields["price_source"], benchmark_source=fields["benchmark_source"])
    assert call(["research-observe","start",key], quote) == "모의 관측 저장 완료"
    clock.instant += timedelta(days=1)
    quote.update(observed="2024-01-04T09:00:00+09:00", exit="85", verdict="가설 기각", reason="촉매 취소")
    assert call(["research-observe","finish",key], quote) == "모의 관측 저장 완료"


def test_krx_session_matches_actual_trade_times_from_public_crawl(journal, capsys):
    from private_accounts import live_valuation, price_history, research_quotes
    from private_accounts.__main__ import run
    from agents.equities import daily_bars

    package, clock, fields = journal
    package.rename(package.parent / "private_accounts")
    package = package.parent / "private_accounts"
    asset, benchmark = "0000A0", "069500"
    book.record(package, dict(fields, asset=f"Sample KRX:{asset}", currency="KRW",
                              benchmark="KODEX 200 (069500)"))
    day = "2024-01-03"
    clock.instant += timedelta(days=1)
    observed = clock.instant.replace(hour=9, minute=53, second=17)
    args = ["research-observe", "start", fields["idea"], "--krx-session", day]

    def start():
        run(args, package.parent / "unused", package.parent)
        return capsys.readouterr().out.strip()

    def job(symbol):
        return ("KRX", symbol, "KRW", "KOSPI")

    def chart(symbol, observed):
        epoch = int(observed.timestamp())
        start = int(observed.replace(hour=9, minute=0, second=0).timestamp())
        end = int(observed.replace(hour=15, minute=30, second=0).timestamp())
        return dict(meta=dict(symbol=symbol + ".KS", exchangeName="KSC", currency="KRW",
                              exchangeTimezoneName="Asia/Seoul", dataGranularity="1d",
                              regularMarketTime=epoch, regularMarketPrice=100,
                              currentTradingPeriod={"regular": {"start": start, "end": end}}),
                    timestamp=[start], indicators={"quote": [
                        {"open": [99], "low": [97], "high": [101], "close": [100], "volume": [12]}]})

    def raw(doc):
        return json.dumps({"chart": {"result": [doc]}})

    assert "대기" in start()
    with live_valuation.connection(package, write=True) as db:
        for symbol in (asset, benchmark):
            stamp = observed.isoformat()
            db.execute(live_valuation.UPSERT, dict(
                venue="KRX", symbol=symbol, currency="KRW", feed="KOSPI", name="", english="",
                price="100", at=stamp, session="OPEN", delay="", page=1, seen=stamp))

    def fetch(request):
        for symbol in (asset, benchmark):
            if request["url"] == daily_bars.endpoint(job(symbol)):
                tick = observed + timedelta(seconds=int(symbol == benchmark))
                return raw(chart(symbol, tick))
        raise OSError

    price_history.refresh(package, fetcher=fetch, now=clock.instant)
    assert "대기" in start()   # same daily candle timestamp, different actual last trades
    assert book.entries(package)[0]["start"] is None
    def trade(symbol, tick):
        return research_quotes.regular_trade(job(symbol), raw(chart(symbol, tick)), clock.instant)

    before_registration = observed - timedelta(days=1)
    with live_valuation.connection(package, write=True) as db:
        for symbol in (asset, benchmark):
            research_quotes.save_trade(db, trade(symbol, before_registration))
    assert "대기" in research_quotes.start(package, fields["idea"], before_registration.date().isoformat())
    with live_valuation.connection(package, write=True) as db:
        row = trade(benchmark, observed)
        research_quotes.save_trade(db, row)
        research_quotes.save_trade(db, (*row[:3], "101", row[4]))   # conflicting source second
    assert "대기" in start()
    matched = observed + timedelta(seconds=2)
    with live_valuation.connection(package, write=True) as db:
        for symbol in (asset, benchmark):
            research_quotes.save_trade(db, trade(symbol, matched))
    assert start() == "모의 관측 저장 완료"
    assert start() == "기존 시작 관측 유지"
    saved = book.entries(package)[0]["start"]
    assert datetime.fromisoformat(saved["observed"]) == matched
    assert saved["source"] == daily_bars.endpoint(job(asset))
    assert saved["benchmark_source"] == daily_bars.endpoint(job(benchmark))
    assert saved["exit"] == saved["benchmark_exit"] == "100"

    for change in ({"regularMarketTime": int(clock.instant.timestamp()) + 60},
                   {"exchangeName": "other"}, {"currency": "USD"}, {"symbol": "OTHER.KS"}):
        doc = chart(asset, matched)
        doc["meta"].update(change)
        assert research_quotes.regular_trade(job(asset), raw(doc), clock.instant) is None
    for field, values in (("volume", [0]), ("volume", []), ("close", [99])):
        doc = chart(asset, matched)
        doc["indicators"]["quote"][0][field] = values
        assert research_quotes.regular_trade(job(asset), raw(doc), clock.instant) is None
    doc = chart(asset, matched)
    doc["timestamp"][-1] -= 86400
    assert research_quotes.regular_trade(job(asset), raw(doc), clock.instant) is None
    for tick in (matched.replace(hour=20), matched.replace(day=6)):
        assert research_quotes.regular_trade(job(asset), raw(chart(asset, tick)),
                                             tick + timedelta(hours=1)) is None


def test_reference_subtotals_require_observed_exchange_rates():
    from private_accounts import live_panel, live_valuation

    stamp = "2024-01-02T10:00:00+09:00"
    token = dict(venue="binance", symbol="BTC", currency="USDT", price="2", at=stamp)
    won = dict(venue="upbit", symbol="BTC", currency="KRW", price="200", at=stamp)
    fx = dict(venue="fx", symbol="USD/KRW", currency="KRW", price="100", at=stamp)
    stable = dict(venue="fx", symbol="USDT/USD", currency="USD", price="0.9", at=stamp)
    mark = dict(symbol="BTC", state="시세 반영", value=Decimal(2), currency="USDT")
    accounts = [
        dict(provider="upbit", account="fixture-a", marks=[dict(mark, currency="KRW", value=Decimal(150))]),
        dict(provider="binance", account="fixture-b", marks=[mark]),
    ]
    for rows, expected, status in [
        ([won, token], "USD/KRW 환율·기준시각 미확인", "환산 가능분 소계"),
        ([won, token, fx], "USDT/USD 환율·기준시각 미확인", "환산 가능분 소계"),
        ([won, token, fx, stable], "USDT/USD 0.9", "환산 합계"),
    ]:
        book = live_valuation.QuoteBook(rows)
        banner = live_panel.networth_reference(accounts, book)
        overlap = live_panel.multi_account_overlap(accounts, book)
        assert expected in banner and expected in overlap
        assert status in banner and status in overlap
        if len(rows) == 4:
            assert "330원" in banner and "330원" in overlap and "2024.01.02 10:00:00 KST" in banner
            assert "BTC 김치프리미엄 +11.11%" in banner
        else:
            assert "150원" in banner and "150원" in overlap and "평가 1/2행" in banner
            assert "BTC 김치프리미엄 환산 보류" in banner

    # A known zero can be included. Missing values and unsupported units cannot.
    accounts[0]["marks"] = [dict(mark, currency="KRW", value=Decimal(0)),
                            dict(mark, currency="KRW", value=None)]
    accounts[1]["marks"] = [dict(mark, currency="JPY", value=Decimal(5))]
    banner = live_panel.networth_reference(accounts, book)
    overlap = live_panel.multi_account_overlap(accounts, book)
    for html in (banner, overlap):
        assert "평가 1/3행" in html and "0원" in html
        assert "JPY 원화 환산 미지원" in html and "평가액 미확인" in html
    assert "산출 보류" in live_panel.networth_reference(accounts[1:], book)
    limits = dict(cash_krw=None, reasons=["예수금 기준일 미확인"])
    accounts[0]["marks"] = accounts[0]["marks"][:1]
    pending = live_panel.networth_reference(accounts[:1], book, limits)
    assert "원화 환산 가능분 소계" in pending and "예수금 기준일 미확인" in pending


def test_six_persona_institutional_factor_custody_and_combined_stress():
    from private_accounts import live_panel
    stamp = "2026-11-27T23:00:00+09:00"
    qb = monitor.live_valuation.QuoteBook(rows=[
        dict(venue="fx", symbol="USD/KRW", currency="KRW", price="1350", at=stamp, seen=stamp),
        dict(venue="fx", symbol="USDT/USD", currency="USD", price="1.0", at=stamp, seen=stamp),
    ])
    accs = [
        dict(provider="kis", account="일반위탁", marks=[
            dict(symbol="000660", currency="KRW", qty="10", price=Decimal("5000000"), value=Decimal("50000000"),
                 gain=Decimal("0"), rate=Decimal("0"), weight_pct="71.4", state="시세 반영", instrument=("KRX", "000660", "KRW")),
            dict(symbol="KRW", currency="KRW", qty="20000000", price=Decimal("1"), value=Decimal("20000000"),
                 gain=Decimal("0"), rate=Decimal("0"), weight_pct="28.6", state="통화 잔액", instrument=None),
        ]),
        dict(provider="upbit", account="원화코인", marks=[
            dict(symbol="BTC", currency="KRW", qty="0.1", price=Decimal("80000000"), value=Decimal("8000000"),
                 gain=Decimal("0"), rate=Decimal("0"), weight_pct="100", state="시세 반영", instrument=None),
        ]),
        dict(provider="binance", account="현물RWA", marks=[
            dict(symbol="NVDAB", currency="USD", qty="100", price=Decimal("150"), value=Decimal("15000"),
                 gain=Decimal("0"), rate=Decimal("0"), weight_pct="60", state="시세 반영", instrument=("BINANCE_B", "NVDAB", "USD")),
            dict(symbol="BTC", currency="USDT", qty="0.1", price=Decimal("60000"), value=Decimal("6000"),
                 gain=Decimal("0"), rate=Decimal("0"), weight_pct="30", state="시세 반영", instrument=None),
            dict(symbol="USDT", currency="USDT", qty="4000", price=Decimal("1"), value=Decimal("4000"),
                 gain=Decimal("0"), rate=Decimal("0"), weight_pct="10", state="시세 반영", instrument=None),
        ]),
    ]
    reviewed = dict(checked=stamp, mode="마감 확정", cash_floor="미달", ai_cap="초과", reasons=[],
                    total_krw=Decimal(5000000), cash_krw=Decimal(1000000), tier3_pct=20,
                    currency_totals={"KRW": dict(total=Decimal(5000000), cash=Decimal(1000000))})
    strip = live_panel.institutional_risk_strip(reviewed)
    assert "IPS 팩터 상한(45%) 초과" in strip and "해외거래소·RWA 수탁" in strip and "RP 3.25%" in strip
    missing = dict(reviewed, mode="확인 대기", cash_floor="미확인", ai_cap="미확인",
                   cash_krw=None, total_krw=None, tier3_pct=None, reasons=["환율 기준일 확인"], currency_totals={})
    strip = live_panel.institutional_risk_strip(missing)
    assert "환율 기준일 확인" in strip and "현금 하한(5%) 미확인" in strip and "종목 집중(단일 25%·상위 3 50%) 미확인" in strip
    assert "수익 단순 가정" not in strip and "원화 환산 평가액" not in strip
    ov = live_panel.multi_account_overlap(accs, qb)
    assert "BTC (거래소·통화 통합)" in ov

    cockpit = page.action_cockpit(None, None, "/test", quote_book=qb, accounts=accs)
    assert "CRIX.UPBIT.KRW-BTC" in cockpit
    assert "domestic%2Fstock%2FBTC" not in cockpit

    pos = [
        dict(provider="mirae", account="isa", currency="KRW", role=None, as_of=stamp,
             symbol="267260", tasks={"equities": "증권 계좌 상품 유형 확인"}, weight_pct="90"),
        dict(provider="mirae", account="isa", currency="KRW", role="cash", as_of=stamp,
             symbol="KRW", tasks={}, weight_pct="10"),
        dict(provider="binance", account="spot", currency="USDT", role="crypto", as_of=stamp,
             symbol="USDT", tasks={"crypto": "보유 분석"}, weight_pct="100"),
    ]
    comb = monitor.stress_panel(pos, "/test", "combined")
    # 미분류 원화 증권(AI 종목)은 원화·AI 위기 가정 -50%로 보수 계산한다.
    assert "복합 위기" in comb and "-45.00%p" in comb and "-5.00%p" in comb

    # 복합 위기 가정: 원화·AI 종목 -50%, 그 밖의 주식 -35% (CLAUDE.md 2절).
    split = [
        dict(provider="kis", account="us", currency="USD", role="equities", as_of=stamp,
             symbol="KO", tasks={"equities": "보유 분석"}, weight_pct="50"),
        dict(provider="kis", account="us", currency="USD", role="equities", as_of=stamp,
             symbol="NVDA", tasks={"equities": "보유 분석"}, weight_pct="50"),
        dict(provider="kis", account="kr", currency="KRW", role="equities", as_of=stamp,
             symbol="000270", tasks={"equities": "보유 분석"}, weight_pct="100"),
    ]
    buckets = monitor.stress_buckets(split, monitor.STRESS_PRESETS["combined"][1], True)
    assert buckets[("kis", "us", "USD")]["change"] == Decimal("-42.5")
    assert buckets[("kis", "kr", "KRW")]["change"] == Decimal("-50")
    assert "주식 -35% (원화 -50% · AI 종목 -50% · 금 -35%)" in monitor.stress_panel(split, "/test", "combined")
    calm = monitor.stress_buckets(split, monitor.STRESS_PRESETS["severe"][1])
    assert calm[("kis", "us", "USD")]["change"] == calm[("kis", "kr", "KRW")]["change"] == Decimal("-30")

    # 금은 금 가정(-35%), 인버스는 기초 충격 × 음수 배율, 레버리지 손실은 -100%에서 멈춘다.
    hedges = [
        dict(provider="kis", account="kr", currency="KRW", role="equities", as_of=stamp,
             symbol=symbol, tasks={"equities": "보유 분석"}, weight_pct=weight)
        for symbol, weight in (("411060", "20"), ("114800", "10"), ("252670", "10"), ("122630", "10"), ("069500", "50"))
    ]
    hedged = monitor.stress_buckets(hedges, monitor.STRESS_PRESETS["combined"][1], True)
    # 20×-35% + 10×+50% + 10×+100% + 10×-100% + 50×-50% = -7 + 5 + 10 - 10 - 25
    assert hedged[("kis", "kr", "KRW")]["change"] == Decimal("-27")
    soxl = [dict(provider="kis", account="us", currency="USD", role="equities", as_of=stamp,
                 symbol="SOXL", tasks={"equities": "보유 분석"}, weight_pct="10")]
    assert monitor.stress_buckets(soxl, monitor.STRESS_PRESETS["combined"][1], True)[
        ("kis", "us", "USD")]["change"] == Decimal("-10")

    # Verify US 11/27 Mistake #1 (single-stock token overheat alert) & Mistake #3 (20/60D bull trend-hold upgrade)
    last_close = "2026-11-25T16:00:00-05:00"
    rows = [dict(venue=venue, symbol=sym, currency="USD", price=price, at=last_close, seen=last_close,
                 session="CLOSE", feed=venue, page=1)
            for venue, sym, price in (("AMEX", "SPY", "716.70"), ("NASDAQ", "QQQ", "633.93"),
                                      ("NASDAQ", "NVDA", "149.30"))]
    rows.extend(dict(venue="KRAKEN_X", symbol=sym, currency="USD", price=price, at=stamp, seen=stamp,
                     session="OPEN", feed="kraken_x", page=1)
                for sym, price in (("SPYX", "728.62"), ("QQQX", "649.50"), ("NVDAX", "155.26")))
    qb_noise = monitor.live_valuation.QuoteBook(rows)
    cockpit_noise = page.action_cockpit(None, None, "/test", quote_book=qb_noise, accounts=accs,
                                        now=datetime.fromisoformat(stamp))
    assert "개별토큰 과열착시 주의" in cockpit_noise


def test_cockpit_reprices_active_idea_and_withholds_unverified_or_expired_quote(journal):
    package, clock, fields = journal
    now = datetime.fromisoformat("2024-01-03T10:30:00-05:00")
    clock.instant = now
    fields.update(asset="SAMPLE", due="2024-01-05", observed=now.isoformat())
    book.record(package, fields)
    mark = dict(symbol="SAMPLE", currency="USD", qty=1, price=80, value=80, gain=0, rate=None,
                weight_pct=100, state="원장", instrument=("NASDAQ", "SAMPLE", "USD"))
    accounts = [dict(provider="kis", account="test", marks=[mark])]
    limits = dict(cash_floor="충족", total_krw=Decimal(100), cash_krw=Decimal(40), mode="확인",
                  checked=now.isoformat(), currency_totals={})
    def render(price, check, **overrides):
        row = dict(venue="NASDAQ", symbol="SAMPLE", currency="USD", price=price, at=check.isoformat(),
                   seen=check.isoformat(), session="OPEN", page=1, feed="NASDAQ")
        row.update(overrides)
        return page.action_cockpit(None, package, "/test", quote_book=monitor.live_valuation.QuoteBook([row]),
                                   accounts=accounts, limits=limits, now=check)
    assert "팔지 말고 집중할 대장주" in render("80", now)
    higher = render("120", now)
    assert "현금 버퍼 최우선 재원" in higher and "정규장 체결 120 USD" in higher
    assert "api.stock.naver.com" in higher and "등록 당시 기대수익" not in higher
    assert "오늘 수치 판단 보류" in render("80", now + timedelta(days=3))
    for changes in (dict(at=(now - timedelta(hours=1)).isoformat()), dict(currency="KRW"),
                    dict(seen=(now + timedelta(seconds=1)).isoformat()), dict(feed="NYSE")):
        assert "오늘 수치 판단 보류" in render("80", now, **changes)
    with page.live_valuation.connection(package, write=True) as db:
        page.price_history.install(db)
        page.price_history.persist(db, mark["instrument"], "https://example.org/official-close",
                                   [("2024-01-02", "87", "87", "87", "87")], now.isoformat())
    stale = render("80", now, at=(now - timedelta(hours=1)).isoformat())
    assert "참고 · 직전 완료 종가 87.00 USD" in stale and "https://example.org/official-close" in stale
    assert "2024-01-02" in stale and "최신 체결가 갱신 대기" in stale
    assert all(label not in stale for label in ("팔지 말고 집중할 대장주", "현금 버퍼 최우선 재원", "시세 미확인"))
    assert "참고 · 직전" not in render("80", now)
    assert book.entries(package)[0]["a"]["entry"] == "80"


def test_cockpit_technical_snapshot_uses_completed_consecutive_closes_and_session_calendar(monkeypatch):
    now = datetime.fromisoformat("2026-11-30T11:00:00+09:00")
    key = ("KRX", "000001", "KRW")
    windows = {m: page.discovery.price_window(m, now) for m in ("US", "KR")}
    day = datetime.fromisoformat(windows["KR"][0]).date()
    rows = []
    while len(rows) < 22:
        if page.market_review.is_session_day("KR", day):
            rows.insert(0, dict(day=day.isoformat(), closing="100", seen=day.isoformat()+"T16:00:00+09:00"))
        day -= timedelta(days=1)
    source = "https://query1.finance.yahoo.com/v8/finance/chart/000001.KS?range=2y&interval=1d"
    monkeypatch.setattr(page.price_history, "series", lambda *_: (rows, source))
    snap = page._tech_snapshot(True, key, now, windows)
    assert (snap["day"], snap["cur"], snap["ma20"], snap["dd60"], snap["rsi"]) == ("2026-11-27", 100, 100, None, 50)
    rows.append(dict(day="2026-11-30", closing="900", seen=now.isoformat()))
    assert page._tech_snapshot(True, key, now, windows) == snap
    rows.pop(-2)
    assert page._tech_snapshot(True, key, now, windows) is None
    for when, start, end in (("2026-07-03T10:00:00+09:00", "07-06 22:30", "07-07 05:00"),
                             ("2026-11-27T10:00:00+09:00", "11-27 23:30", "11-28 03:00")):
        slots = page._us_session(datetime.fromisoformat(when))
        assert tuple(t.strftime("%m-%d %H:%M") for t in slots) == (start, end)


def test_cash_chain_checkpoint_is_immutable_and_requires_public_evidence(journal):
    package, clock, fields = journal
    fields.update(payer="고객", contract="계약", margin_path="대금 회수", per_share="주당 현금",
                  check_metric="영업현금", checkpoint="2024-01-05", factor="환율")
    book.record(package, fields)
    assert book.entries(package)[0]["a"]["chain"]["check_metric"] == "영업현금"
    clock.instant += timedelta(days=2)
    check = dict(idea=fields["idea"], submission="b"*32, actual="공시", decision="재검토",
                 reason="지연", next_check="2024-01-08", source="https://example.org/filing",
                 as_of=clock.instant.isoformat())
    book.save_checkpoint(package, check)
    book.save_checkpoint(package, check)
    with pytest.raises(ValueError):
        book.save_checkpoint(package, dict(check, decision="유지"))
    with pytest.raises(ValueError):
        book.save_checkpoint(package, dict(check, submission="c"*32, source="https://localhost/data"))


def test_choose_quotes_and_save_hypothesis_without_typing(journal, tmp_path, dashboard_http):
    import re
    from html import unescape
    from urllib.parse import urlencode, urlsplit
    from private_accounts import live_valuation

    package, clock, f = journal
    as_of = clock.instant.isoformat()
    rows = [("SELECT", "선택 <종목>", "USD", "80", as_of), ("SPY", "지수", "USD", "100", as_of),
            ("OLD", "이전 관측", "USD", "3", f["observed"]), ("OTHER", "타 통화", "KRW", "5", as_of)]
    with live_valuation.connection(package, write=True) as db:
        for code, name, ccy, px, at in rows:
            db.execute(live_valuation.UPSERT, dict(venue="AMEX", symbol=code, currency=ccy, name=name,
                       english="", price=px, at=at, session="CLOSE", delay="", feed="AMEX", page=1, seen=at))
    with dashboard_http(tmp_path / "empty", package) as (url, client):
        address = urlsplit(url)
        client.request("GET", address.path + "/research?" + urlencode({"instrument": "AMEX|SELECT|USD"}))
        response = client.getresponse()
        html = response.read().decode()
        assert response.status == 200
        reference = re.search(r'<select name="reference".*?</select>', html, re.S)[0]
        assert "AMEX|SPY|USD" in reference and "OTHER" not in reference and "OLD" not in reference
        form = re.search(r'<form [^>]*action="([^"]*/manager/idea)">(.*?)</form>', html, re.S)
        body = form[2]
        assert "<textarea" not in body and not re.search(r'<input (?!type="hidden")', body)
        fields = {k: unescape(v) for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', body)}
        for key, options in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', body, re.S):
            choices = re.findall(r'<option value="([^"]*)"( selected)?>', options)
            if key in ("catalyst", "invalidate"):
                choices = [(v, flag) for v, flag in choices if v]
            fields[key] = unescape(next((v for v, selected in choices if selected), choices[0][0]))
        client.request("POST", form[1], urlencode(fields), {
            "Origin": "http://" + address.netloc, "Content-Type": "application/x-www-form-urlencoded"})
        response = client.getresponse()
        response.read()
        assert response.status == 303
    saved, = book.entries(package)
    assert saved["report"] == f["report"]
    assert saved["a"]["asset"] == "선택 <종목> (AMEX:SELECT) · USD"
    assert saved["a"]["entry"] == "80" and saved["a"]["benchmark_entry"] == "100"
    assert datetime.fromisoformat(saved["a"]["observed"]) == clock.instant
