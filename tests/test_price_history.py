from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json

import pytest

from agents import intelligence, market_prices
from agents.equities import daily_bars
from private_accounts import (
    history_panel,
    live_valuation as live,
    price_history as hist,
    store,
)


def stock(when):
    return dict(
        venue="NASDAQ",
        symbol="PUBLIC",
        currency="USD",
        name="공개 종목",
        english="Public",
        price="15",
        at=when.isoformat(),
        session="CLOSE",
        delay="15",
        feed="NASDAQ",
        page=1,
        seen=when.isoformat(),
    )


def test_completed_daily_bars_and_corrections(tmp_path):
    pkg = tmp_path / "p"
    pkg.mkdir()
    now = datetime(2026, 11, 23, 18, tzinfo=timezone.utc)
    with live.connection(pkg, write=True) as db:
        db.execute(live.UPSERT, stock(now - timedelta(days=3)))
    job = ("NASDAQ", "PUBLIC", "USD", "NASDAQ")
    quote = {"open": [10, 15], "low": [9, 12], "high": [15, 18], "close": [12, 16]}

    def fetch(request):
        if request["url"] == daily_bars.PAIRS:
            raise OSError
        assert request["url"] == daily_bars.endpoint(job)
        return json.dumps(
            {
                "chart": {
                    "result": [
                        {
                            "meta": {
                                "currency": "USD",
                                "dataGranularity": "1d",
                                "symbol": "PUBLIC",
                                "currentTradingPeriod": {
                                    "regular": {"end": int(now.timestamp()) + 10800}
                                },
                            },
                            "timestamp": [
                                int((now - timedelta(days=3)).timestamp()),
                                int(now.timestamp()),
                            ],
                            "indicators": {"quote": [quote]},
                        }
                    ]
                }
            }
        )

    hist.refresh(pkg, fetch, now=now)
    hist.refresh(pkg, lambda _: None, now=now + timedelta(minutes=1))
    with live.connection(pkg, write=True) as db:
        rows, source = hist.series(db, job[:3])
        assert (
            len(rows) == 1
            and rows[0]["day"] == "2026-11-20"
            and rows[0]["closing"] == "12"
        )
        assert db.execute("SELECT count(*) FROM session_close").fetchone()[0] == 1
        assert (
            db.execute("SELECT success FROM bar_job").fetchone()[0] == now.isoformat()
        )
        bar = ("2026-11-20", "10", "15", "9", "12")
        hist.persist(db, job[:3], source, [bar], (now + timedelta(hours=3)).isoformat())
        hist.persist(
            db,
            job[:3],
            source,
            [(*bar[:-1], "11")],
            (now + timedelta(hours=2)).isoformat(),
        )
        assert hist.series(db, job[:3])[0][0]["closing"] == "12"
        hist.persist(
            db,
            job[:3],
            source,
            [(*bar[:-1], "13")],
            (now + timedelta(hours=4)).isoformat(),
        )
        assert hist.series(db, job[:3])[0][0]["revisions"] == 1

    def fail(_):
        raise OSError

    hist.refresh(pkg, fail, now=now + timedelta(hours=7))
    with live.connection(pkg) as db:
        assert hist.series(db, job[:3])[0][0]["closing"] == "13"
        r = db.execute("SELECT status,success FROM bar_job").fetchone()
        assert r["status"] != "수집 완료" and r["success"] == now.isoformat()


