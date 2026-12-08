"""Run the deterministic dashboard calculations after a public market batch."""
import fcntl
import json
import os
from datetime import datetime

from agents import intelligence
from . import (contrarian, crash_risk, daily_review, discovery, evidence_pipeline,
               hold_replay, live_valuation, local_sources, market_events, market_review, price_history,
               research_book, store, strategy_registry, tournament)


FILE = "market_analysis_state.json"
STAGES = ("overnight", "snapshots", "crosscheck", "event_study", "hold_replay", "strategies",
          "discovery", "contrarian", "tournament", "event_strategy", "risk", "daily_review")


def _now():
    return datetime.now(intelligence.KST)


def _overnight(package, day, clock):
    market_review.refresh_overnight(package)
    watch = market_review.overnight_watch(package, clock(), completed_day=day)
    observed = len(watch["samples"])
    expected = len(market_review.OVERNIGHT_SAMPLES)
    return dict(status="complete" if observed == expected else "partial" if observed else "unavailable",
                day=watch["day"], observed=observed, expected=expected)


def _snapshots(directory, package, now):
    price_history.snapshots(directory, package, now)
    day = now.astimezone(intelligence.KST).date().isoformat()
    with live_valuation.connection(package, account_history=True) as db:
        saved = db and db.execute("SELECT observed FROM mark_run WHERE day=?", (day,)).fetchone()
    observed = saved[0] if saved else None
    current = bool(observed and datetime.fromisoformat(observed) == now)
    return dict(status="complete" if current else "unavailable", day=day, observed=observed)


def _crosscheck(directory, package, days):
    scan = intelligence.private_json(package, market_review.FILE, {})
    if scan.get("days") != days:
        return dict(status="blocked", reason="target_scan_missing")
    market_review.crosscheck(directory, package)
    record = intelligence.private_json(package, market_review.MATCHES, {})
    covered = record.get("has_accounts") and record.get("has_public") and record.get("days") == days
    return dict(status="complete" if covered else "partial")


def _event_study(package):
    observed = evidence_pipeline.study(package)
    studies = list(evidence_pipeline.read(package).get("study", {}).values())
    market_compared = sum(bool(row.get("market")) for row in studies)
    peer_compared = sum(bool(row.get("performance")) for row in studies)
    result = dict(status="complete" if market_compared == peer_compared == observed else "partial",
                  observed=observed, market_compared=market_compared, peer_compared=peer_compared)
    if any(not row.get("control") for row in studies):
        result["reason"] = "peer_controls_pending"
    return result


def _hold_replay(package, days):
    hold_replay.refresh_prices(package)
    keys = {key for row in research_book.entries(package) if (key := hold_replay.instrument(row))}
    index = intelligence.private_json(package, hold_replay.PRICE_INDEX, {})
    covered = 0
    for key in keys:
        saved = index.get("/".join(key), {})
        if saved.get("available") and saved.get("day") == days["KR" if key[0] == "KRX" else "US"]:
            covered += 1
    result = dict(status="complete" if covered == len(keys) else "partial", observed=covered,
                  expected=len(keys))
    if covered < len(keys):
        result["reason"] = "verified_history_pending"
    return result


def _strategies(package, days):
    ids = strategy_registry.refresh(package, completed_days=days)
    with strategy_registry.database(package) as db:
        if not ids:
            row = db.execute("SELECT status FROM refresh_status WHERE id=1").fetchone()
            if row and row[0] == "모든 가격 연구 일시정지":
                return dict(status="complete", reason="no_active_studies")
            return dict(status="unavailable", reason="verified_strategy_panel_pending")
        markets = {key: dict(verified_cases=0, sampled_cases=0, complete_experiments=0) for key in days}
        observed_days = None
        for rid in ids.values():
            row = db.execute("""SELECT json_extract(result,'$.days'),
                        json_extract(result,'$.markets.KR.n'),json_extract(result,'$.markets.KR.sampled'),
                        json_extract(result,'$.markets.US.n'),json_extract(result,'$.markets.US.sampled')
                        FROM experiment WHERE id=?""", (rid,)).fetchone()
            if row is None:
                continue
            dates = json.loads(row[0])
            observed_days = dates if observed_days is None or observed_days == dates else {}
            for market, verified, sampled in (("KR", row[1], row[2]), ("US", row[3], row[4])):
                markets[market]["verified_cases"] += verified
                markets[market]["sampled_cases"] += sampled
                if sampled > 0 and verified == sampled and dates.get(market) == days[market]:
                    markets[market]["complete_experiments"] += 1
    covered = all(item["complete_experiments"] == len(ids) for item in markets.values())
    return dict(status="complete" if covered else "partial", source_days=observed_days or {},
                experiments=len(ids), markets=markets)


