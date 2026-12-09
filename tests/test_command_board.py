from datetime import datetime, timedelta
from decimal import Decimal

from agents import intelligence as intel
from private_accounts import command_board as board

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=intel.KST)
RATES = {"USD/KRW": Decimal("1400"), "USDT/USD": Decimal("1")}


def mark(symbol, currency, value, change=None, gain=None, price=None, state="수신", instrument=None):
    return dict(symbol=symbol, currency=currency, value=Decimal(value), change=None if change is None else Decimal(change),
                gain=None if gain is None else Decimal(gain), market_price=price, market_currency=currency, state=state,
                instrument=instrument, at=(NOW - timedelta(seconds=30)).isoformat())


def accounts():
    return [
        dict(provider="kis", account="IRP", marks=[mark("가나전자", "KRW", 3000000, 90000, 500000, "70000", instrument=KRX),
                                                    mark("KRW", "KRW", 1000000, state="통화 잔액")]),
        dict(provider="kis", account="ISA", marks=[mark("가나전자", "KRW", 1000000, 30000, 100000, "70000", instrument=KRX),
                                                    dict(mark("ABCD", "USD", 1000, -50, 100, "50.00", instrument=NASDAQ), at="2026-11-30T21:00:00+00:00")]),
        dict(provider="binance", account="현물", marks=[mark("ZZZ", "EUR", 500, 1, 1, "5")]),
    ]


KRX = ("KRX", "000000", "KRW")
NASDAQ = ("NASDAQ", "ABCD", "USD")
BARS = {KRX: [("2026-11-27", Decimal("60000")), ("2026-11-30", Decimal("68000")), ("2026-12-01", Decimal("69000")),
              ("2026-12-02", Decimal("69900"))],              # 장중 일봉이 섞여 있어도 오늘 것은 쓰지 않는다
        NASDAQ: [("2026-11-26", Decimal("51")), ("2026-11-27", Decimal("52")), ("2026-11-30", Decimal("50"))]}


def test_same_stock_in_two_accounts_becomes_one_row_in_won():
    merged = board.merge(accounts(), RATES, BARS)
    rows = {row["name"]: row for row in merged["rows"]}
    assert list(rows) == ["가나전자", "ABCD", "ZZZ"]
    first = rows["가나전자"]
    assert len(first["accounts"]) == 2 and first["value"] == 4000000 and first["lines"] == 2
    assert round(first["day_pct"], 4) == round((Decimal(70000) / 69000 - 1) * 100, 4)
    assert round(rows["ABCD"]["day_pct"], 4) == round((Decimal(50) / 52 - 1) * 100, 4)   # 11/30 시세 → 11/27 종가 대비
    assert merged["cash"] == 1000000 and merged["total"] == 6400000 and merged["unvalued"] == 1
    assert round(first["weight"], 2) == Decimal("62.50") and rows["ZZZ"]["weight"] is None
    assert board.merge(accounts(), {"USD/KRW": None, "USDT/USD": None})["unvalued"] == 2


def test_board_shows_only_what_helps_a_decision_and_uses_no_inline_style(tmp_path):
    items = [dict(level="참고", title="c", detail="d", link="#today-actions", label="l"),
             dict(level="필수", title="먼저 볼 일", detail="d", link="/x", label="l"),
             dict(level="권장", title="b", detail="d", link="/x", label="l"), dict(level="참고", title="넷째", detail="d", link="/x", label="l")]
    merged = board.merge(accounts(), RATES, BARS)
    ideas = [dict(id="a" * 32, due="2027-03-02", result=None,
                  a=dict(asset="가나전자 (000000)", currency="KRW", bear="75000", entry="80000", bull="90000"))]
    html = (board.hero(None, merged, NOW, (NOW - timedelta(seconds=30)).isoformat()) + board.actions(items, "")
            + board.holdings(merged, ideas, "") + board.context(tmp_path, NOW, "/base"))
    assert "style=" not in html and html.count('data-watch') == 4 and html.count("data-revision=") == 4
    assert html.index("먼저 볼 일") < html.index(">b<") and "넷째" not in html and "외 1건 보기" in html
    assert "2개 계좌 합산" in html and "국내 장중" in html and "미국 장외" in html and "pulse-live" in html
    assert "가설 철회 조건 도달" in html and 'class="track"' not in html and "비중" not in board.holdings(merged, ideas, "")
    assert "▼ 3.85%" in html and "시세 확인 필요" in html          # ABCD 하락, 환산 못 한 ZZZ
    assert "11.30 거래일 기준" in html and "전일 종가 미확인" in html and "2/3종목" in html
    assert "자료 대기" in html and "적어 둔 일정 없음" in html and "오늘 기록 없음" in html
    assert "보유 종목이 없습니다" in board.holdings(board.merge([], RATES), [], "")
    assert "남은 일 없음" in board.actions([], "")


def test_idea_matches_by_name_or_listed_symbol_and_other_currency_gets_no_track():
    merged = board.merge(accounts(), RATES, BARS)
    rows = {row["name"]: row for row in merged["rows"]}
    usd = dict(id="b" * 32, due="2027-01-01", result=None, a=dict(asset="다른 이름 (ABCD)", currency="USD", bear="40", entry="45", bull="60"))
    krw = dict(usd, a=dict(usd["a"], currency="KRW"))
    assert board.idea_for(rows["ABCD"], [usd]) is usd and board.idea_for(rows["가나전자"], [usd]) is None
    listed = dict(usd, a=dict(usd["a"], asset="토큰 (BINANCE:ABCD)"))
    assert board.idea_for(rows["ABCD"], [listed]) is listed
    assert board.idea_for(rows["ABCD"], [dict(usd, a=dict(usd["a"], asset="에이비 (NASDAQ:ABCD)"))])
    old, new = dict(usd, created="2026-11-27T10:00+09:00"), dict(usd, created="2026-12-09T22:00+09:00")
    assert board.idea_for(rows["ABCD"], [old, new]) is new
    track = board._track(rows["ABCD"], usd)
    assert track["now"] == 50.0 and not track["below"] and board._track(rows["ABCD"], krw) is None
    assert board.session(datetime(2026, 12, 5, 10, 0, tzinfo=intel.KST)) == {"KR": False, "US": False}


