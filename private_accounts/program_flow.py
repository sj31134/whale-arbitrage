"""국내 프로그램 비차익 매매와 같은 거래일 시장 전체의 관찰용 통계."""
import csv
import io
import json
import re
from datetime import date, datetime, timedelta
from http.client import HTTPException

from agents import analyst_feeds, intelligence as intel, market_anomalies, market_prices
from . import market_review

ARCHIVE = "program_flow_daily.json"
SUMMARY = "program_flow_summary.json"
INDEX = "https://aikstockdata.com/data/public/index.json"
CSV = "https://aikstockdata.com/data/public/daily/quotes_{}.csv"
VENUES = market_prices.KOREA
MIN_HISTORY = 60


def market_totals(raw, day):
    """같은 날짜의 전체 주식 CSV 한 장. 단위는 원, 등락은 전일 대비."""
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    fields = {"basDt", "mrktCtg", "종목코드", "vs", "trPrc"}
    if not fields.issubset(rows.fieldnames or ()):
        raise ValueError("시장 CSV 열 확인")
    totals = {v: dict(turnover=0, up=0, down=0, flat=0) for v in VENUES}
    seen = set()
    for row in rows:
        if row["basDt"] != day.replace("-", ""):
            raise ValueError("시장 CSV 거래일 확인")
        venue = row["mrktCtg"]
        if venue == "KONEX":
            continue
        code = row["종목코드"]
        if venue not in totals or not re.fullmatch(r"[0-9A-Z]{6}", code) or code in seen:
            raise ValueError("시장 CSV 종목·중복 확인")
        seen.add(code)
        value, change = int(row["trPrc"]), int(row["vs"])
        if value < 0:
            raise ValueError("거래대금 단위 확인")
        totals[venue]["turnover"] += value
        side = "down" if change < 0 else "up" if change > 0 else "flat"
        totals[venue][side] += 1
    if any(t["turnover"] <= 0 for t in totals.values()):
        raise ValueError("시장 거래대금 누락")
    return totals


def confirmed_close(fetcher, venue, day):
    url = "https://markets.hankyung.com/indices/" + venue.lower()
    close = market_anomalies.hankyung_close(fetcher(dict(kind="quotes", url=url)), venue, day)
    if close is None:
        return None
    # 지연·연장 거래일에 장중 15:30 스냅샷을 마감값으로 승격하지 않는다.
    url = f"https://m.stock.naver.com/api/index/{venue}/basic"
    index = json.loads(fetcher(dict(kind="quotes", url=url)))
    if index["itemCode"] != venue:
        raise ValueError("교차 확인 시장 불일치")
    if index["marketStatus"] not in ("CLOSE", "CLOSED", "END"):
        return None
    at = datetime.fromisoformat(index["localTradedAt"])
    if at.utcoffset() is None or at.astimezone(intel.KST).date().isoformat() != day:
        return None
    if close["observed"] is None:
        # 한경이 장 종료 표지만 줄 때는 교차 원천의 같은 날 마감 시각을 관측시각으로 쓴다.
        return dict(close, observed=at.astimezone(intel.KST).isoformat())
    if datetime.fromisoformat(close["observed"]) < at.replace(second=0, microsecond=0):
        return None
    return close


def _versions(series, value, stamp):
    # 정정된 값은 별도 수신 시각으로 쌓아 과거 회차를 재현한다.
    if not series or (stamp >= series[-1]["seen"] and series[-1]["value"] != value):
        series.append(dict(seen=stamp, value=value))


def _previous(day):
    d = date.fromisoformat(day) - timedelta(days=1)
    while not market_review.is_session_day("KR", d):
        d -= timedelta(days=1)
    return d.isoformat()


