from datetime import datetime

import pytest

from agents import intelligence as intel
from private_accounts import public_schedule as schedule

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=intel.KST)
URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"


def event(**changes):
    return {**dict(day="2026-12-09", title="FOMC 결과 발표", kind="통화정책", url=URL), **changes}


def test_checked_events_show_for_the_next_two_weeks_with_their_source(tmp_path):
    assert schedule.add(tmp_path, [event(), event(day="2026-12-04", title="미국 고용보고서", kind="지표"),
                                   event(day="2026-12-30", title="먼 일정"), event(day="2026-12-02", title="오늘 일정")], now=NOW) == 4
    rows = schedule.upcoming(tmp_path, NOW)
    assert [r["title"] for r in rows] == ["오늘 일정", "미국 고용보고서", "FOMC 결과 발표"]
    html = schedule.panel(tmp_path, now=NOW)
    assert 'id="public-schedule"' in html and "오늘" in html and "2일 뒤" in html and URL in html and "먼 일정" not in html
    assert html.count("badge-warn") == 2 and "style=" not in html
    schedule.add(tmp_path, [event(url=URL + "?v=2")], now=NOW)
    assert len(schedule.upcoming(tmp_path, NOW)) == 3 and schedule.upcoming(tmp_path, NOW)[-1]["url"].endswith("v=2")
    assert (tmp_path / ".local" / schedule.FILE).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("bad", [
    event(url="http://example.com"), event(kind="매수"), event(title=""), event(day="12/09/2026"),
    {**event(), "symbol": "X"}, event(title="x" * 121), event(url="https://user:pw@example.com/"),
])
def test_incomplete_or_unofficial_looking_events_are_refused(tmp_path, bad):
    with pytest.raises(ValueError):
        schedule.add(tmp_path, [bad], now=NOW)
    assert schedule.upcoming(tmp_path, NOW) == []


def test_empty_panel_and_old_events_drop_out(tmp_path):
    assert "적어 둔 공개 일정이 없습니다" in schedule.panel(tmp_path, now=NOW)
    schedule.add(tmp_path, [event(day="2026-10-01", title="지난 일정"), event()], now=NOW)
    assert [r["title"] for r in intel.private_json(tmp_path, schedule.FILE, [])] == ["FOMC 결과 발표"]
    with pytest.raises(ValueError):
        schedule.add(tmp_path, [], now=NOW)


def test_report_sources_are_tagged_by_how_they_were_found():
    from private_accounts import chat_page
    assert chat_page.source_badges("코스피 종가 · 아시아경제") == ""
    assert "외부 스킬" in chat_page.source_badges("미 재무부 수익률 곡선 · government-bond-analysis")
    tagged = chat_page.source_badges("KRX 일별 시세 · korean-stock-search · k-skill 중계 경유")
    assert "중계 경유" in tagged and "외부 스킬" in tagged and "badge-warn" in tagged
    assert "로컬 기록" in chat_page.source_badges("선발 화면의 보류 사유 · 로컬 선발 기록")
