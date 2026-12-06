"""'전체 업데이트' 단추: 코드 반영 → 계좌 API → 국내·미국 시세·수집·분석 → 경보·공시를 순서대로 돌린다.

대시보드 서버는 코드 반영만 직접 하고, 나머지는 새 파이썬 프로세스(`full-update --child`)에서 돌린다.
그래야 방금 받은 코드로 수집·분석이 돈다. 코드가 바뀌었으면 끝난 뒤 대시보드를 새 버전으로 다시 띄운다.

기록(`.local/full_update.json`)에는 단계별 상태와 건수만 남긴다. 계좌 별칭·종목·금액은 넣지 않는다.
"""
import contextlib
import io
import re
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from html import escape as e

from agents import intelligence
from . import store

FILE = "full_update.json"
STEPS = (("code", "코드 반영"), ("accounts", "거래소 잔고 API"), ("cash", "증권사 예수금 API"),
         ("KR", "국내 시세·수집·분석"), ("US", "미국 시세·수집·분석"), ("alerts", "경보 점검"), ("filings", "공시 목록"))
NAMES = dict(STEPS)
CHILD_STEPS = tuple(key for key, _ in STEPS if key != "code")
LIMIT = timedelta(minutes=70)
DONE, PARTIAL, SKIPPED, FAILED, RUNNING, WAITING = "완료", "일부 미완료", "건너뜀", "실패", "진행 중", "대기"


def _now():
    return datetime.now(timezone.utc)


def read(package):
    return intelligence.private_json(package, FILE, {}) if package else {}


def running(doc, now=None):
    if doc.get("state") != "running":
        return False
    try:
        began = datetime.fromisoformat(doc["started_utc"])
    except (KeyError, TypeError, ValueError):
        return False
    return (now or _now()) - began < LIMIT


def _set(package, **fields):
    intelligence.update_json(package, FILE, {}, lambda old: {**old, **fields})


def _step(package, key, status, detail=""):
    row = {"status": status, "detail": str(detail)[:120], "at": _now().isoformat()}
    intelligence.update_json(package, FILE, {}, lambda old: {**old, "steps": {**old.get("steps", {}), key: row}})


# ---- 단계 ----------------------------------------------------------------------------------------

