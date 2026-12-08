from datetime import date, datetime, timedelta
import json

import pytest

from agents import intelligence as intel
from private_accounts import market_review, program_flow as flow

DAY = "2026-12-07"
STAMP = datetime.fromisoformat(DAY + "T16:12:00+09:00")
HEADER = "basDt,mrktCtg,종목코드,vs,trPrc\n"


def csv_rows(value=12000000):
    return (HEADER + f"20261207,KOSPI,000001,-1,{value}\n20261207,KOSDAQ,000002,0,9000000\n").encode()


def test_csv_rejects_duplicate_wrong_date_and_incomplete_market():
    data = csv_rows()
    assert flow.market_totals(data, DAY)["KOSPI"] == dict(down=1, up=0, flat=0, turnover=12000000)
    for bad in (data.replace(b"000002", b"000001"), data.replace(b"20261207", b"20261206", 1),
                data.replace(b"KOSDAQ", b"KONEX"), data.replace(b"12000000", b"-1")):
        with pytest.raises(ValueError):
            flow.market_totals(bad, DAY)


def test_archive_joins_only_published_days_keeps_revisions_and_last_success(tmp_path):
    sample = {v: {"category": "비차익", "unit": "백만원", "day": DAY, "net": -2,
                  "source": "공개 표본"} for v in flow.VENUES}
    feeds = {"프로그램 " + v: dict(rows=[r], status="확인", success=STAMP.isoformat()) for v,r in sample.items()}
    intel.update_json(tmp_path, market_review.FILE, {}, lambda _: dict(feeds=feeds))
    dates, amount = [], 12000000
    now = STAMP + timedelta(days=1)
    def fetch(src):
        if src["url"] == flow.INDEX:
            return json.dumps({"daily_archive": {"quotes_available_dates": dates}}).encode()
        assert src["url"].endswith("quotes_20261207.csv")
        return csv_rows(amount)
    def refresh():
        return flow.refresh(tmp_path, DAY, clock=lambda: now, fetcher=fetch)
    assert refresh()["matched"] == 0
    dates.append("20261207")
    now += timedelta(days=1)
    assert refresh()["matched"] == 2
    assert refresh()["errors"] == 0
    now += timedelta(hours=1)
    amount = 13000000
    refresh()
    day = intel.private_json(tmp_path, flow.ARCHIVE, {})["days"][DAY]["KOSPI"]
    assert len(day["flow"]) == 1 and len(day["market"]) == 2
    assert day["market"][0]["seen"] < day["market"][1]["seen"]
    assert flow.display(tmp_path, DAY)[0] == "시세 표본만 수신"
    amount = -2
    assert refresh()["errors"] == 1
    assert flow.display(tmp_path, DAY)[0] == "원천 재확인"
    assert "이전 회차" in flow.display(tmp_path, "2026-12-08")[2][0]
    assert intel.private_json(tmp_path, flow.ARCHIVE, {})["days"][DAY]["KOSPI"] == day


def test_pressure_is_relative_confirmed_and_uses_consecutive_sessions():
    history = {}
    day = date(2026, 8, 3)
    while len(history) < 61:
        if market_review.is_session_day("KR", day):
            history[day.isoformat()] = {"KOSPI": dict(flow=[{"seen": STAMP.isoformat(), "value": {"net_million": -1}}],
                close=[{"seen": STAMP.isoformat(), "value": dict(turnover=1000000000, up=5, down=5, flat=0)}])}
        day += timedelta(days=1)
    target = max(history)
    row = history[target]["KOSPI"]
    assert flow.observation(history, target, "KOSPI")["state"] == "특이 신호 없음"
    row["flow"][0]["value"]["net_million"] = -10
    assert flow.observation(history, target, "KOSPI")["state"] == "특이 신호 없음"
    row["close"][0]["value"].update(up=4, down=6)
    result = flow.observation(history, target, "KOSPI")
    assert (result["day"], result["count"], result["percentile"]) == (target, 60, 0)
    assert result["state"] == "매도 압력 관찰" and result["five_day"] == pytest.approx(-.28)
    row["flow"][0]["value"]["net_million"] = 10
    row["close"][0]["value"].update(up=7, down=3)
    assert flow.observation(history, target, "KOSPI")["state"] == "매수 우위 관찰"
    del history[flow._previous(target)]
    result = flow.observation(history, target, "KOSPI")
    assert result["state"] == "표본 축적 중" and result["five_day"] is None