def observation(history, target, venue):
    latest = max((d for d, venues in history.items() if d <= target and venues.get(venue, {}).get("flow")
                  and (venues[venue].get("close") or venues[venue].get("market"))), default=None)
    if latest is None:
        return dict(state="자료 대기", count=0)
    # 시장 전체의 마감 집계와 미수신 종목이 있을 수 있는 CSV 표본을 섞지 않는다.
    basis = "close" if history[latest][venue].get("close") else "market"
    valid = {}
    for day, markets in sorted(history.items()):
        row = markets.get(venue, {})
        if day <= target and row.get("flow") and row.get(basis):
            net = row["flow"][-1]["value"]["net_million"] * 1_000_000
            m = row[basis][-1]["value"]
            count = m["up"] + m["down"] + m["flat"]
            valid[day] = (net, m["turnover"], m["down"] / count, m["up"] / count)
    day = max(valid)
    net, turnover, down, up = valid[day]
    ratio = net / turnover
    days = list(valid)
    past = [valid[d][0] / valid[d][1] for d in days[:-1][-250:]]
    prev = _previous(day)
    window = [day]
    while len(window) < 5 and _previous(window[-1]) in valid:
        window.append(_previous(window[-1]))
    week = None
    if len(window) == 5:
        week = 100 * sum(valid[d][0] for d in window) / sum(valid[d][1] for d in window)
    rank = None
    if day != target:
        state = "마감 자료 대기"
    elif basis == "market":
        state = "시세 표본만 수신"
    elif len(past) < MIN_HISTORY:
        state = "표본 축적 중"
    elif prev not in valid:
        state = "전일 자료 대기"
    else:
        rank = 100 * (sum(n < ratio for n in past) + .5 * past.count(ratio)) / len(past)
        if ratio < 0 and rank <= 5 and down > .5 and down > valid[prev][2]:
            state = "매도 압력 관찰"
        elif ratio > 0 and rank >= 95 and up > .5 and up > valid[prev][3]:
            state = "매수 우위 관찰"
        else:
            state = "특이 신호 없음"
    record = history[day][venue]
    seen = max(datetime.fromisoformat(record[key][-1]["seen"]) for key in ("flow", basis))
    return dict(state=state, day=day, seen=seen.astimezone(intel.KST).isoformat(), basis=basis, count=len(past), ratio=ratio*100, five_day=week,
                declining=down*100, percentile=rank)


def refresh(package, target, *, fetcher=analyst_feeds.fetch, clock=None, fresh=False):
    clock = clock or (lambda: datetime.now(intel.KST))
    feeds = intel.private_json(package, market_review.FILE, {}).get("feeds", {})
    read_at = clock().isoformat()
    flows = {}
    waiting = set()
    for venue in VENUES:
        feed = feeds.get("프로그램 " + venue, {})
        rows = [r for r in feed.get("rows", []) if r.get("category") == "비차익"
                and r.get("unit") == "백만원" and r.get("day") == target]
        if len(rows) != 1 or not feed.get("success"):
            waiting.add(venue)
            continue
        row = rows[0]
        for d, net in row.get("daily_net", {target: row["net"]}).items():
            if d <= target and market_review.is_session_day("KR", date.fromisoformat(d)):
                flows[d, venue] = (dict(net_million=net, source=row["source"]), read_at)
        if feed.get("status") != "확인":
            waiting.add(venue)
    previous = intel.private_json(package, ARCHIVE, {})
    history = previous.get("days", {})
    needed = {day for day, _ in flows}
    needed.update(d for d, venues in history.items() if d <= target and
                  any(row.get("flow") and not row.get("market") for row in venues.values()))
    markets = {}
    closes = {}
    errors = 0
    now = clock().astimezone(intel.KST)
    # 전일 지수 페이지는 다음 장 개장 때 바뀐다. 장중에는 전일 URL을 다시 읽지 않는다.
    can_read_close = (now.date().isoformat() == target or now.hour < 9
                      or not market_review.is_session_day("KR", now.date()))
    # 수급표 게시가 늦어도 다음 개장 전에 지수 마감 원문을 먼저 보관한다.
    for venue in VENUES if can_read_close else ():
        try:
            close = confirmed_close(fetcher, venue, target)
            received = clock().isoformat()
            if close and datetime.fromisoformat(close["observed"]) <= datetime.fromisoformat(received):
                closes[venue] = close, received
        except (KeyError, TypeError, ValueError, OSError, HTTPException):
            errors += 1
    if needed:
        try:
            catalog = json.loads(fetcher(dict(kind="quotes", url=INDEX)))["daily_archive"]["quotes_available_dates"]
            if not isinstance(catalog, list) or not all(isinstance(d, str) and re.fullmatch(r"\d{8}", d) for d in catalog):
                raise ValueError("시장 CSV 날짜 목록 확인")
            available = sorted(d for d in needed if d.replace("-", "") in catalog)
            due = [d for d in available if not history.get(d, {}).get(VENUES[0], {}).get("market")]
            # 최신 파일은 지연 반영·정정될 수 있다. 수동 전체 갱신은 최근 파일도 재대조한다.
            due = sorted(set(due) | set(available[-(5 if fresh else 1):]), reverse=True)[:10]
            for d in due:
                try:
                    raw = fetcher(dict(kind="quotes", url=CSV.format(d.replace("-", ""))))
                    markets[d] = market_totals(raw, d), clock().isoformat()
                except (KeyError, TypeError, ValueError, OSError, HTTPException):
                    errors += 1
        except (KeyError, ValueError, TypeError, OSError, HTTPException):
            errors += 1
    stamp = clock().isoformat()
    def merge(old):
        days = old.setdefault("days", {})
        for (d, v), (value, seen) in flows.items():
            _versions(days.setdefault(d, {}).setdefault(v, {}).setdefault("flow", []), value, seen)
        for v, (value, seen) in closes.items():
            _versions(days.setdefault(target, {}).setdefault(v, {}).setdefault("close", []), value, seen)
        for d, (values, seen) in markets.items():
            for v, value in values.items():
                _versions(days.setdefault(d, {}).setdefault(v, {}).setdefault("market", []), value, seen)
        return old
    intel.update_json(package, ARCHIVE, {}, merge)
    days = intel.private_json(package, ARCHIVE, {})["days"]
    rows = {v: observation(days, target, v) for v in VENUES}
    for v in waiting:
        rows[v]["state"] = "수급 수신 대기"
    if errors:
        for v, row in rows.items():
            if v not in closes:
                row["state"] = "원천 재확인"
    summary = dict(day=target, checked=stamp, venues=rows)
    intel.update_json(package, SUMMARY, {}, lambda old: summary if
                      (target, stamp) >= (old.get("day", ""), old.get("checked", "")) else old)
    return dict(matched=sum(r.get("day") == target for r in rows.values()), errors=errors)


