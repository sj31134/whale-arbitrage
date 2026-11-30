import json
from datetime import datetime, timedelta, timezone
from threading import Event, Thread

from agents import intelligence
from private_accounts import market_analysis as analysis

NOW = datetime(2026, 11, 30, 8, tzinfo=timezone.utc)
DAYS = {"KR": "2026-11-30", "US": "2026-11-27"}


def mock_stages(monkeypatch, calls):
    def calculate(key):
        def run(*args):
            calls.append(key)
            return {"status": "complete"}
        return run

    def candidates(refresh, *args):
        return calculate("discovery" if refresh is analysis.discovery.refresh else "contrarian")()

    for key in analysis.STAGES:
        if key in ("discovery", "contrarian"):
            continue
        name = "_daily" if key == "daily_review" else "_" + key
        monkeypatch.setattr(analysis, name, calculate(key))
    monkeypatch.setattr(analysis, "_candidates", candidates)


def test_post_collection_order_stale_run_and_last_success(tmp_path, monkeypatch):
    calls = []
    mock_stages(monkeypatch, calls)
    directory = tmp_path / "accounts"
    first = analysis.run(tmp_path, "KR", DAYS, NOW, ([], {}), directory=directory, clock=lambda: NOW)
    assert calls == list(analysis.STAGES)
    assert first["status"] == "complete" and set(first["last_success"]) == set(analysis.STAGES)
    calls.clear()

    def outage(refresh, *args):
        if refresh is analysis.discovery.refresh:
            raise RuntimeError("sensitive provider detail")
        return {"status": "partial"}

    monkeypatch.setattr(analysis, "_candidates", outage)
    when = NOW + timedelta(minutes=1)
    second = analysis.run(tmp_path, "US", DAYS, when, None, directory=directory, clock=lambda: when)
    assert second["status"] == "error"
    assert second["stages"]["tournament"]["status"] == "blocked" and "tournament" not in calls
    assert calls[-2:] == ["risk", "daily_review"]
    assert second["last_success"]["tournament"] == first["last_success"]["tournament"]
    assert "sensitive" not in json.dumps(second)
    stale = analysis.run(tmp_path, "KR", DAYS, NOW, None, directory=directory, clock=lambda: when)
    assert all(stage["reason"] == "newer_batch" for stage in stale["stages"].values())
    assert intelligence.private_json(tmp_path, analysis.FILE, {}) == second


def test_simultaneous_markets_do_not_mix_shared_outputs(tmp_path, monkeypatch):
    calls = []
    mock_stages(monkeypatch, calls)
    acquired = Event()
    release = Event()

    def overnight(*_):
        acquired.set()
        assert release.wait(3)
        return {"status": "complete"}

    monkeypatch.setattr(analysis, "_overnight", overnight)
    results = {}
    def invoke(market, started):
        results[market] = analysis.run(tmp_path, market, DAYS, started, None,
                                       directory=tmp_path / "fixtures", clock=lambda: NOW)
    newest = Thread(target=invoke, args=("KR", NOW))
    newest.start()
    assert acquired.wait(3)
    older = Thread(target=invoke, args=("US", NOW - timedelta(minutes=1)))
    older.start()
    release.set()
    newest.join(5)
    older.join(5)
    assert results["KR"]["status"] == "complete"
    assert results["US"]["stages"]["daily_review"]["reason"] == "newer_batch"
    assert calls.count("tournament") == 1


def test_receipts_distinguish_wrong_sessions_and_valid_no_winner(tmp_path, monkeypatch):
    rows = [dict(market=m, price=10, symbol="DEMO", name="sample", price_session="close",
                 price_source="https://www.sec.gov/Archives/edgar/example.htm", price_as_of=day)
            for m, day in DAYS.items()]
    def public_candidates(package, *, completed_days, now):
        assert completed_days == DAYS
        return dict(status="complete", candidates=rows, attempt=now.isoformat())
    assert analysis._candidates(public_candidates, tmp_path, DAYS, NOW)["status"] == "complete"
    rows[0]["price_as_of"] = "2026-11-27"
    assert analysis._candidates(public_candidates, tmp_path, DAYS, NOW)["status"] == "partial"
    board = dict(days=DAYS, updated=NOW.isoformat(), stocks=dict(status="complete", tracks={
        "contrarian": {"status": "no_qualifier", "leader": None}, "core": {"status": "complete"}}))
    monkeypatch.setattr(analysis.tournament, "run_tournament", lambda *_a, **_kw: board)
    assert analysis._tournament(tmp_path, DAYS, NOW)["status"] == "complete"
    board["updated"] = (NOW - timedelta(seconds=1)).isoformat()
    assert analysis._tournament(tmp_path, DAYS, NOW)["status"] == "blocked"
    assert analysis._risk(tmp_path, tmp_path, DAYS, NOW, None)["status"] == "blocked"


