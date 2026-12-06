import json
from datetime import date, datetime, timedelta

from agents import intelligence as intel
from private_accounts import action_items, alerts, crash_risk_page, live_valuation, price_history, risk_stage

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=intel.KST)  # 금요일


def _days(count, end=date(2026, 12, 3)):
    out, day = [], end
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day -= timedelta(days=1)
    return out[::-1]


def _series(closes, end=date(2026, 12, 3)):
    return list(zip(_days(len(closes), end), closes))


def test_signal_lines_follow_claude_md():
    calm = dict(vix=24.9, vix_day="2026-12-03")
    assert risk_stage.volatility(calm, {})["state"] == "정상"
    assert risk_stage.volatility(dict(calm, vix=25.0), {})["state"] == "주의"
    assert risk_stage.volatility(dict(calm, vix=30.0), {})["state"] == "경계"
    assert risk_stage.volatility({}, {})["state"] == "미확인"
    # VKOSPI 대신 KODEX 200 21일 실현변동성: 하루 ±3.5%씩 번갈아 움직이면 연 약 55% → 48% 선 위.
    swings = [100.0]
    for i in range(30):
        swings.append(swings[-1] * (1.035 if i % 2 else 0.965))
    hot = risk_stage.volatility({}, {"069500.KS": _series(swings)})
    assert hot["state"] == "경계" and "VKOSPI 대신" in hot["evidence"]

    rising = [100.0 + i for i in range(220)]
    assert risk_stage.trend({"069500.KS": _series(rising)})["state"] == "정상"
    dipped = rising[:-1] + [100.0]       # 200일선 아래지만 50일선은 아직 오른다
    assert risk_stage.trend({"069500.KS": _series(dipped)})["state"] == "주의"
    falling = [300.0 - i for i in range(220)]
    slide = risk_stage.trend({"069500.KS": _series(falling), "SOXX": _series(rising)})
    assert slide["state"] == "경계" and "비트코인 일봉 0개" in slide["evidence"]
    assert risk_stage.trend({"069500.KS": _series(rising[:150])})["state"] == "미확인"

    assert risk_stage.credit({})["state"] == "미확인"
    base = dict(hy=3.0, hy_day="2026-12-03", hy_change=0.49, hy_rank=50, hy_count=800)
    assert risk_stage.credit(base)["state"] == "정상"
    assert risk_stage.credit(dict(base, hy_change=0.5))["state"] == "주의"
    assert risk_stage.credit(dict(base, hy_change=1.0))["state"] == "경계"
    assert risk_stage.credit(dict(base, hy_rank=90))["state"] == "경계"
    assert risk_stage.credit(dict(base, hy_rank=95, hy_count=100))["state"] == "정상"  # 표본이 짧으면 순위로 판정 안 함

    assert risk_stage.rate_move({})["state"] == "미확인"
    rate = dict(y10=4.5, y10_change=0.39, day="2026-12-03")
    assert risk_stage.rate_move(rate)["state"] == "정상"
    assert risk_stage.rate_move(dict(rate, y10_change=0.4))["state"] == "주의"
    assert risk_stage.rate_move(dict(rate, y10_change=0.6))["state"] == "경계"

    states = lambda *names: [dict(state=name) for name in names]
    assert risk_stage.market_stage(states("정상", "주의", "미확인")) == "정상"
    assert risk_stage.market_stage(states("주의", "주의")) == "주의"
    assert risk_stage.market_stage(states("경계")) == "주의"
    assert risk_stage.market_stage(states("경계", "경계", "주의")) == "경계"
    assert risk_stage.market_stage(states("경계", "경계", "경계")) == "위험"


def test_program_flow_needs_sixty_days_before_ranking(monkeypatch, tmp_path):
    row = dict(venue="KOSPI", category="전체", unit="억원", day="2026-12-03", five_day_net=-90)
    monkeypatch.setattr(risk_stage.market_review, "snapshot", lambda package: {"program": [row]})
    signal, history = risk_stage.flows(tmp_path, {})
    assert signal["state"] == "미확인" and history == {"2026-12-03": -9000.0}
    past = {day: float(i) for i, day in enumerate(_days(300, date(2026, 12, 2)))}
    signal, history = risk_stage.flows(tmp_path, past)
    assert len(history) == risk_stage.FLOW_KEEP and history["2026-12-03"] == -9000.0
    assert signal["state"] == "경계" and "-90억원" in signal["evidence"] and "외국인 수급 미수집" in signal["evidence"]


