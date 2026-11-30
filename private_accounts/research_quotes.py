"""Match observed regular-session KRX prices from the existing public listing crawl."""

import json
import re
from datetime import date, datetime, time, timezone
from decimal import Decimal, InvalidOperation

from agents import intelligence as intel
from agents.equities import daily_bars
from . import live_valuation


TABLE = """CREATE TABLE IF NOT EXISTS krx_regular_trade (
    day TEXT, symbol TEXT, traded_at TEXT, price TEXT NOT NULL, source TEXT NOT NULL,
    disputed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day,symbol,traded_at)) WITHOUT ROWID"""


def regular_trade(job, raw, received):
    """Use the provider's last regular trade, with its matching unadjusted daily row."""
    if job[0] != "KRX" or job[2] != "KRW":
        return None
    source = daily_bars.endpoint(job)
    try:
        result = json.loads(raw, parse_float=Decimal)["chart"]["result"][0]
        meta = result["meta"]
        suffix, exchange = ("KQ", "KOE") if job[3] == "KOSDAQ" else ("KS", "KSC")
        if (meta["symbol"] != f"{job[1]}.{suffix}" or meta["currency"] != "KRW"
                or meta["exchangeName"] != exchange or meta["dataGranularity"] != "1d"
                or meta["exchangeTimezoneName"] != "Asia/Seoul"):
            return None
        epoch = meta["regularMarketTime"]
        if type(epoch) is not int:
            return None
        traded = datetime.fromtimestamp(epoch, intel.KST)
        day = traded.date()
        regular = meta["currentTradingPeriod"]["regular"]
        if (day.weekday() >= 5 or traded > received or not regular["start"] <= epoch <= regular["end"]
                or any(datetime.fromtimestamp(regular[k], intel.KST).date() != day for k in ("start", "end"))
                or not time(9) <= traded.time() <= time(15, 30)):
            return None
        # The candle timestamp identifies the trading day only. Never use it for traded_at.
        stamps = result["timestamp"]
        if datetime.fromtimestamp(stamps[-1], intel.KST).date() != day:
            return None
        quotes = result["indicators"]["quote"][0]
        if (len(quotes["close"]) != len(stamps) or len(quotes["volume"]) != len(stamps)
                or type(quotes["volume"][-1]) is not int or quotes["volume"][-1] <= 0):
            return None
        volume = meta.get("regularMarketVolume")
        if volume is not None and (type(volume) is not int or volume <= 0):
            return None
        price = Decimal(str(meta["regularMarketPrice"]))
        if not price.is_finite() or price <= 0 or price != Decimal(str(quotes["close"][-1])):
            return None
        return (day.isoformat(), job[1], traded.astimezone(timezone.utc).isoformat(),
                format(price.normalize(), "f"), source)
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, OSError, InvalidOperation):
        return None


def save_trade(db, row):
    # Two different last prices can have the same provider timestamp at second precision.
    db.execute("""INSERT INTO krx_regular_trade(day,symbol,traded_at,price,source) VALUES (?,?,?,?,?)
        ON CONFLICT(day,symbol,traded_at) DO UPDATE SET disputed=1
        WHERE krx_regular_trade.price != excluded.price""", row)


def start(package, idea_id, session):
    """Start one explicitly selected idea. Only prices from the public cache are joined."""
    from . import research_book

    day = date.fromisoformat(session)
    if day.weekday() >= 5 or day > datetime.now(intel.KST).date():
        return "거래일 관측 대기"
    with research_book.database(package) as journal:
        idea = journal.execute("""SELECT created,assumptions,observations.idea FROM ideas
            LEFT JOIN observations ON observations.idea=ideas.id WHERE ideas.id=?""",
                               (idea_id,)).fetchone() if journal else None
    if not idea:
        raise ValueError("등록된 가설을 확인하세요.")
    created, assumptions, started = idea
    if started:
        return "기존 시작 관측 유지"
    a = json.loads(assumptions)
    asset = re.findall(r"\bKRX:([0-9A-Z]{6})\b", a["asset"])
    if (a["currency"] != "KRW" or len(asset) != 1
            or not re.fullmatch(r"KODEX\s*200\s*\(069500\)", a["benchmark"], re.I)):
        raise ValueError("KRX 단일 종목과 KODEX 200 기준 가설을 확인하세요.")
    created_at = datetime.fromisoformat(created).astimezone(timezone.utc)
    with live_valuation.connection(package) as db:
        if db is None or not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='krx_regular_trade'").fetchone():
            return "동일 시각 정규장 체결 관측 대기"
        pair = db.execute("""SELECT a.traded_at,a.price,b.price,a.source,b.source
            FROM krx_regular_trade a JOIN krx_regular_trade b USING(day,traded_at)
            WHERE a.day=? AND a.symbol=? AND b.symbol='069500' AND a.disputed=0 AND b.disputed=0
              AND a.traded_at>? ORDER BY a.traded_at LIMIT 1""",
                          (day.isoformat(), asset[0], created_at.isoformat(timespec="seconds"))).fetchone()
    if not pair:
        return "동일 시각 정규장 체결 관측 대기"
    at, price, reference, source, reference_source = pair
    research_book.mark(package, dict(idea=idea_id, observed=at, exit=price, benchmark_exit=reference,
                                     source=source, benchmark_source=reference_source), opening=True)
    return "모의 관측 저장 완료"
