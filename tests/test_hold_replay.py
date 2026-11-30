from datetime import date, datetime, timedelta

import pytest

from agents import intelligence
from agents.equities import daily_bars
from private_accounts import hold_replay as replay, live_valuation, price_history, quant, reports


def sample():
    days = []
    day = date(2025, 1, 2)
    while len(days) < 68:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    prices = [(100, 100)] * 61 + [(100, 95), (95, 89), (71, 60), (63, 110),
                                 (108, 111), (115, 120), (119, 118)]
    bars = [dict(day=d, open=o, close=c) for d, (o, c) in zip(days, prices)]
    decision = replay._close("KRX", days[60])
    return bars, days, decision


def test_hold_and_cash_signals_costs_and_drawdowns():
    bars, days, decision = sample()
    r = replay.compare(bars, "KRX", decision, date.fromisoformat(days[66]))
    assert (r["first"], r["last"], r["n"], r["first_warning"]) == (days[61], days[66], 6, days[62])
    assert r["executions"] == [dict(signal=days[62], day=days[63], action="매도"),
                               dict(signal=days[65], day=days[66], action="매수")]
    fee = quant.costs("KRX")
    after_sale = (71 / 100) * (1 - fee.side(True, 1))
    assert r["trend"]["net"] == pytest.approx(after_sale * 120 / (115 * (1 + fee.side(False, 1))) - 1)
    assert r["trend"]["drawdown"] == pytest.approx(after_sale - 1)
    assert r["hold"]["drawdown"] == pytest.approx(-.4)
    assert r["hold"]["net"] == pytest.approx(.2)
    shortened = replay.compare(bars, "KRX", decision, date.fromisoformat(days[62]))
    assert shortened["first_warning"] == days[62] and not shortened["executions"]
    assert shortened["hold"]["net"] == shortened["trend"]["net"]


def test_first_open_executes_known_warning_and_us_uses_kst_due():
    bars, days, _ = sample()
    decision = replay._close("NYSE", days[62])
    end = date.fromisoformat(days[63]) + timedelta(days=1)
    r = replay.compare(bars, "NYSE", decision, end)
    assert r["n"] == 1 and r["executions"] == [dict(signal=days[62], day=days[63], action="매도")]
    assert r["trend"]["net"] == pytest.approx(-quant.costs("NYSE").side(True, 1))
    bars[63]["open"] = None
    assert "시가 누락" in replay.compare(bars, "NYSE", decision, end)["reason"]
    assert "준비 종가" in replay.compare(bars[2:], "KRX", replay._close("KRX", days[60]), end)["reason"]


def test_same_day_revisions_preserve_what_was_known_to_report():
    key = ("KRX", "000000", "KRW")
    def revision(hour, status):
        rows = [dict(venue=key[0], symbol=key[1], day="2026-11-27", status=status)] if status else []
        return dict(generated=f"2026-11-27T{hour}:00:00+09:00", price_watch=dict(rows=rows))
    history = {"2026-11-27": dict(price_watch_revisions=[
        revision(14, "위험 재검토"), revision(16, "위험 재검토"), revision(17, "위험 재검토"),
        revision(18, "가격 경보 조건 미충족"), revision(19, None)])}
    def at(hour):
        return datetime.fromisoformat(f"2026-11-27T{hour}:30:00+09:00")
    timeline = replay._watch_history(history, key, at(20))
    assert replay._watch_at(timeline, at(14))["day"] is None
    active = replay._watch_at(timeline, at(17))
    assert active["first"].hour == 16 and active["latest"].hour == 17
    assert replay._watch_at(timeline, at(18))["status"] == "가격 경보 조건 미충족"
    assert replay._watch_at(timeline, at(20))["day"] is None
    report = {"as_of": at(17).isoformat(), "published": at(19).isoformat(), "sources": []}
    assert "판단 보류" in replay.report_response(report, key, active)
    label = "가격경보 검토 후 유지 KRX:000000 2026-11-27"
    report["sources"] = [dict(label=label, as_of=at(15).isoformat())]
    assert "판단 보류" in replay.report_response(report, key, active)
    report["sources"][0]["as_of"] = at(16).isoformat()
    assert replay.report_response(report, key, active) == "검토 후 유지"
    report["sources"].append(dict(label=label.replace("검토 후 유지", "미반영"), as_of=at(16).isoformat()))
    assert "판단 보류" in replay.report_response(report, key, active)
    old_style = {"2026-11-27": revision(16, "위험 재검토")}
    assert replay._watch_at(replay._watch_history(old_style, key, at(17)), at(17))["first"].hour == 16