def test_dollar_hedge_checks_correlation_and_selloff_days():
    days, kr, good, bad = _days(61), [100.0], [1300.0], [1300.0]
    for i in range(60):
        move = -0.025 if i % 6 == 0 else (0.004 if i % 2 else -0.004)
        kr.append(kr[-1] * (1 + move))
        good.append(good[-1] * (1 - move / 2))    # 주식이 빠지는 날 달러가 오른다
        bad.append(bad[-1] * (1 + move / 2))      # 같이 빠진다
    shield = risk_stage.hedge({"KRW=X": list(zip(days, good)), "069500.KS": list(zip(days, kr))})
    assert shield["state"] == "정상" and "상관 -1.00" in shield["evidence"]
    broken = risk_stage.hedge({"KRW=X": list(zip(days, bad)), "069500.KS": list(zip(days, kr))})
    assert broken["state"] == "경계" and "금 미수집" in broken["evidence"]
    assert risk_stage.hedge({})["state"] == "미확인"


def test_schedule_counts_three_trading_days(monkeypatch):
    events = [dict(day="2026-12-09", title="미국 CPI", kind="지표"), dict(day="2026-12-07", title="행사", kind="기타")]
    monkeypatch.setattr(risk_stage.public_schedule, "upcoming", lambda package, now, days: list(events))
    assert risk_stage.schedule(None, NOW)["state"] == "주의"       # 금요일에서 3거래일 뒤가 수요일
    events[0]["day"] = "2026-12-10"
    assert risk_stage.schedule(None, NOW)["state"] == "정상"
    events.append(dict(day="2026-12-04", title="FOMC 의사록", kind="통화정책"))
    assert risk_stage.schedule(None, NOW)["state"] == "경계"


def _marks(package, rows):
    package.mkdir(exist_ok=True)
    with live_valuation.connection(package, write=True, account_history=True) as db:
        for stmt in price_history.PRIVATE_DDL:
            db.execute(stmt)
        db.executemany("INSERT INTO mark_day VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       [(day, pid, ccy, qty, price, value, None, None, None, None, None, None, "2026-12-04")
                        for day, pid, ccy, qty, price, value in rows])


def test_drawdown_uses_holding_period_returns_and_fx(tmp_path):
    pkg = tmp_path / "krw"
    days = _days(6)
    prices = (100, 110, 120, 100, 90, 92)
    quantities = (1, 1, 1, 3, 3, 3)   # 넷째 날 입고·매수로 수량이 늘어도 수익률에 섞이지 않는다
    _marks(pkg, [(d, "A", "KRW", str(q), str(p), str(q * p)) for d, q, p in zip(days, quantities, prices)])
    found = risk_stage.drawdown(pkg, [])
    # 지수 1.1 → 1.2(고점) → 1.0 → 0.9 → 0.92: 고점 대비 -23.3% → 위험(-20% 이하, -25% 초과)
    assert found["stage"] == "위험" and found["drawdown_pct"] == -23.3 and found["peak_day"] == days[2]

    # 현금은 수량 = 금액으로 기록된다. 입금으로 금액이 늘어도 수익률은 0이다.
    pkg_cash = tmp_path / "cash"
    _marks(pkg_cash, [(d, "A", "KRW", "1", "100", "100") for d in days]
           + [(d, "KRW", "KRW", amount, None, amount) for d, amount in zip(days, ("100", "100", "500", "500", "500", "500"))])
    assert risk_stage.drawdown(pkg_cash, []) == dict(stage="정상", drawdown_pct=0.0, peak_day=days[0], days=6,
                                                      first_day=days[0], last_day=days[-1])
    # 시세가 빠진 날(원장 평가액만 있는 날)과 시세가 있는 날 사이의 차이는 수익률로 세지 않는다.
    gap = tmp_path / "gap"
    _marks(gap, [(d, "A", "KRW", "1", None if i == 3 else "100", "60" if i == 3 else "100")
                 for i, d in enumerate(_days(8))])
    assert risk_stage.drawdown(gap, [])["drawdown_pct"] == 0.0

    pkg_usd = tmp_path / "usd"
    _marks(pkg_usd, [(d, "B", "USD", "1", "10", "10") for d in days[1:]])
    fx = [(days[0], 1000.0), (days[1], 1000.0), (days[2], 1100.0)]   # 이후는 직전 환율을 쓴다
    usd = risk_stage.drawdown(pkg_usd, fx)
    assert usd["stage"] == "정상" and usd["drawdown_pct"] == 0.0
    fx.append((days[3], 1000.0))
    assert risk_stage.drawdown(pkg_usd, fx)["drawdown_pct"] == -9.1
    assert risk_stage.drawdown(tmp_path / "none", fx) is None
    short = tmp_path / "short"
    _marks(short, [(d, "A", "KRW", "1", "100", "100") for d in days[:3]])
    assert risk_stage.drawdown(short, [])["stage"] == "미확인"