def test_cash_update_does_not_certify_stale_position_quantities(tmp_path, monkeypatch):
    limits = dict(market_days=DAYS, mode="기존 보유수량 기준 추정", cash_floor="충족", ai_cap="충족",
                  cash_coverage={"expected": 1, "missing": 0, "stale": 0})
    monkeypatch.setattr(analysis.crash_risk, "refresh", lambda *a, **kw: dict(composite_score=20, limits=limits))
    receipt = analysis._risk(tmp_path, tmp_path, DAYS, NOW, ([], {}))
    assert receipt["status"] == "partial" and receipt["cash_coverage"] == limits["cash_coverage"]
    limits["mode"] = "마감 확정"
    assert analysis._risk(tmp_path, tmp_path, DAYS, NOW, ([], {}))["status"] == "complete"


def test_account_receipts_require_a_new_snapshot_and_report(tmp_path, monkeypatch):
    from private_accounts import price_history, store
    package, directory = tmp_path / "project", tmp_path / "ledger"
    package.mkdir()
    when = NOW.replace(microsecond=271829)
    with store.database(directory, True) as db:
        store.save(db, "kis", "fixture", when.isoformat(), [("USD", "USD", "1", "1")])
    snapshot = analysis._snapshots(directory, package, when)
    assert snapshot["status"] == "complete" and datetime.fromisoformat(snapshot["observed"]) == when
    monkeypatch.setattr(price_history, "snapshots", lambda *args: None)
    assert analysis._snapshots(directory, package, when + timedelta(microseconds=1))["status"] == "unavailable"
    day = when.astimezone(intelligence.KST).date().isoformat()
    intelligence.update_json(package, analysis.daily_review.FILE, {}, lambda _: {day: {"generated": when.isoformat()}})
    monkeypatch.setattr(analysis.daily_review, "save", lambda *_: None)
    assert analysis._daily(directory, package, lambda: when + timedelta(seconds=1))["status"] == "unavailable"


def test_strategy_date_alone_cannot_confirm_an_unverified_market(tmp_path, monkeypatch):
    registry = analysis.strategy_registry
    def refreshed(_package, *, completed_days):
        assert completed_days == DAYS
        return {"study1": "a", "study2": "b"}
    monkeypatch.setattr(registry, "refresh", refreshed)
    with registry.database(tmp_path) as db:
        for key, kr_count in (("a", 0), ("b", 2)):
            payload = dict(days=DAYS, markets=dict(KR=dict(n=kr_count, sampled=2), US=dict(n=1, sampled=1)))
            db.execute("INSERT INTO experiment(id,result) VALUES(?,?)", (key, json.dumps(payload)))
    result = analysis._strategies(tmp_path, DAYS)
    assert result["status"] == "partial" and result["source_days"] == DAYS
    assert result["markets"]["KR"] == dict(verified_cases=2, sampled_cases=4, complete_experiments=1)
    assert result["markets"]["US"]["complete_experiments"] == 2


def test_closed_discovery_reuse_rejects_future_wrong_market_day_and_intraday(tmp_path, monkeypatch):
    old = (NOW - timedelta(hours=1)).isoformat()
    rows = [dict(market=m, price=12, symbol="ZZ", name="demo", price_session="close",
                 price_source="https://www.sec.gov/Archives/edgar/example.htm", price_as_of=d)
            for m, d in DAYS.items()]
    close = dict(status="complete", target_days=DAYS, expected=len(rows), candidates=rows,
                 context={"kr_bench_day": DAYS["KR"], "us_bench_day": DAYS["US"]},
                 attempt=old, updated=old, last_attempt=NOW.astimezone(intelligence.KST).isoformat(timespec="seconds"),
                 last_attempt_status="partial", public_source_times={"example": old})
    def fresh(*args, **kw):
        return {"status":"partial", "candidates":[], "attempt":NOW.isoformat()}
    monkeypatch.setattr(analysis.discovery, "refresh", fresh)
    check = lambda: analysis._candidates(fresh, tmp_path, DAYS, NOW)
    def save(**edits):
        intelligence.update_json(tmp_path, analysis.discovery.CLOSE_FILE, {}, lambda _: dict(close, **edits))
    save()
    record = check()
    assert record["status"] == "complete" and record["observed"] == {"KR": 1, "US": 1}
    assert record["observed_at"] == old and record["input_mode"] == "completed_session_cache"
    assert record["attempt_status"] == "partial"
    save(attempt=(NOW + timedelta(seconds=1)).isoformat())
    assert check()["status"] == "blocked"
    save(target_days=dict(DAYS, KR="2026-11-27"))
    assert check()["status"] == "blocked"
    save(candidates=[rows[0], dict(rows[1], price_session="intraday")])
    assert check()["status"] == "blocked"
    save(public_source_times={"example": (NOW + timedelta(seconds=1)).isoformat()})
    assert check()["status"] == "blocked"
