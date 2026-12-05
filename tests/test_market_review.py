from datetime import datetime, timezone
import json

import pytest

from agents import intelligence as intel, market_anomalies as scan
from private_accounts import market_panel, market_review as review

DAY = "2025-05-20"
AT = DAY + "T23:00:00+00:00"
DAYS = {"KR": DAY, "US": DAY}
SOURCE = "https://www.nasdaq.com/market-activity"


def test_batch_panel_distinguishes_manual_result_from_missing_schedule(tmp_path):
    now = datetime(2026, 11, 30, 10, 30, tzinfo=intel.KST)
    day = now.date().isoformat()
    receipt = {"finished": now.isoformat(), "target_day": "2026-11-27",
               "quotes": {"KOSPI": "DNS 실패"}, "screens": {"KOSPI": "완료일 저장본"},
               "screen_available": {"KOSPI": now.isoformat()},
               "analysis": {"stages": {"tournament": {"status": "partial", "finished": now.isoformat()}}}}
    intel.update_json(tmp_path, f"market_batch_KR_{day}.json", {}, lambda _: {"manual": receipt})
    slot = now.replace(hour=6, minute=30)
    intel.update_json(tmp_path, f"market_slots_US_{day}.json", {}, lambda _: {
        slot.isoformat(): [{"state": "finished", "exit_code": 2}]})
    html = market_panel.batch_status(tmp_path, now=now)
    for expected in ("11.30 08:00 실행 기록 없음", "11.30 11:30 KST", "11.30 06:30 일부 미완료",
                     "시세 전체 수신 0/1", "해당일 스캔 보유 1/1", "트랙 선발 · 일부 자료"):
        assert expected in html


def test_batch_decision_expires_at_next_close_and_distinguishes_missing_funds(tmp_path):
    now = datetime(2026, 11, 30, 10, 30, tzinfo=intel.KST)
    state = {"finished": now.isoformat(), "days": {"KR": "2026-11-27", "US": "2026-11-27"},
             "stages": {"risk": {"cash_floor": "미확인", "ai_cap": "미확인"},
                        "tournament": {"tracks": {"core": "complete", "contrarian": "no_qualifier"}}}}
    intel.update_json(tmp_path, "market_analysis_state.json", {}, lambda _: state)
    html = market_panel.decision_status(tmp_path, now=now)
    assert all(s in html for s in ("금액 산정을 보류", "코어 후보 선발", "적격 후보 없음"))
    state["stages"]["risk"].update(mode="기존 보유수량 기준 추정", cash_floor="충족", ai_cap="충족")
    state["stages"]["tournament"].update(close_missing_valuation=1, post_close_valuations=1)
    intel.update_json(tmp_path, "market_analysis_state.json", {}, lambda _: state)
    html = market_panel.decision_status(tmp_path, now=now)
    assert all(s in html for s in ("보유 수량의 기준시각", "마감 후 확인한 가치평가 1건"))
    html = market_panel.decision_status(tmp_path, now=now.replace(hour=16))
    assert "재계산 대기" in html and "코어 후보 선발" not in html


def test_manager_decision_uses_current_reviews_and_cash_on_the_same_close(tmp_path):
    now = datetime(2026, 11, 30, 14, 0, tzinfo=intel.KST)
    days = dict(KR="2026-11-27", US="2026-11-27")
    intel.update_json(tmp_path, "market_analysis_state.json", {}, lambda _: {
        "finished": now.replace(hour=8).isoformat(), "days": days, "stages": {
            "risk": {"cash_floor": "충족", "ai_cap": "충족"},
            "tournament": {"tracks": {"core": "unavailable", "contrarian": "partial"}}}})
    board = {"days": days, "updated": now.isoformat(), "stocks": {"tracks": {
        "core": {"status": "complete", "leader": {"symbol": "TEST"}},
        "contrarian": {"status": "partial", "leader": None}}},
        "contrarian_review": {"reviewed": 4, "below_margin": 2, "missing_downside": 2, "still_missing": 0}}
    limits = {"cash_coverage": {"expected": 10, "missing": 9}, "cash_floor": "미확인", "ai_cap": "미확인"}
    page = market_panel.decision_status(tmp_path, now=now, board=board, limits=limits, base="/test")
    for phrase in ("코어 후보 선발 · TEST", "안전마진 미달 2건", "하방 검증 필요 2건", "예수금 기재 1/10건",
                   '/test/risks#cash-statement', '11.30 14:00', '11.30 08:00'):
        assert phrase in page
    assert "일부 근거 대기" not in page
    after_close = market_panel.decision_status(tmp_path, now=now.replace(hour=17), board=board, limits=limits)
    assert "재계산 대기" in after_close and "TEST" not in after_close


