from decimal import Decimal

from agents import intelligence as intel
from private_accounts import account_performance, daily_review, performance_attribution as pa


def setup(tmp_path):
    package = tmp_path.resolve() / "private_accounts"
    package.mkdir()
    (package / ".local").mkdir(mode=0o700)
    def point(account, day, value, currency="KRW"):
        return dict(provider="kis", account=account, currency=currency, as_of=f"2026-11-{day:02d}T15:30:00+09:00", value=value, source="workbook")
    history = {"2026-11-03": {"valuations": [point("irp", 3, "1000"), point("isa", 3, "2000")]},
               "2026-11-10": {"valuations": [point("irp", 10, "1100"), point("isa", 10, "1500")]},
               "2026-11-17": {"valuations": [point("irp", 17, "1050"), point("isa", 17, "1800")]}}
    intel.update_json(package, daily_review.FILE, {}, lambda doc: history)
    return package


def reconcile(package, account, gain, rate):
    for key, (first, last) in account_performance.intervals(package).items():
        if first["account"] == account and first["as_of"].startswith("2026-11-03"):
            record = dict(begin=first["as_of"], end=last["as_of"], flows=[], gain=gain, rate=rate)
            intel.update_json(package, account_performance.FILE, {}, lambda doc: {**doc, key: [dict(recorded="x", data=record)]})


def test_only_reconciled_periods_are_attributed_and_shares_sum_by_currency(tmp_path):
    package = setup(tmp_path)
    assert pa.reconciled(package) == [] and "대조를 마친 기간이 없습니다" in pa.panel(package)
    reconcile(package, "irp", "100", "10")
    reconcile(package, "isa", "-300", "-15")
    summary = pa.summarize(pa.reconciled(package))
    krw = summary["KRW"]
    assert krw["gain"] == Decimal("-200") and krw["base"] == Decimal("3000")
    assert krw["accounts"][("kis", "irp")]["share"] == Decimal("25") and krw["accounts"][("kis", "isa")]["share"] == Decimal("-75")
    html = pa.panel(package)
    assert 'id="attribution"' in html and "amount-loss" in html and "-75.0%" in html


def test_drawdown_uses_peak_to_trough_of_saved_valuations(tmp_path):
    falls = pa.drawdowns(setup(tmp_path))
    assert falls[("kis", "isa", "KRW")] == Decimal("-25") and round(falls[("kis", "irp", "KRW")], 2) == Decimal("-4.55")