def _candidates(refresh, package, days, now):
    doc = refresh(package, completed_days=days, now=now)
    closing_discovery = refresh is discovery.refresh
    if closing_discovery:
        # The live screen may already contain intraday quotes or a newer partial
        # attempt. Use exactly the closing snapshot consumed by the tournament.
        doc = intelligence.private_json(package, discovery.CLOSE_FILE, {})
        if doc.get("target_days") != days:
            return dict(status="blocked", reason="target_close_missing")
    attempt = datetime.fromisoformat(doc["attempt"]) if doc.get("attempt") else None
    if not attempt or attempt.tzinfo is None or attempt > now:
        return dict(status="blocked", reason="candidate_timestamp_invalid")
    reused = attempt != now.replace(microsecond=0)
    if reused and not closing_discovery:
        return dict(status="blocked", reason="different_candidate_run")
    rows = doc.get("candidates", [])
    status = doc["status"]
    if status not in ("complete", "partial", "unavailable"):
        raise ValueError("후보 계산 상태 확인 필요")
    covered = {market: sum(row.get("market") == market and tournament._has_session_close(row, days, now)
                           for row in rows) for market in days}
    if status == "complete" and (not all(covered.values()) or sum(covered.values()) != len(rows)):
        status = "partial" if any(covered.values()) else "unavailable"
    result = dict(status=status, observed=covered, missing_sources=len(doc.get("missing_inputs", [])),
                  observed_at=doc.get("updated"), input_mode="current_run")
    if reused:
        keys = {(row.get("market"), row.get("symbol")) for row in rows}
        dates = doc.get("context", {})
        checked = [datetime.fromisoformat(stamp) for stamp in doc.get("public_source_times", {}).values()]
        if (status != "complete" or len(keys) != len(rows) or len(keys) != doc.get("expected")
                or doc.get("updated") != doc.get("attempt") or result["missing_sources"]
                or any(row.get("inputs_partial") for row in rows)
                or any(dates.get(m.lower() + "_bench_day") != day for m, day in days.items())
                or any(t.tzinfo is None or t > now for t in checked)):
            return dict(status="blocked", reason="unverified_closing_snapshot")
        result["input_mode"] = "completed_session_cache"
        if doc.get("last_attempt") == now.astimezone(intelligence.KST).isoformat(timespec="seconds"):
            result["attempt_status"] = doc.get("last_attempt_status")
    return result


def _tournament(package, days, now):
    board = tournament.run_tournament(package, completed_days=days, now=now)
    if board["days"] != days or not board.get("updated") or datetime.fromisoformat(board["updated"]) != now:
        return dict(status="blocked", reason="target_board_missing")
    stocks = board["stocks"]
    tracks = {key: track["status"] for key, track in stocks["tracks"].items()}
    if set(tracks) != {"core", "contrarian"}:
        return dict(status="partial", reason="missing_candidate_track", tracks=tracks)
    states = set(tracks.values())
    status = "complete" if states <= {"complete", "no_qualifier"} else (
        "unavailable" if states == {"unavailable"} else "partial")
    return dict(status=status, tracks=tracks, close_missing_valuation=stocks["tracks"]["contrarian"].get("missing_valuation", 0),
                post_close_valuations=len(board.get("post_close_reviews", ())))


def _event_strategy(directory, package, days, now):
    reviews, rows = market_events.assess(package, days, now)
    ready = sum(row["priority"] in ("검토", "우선 재점검", "체결 여건 검토") for row in reviews.values())
    sources = market_events.read(package)
    all_received = all(sources.get(name, {}).get("status") == "수신" for name in market_events.SOURCES)
    priced = all(not row["benchmark"] or row["ma200_gap_pct"] is not None for row in reviews.values())
    matches = market_events.local_matches(directory, package)
    complete = all_received and priced and ready == len(reviews) and matches is not None
    return dict(status="complete" if complete else "partial" if rows else "unavailable",
                observed=len(rows), review_categories=ready, total_categories=len(reviews), local=matches)


