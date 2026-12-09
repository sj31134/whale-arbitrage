from datetime import datetime, timedelta

from agents import intelligence as intel
from private_accounts import command_board, crash_risk, risk_stage, rule_checklist as rc, signal_tournament

NOW = datetime(2026, 12, 9, 16, 30, tzinfo=intel.KST)
AT = (NOW - timedelta(hours=1)).isoformat()


def save(tmp_path, name, doc):
    intel.update_json(tmp_path, name, {}, lambda _: doc)


def stage(stage="위험", rows=(), hedge=None):
    return dict(checked=AT, stage=stage, market=dict(alert=5, caution=0),
                holdings=dict(checked=4, near=0, breached=0, at=AT, rows=list(rows)),
                signals=[dict(name="보유분 공시", state="경계", evidence="위험 공시 1건", source="DART")],
                hedge=hedge or dict(calculated=False, reason="포트폴리오 낙폭 미확인", instruments=[]))


def test_rules_rank_decisions_first_and_show_each_breached_line(tmp_path):
    rows = [dict(symbol="시험A", state="이탈", line="90", price="80", gap_pct=-11.1, day="2026-12-09"),
            dict(symbol="시험B", state="10% 이내", line="90", price="95", gap_pct=5.6, day="2026-12-09")]
    hedge = dict(calculated=True, crisis_loss_pct=30.0, room_pct=20.0, need_pct=10.0, instruments=[
        dict(key="semi", index="반도체", product="SOXS", available=True, split_pct=4.0, split_krw=4000000, exposure_pct=30.0),
        dict(key="ndx", index="나스닥100", product="PSQ", available=True, split_pct=0.0, split_krw=0, exposure_pct=10.0)])
    save(tmp_path, risk_stage.FILE, stage(rows=rows, hedge=hedge))
    save(tmp_path, crash_risk.FILE, dict(limits=dict(checked=AT), exposures=dict(
        cash_pct=3.0, top1_pct=22.0, top3_pct=40.0, ai_semi_pct=46.0, tier3_pct=5.0, unclassified_pct=0.0)))
    save(tmp_path, signal_tournament.FILE, dict(checked=AT, markets={"^SOX": dict(label="필라델피아 반도체")},
                                                champion=dict(label="변동성 목표 15%", passed=["^SOX"], positions={"^SOX": .2})))
    doc = rc.build(tmp_path, NOW)
    by = {r["area"]: r for r in doc["rows"]}
    levels = [r["level"] for r in doc["rows"]]
    assert levels == sorted(levels, key=rc.LEVELS.index)
    assert by["재점검선 · 시험A"]["level"] == "결정 필요" and "-11.1%" in by["재점검선 · 시험A"]["now"]
    assert by["재점검선 근접 1건"]["level"] == "확인 필요"
    assert by["경보 단계"]["level"] == "결정 필요" and "교체" in by["경보 단계"]["step"]
    assert by["현금 비중"]["level"] == "결정 필요" and by["AI·반도체 편중"]["level"] == "결정 필요"
    assert by["단일 종목"]["level"] == "확인 필요" and by["상위 3종목 합계"]["level"] == "정상"
    assert "SOXS 4.0%" in by["헤지 규모"]["now"] and by["헤지 규모"]["level"] == "결정 필요"
    rule = by["검증 규칙 · 필라델피아 반도체"]
    assert "규칙 계산값 6.0%" in rule["now"] and rule["level"] == "확인 필요"
    html = rc.render(tmp_path, "/base", NOW)
    assert "style=" not in html and "직접 하십니다" in html and 'href="/base/risks#hedge-review"' in html
    assert 'id="board-rules"' in command_board.rules(tmp_path, "/base", NOW)


def test_stale_or_missing_inputs_say_what_to_do(tmp_path):
    doc = rc.build(tmp_path, NOW)
    assert {r["level"] for r in doc["rows"]} == {"자료 대기"}
    save(tmp_path, risk_stage.FILE, dict(stage(), checked=(NOW - timedelta(days=2)).isoformat()))
    save(tmp_path, crash_risk.FILE, dict(limits=dict(checked=AT, reasons=["현금 기재 미확인 · 예수금 입력이 필요합니다"])))
    by = {r["area"]: r for r in rc.build(tmp_path, NOW)["rows"]}
    assert by["경보 단계"]["level"] == "자료 대기"
    assert by["집중 한도"]["level"] == "확인 필요" and "예수금" in by["집중 한도"]["step"]


def test_holding_value_reprices_scenarios_against_buy_and_hold_rules():
    idea = dict(due="2027-06-01", a=dict(currency="USD", bear="80", base="130", bull="180", fees="0", slip="0"))
    add = rc.holding_value("시험주", ("100", "USD"), idea)
    assert add["level"] == "확인 필요" and "1R" in add["step"] and "기대수익률 +35.0%" in add["now"]
    keep = rc.holding_value("시험주", ("118", "USD"), idea)
    assert keep["level"] == "정상" and "유지" in keep["rule"]
    trim = rc.holding_value("시험주", ("140", "USD"), idea)
    assert trim["level"] == "결정 필요" and "교체" in trim["step"]
    assert rc.holding_value("시험주", ("100", "KRW"), idea)["level"] == "자료 대기"
    token = rc.holding_value("시험주", ("100", "USDT"), idea)
    assert token["level"] == "확인 필요" and "1:1 가정" in token["now"]
    assert rc.holding_value("시험주", ("100", "USD"), None) is None
    doc = rc.build(None, NOW, [dict(name="시험주", price=("100", "USD"), idea=idea), dict(name="무가설", price=None, idea=None)])
    areas = {r["area"]: r for r in doc["rows"]}
    assert "보유 판정 · 시험주" in areas and areas["가설 미등록 1종목"]["now"] == "무가설"
