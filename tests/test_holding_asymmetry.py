import math
from datetime import date, datetime, timedelta

from agents import intelligence as intel
from private_accounts import holding_asymmetry as ha, reports, research_book

NOW = datetime.now(intel.KST)  # 보고서·가설 기록이 미래 시각을 받지 않으므로 실제 시각을 쓴다
YESTERDAY = NOW.date() - timedelta(days=1)
URL = "https://example.com/bars/"


def bars(count, drift, swing, end=None):
    end = end or YESTERDAY
    days = [end - timedelta(days=i) for i in range(count)][::-1]
    return [(d.isoformat(), 100 * math.exp(drift * i + swing * math.sin(i / 9))) for i, d in enumerate(days)]


def test_profile_needs_history_and_two_sided_outcomes():
    assert ha.quantile([1, 2, 3, 4, 5], 0.5) == 3 and ha.quantile([0, 10], 0.25) == 2.5
    assert ha.profile([100.0] * 249) is None
    assert ha.profile([100.0 + i for i in range(400)]) is None          # 한 방향으로만 움직인 이력
    result = ha.profile([close for _, close in bars(400, 0.0005, 0.15)])
    assert result["down"] < 0 < result["up"] and result["samples"] == 340
    assert result["ratio"] == result["up"] / -result["down"]


def fake(rows):
    marks = {"KR": dict(label="KODEX 200", day=YESTERDAY.isoformat(), close=70000.0, source=URL + "k"),
             "US": dict(label="SPY", day=(YESTERDAY - timedelta(days=3)).isoformat(), close=700.0, source=URL + "s")}
    return lambda directory, package: (rows, len(rows) + 2, marks)


def row(symbol, venue, currency, series, source=URL + "x"):
    return dict(key=(venue, symbol, currency), name="비공개 " + symbol, bars=series, source=source)


def test_top_three_become_one_report_and_three_ideas_without_names_in_the_summary(tmp_path):
    package = tmp_path.resolve() / "private_accounts"
    (package / ".local").mkdir(parents=True, mode=0o700)
    rows = [row("AAA", "KRX", "KRW", bars(400, 0.0006, 0.22)), row("BBB", "NASDAQ", "USD", bars(400, 0.0004, 0.20)),
            row("CCC", "KRX", "KRW", bars(400, 0.0001, 0.25)), row("DDD", "NYSE", "USD", bars(400, 0.0002, 0.18)),
            row("OLD", "KRX", "KRW", bars(400, 0.001, 0.1, end=YESTERDAY - timedelta(days=30))), row("NEW", "KRX", "KRW", bars(100, 0.001, 0.1)),
            row("NOURL", "KRX", "KRW", bars(400, 0.0005, 0.21), source="local")]
    ranked = ha.rank(rows, NOW.date())
    order = [r["key"][1] for r in ranked]
    assert "NOURL" in order and {"OLD", "NEW"}.isdisjoint(order) and len(order) == 5
    summary = ha.register(None, package, now=NOW, source=fake(rows))
    assert (summary["positions"], summary["scored"], summary["registered"]) == (9, 5, 3)
    assert summary["skipped"] == (1 if order.index("NOURL") < 4 else 0)
    assert not any("비공개" in str(value) for value in summary.values())
    ledger = reports.read(package)
    (report,) = ledger.values()
    assert report["desk"] == "equities" and report["status"] == "관찰" and "매수·매도 권유가 아니다" in report["conclusion"]
    ideas = research_book.entries(package)
    assert len(ideas) == 3 and all(i["report"] == report["id"] for i in ideas)
    picked = [r["key"][1] for r in ranked if r["key"][1] != "NOURL"][:3]
    assert sorted(i["a"]["asset"] for i in ideas) == sorted(f"비공개 {s} ({s})" for s in picked)
    for idea in ideas:
        a = idea["a"]
        assert float(a["bear"]) < float(a["entry"]) < float(a["bull"]) and a["benchmark"] in ("KODEX 200", "SPY")
    again = ha.register(None, package, now=NOW, source=fake(rows))
    assert again["registered"] == 0 and again["already"] == 3 and len(research_book.entries(package)) == 3


def test_nothing_is_written_when_no_holding_can_be_scored(tmp_path):
    package = tmp_path.resolve() / "private_accounts"
    (package / ".local").mkdir(parents=True, mode=0o700)
    summary = ha.register(None, package, now=NOW, source=fake([row("NEW", "KRX", "KRW", bars(100, 0.001, 0.1))]))
    assert summary["scored"] == 0 and summary["registered"] == 0 and reports.read(package) == {}
