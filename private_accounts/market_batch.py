"""Refresh one public equity market into the operational quote and screen stores."""
import argparse
import sqlite3
from datetime import datetime
from time import sleep

from agents import intelligence, market_anomalies, market_prices
from . import crash_risk, discovery, live_valuation, market_review, store


def refresh(package, market):
    now = datetime.now(intelligence.KST)
    days = {key: discovery.price_window(key, now)[0] for key in ("KR", "US")}
    venues = market_prices.KOREA if market == "KR" else market_prices.AMERICA
    quotes = (*venues, *market_prices.ETF_SAMPLE, "fx") if market == "KR" else (*venues, "fx")
    states = live_valuation.refresh(package, selected=quotes)
    retry = [key for key in quotes if states[key] != "수집 완료"]
    if retry:
        sleep(2)
        states = live_valuation.refresh(package, selected=retry)

    keys = set(venues) | market_anomalies.SECTORS[market].keys() | market_anomalies.STOCKS[market].keys()
    if market == "KR":
        keys.update("프로그램 " + venue for venue in venues)
    screens = market_anomalies.collect(days, selected=keys)
    retry = [key for key, item in screens.items() if item["status"] == "연결 실패"
             or item["status"] in ("HTTP 429", "HTTP 502", "HTTP 503", "HTTP 504")]
    if retry:
        sleep(2)
        screens.update(market_anomalies.collect(days, selected=retry))
    market_review.run_scan(package, days, collector=lambda _: screens)
    try:
        risk = crash_risk.refresh(package, store.PRIVATE_DIR, completed_days=days)
        macro = {r["symbol"]: r["state"] for r in risk["macro_stats"]}
    except (OSError, ValueError, sqlite3.Error) as exc:
        macro = {symbol: type(exc).__name__ for symbol, *_ in crash_risk.MACRO_BENCHMARKS}
    with live_valuation.connection(package) as db:
        last_trade = {venue: db.execute("SELECT max(at) FROM quote WHERE feed=?", (venue,)).fetchone()[0]
                      for venue in venues}
    result = dict(macro=macro, last_trade=last_trade, market=market, started=now.isoformat(), finished=datetime.now(intelligence.KST).isoformat(),
                  target_day=days[market], quotes={key: states[key] for key in quotes},
                  screens={key: item["status"] for key, item in screens.items()})
    filename = f"market_batch_{market}_{now.date()}.json"
    intelligence.update_json(package, filename, {}, lambda old: {**old, now.isoformat(): result})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", choices=("KR", "US"))
    args = parser.parse_args()
    result = refresh(store.ROOT / "private_accounts", args.market)
    good = sum(s == "수집 완료" for s in result["quotes"].values())
    closed = sum(s == "확인" for s in result["screens"].values())
    macro = sum(s == "완료 일봉" for s in result["macro"].values())
    print(f'{args.market} {result["finished"]} 시세 원천 {good}/{len(result["quotes"])} · '
          f'완료일 {result["target_day"]} 스캔 {closed}/{len(result["screens"])} · 매크로 {macro}/{len(result["macro"])}')
    return 0 if good == len(result["quotes"]) and closed == len(result["screens"]) and macro == len(result["macro"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
