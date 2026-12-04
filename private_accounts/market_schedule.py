"""Coordinate the native dashboard and scheduled CLI using one lock per market."""
import fcntl
import os
import re
import sys
from datetime import datetime, time, timedelta, timezone

from agents import intelligence
from . import local_sources

SLOTS = {"KR": (time(8), time(11, 30), time(16)), "US": (time(6, 30), time(21))}  # 미국장 마감: 여름 05:00, 겨울 06:00 KST
CATCH_UP = timedelta(hours=6)
CLI_GRACE = timedelta(minutes=15)
RETRY_DELAY = timedelta(minutes=15)


def latest_slot(market, now, *, catch_up=CATCH_UP):
    """Only the latest elapsed slot within the catch-up window is eligible."""
    local = now.astimezone(intelligence.KST)
    for day in (local.date(), local.date() - timedelta(days=1)):
        for at in reversed(SLOTS[market]):
            slot = datetime.combine(day, at, intelligence.KST)
            if slot <= local:
                return slot if local - slot <= catch_up else None
    return None


def _has_network_receipt(result):
    return (result["filings"] == "수신" or result["token_spread"] == "확인"
            or any(s == "수집 완료" or s.startswith("일부 실패 · ") for s in result["quotes"].values())
            or "확인" in result["screens"].values()
            or any(s in ("수신", "관측일 지연") for s in result["macro_fetch"].values())
            or any(s in ("수집 완료", "일부 누락") for s in result["variables"].values()))


def _retryable(result):
    states = [result["filings"], result["token_spread"], result.get("history", {}).get("listing_status")]
    for section in ("quotes", "screens", "variables", "analysts", "macro_fetch", "errors"):
        states.extend(result.get(section, {}).values())
    return any(re.search(r"DNS|HTTP (?:408|425|429|500|502|503|504)\b|네트워크 연결 실패|"
                         r"원천 연결 실패|(?:^|[·,] )연결 실패(?:,|$)|시간 초과|응답 전송 중단|TimeoutError|"
                         r"Connection(?:Reset|Aborted|Refused)Error|IncompleteRead|RemoteDisconnected",
                         state) for state in states if isinstance(state, str))


def _eligible(attempts, owner, now, manual):
    if manual or not attempts:
        return True
    last = attempts[-1]
    if last.get("exit_code") == 0 or (last["state"] == "finished" and not last.get("retryable")):
        return False
    # A CLI without network cannot consume the native worker's opportunity.
    same_worker = {"dashboard", "launchd"} if owner in ("dashboard", "launchd") else {owner}
    own = [r for r in attempts if r["owner"] in same_worker]
    if not own:
        return True
    if owner == "cli" or len(own) >= 2:
        return False
    previous = datetime.fromisoformat(own[-1].get("finished_utc") or own[-1]["started_utc"])
    return now - previous >= RETRY_DELAY


OFFLINE = "market_offline.json"
SERIAL_WAIT = timedelta(minutes=30)


class serial:
    """국내·미국 배치를 동시에 돌리지 않는다. 같은 일봉 DB와 분석 잠금을 함께 쓰기 때문이다.

    대시보드의 두 단추를 연달아 누르거나 수동 실행과 예약 회차가 겹치면 뒤의 것이 기다린다.
    """
    def __init__(self, package, *, wait=SERIAL_WAIT, pause=2.0):
        self.path, self.wait, self.pause, self.fd = package / ".local" / "market_batch_all.lock", wait, pause, None

    def __enter__(self):
        import time as clock
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        deadline = clock.monotonic() + self.wait.total_seconds()
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if clock.monotonic() >= deadline:
                    os.close(self.fd)
                    raise TimeoutError("다른 시장 배치가 끝나지 않았습니다.") from None
                clock.sleep(self.pause)

    def __exit__(self, *exc):
        os.close(self.fd)
        return False
MANUAL = "market_manual_run.json"


def network_ready():
    """공개 환율 한 건을 받아 본다. 네트워크가 막힌 프로세스가 예약 회차를 소모하지 않게 한다."""
    from . import dashboard_launcher
    return dashboard_launcher.public_connection()