def test_today_move_ignores_the_ledger_change_and_reference_closes():
    """2026-12-02 실제 사례: 원장 저장(11/22) 이후 누적 +11%가 오늘 등락으로 보였다. 정규장 종가 대비 +1.09%가 맞다."""
    held = [dict(provider="kis", account="A", marks=[dict(mark("삼성전자", "KRW", 1953000, 193000, 0, "195300",
                                                             instrument=("KRX", "005930", "KRW")), at="2026-12-02T05:13:21+00:00")])]
    bars = {("KRX", "005930", "KRW"): [("2026-11-27", Decimal("179100")), ("2026-11-30", Decimal("191700")),
                                       ("2026-12-01", Decimal("193200"))]}
    row = board.merge(held, RATES, bars)["rows"][0]
    assert round(row["day_pct"], 2) == Decimal("1.09") and round(row["change"]) == 21000
    assert board.merge(held, RATES, {})["rows"][0]["day_pct"] is None          # 일봉이 없으면 미확인, 원장 변동으로 채우지 않는다
    stale = {("KRX", "005930", "KRW"): [("2026-11-10", Decimal("150000"))]}
    assert board.merge(held, RATES, stale)["rows"][0]["day_pct"] is None        # 일주일 넘게 지난 종가는 전일 종가가 아니다


def test_same_stock_across_accounts_shows_weighted_average_cost_price_return_and_today():
    """계좌별 수량과 매입금액(평가액-손익)을 각각 더해 평균 매입가를 낸다. 단순 평균이 아니다."""
    krx = ("KRX", "005935", "KRW")
    def held(account, qty, value, gain):
        return dict(provider="kis", account=account,
                    marks=[dict(mark("삼성전자우", "KRW", value, None, gain, "158500", instrument=krx), qty=str(qty), price=Decimal("158500"))])
    accts = [held("A", 10, 1585000, 185000), held("B", 30, 4755000, 255000), held("C", 20, 3170000, 470000)]
    bars = {krx: [("2026-11-30", Decimal("160000")), ("2026-12-01", Decimal("164900"))]}
    row = board.merge(accts, RATES, bars)["rows"][0]
    assert row["qty"] == 60 and row["unit_currency"] == "KRW"
    assert round(row["avg_cost"], 2) == Decimal("143333.33")        # 8,600,000 / 60 (단순 평균 141,666이 아니다)
    assert row["price_now"] == 158500
    assert round(row["unit_gain_pct"], 2) == Decimal("10.58")
    html = board.holdings(board.merge(accts, RATES, bars), [], "")
    for text in ("3개 계좌 합산 · 총 60주", "평균 매입가", "143,333원", "158,500원", "+10.58%", "▼ 3.88%", "12.02 거래일 기준"):
        assert text in html, text
    assert "style=" not in html


def test_average_cost_is_unknown_when_a_line_lacks_cost_or_currencies_differ():
    krx = ("KRX", "005935", "KRW")
    known = dict(mark("가", "KRW", 1000, None, 100, "100", instrument=krx), qty="10", price=Decimal("100"))
    blind = dict(mark("가", "KRW", 1000, None, None, "100", instrument=krx), qty="10", price=Decimal("100"))
    row = board.merge([dict(provider="kis", account="A", marks=[known]), dict(provider="kis", account="B", marks=[blind])], RATES)["rows"][0]
    assert row["avg_cost"] is None and row["price_now"] == 100 and row["qty"] == 20
    usd = dict(mark("가", "USD", 10, None, 1, "1", instrument=krx), qty="10", price=Decimal("1"))
    mixed = board.merge([dict(provider="kis", account="A", marks=[known]), dict(provider="kis", account="B", marks=[usd])], RATES)["rows"][0]
    assert mixed["avg_cost"] is None and mixed["qty"] is None
    assert "평균 매입가</dt><dd>미확인" in board.holdings(board.merge([dict(provider="kis", account="B", marks=[blind])], RATES), [], "")


def test_listed_share_and_its_token_show_the_exchange_price_and_move():
    """미국 상장 주식과 같은 종목의 바이낸스 토큰을 합치면 현재가는 상장 시장 종가, 오늘 등락도 상장 시장 기준이다."""
    us = ("NASDAQ", "TSTA", "USD")
    listed = dict(mark("TSTA", "USD", 1000, None, 200, "100", instrument=us), qty="10", price=Decimal("100"))
    token = dict(mark("TSTA", "USD", 495, None, 95, "99", instrument=("binance", "TSTA", "USDT")), qty="5", price=Decimal("99"))
    accts = [dict(provider="kis", account="US", marks=[listed]), dict(provider="binance", account="현물", marks=[token])]
    bars = {us: [("2026-11-27", Decimal("100")), ("2026-11-30", Decimal("104"))]}
    row = board.merge(accts, RATES, bars)["rows"][0]
    assert row["qty"] == 15 and row["price_now"] == 100
    assert round(row["avg_cost"], 4) == Decimal("80")              # (800 + 400) / 15
    assert round(row["unit_gain_pct"], 2) == Decimal("25.00")       # 100 / 80 - 1
    assert row["day_pct"] is not None and round(row["day_pct"], 2) == round((Decimal(100) / 104 - 1) * 100, 2)