@pytest.mark.parametrize(("live_clock", "tick_offset", "expected_ticks"), [
    (True, 4, 1),   # The trade occurred while the request was in flight.
    (True, 6, 0),   # The reported trade would be after the response.
    (False, 4, 0),  # A caller-supplied historical cutoff stays fixed.
])
def test_krx_trade_validated_at_quote_receipt(tmp_path, monkeypatch, live_clock, tick_offset, expected_ticks):
    started = datetime(2026, 11, 30, 1, tzinfo=timezone.utc)
    received = started + timedelta(seconds=5)
    instant = started

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return instant.astimezone(tz)

    monkeypatch.setattr(hist, "datetime", Clock)
    job = ("KRX", "0000A0", "KRW", "KOSPI")
    with live.connection(tmp_path, write=True) as db:
        hist.install(db)
        db.execute("INSERT INTO bar_job(venue,symbol,currency,feed,due) VALUES (?,?,?,?,'')", job)

    def fetch(request):
        nonlocal instant
        if request["url"] == daily_bars.PAIRS:
            raise OSError
        assert request["url"] == daily_bars.endpoint(job)
        instant = received
        opening = int(started.replace(hour=0).timestamp())
        meta = dict(symbol="0000A0.KS", exchangeName="KSC", currency="KRW",
                    exchangeTimezoneName="Asia/Seoul", dataGranularity="1d",
                    regularMarketPrice=100, regularMarketTime=int(started.timestamp()) + tick_offset,
                    currentTradingPeriod={"regular": {"start": opening, "end": opening + 23400}})
        prices = dict(open=[99, 99], low=[97, 97], high=[101, 101], close=[100, 100], volume=[5, 12])
        return json.dumps({"chart": {"result": [{"meta": meta, "timestamp": [opening - 3 * 86400, opening],
                    "indicators": {"quote": [prices]}}]}})

    hist.refresh(tmp_path, fetch, now=None if live_clock else started)
    with live.connection(tmp_path) as db:
        ticks = [r[0] for r in db.execute("SELECT traded_at FROM krx_regular_trade")]
    assert ticks == ([(started + timedelta(seconds=tick_offset)).isoformat()] if expected_ticks else [])


def test_periods_and_missing_sessions():
    first = date(2025, 10, 27)
    days = [
        first + timedelta(days=i)
        for i in range(390)
        if (first + timedelta(days=i)).weekday() < 5
    ]
    rows = [
        dict(day=d.isoformat(), opening=str(i + 10), closing=str(i + 11))
        for i, d in enumerate(days)
    ]
    stats = hist.summaries(rows)
    assert (
        stats["ma"] == sum(Decimal(r["closing"]) for r in rows[-120:]) / 120
        and stats["year"] > 0
    )
    assert (
        hist.summaries(rows[-119:])["ma"] is None
        and hist.summaries(rows[-100:])["year"] is None
    )
    gap = rows[-20]["day"]
    reduced = [r for r in rows if r["day"] != gap]
    assert hist.summaries(reduced, {gap})["ma"] is None
    assert hist.summaries(reduced, {gap})["year"] == stats["year"]
    weekly = hist.aggregate(rows[:5], "week")
    assert (
        len(weekly) == 1 and weekly[0]["opening"] == 10 and weekly[0]["closing"] == 15
    )
    assert len(hist.aggregate(rows, "month")) == 14