def run_once(package, market, owner, *, force=False, clock=lambda: datetime.now(timezone.utc), probe=None,
             fresh=False, after=None):
    """Run once, or return the last exit code when this trigger was already handled."""
    from . import market_batch
    stamp = clock()
    # On login or wake, recover the latest elapsed slot per market using current
    # observations. Older intraday prices cannot be acquired retroactively.
    slot = latest_slot(market, stamp, catch_up=timedelta(days=1) if owner in ("launchd", "standalone") else CATCH_UP)
    if owner != "cli" and slot is None:
        return 0
    manual = owner == "cli" and (force or slot is None or stamp - slot > CLI_GRACE)
    if slot and owner == "cli" and stamp - slot > CLI_GRACE:
        slot = None
    local_sources.secure_directory(package / ".local")
    lock = os.open(package / ".local" / f"market_batch_{market}.lock",
                   os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if owner == "cli":
                print(f"{market} 배치 수집이 이미 진행 중입니다.", file=sys.stderr)
            return 2
        if slot:
            filename = f"market_slots_{market}_{slot.date()}.json"
            key = slot.isoformat()
            attempts = intelligence.private_json(package, filename, {}).get(key, [])
            if not _eligible(attempts, owner, stamp, manual):
                status = attempts[-1].get("exit_code", 2)
                if owner == "cli":
                    print(f"{market} {key} 예약 회차 기록 · 종료 {status}")
                return status
        if owner in ("launchd", "standalone") and not (probe or network_ready)():
            # 회차를 기록하지 않고 다음 호출에서 다시 본다. 같은 회차를 대시보드 수집기가 대신 처리할 수 있다.
            intelligence.update_json(package, OFFLINE, {}, lambda old: {**old, owner: {
                "checked_utc": stamp.astimezone(timezone.utc).isoformat(), "pid": os.getpid(), "market": market}})
            return 2
        attempt = {"owner": owner, "started_utc": stamp.astimezone(timezone.utc).isoformat(),
                   "state": "running", "manual": manual}
        if slot:
            intelligence.update_json(package, filename, {}, lambda old: {**old, key: [*attempts, attempt]})
        try:
            with serial(package):
                result = (market_batch.refresh(package, market, fresh=True) if fresh
                          else market_batch.refresh(package, market))
                code = market_batch.report(result)
            attempt.update(batch_started=result["started"], received_public_data=_has_network_receipt(result),
                           retryable=_retryable(result))
        except Exception as exc:
            # The unattended loop keeps going; store only the error class in the receipt.
            code = 2
            attempt.update(error=type(exc).__name__, received_public_data=False,
                           retryable=isinstance(exc, (ConnectionError, TimeoutError)))
            print(f"{market} 배치 실행 오류 · {type(exc).__name__}", file=sys.stderr)
        if slot:
            attempt.update(state="finished", exit_code=code, finished_utc=clock().astimezone(timezone.utc).isoformat())
            intelligence.update_json(package, filename, {}, lambda old: {**old, key: [*attempts, attempt]})
        if after is not None:
            # 회차가 실제로 돈 경우에만 뒤따르는 계좌 API·경보를 부른다. 실패해도 회차 결과는 바꾸지 않는다.
            try:
                after()
            except Exception as exc:
                print(f"{market} 회차 후속 단계 실패 · {type(exc).__name__}", file=sys.stderr)
        return code
    finally:
        os.close(lock)


def start_manual(package, market, *, runner=None):
    """대시보드(다른 기기 포함)에서 누른 즉시 수집. 배경 스레드로 돌리고 시작·종료만 기록한다."""
    import threading
    if market not in SLOTS:
        raise ValueError("시장을 확인하세요.")
    state = intelligence.private_json(package, MANUAL, {}).get(market, {})
    if state.get("state") == "running":
        try:
            began = datetime.fromisoformat(state["started_utc"])
        except (KeyError, TypeError, ValueError):
            began = None
        if began is not None and datetime.now(timezone.utc) - began < timedelta(minutes=30):
            return False

    def mark(**fields):
        intelligence.update_json(package, MANUAL, {}, lambda old: {**old, market: {**old.get(market, {}), **fields}})

    mark(state="running", started_utc=datetime.now(timezone.utc).isoformat(), finished_utc=None, exit_code=None)

    def job():
        try:
            code = (runner or (lambda: run_once(package, market, "cli", force=True, fresh=True)))()
        except Exception as exc:
            code = 2
            mark(error=type(exc).__name__)
        mark(state="finished", finished_utc=datetime.now(timezone.utc).isoformat(), exit_code=code)

    threading.Thread(target=job, daemon=True, name=f"manual-{market}").start()
    return True


def worker(package, stopped):
    """Run in the elected stable collector process while the user's dashboard is open."""
    while not stopped.is_set():
        for market in SLOTS:
            if stopped.is_set():
                return
            try:
                from . import full_update
                run_once(package, market, "dashboard", after=lambda: full_update.after_slot(package))
            except (OSError, ValueError) as exc:
                print(f"{market} 예약 기록 확인 실패 · {type(exc).__name__}", file=sys.stderr)
        stopped.wait(30)
