from decimal import Decimal

from private_accounts import monitor


def pos(provider, account, symbol, weight, role=None, currency="KRW"):
    return dict(provider=provider, account=account, currency=currency, symbol=symbol, weight_pct=weight, role=role,
                tasks={}, as_of="2026-11-30T15:30:00+09:00")


POSITIONS = [pos("kis", "irp", "시험 주식", "60", "equities"), pos("kis", "irp", "현금", "40", "cash"),
             pos("binance", "spot", "TEST", "100", "crypto", "USD")]


def test_buckets_weight_shocks_inside_each_account():
    buckets = monitor.stress_buckets(POSITIONS, monitor.STRESS_PRESETS["severe"][1])
    assert buckets[("kis", "irp", "KRW")]["change"] == Decimal("-18")
    assert buckets[("binance", "spot", "USD")]["change"] == Decimal("-50")


def test_board_compares_every_assumption_and_cash_share_after_shock():
    limits = dict(total_krw=Decimal("1000"), cash_krw=Decimal("300"),
                  account_totals={("kis", "irp", "KRW"): Decimal("700"), ("binance", "spot", "USD"): Decimal("300")})
    html = monitor.scenario_board(POSITIONS, limits)
    assert 'id="scenarios"' in html and "2008 위기형 가정" in html
    assert "-27.60%" in html and "41.4%" in html and "지금 30.0%" in html
    waiting = monitor.scenario_board(POSITIONS, dict(total_krw=None, cash_krw=None, account_totals={}))
    assert "원화 환산" in waiting and "<tfoot>" not in waiting
    assert "평가할 보유 자료가 없습니다" in monitor.scenario_board([], {})
