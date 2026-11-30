from datetime import datetime
from hashlib import sha256
import re
from urllib.parse import urlencode, urlsplit

from agents import intelligence as intel
from private_accounts import contrarian_value, reports, tournament, tournament_page


DAY = "2026-11-27"
NOW = datetime(2026, 11, 29, 16, tzinfo=intel.KST)
DAYS = {"KR": DAY, "US": DAY}


def close_candidate(symbol, market, total):
    return dict(symbol=symbol, market=market, currency="KRW" if market == "KR" else "USD",
                name=f"후보 {symbol}", total=total, price=100.0, price_as_of=DAY,
                price_session="close", price_source="https://example.org/bars")


def valued_candidate(ledger, symbol, total):
    release = "2026-11-25T10:00:00+09:00"
    ledger[sha256(symbol.encode()).hexdigest()] = dict(
        desk="equities", status="검토 완료", as_of=release, published=release, sources=[
            dict(label=f"EPS US:{symbol} USD/share 2025-12-31 10",
                 url="https://www.sec.gov/Archives/edgar/data/123/000000000026000001/test.htm", as_of=release),
            dict(label=f"PE US:{symbol} 8 20 28 2026-12-15", url="https://example.org/multiple", as_of=release)])
    value = contrarian_value.valuation(ledger, "US", symbol, "USD", NOW)
    assert value is not None
    candidate = close_candidate(symbol, "US", total)
    return dict(candidate, gov_tier="G1", piotroski_3=3, trap_shield_ok=True,
                sizing={"recommended_pct": None}, **contrarian_value.scenarios(value, candidate["price"]))


def set_candidates(package):
    ledger = {}
    survivor = valued_candidate(ledger, "AAA", 65)
    runner = valued_candidate(ledger, "BBB", 63)
    legacy = dict(survivor, symbol="OLD", total=100, valuation={})
    expired = valued_candidate(ledger, "EXPIRED", 100)
    expired["valuation"]["valid_until"] = "2026-10-31"
    radar = dict(status="complete", candidates=[legacy, expired, survivor, runner])
    disc = dict(status="complete",
                context=dict(kr_bench_ret20=-1, us_bench_ret20=1, kr_bench_day=DAY, us_bench_day=DAY),
                candidates=[close_candidate("999999", "KR", 98), close_candidate("CCC", "US", 95)])
    intel.update_json(package, "contrarian_radar.json", {}, lambda _: radar)
    intel.update_json(package, "market_discovery.json", {}, lambda _: disc)
    intel.update_json(package, reports.FILE, {}, lambda _: ledger)


def test_two_different_track_leaders_and_regime_switch(tmp_path):
    set_candidates(tmp_path)
    board = tournament.run_tournament(tmp_path, now=NOW)
    stocks = board["stocks"]
    tracks = stocks["tracks"]
    assert stocks["champion"] is None and stocks["contrarian_pass_count"] == 2
    assert stocks["eliminated_count"] == 0 and tracks["contrarian"]["leader"]["symbol"] == "AAA"
    assert {c["symbol"] for c in stocks["waiting_candidates"]} == {"OLD", "EXPIRED"}
    assert tracks["core"]["leader"]["symbol"] == "CCC"
    assert tracks["core"]["leader"]["score"] > tracks["contrarian"]["leader"]["score"]
    assert all(track["leader"]["price_as_of"] == DAY for track in tracks.values())
    assert board["strategies"]["champion"]["key"] == "variance-cap"
    assert "30분" in board["patterns"]["champion"]["rule"]
    assert "최대낙폭" in stocks["reason"]
    text = tournament_page.champion_banner(tmp_path, "/test", tournament_page.current_board(tmp_path, now=NOW))
    assert 'id="tournament-champions" data-watch' in text
    assert all(word in text for word in ["후보 AAA", "후보 CCC", DAY, "실적 공시", "종가 원문", "사전 가정", "통합 1위는 보류"])
    assert tournament.run_tournament(tmp_path, now=NOW)["battle_id"] == board["battle_id"]
    assert len(tournament.history(tmp_path)) == 1
    intel.update_json(tmp_path, "market_discovery.json", {}, lambda d: dict(d, context=dict(d["context"], kr_bench_ret20=1)))
    shifted = tournament.run_tournament(tmp_path, now=NOW)
    assert shifted["strategies"]["champion"]["key"] == "downside-cap"
    assert shifted["stocks"]["tracks"]["core"]["leader"]["symbol"] == "999999"
    assert shifted["battle_id"] != board["battle_id"] and len(tournament.history(tmp_path)) == 2


