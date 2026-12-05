"""Public quote cache and strictly local mark-to-market calculations."""
import difflib
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from agents import intelligence, market_prices
from agents.portfolio import normalize
from . import local_sources, store

FILE = "public_quotes.sqlite3"
DDL = """
CREATE TABLE IF NOT EXISTS quote (
 venue TEXT, symbol TEXT, currency TEXT, name TEXT, english TEXT, price TEXT,
 at TEXT, session TEXT, delay TEXT, feed TEXT, page INTEGER, seen TEXT,
 PRIMARY KEY (venue,symbol,currency));
CREATE TABLE IF NOT EXISTS source (
 feed TEXT PRIMARY KEY, attempt TEXT, success TEXT, status TEXT, next_page INTEGER);
CREATE TABLE IF NOT EXISTS quote_page_retry (feed TEXT PRIMARY KEY, page INTEGER NOT NULL);
"""
UPSERT = """
INSERT INTO quote VALUES (:venue,:symbol,:currency,:name,:english,:price,:at,:session,:delay,:feed,:page,:seen)
ON CONFLICT(venue,symbol,currency) DO UPDATE SET name=excluded.name,english=excluded.english,
 price=excluded.price,at=excluded.at,session=excluded.session,delay=excluded.delay,
 feed=excluded.feed,page=excluded.page,seen=excluded.seen WHERE excluded.at>quote.at OR (excluded.at=quote.at AND excluded.seen>=quote.seen)
"""


@contextmanager
def connection(package, *, write=False, account_history=False):
    name = "account_marks.sqlite3" if account_history else FILE
    path = package / ".local" / name if package is not None else None
    if path is None or (not write and not path.exists()):
        yield None
        return
    local_sources.secure_directory(path.parent)
    if write:
        fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDONLY, 0o600)
        os.close(fd)
    with local_sources.open_private(path), closing(sqlite3.connect(
            path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=5)) as con:
        con.row_factory = sqlite3.Row
        if write and not account_history:
            con.executescript(DDL)
        with con:
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield con


def refresh(package, fetcher=None, *, selected=None):
    selected = tuple(market_prices.LABELS if selected is None else selected)
    with connection(package, write=True) as db:
        cursors = {r["feed"]: r["next_page"] for r in db.execute("SELECT * FROM source")}
        retry_pages = dict(db.execute("SELECT feed,page FROM quote_page_retry"))
    attempt = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    options = {"selected": selected}
    if fetcher:
        options["fetcher"] = fetcher
    results = market_prices.collect(cursors, **options)
    states = {}
    with connection(package, write=True) as db:
        for feed in selected:
            samples = [r for r in results if r[0] == feed]
            issues, next_page = ([] if samples else ["원천 응답 누락"]), cursors.get(feed, 1)
            retry_page = None
            last_receipt = None
            total_pages = next((r[2] for r in samples if r[2]), None)
            for _, page, pages, rows, status in samples:
                received = len(rows)
                rows = [dict(r, feed=feed, page=page) for r in rows
                        if datetime.fromisoformat(r["at"]) <= datetime.fromisoformat(r["seen"]) + timedelta(minutes=2)]
                if rows and len(rows) != received:
                    issues.append("일부 기준시각 오류")
                if rows:
                    db.executemany(UPSERT, rows)
                    from . import price_history
                    price_history.listing_openings(db, rows, market_prices.origin(feed,page))
                    received_at = max(r["seen"] for r in rows)
                    last_receipt = max(last_receipt or received_at, received_at)
                    if status != "수집 완료":
                        issues.append(status)
                    if feed == "etf":
                        next_page = 1 if page >= pages else page + 1
                    elif pages == 1:
                        next_page = 1
                    elif page > 1:
                        next_page = 2 if page >= pages else page + 1
                    elif next_page <= 1 or next_page > pages:
                        next_page = 2
                else:
                    issues.append(status if status != "수집 완료" else "기준시각 오류")
                if (feed == "etf" or page > 1) and (status != "수집 완료" or not rows or len(rows) != received):
                    # Repeat the same failed page once. A permanently bad row
                    # must not prevent the rest of the listing from rotating.
                    if retry_pages.get(feed) != page and retry_page is None:
                        retry_page = page
                    elif total_pages:
                        next_page = page + 1 if page < total_pages else (1 if feed == "etf" or total_pages == 1 else 2)
            if retry_page is not None:
                next_page = retry_page
            status = ("일부 실패 · " if last_receipt else "") + ", ".join(dict.fromkeys(issues)) if issues else "수집 완료"
            states[feed] = status
            current = db.execute("""INSERT INTO source VALUES (?,?,?,?,?) ON CONFLICT(feed) DO UPDATE SET
                       attempt=excluded.attempt, success=coalesce(excluded.success,source.success),
                       status=excluded.status,next_page=excluded.next_page WHERE excluded.attempt>=source.attempt""",
                       (feed, attempt, last_receipt, status, next_page))
            if current.rowcount:
                db.execute("DELETE FROM quote_page_retry WHERE feed=?", (feed,))
                if retry_page is not None:
                    db.execute("INSERT INTO quote_page_retry VALUES (?,?)", (feed, retry_page))
            elif last_receipt:
                db.execute("UPDATE source SET success=? WHERE feed=? AND coalesce(success,'')<?", (last_receipt, feed, last_receipt))
    return states