def test_holdings_report_counts_against_atr_line(tmp_path):
    key = ("KRX", "C1", "KRW")
    with live_valuation.connection(tmp_path, write=True) as db:
        price_history.install(db)
        bars = [(day, "100", "102", "98", "100") for day in _days(23)]
        price_history.persist(db, key, "https://example.org/daily", bars, NOW.isoformat())
    # ATR(22) = 4, 22거래일 최고가 102 → 재점검선 90, 10% 이내 경계 99.
    def marks(price):
        return [dict(provider="kis", marks=[dict(symbol="C1", currency="KRW", instrument=key, price=price),
                                            dict(symbol="C2", currency="KRW", instrument=("KRX", "C2", "KRW"), price="5"),
                                            dict(symbol="KRW", currency="KRW", price="1")])]
    def counted(price):
        found = risk_stage.holdings(tmp_path, marks(price))
        return {k: v for k, v in found.items() if k != "rows"}, found["rows"]
    near, rows = counted("95")
    assert near == dict(checked=1, near=1, breached=0, no_bars=1)
    assert rows == [dict(symbol="C1", currency="KRW", state="10% 이내", day=_days(23)[-1], line="90", price="95",
                         gap_pct=5.6)]
    breached, rows = counted("89.9")
    assert breached == dict(checked=1, near=0, breached=1, no_bars=1) and rows[0]["state"] == "이탈"
    assert counted("120") == (dict(checked=1, near=0, breached=0, no_bars=1), [])
    assert risk_stage.holdings(tmp_path, None) is None
    signal = risk_stage.holding_signal(dict(checked=1, near=0, breached=1, no_bars=1, rows=rows))
    assert signal["state"] == "경계" and "C1" not in signal["evidence"]
    # 종목 목록은 로컬 화면에만: 공개 요약에는 건수만, 행동 목록에는 이탈 건수만 남는다.
    doc = dict(stage="경계", holdings=dict(breached, rows=rows), signals=[signal])
    assert "C1" not in json.dumps(risk_stage.public(doc), ensure_ascii=False)
    must = [item for item in action_items.stage_items(doc, "/base") if item["title"].startswith("재점검선")]
    assert [(m["level"], m["title"], m["link"]) for m in must] == [("필수", "재점검선 이탈 1건", "/base/risks#recheck-lines")]
    assert "C1" not in json.dumps(must, ensure_ascii=False)


def test_refresh_keeps_drawdown_local_and_feeds_alerts_items_and_page(tmp_path, monkeypatch):
    pkg = tmp_path / "project"
    pkg.mkdir()
    monkeypatch.setattr(risk_stage.rates, "summary", lambda doc: dict(
        vix=31.0, vix_day="2026-12-03", hy=4.0, hy_day="2026-12-03", hy_change=1.2, hy_rank=80, hy_count=800,
        y10=4.5, y10_change=0.1, day="2026-12-03"))
    days = _days(6)
    _marks(pkg, [(d, "A", "KRW", "1", str(p), str(p)) for d, p in zip(days, (100, 110, 120, 100, 90, 92))])
    doc = risk_stage.refresh(pkg, accounts=[], now=NOW)
    # 시장: VIX 경계 + 하이일드 경계 = 경계 2개 → 경계. 낙폭 -23.3% → 위험. 높은 쪽을 쓴다.
    assert (doc["market"]["stage"], doc["portfolio"]["stage"], doc["stage"]) == ("경계", "위험", "위험")
    assert risk_stage.read(pkg)["portfolio"]["drawdown_pct"] == -23.3
    shown = risk_stage.public(doc)
    text = json.dumps(shown, ensure_ascii=False)
    assert shown["단계"] == "위험" and shown["포트폴리오 단계"] == "위험"
    assert "-23.3" not in text and "drawdown" not in text and "peak" not in text and days[2] not in text
    assert any("VKOSPI" in item for item in shown["미수집"])

    # 계좌 없이 다시 돌면 36시간 안의 보유분 점검 기록만 다시 쓴다.
    again = risk_stage.refresh(pkg, now=NOW + timedelta(hours=1))
    assert again["holdings"]["at"] == doc["holdings"]["at"]
    assert risk_stage.refresh(pkg, now=NOW + timedelta(days=2))["holdings"] is None

    assert alerts.evaluate(None, None, doc) == ["stage_danger"]
    assert alerts.evaluate(None, None, dict(stage="주의")) == []
    item, = action_items.stage_items(doc, "/base")
    assert item["level"] == "필수" and item["link"] == "/base/risks#risk-stage"
    assert action_items.stage_items(dict(stage="정상"), "/base") == []
    html = crash_risk_page._stage_panel(pkg)     # 로컬 화면에는 낙폭 수치를 보인다
    assert 'id="risk-stage"' in html and "-23.3%" in html and "받지 않는 신호" in html
    assert 'id="recheck-lines"' not in html     # 보유분 점검 기록이 비어 있으면 목록도 없다
    rows = [dict(symbol="C1", currency="KRW", state="이탈", day="2026-12-03", line="90", price="89.9", gap_pct=-0.1)]
    risk_stage.intel.update_json(pkg, risk_stage.FILE, {}, lambda old: dict(
        old, holdings=dict(checked=1, near=0, breached=1, no_bars=0, rows=rows, at=NOW.isoformat())))
    listed = crash_risk_page._stage_panel(pkg)
    assert 'id="recheck-lines"' in listed and "C1" in listed and "-0.1%" in listed


