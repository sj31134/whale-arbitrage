from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest

from agents import intelligence
from private_accounts import market_batch, market_schedule as schedule


def kst(value):
    return datetime.fromisoformat(value + "+09:00")


@pytest.mark.parametrize("market,value,expected", [
    ("KR", "2026-11-30T07:59", None),
    ("KR", "2026-11-30T08:00", "2026-11-30T08:00"),
    ("KR", "2026-11-30T11:29", "2026-11-30T08:00"),
    ("KR", "2026-11-30T11:30", "2026-11-30T11:30"),
    ("KR", "2026-11-30T17:30", "2026-11-30T16:00"),
    ("US", "2026-11-30T06:30", "2026-11-30T06:30"),
    ("US", "2026-11-30T05:00", None),                  # 겨울에는 미국장 마감(06:00) 전이라 회차가 없다
    ("US", "2026-11-30T18:00", None),
    ("US", "2026-11-30T21:00", "2026-11-30T21:00"),
    ("US", "2026-12-01T02:59", "2026-11-30T21:00"),
    ("US", "2026-12-01T03:01", None),
    ("US", "2026-07-01T06:30", "2026-07-01T06:30"),
])
def test_latest_elapsed_slot_coalesces_wake_in_kst(market, value, expected):
    slot = schedule.latest_slot(market, kst(value).astimezone(timezone.utc))
    assert slot == (kst(expected) if expected else None)


def mock_batch(monkeypatch, outcomes):
    calls = []
    def refresh(package, market):
        calls.append(market)
        state, code = outcomes.pop(0)
        received = state == "키 누락" or code == 0
        return dict(started="fake-source-ledger-run", code=code, quotes={"source": state},
                    screens={}, variables={}, analysts={}, macro_fetch={}, token_spread="",
                    filings="수신" if received else "미수집")
    monkeypatch.setattr(market_batch, "refresh", refresh)
    monkeypatch.setattr(market_batch, "report", lambda result: result["code"])
    return calls


def test_dns_failure_hands_slot_to_native_and_deduplicates_restart(tmp_path, monkeypatch):
    calls = mock_batch(monkeypatch, [("DNS 실패", 2), ("키 누락", 2), ("수집 완료", 0)])
    at = kst("2026-11-30T11:32")
    run = lambda who, **kw: schedule.run_once(tmp_path, "KR", who, clock=lambda: at, **kw)
    assert run("cli") == 2 and run("cli") == 2
    assert run("dashboard") == 2
    for _ in range(5):
        assert run("dashboard") == 2
    assert calls == ["KR", "KR"]
    assert run("cli", force=True) == 0 and run("dashboard") == 0
    receipt = intelligence.private_json(tmp_path, "market_slots_KR_2026-11-30.json", {})
    attempts = receipt[kst("2026-11-30T11:30").isoformat()]
    assert [(r["owner"], r["exit_code"]) for r in attempts] == [("cli", 2), ("dashboard", 2), ("cli", 0)]
    assert attempts[0]["started_utc"] == "2026-11-30T02:32:00+00:00"
    assert not attempts[0]["received_public_data"] and attempts[1]["received_public_data"]


def test_native_outage_retries_once_after_cooldown_and_cli_outside_grace_is_manual(tmp_path, monkeypatch):
    calls = mock_batch(monkeypatch, [("DNS 실패", 2)] * 3)
    at = kst("2026-11-30T08:00")
    for delay in (0, 1, 14, 15, 16, 30, 180):
        now = at + timedelta(minutes=delay)
        assert schedule.run_once(tmp_path, "KR", "dashboard", clock=lambda: now) == 2
    assert len(calls) == 2
    assert schedule.run_once(tmp_path, "KR", "cli", clock=lambda: now) == 2
    assert len(calls) == 3


def test_market_lock_survives_conflicting_trigger_and_releases_after_job(tmp_path, monkeypatch):
    calls = mock_batch(monkeypatch, [("수집 완료", 0)])
    refresh = market_batch.refresh
    started, release = Event(), Event()
    def block(package, market):
        started.set()
        assert release.wait(5)
        return refresh(package, market)
    monkeypatch.setattr(market_batch, "refresh", block)
    args = (tmp_path, "US")
    clock = lambda: kst("2026-11-30T06:30")
    result = []
    thread = Thread(target=lambda: result.append(schedule.run_once(*args, "dashboard", clock=clock)))
    thread.start()
    try:
        assert started.wait(5)
        assert schedule.run_once(*args, "cli", clock=clock) == 2
    finally:
        release.set()
        thread.join(5)
    assert result == [0] and schedule.run_once(*args, "cli", clock=clock) == 0
    assert calls == ["US"]