def test_recover_failed_bars_keeps_valid_sessions_and_ignores_active_lease(tmp_path):
    now = datetime(2026, 11, 23, 18, tzinfo=timezone.utc)
    last = (now - timedelta(days=1)).isoformat()
    with live.connection(tmp_path, write=True) as db:
        hist.install(db)
        for symbol, status in (("PUBLIC", "HTTP 503"), ("OTHER", "조회 중"), ("OK", "수집 완료")):
            db.execute("INSERT INTO bar_job VALUES (?,?,?,?,?,?,?,?)",
                       ("NASDAQ", symbol, "USD", "NASDAQ", (now + timedelta(hours=1)).isoformat(),
                        last, last, status))
    values = {"open": [10, 11], "high": [1, 12], "low": [9, 10], "close": [10, 11]}
    def fetch(request):
        if request["url"] == daily_bars.PAIRS:
            raise OSError
        assert request["url"] == daily_bars.endpoint(("NASDAQ", "PUBLIC", "USD", "NASDAQ"))
        return json.dumps({"chart": {"result": [{
            "meta": {"symbol": "PUBLIC", "currency": "USD", "dataGranularity": "1d"},
            "timestamp": [int((now - timedelta(days=n)).timestamp()) for n in (4, 3)],
            "indicators": {"quote": [values]}}]}})

    partial = hist.refresh(tmp_path, fetch, now=now, retry_failed=True)
    assert (partial["attempted"], partial["partial"], partial["failed"]) == (1, 1, 0)
    with live.connection(tmp_path) as db:
        assert db.execute("SELECT day FROM price_bar").fetchall()[0][0] == "2026-11-20"
        assert db.execute("SELECT success FROM bar_job WHERE symbol='PUBLIC'").fetchone()[0] == last
    values["high"][0] = 12
    recovered = hist.refresh(tmp_path, fetch, now=now + timedelta(minutes=1), retry_failed=True)
    assert recovered["completed"] == 1 and recovered["partial"] == 0
    with live.connection(tmp_path) as db:
        assert db.execute("SELECT count(*) FROM price_bar").fetchone()[0] == 2
        assert db.execute("SELECT success FROM bar_job WHERE symbol='PUBLIC'").fetchone()[0] == (
            now + timedelta(minutes=1)).isoformat()


def test_local_marks_and_private_identity(tmp_path):
    pkg, directory = tmp_path / "project", tmp_path / "accounts"
    pkg.mkdir()
    now = datetime.now(timezone.utc)
    with store.database(directory, True) as db:
        store.save(
            db,
            "kis",
            "fixture",
            (now - timedelta(days=5)).isoformat(),
            [("개인별칭", "USD", "2", "20")],
        )
    with live.connection(pkg, write=True) as db:
        db.execute(live.UPSERT, stock(now))
    pid = intelligence.position_id("kis", "fixture", "개인별칭", "USD")
    intelligence.update_json(
        pkg,
        intelligence.NOTES,
        {},
        lambda _: dict(tags={pid: ["stock:US:PUBLIC", "underlying:US:OTHER"]}),
    )
    hist.snapshots(directory, pkg, now)
    hist.snapshots(directory, pkg, now)
    with live.connection(pkg, account_history=True) as db:
        row = db.execute("SELECT * FROM mark_day").fetchone()
        assert row["pid"] == pid and row["valuation"] == "30" and row["weight"] == "100"
        assert db.execute("SELECT count(*) FROM mark_day").fetchone()[0] == 1
    from agents.portfolio import portfolio_accounts

    accounts = portfolio_accounts(directory, pkg, quote_book=live.read(pkg))
    day = (now - timedelta(days=7)).date().isoformat()
    with live.connection(pkg, write=True) as db:
        hist.install(db)
        hist.persist(
            db,
            ("NASDAQ", "PUBLIC", "USD"),
            "https://example.org/price",
            [(day, "10", "12", "9", "11")],
            now.isoformat(),
        )
        db.execute("INSERT INTO bar_job VALUES ('NASDAQ','PUBLIC','USD','NASDAQ','',?,?, '수집 완료')",
                   (now.isoformat(), now.isoformat()))
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='mark_day'"
        ).fetchone()
    page = history_panel.position_history(pkg, accounts, "/test", pid, mode="ma")
    assert (
        "개인별칭" in page
        and "계좌 일별 평가 기록" in page
        and "자료 부족" in page
        and "자동 일봉 원천 요청 성공" in page
        and "1거래일" in page
        and "2년 전체 거래일 확보 여부 미확인" in page
        and day in page
    )
    with live.connection(pkg, write=True) as db:
        bars_65 = [
            ((now - timedelta(days=90 - i)).date().isoformat(), str(10 + i), str(12 + i), str(9 + i), str(11 + i))
            for i in range(65)
        ]
        hist.persist(db, ("NASDAQ", "PUBLIC", "USD"), "https://example.org/price", bars_65, now.isoformat())
    rich_day = history_panel.position_history(pkg, accounts, "/test", pid, mode="day")
    assert "20일선" in rich_day and "60일선" in rich_day and "%" in rich_day