def test_cli_prints_stage_signals_and_counts_only(tmp_path, monkeypatch, capsys):
    from private_accounts.__main__ import run
    project = tmp_path.resolve() / "project"
    (project / "private_accounts").mkdir(parents=True)
    package = project / "private_accounts"
    _marks(package, [(d, "A", "KRW", "1", str(p), str(p)) for d, p in zip(_days(6), (100, 110, 120, 100, 90, 92))])
    monkeypatch.setattr(risk_stage.rates, "summary", lambda doc: dict(vix=20.0, vix_day="2026-12-03"))
    run(["risk-stage"], tmp_path.resolve() / "vault", project)
    out = json.loads(capsys.readouterr().out)
    assert out["단계"] == "위험" and out["시장 단계"] == "정상"
    assert set(out["보유분"]) == {"점검", "재점검선 이탈", "재점검선 10% 이내", "일봉 부족"}
    assert out["헤지 검토"]["계산 완료"] is False
    assert "-23.3" not in json.dumps(out, ensure_ascii=False)


def test_hedge_loss_room_and_volatility_drag_formulas():
    assert risk_stage.loss_room(None) == (None, None)
    assert risk_stage.loss_room(0.0) == (0.0, 0.25)
    d, room = risk_stage.loss_room(-20.0)
    assert round(d, 4) == 0.20 and round(room, 4) == 0.0625   # (0.25 - 0.20) / (1 - 0.20)
    assert risk_stage.loss_room(-25.0)[1] == 0.0
    assert risk_stage.loss_room(-30.0)[1] == 0.0

    assert risk_stage.volatility_drag(None) == (None, None)
    assert risk_stage.volatility_drag(40.0) == (-16.0, -1.3)   # 연 -16.0%, 월 약 -1.3%
    assert risk_stage.volatility_drag(66.0) == (-43.6, -3.6)   # 연 -43.6%, 월 약 -3.6%


