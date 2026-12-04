import subprocess
from datetime import datetime, timedelta, timezone

from private_accounts import full_update, market_batch, market_schedule
from agents import intelligence


class FakeGit:
    def __init__(self, branch="main", dirty="", fetch=0, merge=0, heads=("a" * 40, "a" * 40)):
        self.branch, self.dirty, self.fetch, self.merge, self.heads = branch, dirty, fetch, merge, list(heads)
        self.calls = []

    def __call__(self, args, **kw):
        cmd = args[3:]
        self.calls.append(cmd[0])
        out, code = "", 0
        if cmd[:2] == ["rev-parse", "--abbrev-ref"]:
            out = self.branch + "\n"
        elif cmd[0] == "status":
            out = self.dirty
        elif cmd == ["rev-parse", "HEAD"]:
            out = self.heads.pop(0) + "\n"
        elif cmd[0] == "fetch":
            code = self.fetch
        elif cmd[0] == "merge":
            code = self.merge
            assert "--ff-only" in cmd
        return subprocess.CompletedProcess(args, code, out, "")


def test_update_code_only_fast_forwards_a_clean_main(tmp_path):
    assert full_update.update_code(tmp_path, FakeGit(branch="feature"))[0] == full_update.SKIPPED
    dirty = FakeGit(dirty=" M view.py\n")
    assert full_update.update_code(tmp_path, dirty)[0] == full_update.SKIPPED and "fetch" not in dirty.calls
    assert full_update.update_code(tmp_path, FakeGit(fetch=1))[0] == full_update.FAILED
    assert full_update.update_code(tmp_path, FakeGit(merge=1))[0] == full_update.SKIPPED
    assert full_update.update_code(tmp_path, FakeGit()) == (full_update.DONE, "이미 최신", False)
    status, detail, changed = full_update.update_code(tmp_path, FakeGit(heads=("a" * 40, "b" * 40)))
    assert status == full_update.DONE and changed and "bbbbbbb" in detail


def test_run_steps_keeps_going_after_a_failure(tmp_path):
    def runner(key, package, directory):
        if key == "KR":
            raise OSError("boom")
        return lambda: (full_update.DONE, key)
    results = full_update.run_steps(tmp_path, tmp_path, ("accounts", "KR", "US"), runner=runner)
    assert results == {"accounts": "완료", "KR": "실패", "US": "완료"}
    steps = full_update.read(tmp_path)["steps"]
    assert steps["KR"]["detail"] == "OSError" and steps["US"]["status"] == "완료"


def test_start_runs_code_then_child_and_restarts_only_on_new_code(tmp_path):
    (tmp_path / "pkg").mkdir()
    package = tmp_path / "pkg"
    launched, restarted = [], []

    def child(args, **kw):
        launched.append(args[-2:])
        full_update.run_steps(package, tmp_path, full_update.CHILD_STEPS,
                              runner=lambda key, p, d: lambda: (full_update.DONE, ""))

    assert full_update.start(package, run=child, code=lambda root: (full_update.DONE, "새 버전", True),
                             restart=lambda p, py: restarted.append(p), background=False)
    doc = full_update.read(package)
    assert launched == [["full-update", "--child"]] and restarted == [package]
    assert doc["state"] == "finished" and doc["restarted"] is True
    assert all(doc["steps"][k]["status"] == "완료" for k, _ in full_update.STEPS)

    restarted.clear()
    full_update.start(package, run=child, code=lambda root: (full_update.DONE, "이미 최신", False),
                      restart=lambda p, py: restarted.append(p), background=False)
    assert restarted == []


def test_start_refuses_while_running_and_panel_disables_button(tmp_path):
    intelligence.update_json(tmp_path, full_update.FILE, {}, lambda _: {
        "state": "running", "started_utc": datetime.now(timezone.utc).isoformat(),
        "steps": {"KR": {"status": "진행 중", "detail": ""}}})
    assert full_update.start(tmp_path, background=False) is False
    html = full_update.panel(tmp_path, "/route", "tok")
    assert "disabled" in html and "full-update" in html and "fu-run" in html
    # 오래 멈춘 기록은 진행 중으로 보지 않는다.
    stale = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    intelligence.update_json(tmp_path, full_update.FILE, {}, lambda old: {**old, "started_utc": stale})
    assert not full_update.running(full_update.read(tmp_path))
    assert "disabled" not in full_update.panel(tmp_path, "/route", "tok")


def test_accounts_without_registered_keys_is_skipped_not_failed(tmp_path):
    status, detail = full_update.accounts(tmp_path / "none", sync=lambda *a: None)
    assert status == full_update.SKIPPED and "connect-env" in detail


def test_market_step_forces_a_fresh_cli_run(tmp_path):
    seen = {}

    def run_once(package, market, owner, **kw):
        seen.update(market=market, owner=owner, **kw)
        return 2
    status, _ = full_update.market(tmp_path, "US", run_once=run_once)
    assert status == full_update.PARTIAL
    assert seen == dict(market="US", owner="cli", force=True, fresh=True)


def test_manual_button_and_slot_hook(tmp_path, monkeypatch):
    calls = []

    def refresh(package, market, **kw):
        calls.append(kw)
        return dict(started="x", code=0, quotes={}, screens={}, variables={}, analysts={}, macro_fetch={},
                    token_spread="", filings="수신")
    monkeypatch.setattr(market_batch, "refresh", refresh)
    monkeypatch.setattr(market_batch, "report", lambda result: 0)
    after = []
    at = datetime.fromisoformat("2026-11-30T11:32+09:00")
    assert market_schedule.run_once(tmp_path, "KR", "dashboard", clock=lambda: at, after=lambda: after.append(1)) == 0
    # 이미 끝난 회차는 다시 돌지 않고 후속 단계도 부르지 않는다.
    market_schedule.run_once(tmp_path, "KR", "dashboard", clock=lambda: at, after=lambda: after.append(1))
    assert after == [1]
    market_schedule.run_once(tmp_path, "KR", "cli", force=True, fresh=True, clock=lambda: at)
    assert calls == [{}, {"fresh": True}]


def test_after_slot_records_counts_only(tmp_path, monkeypatch):
    monkeypatch.setattr(full_update, "accounts", lambda d: (full_update.DONE, "2/2개 계좌 잔고 갱신"))
    monkeypatch.setattr(full_update, "cash", lambda p: (full_update.SKIPPED, "메리츠 조회 키 연결 없음"))
    monkeypatch.setattr(full_update, "alerts", lambda p, d: (_ for _ in ()).throw(ValueError("x")))
    row = full_update.after_slot(tmp_path, tmp_path)
    assert row["accounts"][0] == "완료" and row["alerts"] == ["실패", "ValueError"]
    assert "예약 회차 후속" in full_update.panel(tmp_path)