def case(**changes):
    base = dict(market="US", day=DAY, symbol="DEMO", kind="종목", evidence="관련 보도", source=SOURCE,
                name="공개 테스트", issue="공시 대기", flow="확인 대기", trend="주간 확인 대기",
                insight="비용 재검토", revisit="다음 거래일", refs=[], change_pct="5")
    return dict(base, **changes)


def test_sample_same_day_spreads_and_previous_volatility():
    assert scan.spread_bps("99", "101") == 200
    with pytest.raises(ValueError):
        scan.spread_bps("101", "99")
    from datetime import timedelta
    end = datetime.fromisoformat(DAY+"T20:00:00+00:00")
    stamps = [(end-timedelta(days=n)).timestamp() for n in reversed(range(23))]
    closes = [100 + i % 3 for i in range(22)] + [140]
    q = dict(high=closes, low=closes, close=closes, volume=[200]*22+[500])
    chart = dict(chart=dict(result=[dict(meta=dict(symbol="DEMO"),timestamp=stamps,
                 indicators=dict(quote=[q],adjclose=[dict(adjclose=closes)]))]))
    one, = scan.chart("US","DEMO","공개","종목",json.dumps(chart),DAY,SOURCE)
    assert one["z"] > 2 and one["volume_multiple"] == 2.5 and "spread_bps" not in one
    assert not scan.chart("US","DEMO","공개","종목",json.dumps(chart),"2025-05-21",SOURCE)


def test_program_validates_units_columns_and_days():
    def tr(cols):
        return "<tr>"+"".join("<td>"+str(x)+"</td>" for x in cols)+"</tr>"
    body = "단위: 백만원<table>"+tr(["차익거래","비차익거래","전체"])+tr(["매도","매수","순매수"]*3)
    body += "".join(tr([d,2,3,1,5,3,-2,7,6,-1]) for d in ("25.05.20","25.05.19","25.05.16","25.05.15","25.05.14"))
    rows = scan.program(body.encode(),DAY,"KOSPI",SOURCE)
    assert [r["five_day_net"] for r in rows] == [5,-10,-5]
    with pytest.raises(ValueError):
        scan.program(body.replace("백만원","주").encode(),DAY,"KOSPI",SOURCE)


