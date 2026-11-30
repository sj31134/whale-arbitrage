"""Collect public market feeds and record what this scheduled invocation actually received."""
import argparse
import sqlite3
from datetime import datetime
from http.client import HTTPException
from time import sleep

from agents import intelligence, market_anomalies, market_prices, public_variables
from . import crash_risk, discovery, evidence_pipeline, live_valuation, market_review, price_history, store


def refresh(package, market):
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
        states = live_valuation.refresh(package, selected=quotes)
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

    def macro_status():
        snapshot = crash_risk.refresh_macro(package, completed_days=days)
        rows, _ = snapshot
        result["macro_available"] = {r["symbol"]: r.get("checked") for r in rows
                                     if r.get("current_series", r["state"] == "완료 일봉")}
        result["macro_fetch"] = {r["symbol"]: r.get("fetch_status", r["state"]) for r in rows}
        run("risk", lambda: crash_risk.refresh(package, store.PRIVATE_DIR, completed_days=days, macro_snapshot=snapshot), None)
        return {r["symbol"]: r["state"] for r in rows}

    def spreads():
        name = "Kraken xStocks"
        fetched = market_review.run_scan(package, days, collector=lambda d: market_anomalies.collect(d, selected={name}))
        return fetched[name]["status"]

    result = dict(market=market, started=now.isoformat(), target_day=days[market],
                  quote_last_success={}, macro_available={}, macro_fetch={})
    result["quotes"] = run("quotes", get_quotes, dict.fromkeys(quotes, "단계 미완료"))
    result["last_trade"] = run("last_trade", last_trades, {})
    result["screens"] = run("screens", get_screens, dict.fromkeys(sorted(keys), "단계 미완료"))
    result["screen_available"] = run("screen_available", screen_coverage, {})
    result["token_spread"] = run("token_spread", spreads, "단계 미완료")
    result["macro"] = run("macro", macro_status, {s: "단계 미완료" for s, *_ in crash_risk.MACRO_BENCHMARKS})
    result["analysts"] = run("analysts", lambda: intelligence.collect(package), {})
    result["variables"] = run("variables", lambda: public_variables.refresh(package), {})
    result["filings"] = run("filings", lambda: evidence_pipeline.collect(package), "단계 미완료")
    # A runner that cannot resolve any quote host should retry the existing
    # backlog before it leases new instruments from the normal rotation.
    retry_history = all(state == "DNS 실패" for state in result["quotes"].values())
    result["history"] = run("history", lambda: price_history.refresh(package, retry_failed=retry_history), {})
    result["errors"] = errors
    result["finished"] = datetime.now(intelligence.KST).isoformat()
    filename = f"market_batch_{market}_{now.date()}.json"
    intelligence.update_json(package, filename, {}, lambda old: {**old, now.isoformat(): result})
    return result


def report(result):
    sections = (("시세", result["quotes"], "수집 완료"), ("스캔", result["screens"], "확인"),
                ("매크로", result["macro"], "완료 일봉"), ("분석 원천", result["analysts"], "수집 완료"),
                ("공개 변수", result["variables"], "수집 완료"))
    summary = []
    complete = not result["errors"]
    for title, states, expected in sections:
        count = sum(s == expected for s in states.values())
        summary.append(f"{title} {count}/{len(states)}")
        if title == "스캔":
            complete = complete and all(s in (expected, "완료일 저장본") for s in states.values()) and bool(states)
        elif title == "매크로":
            complete = (complete and bool(states) and set(states) == set(result["macro_available"])
                        and all(s in ("수신", "완료 일봉", "기준일 저장본 재사용") for s in result["macro_fetch"].values()))
        else:
            complete = complete and bool(states) and count == len(states)
    history = result["history"]
    complete = (complete and result["filings"] == "수신" and result["token_spread"] == "확인"
                and bool(history) and history["completed"] == history["attempted"]
                and (not history["listing_checked"] or history["listing_status"] == "수집 완료"))
    summary.extend((f'완료일 스캔 보유 {len(result["screen_available"])}/{len(result["screens"])}',
                    f'완료일 매크로 보유 {len(result["macro_available"])}/{len(result["macro"])}',
                    f'토큰 호가 {result["token_spread"]}', f'DART RSS {result["filings"]}',
                    f'일봉 이번 회차 {history.get("completed", 0)}/{history.get("attempted", 0)}'))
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