def test_observed_history_compares_only_observed_benchmark_days():
    dates = {"2022-02-28", "2022-03-01", "2024-02-28", "2024-02-29"}
    text = history_panel.observed_history("KRX", [{"day": "2024-02-28"}], dates)
    assert "시장 비교 거래일 3일 중 1일 관측" in text and "2년 전체 거래일 확보 여부 미확인" in text
    assert "2년" not in history_panel.observed_history("KRAKEN_X", [{"day":"2024-02-28"}], dates)


def test_token_and_korean_market_day():
    now = datetime(2026, 11, 23, 7, tzinfo=timezone.utc)
    paired = {
        "error": [],
        "result": {
            "TXUSD": {"wsname": "Tx/USD", "altname": "TxUSD", "aclass_base": "tokenized_asset"},
            "CRYPTOXUSD": {"wsname": "CRYPTOX/USD", "altname": "CRYPTOXUSD", "aclass_base": "currency"},
            "TSPVUSD": {"wsname": "TSPV/USD", "altname": "TSPVUSD", "aclass_base": "tokenized_asset"},
        },
    }
    assert daily_bars.token_listing(json.dumps(paired)) == {"TX": "TxUSD"}
    ts = int(now.timestamp()) - 86400
    raw = json.dumps(
        {
            "error": [],
            "result": {
                "TxUSD": [
                    [ts, "1", "2", "1", "2", "1.5", "100", 4],
                    [ts + 86400, "2", "9", "2", "8", "4", "50", 2],
                ],
                "last": ts,
            },
        }
    )
    assert daily_bars.read_bars(("KRAKEN_X", "TX", "USD", "TxUSD"), raw, now) == [
        ("2026-11-22", "1", "2", "1", "2")
    ]
    assert daily_bars.read_bars(("KRAKEN_X", "TX", "USD", "TxUSD"),
                                raw.replace('"TxUSD"', '"Tx/USD"'), now) == [
        ("2026-11-22", "1", "2", "1", "2")
    ]
    raw = b'<protocol><chartdata symbol="123456"><item data="20261120|1|2|1|2|10"/><item data="20261123|2|3|1|3|10"/></chartdata></protocol>'
    assert daily_bars.naver_bars(raw, "123456", now) == [
        ("2026-11-20", "1", "2", "1", "2")
    ]
    encoded = ('<?xml version="1.0" encoding="EUC-KR"?>' +
               raw.decode().replace('symbol="123456"', 'symbol="123456" name="예시"')).encode("euc-kr")
    assert daily_bars.naver_bars(encoded, "123456", now) == daily_bars.naver_bars(raw, "123456", now)
    (row,) = market_prices.parse(
        "kraken_x",
        json.dumps(
            {"error": [], "result": {"TxUSD": {"c": ["3", "1"], "v": ["1", "2"]}}}
        ),
    )[0]
    assert row["venue"] == "KRAKEN_X" and row["price"] == "3"
    book = live.QuoteBook([row])
    assert book.match("kis", "T", "USD", ["underlying:US:T"]) is None
    assert book.match("kis", "내 이름", "USD", ["token:XT:TX"]) == row