def test_cases_are_dated_and_portfolio_is_local(tmp_path,monkeypatch):
    package = tmp_path.resolve()
    sample = dict(section="moves",status="확인",rows=[dict(case(),change_pct=5,basis="공개 표본")])
    review.run_scan(package,DAYS,collector=lambda _:{"demo":sample})
    review.run_scan(package,DAYS,collector=lambda _:{"demo":dict(section="moves",rows=[],status="연결 실패")})
    review.import_cases(package,"market-cases",AT,[case()])
    review.import_cases(package,"market-cases",AT,[case()])
    snapshot = review.snapshot(package)
    assert snapshot["sources"]["demo"]["success"] and snapshot["sources"]["demo"]["status"] == "연결 실패"
    assert snapshot["sources"]["demo"]["rows"] == 1
    assert len(snapshot["cases"]) == 1
    q = case(bid="100",ask="101",venue="Cboe BZX",observed="2025-05-20T15:45:00-04:00")
    del q["change_pct"]
    review.import_cases(package,"market-cases",AT,[q])
    assert review.snapshot(package)["spreads"][0]["spread_bps"] == 99.502
    with pytest.raises(ValueError):
        review.import_cases(package,"market-cases",AT,[dict(q,day="2025-05-19")])
    with pytest.raises(ValueError):
        review.import_cases(package,"market-cases",AT,[case(source="http://localhost/private")])
    with pytest.raises(ValueError):
        review.import_cases(package,"market-cases",AT,[case(weight="private")])
    portfolio = [dict(provider="mock",account="test",holdings=[dict(symbol="테스트 전용",currency="USD")])]
    monkeypatch.setattr(review.portfolio,"portfolio_accounts",lambda *_:portfolio)
    pid = intel.position_id("mock","test","테스트 전용","USD")
    intel.update_json(package,intel.NOTES,{},lambda _:dict(tags={pid:["underlying:US:DEMO","sector:KR:DEMO"]}))
    review.crosscheck(tmp_path,package)
    assert "테스트 전용" not in json.dumps(review.snapshot(package),ensure_ascii=False)
    matches = intel.private_json(package,review.MATCHES,{})["matched"]
    assert matches and {r["relation"] for r in matches} == {"기초주식"}
    assert "테스트 전용" in market_panel.render(package,"/test","US")
    html = market_panel.render(package, "/test", "US")
    assert "완료일 자료 1/1개 원천" in html and "최근 요청 성공 0/1개 원천" in html and "연결 실패" in html
    assert "signal-num up" not in market_panel.render(package,"/test","KR")
    review.run_scan(package,{"KR":"2025-05-21","US":"2025-05-21"},collector=lambda _:{"demo":dict(section="moves",rows=[],status="연결 실패")})
    assert not review.snapshot(package)["cases"] and not review.snapshot(package)["groups"]
    assert "완료일 자료 0/1개 원천" in market_panel.render(package, "/test", "US")


def test_retry_skips_retained_live_listings_after_market_open(tmp_path, monkeypatch):
    from private_accounts import discovery

    at = datetime.now(timezone.utc).isoformat()
    good = dict(section="moves", status="해당 기준일·유효 관측 없음", success=at, attempt=at,
                rows=[dict(day=DAY, market="KR")])
    old = dict(good, rows=[dict(day="2025-05-19", market="KR")])
    feeds = {"KOSPI": good, "KOSDAQ": old, "프로그램 KOSPI": dict(good, section="program", status="HTTP 410")}
    intel.update_json(tmp_path, review.FILE, {}, lambda _: dict(days=DAYS, at=at, feeds=feeds))
    monkeypatch.setattr(discovery, "price_window", lambda market, _: (DAY, "2025-05-21" if market == "KR" else None))
    attempted = set()
    def collect(days, selected):
        attempted.update(selected)
        return {}
    monkeypatch.setattr(scan, "collect", collect)
    monkeypatch.setattr(review, "crosscheck", lambda *_: None)
    review.retry_pending(tmp_path, tmp_path)
    assert attempted == {"KOSDAQ", "프로그램 KOSPI"}
    assert intel.private_json(tmp_path, review.FILE, {})["feeds"]["KOSPI"] == good


def test_market_structure_uses_publication_time_and_selected_market(tmp_path):
    package = tmp_path.resolve()
    review.run_scan(package,DAYS,collector=lambda _: {})
    row = dict(market="KR",venue="KOSPI",kind="거래소 조치",as_of=DAY+"T09:06:00+09:00",
               published=DAY+"T09:11:00+09:00",title="공개 테스트 공지",source=SOURCE,
               implication="장중 관측",revisit="마감 점검")
    review.import_structure(package,"market-structure",AT,[row])
    assert "공개 테스트 공지" in market_panel.render(package,"/sample","KR")
    assert "공개 테스트 공지" not in market_panel.render(package,"/sample","US")
    with pytest.raises(ValueError):
        review.import_structure(package,"market-structure",AT,[dict(row,published=DAY+"T08:00:00+09:00")])


