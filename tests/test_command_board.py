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
        dict(provider="kis", account="IRP", marks=[mark("가나전자", "KRW", 3000000, 90000, 500000, "70000"),
                                                    mark("KRW", "KRW", 1000000, state="통화 잔액")]),
        dict(provider="kis", account="ISA", marks=[mark("가나전자", "KRW", 1000000, 30000, 100000, "70000"),
                                                    mark("ABCD", "USD", 1000, -50, 100, "50.00", instrument=("NASDAQ", "ABCD", "USD"))]),
        dict(provider="binance", account="현물", marks=[mark("ZZZ", "EUR", 500, 1, 1, "5")]),
    ]


def test_same_stock_in_two_accounts_becomes_one_row_in_won():
    merged = board.merge(accounts(), RATES)
    rows = {row["name"]: row for row in merged["rows"]}
    assert list(rows) == ["가나전자", "ABCD", "ZZZ"]
    first = rows["가나전자"]
    assert len(first["accounts"]) == 2 and first["value"] == 4000000 and first["lines"] == 2
    assert round(first["day_pct"], 4) == round(Decimal(120000) / Decimal(3880000) * 100, 4)
    assert rows["ABCD"]["value"] == 1400000 and rows["ABCD"]["day_pct"] < 0
    assert merged["cash"] == 1000000 and merged["total"] == 6400000 and merged["unvalued"] == 1
    assert round(first["weight"], 2) == Decimal("62.50") and rows["ZZZ"]["weight"] is None
    assert board.merge(accounts(), {"USD/KRW": None, "USDT/USD": None})["unvalued"] == 2


def test_board_shows_only_what_helps_a_decision_and_uses_no_inline_style(tmp_path):
    items = [dict(level="참고", title="c", detail="d", link="#today-actions", label="l"),
             dict(level="필수", title="먼저 볼 일", detail="d", link="/x", label="l"),
             dict(level="권장", title="b", detail="d", link="/x", label="l"), dict(level="참고", title="넷째", detail="d", link="/x", label="l")]
    merged = board.merge(accounts(), RATES)
    ideas = [dict(id="a" * 32, due="2027-03-02", result=None,
                  a=dict(asset="가나전자 (000000)", currency="KRW", bear="75000", entry="80000", bull="90000"))]
    html = (board.hero(None, merged, NOW, (NOW - timedelta(seconds=30)).isoformat()) + board.actions(items, "")
            + board.holdings(merged, ideas, "") + board.context(tmp_path, NOW, "/base"))
    assert "style=" not in html and html.count('data-watch') == 4 and html.count("data-revision=") == 4
    assert html.index("먼저 볼 일") < html.index(">b<") and "넷째" not in html and "외 1건 보기" in html
    assert "2개 계좌 합산" in html and "국내 장중" in html and "미국 장외" in html and "pulse-live" in html
    assert "가설 철회 조건 도달" in html and "약세 값 아래" in html and 'class="track"' in html
    assert "오늘 4.8% 하락" in html and "시세 확인 필요" in html          # ABCD 급락, 환산 못 한 ZZZ
    assert "자료 대기" in html and "적어 둔 일정 없음" in html and "오늘 기록 없음" in html
    assert "보유 종목이 없습니다" in board.holdings(board.merge([], RATES), [], "")
    assert "남은 일 없음" in board.actions([], "")


def test_idea_matches_by_name_or_listed_symbol_and_other_currency_gets_no_track():
    merged = board.merge(accounts(), RATES)
    rows = {row["name"]: row for row in merged["rows"]}
    usd = dict(id="b" * 32, due="2027-01-01", result=None, a=dict(asset="다른 이름 (ABCD)", currency="USD", bear="40", entry="45", bull="60"))
    krw = dict(usd, a=dict(usd["a"], currency="KRW"))
    assert board.idea_for(rows["ABCD"], [usd]) is usd and board.idea_for(rows["가나전자"], [usd]) is None
    track = board._track(rows["ABCD"], usd)
    assert track["now"] == 50.0 and not track["below"] and board._track(rows["ABCD"], krw) is None
    assert board.session(datetime(2026, 12, 5, 10, 0, tzinfo=intel.KST)) == {"KR": False, "US": False}
