"""Public corporate and trading-hours observations for the market batch."""
import json
import re
import sqlite3
from datetime import date, datetime, time, timedelta
from html import escape
from http.client import HTTPException
from html.parser import HTMLParser
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from agents import intelligence as intel

FILE = "market_events.json"
REUSE = timedelta(minutes=30)
LOOKBACK = timedelta(days=14)
BENCHMARK = "https://query1.finance.yahoo.com/v8/finance/chart/TSLA?range=1y&interval=1d"
FORMS = {"8-K", "8-K/A", "NT 10-Q", "10-Q"}
ISSUERS = {"NVDA": "1045810", "TSLA": "1318605", "SPCX": "1181412"}
NASDAQ = "https://www.nasdaq.com/23-5-trading"
ARCA = "https://www.nyse.com/publicdocs/nyse/markets/nyse-arca/rule-interpretations/2026/Extended_Hours_Trading_%28Arca_Equities%29_%2811.10.2026%29.pdf"
HOUSE = "https://chinaselectcommittee.house.gov/media/press-releases"
EDGAR = "https://www.sec.gov"
SOURCES = {
    **{issuer: ("sec_submissions", f"https://data.sec.gov/submissions/CIK{cik.zfill(10)}.json")
       for issuer, cik in ISSUERS.items()},
    "미 하원": ("html", HOUSE),
    "Nasdaq": ("html", NASDAQ),
    "NYSE Arca": ("html", "https://www.nyse.com/trade/equities/extended-hours-trading"),
}
# 원문을 검토해 등록한 사건. 수집 장애가 이 기록의 출처나 확인 수준을 바꾸지 않는다.
REVIEWED = (
    ("통제·수출", "NVDA 10-Q 지연 및 재무보고 내부통제 취약점 공시",
     "2026-12-04T21:45:13+00:00",
     EDGAR + "/Archives/edgar/data/1045810/000104581026000095/q3fy27nt10-q.htm"),
    ("통제·수출", "미 하원, NVIDIA 법무총괄 증언 녹취 공개",
     "2026-12-07",
     HOUSE + "/chairmen-moolenaar-and-mast-release-complete-transcript-of-nvidia-general-counsel-tim-teter-s-transcribed-interview"),
    ("합병", "Tesla·SpaceX 합병 협상 종료 공시",
     "2026-12-07T11:45:20+00:00",
     EDGAR + "/Archives/edgar/data/1318605/000162828026077532/tsla-20261207.htm"),
    ("거래시간", "Nasdaq Stock Market·NYSE Arca 23시간 거래 개시",
     "2026-12-07T02:00:00+00:00", ARCA),
)


