"""Install and inspect the user's independent macOS public market collection job."""
import argparse
import fcntl
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

from agents import intelligence
from . import dashboard_launcher, local_sources, market_schedule, store

LABEL = "com.whaletracking.market-collection"
FILE = LABEL + ".plist"
RECEIPT = "market_launchd_tick.json"
DETACHED_RECEIPT = "market_standalone_tick.json"
WORKER = "market_standalone_worker.json"


def log_path():
    # launchd가 쓰는 출력. 문서 폴더 접근이 막혀도 남도록 프로젝트 밖(~/Library/Logs)에 둔다.
    return Path.home() / "Library/Logs/whale_tracking/market-collection.log"


def _same_dir(a, b):
    """대소문자만 다른 경로(Github/GitHub)를 같은 폴더로 본다. macOS 기본 디스크는 대소문자를 구분하지 않는다."""
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normpath(a).casefold() == os.path.normpath(b).casefold()


def configuration(package, python):
    times = sorted(t for slots in market_schedule.SLOTS.values() for t in slots)
    return {
        "Label": LABEL,
        "ProgramArguments": [str(python), "-m", "private_accounts.market_launchd", "tick"],
        "WorkingDirectory": str(package.parent),
        "RunAtLoad": True,
        # The minute check uses KST even when the Mac's timezone changes. Calendar
        # triggers also wake/coalesce missed due checks on a normally KST Mac.
        "StartInterval": 60,
        "StartCalendarInterval": [{"Hour": t.hour, "Minute": t.minute} for t in times],
        "ProcessType": "Background",
        "Umask": 0o077,
        "StandardOutPath": str(log_path()),
        "StandardErrorPath": str(log_path()),
    }


def _service(args):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=15)


def inspect(domain, service=_service):
    p = service(["print", f"{domain}/{LABEL}"])
    if p.returncode:
        if "Could not find service" in p.stderr or p.returncode == 113:
            return {}
        raise RuntimeError(f"launchctl print 종료 {p.returncode} · 사용자 launchd 도메인을 확인하세요.")
    fields = {}
    for key in ("path", "working directory", "state", "runs", "pid", "last exit code"):
        match = re.search(r"^\s*" + re.escape(key) + " = (.+)$", p.stdout, re.MULTILINE)
        if match:
            fields[key] = match.group(1).strip()
    return fields


def _confirmed_tick(package, info, since=None):
    if not info:
        return False
    receipt = intelligence.private_json(package, RECEIPT, {})
    if receipt.get("owner") != "launchd" or receipt.get("ppid") != 1 or not receipt.get("pid"):
        return False
    try:
        started = datetime.fromisoformat(receipt["started_utc"])
        now = datetime.now(timezone.utc)
        if started > now:
            return False
        if str(receipt["pid"]) == info.get("pid"):
            return True
        # A launch can die after writing its initial receipt. Only a completed
        # market check can vouch for a process that launchctl no longer lists.
        if info.get("last exit code") not in (None, "0", "2"):
            return False
        finished = datetime.fromisoformat(receipt["finished_utc"])
        codes = receipt.get("market_exit_codes", {})
        return (started <= finished <= now and set(codes) == set(market_schedule.SLOTS)
                and all(code in (0, 2) for code in codes.values())
                and (started >= since if since else finished >= now - timedelta(minutes=3)))
    except (KeyError, TypeError, ValueError):
        return False


def _disabled(domain, service):
    response = service(["print-disabled", domain])
    if response.returncode:
        raise RuntimeError(f"launchctl print-disabled 종료 {response.returncode} · 로그인 허용 상태 확인 실패")
    return bool(re.search(r'^\s*"' + re.escape(LABEL) + r'"\s*=>\s*(?:disabled|true)\b',
                          response.stdout, re.IGNORECASE | re.MULTILINE))


def verify_registration(package, domain, since, *, service=_service, timeout=75):
    deadline = time.monotonic() + timeout
    while True:
        info = inspect(domain, service)
        if _confirmed_tick(package, info, since):
            return
        if not info or time.monotonic() >= deadline:
            raise RuntimeError("launchd에서 프로젝트를 실행한 기록을 확인하지 못했습니다. "
                               "Mac의 백그라운드 실행 허용과 프로젝트 폴더 접근 상태를 확인하세요.")
        time.sleep(1)


