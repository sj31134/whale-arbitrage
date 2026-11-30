from datetime import datetime, timedelta, timezone
import json
from urllib.parse import urlencode, urlsplit

import pytest

from agents import intelligence
from private_accounts import discovery, discovery_page, live_valuation, store


def _fake_fetcher(url, us_day=None):
    if "apewisdom.io" in url:
        return json.dumps({
            "results": [
                {"rank": 1, "ticker": "NVDA", "name": "NVIDIA", "mentions": 200, "upvotes": 5000, "mentions_24h_ago": 150},
                {"rank": 2, "ticker": "PLTR", "name": "Palantir", "mentions": 120, "upvotes": 3100, "mentions_24h_ago": 90},
            ]
        }).encode()
    if "/stocks/up/" in url or "/stocks/marketValue/" in url:
        return json.dumps({"stocks": []}).encode()
    if "/integration" in url:
        code = url.split("/stock/")[1].split("/")[0]
        return json.dumps({
            "itemCode": code,
            "totalInfos": [{"code": "accumulatedTradingValue", "value": "1,800억"}, {"code": "lastClosePrice", "value": "650,000"}],
            "dealTrendInfos": [
                {"foreignerPureBuyQuant": "+15,000", "organPureBuyQuant": "+12,000"} for _ in range(5)
            ],
            "consensusInfo": {"priceTargetMean": "950,000"},
        }).encode()
    if "/basic" in url:
        return json.dumps({"closePrice": "650,000"}).encode()
    if "siseJson.nhn" in url:
        rows = [["날짜", "시가", "고가", "저가", "종가", "거래량"]]
        base = 500000 if "069500" not in url else 70000
        step = 4000 if "069500" not in url else 100
        for i in range(92):
            day = datetime(2026, 9, 1) + timedelta(days=i)
            if day.weekday() >= 5:
                continue
            d = day.strftime("%Y%m%d")
            px = base + i * step
            rows.append([d, px, px + 500, px - 500, px, 100000])
        return repr(rows).encode()
    if "finance.yahoo.com" in url:
        base = 100.0
        step = 1.2 if "SPY" not in url else 0.2
        dates = [datetime(2026, 9, 1, 15, tzinfo=timezone.utc) + timedelta(days=i) for i in range(92)]
        ts = [int(d.timestamp()) for d in dates if d.weekday() < 5 and (us_day is None or d.date() <= us_day)]
        closes = [base + i * step for i in range(len(ts))]
        vols = [1_000_000 + (200_000 if i % 2 == 0 else 0) for i in range(len(ts))]
        symbol = url.split("/chart/")[1].split("?")[0]
        return json.dumps({
            "chart": {"result": [{"meta": {"symbol": symbol, "currency": "USD", "dataGranularity": "1d",
                                            "currentTradingPeriod": {"regular": {"end": ts[-1] + 21600}}},
                                   "timestamp": ts, "indicators": {"quote": [{"open": closes, "high": closes, "low": closes, "close": closes, "volume": vols}]}}]}
        }).encode()
    raise OSError(url)