def test_failed_source_outcomes_and_kraken_list_reconciliation(tmp_path):
    import pytest

    now = datetime(2026, 11, 30, 2, tzinfo=timezone.utc)
    job = ("KRX", "005930", "KRW", "KOSPI")
    item = {"meta": {"symbol": "005930.KS", "dataGranularity": "1d", "currency": None}}
    def read():
        return daily_bars.read_bars(job, json.dumps({"chart": {"result": [item]}}), now, rejected=[])
    with pytest.raises(daily_bars.BarSourceError, match="가격 이력 미제공"):
        read()
    item.update(timestamp=[int(now.timestamp())], indicators={"quote": [{}]})
    with pytest.raises(daily_bars.BarSourceError, match="시세통화 확인 불가"):
        read()
    item["meta"]["currency"] = "KRW"
    with pytest.raises(daily_bars.BarSourceError, match="당일 미완료"):
        read()
    with live.connection(tmp_path, write=True) as db:
        hist.install(db)
        db.execute("INSERT INTO bar_job VALUES ('KRAKEN_X','COINX','USD','COINXUSD','','','previous','실패')")
        hist.sync_kraken_jobs(db, {"REALX": "REALxUSD"}, now.isoformat())
        assert db.execute("SELECT status,success FROM bar_job WHERE symbol='COINX'").fetchone()[:] == (
            hist.UNLISTED_TOKEN, "previous")
        hist.sync_kraken_jobs(db, {"COINX": "COINxUSD"}, now.isoformat())
        assert db.execute("SELECT status,feed FROM bar_job WHERE symbol='COINX'").fetchone()[:] == (
            None, "COINxUSD")


def test_public_open_is_kept_separate_until_matching_completed_candle(tmp_path):
    checked = datetime(2026, 1, 8, 7, tzinfo=timezone.utc).isoformat()
    pkg = tmp_path / "project"
    pkg.mkdir()
    day = "2026-01-08"
    key = ("KRX", "005930", "KRW")
    url = "https://stockanalysis.com/quote/krx/005930/history/"
    opening = dict(
        venue=key[0],
        symbol=key[1],
        currency=key[2],
        day=day,
        opening="10",
        observed=day + "T10:30:00+09:00",
        url=url,
    )
    assert hist.record_opens(pkg, [opening], checked) == 1
    entry = dict(
        venue=key[0],
        symbol=key[1],
        currency=key[2],
        url=url,
        rows=[[day, "10", "13", "9", "12"]],
    )
    import pytest

    with pytest.raises(ValueError):
        hist.record_public(pkg, [entry], checked)
    with live.connection(pkg, write=True) as db:
        assert not hist.series(db, key)[0]
        assert db.execute("SELECT opening FROM session_open").fetchone()[0] == "10"
        db.execute(
            "INSERT INTO session_close VALUES (?,?,?,?,?,?,?,?)",
            (*key, day, "12", day + "T06:30:00+00:00", "KOSPI", checked),
        )
    entry["published_close_at"] = day + "T15:40:00+09:00"
    assert hist.record_public(pkg, [entry], checked) == 1
    naver = dict(entry, url=daily_bars.naver_endpoint(key[1]), published_close_at=day + "T15:30:00+09:00")
    with pytest.raises(ValueError, match="고정 공개 원천"):
        hist.record_public(pkg, [naver], checked)
    with live.connection(pkg, write=True) as db:
        db.execute("INSERT INTO bar_job(venue,symbol,currency,feed,due) VALUES(?,?,?,?,?)",
                   (*key, "KOSPI", checked))
        db.execute("UPDATE session_close SET source_at=?", (day + "T06:30:00.000+00:00",))
    assert hist.record_public(pkg, [naver], checked) == 1
    with live.connection(pkg, write=True) as db:
        assert db.execute("SELECT venue FROM price_bar WHERE source=?", (naver["url"],)).fetchone()[0] == "KR_REFERENCE"
        quote = dict(stock(datetime.fromisoformat(day + "T11:00:00+00:00")), venue="KRX", symbol=key[1],
                     currency="KRW", feed="KOSPI", session="CLOSE")
        db.execute(live.UPSERT, quote)
        hist.capture_closes(db)
        assert db.execute("SELECT source_at FROM session_close WHERE venue='KRX'").fetchone()[0] == day + "T06:30:00.000+00:00"
        assert db.execute("SELECT 1 FROM session_close WHERE venue='KR_REFERENCE'").fetchone()
    with pytest.raises(ValueError, match="시세와 대조"):
        hist.record_public(pkg, [dict(naver, published_close_at=day + "T15:29:59+09:00")], checked)