class Page(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.parts = []
        self.links = []
        self.href = None
        self.label = []
        self.ignored = None
        self.feed(content.decode("utf-8", errors="replace"))

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.ignored = tag
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_endtag(self, tag):
        if tag == self.ignored:
            self.ignored = None
        if tag == "a" and self.href:
            self.links.append((self.href, " ".join(self.label)))
            self.href = None

    def handle_data(self, data):
        if not self.ignored and data.strip():
            self.parts.append(data.strip())
            if self.href:
                self.label.append(data.strip())

    @property
    def text(self):
        return " ".join(" ".join(self.parts).split())


def _reviewed_time(value):
    if len(value) == 10:
        return datetime.combine(datetime.fromisoformat(value).date(), time.max, ZoneInfo("America/New_York"))
    return datetime.fromisoformat(value)


def _filings(issuer, raw, now):
    data = json.loads(raw)
    cik = ISSUERS[issuer]
    if int(data["cik"]) != int(cik):
        raise ValueError("EDGAR issuer")
    recent = data["filings"]["recent"]
    columns = [recent[key] for key in ("form", "acceptanceDateTime", "accessionNumber", "primaryDocument", "items")]
    if any(not isinstance(col, list) or len(col) != len(columns[0]) for col in columns):
        raise ValueError("EDGAR columns")
    out = []
    for form, stamp, accession, document, items in zip(*columns):
        if form not in FORMS:
            continue
        at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if at.tzinfo is None:
            raise ValueError("EDGAR acceptance time")
        if not now - LOOKBACK <= at <= now:
            continue
        item_codes = {part.strip() for part in items.split(",")}
        if form.startswith("8-K"):
            relevant = {"4.02", "8.01"} if issuer == "NVDA" else {"1.01", "1.02", "8.01"}
            if not relevant.intersection(item_codes):
                continue
        if not (re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
                and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.html?", document)):
            raise ValueError("EDGAR filing link")
        category = "통제·수출" if issuer == "NVDA" else "합병"
        url = f"{EDGAR}/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}"
        official = form == "NT 10-Q" or (issuer == "NVDA" and "4.02" in item_codes)
        label = "공식 접수 확인" if official else "원문 검토 대기"
        title = f"{issuer} {form} 접수"
        if form == "NT 10-Q":
            title += " · 분기보고서 제출 지연 통지"
        elif official:
            title += " · 기존 재무제표·감사보고서 신뢰 관련 Item 4.02"
        out.append(dict(category=category, title=title, url=url, at=at.isoformat(), level=label))
    return out


def _pages(name, origin, raw):
    page = Page(raw)
    if name == "미 하원":
        if "press releases" not in page.text.lower():
            raise ValueError("House news index")
        return [dict(category="통제·수출", title=" ".join(title.split())[:220], url=urljoin(origin, href),
                     at=None, level="원문 검토 대기")
                for href, title in page.links
                if href.startswith("/media/press-releases/") and re.search(r"\b(NVIDIA|Jensen Huang)\b", title, re.I)]
    if not re.search(r"23 hours|23.hour|23/5|overnight trading session", page.text, re.I):
        raise ValueError("trading hours notice")
    return [dict(category="거래시간", title=f"{name} 거래시간 공식 안내", url=origin,
                 at=None, level="공식 안내 수신")]


def read(package):
    return intel.private_json(package, FILE, {})


def collect(package, *, fresh=False, fetch=None, clock=None):
    """Refresh isolated fixed public sources. Account data is never an input."""
    fetch = fetch or intel.feeds.fetch
    clock = clock or (lambda: datetime.now(intel.KST))
    previous = read(package)
    updates = {}
    for name, (kind, url) in SOURCES.items():
        now = clock()
        old = previous.get(name, {})
        if (not fresh and old.get("status") == "수신" and old.get("success")
                and timedelta(0) <= now - datetime.fromisoformat(old["success"]) <= REUSE):
            continue
        try:
            raw = fetch({"kind": kind, "url": url})
            rows = _filings(name, raw, now) if kind == "sec_submissions" else _pages(name, url, raw)
            stamp = clock().isoformat()
            first_seen = {row["url"]: row.get("first_seen") for row in old.get("rows", ())}
            for row in rows:
                row["first_seen"] = first_seen.get(row["url"]) or stamp
            updates[name] = dict(attempt=stamp, success=stamp, status="수신", rows=rows)
        except (OSError, ValueError, TypeError, KeyError, HTTPException) as exc:
            updates[name] = dict(attempt=clock().isoformat(), status="미수신", error=type(exc).__name__)

    def merge(saved):
        for name, update in updates.items():
            old = saved.get(name, {})
            if not old.get("attempt") or datetime.fromisoformat(update["attempt"]) >= datetime.fromisoformat(old["attempt"]):
                saved[name] = {**old, **update} if update["status"] != "수신" else update
        return saved

    if updates:
        intel.update_json(package, FILE, {}, merge)
    saved = read(package) if updates else previous
    return {name: saved.get(name, {}).get("status", "미수신") for name in SOURCES}


def refresh_benchmark(package, day, *, now=None, fetch=None):
    """Fetch the fixed public TSLA benchmark if the completed day is missing."""
    from .crash_risk import _default_get, _yahoo_closes

    now = now or datetime.now(intel.KST)
    old = read(package).get("TSLA 일봉", {})
    target = old.get("day")
    if target and target >= day and old.get("points"):
        return "기준일 저장본"
    try:
        points = _yahoo_closes("TSLA", BENCHMARK, date.fromisoformat(day), now, fetch or _default_get)
        if len(points) < 200 or points[-1][0] != day:
            return "완료 일봉 미확인"
    except (OSError, ValueError, TypeError, KeyError, IndexError, HTTPException):
        return "완료 일봉 미수신"

    def save(saved):
        if saved.get("TSLA 일봉", {}).get("day", "") <= day:
            saved["TSLA 일봉"] = dict(day=day, points=points, success=now.isoformat(), url=BENCHMARK)
        return saved

    intel.update_json(package, FILE, {}, save)
    return "수신"


RULES = {
    "통제·수출": ("SOXX", "10-Q·출하 재검토 및 공식 규제 조치를 확인하고 반도체 노출을 재점검"),
    "합병": ("TSLA", "새 8-K나 실적 공시로 지분 조건·현금흐름 가정이 바뀔 때 재평가"),
    "거래시간": ("", "세션별 거래량·스프레드 및 증권사 지원을 확인한 후 야간 호가 활용 범위를 검토"),
}


def assess(package, days, now):
    """Return rule-based research priorities from current public evidence and completed bars."""
    from . import live_valuation, price_history
    from .risk_stage import macro_series

    saved = read(package)
    series = macro_series(package)
    with live_valuation.connection(package) as db:
        bars = (price_history.series(db, ("NASDAQ", "TSLA", "USD"))[0]
                if db is not None else [])
        local_bars = [(row["day"], float(row["closing"])) for row in bars
                  if row["day"] <= days.get("US", "") and row["closing"] is not None]
    fetched = saved.get("TSLA 일봉", {})
    public_bars = (fetched["points"] if fetched.get("day") == days.get("US")
                   and fetched.get("success") and datetime.fromisoformat(fetched["success"]) <= now else [])
    series["TSLA"] = public_bars if len(public_bars) >= 200 else local_bars
    rows = {}
    for name in SOURCES:
        receipt = saved.get(name, {})
        for row in receipt.get("rows", ()):
            if row["at"] and not now - LOOKBACK <= datetime.fromisoformat(row["at"]) <= now:
                continue
            observed = row.get("first_seen") if name == "미 하원" else receipt.get("success")
            if not observed or not now - LOOKBACK <= datetime.fromisoformat(observed) <= now:
                continue
            rows[row["url"]] = dict(row, received=observed)
    for category, title, at, url in REVIEWED:
        if now - LOOKBACK <= _reviewed_time(at) <= now:
            rows[url] = dict(category=category, title=title, at=at, url=url, level="검토한 공식 원문")
    reviews = {}
    for category, (benchmark, condition) in RULES.items():
        related = [row for row in rows.values() if row["category"] == category]
        bars = series.get(benchmark, ())
        gap = None
        if benchmark and len(bars) >= 200 and bars[-1][0] == days.get("US"):
            average = sum(p for _, p in bars[-200:]) / 200
            if average > 0:
                gap = round((bars[-1][1] / average - 1) * 100, 1)
        confirmed = any(row["level"] in ("검토한 공식 원문", "공식 접수 확인") for row in related)
        priority = ("우선 재점검" if confirmed and gap is not None and gap < 0 else
                    "검토" if confirmed else "원문 검토 대기" if related else "자료 대기")
        if category == "거래시간" and related:
            priority = "체결 여건 검토"
        reviews[category] = dict(priority=priority, benchmark=benchmark, ma200_gap_pct=gap, condition=condition)
    return reviews, sorted(rows.values(), key=lambda row: row.get("at") or row.get("received", ""), reverse=True)


def local_matches(directory, package):
    """Count identified holding rows for the public watchlist entirely on this machine."""
    from agents.portfolio import portfolio_accounts
    from . import instruments, live_valuation, store

    try:
        accounts = portfolio_accounts(directory, package, quote_book=live_valuation.read(package))
        if not accounts:
            return None
        counts = dict(checked=0, direct=0, unidentified=0)
        for account in accounts:
            for mark in account.get("marks", ()):
                name = mark["symbol"]
                if store.fiat_cash(name, mark.get("currency")):
                    continue
                counts["checked"] += 1
                instrument = mark.get("instrument")
                direct_ids = mark.get("direct_ids", ())
                codes = {name.upper(), *(tag.rsplit(":", 1)[-1].upper() for tag in direct_ids)}
                if instrument:
                    codes.add(instrument[1].upper())
                profile = instruments.lookup(*sorted(codes))
                if profile["underlying"]:
                    codes.add(profile["underlying"])
                codes.update(code[:-1] for code in tuple(codes)
                             if code[-1:] in ("X", "B") and code[:-1] in ISSUERS)
                counts["direct"] += bool(codes.intersection(ISSUERS))
                counts["unidentified"] += not instrument and not direct_ids
        return counts
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return None


def panel(package, days, now, local=None):
    try:
        reviews, rows = assess(package, days, now)
        saved = read(package)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return '<section id="market-events"><h2>공개 이벤트와 전략 점검</h2><p>자료를 읽을 수 없습니다.</p></section>'
    out = ['<section id="market-events" data-watch><h2>공개 이벤트와 전략 점검</h2>']
    if local is not None:
        out.append(f'<p>배치 기준 로컬 대조 {local["checked"]}행 · 직접 일치 {local["direct"]}행 '
                   f'· 상품 식별 미확인 {local["unidentified"]}행 · ETF 구성 비중 제외</p>')
    else:
        out.append("<p>배치 기준 로컬 보유 대조 자료 대기</p>")
    for category, row in reviews.items():
        gap = row["ma200_gap_pct"]
        trend = f' · {row["benchmark"]} 200일선 대비 {gap:+.1f}%' if gap is not None else (
            f' · {row["benchmark"]} 완료 일봉 판정 대기' if row["benchmark"] else "")
        out.append(f'<p><b>{escape(category)} · {escape(row["priority"])}</b>'
                   f'{escape(trend)} · {escape(row["condition"])}</p>')
        relevant = [event for event in rows if event["category"] == category]
        selected = sorted(relevant, key=lambda event: event["level"] != "검토한 공식 원문")[:4]
        if selected:
            out.append("<ul>")
            for event in selected:
                stamp = event.get("at") or event.get("received")
                label = "기준" if event.get("at") else "수신"
                when = stamp + " 미국 공시일" if stamp and len(stamp) == 10 else (
                    datetime.fromisoformat(stamp).astimezone(intel.KST).strftime("%m.%d %H:%M KST")
                    if stamp else "미확인")
                out.append(f'<li><a href="{escape(event["url"])}">{escape(event["title"])}</a> '
                           f'<small>{escape(event["level"])} · {label} {when}</small></li>')
            out.append("</ul>")
    out.append("<details><summary>원천 수신 상태</summary><ul>")
    for name in SOURCES:
        receipt = saved.get(name, {})
        success = receipt.get("success")
        when = datetime.fromisoformat(success).astimezone(intel.KST).strftime("%m.%d %H:%M KST") if success else "없음"
        out.append(f'<li>{escape(name)} · {escape(receipt.get("status", "미수집"))} · 마지막 성공 {when}</li>')
    out.append("</ul></details></section>")
    return "".join(out)
