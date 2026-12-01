"""보유 종목의 과거 가격 분포로 하방·상방을 재고, 손익비 상위 종목을 가설로 등록한다.

계산·보고서·가설 기록은 모두 이 Mac의 로컬 자료 안에서 끝난다. 명령 출력에는 건수만 나오고
종목 이름·수량·금액은 나오지 않는다. 종목은 대시보드의 주식 분석실과 가설 연구장에서 본다.
외부로 조회를 보내지 않는다. 이미 받아 둔 일봉만 쓴다.

방법: 종목의 일별 종가로 60거래일 수익률을 하루씩 밀어 가며 구하고, 그 분포의 하위 10%·중앙·상위 10%를
약세·기준·강세로 본다. 손익비 = 상위 10% 수익률 ÷ 하위 10% 손실률. 과거 분포일 뿐 예측이 아니다.
"""
import hashlib
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from agents import intelligence as intel

HORIZON = 60
MIN_BARS = 250
MIN_SAMPLES = 120
STALE_DAYS = 10
TOP = 3
FEES_BP, SLIP_BP = "30", "20"
BENCHMARKS = {"KR": (("KRX", "069500", "KRW"), "KODEX 200"), "US": (("AMEX", "SPY", "USD"), "SPY")}


def quantile(ordered, q):
    spot = (len(ordered) - 1) * q
    low = int(spot)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (spot - low)


def profile(closes, horizon=HORIZON):
    """종가 목록(오래된 날부터)으로 하방·기준·상방 수익률과 손익비를 구한다. 표본이 모자라면 None."""
    if len(closes) < MIN_BARS or any(c <= 0 for c in closes):
        return None
    moves = sorted(closes[i + horizon] / closes[i] - 1 for i in range(len(closes) - horizon))
    if len(moves) < MIN_SAMPLES:
        return None
    down, mid, up = (quantile(moves, q) for q in (0.10, 0.50, 0.90))
    if not down < 0 < up:
        return None
    return dict(samples=len(moves), last=closes[-1], down=down, mid=mid, up=up, ratio=up / -down)


def _close_time(venue, day):
    zone, hour, minute = (intel.KST, 15, 30) if venue == "KRX" else (ZoneInfo("America/New_York"), 16, 0)
    return datetime.combine(date.fromisoformat(day), datetime.min.time(), zone).replace(hour=hour, minute=minute)


def _series(db, key):
    from . import price_history
    rows, source = price_history.series(db, key, long=True)
    return [(r["day"], float(r["closing"])) for r in rows], source


def holdings(directory, package):
    """보유 종목 가운데 일봉 이력이 있는 것. 같은 종목이 여러 계좌에 있으면 한 번만 센다."""
    from agents.portfolio import portfolio_accounts
    from . import history_panel, live_valuation, price_history

    book = live_valuation.read(package)
    accounts = portfolio_accounts(directory, package, quote_book=book)
    out, total = {}, 0
    with live_valuation.connection(package) as db:
        if db is None:
            return [], 0, {}
        for account in accounts:
            for mark in account.get("marks", ()):
                if not history_panel.eligible(account["provider"], mark):
                    continue
                total += 1
                key = price_history.local_history_key(db, account["provider"], mark)
                if not key or tuple(key) in out:
                    continue
                bars, source = _series(db, tuple(key))
                out[tuple(key)] = dict(key=tuple(key), name=str(mark["symbol"]), bars=bars, source=source)
        marks = {}
        for market, (key, label) in BENCHMARKS.items():
            bars, source = _series(db, key)
            if bars:
                marks[market] = dict(label=label, day=bars[-1][0], close=bars[-1][1], source=source)
    return list(out.values()), total, marks


def rank(rows, today):
    """손익비가 높은 순서. 이력이 짧거나 마지막 일봉이 오래된 종목은 뺀다."""
    scored = []
    for row in rows:
        bars = row["bars"]
        if not bars or (today - date.fromisoformat(bars[-1][0])).days > STALE_DAYS:
            continue
        result = profile([close for _, close in bars])
        if result:
            scored.append(dict(row, day=bars[-1][0], **result))
    return sorted(scored, key=lambda r: (-r["ratio"], -r["samples"], r["key"]))


def _public(url):
    return isinstance(url, str) and url.startswith("https://") and " " not in url


def _price(value):
    return f"{value:.4f}"


def _idea_id(row):
    return hashlib.sha256(":".join((*row["key"], row["day"], str(HORIZON))).encode()).hexdigest()[:32]