def test_six_axis_discovery_streaks_sns_and_portfolio_exclusion(tmp_path):
    pkg, directory = tmp_path.resolve() / "project", tmp_path.resolve() / "vault"
    pkg.mkdir()
    now = datetime(2026, 11, 24, 12, 0, tzinfo=intelligence.KST)

    # Seed public geopolitical & macro cache
    intelligence.update_json(pkg, intelligence.CACHE, {}, lambda _: {
        "global_events/un_security": {"status": "수집 완료", "items": [{"title": "UN security military defense alert", "origin": "https://news.un.org/en/story/1"}]},
        "policy/fed": {"status": "수집 완료", "items": [{"title": "Federal Reserve rate statement", "origin": "https://www.federalreserve.gov/feeds/press_monetary.xml"}]},
    })

    # Seed a private holding (005930 and NVDA) in vault to verify non-portfolio exclusion at render time
    with store.database(directory, True) as db:
        store.save(db, "kis", "main", (now - timedelta(days=1)).isoformat(), [
            ("005930", "KRW", "10", "1700000"),
            ("NVDA", "USD", "5", "750"),
        ])
    with live_valuation.connection(pkg, write=True) as qdb:
        qdb.execute(live_valuation.UPSERT, dict(
            venue="KRX", symbol="005930", currency="KRW", name="삼성전자", english="",
            price="175000", at=now.isoformat(), session="OPEN", delay="", feed="KOSPI", page=1, seen=now.isoformat()
        ))

    day1 = discovery.refresh(pkg, fetcher=lambda u: _fake_fetcher(u, now.date() - timedelta(days=1)), now=now)
    assert day1["candidates"] and any(c["symbol"] == "012450" for c in day1["candidates"])
    hanwha = next(c for c in day1["candidates"] if c["symbol"] == "012450")
    assert hanwha["scores"]["flow"] > 20 and hanwha["scores"]["geo"] >= 8.5 and hanwha["streak"] == 1
    assert hanwha["change_pct"] is not None and hanwha["tech"]["entry_1"] > 0 and hanwha["tech"]["stop_price"] > 0
    assert hanwha["sns_state"] in ("stealth", "positive", "overheat", "caution", "normal")

    assert hanwha["price_as_of"] == "2026-11-23" and hanwha["price_session"] == "close"
    samsung = next(c for c in day1["candidates"] if c["symbol"] == "005930")
    assert samsung["price_as_of"] == now.isoformat() and samsung["price_session"] == "intraday"

    # Next day run increments streak
    day2 = discovery.refresh(pkg, fetcher=lambda u: _fake_fetcher(u, now.date()), now=now + timedelta(days=1))
    hanwha2 = next(c for c in day2["candidates"] if c["symbol"] == "012450")
    assert hanwha2["streak"] == 2 and not hanwha2["is_new"]

    # Record SNS overheat note and verify validation + score adjustment
    with pytest.raises(ValueError):
        discovery.record_sns_note(pkg, dict(market="KR", symbol="012450", tone="호재 확산", summary="루머", url="http://localhost/bad"))
    discovery.record_sns_note(pkg, dict(market="KR", symbol="012450", tone="과열·설거지 주의", summary="단기 루머 급증", url="https://x.com/example/status/1"))
    day3 = discovery.refresh(pkg, fetcher=lambda u: _fake_fetcher(u, now.date()), now=now + timedelta(days=1, hours=1))
    hanwha3 = next(c for c in day3["candidates"] if c["symbol"] == "012450")
    assert hanwha3["scores"]["sns"] < hanwha2["scores"]["sns"] and "과열·설거지 주의" in hanwha3["sns_note"]
    assert hanwha3["sns_state"] == "overheat"

    # Render /discover: held 005930 and NVDA must be excluded by default, shown only when include_held=1
    html_default = discovery_page.render(directory, pkg, "/unit", "csrf1", {}, "").decode()
    assert "한화에어로스페이스" in html_default and "내 보유 2종목 자동 제외" in html_default
    assert "(005930)" not in html_default and "(NVDA)" not in html_default
    assert "하방변동성 권장 비중 상한" in html_default and "이 종목으로 가설 자동 채우기" in html_default
    html_sorted = discovery_page.render(directory, pkg, "/unit", "csrf1", {"sort": "upside", "show": "all"}, "").decode()
    assert "목표가 상승여력순" in html_sorted and "상위 16종목 요약 보기" in html_sorted
    html_with_held = discovery_page.render(directory, pkg, "/unit", "csrf1", {"include_held": "1"}, "").decode()
    assert "내 보유 중" in html_with_held


def test_discover_http_routes_and_csrf(tmp_path, dashboard_http, monkeypatch):
    pkg, directory = tmp_path.resolve() / "project", tmp_path.resolve() / "vault"
    pkg.mkdir()
    monkeypatch.setattr(discovery, "_default_get", _fake_fetcher)
    refresh = discovery.refresh
    fixed = datetime(2026, 11, 29, 18, tzinfo=intelligence.KST)
    monkeypatch.setattr(discovery, "refresh", lambda package: refresh(package, now=fixed))
    with dashboard_http(directory, pkg) as (url, client):
        u = urlsplit(url)

        def req(method, path, fields=None):
            headers = {"Origin": "http://" + u.netloc, "Content-Type": "application/x-www-form-urlencoded"}
            client.request(method, u.path + path, urlencode(fields) if fields else None, headers)
            resp = client.getresponse()
            return resp.status, resp.read().decode(), resp.getheader("Location")

        code, page, _ = req("GET", "/discover")
        assert code == 200 and "포트폴리오 외 신규 대장주 발굴" in page
        import re
        csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
        assert req("POST", "/desk/manager/discover-run", {"csrf": "wrong"})[0] == 403
        status, _, loc = req("POST", "/desk/manager/discover-run", {"csrf": csrf})
        assert status == 303 and loc.endswith("/discover?done=refreshed")
        status, _, loc = req("POST", "/desk/manager/discover-sns", {
            "csrf": csrf, "market": "US", "symbol": "PLTR", "tone": "호재 확산",
            "summary": "국방 AI 수주 확대 언급", "url": "https://x.com/example/status/2",
        })
        assert status == 303 and loc.endswith("/discover?done=sns#sns-radar")
        code, updated, _ = req("GET", "/discover?market=US")
        assert code == 200 and "Palantir" in updated and "국방 AI 수주 확대 언급" in updated


