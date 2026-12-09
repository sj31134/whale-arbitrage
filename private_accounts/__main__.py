import argparse
import errno
import csv
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from agents import intelligence, public_variables
from agents.portfolio import DOMAINS, portfolio_review
from . import evidence_pipeline as evidence, strategy_registry, work
from . import crash_risk, market_review, price_history, tournament

from . import contrarian, daily_review, dashboard_launcher, discovery, exchanges, live_valuation, local_sources, reports, research_archive, research_book, store, view


def alias(text):
    if not re.fullmatch("[a-zA-Z0-9_-]{1,32}", text):
        raise argparse.ArgumentTypeError("별칭은 영문, 숫자, _, - 1~32자로 입력하세요.")
    return text


def run_public_jobs(package, jobs):
    for name, collect in jobs:
        try:
            collect(package)
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(f"{name} 갱신 보류 ({type(exc).__name__})", file=sys.stderr)


def args_for(argv):
    parser = argparse.ArgumentParser(description="개인 계좌 조회·관리 (로컬 전용)")
    commands = parser.add_subparsers(dest="cmd", required=True)
    work.arguments(commands)
    strategy_registry.arguments(commands)
    commands.add_parser("build", help="macOS 키체인 수집기 빌드")
    commands.add_parser("setup-local", help="엑셀과 키 설정을 오프라인에서 연결")
    commands.add_parser("status", help="기관별 엑셀 계좌 및 API 등록 기록")
    commands.add_parser("evidence-collect", help="공개 DART 공시 후보 수집")
    remote = commands.add_parser("remote-access", help="다른 기기 접속 설정 확인, 주소를 QR·클립보드로 옮기기")
    remote.add_argument("--qr", action="store_true", help="다른 기기의 카메라로 읽을 주소 QR을 이 터미널에 그린다")
    remote.add_argument("--copy", action="store_true", help="다른 기기용 주소를 이 Mac의 클립보드에 복사한다 (화면에는 찍지 않음)")
    ideas_cmd = commands.add_parser("holding-ideas", help="보유 종목의 과거 분포 손익비 상위를 가설로 등록 (출력은 건수만)")
    ideas_cmd.add_argument("--register", action="store_true", help="상위 3건을 보고서와 가설로 기록한다. 없으면 건수만 센다")
    sched_cmd = commands.add_parser("schedule", help="공식 일정표에서 확인한 공개 일정 보기·추가")
    sched_cmd.add_argument("--add", action="store_true", help="표준 입력의 JSON 목록(day, title, kind, url)을 더한다")
    rate_cmd = commands.add_parser("rates", help="미 국채 금리와 VIX의 공식 원천 수집 상태와 최근 값")
    rate_cmd.add_argument("--refresh", action="store_true", help="미 재무부·FRED·Cboe에서 다시 받는다")
    commands.add_parser("risk-stage", help="시장 신호와 포트폴리오 낙폭으로 경보 단계 계산 (출력은 단계·신호·건수만)")
    commands.add_parser("signal-tournament", help="공개 지수로 고정 타이밍 규칙을 표본 외 비교해 우승 규칙만 저장")
    alert_cmd = commands.add_parser("alerts", help="현금 하한·편중 상한·미국 반도체 급락 경보를 점검해 기록")
    alert_cmd.add_argument("--notify", action="store_true", help="새로 생긴 경보를 Mac 알림으로 표시")
    filings = commands.add_parser("filings", help="시장 전체 정기공시 목록과 제출기한 (보유 대조는 로컬에서만)")
    filings.add_argument("--refresh", action="store_true", help="DART에서 최근 13일 목록을 다시 받는다")
    commands.add_parser("evidence-import", help="원문 대조를 마친 공개 관측 JSON 가져오기")
    commands.add_parser("event-control", help="업종·규모 비교군 사전 고정")
    commands.add_parser("event-study", help="공개 주주제안 코호트 비용 후 비교 갱신")
    screen = commands.add_parser("market-scan", help="공개 종목·섹터 표본과 거래소별 호가를 점검")
    screen.add_argument("--kr-day", required=True)
    screen.add_argument("--us-day", required=True)
    commands.add_parser("market-crosscheck", help="공개 이상 움직임과 보유분의 로컬 대조 저장")
    bracket = commands.add_parser("tournament", help="최신 연구 자료로 세 리그 결과를 로컬에 저장")
    radar = commands.add_parser("crash_risk", help="시장 충격과 포트폴리오 한도 점검을 로컬에 저장")
    disc = commands.add_parser("discover", help="6대 변수 기반 공개 시장 대장주 발굴·갱신")
    disc.add_argument("--refresh", action="store_true", help="공개 수급·차트·SNS·지정학 원천을 새로 분석해 저장")
    disc.add_argument("--market", choices=("all", "KR", "US"), default="all")
    cont = commands.add_parser("contrarian", help="역발상 시장 시선 괴리 스캔 및 1종목 비대칭 후보 조회")
    cont.add_argument("--refresh", action="store_true", help="공개 해자·52주 낙폭·비대칭 괴리 레이더를 새로 스캔해 저장")
    cont.add_argument("--market", choices=("all", "KR", "US"), default="all")
    for command in (disc, cont, bracket, radar):
        command.add_argument("--kr-day", help="거래소에서 확인한 한국 완료 거래일")
        command.add_argument("--us-day", help="거래소에서 확인한 미국 완료 거래일")
    history = commands.add_parser("price-history", help="공개 일봉 및 로컬 계좌 시점평가를 저장")
    history.add_argument("--retry-failed", action="store_true", help="최근 실패·부분 수집한 공개 일봉만 재시도")
    history.add_argument("--limit", type=int, default=24, help="실행당 최대 일봉 작업 수 (기본 24)")
    daily = commands.add_parser("daily-review", help="오늘의 손실 기여·수급 검토를 Mac에 저장")
    daily.add_argument("--public-flows", action="store_true", help="표준 입력의 공개 수급 JSON을 함께 기록")
    daily.add_argument("--refresh", action="store_true", help="주식 담당과 공통 시장의 공개 원천을 먼저 갱신")
    research = commands.add_parser("portfolio-review", help="담당 분야의 로컬 보유 종목과 검토 역할 조회")
    research.add_argument("agent", choices=DOMAINS)
    research.add_argument("--signals", action="store_true", help="담당 종목의 직접 근거와 분야별 공통 관측 포함")
    report = commands.add_parser("publish-report", help="표준 입력의 완료된 분석 결과를 로컬 화면에 게시")
    report.add_argument("desk", choices=reports.ROOMS)
    commands.add_parser("research-init", help="가설 연구 DB 준비")
    commands.add_parser("research-register", help="표준입력의 연구 가정 JSON을 등록하고 ID만 표시")
    observation = commands.add_parser("research-observe", help="가설의 시작 또는 종료 관측 JSON을 표준입력으로 기록")
    observation.add_argument("stage", choices=("start", "finish"))
    observation.add_argument("idea_id")
    observation.add_argument("--krx-session", metavar="YYYY-MM-DD",
                             help="공개 원천에서 같은 시각에 관측한 KRX 거래가격으로 추적 시작")
    commands.add_parser("research-snapshot", help="가설 DB와 보고서의 검증된 로컬 스냅샷 생성")
    recovery = commands.add_parser("research-recover", help="별도 폴더에 연구 스냅샷 복구 후 연결 검증")
    recovery.add_argument("snapshot_id")
    note = commands.add_parser("market-note", help="명시적으로 입력한 공개 수급만 로컬 Markdown으로 저장")
    note.add_argument("day", help="일일 검토의 KST 날짜 YYYY-MM-DD")
    dash = commands.add_parser("dashboard", help="로컬 투자관리 화면 실행")
    dash.add_argument("--open", action="store_true", help="이 Mac의 기본 브라우저로 열기")
    dash.add_argument("--refresh-minutes", type=int, default=30, help="화면 실행 중 공개 자료 갱신 간격(분), 0은 수동")
    dash.add_argument("--port", type=int, help="별도 임시 세션의 포트 번호. 0은 빈 포트, 생략하면 고정 대시보드")
    refresh = commands.add_parser("research-refresh", help="분야별 공개·로컬 연구 원천 갱신")
    refresh.add_argument("--category", choices=[c["id"] for c in intelligence.catalog()])
    refresh.add_argument("--offline", action="store_true", help="저장소 안의 연구 원천만 갱신")
    capture = commands.add_parser("research-import", help="공식 화면에서 확인한 공개 관측 목록을 표준 입력으로 반영")
    capture.add_argument("source", choices=(*intelligence.feeds.CAPTURES, *public_variables.URLS, "market-cases", "market-structure", "stock-bars", "stock-opens"))
    capture.add_argument("--checked-at", required=True, type=store.timestamp)
    commands.add_parser("cash-api", help="메리츠 계좌의 당일 원화 예수금을 조회해 로컬 원장에 반영")
    full = commands.add_parser("full-update", help="코드 반영·거래소/증권사 API·국내/미국 수집·분석·경보·공시를 한 번에 (대시보드의 전체 업데이트 단추와 같음)")
    full.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    commands.add_parser("sync-all", help="등록된 모든 거래소·별칭 동기화")
    for name, providers in (("connect", store.CRYPTO), ("connect-env", store.CRYPTO), ("sync", store.CRYPTO), ("disconnect", store.CRYPTO),
                            ("import-csv", store.BROKERS), ("agent-view", tuple(store.PROVIDERS))):
        p = commands.add_parser(name)
        p.add_argument("provider", choices=providers)
        p.add_argument("--account", type=alias, default=None if name == "connect-env" else "main", help="계좌번호 대신 사용할 별칭")
        if name == "agent-view":
            p.add_argument("--source", choices=("latest", "workbook", "snapshot"), default="latest")
        if name == "import-csv":
            p.add_argument("file", type=Path)
            p.add_argument("--as-of", required=True, type=store.timestamp, help="잔고 원본 기준시각, 시간대 포함")
    return parser.parse_args(argv)


