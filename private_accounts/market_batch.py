"""Collect public market feeds and record what this scheduled invocation actually received."""
import argparse
import sqlite3
from datetime import datetime, timedelta
from http.client import HTTPException
from time import sleep

from agents import intelligence, market_anomalies, market_prices, public_variables
from . import crash_risk, discovery, evidence_pipeline, live_valuation, market_analysis, market_events, market_review, price_history, program_flow, rates, risk_stage, signal_tournament, store

RECENT_QUOTE = "최근 성공 시세 재사용"
RECENT_SOURCE = "최근 성공 원천 재사용"


def _recent(row, field, status, now, minutes):
    if row.get("status") != status:
        return False
    try:
        received = datetime.fromisoformat(row[field])
        attempted = datetime.fromisoformat(row["attempt"])
        return now - timedelta(minutes=minutes) <= received <= now and attempted <= received
    except (KeyError, TypeError, ValueError):
        return False


def _recent_success(row, now, minutes):
    """마지막 성공 수신이 최근인지. 실패한 재시도가 뒤에 있어도 성공 시각을 본다."""
    try:
        received = datetime.fromisoformat(row["collected"])
        succeeded = datetime.fromisoformat(row["success_attempt"])
    except (KeyError, TypeError, ValueError):
        return False
    return now - timedelta(minutes=minutes) <= received <= now and succeeded <= received


def _existing_analysts(package, now, *, fred_only=False):
    cache = intelligence.private_json(package, intelligence.CACHE, {})
    recent = {}
    for category in intelligence.catalog():
        for source in category["sources"]:
            key = category["id"] + "/" + source["id"]
            row = cache.get(key, {})
            # FRED 시계열은 하루에 한 번 갱신된다. 오늘 받은 값은 6시간 재사용하고, 그 사이 실패한 재요청이
            # 이미 받은 값을 가리지 않게 한다.
            if source.get("kind") == "fred":
                current = _recent_success(row, now, 360)
            elif fred_only:
                continue
            else:
                current = (row.get("success_attempt", row.get("attempt")) == row.get("attempt")
                           and _recent(row, "collected", "수집 완료", now, 30))
            if not source.get("url") or row.get("via") != "공개 API" or not current:
                continue
            try:
                if any(item["origin"] and not intelligence.outdated(item["as_of"], category["stale_days"], now.date())
                       for item in row.get("items", ())):
                    recent[key] = row["collected"]
            except (KeyError, TypeError, ValueError):
                continue
    return recent


def _existing_variables(package, now):
    cache = intelligence.private_json(package, public_variables.CACHE, {})
    recent = {}
    for key, url in public_variables.URLS.items():
        row = cache.get(key, {})
        if not _recent(row, "success", "수집 완료", now, 5):
            continue
        expected = set(public_variables.SAMPLE) if key == "depth" else {key.rsplit("_", 1)[1]}
        try:
            valid = set()
            for item in row.get("rows", ()):
                at = datetime.fromisoformat(item["observed"])
                # Earlier collectors stamped successful responses at request start
                # and stored a single source receipt for all rows in that response.
                checked = item.get("checked", row["success"] if row["attempt"] == row["success"] else None)
                if (item["origin"] == url and checked == row["success"] and at <= now
                        and (key.startswith("funding_") or now - at <= timedelta(minutes=5))):
                    valid.add(item["asset"])
            if valid == expected:
                recent[key] = row["success"]
        except (KeyError, TypeError, ValueError):
            continue
    return recent