def _write_plist(path, config):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise ValueError("설치 위치에 심볼릭 링크가 있습니다.")
    if path.exists():
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise ValueError("기존 LaunchAgent 파일의 소유자와 쓰기 권한을 확인하세요.")
        previous = plistlib.loads(path.read_bytes())
        if previous == config:
            return
        if previous.get("Label") != LABEL or not _same_dir(previous.get("WorkingDirectory"), config["WorkingDirectory"]):
            raise ValueError("같은 이름의 다른 LaunchAgent가 이미 존재합니다.")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            plistlib.dump(config, f)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def install(package, directory, *, python, domain, service=_service):
    config = configuration(package, python)
    path = directory / FILE
    if _disabled(domain, service):
        raise RuntimeError("Mac 사용자 설정에서 시장 수집 LaunchAgent가 비활성화되어 있습니다.")
    existing = inspect(domain, service)
    if existing:
        loaded = Path(existing.get("path", ""))
        ours = loaded in (path, package / ".local" / FILE, Path.home() / "Library/LaunchAgents" / FILE) and loaded.is_file()
        previous = plistlib.loads(loaded.read_bytes()) if ours else {}
        if previous != config:
            if (not ours or previous.get("Label") != LABEL
                    or not _same_dir(previous.get("WorkingDirectory"), config["WorkingDirectory"])):
                raise ValueError("같은 이름의 다른 구성으로 등록되어 있습니다. 실행 중인 작업을 확인하세요.")
            # 이 프로젝트의 예전 구성(경로 대소문자, 로그 위치, 설치 위치 차이)만 내리고 새 구성으로 올린다.
            result = service(["bootout", f"{domain}/{LABEL}"])
            if result.returncode and inspect(domain, service):
                raise RuntimeError(f"launchctl bootout 종료 {result.returncode} · 이전 등록을 내리지 못했습니다.")
            if loaded != path and loaded.parent == package / ".local":
                loaded.unlink(missing_ok=True)
            existing = {}
    log_path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_plist(path, config)
    if not existing:
        result = service(["bootstrap", domain, str(path)])
        if result.returncode:
            # A second installer might have registered the same file first.
            existing = inspect(domain, service)
            if existing.get("path") != str(path):
                reason = result.stderr.strip().splitlines()
                raise RuntimeError(f"launchctl bootstrap 종료 {result.returncode} · "
                                   + (reason[0] if reason else "서비스 등록 실패"))
    active = inspect(domain, service)
    if not active:
        raise RuntimeError("LaunchAgent 등록을 확인할 수 없습니다.")
    return active


def tick(package, owner):
    started = datetime.now(timezone.utc).isoformat()
    name = RECEIPT if owner == "launchd" else DETACHED_RECEIPT
    receipt = {"owner": owner, "pid": os.getpid(), "ppid": os.getppid(), "started_utc": started,
               "build": dashboard_launcher.build_id(package), "market_exit_codes": {}}
    intelligence.update_json(package, name, {}, lambda _: receipt)
    for market in market_schedule.SLOTS:
        try:
            code = market_schedule.run_once(package, market, owner)
        except (OSError, ValueError) as exc:
            code = 2
            receipt.setdefault("errors", {})[market] = type(exc).__name__
        receipt["market_exit_codes"][market] = code
    receipt["finished_utc"] = datetime.now(timezone.utc).isoformat()
    intelligence.update_json(package, name, {}, lambda _: receipt)
    return max(receipt["market_exit_codes"].values(), default=0)