def register(directory, package, *, now=None, top=TOP, source=holdings):
    """상위 종목을 보고서 한 건과 가설로 남긴다. 건수만 돌려준다."""
    from . import reports, research_book

    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    rows, total, marks = source(directory, package)
    scored = rank(rows, now.date())
    summary = dict(positions=total, with_history=len(rows), scored=len(scored), registered=0, already=0, skipped=0)
    picks = []
    for row in scored:
        market = "KR" if row["key"][0] == "KRX" else "US"
        if market in marks and _public(row["source"]) and _public(marks[market]["source"]):
            picks.append((row, market))
        else:
            summary["skipped"] += 1
        if len(picks) == top:
            break
    if not picks:
        return summary
    known = {row["id"] for row in research_book.entries(package)}
    fresh = [(row, market) for row, market in picks if _idea_id(row) not in known]
    summary["already"] = len(picks) - len(fresh)
    if not fresh:
        return summary       # 같은 종가로 이미 등록했다. 보고서를 또 만들지 않는다.
    picks = fresh
    due = now.date() + timedelta(days=90)
    lines, sources = [], []
    for order, (row, market) in enumerate(picks, 1):
        bear, base, bull = (row["last"] * (1 + row[k]) for k in ("down", "mid", "up"))
        row.update(bear=bear, base=base, bull=bull)
        lines.append(
            f"{order}. {row['name']} ({row['key'][1]}, {row['key'][2]}) · 종가 {row['last']:,.2f} ({row['day']})\n"
            f"   하방 {row['down'] * 100:+.1f}% → {bear:,.2f} / 기준 {row['mid'] * 100:+.1f}% → {base:,.2f} / 상방 {row['up'] * 100:+.1f}% → {bull:,.2f}"
            f" · 손익비 {row['ratio']:.2f}배 · 표본 {row['samples']}개\n"
            f"   관찰 계획: 다음 종가로 시작 관측을 기록한다. 30거래일 뒤 중간 점검에서 종가가 약세 값 아래면 가설을 철회한다. "
            f"{due}에 {marks[market]['label']} 대비 초과수익으로 평가한다.")
        seen = min(_close_time(row["key"][0], row["day"]), now)
        sources.append(dict(label=f"{row['name']} 일봉 {len(row['bars'])}개 · 마지막 {row['day']}", as_of=seen.isoformat(), url=row["source"]))
    for market in sorted({m for _, m in picks}):
        mark = marks[market]
        sources.append(dict(label=f"비교 기준 {mark['label']} 종가 · {mark['day']}",
                            as_of=min(_close_time("KRX" if market == "KR" else "US", mark["day"]), now).isoformat(), url=mark["source"]))
    report = reports.publish(package, "equities", dict(
        title=f"보유 종목 손익비 상위 {len(picks)}건 · 과거 분포 기준 {now.date()}",
        as_of=now.isoformat(timespec="seconds"), status="관찰",
        conclusion=(f"보유 종목 {summary['positions']}건 가운데 일봉 이력으로 계산할 수 있었던 {summary['scored']}건을 "
                    f"{HORIZON}거래일 수익률 분포(하위 10%·중앙·상위 10%)로 비교했다. 손익비는 상위 10% 수익률을 하위 10% 손실률로 나눈 값이다.\n"
                    + "\n".join(lines) + "\n이 순위는 과거 가격 분포만 본 것이다. 실적·공시·수급은 반영하지 않았고 매수·매도 권유가 아니다."),
        downside=("과거 분포는 앞으로의 분포가 아니다. 크게 오른 뒤의 종목은 상방이 과대하게, 최근 상장했거나 이력이 짧은 종목은 빠진다. "
                  "60거래일 구간이 겹쳐 표본이 서로 독립이 아니다. 배당·분할 조정 여부는 일봉 원천을 따른다. 환율 변동은 넣지 않았다."),
        revisit=f"30거래일 뒤 중간 점검, {due} 평가. 종가가 약세 값 아래로 내려간 종목은 그때 철회한다. 실적 발표가 끼면 그 직후 다시 계산한다.",
        sources=sources))
    for row, market in picks:
        mark = marks[market]
        key = _idea_id(row)
        fields = dict(
            idea=key, report=report, due=due.isoformat(), asset=f"{row['name']} ({row['key'][1]})"[:300],
            benchmark=mark["label"], currency=row["key"][2] if len(row["key"][2]) == 3 else "USD",
            catalyst=f"과거 {HORIZON}거래일 수익률 분포의 손익비 {row['ratio']:.2f}배 (표본 {row['samples']}개). 개별 촉매는 확인하지 않음",
            invalidate=f"종가가 약세 값 {row['bear']:,.2f} 아래로 내려가면 철회. 평가일에 {mark['label']} 대비 초과수익이 0 이하이면 기각",
            entry=_price(row["last"]), bear=_price(row["bear"]), base=_price(row["base"]), bull=_price(row["bull"]),
            benchmark_entry=_price(mark["close"]), fees=FEES_BP, slip=SLIP_BP,
            observed=min(_close_time(row["key"][0], row["day"]), now).isoformat(),
            price_source=row["source"], benchmark_source=mark["source"])
        try:
            research_book.record(package, fields)
            summary["registered"] += 1
        except ValueError:
            summary["skipped"] += 1
    summary["report"] = report[:12]
    return summary