def test_no_catchup_outside_window_and_explicit_cli_still_fetches(tmp_path, monkeypatch):
    clk = lambda: kst("2026-11-30T18:00")
    calls = mock_batch(monkeypatch, [("수집 완료", 0)])
    assert schedule.run_once(tmp_path, "US", "dashboard", clock=clk) == 0
    assert not (tmp_path / ".local").exists()
    assert schedule.run_once(tmp_path, "US", "cli", clock=clk) == 0 and calls == ["US"]
    assert not list((tmp_path / ".local").glob("market_slots*.json"))


def test_positive_response_plus_transient_failure_retries_once(tmp_path, monkeypatch):
    calls = mock_batch(monkeypatch, [("HTTP 503", 2), ("HTTP 503", 2), ("HTTP 403", 2)])
    refresh = market_batch.refresh
    def partial(package, market):
        result = refresh(package, market)
        result["filings"] = "수신"
        return result
    monkeypatch.setattr(market_batch, "refresh", partial)
    at = kst("2026-11-30T11:30")
    for owner, delay in (("cli", 0), ("dashboard", 1), ("dashboard", 2), ("dashboard", 16), ("dashboard", 45)):
        now = at + timedelta(minutes=delay)
        assert schedule.run_once(tmp_path, "KR", owner, clock=lambda: now) == 2
    assert len(calls) == 3
    receipt = intelligence.private_json(tmp_path, "market_slots_KR_2026-11-30.json", {})[at.isoformat()]
    assert all(r["received_public_data"] for r in receipt)
    assert [r["retryable"] for r in receipt] == [True, True, False]


def test_abandoned_claim_is_recovered_once(tmp_path, monkeypatch):
    calls = mock_batch(monkeypatch, [("수집 완료", 0)])
    at = kst("2026-11-30T16:00")
    key = at.isoformat()
    stale = {"state": "running", "owner": "dashboard", "started_utc": at.astimezone(timezone.utc).isoformat()}
    intelligence.update_json(tmp_path, "market_slots_KR_2026-11-30.json", {}, lambda _: {key: [stale]})
    for delta in (1, 15, 16):
        now = at + timedelta(minutes=delta)
        assert schedule.run_once(tmp_path, "KR", "dashboard", clock=lambda: now) == (2 if delta == 1 else 0)
    assert len(calls) == 1


def test_primary_worker_checks_both_markets_and_stops_between_cycles(tmp_path, monkeypatch):
    stop = Event()
    calls = []
    def collect(package, market, owner, *, after=None):
        assert package == tmp_path and callable(after)  # 회차 뒤 계좌 API·경보 후속 단계
        calls.append((market, owner))
        if market == "US":
            stop.set()
    monkeypatch.setattr(schedule, "run_once", collect)
    schedule.worker(tmp_path, stop)
    assert calls == [("KR", "dashboard"), ("US", "dashboard")]


def test_korean_and_us_batches_never_overlap(tmp_path, monkeypatch):
    import time
    active, overlap, seen = [], [], []
    def refresh(package, market):
        active.append(market)
        overlap.append(len(active))
        time.sleep(0.2)
        seen.append(market)
        active.remove(market)
        return dict(started=market, quotes={}, screens={}, variables={}, filings="수신", token_spread="확인", macro_fetch={})
    monkeypatch.setattr(market_batch, "refresh", refresh)
    monkeypatch.setattr(market_batch, "report", lambda result: 0)
    monkeypatch.setattr(schedule, "SERIAL_WAIT", timedelta(seconds=10))
    runs = [Thread(target=schedule.run_once, args=(tmp_path, m, "cli"), kwargs=dict(force=True)) for m in ("KR", "US")]
    for run in runs:
        run.start()
    for run in runs:
        run.join(15)
    assert sorted(seen) == ["KR", "US"] and max(overlap) == 1


def test_waiting_for_the_other_market_gives_up_with_a_clear_error(tmp_path):
    (tmp_path / ".local").mkdir(mode=0o700)
    with schedule.serial(tmp_path):
        with pytest.raises(TimeoutError):
            with schedule.serial(tmp_path, wait=timedelta(seconds=0.3), pause=0.05):
                pass
    with schedule.serial(tmp_path, wait=timedelta(seconds=1)):
        pass