def test_labelled_backup_bars_require_matching_venue_and_completed_target(tmp_path):
    import pytest

    now = datetime(2026, 11, 30, 2, tzinfo=timezone.utc)
    job = ("KRX", "0004V0", "KRW", "KOSDAQ")
    primary = json.dumps({"chart": {"result": [{"meta": {"symbol": "0004V0.KQ", "dataGranularity": "1d"}}]}})
    template = """<h1>Fixture (KOSDAQ:0004V0)</h1>Delayed Price · Currency is KRW
    <table><tr><th>Date</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Adj. Close</th><th>Volume</th></tr>
    <tr><td>Nov 30, 2026</td><td>3</td><td>5</td><td>3</td><td>4</td><td>1</td><td>10</td></tr>
    <tr><td>Nov 27, 2026</td><td>2</td><td>4</td><td>1</td><td>3</td><td>0.8</td><td>20</td></tr></table>"""
    for replacement in ("NYSE", "KRX"):
        with pytest.raises(daily_bars.BarSourceError):
            daily_bars.listed_history(job, template.replace("KOSDAQ", replacement), now)
    def fetch(request):
        if request["url"] == daily_bars.PAIRS:
            raise OSError
        if request["url"] == daily_bars.endpoint(job):
            return primary
        assert request["url"] == "https://stockanalysis.com/quote/kosdaq/0004V0/history/"
        return template
    with live.connection(tmp_path, write=True) as db:
        hist.install(db)
        db.execute("INSERT INTO bar_job VALUES (?,?,?,?,'',NULL,NULL,'HTTP 404')", job)
        hist.persist(db, ("KRX", "069500", "KRW"), "public-benchmark",
                     [("2026-11-27", "2", "4", "1", "3")], now.isoformat())
    assert hist.refresh(tmp_path, fetch, now=now)["completed"] == 1
    with live.connection(tmp_path) as db:
        rows, source = hist.series(db, job[:3])
        assert len(rows) == 1 and (rows[0]["day"], rows[0]["closing"]) == ("2026-11-27", "3")
        assert source == daily_bars.listed_history_url(job)
    with live.connection(tmp_path, write=True) as db:
        db.execute("UPDATE bar_job SET due=''")
    template = template.replace("Nov 27", "Nov 26")
    assert hist.refresh(tmp_path, fetch, now=now + timedelta(minutes=1))["partial"] == 1


def test_etn_regular_close_requires_venue_volume_and_independent_prices(tmp_path):
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    code = "500001"
    fields = {"거래소": "KRX", "거래 구분": "정규장", "시장": "KOSPI", "기준 시각": "2026.11.27 15:30:12",
              "시가": "10,000 원", "고가": "10,500 원", "저가": "9,900 원", "현재가": "10,200 원", "거래량": "125"}
    def page(**overrides):
        return "<h1>공개 ETN (500001) 주가 및 종목 정보</h1><table>" + "".join(
            f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in (fields | overrides).items()) + "</table>"
    snapshot = daily_bars.etn_snapshot(code, page(), now)
    assert snapshot[0] == ("2026-11-27", "10000", "10500", "9900", "10200")
    assert snapshot[2] == 125
    for change in ({"거래소": "NXT"}, {"거래 구분": "시간외"}, {"거래량": "0"},
                   {"기준 시각": "2026.11.27 15:29:59"}, {"기준 시각": "2026.11.30 15:30:01"}):
        assert daily_bars.etn_snapshot(code, page(**change), now) is None
    with live.connection(tmp_path, write=True) as db:
        hist.install(db)
        key = ("KRX", code, "KRW")
        bar = snapshot[0]
        hist.persist(db, key, daily_bars.naver_endpoint(code), [(*bar[:-1], "10100")], now.isoformat())
        assert hist.corroborated_etn_bar(db, code, snapshot) is None
        hist.persist(db, key, daily_bars.naver_endpoint(code), [bar], (now + timedelta(minutes=1)).isoformat())
        assert hist.corroborated_etn_bar(db, code, snapshot) == bar
        db.execute(live.UPSERT, dict(stock(now),venue="KRX", currency="KRW",name="공개 ETN",symbol=code,feed="KOSPI"))
    def fetch(req):
        if req["url"] == daily_bars.etn_snapshot_url(code):
            return page().encode()
        if "yahoo.com" in req["url"]:
            return b'{"chart":{"result":null}}'
        raise OSError
    result = hist.refresh(tmp_path, fetch, now=now)
    assert result["partial"] == 1 and result["completed"] == 0
    with live.connection(tmp_path) as db:
        assert db.execute("SELECT count(*) FROM price_bar WHERE venue='KRX'").fetchone()[0] == 1
        assert db.execute("SELECT success FROM bar_job").fetchone()[0] is None


