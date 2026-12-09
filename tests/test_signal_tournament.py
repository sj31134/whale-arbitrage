import json
import math
import random
from datetime import datetime, timedelta, timezone

import pytest

from agents import intelligence as intel
from private_accounts import signal_tournament as sig, tournament_page

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=intel.KST)


def chart(closes, start=datetime(2010, 1, 4, 6, tzinfo=timezone.utc), zone="UTC"):
    stamps, day = [], start
    while len(stamps) < len(closes):
        if day.weekday() < 5:
            stamps.append(int(day.timestamp()))
        day += timedelta(days=1)
    return json.dumps(dict(chart=dict(result=[dict(
        meta=dict(exchangeTimezoneName=zone), timestamp=stamps,
        indicators=dict(quote=[dict(close=closes)], adjclose=[dict(adjclose=closes)]))]))).encode()


def walk(seed, n=4400, calm=.01, storm=.04):
    rng, px, out = random.Random(seed), 100.0, []
    for i in range(n):
        sd = storm if (i // 250) % 4 == 3 else calm
        px *= math.exp(rng.gauss(.0003, sd))
        out.append(px)
    return out


def test_parse_keeps_completed_adjusted_closes_only():
    raw = chart([10.0, None, 11.0, 12.0])
    days, px = sig.parse(raw, "2010-01-07")
    assert days == ["2010-01-04", "2010-01-06", "2010-01-07"] and px == [10.0, 11.0, 12.0]
    assert sig.parse(raw, "2010-01-06")[1] == [10.0, 11.0]


def test_position_is_applied_two_bars_later_with_cost():
    r = [0.0, .01, .02, .03, .04]
    eq = sig.returns(r, [0.0, 1.0, 1.0, 1.0, 1.0], "TREND200")
    assert eq[:3] == [0.0, 0.0, 0.0]
    assert eq[3] == pytest.approx(.03 - sig.COST) and eq[4] == pytest.approx(.04)


def test_volatility_target_and_hedge_exposure():
    rng = random.Random(1)
    px, p = [], 100.0
    for _ in range(400):
        p *= 1 + rng.choice((-.04, .04))
        px.append(p)
    _, pos = sig.positions(px)
    assert 0 < pos["VOLTGT15"][-1] < .3
    assert pos["HEDGE_INV50"][-1] in (.5, 1.0) and "KRUS_GAP" not in pos


def test_gates_need_in_sample_and_drawdown_or_subperiods():
    base = dict(oos=dict(calmar=.3, sharpe=.6, mdd=-.5), is_=dict(sharpe=.4))
    rule = dict(oos=dict(calmar=.4, sharpe=.6, mdd=-.3), is_=dict(sharpe=.38), sub_wins=1)
    assert sig.gates(rule, base)["passed"]
    assert not sig.gates(dict(rule, is_=dict(sharpe=.2)), base)["passed"]
    assert not sig.gates(dict(rule, oos=dict(calmar=.4, sharpe=.5, mdd=-.3)), base)["passed"]
    assert not sig.gates(dict(rule, oos=dict(calmar=.4, sharpe=.6, mdd=-.45)), base)["passed"]


def test_run_saves_board_champion_and_live_track_without_network(tmp_path):
    feeds = {sym: chart(walk(i)) for i, (sym, *_) in enumerate(sig.MARKETS)}
    seen = []

    def fetch(source):
        seen.append(source["url"])
        sym = next(s for s in feeds if "/chart/" + s + "?" in source["url"])
        return feeds[sym]

    doc = sig.run(tmp_path, fetcher=fetch, now=NOW, reps=20)
    assert len(seen) == len(sig.MARKETS) and all(u.startswith("https://query1.finance.yahoo.com/") for u in seen)
    assert set(doc["markets"]) == {s for s, *_ in sig.MARKETS}
    assert {row["key"] for row in doc["board"]} == set(sig.RULES)
    champ = doc["champion"]
    assert champ is None or len(champ["passed"]) >= sig.MIN_MARKETS
    title, note = sig.summary(doc)
    assert title and note
    assert len(doc["live"]) == 1
    again = sig.run(tmp_path, fetcher=fetch, now=NOW + timedelta(minutes=5), reps=20)
    assert len(again["live"]) == 1 and again["checked"] > doc["checked"]
    assert set(again["forward"]) == set(again["markets"])
    html = tournament_page.signal_section(tmp_path) + tournament_page.signal_card(tmp_path, "/base")
    assert 'id="signal-bracket"' in html and "/base/tournament#signal-bracket" in html


def test_champion_requires_two_markets():
    def market(passed):
        rule = dict(oos=dict(mdd=-.2, sharpe=.5, calmar=.4), p_worse=.3, gates=dict(passed=passed))
        base = dict(oos=dict(mdd=-.4, sharpe=.5, calmar=.3))
        return dict(rules={"BH": base, **{k: rule for k in sig.RULES}})
    table = sig.board({"A": market(True), "B": market(False)})
    assert all(len(row["passed"]) == 1 for row in table)
    doc = {"markets": {"A": {}}, "board": table, "champion": None, "checked": "2026-12-09T10:00"}
    assert sig.summary(doc)[0] == "우승 없음"


def test_empty_page_explains_how_to_fill(tmp_path):
    assert "signal-tournament" in tournament_page.signal_section(tmp_path)
    assert sig.summary({})[0] == "검증 자료 대기"


def test_forward_track_uses_only_recorded_exposure_with_lag():
    days = ["d0", "d1", "d2", "d3", "d4", "d5"]
    px = [100.0, 100.0, 110.0, 121.0, 121.0, 108.9]
    live = [dict(days={"X": "d1"}, positions={"X": {"VOLTGT15": .5}}),
            dict(days={"X": "d2"}, positions={"X": {"VOLTGT15": 0.0}})]
    row = sig.forward(live, "X", "VOLTGT15", days, px)
    # d1 기록은 d3 수익부터, d2 기록(노출 0)은 d4부터 반영한다.
    assert (row["since"], row["records"], row["days"], row["now"]) == ("d1", 2, 3, 0.0)
    assert row["rule"] == pytest.approx(1.05 * (1 - .5 * sig.COST) - 1)
    assert row["hold"] == pytest.approx(108.9 / 110 - 1)
    assert sig.forward([], "X", "VOLTGT15", days, px) is None
    again = live + [dict(days={"X": "d2"}, positions={"X": {"VOLTGT15": .3}})]
    assert sig.forward(again, "X", "VOLTGT15", days, px)["now"] == .3


def test_due_waits_six_hours(tmp_path):
    assert sig.due(tmp_path, NOW)
    intel.update_json(tmp_path, sig.FILE, {}, lambda _: dict(checked=NOW.isoformat()))
    assert not sig.due(tmp_path, NOW + timedelta(hours=5))
    assert sig.due(tmp_path, NOW + timedelta(hours=6))
