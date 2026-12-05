from datetime import date, datetime

from agents import intelligence as intel
from private_accounts import action_items


def test_limits_turn_into_inputs_with_links_and_no_duplicate_cash_reason():
    limits = dict(cash_coverage=dict(missing=6, stale=1, missing_accounts=5), cash_floor="미확인", ai_cap="초과",
                  reasons=["현금 기재 미확인 · 예수금 입력이 필요합니다.", "원/달러 환율 미확인 · 환율을 갱신하세요."])
    items = action_items.limit_items(limits, "/r")
    titles = [item["title"] for item in items]
    assert titles == ["예수금 미기재 6건", "예수금 기준시각 경과 1건", "원/달러 환율 미확인", "AI·반도체 상한 초과"]
    assert items[0]["link"] == "/r/risks#cash-statement" and items[0]["level"] == "필수"
    assert action_items.limit_items(None, "/r") == []
    focus = action_items.limit_items(dict(cash_floor="충족", ai_cap="주의", concentration="초과"), "/r")
    assert [item["title"] for item in focus] == ["종목 집중 한도 초과"] and focus[0]["level"] == "필수"


def test_hypotheses_are_counted_by_due_date_and_missing_start():
    rows = [dict(due="2026-11-30", result=None, start={"p": 1}), dict(due="2026-12-03", result=None, start=None),
            dict(due="2026-11-01", result={"v": 1}, start=None), dict(due="2027-01-01", result=None, start={"p": 1})]
    items = action_items.hypothesis_items(rows, date(2026, 11, 30), "/r")
    assert [(i["level"], i["title"]) for i in items] == [
        ("필수", "평가일이 온 가설 1건"), ("권장", "시작 관측이 없는 가설 1건"), ("참고", "7일 안에 평가일이 오는 가설 1건")]


def test_batch_gap_is_reported_per_market(tmp_path):
    package = tmp_path.resolve() / "private_accounts"
    package.mkdir()
    (package / ".local").mkdir(mode=0o700)
    now = datetime(2026, 11, 30, 23, 0, tzinfo=intel.KST)
    items = action_items.batch_items(package, now, "/r")
    assert [i["title"] for i in items] == ["한국장 자동 수집 실행 기록 없음", "미국장 자동 수집 실행 기록 없음"]
    intel.update_json(package, "market_slots_KR_2026-11-30.json", {},
                      lambda log: {**log, "2026-11-30T16:00:00+09:00": [{"state": "finished", "exit_code": 0}]})
    assert [i["title"] for i in action_items.batch_items(package, now, "/r")] == ["미국장 자동 수집 실행 기록 없음"]


def test_panel_orders_by_level_escapes_and_has_an_empty_state():
    now = datetime(2026, 11, 30, 23, 0, tzinfo=intel.KST)
    empty = action_items.panel([], now=now)
    assert 'id="today-actions"' in empty and "data-watch" in empty and "남은 일 없음" in empty
    items = [dict(level="필수", title="<b>x</b>", detail="d", link="/r/risks", label="열기")]
    html = action_items.panel(items, now=now)
    assert "&lt;b&gt;x&lt;/b&gt;" in html and "필수 1" in html and 'href="/r/risks"' in html


def test_missing_morning_briefing_is_a_weekday_reminder(tmp_path):
    from private_accounts import reports
    package = tmp_path.resolve() / "private_accounts"
    (package / ".local").mkdir(parents=True, mode=0o700)
    tuesday = datetime(2026, 12, 1, 9, 0, tzinfo=intel.KST)
    assert [i["title"] for i in action_items.briefing_items(package, tuesday, "/r")] == ["오늘 아침 브리핑 미게시"]
    assert action_items.briefing_items(package, tuesday.replace(hour=8, minute=29), "/r") == []
    assert action_items.briefing_items(package, datetime(2026, 12, 5, 9, 0, tzinfo=intel.KST), "/r") == []
    doc = dict(title="아침 브리핑 2026-12-01", as_of="2026-12-01T08:40:00+09:00", status="관찰", conclusion="c",
               downside="d", revisit="r", sources=[dict(label="s", as_of="2026-12-01T07:00:00+09:00")])
    reports.publish(package, "equities", dict(doc, title="다른 보고서"))
    assert action_items.briefing_items(package, tuesday, "/r")
    reports.publish(package, "equities", doc)
    assert action_items.briefing_items(package, tuesday, "/r") == []
    assert action_items.briefing_items(package, tuesday.replace(day=2), "/r")