def sync(directory, provider, account):
    when = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    rows = exchanges.sync_rows(provider, account)
    with store.database(directory, True) as con:
        store.save(con, provider, account, when, rows)
    print(f"{store.PROVIDERS[provider]} {account} 잔고 저장 완료 · {when}")


def run(argv, directory, source_root=None):
    args = args_for(argv)
    package = source_root / "private_accounts" if source_root else None
    completed_days = None
    if args.cmd in ("discover", "contrarian", "tournament", "crash_risk") and (args.kr_day or args.us_day):
        if not (args.kr_day and args.us_day):
            raise ValueError("한국과 미국의 완료 거래일을 함께 지정하세요.")
        if args.cmd in ("discover", "contrarian") and not args.refresh:
            raise ValueError("완료 거래일을 지정할 때는 --refresh가 필요합니다.")
        completed_days = {"KR": args.kr_day, "US": args.us_day}
        now = datetime.now(timezone.utc)
        for market, day in completed_days.items():
            discovery.price_window(market, now, day)
    if args.cmd == "evidence-collect":
        print(evidence.collect(package))
    elif args.cmd == "remote-access":
        from . import dashboard_launcher as _launcher, qr_code as _qr, view as _view
        gate, why = _view.remote_settings(package)
        print("다른 기기 접속", why)
        try:
            port = _launcher.preferred_port(package)
            print(f"대시보드 포트 {port} · Tailscale 연결 명령: tailscale serve --bg {port}")
        except Exception:
            print("대시보드 포트를 확인하지 못했습니다. Mac 북마크 주소의 127.0.0.1 뒤 숫자를 쓰세요.")
        print("설정 파일을 고치면 바로 반영됩니다. 코드를 새로 받은 뒤에는 dashboard --open 으로 한 번 다시 실행하세요.")
        refused = _view.remote_refusals(package)[-5:]
        if refused:
            print("최근 거부 기록 (UTC, 주소와 토큰은 적지 않음):")
            for row in refused:
                seen = f" · 들어온 로그인 {row['login']}" if isinstance(row.get("login"), str) else ""
                print(f"  {row.get('at', '시각 없음')} · {row['reason']}{seen}")
        if args.qr or args.copy:
            if gate is None:
                raise ValueError("다른 기기 접속이 꺼져 있어 주소를 만들 수 없습니다. 위 설정 상태를 먼저 고치세요.")
            # 주소에는 토큰이 들어 있다. 글자로는 찍지 않는다.
            address = _launcher.remote_entry(_launcher.identity(package), gate["host"])
            if args.qr:
                if not sys.stdout.isatty():
                    raise ValueError("QR은 터미널에서 직접 실행할 때만 그립니다. 파일이나 다른 프로그램으로 넘기는 출력에는 그리지 않습니다.")
                print(_qr.terminal(_qr.matrix(address)))
                print("다른 기기의 카메라로 읽어 연 뒤 북마크해 두세요. 읽은 다음에는 터미널 화면을 지웁니다 (clear 또는 ⌘K).")
            if args.copy:
                try:
                    subprocess.run(["/usr/bin/pbcopy"], input=address.encode(), check=True, capture_output=True)
                except (OSError, subprocess.CalledProcessError):
                    raise ValueError("이 Mac의 클립보드에 복사하지 못했습니다.") from None
                print("다른 기기용 주소를 클립보드에 복사했습니다. 같은 Apple 계정의 기기에서 바로 붙여 넣거나 직접 옮기세요.")
    elif args.cmd == "holding-ideas":
        from . import holding_asymmetry as _ideas
        if args.register:
            done = _ideas.register(directory, package)
        else:
            rows, total, _ = _ideas.holdings(directory, package)
            done = dict(positions=total, with_history=len(rows), scored=len(_ideas.rank(rows, datetime.now(_ideas.intel.KST).date())))
        # 종목 이름은 찍지 않는다. 결과는 대시보드의 주식 분석실과 가설 연구장에서 본다.
        print(" · ".join(f"{label} {done[key]}" for key, label in (
            ("positions", "보유 종목"), ("with_history", "일봉 이력 있음"), ("scored", "계산 가능"),
            ("registered", "가설 등록"), ("already", "이미 등록됨"), ("skipped", "원천 주소 없어 제외")) if key in done))
        if done.get("report"):
            print(f"보고서 {done['report']} · 주식 분석실과 가설 연구장에서 종목과 수치를 확인하세요.")
    elif args.cmd == "schedule":
        from . import public_schedule as _schedule
        if args.add:
            raw = sys.stdin.read(50001)
            if len(raw) > 50000:
                raise ValueError("일정 목록이 너무 큽니다.")
            print(f"공개 일정 {_schedule.add(package, json.loads(raw))}건 저장")
        for row in _schedule.upcoming(package):
            print(f'{row["day"]} · {row["kind"]} · {row["title"]}')
    elif args.cmd == "rates":
        from . import rates as _rates
        if args.refresh:
            for name, state in _rates.refresh(package).items():
                print(f"{name} {state}")
        info = _rates.summary(_rates.read(package))
        if info["day"]:
            print(f'{info["day"]} · 2년 {info["y2"]:.2f}% · 10년 {info["y10"]:.2f}% · 기울기 {info["slope"]:+.2f}%p'
                  f' · 출처 {info["origin"]} · {info["cross"]}')
        print(f'VIX {info["vix_day"]} {info["vix"]:.2f}' if info["vix"] is not None else "VIX 자료 없음")
    elif args.cmd == "risk-stage":
        from agents import intelligence as _intel
        from . import live_panel as _live, live_valuation as _quotes, risk_stage as _stage
        book = _quotes.read(package)
        accounts = _live.portfolio_accounts(directory, package, quote_book=book)
        doc = _stage.refresh(package, accounts=accounts, quote_book=book, now=datetime.now(_intel.KST))
        print(json.dumps(_stage.public(doc), ensure_ascii=False, indent=2))
    elif args.cmd == "signal-tournament":
        # 공개 지수만 받는다. 출력은 규칙별 통과 시장과 우승 요약뿐이다.
        from . import signal_tournament as _signal
        doc = _signal.run(package)
        title, note = _signal.summary(doc)
        print(json.dumps(dict(checked=doc["checked"], days=doc["days"], champion=title, note=note,
                              board=[{k: row[k] for k in ("key", "label", "passed", "tested")} for row in doc["board"]]),
                         ensure_ascii=False, indent=2))
    elif args.cmd == "alerts":
        # 함수 안에서 모듈 수준 이름을 가리지 않도록 별칭으로 가져온다.
        from agents import intelligence as _intel
        from . import alerts as _alerts, crash_risk as _risk, live_panel as _live, live_valuation as _quotes
        from . import market_review as _review
        book = _quotes.read(package)
        accounts = _live.portfolio_accounts(directory, package, quote_book=book)
        now = datetime.now(_intel.KST)
        limits = _risk.cash_limits(directory, package, accounts, book, now=now)
        try:
            watch = _review.overnight_watch(package, now)
        except Exception:
            watch = None
        from . import risk_stage as _stage
        try:
            stage = _stage.refresh(package, accounts=accounts, quote_book=book, now=now)
        except Exception:
            stage = None
        raised = _alerts.record(package, _alerts.evaluate(limits, watch, stage), now)
        shown = _alerts.notify(raised) if args.notify else 0
        print(f"경보 점검 완료 · 새 경보 {len(raised)}건 · Mac 알림 {shown}건")
    elif args.cmd == "filings":
        from . import filing_calendar
        if args.refresh:
            result = filing_calendar.collect(package)
            print(f"정기공시 목록 {result['status']} · {result['rows']}건 · {result['pages']}쪽")
        saved = filing_calendar.read(package)
        print(f"저장된 목록 {len(saved.get('rows', []))}건 · 조회 {saved.get('checked', '기록 없음')}")
        for row in filing_calendar.upcoming_deadlines(datetime.now().date()):
            print(f"{row['due']} {row['name']} 제출기한 · {row['left']}일 남음")
    elif args.cmd == "evidence-import":
        raw = sys.stdin.read(1000001)
        if len(raw) > 1000000:
            raise ValueError("공개 근거 입력 크기를 확인하세요.")
        print(evidence.ingest(package,json.loads(raw)))
    elif args.cmd == "event-control":
        evidence.set_control(package,json.loads(sys.stdin.read(4096)))
        print("비교군 저장")
    elif args.cmd == "event-study":
        print("관측 대상", evidence.study(package))
    elif args.cmd == "work":
        result = work.execute(args, source_root or store.ROOT, directory)
        print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=2))
    elif args.cmd == "strategies":
        print(json.dumps(strategy_registry.command(package,args,sys.stdin),ensure_ascii=False,indent=2))
    elif args.cmd == "setup-local":
        local_sources.prepare(source_root or store.ROOT)
        print("엑셀 검증 및 로컬 키 설정 완료. 외부 인증은 실행하지 않았습니다.")
    elif args.cmd == "research-init":
        with research_book.database(package, True):
            pass
        print("가설 연구 DB 준비 완료")
    elif args.cmd == "research-observe" and args.krx_session:
        if args.stage != "start":
            raise ValueError("거래일 대조는 시작 관측에서 사용하세요.")
        from . import research_quotes
        print(research_quotes.start(package, args.idea_id, args.krx_session))
    elif args.cmd in ("research-register", "research-observe"):
        raw = sys.stdin.read(20001)
        if len(raw) > 20000:
            raise ValueError("연구 입력 크기를 확인하세요.")
        doc = json.loads(raw)
        if not isinstance(doc, dict) or not all(isinstance(v, str) for v in doc.values()):
            raise ValueError("문자열 필드의 JSON 객체 한 건이 필요합니다.")
        if args.cmd == "research-register":
            fields = {"report", "asset", "currency", "benchmark", "observed", "entry", "benchmark_entry",
                      "bear", "base", "bull", "fees", "slip", "price_source", "benchmark_source",
                      "catalyst", "invalidate", "due"}
            if not fields <= set(doc) or set(doc) - fields - evidence.CHAIN.keys():
                raise ValueError("연구 가정 필드를 확인하세요.")
            key = hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()[:32]
            research_book.record(package, dict(doc, idea=key))
            print(key)
        else:
            fields = {"exit", "benchmark_exit", "source", "benchmark_source", "observed"}
            if args.stage == "finish":
                fields.update(("verdict", "reason"))
            if set(doc) != fields:
                raise ValueError("모의 가격 관측 필드를 확인하세요.")
            research_book.mark(package, dict(doc, idea=args.idea_id), opening=args.stage == "start")
            print("모의 관측 저장 완료")
    elif args.cmd == "research-snapshot":
        print(research_archive.snapshot(package))
    elif args.cmd == "research-recover":
        research_archive.recover(package, args.snapshot_id)
        print("독립 복구 및 보고서 연결 확인 완료")
    elif args.cmd == "market-note":
        research_archive.market_note(package, args.day)
        print("공개 수급 노트 저장 완료")
    elif args.cmd == "publish-report":
        raw = sys.stdin.read(100001)
        if len(raw) > 100000:
            raise ValueError("보고서가 너무 큽니다.")
        print(reports.publish(package, args.desk, json.loads(raw)))
    elif args.cmd == "build":
        exchanges.build_reader()
        print("키체인 수집기 빌드 완료")
    elif args.cmd == "status":
        info = local_sources.metadata(package)
        listed = {(r["provider"], r["alias"]): r for r in info.get("accounts", [])}
        with store.database(directory) as con:
            history = {(p, a): (active, date) for p, a, active, _, date in store.profiles(con)}
        for provider, label in store.PROVIDERS.items():
            aliases = {a for (p, a) in listed if p == provider}
            aliases.update(a for (p, a), (active, date) in history.items() if p == provider and (active or date))
            for a in sorted(aliases or {"main"}):
                key = (provider, a)
                active, date = history.get(key, (False, None))
                states = []
                if key in listed:
                    states.append("엑셀 등록")
                    if listed[key]["credential_status"]:
                        states.append(listed[key]["credential_status"])
                if provider in store.CRYPTO:
                    if active:
                        states.append("API 등록 기록 있음")
                    elif provider in info.get("ready", []):
                        states.append("기관 키 쌍 준비 · 미인증")
                    else:
                        states.append("API 미등록")
                else:
                    states.append("파일 조회")
                if date or key not in listed:
                    states.append(date or "수집 전")
                print(f"{label} ({provider}/{a})  " + " · ".join(states))
    elif args.cmd in ("connect", "connect-env", "disconnect"):
        if args.cmd == "connect-env" and args.account is None:
            info = local_sources.metadata(package)
            matches = [a["alias"] for a in info.get("accounts", []) if a["provider"] == args.provider]
            if len(matches) > 1:
                raise ValueError("같은 거래소의 계좌가 여러 개입니다. 개인 화면의 별칭을 --account에 지정하세요.")
            args.account = matches[0] if matches else "main"
        # Serialize local key changes and their registration records across concurrent CLI invocations.
        with store.database(directory, True) as con:
            if args.cmd == "connect-env":
                if package is None:
                    raise ValueError("로컬 설정 폴더를 확인하세요.")
                pair = local_sources.exchange_keys(package / ".local/credentials.env", args.provider)
                exchanges.native(args.cmd, args.provider, args.account, credentials=pair)
            else:
                exchanges.native(args.cmd, args.provider, args.account)
            store.registered(con, args.provider, args.account, args.cmd != "disconnect")
        print("키 등록 완료" if args.cmd != "disconnect" else "Mac 키 삭제 완료. 거래소 발급 키 폐기는 거래소에서 처리하세요.")
    elif args.cmd == "import-csv":
        rows = store.read_csv(args.file)
        with store.database(directory, True) as con:
            store.save(con, args.provider, args.account, args.as_of, rows)
        print("잔고 CSV 반영 완료")
    elif args.cmd == "sync":
        sync(directory, args.provider, args.account)
    elif args.cmd == "full-update":
        from . import full_update as _full
        if args.child:
            # 대시보드 단추가 띄운 새 프로세스. 방금 받은 코드로 나머지 단계를 돈다.
            _full.run_steps(package, directory, _full.CHILD_STEPS)
        else:
            if not _full.start(package, background=False):
                raise ValueError("전체 업데이트가 이미 진행 중입니다. 대시보드에서 진행 상황을 확인하세요.")
            steps = _full.read(package).get("steps", {})
            for key, name in _full.STEPS:
                row = steps.get(key, {})
                print(f"{name} · {row.get('status', '기록 없음')} · {row.get('detail', '')}")
    elif args.cmd == "cash-api":
        exchanges.sync_meritz_deposit(package)
        print("메리츠 원화 예수금 API 관측 저장 완료")
    elif args.cmd == "sync-all":
        with store.database(directory) as con:
            accounts = [(p, a) for p, a, active, _, _ in store.profiles(con) if active and p in store.CRYPTO]
        if not accounts:
            print("등록된 거래소 키가 없습니다.")
        failed = []
        for p, a in accounts:
            try:
                sync(directory, p, a)
            except (ValueError, OSError, sqlite3.Error, subprocess.CalledProcessError):
                failed.append(f"{p}/{a}")
        if failed:
            raise ValueError("동기화 실패: " + ", ".join(failed))
    elif args.cmd == "portfolio-review":
        reader = intelligence.agent_brief if args.signals else portfolio_review
        result = reader(directory, package, args.agent)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.cmd == "agent-view":
        with store.database(directory) as con:
            saved = None
            if args.source != "workbook" and any(
                    p == args.provider and a == args.account and sid is not None
                    for p, a, _, sid, _ in store.profiles(con)):
                saved = store.agent_view(con, args.provider, args.account)
            result = saved
            if args.source != "snapshot" and package and (package / "accounts_stocks.xlsx").exists():
                when, accounts = local_sources.workbook_accounts(package / "accounts_stocks.xlsx")
                selected = accounts.get((args.provider, args.account))
                if selected and (not saved or datetime.fromisoformat(when) > datetime.fromisoformat(saved["as_of"])):
                    result = local_sources.workbook_view(selected, when)
            if result is None:
                raise ValueError("해당 별칭·출처의 잔고가 없습니다. 개인 화면에서 엑셀 별칭을 확인하세요.")
            print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.cmd == "market-scan":
        market_review.run_scan(package, {"KR":args.kr_day, "US":args.us_day})
        print(json.dumps(market_review.snapshot(package), ensure_ascii=False))
    elif args.cmd == "market-crosscheck":
        market_review.crosscheck(directory, package)
        print("로컬 이상 움직임 대조 저장 완료")
    elif args.cmd == "tournament":
        tournament.run_tournament(package, completed_days=completed_days)
        print("토너먼트 결과 저장 완료")
    elif args.cmd == "crash_risk":
        crash_risk.refresh(package, directory, completed_days=completed_days)
        print("로컬 리스크 점검 저장 완료")
    elif args.cmd == "discover":
        doc = discovery.refresh(package, completed_days=completed_days) if args.refresh else discovery.read(package)
        rows = [
            {k: r.get(k) for k in ("market", "symbol", "name", "theme", "price", "total", "scores", "streak",
                                   "price_as_of", "price_session", "price_source")}
            for r in doc.get("candidates", [])
            if args.market == "all" or r["market"] == args.market
        ]
        print(json.dumps({"updated": doc.get("updated"), "status": doc.get("status", "미확인"),
                          "count": len(rows), "leaders": rows[:15]}, ensure_ascii=False, indent=2))
    elif args.cmd == "contrarian":
        doc = contrarian.refresh(package, completed_days=completed_days) if args.refresh else contrarian.read(package)
        rows = [
            {k: r.get(k) for k in ("market", "symbol", "name", "archetype_badge", "price", "dd52", "asymmetry", "total",
                                   "price_as_of", "price_session", "price_source")}
            for r in doc.get("candidates", [])
            if args.market == "all" or r["market"] == args.market
        ]
        print(json.dumps({"updated": doc.get("updated"), "status": doc.get("status", "미확인"),
                          "count": len(rows), "candidates": rows[:15]}, ensure_ascii=False, indent=2))
    elif args.cmd == "price-history":
        from . import hold_replay
        if args.limit < 1:
            raise ValueError("일봉 작업 수는 1 이상이어야 합니다")
        if not args.retry_failed:
            price_history.snapshots(directory,package)
        result = price_history.refresh(package, limit=args.limit, retry_failed=args.retry_failed)
        if not args.retry_failed:
            hold_replay.refresh_prices(package)
        print(json.dumps(result, ensure_ascii=False))
        if (result["partial"] or result["failed"] or
                (result["listing_checked"] and result["listing_status"] != "수집 완료") or
                (result["etn"]["checked"] and result["etn"]["status"] != "수집 완료")):
            raise SystemExit(1)
    elif args.cmd == "daily-review":
        if package is None:
            raise ValueError("로컬 프로젝트 경로가 필요합니다.")
        flows = (daily_review.read_flows(sys.stdin, datetime.now(daily_review.KST).date())
                 if args.public_flows else None)
        if args.refresh:
            from . import hold_replay
            jobs = [("DART RSS", evidence.collect), ("미국장 표본", market_review.refresh_overnight),
                    ("정보 원천", intelligence.collect), ("공개 변수", public_variables.refresh)]
            jobs.append(("공개 시세", live_valuation.refresh_due))
            jobs.extend((("일봉", price_history.refresh), ("보유 복기 시세", hold_replay.refresh_prices),
                         ("공시 성과", evidence.study)))
            run_public_jobs(package, jobs)
        price_history.snapshots(directory, package)
        # The public strategy study has a separate ledger. The account review can
        # still be saved if that optional store is temporarily unavailable.
        run_public_jobs(package, [("전략 검증", strategy_registry.refresh)])
        if args.refresh:
            run_public_jobs(package, [("후보 발굴", discovery.refresh), ("역발상", contrarian.refresh)])
        daily_review.save(directory, package, flows)
        print("로컬 일일 검토 저장 완료")
    elif args.cmd == "research-import":
        if package is None:
            raise ValueError("로컬 프로젝트 경로가 필요합니다.")
        raw = sys.stdin.read(2000001)
        if len(raw) > 2000000:
            raise ValueError("공개 목록이 너무 큽니다.")
        loader = public_variables.import_capture if args.source in public_variables.URLS else intelligence.import_capture
        if args.source == "market-cases":
            loader = market_review.import_cases
        if args.source == "market-structure":
            loader = market_review.import_structure
        if args.source == "stock-opens":
            count = price_history.record_opens(package,json.loads(raw),args.checked_at)
        elif args.source == "stock-bars":
            count = price_history.record_public(package,json.loads(raw),args.checked_at)
        else:
            count = loader(package, args.source, args.checked_at, json.loads(raw))
        print(f"공식 화면 확인 · {args.source} · {count}건 저장")
    elif args.cmd == "research-refresh":
        states = intelligence.collect(package, args.category, args.offline)
        for key, status in states.items():
            print(f"{key} · {status}")
        if args.category == "exposure":
            portfolio = intelligence.board(directory, package)
            print("exposure · " + portfolio["categories"]["exposure"]["runs"][0]["status"])
    elif args.cmd == "dashboard":
        if not 0 <= args.refresh_minutes <= 10080:
            raise ValueError("갱신 주기는 0~10080분으로 입력하세요.")
        if args.port is not None and not 0 <= args.port <= 65535:
            raise ValueError("포트 번호를 확인하세요.")
        stable = args.port is None
        if stable and args.open:
            dashboard_launcher.open_manager(package, args.refresh_minutes)
            print("고정 대시보드를 기본 브라우저로 열었습니다.")
            return
        key = dashboard_launcher.identity(package) if stable else None
        try:
            http, url = view.server(directory, port=dashboard_launcher.preferred_port(package) if stable else args.port,
                                    package=package, identity_key=key)
        except OSError as exc:
            if stable and exc.errno == errno.EADDRINUSE and dashboard_launcher.running(key, port=dashboard_launcher.preferred_port(package)):
                print("고정 대시보드가 이미 실행 중입니다.")
                return
            raise
        with http:
            import threading
            stopped = threading.Event()
            def refresh_while_open():
                while not stopped.is_set():
                    run_public_jobs(package, [("DART RSS", evidence.collect), ("정보 원천", intelligence.collect)])
                    try:
                        market_review.retry_pending(directory,package)
                    except (ValueError, OSError, sqlite3.Error):
                        print("공개 이상 움직임의 재점검이 보류됐습니다.", file=sys.stderr)
                    run_public_jobs(package, [("후보 발굴", discovery.refresh)])
                    if stopped.wait(args.refresh_minutes * 60):
                        break
            def refresh_prices():
                from agents.market_prices import INTERVAL
                while not stopped.is_set():
                    try:
                        live_valuation.refresh(package)
                    except (OSError, ValueError, sqlite3.Error):
                        print("시세 캐시 갱신 실패", file=sys.stderr)
                    if stopped.wait(INTERVAL):
                        break
            def refresh_history():
                from time import monotonic
                last_mark = 0
                while not stopped.is_set():
                    try:
                        if monotonic() - last_mark >= 60 or not last_mark:
                            price_history.snapshots(directory, package)
                            last_mark = monotonic()
                        price_history.refresh(package)
                    except (ValueError, OSError, sqlite3.Error):
                        print("가격 이력 점검 보류", file=sys.stderr)
                    stopped.wait(30)
            threading.Thread(target=refresh_history, daemon=True).start()
            def refresh_variables():
                while not stopped.is_set():
                    try:
                        public_variables.refresh(package)
                    except (ValueError, OSError):
                        print("공개 변수 캐시 갱신 실패", file=sys.stderr)
                    if stopped.wait(300):
                        break
            def start_collectors():
                from agents.market_prices import STREAMS
                peer = dashboard_launcher.collector_peer(package) if stable else None
                while peer is not None and not stopped.is_set():
                    try:
                        if not dashboard_launcher.running(key,port=peer):
                            break
                        live_valuation.refresh_token_prices(package)
                    except (OSError,ValueError,sqlite3.Error):
                        pass
                    stopped.wait(30)
                if stopped.is_set():
                    return
                if stable and args.refresh_minutes:
                    from . import market_schedule
                    threading.Thread(target=market_schedule.worker, args=(package, stopped), daemon=True).start()
                for feed in STREAMS:
                    threading.Thread(target=live_valuation.run_stream, args=(package, feed, stopped), daemon=True).start()
                threading.Thread(target=refresh_prices, daemon=True).start()
                threading.Thread(target=refresh_variables, daemon=True).start()
                if args.refresh_minutes:
                    threading.Thread(target=refresh_while_open, daemon=True).start()
            threading.Thread(target=start_collectors,daemon=True).start()
            entry = url + "/desk/manager"
            if args.open:
                import webbrowser
                webbrowser.open(entry)
            print("고정 대시보드 실행 중" if stable else "임시 대시보드 실행 중", flush=True)
            try:
                http.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                stopped.set()


def main():
    os.umask(0o077)
    try:
        run(sys.argv[1:], store.PRIVATE_DIR, store.ROOT)
    except subprocess.CalledProcessError:
        sys.exit(1)
    except UnicodeError:
        sys.exit("개인 입력 파일의 문자 인코딩을 확인하세요.")
    except (sqlite3.Error, ValueError, OSError, csv.Error) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