def test_hedge_review_sizes_stay_local_and_check_public_semi_inverse(tmp_path, monkeypatch):
    pkg = tmp_path / "hedge_pkg"
    pkg.mkdir()
    monkeypatch.setattr(risk_stage.rates, "summary", lambda doc: dict(vix=32.0, vix_day="2026-12-03"))
    # KODEX 200 일봉 변동성을 넣어 공개 비용 추정이 계산되게 한다.
    swings = [100.0]
    for i in range(25):
        swings.append(swings[-1] * (1.03 if i % 2 else 0.97))
    monkeypatch.setattr(risk_stage, "macro_series", lambda package: {"069500.KS": _series(swings)})

    # 1) 공개 상장 목록에 2배 반도체 인버스만 있고 1배 반도체 인버스는 없을 때 → '없음'.
    with live_valuation.connection(pkg, write=True) as db:
        db.execute("INSERT INTO quote VALUES ('KRX','114800','KRW','KODEX 인버스','','1250','2026-12-03T06:30:00+00:00','CLOSE','','KOSPI',1,'2026-12-03T06:31:00+00:00')")
        db.execute("INSERT INTO quote VALUES ('KRX','520099','KRW','미래에셋 인버스 2X 반도체 ETN','','9000','2026-12-03T06:30:00+00:00','CLOSE','','KOSPI',1,'2026-12-03T06:31:00+00:00')")

    # 기록 고점 100 → 80: 낙폭 -20.0% → d=0.20, R = 0.05/0.80 = 6.25% (화면 6.2%).
    days = _days(6)
    _marks(pkg, [(d, "P1", "KRW", "1", str(p), str(p)) for d, p in zip(days, (100, 100, 100, 90, 85, 80))])
    # 총 1,000,000원: AI 주식 500,000원(-50%), 국내 일반 주식 450,000원(-50%), 원화 현금 50,000원(5.0%, 0%).
    # 복합 위기 손실 C = 475,000원(47.5%), 필요분 C - R = 41.25% (412,500원).
    accounts = [dict(
        provider="kis", account="main", as_of="2026-12-03T15:30:00+09:00",
        marks=[
            dict(symbol="005930", currency="KRW", qty="10", price="50000", value="500000"),
            dict(symbol="005380", currency="KRW", qty="2", price="225000", value="450000"),
            dict(symbol="KRW", currency="KRW", qty="50000", price="1", value="50000"),
        ],
    )]
    doc = risk_stage.refresh(pkg, accounts=accounts, now=NOW)
    hedge = doc["hedge"]
    assert hedge["calculated"] is True
    assert (hedge["room_pct"], hedge["crisis_loss_pct"], hedge["need_pct"]) == (6.2, 47.5, 41.2)
    assert (hedge["crisis_loss_krw"], hedge["need_krw"]) == (475000, 412500)
    assert (hedge["cash_pct"], hedge["cash_excess_pct"], hedge["cash_excess_krw"]) == (5.0, 0.0, 0)
    by_key = {r["key"]: r for r in hedge["instruments"]}
    assert by_key["semi"]["available"] is False and by_key["semi"]["product"] == "없음"
    assert by_key["semi"]["size_pct"] is None and by_key["semi"]["split_pct"] is None
    assert by_key["kospi200"]["size_pct"] == 82.5 and by_key["kospi200"]["size_krw"] == 825000
    assert by_key["ndx"]["size_pct"] == 117.9

    # 공개 요약에는 계산 완료 여부와 공개 비용 추정만 있고 규모·금액·비중·낙폭·종목코드는 절대 없어야 한다.
    pub = risk_stage.public(doc)
    pub_text = json.dumps(pub, ensure_ascii=False)
    assert pub["헤지 검토"]["계산 완료"] is True
    assert any(item["지수"] == "반도체" and item["상품"] == "없음" for item in pub["헤지 검토"]["수단"])
    assert any("월 -" in item["예상 변동성 끌림"] for item in pub["헤지 검토"]["수단"])
    for secret in ("475000", "412500", "825000", "47.5", "41.2", "82.5", "117.9", "6.2", "-20.0", "005930", "005380"):
        assert secret not in pub_text

    # 2) 공개 상장 목록에 1배 반도체 인버스(491630)가 있고 가설 원장 약세 시나리오가 전 종목 매칭될 때.
    with live_valuation.connection(pkg, write=True) as db:
        db.execute("INSERT INTO quote VALUES ('KRX','491630','KRW','RISE 미국반도체인버스(합성 H)','','5840','2026-12-03T06:30:00+00:00','CLOSE','','KOSPI',1,'2026-12-03T06:31:00+00:00')")
    monkeypatch.setattr("private_accounts.research_book.entries", lambda package: [
        dict(id="i1", created="2026-12-01T09:00:00+09:00", due="2027-05-01", result=None,
             a=dict(asset="삼성전자 (005930)", currency="KRW", bear="35000", entry="50000", bull="70000")),
        dict(id="i2", created="2026-12-01T09:00:00+09:00", due="2027-05-01", result=None,
             a=dict(asset="현대차 (005380)", currency="KRW", bear="180000", entry="225000", bull="280000")),
    ])
    doc2 = risk_stage.refresh(pkg, accounts=accounts, now=NOW)
    hedge2 = doc2["hedge"]
    by_key2 = {r["key"]: r for r in hedge2["instruments"]}
    assert by_key2["semi"]["available"] is True and "491630" in by_key2["semi"]["product"]
    # AI 500,000원(-30% → 150,000원) + 현대차 450,000원(-20% → 90,000원) = 동시 약세 240,000원 (24.0%)
    assert hedge2["bear"] == dict(complete=True, matched=2, total=2, loss_pct=24.0, loss_krw=240000)
    assert by_key2["semi"]["split_krw"] + by_key2["kospi200"]["split_krw"] == 825000

    # 계좌 인자 없이 36시간 안에 돌면 저장된 포트폴리오 기준을 재사용하고, 36시간이 지나면 보류한다.
    reused = risk_stage.refresh(pkg, now=NOW + timedelta(hours=2))
    assert reused["hedge"]["calculated"] is True and reused["hedge"]["need_krw"] == 412500
    expired = risk_stage.refresh(pkg, now=NOW + timedelta(days=2))
    assert expired["hedge"]["calculated"] is False

    # 로컬 화면(/risks)에는 규모·약세 시나리오·재원·해제/반증 조건이 모두 표시되고 인라인 스타일은 없다.
    risk_stage.refresh(pkg, accounts=accounts, now=NOW)
    html = crash_risk_page._stage_panel(pkg)
    assert 'id="hedge-review"' in html and "412,500원" in html and "동시 약세 시나리오 -24.0%" in html
    assert "해제 조건" in html and "반증 조건" in html and "재원 점검" in html
    assert 'style="' not in html

    # C <= R 이면 필요분 0, 추가 헤지 불필요.
    calm_accounts = [dict(
        provider="kis", account="main", as_of="2026-12-03T15:30:00+09:00",
        marks=[dict(symbol="005380", currency="KRW", qty="1", price="50000", value="50000"),
               dict(symbol="KRW", currency="KRW", qty="950000", price="1", value="950000")],
    )]
    calm_doc = risk_stage.refresh(pkg, accounts=calm_accounts, now=NOW)
    assert calm_doc["hedge"]["calculated"] is True and calm_doc["hedge"]["need_pct"] == 0.0
    assert "추가 헤지 불필요" in crash_risk_page._stage_panel(pkg)


