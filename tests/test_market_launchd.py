from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import plistlib
from subprocess import CompletedProcess

import pytest

from agents import intelligence
from private_accounts import market_launchd as job, market_schedule


class Service:
    def __init__(self):
        self.loaded = None
        self.bootstraps = 0
        self.disabled = False

    def __call__(self, args):
        if args[0] == "print-disabled":
            value = f'    "{job.LABEL}" => disabled\n' if self.disabled else ""
            return CompletedProcess(args, 0, value, "")
        if args[0] == "bootstrap":
            self.bootstraps += 1
            self.loaded = Path(args[-1])
            return CompletedProcess(args, 0, "", "")
        assert args[0] == "print"
        if self.loaded:
            return CompletedProcess(args, 0, f"  path = {self.loaded}\n  state = not running\n  runs = 1\n", "")
        return CompletedProcess(args, 113, "", "Could not find service")


def test_canonical_plist_with_spaces_and_idempotent_registration(tmp_path):
    package = tmp_path / "repo with spaces" / "private_accounts"
    package.mkdir(parents=True)
    directory = tmp_path / "Library/LaunchAgents"
    service = Service()
    args = dict(python="/usr/bin/python3", domain="gui/501", service=service)
    for _ in range(2):
        assert job.install(package, directory, **args)["runs"] == "1"
    path = directory / job.FILE
    doc = plistlib.loads(path.read_bytes())
    assert service.bootstraps == 1 and path.stat().st_mode & 0o777 == 0o600
    assert doc["ProgramArguments"] == ["/usr/bin/python3", "-m", "private_accounts.market_launchd", "tick"]
    assert doc["WorkingDirectory"] == str(package.parent)
    assert doc["RunAtLoad"] and doc["StartInterval"] == 60
    assert [(i["Hour"], i["Minute"]) for i in doc["StartCalendarInterval"]] == [(5, 0), (8, 0), (11, 30), (16, 0), (21, 0)]


def test_different_existing_job_is_never_replaced(tmp_path):
    service = Service()
    service.loaded = tmp_path / "another.plist"
    service.loaded.write_bytes(plistlib.dumps({"Label": job.LABEL, "WorkingDirectory": "/other"}))
    with pytest.raises(ValueError, match="다른 구성"):
        job.install(tmp_path, tmp_path / "install", python="/usr/bin/python3", domain="gui/501", service=service)
    assert service.bootstraps == 0


def test_login_disabled_override_aborts_before_install(tmp_path):
    service = Service()
    service.disabled = True
    with pytest.raises(RuntimeError, match="비활성화"):
        job.install(tmp_path, tmp_path / "install", python="/usr/bin/python3", domain="gui/501", service=service)
    assert service.bootstraps == 0
    assert not (tmp_path / "install" / job.FILE).exists()


def test_registration_requires_actual_current_launchd_tick(tmp_path):
    service = Service()
    service.loaded = tmp_path / job.FILE
    installed = datetime.now(timezone.utc)
    yesterday = installed - timedelta(days=1)
    receipt = {"owner": "launchd", "pid": 512, "ppid": 1, "started_utc": yesterday.isoformat()}
    intelligence.update_json(tmp_path, job.RECEIPT, {}, lambda _: receipt)
    with pytest.raises(RuntimeError, match="실행한 기록"):
        job.verify_registration(tmp_path, "gui/501", installed, service=service, timeout=0)
    assert job._confirmed_tick(tmp_path, {"pid": "512"}, installed)
    receipt.update(started_utc=installed.isoformat(), ppid=123)
    intelligence.update_json(tmp_path, job.RECEIPT, {}, lambda _: receipt)
    assert not job._confirmed_tick(tmp_path, {"pid": "512"}, installed)
    receipt.update(ppid=1)
    intelligence.update_json(tmp_path, job.RECEIPT, {}, lambda _: receipt)
    with pytest.raises(RuntimeError, match="실행한 기록"):
        job.verify_registration(tmp_path, "gui/501", installed, service=service, timeout=0)
    receipt.update(finished_utc=datetime.now(timezone.utc).isoformat(), market_exit_codes={"KR": 0, "US": 2})
    intelligence.update_json(tmp_path, job.RECEIPT, {}, lambda _: receipt)
    job.verify_registration(tmp_path, "gui/501", installed, service=service, timeout=0)
    assert not job._confirmed_tick(tmp_path, {"runs": "2", "last exit code": "1"})