def _risk(directory, package, days, now, macro_snapshot):
    if macro_snapshot is None:
        return dict(status="blocked", reason="macro_stage_failed")
    risk = crash_risk.refresh(package, directory, completed_days=days, now=now, macro_snapshot=macro_snapshot)
    limits = risk["limits"]
    covered = (risk.get("composite_score") is not None and limits.get("market_days") == days
               and limits.get("mode") in ("장중 추정", "마감 확정")
               and limits.get("cash_floor") in ("충족", "미달") and limits.get("ai_cap") in ("충족", "초과"))
    return dict(status="complete" if covered else "partial", cash_floor=limits["cash_floor"],
                ai_cap=limits["ai_cap"], source_days=limits["market_days"], mode=limits.get("mode"),
                cash_coverage=limits.get("cash_coverage", {}))


def _daily(directory, package, clock):
    started = clock()
    daily_review.save(directory, package)
    finished = clock()
    ledger = intelligence.private_json(package, daily_review.FILE, {})
    for moment in (finished, started):
        day = moment.astimezone(intelligence.KST).date().isoformat()
        generated = ledger.get(day, {}).get("generated")
        if generated and started <= datetime.fromisoformat(generated) <= finished:
            return dict(status="complete", day=day, generated=generated)
    return dict(status="unavailable", reason="current_review_missing")


def run(package, market, days, batch_started, macro_snapshot, *, directory=None, clock=_now):
    """Serialize shared selection outputs across KR/US workers and keep per-stage receipts."""
    directory = store.PRIVATE_DIR if directory is None else directory
    folder = package / ".local"
    local_sources.secure_directory(folder)
    lock = os.open(folder / "market_analysis.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = intelligence.private_json(package, FILE, {})
        stages = {}
        state = dict(days=days, market=market, batch_started=batch_started.isoformat(),
                     started=clock().isoformat(), stages=stages)
        last_success = previous.get("last_success", {}).copy()
        prior_batch = previous.get("batch_started")
        if ((prior_batch and datetime.fromisoformat(prior_batch) > batch_started)
                or any(previous.get("days", {}).get(key, "") > day for key, day in days.items())):
            for key in STAGES:
                stages[key] = dict(status="blocked", reason="newer_batch", started=state["started"],
                                   finished=state["started"])
            return dict(state, status="partial", finished=state["started"], last_success=last_success)

        def stage(key, calculate, requires=()):
            started = clock().isoformat()
            missing = [name for name in requires if stages[name]["status"] in ("error", "blocked")]
            try:
                payload = dict(status="blocked", depends_on=missing) if missing else calculate()
            except Exception as exc:
                # Error messages can contain private account or vendor request details.
                payload = dict(status="error", error=type(exc).__name__)
            finished = clock().isoformat()
            stages[key] = dict(payload, started=started, finished=finished)
            if payload["status"] == "complete":
                last_success[key] = dict(days=days, finished=finished)

        stage("overnight", lambda: _overnight(package, days["US"], clock))
        stage("snapshots", lambda: _snapshots(directory, package, clock()))
        stage("crosscheck", lambda: _crosscheck(directory, package, days))
        stage("event_study", lambda: _event_study(package))
        stage("hold_replay", lambda: _hold_replay(package, days))
        stage("strategies", lambda: _strategies(package, days))
        stage("discovery", lambda: _candidates(discovery.refresh, package, days, clock()))
        stage("contrarian", lambda: _candidates(contrarian.refresh, package, days, clock()))
        stage("tournament", lambda: _tournament(package, days, clock()), requires=("discovery", "contrarian"))
        stage("event_strategy", lambda: _event_strategy(directory, package, days, clock()))
        stage("risk", lambda: _risk(directory, package, days, clock(), macro_snapshot))
        stage("daily_review", lambda: _daily(directory, package, clock))
        statuses = {item["status"] for item in stages.values()}
        status = "error" if "error" in statuses else "complete" if statuses == {"complete"} else "partial"
        state.update(status=status, finished=clock().isoformat(), last_success=last_success)
        intelligence.update_json(package, FILE, {}, lambda _: state)
        return state
    finally:
        os.close(lock)