def test_tracks_hold_independently_and_keep_prior_dated_result(tmp_path):
    set_candidates(tmp_path)
    tournament.run_tournament(tmp_path, now=NOW)
    intel.update_json(tmp_path, "contrarian_radar.json", {}, lambda doc: dict(doc, status="partial"))
    partial = tournament.run_tournament(tmp_path, now=NOW)
    tracks = partial["stocks"]["tracks"]
    assert tracks["core"]["leader"] and tracks["contrarian"]["leader"] is None
    assert partial["last_track_results"]["contrarian"]["leader"]["symbol"] == "AAA"
    assert "직전 선발" in tournament_page.champion_banner(tmp_path, "/test", partial)
    intel.update_json(tmp_path, "contrarian_radar.json", {}, lambda doc: dict(doc, status="complete"))
    intel.update_json(tmp_path, "market_discovery.json", {}, lambda doc: dict(doc, context={}))
    without_regime = tournament.run_tournament(tmp_path, now=NOW)
    tracks = without_regime["stocks"]["tracks"]
    assert tracks["contrarian"]["leader"] and tracks["core"]["leader"] is None
    assert "벤치마크" in tracks["core"]["reason"] and without_regime["strategies"]["champion"] is None
    before = len(tournament.history(tmp_path))
    for name in ("contrarian_radar.json", "market_discovery.json"):
        intel.update_json(tmp_path, name, {}, lambda doc: dict(doc, candidates=[], status="unavailable"))
    empty = tournament.run_tournament(tmp_path, now=NOW)
    assert empty["stocks"]["status"] == "unavailable" and empty["battle_id"] is None
    assert 'id="tournament-champions" data-watch' in tournament_page.champion_banner(tmp_path, "/test", empty)
    assert empty["last_track_results"]["core"]["days"] == DAYS
    assert len(tournament.history(tmp_path)) == before


def test_post_close_report_cannot_backfill_an_earlier_quote(tmp_path):
    set_candidates(tmp_path)
    key = sha256(b"AAA").hexdigest()
    initial = tournament.run_tournament(tmp_path, now=NOW)
    after = "2026-11-28T04:00:00+09:00"  # The US session closed at 03:00 KST.
    intel.update_json(tmp_path, reports.FILE, {}, lambda doc:
                      dict(doc, **{"c" * 64: dict(doc[key], published=after, as_of=after)}))
    value = contrarian_value.valuation(reports.read(tmp_path), "US", "AAA", "USD", NOW)
    assert value["report"] == "c" * 64
    def update_cache(doc):
        for candidate in doc["candidates"]:
            if candidate["symbol"] == "AAA":
                candidate.update(contrarian_value.scenarios(value, candidate["price"]))
        return doc
    intel.update_json(tmp_path, "contrarian_radar.json", {}, update_cache)
    board = tournament.run_tournament(tmp_path, now=NOW)
    assert board["stocks"]["tracks"]["contrarian"]["leader"]["symbol"] == "BBB"
    assert board["stocks"]["tracks"]["core"] == initial["stocks"]["tracks"]["core"]
    followups = board["post_close_reviews"]
    assert [r["symbol"] for r in followups] == ["AAA"]
    assert followups[0]["price_as_of"] == DAY and followups[0]["valuation"]["report"] == "c" * 64
    assert "종가 이후 확인한 가치평가 1건" in tournament_page.champion_banner(tmp_path, "/test", board)