def test_standby_takes_over_after_registered_service_fails(tmp_path, monkeypatch):
    stamp = datetime.now(timezone.utc).isoformat()
    receipt = {"owner": "launchd", "pid": 512, "ppid": 1, "started_utc": stamp,
               "finished_utc": stamp, "market_exit_codes": {"KR": 0, "US": 0}}
    intelligence.update_json(tmp_path, job.RECEIPT, {}, lambda _: receipt)
    services = iter([{"last exit code": "0"}, {"last exit code": "1"}])
    calls = []
    phases = []
    monkeypatch.setattr(job, "inspect", lambda _: next(services))
    def collect(args, **kwargs):
        calls.append(args[-1])
        return CompletedProcess(args, 2)
    def wait(_seconds):
        phases.append(intelligence.private_json(tmp_path, job.WORKER, {})["phase"])
        if len(phases) == 2:
            raise KeyboardInterrupt
    monkeypatch.setattr(job.subprocess, "run", collect)
    monkeypatch.setattr(job.time, "sleep", wait)
    with pytest.raises(KeyboardInterrupt):
        job.supervise(tmp_path, "gui/501")
    assert phases == ["로그인 수집기 감시", "다음 회차 대기"]
    assert calls == ["standalone-tick"]
    assert not job.worker_running(tmp_path)


def test_registered_job_without_receipt_or_worker_reports_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    service = Service()
    service.loaded = tmp_path / job.FILE
    assert job.status(tmp_path, "gui/501", service=service) == 1


def test_launchd_tick_records_failure_and_runs_other_market(tmp_path, monkeypatch):
    calls = []
    def collect(package, market, owner):
        calls.append((package, market, owner))
        if market == "KR":
            raise OSError("private detail")
        return 0
    monkeypatch.setattr(market_schedule, "run_once", collect)
    assert job.tick(tmp_path, "launchd") == 2
    receipt = intelligence.private_json(tmp_path, job.RECEIPT, {})
    assert [(m, owner) for _, m, owner in calls] == [("KR", "launchd"), ("US", "launchd")]
    assert receipt["market_exit_codes"] == {"KR": 2, "US": 0}
    assert receipt["errors"] == {"KR": "OSError"}
    assert receipt["finished_utc"] >= receipt["started_utc"]
    assert receipt["owner"] == "launchd" and receipt["pid"] == os.getpid()


def test_login_backfill_uses_latest_late_slot_and_shares_primary_retry_quota(tmp_path, monkeypatch):
    from private_accounts import market_batch
    times = []
    def collect(package, market):
        times.append(market)
        return {"started": "tick", "quotes": {"s": "HTTP 503"}, "screens": {}, "variables": {},
                "filings": "미수신", "token_spread": "미수신", "macro_fetch": {}}
    monkeypatch.setattr(market_batch, "refresh", collect)
    monkeypatch.setattr(market_batch, "report", lambda result: 2)
    at = datetime.fromisoformat("2026-11-30T18:00:00+09:00")
    assert market_schedule.run_once(tmp_path, "US", "dashboard", clock=lambda: at) == 0
    assert market_schedule.run_once(tmp_path, "US", "launchd", clock=lambda: at) == 2
    receipt = intelligence.private_json(tmp_path, "market_slots_US_2026-11-30.json", {})
    assert list(receipt) == ["2026-11-30T05:00:00+09:00"]
    assert len(times) == 1
    at = datetime.fromisoformat("2026-11-30T21:02:00+09:00")
    assert market_schedule.run_once(tmp_path, "US", "dashboard", clock=lambda: at) == 2
    assert market_schedule.run_once(tmp_path, "US", "launchd", clock=lambda: at) == 2
    assert len(times) == 2
    assert market_schedule.run_once(tmp_path, "US", "launchd", clock=lambda: at + timedelta(minutes=16)) == 2
    assert len(times) == 3


def test_single_worker_lock_and_distinct_runtime_receipt(tmp_path, monkeypatch):
    fd = job.worker_lock(tmp_path)
    try:
        assert fd is not None and job.worker_running(tmp_path)
        assert job.worker_lock(tmp_path) is None
    finally:
        os.close(fd)
    assert not job.worker_running(tmp_path)
    monkeypatch.setattr(market_schedule, "run_once", lambda package, market, owner: 0)
    assert job.tick(tmp_path, "standalone") == 0
    assert intelligence.private_json(tmp_path, job.DETACHED_RECEIPT, {})["owner"] == "standalone"
    assert not (tmp_path / ".local" / job.RECEIPT).exists()