def refresh(package, market, *, fresh=False):
    """fresh=True는 대시보드 단추로 누른 실행이다. 최근 성공값 재사용 창을 쓰지 않고 원천을 다시 부른다.

    FRED 일별 시계열만 예외로, 오늘 받은 값은 재요청 실패가 가리지 않게 그대로 쓴다.
    """
    now = datetime.now(intelligence.KST)
    windows = {key: discovery.price_window(key, now) for key in ("KR", "US")}
    days = {key: window[0] for key, window in windows.items()}
    venues = market_prices.KOREA if market == "KR" else market_prices.AMERICA
    shared = ("fx", "kraken_x", "upbit", "binance", "usdt_usd")
    quotes = (*venues, *market_prices.ETF_SAMPLE, "etf", *shared) if market == "KR" else (*venues, *shared)
    keys = set(venues) | market_anomalies.SECTORS[market].keys() | market_anomalies.STOCKS[market].keys()
    if market == "KR":
        keys.update("프로그램 " + venue for venue in venues)
    errors = {}

    def run(stage, collect, default):
        try:
            return collect()
        except (OSError, sqlite3.Error, ValueError, HTTPException, KeyError, TypeError, IndexError) as exc:
            errors[stage] = type(exc).__name__
            return default

    def get_quotes():
        recent = {} if fresh else live_valuation.recent_successes(package, now=now)
        result["quote_reused"] = {feed: recent[feed] for feed in quotes if feed in recent}
        due = [feed for feed in quotes if feed not in recent]
        states = dict.fromkeys(result["quote_reused"], RECENT_QUOTE)
        if due:
            states.update(live_valuation.refresh(package, selected=due))
        # Transport handles transient HTTP errors and Retry-After. Only retry incomplete pages here.
        retry = [key for key in quotes if "일부" in states[key]]
        if retry:
            sleep(2)
            retried = live_valuation.refresh(package, selected=retry)
            for key in retry:
                states[key] = retried[key]
        return {key: states[key] for key in quotes}

    def get_screens():
        # A live ranking page no longer contains the previous session once trading starts.
        retained = set(screen_coverage()).intersection(venues) if windows[market][1] else set()
        samples = market_review.run_scan(package, days, collector=lambda d: market_anomalies.collect(d, selected=keys - retained))
        return {key: "완료일 저장본" if key in retained else samples[key]["status"] for key in sorted(keys)}

    def screen_coverage():
        name = "market_session_" + days["KR"] + "_" + days["US"] + ".json"
        available = {}
        for filename in (market_review.FILE, name):
            feeds = intelligence.private_json(package, filename, {}).get("feeds", {})
            for key in sorted(keys.intersection(feeds)):
                item = feeds[key]
                if (item.get("success") and item.get("rows")
                        and all(row.get("day") == days[market] for row in item["rows"])):
                    available[key] = max(available.get(key, ""), item["success"])
        return available

    def last_trades():
        with live_valuation.connection(package) as db:
            if db is None:
                return {}
            result["quote_last_success"] = {r["feed"]: r["success"] for r in db.execute("SELECT feed, success FROM source")
                                            if r["feed"] in quotes and r["success"]}
            return {v: db.execute("SELECT max(at) FROM quote WHERE feed=?", (v,)).fetchone()[0] for v in venues}

    macro_snapshot = None

    def macro_status():
        nonlocal macro_snapshot
        macro_snapshot = crash_risk.refresh_macro(package, completed_days=days)
        rows, _ = macro_snapshot
        result["macro_available"] = {r["symbol"]: r.get("checked") for r in rows
                                     if r.get("current_series", r["state"] == "완료 일봉")}
        result["macro_fetch"] = {r["symbol"]: r.get("fetch_status", r["state"]) for r in rows}
        return {r["symbol"]: r["state"] for r in rows}

    def spreads():
        name = "Kraken xStocks"
        fetched = market_review.run_scan(package, days, collector=lambda d: market_anomalies.collect(d, selected={name}))
        return fetched[name]["status"]

    def get_analysts():
        reused = _existing_analysts(package, datetime.now(intelligence.KST), fred_only=fresh)
        result["analyst_reused"] = reused
        return {**dict.fromkeys(reused, RECENT_SOURCE), **intelligence.collect(package, exclude_sources=reused)}

    def get_variables():
        reused = {} if fresh else _existing_variables(package, datetime.now(intelligence.KST))
        result["variable_reused"] = reused
        due = [key for key in public_variables.URLS if key not in reused]
        return {**dict.fromkeys(reused, RECENT_SOURCE), **public_variables.refresh(package, selected=due)}

    def get_filings():
        cached = evidence_pipeline.read(package)
        if not fresh and _recent(cached, "success", "수신", datetime.now(intelligence.KST), 30):
            result["filings_reused_at"] = cached["success"]
            return RECENT_SOURCE
        return evidence_pipeline.collect(package)

    result = dict(market=market, started=now.isoformat(), target_day=days[market], fresh=fresh,
                  quote_last_success={}, quote_reused={}, macro_available={}, macro_fetch={})
    result["quotes"] = run("quotes", get_quotes, dict.fromkeys(quotes, "단계 미완료"))
    result["last_trade"] = run("last_trade", last_trades, {})
    result["screens"] = run("screens", get_screens, dict.fromkeys(sorted(keys), "단계 미완료"))
    if market == "KR":
        result["program_flow"] = run("program_flow", lambda: program_flow.refresh(
            package, days["KR"], fresh=fresh), dict(matched=0, errors=1))
    result["screen_available"] = run("screen_available", screen_coverage, {})
    result["token_spread"] = run("token_spread", spreads, "단계 미완료")
    result["macro"] = run("macro", macro_status, {s: "단계 미완료" for s, *_ in crash_risk.MACRO_BENCHMARKS})
    result["analysts"] = run("analysts", get_analysts, {})
    result["variables"] = run("variables", get_variables, {})
    result["filings"] = run("filings", get_filings, "단계 미완료")
    result["market_events"] = run("market_events", lambda: market_events.collect(package, fresh=fresh), {})
    result["event_benchmark"] = run("event_benchmark",
                                    lambda: market_events.refresh_benchmark(package, days["US"]), "단계 미완료")
    # 금리·변동성 패널용 공식 원천. 회차 완료 판정에는 넣지 않고 상태만 남긴다.
    result["rates"] = run("rates", lambda: rates.refresh(package), {})
    # A runner that cannot resolve any quote host should retry the existing
    # backlog before it leases new instruments from the normal rotation.
    attempted = [state for state in result["quotes"].values() if state != RECENT_QUOTE]
    retry_history = bool(attempted) and all(state == "DNS 실패" for state in attempted)
    result["history"] = run("history", lambda: price_history.refresh(package, retry_failed=retry_history), {})
    result["analysis"] = run("analysis", lambda: market_analysis.run(package, market, days, now, macro_snapshot),
                             dict(days=days, status="error", stages={}))
    # 경보 단계(CLAUDE.md 3절). 받아 둔 자료만 다시 읽으므로 회차 완료 판정(errors)에는 넣지 않는다.
    # 보유분 재점검선 건수는 36시간 안에 계좌와 대조한 기록을 다시 쓴다.
    try:
        result["risk_stage"] = risk_stage.refresh(package, now=datetime.now(intelligence.KST),
                                                  filing_directory=store.PRIVATE_DIR)["stage"]
    except Exception as exc:
        result["risk_stage"] = f"단계 미완료 ({type(exc).__name__})"
    # 데이터 검증 토너먼트(공개 지수 일봉). 6시간 안에 돌았으면 다시 받지 않는다.
    # 실행마다 규칙별 노출을 쌓아 실전 성과를 잰다. 회차 완료 판정(errors)에는 넣지 않는다.
    try:
        clock = datetime.now(intelligence.KST)
        if fresh or signal_tournament.due(package, clock):
            result["signal_tournament"] = signal_tournament.summary(signal_tournament.run(package, now=clock))[0]
        else:
            result["signal_tournament"] = "최근 결과 재사용"
    except Exception as exc:
        result["signal_tournament"] = f"단계 미완료 ({type(exc).__name__})"
    result["errors"] = errors
    result["finished"] = datetime.now(intelligence.KST).isoformat()
    filename = f"market_batch_{market}_{now.date()}.json"
    intelligence.update_json(package, filename, {}, lambda old: {**old, now.isoformat(): result})
    return result