def refresh_token_prices(package, fetcher=None):
    from agents import analyst_feeds
    name = "kraken_x"
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    try:
        raw = (fetcher or analyst_feeds.fetch)({"kind":"quotes","url":market_prices.endpoint(name)})
        quotes,_ = market_prices.parse(name,raw)
        stamp_received = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        status = "수집 완료"
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError):
        quotes,status = [],"공개 시세 연결 실패"
    with connection(package,write=True) as db:
        db.executemany(UPSERT,[dict(r,feed=name,page=1,seen=stamp_received) for r in quotes])
        db.execute("""INSERT INTO source VALUES (?,?,?,?,1) ON CONFLICT(feed) DO UPDATE SET
                   attempt=excluded.attempt,success=coalesce(excluded.success,source.success),
                   status=excluded.status WHERE excluded.attempt>=source.attempt""",
                   (name,stamp,stamp_received if quotes else None,status))


def run_stream(package, feed, stopped):
    def save(source, rows, status):
        now = datetime.now(timezone.utc)
        at = now.isoformat(timespec="milliseconds")
        valid = [dict(row, feed=source, page=1, seen=at) for row in rows
                 if datetime.fromisoformat(row["at"]) <= now + timedelta(seconds=30)]
        if rows and not valid:
            status = "기준시각 오류"
        with connection(package, write=True) as db:
            db.executemany(UPSERT, valid)
            db.execute("""INSERT INTO source VALUES (?,?,?,?,1) ON CONFLICT(feed) DO UPDATE SET
                       attempt=excluded.attempt,success=coalesce(excluded.success,source.success),
                       status=excluded.status WHERE excluded.attempt>=source.attempt""",
                       (source, at, at if valid else None, status))
    market_prices.stream(feed, stopped, save)