def test_public_kr_equity_csv_keeps_file_date_and_limits_requests(tmp_path):
    import pytest
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    with live.connection(tmp_path, write=True) as db:
        hist.install(db)
        for code in ("000001", "000002", "000003"):
            db.execute(live.UPSERT, dict(stock(now), venue="KRX", currency="KRW",symbol=code,feed="KOSPI"))
            db.execute("INSERT INTO bar_job VALUES ('KRX',?,'KRW','KOSPI','',NULL,NULL,'HTTP 404')", (code,))
    payload = ("basDt,종목코드,mrktCtg,mkp,hipr,lopr,clpr,trqu\n"
               "20261126,000001,KOSPI,100,120,90,110,300\n"
               "20261126,000002,KOSDAQ,100,120,90,110,300\n"
               "20261126,000003,KOSPI,0,0,0,110,0\n")
    def fetch(req):
        assert req["url"] == daily_bars.KR_EQUITY_CSV
        return payload.encode("utf-8-sig")
    state = hist.refresh_kr_equity_csv(tmp_path, fetch, now)
    assert state["day"] == "2026-11-26" and state["bars"] == 1 and state["rejected"] == 0
    assert not hist.refresh_kr_equity_csv(tmp_path, None, now + timedelta(minutes=30))["checked"]
    with live.connection(tmp_path) as db:
        assert db.execute("SELECT symbol,day,closing FROM price_bar").fetchone()[:] == ("000001","2026-11-26","110")
        assert db.execute("SELECT count(*) FROM bar_job WHERE success IS NOT NULL").fetchone()[0] == 0
    with pytest.raises(daily_bars.BarSourceError, match="거래일"):
        daily_bars.kr_equity_csv(payload.replace("20261126", "20261130", 1), {"000001":"KOSPI"}, now)
    with pytest.raises(daily_bars.BarSourceError, match="중복"):
        daily_bars.kr_equity_csv(payload + "20261126,000001,KOSPI,100,120,90,110,300\n", {"000001":"KOSPI"}, now)