SETUP = ("키 필요", "토큰 필요", "SEC_USER_AGENT")
LOCAL_STALE = "관측 기준일 경과"


def setup_needed(state):
    """사용자가 키·연락처를 넣어야 받을 수 있는 원천. 네트워크 실패와 구분한다."""
    return isinstance(state, str) and any(word in state for word in SETUP)


def report(result):
    sections = (("시세", result["quotes"], "수집 완료"), ("스캔", result["screens"], "확인"),
                ("매크로", result["macro"], "완료 일봉"), ("분석 원천", result["analysts"], "수집 완료"),
                ("공개 변수", result["variables"], "수집 완료"))
    summary = []
    complete = not result["errors"]
    for title, states, expected in sections:
        count = sum(s == expected for s in states.values())
        summary.append(f"{title} {count}/{len(states)}")
        if title == "시세":
            reused = sum(s == RECENT_QUOTE for s in states.values())
            summary[-1] = f"시세 직접 {count}/{len(states)} · 최근 성공 재사용 {reused}"
            complete = complete and bool(states) and count + reused == len(states)
        elif title == "스캔":
            complete = complete and all(s in (expected, "완료일 저장본") for s in states.values()) and bool(states)
        elif title == "매크로":
            complete = (complete and bool(states) and set(states) == set(result["macro_available"])
                        and all(s in ("수신", "완료 일봉", "기준일 저장본 재사용") for s in result["macro_fetch"].values()))
        else:
            reused = sum(s == RECENT_SOURCE for s in states.values())
            setup = sum(setup_needed(s) or LOCAL_STALE in s for s in states.values())
            summary[-1] = f"{title} 직접 {count}/{len(states)} · 최근 성공 재사용 {reused}"
            if setup:
                summary[-1] += f" · 설정·로컬 갱신 필요 {setup}"
            complete = complete and bool(states) and count + reused + setup == len(states)
    history = result["history"]
    etn = history.get("etn") or {}
    etn_status = etn.get("status", "미확인")
    complete = (complete and result["filings"] in ("수신", RECENT_SOURCE) and result["token_spread"] == "확인"
                and bool(history) and history["completed"] == history["attempted"]
                and (etn_status in ("수집 완료", "공개 ETN 대상 없음") or setup_needed(etn_status))
                and (not history["listing_checked"] or history["listing_status"] == "수집 완료"))
    summary.extend((f'완료일 스캔 보유 {len(result["screen_available"])}/{len(result["screens"])}',
                    f'완료일 매크로 보유 {len(result["macro_available"])}/{len(result["macro"])}',
                    f'토큰 호가 {result["token_spread"]}', f'DART RSS {result["filings"]}',
                    f'일봉 원천 요청 성공 {history.get("completed", 0)}/{history.get("attempted", 0)} · 2년 전체 거래일 확보 여부 미확인',
                    f'KRX ETN {etn.get("day", "대상일 미기록")} {etn_status}'))
    flow = result.get("program_flow")
    if flow:
        summary.append(f'국내 마감 수급 {flow["matched"]}/2개 시장')
        complete = complete and not flow["errors"]
    rate_states = result.get("rates") or {}
    if rate_states:
        summary.append(f'금리·VIX 원천 {sum(s == "수집 완료" for s in rate_states.values())}/{len(rate_states)}')
    if result.get("risk_stage"):
        summary.append(f'경보 단계 {result["risk_stage"]}')
    event_sources = result.get("market_events") or {}
    if event_sources:
        summary.append(f'공개 이벤트 원천 수신 {sum(s == "수신" for s in event_sources.values())}/{len(event_sources)}')
    if result.get("event_benchmark"):
        summary.append(f'이벤트 기준 일봉 {result["event_benchmark"]}')
    analysis = result.get("analysis", {})
    stages = analysis.get("stages", {})
    finished = sum(row["status"] in ("complete", "partial", "unavailable") for row in stages.values())
    covered = sum(row["status"] == "complete" for row in stages.values())
    summary.append(f'계산 반환 {finished}/{len(stages)} · 판정 입력 충족 {covered}/{len(stages)}')
    tracks = stages.get("tournament", {}).get("tracks", {})
    if tracks:
        summary.append("선발 " + ", ".join(f"{name} {state}" for name, state in tracks.items()))
    # 분석의 '일부 자료'는 예수금 입력·검증 이력처럼 사용자 입력이나 시간이 필요한 상태다. 계산이 끝났으면
    # 수집 회차는 완료로 본다. 오류, 선행 자료 대기(최신 배치에 넘긴 경우 제외)만 미완료다.
    failed = [name for name, row in stages.items() if row.get("status") == "error"
              or (row.get("status") == "blocked" and row.get("reason") != "newer_batch")]
    if stages and not failed and analysis.get("status") != "error":
        partial = sum(row.get("status") in ("partial", "unavailable") for row in stages.values())
        if partial:
            summary.append(f"입력·이력 대기 분석 {partial}")
    else:
        complete = False
    print(result["market"], result["finished"], result["target_day"], " · ".join(summary))
    return 0 if complete else 2


def main():
    from . import market_schedule
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", choices=("KR", "US"))
    parser.add_argument("--force", action="store_true", help="retry even when this scheduled slot has a receipt")
    args = parser.parse_args()
    return market_schedule.run_once(store.ROOT / "private_accounts", args.market, "cli", force=args.force)


if __name__ == "__main__":
    raise SystemExit(main())