def test_current_board_picks_up_new_reports_and_withdrawals_without_changing_the_saved_decision(tmp_path):
    set_candidates(tmp_path)
    ledger = {}
    candidates = []
    for symbol, price in (("NARROW", 190), ("DOWNSIDE", 70), ("FURTHER", 100)):
        valued_candidate(ledger, symbol, 68)
        candidates.append(dict(close_candidate(symbol, "US", 68), price=price, piotroski_3=3, gov_tier="G1"))
    candidates.append(dict(close_candidate("REJECT", "US", 90), overheated=True))
    intel.update_json(tmp_path, "contrarian_radar.json", {}, lambda _: dict(status="complete", candidates=candidates))
    saved = tournament.run_tournament(tmp_path, now=NOW)
    history = tournament.history(tmp_path)
    assert saved["contrarian_review"]["still_missing"] == 3 and saved["stocks"]["eliminated_count"] == 1
    after = "2026-11-28T04:00:00+09:00"
    intel.update_json(tmp_path, reports.FILE, {}, lambda _: {key: dict(row, published=after, as_of=after)
                                                            for key, row in ledger.items()})
    updated = tournament_page.current_board(tmp_path, now=NOW)
    assert updated["contrarian_review"] == dict(reviewed=3, below_margin=1, missing_downside=1, other=1, still_missing=0)
    assert updated["stocks"]["tracks"] == saved["stocks"]["tracks"] and updated["battle_id"] == saved["battle_id"]
    assert updated["stocks"]["champion"] is None
    banner = tournament_page.champion_banner(tmp_path, "/test", updated)
    assert "안전마진 미달 1건" in banner and "하방 검증 필요 1건" in banner and "추가 선발 조건 검토 1건" in banner
    withdrawn = dict(ledger[sha256(b"NARROW").hexdigest()], status="판단 보류",
                     published="2026-11-29T06:00:00+09:00", as_of="2026-11-29T06:00:00+09:00")
    intel.update_json(tmp_path, reports.FILE, {}, lambda doc: dict(doc, **{"e" * 64: withdrawn}))
    after_withdrawal = tournament_page.current_board(tmp_path, now=NOW)
    assert after_withdrawal["contrarian_review"] == dict(reviewed=2, below_margin=0, missing_downside=1, other=1, still_missing=1)
    assert tournament.read(tmp_path) == saved and tournament.history(tmp_path) == history


def test_close_winner_withdrawn_afterward_retains_dated_rank_with_current_notice(tmp_path):
    set_candidates(tmp_path)
    saved = tournament.run_tournament(tmp_path, now=NOW)
    changed = "2026-11-29T06:00:00+09:00"
    old = reports.read(tmp_path)[sha256(b"AAA").hexdigest()]
    intel.update_json(tmp_path, reports.FILE, {}, lambda doc:
                      dict(doc, **{"e" * 64: dict(old, published=changed, as_of=changed, status="판단 보류")}))
    board = tournament_page.current_board(tmp_path, now=NOW)
    assert board["stocks"]["tracks"]["contrarian"] == saved["stocks"]["tracks"]["contrarian"]
    assert board["battle_id"] == saved["battle_id"]
    assert [(r["symbol"], r["review_status"]) for r in board["contrarian_evidence_updates"]] == [("AAA", "보고서 재검토")]
    banner = tournament_page.champion_banner(tmp_path, "/test", board)
    assert "마감 당시 트랙 1위 · 현재 근거 재검토" in banner and "현재 가치평가 사용 보류" in banner


def test_tournament_http_route_csrf_and_manager_banner(tmp_path, dashboard_http):
    pkg, directory = tmp_path.resolve() / "project", tmp_path.resolve() / "vault"
    pkg.mkdir()
    with dashboard_http(directory, pkg) as (url, client):
        u = urlsplit(url)

        def req(method, path, fields=None, origin=None):
            headers = {} if origin is None else {
                "Origin": origin, "Content-Type": "application/x-www-form-urlencoded"}
            client.request(method, u.path + path, urlencode(fields) if fields else None, headers)
            resp = client.getresponse()
            assert resp.getheader("Referrer-Policy") == "same-origin"
            return resp.status, resp.read().decode(), resp.getheader("Location")

        for path in ("/tournament", "/strategies", "/risks"):
            code, html, _ = req("GET", path)
            assert code == 200 and '<form method="post"' in html
            # Local forms inherit the response policy. A no-referrer meta makes
            # the browser send Origin: null even when posting to the same page origin.
            assert not re.search(r"""<meta\b[^>]*\bname=["']referrer["']""", html, re.I)

        code, page, _ = req("GET", "/tournament")
        assert code == 200 and "종목·전략·패턴 토너먼트" in page
        action, csrf = re.search(r'<form method="post" action="([^"]+)">'
                                 r'<input type="hidden" name="csrf" value="([^"]+)">', page).groups()
        assert action == u.path + "/desk/manager/tournament-run"
        path = action[len(u.path):]
        local_origin = "http://" + u.netloc
        assert req("POST", path, {"csrf": "invalid"}, local_origin)[0] == 403
        # Origin is rejected at the headers, before the server reads a form body.
        assert req("POST", path, origin="null")[0] == 403

        st, _, loc = req("POST", path, {"csrf": csrf}, local_origin)
        assert st == 303 and loc.endswith("/tournament?done=battled")

        code2, page2, _ = req("GET", loc[len(u.path):])
        assert code2 == 200 and "트랙별 선발 상태를 갱신했습니다" in page2 and not tournament.history(pkg)
        assert "목표 거래일의 공개 완료 종가" in page2

        code_mgr, page_mgr, _ = req("GET", "/desk/manager")
        assert code_mgr == 200 and 'id="tournament-champions"' in page_mgr and "트랙별 종목 선발" in page_mgr