def test_freeze_verified_price_inputs_selectable_from_normal_page(tmp_path, monkeypatch):
    pkg = tmp_path / "private_accounts"
    (pkg / ".local").mkdir(parents=True, mode=0o700)
    key = ("KRX", "000000", "KRW")
    bars, days, decision = sample()
    # Avoid an artificial split at a synthetic next open in this source-continuity test.
    bars[64]["close"] = 67
    bars[65].update(open=68, close=71)
    bars[66].update(open=72, close=75)
    bars[67].update(open=75, close=75)
    stamp = days[-1] + "T16:00:00+09:00"
    source = daily_bars.endpoint((*key, "KOSPI"))
    with live_valuation.connection(pkg, write=True) as db:
        price_history.install(db)
        rows = [(b["day"], str(b["open"]), str(max(b["open"], b["close"])), str(min(b["open"], b["close"])), str(b["close"])) for b in bars]
        price_history.persist(db, key, source, rows, stamp)
        price_history.persist(db, ("KRX", "069500", "KRW"), daily_bars.endpoint(("KRX", "069500", "KRW", "KOSPI")), rows, stamp)
        db.execute("INSERT INTO session_close VALUES (?,?,?,?,?,?,?,?)", (*key, days[-1], "75", days[-1]+"T15:30:00+09:00", "KOSPI", stamp))
    original = dict(title="합성 보고서", as_of=decision.isoformat(), published=decision.isoformat(),
                    sources=[dict(label="보유 판단 KRX:000000", as_of=decision.isoformat())],
                    conclusion="공개 종목 관찰")
    intelligence.update_json(pkg, reports.FILE, {}, lambda _: {"synthetic-report": original})
    idea = dict(id="synthetic", report="synthetic-report", a=dict(asset="합성 KRX:000000", currency="KRW"),
                due=days[-1], created=(decision + timedelta(days=1)).isoformat())
    monkeypatch.setattr(replay.research_book, "entries", lambda p: [idea])
    assert replay.refresh_prices(pkg) == 1
    result = replay.audit(pkg, idea)
    assert result["original_hold"] and result["n"] == 7
    assert result["first_warning"] == days[62] and result["proof"]["feed"] == "KOSPI"
    digest = result["digest"]
    page = replay.render(pkg, "", {"idea": "synthetic", "run": digest}, "").decode()
    assert "이 가격 판본 고정 링크" in page and "최대낙폭" in page and "합성 보고서" in page
    assert digest in page and "탐색적 비교" in page
    with live_valuation.connection(pkg, write=True) as db:
        db.execute("UPDATE session_close SET source_at=? WHERE symbol=?", (days[-1]+"T18:00:00+09:00", key[1]))
    assert replay.refresh_prices(pkg) == 0
    assert replay.audit(pkg, idea, requested=digest)["n"] == 7
    assert replay.audit(pkg, idea, requested="bad")["reason"]
    intelligence.update_json(pkg, f"hold_replay_{digest}.json", {}, lambda x: dict(x, day=days[1]))
    assert "reason" in replay.audit(pkg, idea, requested=digest)


def test_exchange_specific_and_public_corroboration_keep_original_receive_time(tmp_path):
    pkg = tmp_path / "private_accounts"
    (pkg / ".local").mkdir(parents=True, mode=0o700)
    stamp = "2026-11-27T17:00:00+09:00"
    now = datetime.fromisoformat("2026-11-29T09:00:00+09:00")
    key = ("KRX", "000000", "KRW")
    us = ("NASDAQ", "TEST", "USD")
    day = "2026-11-27"
    with live_valuation.connection(pkg, write=True) as db:
        price_history.install(db)
        url = "https://stockanalysis.com/quote/kosdaq/000000/history/"
        price_history.persist(db, key, url, [(day, "8", "10", "6", "9")], stamp)
        assert replay._corroboration(db, key, now)[day][0]["feed"] == url
        seen = "2026-11-28T08:00:00+09:00"
        url = "https://chartexchange.com/symbol/nasdaq-test/historical/"
        public = {"/".join(us): [(url, seen, [(day, 9)]), (url, "2026-11-30T00:00:00+09:00", [(day, 400)]),
                                 (url.replace("nasdaq-test", "nyse-test"), seen, [(day, 99)])]}
        result = replay._corroboration(db, us, now, public)[day]
        assert len(result) == 1 and result[0]["close"] == "9" and result[0]["seen"] == seen