def recent_successes(package, *, now=None):
    """Return receipts for successful polls inside the existing on-demand freshness window."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=4)
    fresh = {}
    with connection(package) as db:
        if db is not None:
            for row in db.execute("SELECT feed,attempt,success FROM source WHERE status='수집 완료' AND success IS NOT NULL"):
                try:
                    attempt = datetime.fromisoformat(row["attempt"])
                    received = datetime.fromisoformat(row["success"])
                    if cutoff <= received <= now and attempt <= received:
                        fresh[row["feed"]] = row["success"]
                except (TypeError, ValueError):
                    continue
    return fresh


def refresh_due(package, *, now=None):
    """Refresh each missing, failed or expired public feed for an on-demand review."""
    fresh = recent_successes(package, now=now)
    due = [feed for feed in market_prices.LABELS if feed not in fresh]
    return refresh(package, selected=due) if due else {}


KRX_REGULAR_CLOSE = (15, 30)


def regular_close(book, quote):
    """국내 시세가 정규장 밖(15:30 이후·개장 전·주말)에 받은 값이면 그 거래일 정규장 종가 (가격, 날짜). 아니면 None.

    네이버 시세 목록의 closePrice는 정규장이 끝나면 넥스트레이드 시간외 체결가(20:00 마감)로 바뀐다.
    2026-12-04 대형주 5종목에서 현재가가 정규장 종가와 달라 오늘 등락률이 정규장 전일 종가와 섞였다.
    정규장 일봉(price_bar, 거래소 종가와 일치 확인)이 있을 때만 바꾸고, 없으면 받은 값을 그대로 둔다.
    장중(09:00~15:30)에는 사용자 결정(2026-12-05)에 따라 네이버 통합가(거래소+넥스트레이드)를 그대로 쓴다.
    오늘 등락은 어느 때나 거래소 정규장 전일 종가 대비이며, 네이버 화면의 등락률과 같은 기준이다.
    """
    lookup = getattr(book, "regular_bars", None)
    if lookup is None or quote.get("venue") != "KRX":
        return None
    local = datetime.fromisoformat(quote["at"]).astimezone(intelligence.KST)
    if local.weekday() < 5 and time(9, 0) <= local.time() < time(*KRX_REGULAR_CLOSE):
        return None
    after_close = local.weekday() < 5 and local.time() >= time(*KRX_REGULAR_CLOSE)
    today = local.date().isoformat()
    bars = [(day, close) for day, close in lookup((quote["venue"], quote["symbol"], quote["currency"]))
            if (day <= today if after_close else day < today)]
    if not bars:
        return None
    day, close = max(bars)
    if after_close and day != today:
        return None             # 오늘 정규장 일봉이 아직 없다
    return Decimal(str(close)), day


class QuoteBook:
    def __init__(self, rows=(), sources=()):
        self.regular_bars = None
        self.sources = {r["feed"]: dict(r) for r in sources}
        self.index = {}
        self.compact_names = {}
        self.rows_by_venue = {}
        self.fx = None
        self.usdt_usd = None
        self.latest_market_at = {}
        latest = {}
        versions = {}
        for record in rows:
            row = dict(record)
            identity = (row["venue"], row["symbol"], row["currency"])
            # Re-observations can correct the price without changing market time.
            at = datetime.fromisoformat(row["at"])
            received = datetime.fromisoformat(row["seen"]) if row.get("seen") else datetime.min.replace(tzinfo=timezone.utc)
            version = (at, received)
            if identity not in versions or version > versions[identity]:
                latest[identity] = row
                versions[identity] = version
        for row in latest.values():
            if row["venue"] == "fx":
                if (row["symbol"], row["currency"]) == ("USD/KRW", "KRW"):
                    self.fx = row
                elif (row["symbol"], row["currency"]) == ("USDT/USD", "USD"):
                    self.usdt_usd = row
                continue
            venue = row["venue"]
            self.rows_by_venue.setdefault(venue, []).append(row)
            if venue in ("KRX", *market_prices.AMERICA):
                when = datetime.fromisoformat(row["at"])
                self.latest_market_at[venue] = max(when, self.latest_market_at.get(venue, when))
            for key in {normalize(row[k]) for k in ("symbol", "name", "english") if row.get(k)}:
                self.index.setdefault(key, []).append(row)
            for key in {normalize(row[k]).replace(" ","") for k in ("name","english") if row.get(k)}:
                self.compact_names.setdefault(key,[]).append(row)

    def rate_for(self, target_ccy, quote_ccy):
        if (target_ccy, quote_ccy) == ("KRW", "USD"):
            return self.fx, "fx"
        if (target_ccy, quote_ccy) == ("USD", "USDT"):
            return self.usdt_usd, "usdt_usd"
        return None, None

    def match(self, provider, symbol, currency, tags=()):
        if "invalid:workbook" in tags:
            return None
        direct = {t for t in tags if t.startswith(("stock:KR:", "stock:US:", "token:XT:"))}
        if not direct and any(t.startswith("underlying:") for t in tags):
            return None
        if len(direct) > 1:
            return None
        if direct:
            kind, market, identifier = direct.pop().split(":", 2)
            venues = {"KR": {"KRX"}, "US": set(market_prices.AMERICA), "XT": {"KRAKEN_X"}}[market]
            rows = [r for r in self.index.get(normalize(identifier), []) if r["venue"] in venues
                    and normalize(r["symbol"]) == normalize(identifier) and (r["currency"] == currency
                    or (currency, r["currency"]) == ("KRW", "USD"))]
            return rows[0] if len(rows) == 1 else None
        key = normalize(symbol)
        prefix = key[:3] if key.startswith(("us-", "kr-")) and provider not in store.CRYPTO else ""
        rows = self.index.get(key[len(prefix):], [])
        if not rows and provider not in store.CRYPTO:
            rows = self.compact_names.get(key[len(prefix):].replace(" ",""),[])
        venues = {provider} if provider in store.CRYPTO else {*market_prices.AMERICA, "KRX"}
        if prefix:
            venues &= {"KRX"} if prefix == "kr-" else set(market_prices.AMERICA)
        eligible = [r for r in rows if r["venue"] in venues and
                    (r["currency"] == currency or (currency, r["currency"]) == ("KRW", "USD")
                     or (r["venue"] == "binance" and (currency, r["currency"]) == ("USD", "USDT")))]
        return eligible[0] if len(eligible) == 1 else None


def suggest_identifiers(book, provider, symbol, currency):
    """Return read-only candidate stock:KR / stock:US tags for unmatched broker rows."""
    if book is None or provider in store.CRYPTO or symbol.upper() == currency:
        return []
    target = normalize(symbol).replace(" ", "")
    if len(target) < 2:
        return []
    venues = ("KRX", *market_prices.AMERICA)
    scored = []
    for venue in venues:
        prefix = "stock:KR:" if venue == "KRX" else "stock:US:"
        for r in book.rows_by_venue.get(venue, ()):
            if not (r["currency"] == currency or (currency, r["currency"]) == ("KRW", "USD")):
                continue
            for label in (r.get("name") or "", r.get("english") or ""):
                cand = normalize(label).replace(" ", "")
                if not cand:
                    continue
                ratio = difflib.SequenceMatcher(None, target, cand).ratio()
                if ratio >= 0.86:
                    scored.append((ratio, prefix + r["symbol"], r.get("name") or r["symbol"]))
                    break
    scored.sort(key=lambda x: (-x[0], x[1]))
    seen = set()
    out = []
    for _, tag, label in scored:
        if tag not in seen:
            seen.add(tag)
            out.append((tag, label))
        if len(out) == 3:
            break
    return out


def read(package):
    with connection(package) as db:
        rows = list(db.execute("SELECT * FROM quote")) if db is not None else []
        sources = list(db.execute("SELECT * FROM source")) if db is not None else []
    captures = intelligence.private_json(package, intelligence.CAPTURE_FILE, {})
    for source in ("upbit", "upbit_sample", "FX_USDKRW"):
        for item in captures.get(source, {}).get("items", []):
            is_fx = source == "FX_USDKRW"
            value = item["value"].split()[0].replace(",", "")
            rows.append(dict(venue="fx" if is_fx else "upbit", symbol="USD/KRW" if is_fx else item["title"],
                             name="", english="", currency="KRW", price=value, at=item["as_of"], session="",
                             feed="fx" if is_fx else source, page=1, delay="", seen=captures[source].get("collected"), manual=True))
    book = QuoteBook(rows, sources)
    book.tags = intelligence.private_json(package, intelligence.NOTES, {}).get("tags", {})
    book.regular_bars = lambda key: _regular_bars(package, key)
    return book


def _regular_bars(package, key):
    """정규장 일봉 [(날짜, 종가)] 최근 10개. 보유 종목 평가 때만 종목별로 읽는다."""
    from . import price_history
    try:
        with connection(package) as db:
            rows, _ = price_history.series(db, tuple(key))
    except (sqlite3.Error, OSError, ValueError):
        return []
    return [(r["day"], r["closing"]) for r in rows[-10:]]


def recent_receipt(source, now, window=timedelta(minutes=5)):
    status = source.get("status", "")
    if status != "수집 완료" and not status.startswith("일부 실패 · "):
        return False
    try:
        received = datetime.fromisoformat(source["success"])
        return now - window <= received <= now and (
            not source.get("attempt") or datetime.fromisoformat(source["attempt"]) <= received)
    except (KeyError, TypeError, ValueError):
        return False


def quote_state(book, quote, now):
    at = datetime.fromisoformat(quote["at"])
    venue = quote["venue"]
    if quote["session"] in ("HALT", "SUSPENDED", "TRADING_HALT"):
        return "거래 정지 · 마지막 시세"
    if quote["session"] in ("CLOSE", "CLOSED", "END"):
        if venue not in book.latest_market_at:
            return "종가"
        from .discovery import price_window
        from .market_review import SCHEDULED_CLOSURES
        market = "KR" if venue == "KRX" else "US"
        zone = ZoneInfo("Asia/Seoul" if market == "KR" else "America/New_York")
        day = at.astimezone(zone).date().isoformat()
        year = str(now.astimezone(zone).year)
        if not any(d.startswith(year) for d in SCHEDULED_CLOSURES[market]):
            if day < book.latest_market_at[venue].astimezone(zone).date().isoformat():
                return "종가 · 시장 최신 관측일보다 지연"
            return "종가 · 거래일 달력 확인 전"
        completed, intraday = price_window(market, now)
        if day < completed:
            return "종가 · 최근 완료 거래일보다 지연"
        if intraday and day < intraday:
            return "직전 종가 · 당일 장중 시세 대기"
        if day == completed:
            return "종가 · 최근 완료 거래일"
        return "종가 · 원천 마감 표시"
    window = timedelta(minutes=3)
    if now - at <= window:
        return "시세 반영"
    seen = datetime.fromisoformat(quote["seen"]) if quote.get("seen") else None
    if seen and now - window <= seen <= now:
        age_minutes = int((now - at).total_seconds() // 60)
        return f"최근 수신 · 가격 기준 {age_minutes}분 전"
    source = book.sources.get(quote["feed"], {})
    if (quote["feed"] in (*market_prices.KOREA, *market_prices.AMERICA, "etf")
            and seen and recent_receipt(source, now)):
        age_minutes = int((now - seen).total_seconds() // 60)
        return f"시장 목록 수신 중 · 종목 수신 {age_minutes}분 전"
    return "시세 수신 지연"


def mark_account(book, provider, rows, pnl, balance_at, account=None, identifiers=None, *, now=None):
    # Multiple workbook lots share one market price; costs stay in their original valuation currency.
    now = now or datetime.now(timezone.utc)
    groups = {}
    with localcontext() as ctx:
        ctx.prec = 100
        for symbol, currency, quantity, value, *_ in rows:
            key = (symbol, currency)
            qty, baseline = groups.get(key, (Decimal(0), Decimal(0)))
            groups[key] = (qty + Decimal(quantity),
                           baseline + Decimal(value) if baseline is not None and value is not None else None)
        marked = []
        for (symbol, currency), (qty, baseline) in sorted(groups.items()):
            if not qty:
                continue
            pid = intelligence.position_id(provider, account, symbol, currency) if account else None
            direct = set(getattr(book,"tags",{}).get(pid,()))
            direct.update((identifiers or {}).get((symbol,currency),()))
            quote = book.match(provider, symbol, currency, direct)
            value, gain = baseline, pnl.get((symbol, currency))
            cost = baseline - gain if baseline is not None and gain is not None else None
            state, price, at, fx_at, regular = "시세 미연결", None, None, None, None
            fx_row, fx_feed = None, None
            if symbol.upper() == currency:
                state = "통화 잔액"
            elif provider == "binance" and (symbol.upper(), currency) == ("USDT", "USD"):
                fx_row, fx_feed = book.rate_for("USD", "USDT")
                if fx_row and datetime.fromisoformat(fx_row["at"]) >= datetime.fromisoformat(balance_at):
                    at = fx_row["at"]
                    fx_at = fx_row["at"]
                    price = Decimal(fx_row["price"])
                    value = qty * price
                    gain = value - cost if cost is not None else None
                    state = "통화 잔액 · USDT/USD 환산"
                else:
                    state = "환율 미확인"
            elif quote:
                at = quote["at"]
                price = Decimal(quote["price"])
                state = "시세 반영"
                regular = regular_close(book, quote)
                if regular is not None:
                    price = regular[0]
                if datetime.fromisoformat(at) < datetime.fromisoformat(balance_at):
                    price, state = None, "원장보다 이전 시세"
                elif quote["currency"] != currency:
                    fx_row, fx_feed = book.rate_for(currency, quote["currency"])
                    if fx_row and abs(datetime.fromisoformat(at) - datetime.fromisoformat(fx_row["at"])) <= timedelta(days=4):
                        price *= Decimal(fx_row["price"])
                        fx_at = fx_row["at"]
                    else:
                        price, state = None, "환율 미확인"
                if price is not None:
                    value = qty * price
                    gain = value - cost if cost is not None else None
                    state = quote_state(book, quote, now)
                    if regular is not None:
                        state += f" · {regular[1][5:].replace('-', '.')} 정규장 종가(시간외 체결가 제외)"
                    if quote["venue"] == "KRAKEN_X":
                        state += " · Kraken 토큰 자체 가격 · 조회시각 기준"
                    source = book.sources.get(quote["feed"], {})
                    if quote.get("manual"):
                        state += " · 원문 확인분"
                    elif source.get("status") != "수집 완료" and not (
                            recent_receipt(source, now) and quote.get("seen") and
                            (source.get("attempt") or source["success"]) <= quote["seen"] <= source["success"]):
                        state += " · 저장값"
                    if fx_at and now - datetime.fromisoformat(fx_at) > timedelta(days=1):
                        state += " · 환율 최신 여부 미확인"
                    if fx_at and fx_row and fx_row.get("manual"):
                        state += " · 원문 확인 환율"
                    elif fx_at and fx_feed and book.sources.get(fx_feed, {}).get("status") != "수집 완료":
                        state += " · 저장 환율"
            marked.append(dict(symbol=symbol, currency=currency, qty=store.fixed(qty), value=value, gain=gain,
                               rate=100*gain/cost if gain is not None and cost and cost > 0 else None,
                               change=value-baseline if price is not None and baseline is not None else None,
                               price=price, at=at, fx_at=fx_at, state=state,
                               seen=quote.get("seen") if quote else None,
                               fx_seen=fx_row.get("seen") if fx_at and fx_row else None,
                               market_price=(format(regular[0], "f") if quote and regular is not None else quote["price"] if quote else None),
                               market_currency=quote["currency"] if quote else None,
                               direct_ids=tuple(t for t in direct if t.startswith(("stock:US:", "stock:KR:", "token:XT:"))),
                               instrument=(quote["venue"],quote["symbol"],quote["currency"]) if quote else None,
                               feed=quote["feed"] if quote else None, page=quote["page"] if quote else 1,
                               delay=quote["delay"] if quote else ""))
        rows = [(m["symbol"], m["currency"], m["qty"], m["value"]) for m in marked]
        for mark, holding in zip(marked, store.weighted_view(rows, balance_at)["holdings"]):
            mark["weight_pct"] = holding["weight_pct"]
        return marked