def test_unverified_candidates_and_legacy_history(tmp_path):
    now = datetime(2026, 11, 30, 19, tzinfo=intel.KST)
    pkg = tmp_path
    old_row = {"battle_id": "legacy", "updated": "2026-11-29T16:00:00+09:00"}
    intel.update_json(pkg, tournament.HISTORY_FILE, {}, lambda _: {"items": [old_row]})
    legacy = {"symbol": "TEST", "name": "Demo", "market": "KR", "total": 99, "price": 17}
    bad = [legacy,
           dict(legacy, price_session="close", price_as_of="2026-11-27", price_source="https://example.org"),
           dict(legacy, price_session="close", price_as_of="2026-11-30", price_source="https://127.0.0.1/close"),
           dict(legacy, price_session="close", price_as_of="2026-11-30T14:00:00+09:00", price_source="https://example.org/bar"),
           dict(legacy, price_session="intraday", price_as_of="2026-11-30", price_source="https://example.org")]
    intel.update_json(pkg, "market_discovery.json", {}, lambda _: {"status": "complete", "candidates": bad})
    board = tournament.run_tournament(pkg, now=now)
    assert board["stocks"]["pool_count"] == 0
    assert not board["last_track_results"] and board["stocks"]["champion"] is None
    assert tournament.history(pkg) == [old_row]
    assert board["strategies"]["champion"] is None
    rendered = tournament_page.render(pkg, "/test", "xsrf", {}, "").decode()
    assert "이전 단일 선발 기록" in rendered and "legacy" in rendered


def test_missing_valuation_and_verified_rejections_have_separate_status():
    enough = dict(close_candidate("AAA", "US", 75), gov_tier="G1", piotroski_3=3)
    rejected = dict(close_candidate("BBB", "US", 60), gov_tier="G1", piotroski_3=2)
    empty = dict(status="unavailable", candidates=[])
    regime = dict(phase1=None)
    result = tournament._stock_tournament(dict(status="complete", candidates=[enough, rejected]),
                                           empty, regime, DAYS, NOW, {})
    track = result["tracks"]["contrarian"]
    assert (track["status"], track["missing_valuation"], track["criteria_failed"]) == ("partial", 1, 1)
    result = tournament._stock_tournament(dict(status="complete", candidates=[rejected]),
                                          empty, regime, DAYS, NOW, {})
    assert result["tracks"]["contrarian"]["status"] == "no_qualifier"


def test_verified_scenarios_without_measured_downside_wait_for_risk_evidence():
    ledger = {}
    candidate = valued_candidate(ledger, "AAA", 65)
    candidate.update(price=70, total=None, trap_shield_ok=False)
    candidate.update(contrarian_value.scenarios(candidate["valuation"], candidate["price"]))
    result = tournament._stock_tournament(dict(status="complete", candidates=[candidate]), {},
                                          dict(phase1=None), DAYS, NOW, ledger)
    track = result["tracks"]["contrarian"]
    assert (track["status"], track["missing_valuation"], track["missing_downside"]) == ("partial", 0, 1)
    assert track["criteria_failed"] == 0 and "하방 검증 대기" in track["reason"]


def test_published_sotp_winner_links_the_original_scenarios():
    when = "2026-11-25T10:00:00+09:00"
    symbol = "000001"
    filing = "https://opendart.fss.or.kr/xbrl/viewer/main.do?rcpNo=20260101000001"
    source = "https://example.org/scenarios"
    ledger = {"a" * 64: dict(desk="equities", status="검토 완료", as_of=when, published=when, sources=[
        dict(label=f"EPS KR:{symbol} KRW/share 2025-12-31 20", as_of=when, url=filing),
        dict(label=f"SOTP KR:{symbol} KRW/share 80 200 230 2026-12-15", as_of=when, url=source)])}
    candidate = close_candidate(symbol, "KR", 80)
    value = contrarian_value.valuation(ledger, "KR", symbol, "KRW", NOW)
    candidate.update(contrarian_value.scenarios(value, candidate["price"]), gov_tier="G1", piotroski_3=3,
                     trap_shield_ok=True)
    result = tournament._stock_tournament(dict(status="complete", candidates=[candidate]), {}, dict(phase1=None),
                                          DAYS, NOW, ledger)
    assert result["tracks"]["contrarian"]["leader"]["valuation"]["scenario_url"] == source
    card = tournament_page._track_card(dict(stocks=result), "contrarian", "역발상")
    assert source in card and "사업부문별 가치 원문" in card