def test_overnight_watch_uses_only_known_same_session_closes(tmp_path):
    def at(value):
        return review.overnight_watch(tmp_path, datetime.fromisoformat(value))

    rows = [case(symbol=symbol, kind=kind, source=url, change_pct="-5")
            for symbol, (kind, url) in review.OVERNIGHT_SAMPLES.items()]
    with pytest.raises(ValueError):
        review.import_cases(tmp_path, "market-cases", AT, [dict(rows[0], symbol="OTHER")])
    review.import_cases(tmp_path, "market-cases", AT, rows[:1])
    assert at(AT)["state"].startswith("판단 보류")
    assert not at("2025-05-21T07:00:00+09:00")["samples"]
    review.import_cases(tmp_path, "market-cases", AT, rows[1:])
    assert at(AT)["state"].startswith("경보")
    assert not at("2025-05-22T08:00:00+09:00")["samples"]
    reviewed = "2025-05-21T08:30:00+09:00"
    intel.update_json(tmp_path, review.FILE, {}, lambda _: dict(feeds={
        "SOXX": dict(success=reviewed, rows=[dict(rows[0], change_pct=-4.99)])}))
    assert at(AT)["state"].startswith("경보")
    assert at(reviewed)["state"] == "동반 급락 조건 미충족"
    assert at(reviewed)["samples"]["SOXX"]["checked"] == reviewed