def display(package, target):
    """홈은 작은 계산 결과만 읽는다. 원천이나 이력에 접근하지 않는다."""
    try:
        doc = intel.private_json(package, SUMMARY, {})
    except (OSError, ValueError):
        doc = {}
    rows = doc.get("venues") or {}
    if not rows:
        return "자료 대기", "첫 국내 마감 회차 후 확인", []
    states = [rows[v]["state"] for v in VENUES]
    if doc["day"] != target:
        title = "새 마감 자료 대기"
    elif all(s == states[0] for s in states):
        title = states[0]
    elif "매도 압력 관찰" in states and "매수 우위 관찰" in states:
        title = "두 시장 방향 엇갈림"
    elif "매도 압력 관찰" in states:
        title = ("코스피" if states[0] == "매도 압력 관찰" else "코스닥") + " 매도 압력"
    elif "매수 우위 관찰" in states:
        title = ("코스피" if states[0] == "매수 우위 관찰" else "코스닥") + " 매수 우위"
    else:
        title = "시장별 자료 확인"
    latest = max((r for r in rows.values() if r.get("day")), key=lambda r: r["day"], default={})
    note = "거래대금·등락 종목 수 대기"
    if latest:
        label = "마감 집계" if latest.get("basis") == "close" else "참고 시세 표본"
        note = latest["day"][5:].replace("-", ".") + " " + label
    details = []
    for v in VENUES:
        row = rows[v]
        state = row["state"] if doc["day"] == target else "이전 회차 · " + row["state"]
        line = ("코스피" if v == "KOSPI" else "코스닥") + " · " + state
        if row.get("day"):
            basis = "시장 마감" if row.get("basis") == "close" else "시세 표본"
            line += f' · {row["day"]} {basis} · 비차익 순매수/거래대금 {row["ratio"]:+.2f}%'
            if row.get("five_day") is not None:
                line += f' · 5일 {row["five_day"]:+.2f}%'
            line += f' · 하락 종목 {row["declining"]:.0f}% · 비교 {row["count"]}일'
        if row.get("percentile") is not None and "관찰" in row["state"]:
            line += f' · 수급 백분위 {row["percentile"]:.1f}%'
        if row.get("seen"):
            seen = datetime.fromisoformat(row["seen"])
            line += f" · 수신 {seen:%m.%d %H:%M} KST"
        details.append(line)
    return title, note, details