def update_code(root, run=subprocess.run):
    """origin/main을 빨리감기로만 받는다. 작업 중 변경이나 앞선 로컬 커밋이 있으면 손대지 않는다."""
    git = ["/usr/bin/git", "-C", str(root)]

    def g(*args, timeout=30):
        return run([*git, *args], capture_output=True, text=True, timeout=timeout)

    try:
        if g("rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != "main":
            return SKIPPED, "main 브랜치가 아니어서 보류", False
        if g("status", "--porcelain", "--untracked-files=no").stdout.strip():
            return SKIPPED, "작업 중인 변경이 있어 보류", False
        before = g("rev-parse", "HEAD").stdout.strip()
        if g("fetch", "--quiet", "origin", "main", timeout=90).returncode:
            return FAILED, "원격 저장소에 연결하지 못함", False
        if g("merge", "--ff-only", "--quiet", "origin/main").returncode:
            return SKIPPED, "이 Mac에 올리지 않은 커밋이 있어 자동 반영 보류", False
        after = g("rev-parse", "HEAD").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return FAILED, "git 실행 실패", False
    if after != before:
        return DONE, f"새 버전 {after[:7]} 반영", True
    return DONE, "이미 최신", False


def accounts(directory, sync=None):
    """등록된 모든 거래소 계좌를 읽기 전용 키로 다시 조회한다. 별칭은 기록하지 않는다."""
    if sync is None:
        from .__main__ import sync
    try:
        with store.database(directory) as con:
            rows = [] if con is None else [(p, a) for p, a, active, _, _ in store.profiles(con) if active and p in store.CRYPTO]
    except (sqlite3.Error, OSError, ValueError):
        return FAILED, "계좌 DB를 열지 못함"
    if not rows:
        return SKIPPED, "등록된 거래소 키 없음 · Mac에서 connect-env로 등록"
    ok = 0
    for provider, alias in rows:
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                sync(directory, provider, alias)
            ok += 1
        except (ValueError, OSError, sqlite3.Error, subprocess.CalledProcessError):
            continue
    status = DONE if ok == len(rows) else FAILED if ok == 0 else PARTIAL
    return status, f"{ok}/{len(rows)}개 계좌 잔고 갱신"


def cash(package):
    from . import exchanges
    try:
        exchanges.sync_meritz_deposit(package)
    except ValueError as exc:
        if "확인하세요" in str(exc):
            return SKIPPED, "메리츠 조회 키 연결 없음"
        return FAILED, type(exc).__name__
    except (OSError, sqlite3.Error) as exc:
        return FAILED, type(exc).__name__
    return DONE, "메리츠 원화 예수금 갱신"


MISSING = re.compile(r"실패|시간 초과|연결|단계 미완료|응답 전송 중단")


def batch_summary(package, market):
    """가장 최근 배치 기록에서 건수만 뽑는다."""
    day = datetime.now(intelligence.KST).date()
    doc = intelligence.private_json(package, f"market_batch_{market}_{day}.json", {})
    if not doc:
        return ""
    result = doc[max(doc)]
    states = []
    for section in ("quotes", "screens", "macro", "analysts", "variables", "rates"):
        value = result.get(section)
        if isinstance(value, dict):
            states.extend(v for v in value.values() if isinstance(v, str))
    fetched = sum(s in ("수집 완료", "확인", "수신", "완료 일봉") for s in states)
    missing = sum(bool(MISSING.search(s)) for s in states)
    keys = sum("키 필요" in s or "토큰 필요" in s or "SEC_USER_AGENT" in s for s in states)
    stages = result.get("analysis", {}).get("stages", {})
    done = sum(r.get("status") in ("complete", "partial", "unavailable") for r in stages.values())
    text = f"원천 수신 {fetched} · 미수신 {missing}"
    if keys:
        text += f" · 키 필요 {keys}"
    if stages:
        text += f" · 분석 {done}/{len(stages)}단계"
    return text


def market(package, key, run_once=None):
    if run_once is None:
        from .market_schedule import run_once
    code = run_once(package, key, "cli", force=True, fresh=True)
    detail = batch_summary(package, key)
    return (DONE if code == 0 else PARTIAL), detail or f"종료 코드 {code}"


def alerts(package, directory, notify=True):
    from . import alerts as _alerts, crash_risk, live_panel, live_valuation, market_review, risk_stage
    book = live_valuation.read(package)
    held = live_panel.portfolio_accounts(directory, package, quote_book=book)
    now = datetime.now(intelligence.KST)
    limits = crash_risk.cash_limits(directory, package, held, book, now=now)
    try:
        watch = market_review.overnight_watch(package, now)
    except Exception:
        watch = None
    try:
        stage = risk_stage.refresh(package, accounts=held, now=now)
    except Exception:
        stage = None
    raised = _alerts.record(package, _alerts.evaluate(limits, watch, stage), now)
    if notify:
        _alerts.notify(raised)
    return DONE, f"새 경보 {len(raised)}건" + (f" · 경보 단계 {stage['stage']}" if stage else "")


def filings(package):
    from . import filing_calendar
    result = filing_calendar.collect(package)
    status = str(result.get("status", ""))
    if "키 필요" in status:
        return SKIPPED, "DART 조회 키 없음 (발급 보류)"
    if status.startswith("수집 실패"):
        return FAILED, status[:60]
    return (DONE if status == "수집 완료" else PARTIAL), f"{result.get('rows', 0)}건"


def _runner(key, package, directory):
    if key == "accounts":
        return lambda: accounts(directory)
    if key == "cash":
        return lambda: cash(package)
    if key in ("KR", "US"):
        return lambda: market(package, key)
    if key == "alerts":
        return lambda: alerts(package, directory)
    if key == "filings":
        return lambda: filings(package)
    if key == "code":
        return lambda: update_code(package.parent)[:2]
    raise ValueError(key)


def run_steps(package, directory, keys, runner=_runner):
    """각 단계를 차례로 돌린다. 한 단계가 실패해도 다음 단계는 돈다."""
    results = {}
    for key in keys:
        _step(package, key, RUNNING)
        try:
            status, detail = runner(key, package, directory)()
        except Exception as exc:
            status, detail = FAILED, type(exc).__name__
        _step(package, key, status, detail)
        results[key] = status
    return results


def after_slot(package, directory=None):
    """예약 회차 뒤에 붙는 계좌 API·경보. 단추 기록과 섞지 않고 따로 남긴다."""
    directory = directory or store.PRIVATE_DIR
    row = {"at": _now().isoformat()}
    for key, job in (("accounts", lambda: accounts(directory)), ("cash", lambda: cash(package)),
                     ("alerts", lambda: alerts(package, directory))):
        try:
            row[key] = list(job())
        except Exception as exc:
            row[key] = [FAILED, type(exc).__name__]
    _set(package, scheduled=row)
    return row


# ---- 단추 ----------------------------------------------------------------------------------------

def restart_dashboard(package, python=None, spawn=subprocess.Popen):
    """대시보드 밖의 분리된 프로세스가 새 버전으로 교체한다. 이 서버는 그 요청을 받고 내려간다."""
    code = ("import time\ntime.sleep(3)\nfrom pathlib import Path\n"
            "from private_accounts import dashboard_launcher\n"
            f"dashboard_launcher.ensure_running(Path({str(package)!r}))\n")
    spawn([python or sys.executable, "-c", code], cwd=package.parent, start_new_session=True,
          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def start(package, *, python=None, run=subprocess.run, code=update_code, restart=restart_dashboard, background=True):
    """단추를 누르면 부른다. 이미 돌고 있으면 False."""
    if running(read(package)):
        return False
    began = _now()
    _set(package, state="running", started_utc=began.isoformat(), finished_utc=None, restarted=False,
         steps={key: {"status": WAITING, "detail": "", "at": began.isoformat()} for key, _ in STEPS})

    def job():
        changed = False
        try:
            _step(package, "code", RUNNING)
            try:
                status, detail, changed = code(package.parent)
            except Exception as exc:
                status, detail = FAILED, type(exc).__name__
            _step(package, "code", status, detail)
            try:
                run([python or sys.executable, "-m", "private_accounts", "full-update", "--child"],
                    cwd=package.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=LIMIT.total_seconds() - 300)
            except (OSError, subprocess.SubprocessError) as exc:
                for key in CHILD_STEPS:
                    if read(package).get("steps", {}).get(key, {}).get("status") in (WAITING, RUNNING):
                        _step(package, key, FAILED, type(exc).__name__)
        finally:
            _set(package, state="finished", finished_utc=_now().isoformat(), restarted=changed)
            if changed:
                restart(package, python)

    if background:
        threading.Thread(target=job, daemon=True, name="full-update").start()
    else:
        job()
    return True


def _when(value):
    try:
        return datetime.fromisoformat(value).astimezone(intelligence.KST).strftime("%m.%d %H:%M")
    except (TypeError, ValueError):
        return "—"


TONE = {DONE: "ok", PARTIAL: "warn", SKIPPED: "mute", FAILED: "bad", RUNNING: "run", WAITING: "mute"}


def panel(package, base=None, csrf=None, *, now=None):
    doc = read(package)
    busy = running(doc, now)
    steps = doc.get("steps", {})
    revision = f'{doc.get("state")}|{doc.get("finished_utc")}|' + "|".join(
        f'{k}:{steps.get(k, {}).get("status")}' for k, _ in STEPS)
    out = [f'<section id="full-update" class="full-update" data-watch data-revision="{e(revision)}">']
    if base and csrf:
        label = "전체 업데이트 진행 중…" if busy else "전체 업데이트"
        out.append(f'<form method="post" action="{e(base)}/desk/manager/full-update" class="fu-form">'
                   f'<input type="hidden" name="csrf" value="{e(csrf)}">'
                   f'<button class="fu-go"{" disabled" if busy else ""}>{label}</button>'
                   '<small>코드 반영 → 거래소·증권사 API → 국내·미국 시세·수집·분석 → 경보·공시. 10분 안팎 걸립니다.</small></form>')
    if steps:
        head = ("진행 중 · 시작 " + _when(doc.get("started_utc"))) if busy else ("마지막 실행 " + _when(doc.get("finished_utc") or doc.get("started_utc")))
        if doc.get("restarted") and not busy:
            head += " · 새 버전으로 화면을 다시 띄웠습니다"
        chips = "".join(
            f'<li class="fu-{TONE.get(steps.get(k, {}).get("status"), "mute")}"><b>{e(name)}</b>'
            f'<span>{e(steps.get(k, {}).get("status", "기록 없음"))}</span>'
            f'<small>{e(steps.get(k, {}).get("detail", ""))}</small></li>' for k, name in STEPS)
        out.append(f'<p class="fu-head">{e(head)}</p><ol class="fu-steps">{chips}</ol>')
    scheduled = doc.get("scheduled")
    if scheduled:
        parts = " · ".join(f'{NAMES[k]} {e(scheduled[k][0])}' for k in ("accounts", "cash", "alerts") if k in scheduled)
        out.append(f'<p class="fu-sched"><small>예약 회차 후속 ({e(_when(scheduled.get("at")))}): {parts}</small></p>')
    out.append("</section>")
    return "".join(out)