def worker_lock(package):
    folder = package / ".local"
    local_sources.secure_directory(folder)
    fd = os.open(folder / "market_standalone_worker.lock", os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def worker_running(package):
    fd = worker_lock(package)
    if fd is None:
        return True
    os.close(fd)
    return False


def supervise(package, domain):
    lock = worker_lock(package)
    if lock is None:
        return 0
    state = {"pid": os.getpid(), "started_utc": datetime.now(timezone.utc).isoformat()}
    def heartbeat(phase):
        state.update(phase=phase, ppid=os.getppid(), heartbeat_utc=datetime.now(timezone.utc).isoformat())
        intelligence.update_json(package, WORKER, {}, lambda _: state)
    try:
        while True:
            try:
                registered = inspect(domain)
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                state["registration_check"] = type(exc).__name__
                registered = {}
            if _confirmed_tick(package, registered):
                heartbeat("로그인 수집기 감시")
                time.sleep(60)
                continue
            heartbeat("회차 점검")
            # Each tick imports the current checkout, independently of the dashboard and AI session.
            result = subprocess.run([sys.executable, "-m", "private_accounts.market_launchd", "standalone-tick"],
                                    cwd=package.parent, check=False)
            state["last_exit"] = result.returncode
            heartbeat("다음 회차 대기")
            time.sleep(60)
    finally:
        os.close(lock)


def start(package, domain):
    if worker_running(package):
        return
    process = subprocess.Popen([sys.executable, "-m", "private_accounts.market_launchd", "supervise"],
                               start_new_session=True, cwd=package.parent, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if worker_running(package) and intelligence.private_json(package, WORKER, {}).get("pid") == process.pid:
            return
        if process.poll() is not None:
            if worker_running(package):
                return
            break
        time.sleep(0.1)
    raise RuntimeError("독립 수집 프로세스의 잠금과 시작 기록을 확인하지 못했습니다.")


def status(package, domain, *, service=_service):
    info = inspect(domain, service)
    installed = Path.home() / "Library/LaunchAgents" / FILE
    persisted = plistlib.loads(installed.read_bytes()) if installed.is_file() and not installed.is_symlink() else {}
    program = persisted.get("ProgramArguments") or []
    login = bool(program) and persisted == configuration(package, program[0]) and os.access(program[0], os.X_OK)
    if login:
        login = not _disabled(domain, service)
    confirmed = _confirmed_tick(package, info)
    print(f"launchd 등록 {'확인' if info else '없음'} · 다음 로그인 자동 시작 {'설정됨' if login else '미설정'}"
          f" · launchd 실제 호출 {'확인' if confirmed else '미확인'}")
    if info:
        print(f"서비스 {info.get('state', '미확인')} · 실행 횟수 {info.get('runs', '0')}"
              f" · 최근 종료 {info.get('last exit code', '미확인')}")
        if not confirmed and info.get("last exit code") not in (None, "0", "2"):
            if info.get("state") == "running":
                print("직전 로그인 수집기 실행 실패 · 현재 실행의 시장 점검 기록 대기")
            else:
                print("최근 로그인 수집기 실행 실패 · 해당 실행의 시장 점검 완료 기록 없음")
            print(f"원인은 {log_path()} 의 마지막 줄에 남습니다. 'Operation not permitted'이면 macOS가 백그라운드 실행의 "
                  "문서 폴더 접근을 막은 것입니다. 이때는 대시보드를 켜 두면 대시보드 수집기가 같은 회차를 처리합니다.")
    offline = intelligence.private_json(package, market_schedule.OFFLINE, {})
    for owner, row in offline.items():
        print(f"{owner} 수집기 네트워크 없음 확인 {row.get('checked_utc')} · PID {row.get('pid')} · 회차 기록 없이 대기")
    active = worker_running(package)
    if active:
        w = intelligence.private_json(package, WORKER, {})
        print(f"독립 수집 프로세스 PID {w.get('pid')} · 부모 PID {w.get('ppid')} · {w.get('phase')}"
              f" · 갱신 {w.get('heartbeat_utc')}")
    for name in (RECEIPT, DETACHED_RECEIPT):
        receipt = intelligence.private_json(package, name, {})
        if receipt:
            print(f"{receipt['owner']} 최근 회차 점검 {receipt['started_utc']} · 종료 {receipt.get('finished_utc', '진행 중')}"
                  f" · PID {receipt['pid']} · 부모 PID {receipt['ppid']} · 빌드 {receipt['build'][:12]}")
            for market, code in receipt["market_exit_codes"].items():
                print(f"{market} 회차 상태 코드 {code}")
    return 0 if confirmed or active else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "install-session", "status", "tick", "start", "supervise", "standalone-tick"))
    action = parser.parse_args().action
    if sys.platform != "darwin":
        parser.error("macOS에서 실행하세요.")
    package = store.ROOT / "private_accounts"
    domain = f"gui/{os.getuid()}"
    if action == "tick":
        if os.getppid() != 1:
            parser.error("tick은 등록된 launchd 서비스에서 실행합니다.")
        return tick(package, "launchd")
    if action == "standalone-tick":
        return tick(package, "standalone")
    if action == "supervise":
        return supervise(package, domain)
    if action == "start":
        start(package, domain)
    if action.startswith("install"):
        if action == "install-session":
            directory = package / ".local"
            local_sources.secure_directory(directory)
        else:
            directory = Path.home() / "Library/LaunchAgents"
        since = datetime.now(timezone.utc)
        install(package, directory, python=sys.executable, domain=domain)
        # Monitor the registered job and run the scheduled slots if it fails.
        start(package, domain)
        verify_registration(package, domain, since)
    return status(package, domain)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        raise SystemExit(main())
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired, plistlib.InvalidFileException) as exc:
        print(f"시장 수집 LaunchAgent · {exc}", file=sys.stderr)
        raise SystemExit(1)