def test_krx_etn_daily_bulk_validates_dates_and_skips_replays(tmp_path):
    import pytest

    now = datetime(2026, 11, 30, 2, tzinfo=timezone.utc)
    with live.connection(tmp_path, write=True) as db:
        hist.install(db)
        for code in ("500001", "500002"):
            row = dict(stock(now), venue="KRX", symbol=code, name="모의 ETN", currency="KRW", feed="KOSPI")
            db.execute(live.UPSERT, row)
        for day in ("2026-11-26", "2026-11-27"):
            hist.persist(db, ("KRX", "069500", "KRW"), "benchmark", [(day, "2", "3", "1", "2")], now.isoformat())
    def fetch(request):
        assert request["kind"] == "krx_etn"
        day = request["url"].split("?basDd=")[1]
        row = dict(BAS_DD=day, ISU_CD="Q500001", ACC_TRDVOL="22", TDD_OPNPRC="1,010",
                   TDD_HGPRC="1,030", TDD_LWPRC="998", TDD_CLSPRC="1,025")
        return json.dumps({"OutBlock_1": [row, dict(row, ISU_CD="500002", ACC_TRDVOL="0")]})
    assert hist.refresh_etn(tmp_path, fetch, now)["day"] == "2026-11-27"
    assert hist.refresh_etn(tmp_path, fetch, now)["day"] == "2026-11-26"
    assert hist.refresh_etn(tmp_path, fetch, now)["checked"] is False
    with live.connection(tmp_path) as db:
        assert db.execute("SELECT count(*),max(closing) FROM price_bar WHERE source=?",
                          (daily_bars.KRX_ETN,)).fetchone()[:] == (2, "1025")
    payload = fetch({"kind": "krx_etn", "url": daily_bars.KRX_ETN + "?basDd=20261127"})
    with pytest.raises(daily_bars.BarSourceError, match="거래일"):
        daily_bars.etn_market_bars(payload, date(2026, 11, 26), {"500001"})
    from agents import analyst_feeds
    with pytest.raises(analyst_feeds.SourceUnavailable, match="주소"):
        analyst_feeds.fetch({"kind": "krx_etn", "url": "https://example.org/?basDd=20261127"})


def test_korean_stock_archive_requires_market_csv_anchor_and_preserves_failed_job(tmp_path):
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    code = "000001"
    source = daily_bars.kr_history_url(code)
    rows = [["20261124", 11, 0, 10, 12, 9], ["20261125", 12, 6, 11, 14, 10],
            ["20261126", 13, 9, 12, 14, 11]]
    doc = {"@type": "Dataset", "code": code, "detail_json": source.replace("_history.json", ".json"),
           "columns": ["date", "close", "volume", "open", "high", "low"], "rows": rows,
           "period": {"from": rows[0][0], "to": rows[-1][0]}, "count": len(rows), "as_of": rows[-1][0]}
    anchor = ("2026-11-26", "12", "14", "11", "13")
    for raw in ([], dict(doc, code="000002"), dict(doc, rows=rows[::-1]), dict(doc, count=False)):
        with pytest.raises(daily_bars.BarSourceError):
            daily_bars.kr_equity_history(json.dumps(raw), code, anchor, now)
    with pytest.raises(daily_bars.BarSourceError):
        daily_bars.kr_equity_history(json.dumps(doc), code, (*anchor[:-1], "12"), now)
    with live.connection(tmp_path, write=True) as db:
        hist.install(db)
        db.execute(live.UPSERT, dict(stock(now), venue="KRX", currency="KRW", symbol=code, feed="KOSPI"))
        db.execute("INSERT INTO bar_job VALUES ('KRX',?,'KRW','KOSPI','',NULL,NULL,'HTTP 404')", (code,))
        hist.persist(db, ("KRX", code, "KRW"), daily_bars.KR_EQUITY_CSV, [anchor], now.isoformat())
    called = []
    def fetch(request):
        called.append(request["url"])
        return json.dumps(doc).encode()
    result = hist.refresh_kr_equity_history(tmp_path, fetch, now, anchor[0])
    assert result["bars"] == 2 and result["rejected"] == 0
    assert not hist.refresh_kr_equity_history(tmp_path, fetch, now, anchor[0])["checked"]
    assert called == [source]
    with live.connection(tmp_path) as db:
        assert tuple(r[0] for r in db.execute("SELECT day FROM price_bar WHERE source=? ORDER BY day", (source,))) == (
            "2026-11-25", "2026-11-26")
        assert db.execute("SELECT status FROM bar_job").fetchone()[0] == "HTTP 404"