def test_hankyung_market_close_requires_same_day_time_venue_and_breadth():
    from agents.market_anomalies import hankyung_close
    raw = ('거래대금(백만)<script>window.__NUXT__=(function(a){return {'
           'index_trader:{upcode:"1001",workdate:"20261207",chetime:"153000",amount:"123"},'
           'index_updown:{upcode:"1001",totcount:6,upcnt:3,downcnt:2,nochgcnt:1,topcnt:a,botcnt:0}'
           '}}(1));</script>').encode()
    parsed = hankyung_close(raw, "KOSPI", DAY)
    assert parsed == dict(up=3, down=2, flat=1, turnover=123000000, observed=DAY+"T15:30:00+09:00")
    assert hankyung_close(raw.replace(b"153000", b"152959"), "KOSPI", DAY) is None
    assert hankyung_close(raw, "KOSPI", "2026-12-08") is None
    # 장 종료 뒤 체결시각 칸은 종료 표지가 된다. 시각은 비워 두고 교차 원천으로 채운다.
    final = hankyung_close(raw.replace(b"153000", b"888100"), "KOSPI", DAY)
    assert final == dict(parsed, observed=None)
    with pytest.raises(ValueError):
        hankyung_close(raw.replace(b"153000", b"999100"), "KOSPI", DAY)
    for invalid in (raw.replace(b"totcount:6", b"totcount:7"), raw.replace(b'"1001"', b'"2001"')):
        with pytest.raises(ValueError):
            hankyung_close(invalid, "KOSPI", DAY)



def test_close_arrives_before_program_and_delayed_source_cannot_lower_confirmed_basis(tmp_path, monkeypatch):
    bar = dict(turnover=50000000, up=3, flat=1, down=2, observed=DAY+"T15:30:00+09:00")
    closed = lambda fetcher, venue, day: bar
    monkeypatch.setattr(flow, "confirmed_close", closed)
    def fetch(source):
        return b'{"daily_archive":{"quotes_available_dates":[]}}'
    flow.refresh(tmp_path, DAY, clock=lambda: STAMP, fetcher=fetch)
    history = intel.private_json(tmp_path, flow.ARCHIVE, {})["days"]
    assert history[DAY]["KOSPI"]["close"][0]["value"] == bar
    assert flow.display(tmp_path, DAY)[0] == "수급 수신 대기"
    feeds = {"프로그램 "+v: dict(status="확인", success=STAMP.isoformat(), rows=[
        dict(day=DAY, category="비차익", unit="백만원", net=-1, source="공개 원천")]) for v in flow.VENUES}
    intel.update_json(tmp_path, market_review.FILE, {}, lambda _: dict(feeds=feeds))
    flow.refresh(tmp_path, DAY, clock=lambda: STAMP + timedelta(days=1), fetcher=fetch)
    doc = intel.private_json(tmp_path, flow.SUMMARY, {})
    assert doc["venues"]["KOSPI"]["basis"] == "close" and doc["venues"]["KOSPI"]["ratio"] == -2
    assert flow.display(tmp_path, DAY)[0] == "표본 축적 중"


def test_independent_index_close_is_required(monkeypatch):
    seen = DAY+"T15:30:00+09:00"
    monkeypatch.setattr(flow.market_anomalies, "hankyung_close", lambda *_: {"observed": seen})
    def confirmed(status, at):
        def fetch(source):
            return json.dumps(dict(marketStatus=status, itemCode="KOSPI", localTradedAt=at)).encode()
        return flow.confirmed_close(fetch, "KOSPI", DAY)
    assert confirmed("OPEN", seen) is None
    assert confirmed("CLOSE", DAY+"T16:30:00+09:00") is None
    assert confirmed("CLOSE", seen) == {"observed": seen}
    later = DAY+"T16:15:00+09:00"
    monkeypatch.setattr(flow.market_anomalies, "hankyung_close", lambda *_: {"observed": None, "up": 1})
    assert confirmed("OPEN", later) is None
    assert confirmed("CLOSE", "2026-12-08T16:15:00+09:00") is None
    assert confirmed("CLOSE", later) == {"observed": later, "up": 1}