def test_discovery_retains_previous_on_price_failure_and_ignores_undated_basic(tmp_path, monkeypatch):
    pkg = tmp_path.resolve()
    monkeypatch.setattr(discovery, "KR_UNIVERSE", {"012450": discovery.KR_UNIVERSE["012450"]})
    monkeypatch.setattr(discovery, "US_UNIVERSE", {})
    sunday = datetime(2026, 11, 29, 18, tzinfo=intelligence.KST)
    first = discovery.refresh(pkg, fetcher=_fake_fetcher, now=sunday)
    assert first["candidates"][0]["price_as_of"] == "2026-11-27"
    assert "2026-11-29" not in first["history"]

    def failed_charts(url):
        if "siseJson" in url or "yahoo" in url:
            raise OSError("fixture outage")
        return _fake_fetcher(url)

    failed = discovery.refresh(pkg, fetcher=failed_charts, now=sunday + timedelta(days=1))
    assert failed["status"] == "unavailable" and failed["candidates"] == []
    assert failed["attempt"] != failed["updated"] == first["updated"]
    assert failed["previous_candidates"] == first["candidates"] and failed["history"] == first["history"]
    assert not discovery.candidate_price(dict(at=sunday.isoformat(), price=3, session="OPEN", feed="KOSPI", page=1),
                                         [], "KR", sunday)
    assert not discovery.candidate_price(None, [dict(day="2026-11-26", close=3, source="https://example.com/bar")], "KR", sunday)


def test_latest_price_cache_still_recovers_us_volume_and_reuses_same_close(tmp_path, monkeypatch):
    from types import SimpleNamespace

    now = datetime(2026, 11, 29, 18, tzinfo=intelligence.KST)
    monkeypatch.setattr(discovery, "KR_UNIVERSE", {})
    monkeypatch.setattr(discovery, "US_UNIVERSE", {"PLTR": discovery.US_UNIVERSE["PLTR"]})
    monkeypatch.setattr(live_valuation, "read", lambda _: SimpleNamespace(
        fx={"price": "1350"}, index={}, match=lambda *args: None))
    cached = [{**bar, "volume": 0} for bar in discovery._yahoo_bars("PLTR", _fake_fetcher, now)]
    monkeypatch.setattr(discovery, "_bars_from_db", lambda *args: cached)
    requested = []

    def no_volume(url):
        if "/chart/PLTR?" in url:
            requested.append(url)
            raise OSError("fixture outage")
        return _fake_fetcher(url)

    def available(url):
        requested.append(url)
        return _fake_fetcher(url)

    first = discovery.refresh(tmp_path, fetcher=no_volume, now=now)
    assert first["status"] == "partial" and first["candidates"][0]["flow_note"] == "거래량 원천 미확인"
    assert len(requested) == 1
    second = discovery.refresh(tmp_path, fetcher=available, now=now + timedelta(minutes=1))
    assert sum("/chart/PLTR?" in url for url in requested) == 2
    assert second["status"] == "complete" and "거래량 비율" in second["candidates"][0]["flow_note"]
    assert second["us_volume_bars"]["PLTR"][-1]["day"] == "2026-11-27"
    requested.clear()
    again = discovery.refresh(tmp_path, fetcher=no_volume, now=now + timedelta(minutes=2))
    assert not requested and again["status"] == "complete"
    delayed = discovery.refresh(tmp_path, fetcher=no_volume, now=now + timedelta(days=2))
    assert len(requested) == 1 and delayed["status"] == "unavailable"
    assert delayed["us_volume_bars"] == second["us_volume_bars"] and delayed["previous_candidates"]


def test_close_snapshot_preserves_live_and_public_observation_times(tmp_path, monkeypatch):
    from types import SimpleNamespace

    now = datetime(2026, 11, 30, 10, tzinfo=intelligence.KST)
    days = {"KR": "2026-11-27", "US": "2026-11-27"}
    monkeypatch.setattr(discovery, "KR_UNIVERSE", {})
    monkeypatch.setattr(discovery, "US_UNIVERSE", {"PLTR": discovery.US_UNIVERSE["PLTR"]})
    monkeypatch.setattr(live_valuation, "read", lambda _: SimpleNamespace(
        fx={"price": "1350"}, index={}, match=lambda *args: None))
    bars = discovery._yahoo_bars("PLTR", _fake_fetcher, now)
    monkeypatch.setattr(discovery, "_bars_from_db", lambda *args: bars)
    live = discovery.refresh(tmp_path, fetcher=_fake_fetcher, now=now)

    def fail(url):
        raise OSError("public source outage")

    closed = discovery.refresh(tmp_path, fetcher=fail, now=now + timedelta(minutes=1), completed_days=days)
    assert live["status"] == closed["status"] == "complete"
    assert closed["public_source_times"] == live["public_source_times"]
    assert discovery.read(tmp_path) == live
    intelligence.update_json(tmp_path, discovery.FILE, {}, lambda _: {"status": "partial", "candidates": []})
    assert discovery.read(tmp_path) == live
    expired = discovery.refresh(tmp_path, fetcher=fail, now=now + timedelta(hours=2), completed_days=days)
    assert expired["updated"] == closed["updated"] and expired["last_attempt_status"] == "partial"
    assert expired["public_source_times"] == live["public_source_times"]


def test_flat_series_has_neutral_rsi():
    assert discovery._compute_tech([{"close": 100}] * 25, 100, 0)["rsi"] == 50.0