def test_daily_refresh_collects_only_missing_public_closes(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(AT).astimezone(tz)

    monkeypatch.setattr(review, "datetime", Clock)
    review.import_cases(tmp_path, "market-cases", AT, [case(symbol="NVDA", change_pct="-7")])

    def collect(days, selected):
        assert days["US"] == DAY and selected == {"SOXX"}
        return {"SOXX": dict(status="확인", rows=[case(symbol="SOXX", kind="섹터 ETF 표본", change_pct=-6)])}

    review.refresh_overnight(tmp_path, collector=collect)
    assert review.overnight_watch(tmp_path, Clock.now(timezone.utc))["state"].startswith("경보")
    review.refresh_overnight(tmp_path, collector=lambda *_a, **_k: pytest.fail("duplicate collection"))


def test_verified_us_session_survives_holiday_and_checks_early_close(tmp_path):
    checked = "2026-11-25T16:04:00-05:00"
    rows = [dict(case(symbol=symbol, kind=kind, source=url, change_pct="-5"), day="2026-11-25")
            for symbol, (kind, url) in review.OVERNIGHT_SAMPLES.items()]
    review.import_cases(tmp_path, "market-cases", checked, rows)
    before = datetime.fromisoformat("2026-11-27T12:59:59-05:00")
    watch = review.overnight_watch(tmp_path, before, completed_day="2026-11-25")
    assert watch["day"] == "2026-11-25" and watch["state"].startswith("경보")
    for incomplete in ("2026-11-27", "2026-11-28", "2026-11-30"):
        with pytest.raises(ValueError):
            review.overnight_watch(tmp_path, before, completed_day=incomplete)
    after = datetime.fromisoformat("2026-11-27T13:00:00-05:00")
    assert review.overnight_watch(tmp_path, after, completed_day="2026-11-27")["samples"] == {}


@pytest.mark.parametrize("market,stamp,expected", [
    ("US", "2026-11-26T11:30:00-05:00", ("2026-11-25", None)),
    ("US", "2026-11-27T13:00:00-05:00", ("2026-11-27", None)),
    ("KR", "2026-12-31T11:30:00+09:00", ("2026-12-30", None)),
    ("KR", "2027-01-04T08:00:00+09:00", ("2026-12-30", None)),
    ("KR", "2027-02-09T16:00:00+09:00", ("2027-02-05", None)),
    ("US", "2027-12-31T17:00:00-05:00", ("2027-12-31", None)),
    ("US", "2028-07-03T13:00:00-04:00", ("2028-07-03", None)),
])
def test_schedule_skips_exchange_specific_closures(market, stamp, expected):
    from private_accounts import discovery
    assert discovery.price_window(market, datetime.fromisoformat(stamp)) == expected


def test_alternate_program_table_requires_matching_venue_date_and_money_unit():
    header = ["일자", "차익거래순매수 (백만원)", "비차익거래순매수 (백만원)", "전체순매수 (백만원)"]
    def tr(values):
        return "<tr>" + "".join(f"<td>{v}</td>" for v in values) + "</tr>"
    body = "".join(f"<h2>{venue} 프로그램매매 일별 추이</h2><table>"
                   + tr(header) + tr([DAY, 2, net, net + 2]) + "</table>"
                   for venue, net in (("코스피", -5), ("코스닥", 12)))
    rows = scan.daily_program(body.encode(), "KOSDAQ", DAY)
    assert [r["net"] for r in rows] == [2, 12, 14]
    assert all(r["five_day_net"] is None for r in rows)
    assert not scan.daily_program(body.encode(), "KOSPI", "2025-05-21")
    with pytest.raises(ValueError):
        scan.daily_program(body.replace("백만원", "천주").encode(), "KOSPI", DAY)


def test_program_collection_reads_each_shared_table_once_and_falls_back():
    calls = []
    def fetch(source):
        calls.append(source["url"])
        return b"<html></html>"
    result = scan.collect(DAYS, fetcher=fetch, selected={"프로그램 KOSPI", "프로그램 KOSDAQ"})
    assert calls == [scan.PROGRAM_HANKYUNG, scan.PROGRAM_DAILY]
    assert {r["status"] for r in result.values()} == {"프로그램 일별 표 해당일 없음"}


def _nuxt(day):
    stamp = day.replace("-", "")
    row = "{{mrg_asks_amt:{0},mrg_bids_amt:{1},nmg_asks_amt:b,nmg_bids_amt:{2},workdate:{3}}}"
    kospi = row.format(100.4, 160.2, 900, "a") + "," + row.format(1, 2, 3, "c")
    kosdaq = row.format(10, 4, 2, "a")
    return ('<script>window.__NUXT__=(function(a,b,c,d){return {data:[{kospiProgramInvestments:{data:['
            + kospi + ']},kosdaqProgramInvestments:{data:[' + kosdaq + ']}}]}}("'
            + stamp + '",1000.5,"20000101",null));</script>').encode()


def test_hankyung_program_reads_net_amounts_per_venue_and_date():
    kospi = scan.hankyung_program(_nuxt(DAY), "KOSPI", DAY)
    # 차익 160.2-100.4, 비차익 900-1000.5 (같은 값은 Nuxt 인자로 빠진다)
    assert [r["net"] for r in kospi] == [60, -100, -41]
    assert kospi[0]["sample_days"] == [DAY, "2000-01-01"] and kospi[0]["five_day_net"] is None
    assert [r["net"] for r in scan.hankyung_program(_nuxt(DAY), "KOSDAQ", DAY)] == [-6, -998, -1004]
    assert scan.hankyung_program(_nuxt(DAY), "KOSPI", "1999-12-31") == []


def test_hankyung_program_rejects_unknown_state_shapes():
    with pytest.raises(ValueError):
        scan.hankyung_program(b"<html>no state</html>", "KOSPI", DAY)
    odd = _nuxt(DAY).replace(b",null));", b",new Date()));")
    with pytest.raises(ValueError):
        scan.hankyung_program(odd, "KOSPI", DAY)


def test_program_collection_prefers_hankyung_and_skips_old_source_when_confirmed():
    calls = []
    def fetch(source):
        calls.append(source["url"])
        return _nuxt(DAYS["KR"])
    result = scan.collect(DAYS, fetcher=fetch, selected={"프로그램 KOSPI", "프로그램 KOSDAQ"})
    assert calls == [scan.PROGRAM_HANKYUNG]
    assert {r["status"] for r in result.values()} == {"확인"}
    assert result["프로그램 KOSPI"]["rows"][0]["source"] == scan.PROGRAM_HANKYUNG


def test_incomplete_fixed_token_book_records_only_received_quotes():
    raw = json.dumps(dict(error=[], result={"AAPLxUSD": {"a": ["11"], "b": ["10"]}})).encode()
    feed = scan.collect(DAYS, fetcher=lambda _: raw, selected={"Kraken xStocks"})["Kraken xStocks"]
    assert feed["status"] == "일부 호가 누락" and len(feed["rows"]) == 1


def test_session_keeps_other_venue_when_only_one_cutoff_advances(tmp_path):
    sample = dict(section="moves", status="확인", rows=[dict(day=DAY, market="KR")])
    review.run_scan(tmp_path, DAYS, collector=lambda _: {"KOSPI": sample})
    stamp = intel.private_json(tmp_path, review.FILE, {})["feeds"]["KOSPI"]["success"]
    next_days = dict(DAYS, US="2025-05-21")
    review.run_scan(tmp_path, next_days, collector=lambda _: {})
    saved = intel.private_json(tmp_path, "market_session_2025-05-20_2025-05-21.json", {})["feeds"]["KOSPI"]
    assert saved["rows"] == sample["rows"] and saved["success"] == stamp


def test_batch_panel_explains_missing_sources_and_offers_a_manual_run(tmp_path):
    from private_accounts import market_schedule
    now = datetime(2026, 12, 1, 8, 50, tzinfo=intel.KST)
    receipt = {"finished": now.isoformat(), "target_day": "2026-11-30", "quotes": {"KOSPI": "최근 성공 시세 재사용"},
               "screens": {"국내 프로그램": "프로그램 일별 표 수신 실패", "반도체": "확인"},
               "analysts": {"filings/dart": "DART 조회 키 필요", "x/feed": "X 조회 토큰 필요",
                            "macro/fred": "원천 도메인 이름 조회 실패(DNS)", "local/book": "로컬 자료 읽음 · 관측 기준일 경과"},
               "filings": "최근 성공 원천 재사용", "token_spread": "확인",
               "history": {"etn": {"status": "KRX ETN 조회 키 필요"}}, "analysis": {"stages": {}}}
    intel.update_json(tmp_path, "market_batch_KR_2026-12-01.json", {}, lambda _: {"a": receipt})
    slot = now.replace(hour=8, minute=0)
    intel.update_json(tmp_path, "market_slots_KR_2026-12-01.json", {}, lambda _: {slot.isoformat(): [
        {"owner": "standalone", "state": "finished", "exit_code": 2, "received_public_data": False},
        {"owner": "dashboard", "state": "finished", "exit_code": 2, "received_public_data": True}]})
    reasons = market_panel.failure_reasons(receipt)
    assert reasons == {"키·연락처 필요": ["dart", "feed", "KRX ETN"], "연결 실패": ["국내 프로그램", "fred"],
                       "로컬 자료 갱신 필요": ["book"]}
    html = market_panel.batch_status(tmp_path, now=now, base="/route", csrf="c")
    assert "08:00 일부 미완료 · 외부 자료 수신" in html and "키·연락처 필요 3건" in html
    assert 'action="/route/desk/manager/market-run"' in html and 'value="KR"' in html and "disabled" not in html
    intel.update_json(tmp_path, market_schedule.MANUAL, {}, lambda _: {"KR": {"state": "running", "started_utc": now.isoformat()}})
    html = market_panel.batch_status(tmp_path, now=now, base="/route", csrf="c")
    assert "국내 수동 수집·분석 진행 또는 대기 중" in html and "disabled" in html
    assert "market-run" not in market_panel.batch_status(tmp_path, now=now)


def test_sector_chart_with_missing_last_close_uses_the_closed_session_price():
    import json
    from agents import market_anomalies as m
    end = int(datetime.fromisoformat("2026-11-30T16:00:00-05:00").timestamp())
    stamps = [end - 86400 * k - 6 * 3600 for k in range(24, -1, -1)]
    closes = [100.0 + k for k in range(25)]
    closes[-1] = None
    def doc(at):
        return json.dumps({"chart": {"result": [{"meta": {
            "symbol": "XLC", "regularMarketPrice": 130.0, "regularMarketTime": at, "regularMarketDayHigh": 131,
            "regularMarketDayLow": 120, "currentTradingPeriod": {"regular": {"end": end}}},
            "timestamp": stamps, "indicators": {
                "quote": [{"close": list(closes), "high": [c and c + 1 for c in closes], "low": [c and c - 1 for c in closes],
                           "open": list(closes), "volume": [1000] * 25}],
                "adjclose": [{"adjclose": list(closes)}]}}]}}).encode()
    rows = m.chart("US", "XLC", "커뮤니케이션", "섹터 ETF 표본", doc(end), "2026-11-30", "u")
    assert rows[0]["change_pct"] == round((130 / 123 - 1) * 100, 3) and "보완" in rows[0]["close_note"]
    with pytest.raises(ValueError):
        m.chart("US", "XLC", "커뮤니케이션", "섹터 ETF 표본", doc(end - 3600), "2026-11-30", "u")