def test_scheduled_filing_signal_joins_local_accounts_and_counts_receipts(tmp_path, monkeypatch):
    from agents import portfolio
    from private_accounts import evidence_pipeline as filings

    now = datetime.now(intel.KST)
    published = (now - timedelta(hours=1)).isoformat()
    def item(no, issuer, title):
        return (f"<item><title>(코스닥){issuer} - {title}</title><category>코스닥</category>"
                f"<link>https://dart.fss.or.kr/api/link.jsp?rcpNo=2026120400{no:04}</link>"
                f"<dc:creator>{issuer}</dc:creator><dc:date>{published}</dc:date></item>")

    hit = item(1, "가상회사", "주요사항보고서(전환사채권발행결정)")
    rows = hit * 2 + item(2, "가상회사", "주식등의대량보유상황보고서") + item(3, "다른회사", "유상증자결정")
    xml = ('<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>' + rows + '</channel></rss>').encode()
    calls = []
    assert filings.collect(tmp_path, lambda url: calls.append(url) or xml) == "수신"
    assert calls == [filings.RSS]
    checked = datetime.fromisoformat(filings.read(tmp_path)["risk_checked"])
    account = dict(provider="kis", marks=[dict(symbol="가상회사", currency="KRW")])
    monkeypatch.setattr(portfolio, "portfolio_accounts", lambda directory, package, quote_book: [account, account])
    doc = risk_stage.refresh(tmp_path, now=checked, filing_directory=tmp_path)
    signal = next(s for s in risk_stage.public(doc)["신호"] if s["이름"] == "보유분 공시")
    assert signal["근거"] == "위험 공시 1건" and signal["상태"] == "경계"
    assert "가상회사" not in json.dumps(doc, ensure_ascii=False)
    empty = [dict(provider="kis", marks=[])]
    assert risk_stage.filing_signal(tmp_path, empty, None, checked)["state"] == "정상"
    assert risk_stage.filing_signal(tmp_path, [], None, checked)["state"] == "미확인"
    assert filings.collect(tmp_path, lambda _: b"invalid") == "원천 미수신"
    assert risk_stage.filing_signal(tmp_path, empty, None, checked)["state"] == "미확인"
    assert risk_stage.filing_signal(tmp_path, [account], None, checked)["state"] == "경계"
    assert risk_stage.filing_signal(tmp_path, [account], None, checked + timedelta(days=4))["state"] == "미확인"
