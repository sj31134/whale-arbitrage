from datetime import date, datetime
from decimal import Decimal
from urllib.parse import urlsplit

from agents import intelligence as intel
from private_accounts import store, tax_shelter


def test_tax_shelter_asset_location_and_usd_tlh():
    synthetic_accounts = [
        {
            "provider": "kis",
            "account": "isa",
            "marks": [
                {
                    "symbol": "TIGER 미국S&P500",
                    "currency": "KRW",
                    "value": "15000000",
                    "gain": "1200000",
                    "rate": 8.7,
                    "state": "평가",
                    "instrument": ("KRX", "360750"),
                },
                {
                    "symbol": "삼성전자",
                    "currency": "KRW",
                    "value": "5000000",
                    "gain": "500000",
                    "rate": 11.1,
                    "state": "평가",
                    "instrument": ("KRX", "005930"),
                },
            ],
        },
        {
            "provider": "mirae",
            "account": "main",
            "marks": [
                {
                    "symbol": "메리츠금융지주",
                    "currency": "KRW",
                    "value": "10000000",
                    "gain": "800000",
                    "rate": 8.7,
                    "state": "평가",
                    "instrument": ("KRX", "138040"),
                },
                {
                    "symbol": "TIGER 일본반도체FACTSET",
                    "currency": "KRW",
                    "value": "4000000",
                    "gain": "-400000",
                    "rate": -9.1,
                    "state": "평가",
                    "instrument": ("KRX", "465660"),
                },
                {
                    "symbol": "NVDA",
                    "currency": "USD",
                    "value": "6000",
                    "gain": "3000",
                    "rate": 100.0,
                    "state": "평가",
                    "instrument": ("NASDAQ", "NVDA"),
                },
                {
                    "symbol": "INTC",
                    "currency": "USD",
                    "value": "2000",
                    "gain": "-1500",
                    "rate": -42.8,
                    "state": "평가",
                    "instrument": ("NASDAQ", "INTC"),
                },
            ],
        },
        {
            "provider": "kis",
            "account": "irp",
            "marks": [
                {
                    "symbol": "KRW",
                    "currency": "KRW",
                    "value": "3000000",
                    "gain": None,
                    "rate": None,
                    "state": "통화 잔액",
                    "instrument": None,
                },
            ],
        },
    ]

    res = tax_shelter.assess(None, None, quote_book=None, accounts=synthetic_accounts, today=date(2026, 11, 29))
    assert res["total_non_cash"] == 6
    assert res["has_isa"] is True
    assert res["has_pension"] is True
    assert res["has_general_usd"] is True
    assert res["usd_potential_saving"] > Decimal(0)

    by_sym = {h["symbol"]: h for h in res["holding_rows"]}
    assert by_sym["TIGER 미국S&P500"]["fit"] == "최적 배치"
    assert by_sym["삼성전자"]["fit"] == "기회비용 주의"
    assert by_sym["메리츠금융지주"]["fit"] == "적정 배치"
    assert by_sym["TIGER 일본반도체FACTSET"]["fit"] == "이전 검토 (과세 누수)"
    assert by_sym["INTC"]["fit"] == "손익통산 타깃"
    assert any("12-31" in a["deadline"] for a in res["dec_actions"])
    assert any("12-29" in a["deadline"] for a in res["dec_actions"])


def test_tax_audit_rendered_on_portfolio_and_manager_routes(tmp_path, dashboard_http):
    pkg = tmp_path.resolve() / "project"
    directory = tmp_path.resolve() / "vault"
    pkg.mkdir()
    now = datetime(2026, 11, 29, 12, 0, tzinfo=intel.KST)

    with store.database(directory, True) as db:
        store.save(
            db,
            "kis",
            "isa",
            now.isoformat(),
            [("360750", "KRW", "100", "2000000"), ("KRW", "KRW", "500000", "500000")],
        )

    with dashboard_http(directory, pkg) as (url, client):
        u = urlsplit(url)
        client.request("GET", u.path + "/portfolio")
        resp = client.getresponse()
        body = resp.read().decode()
        assert resp.status == 200
        assert 'id="tax-audit"' in body
        assert "2026 한국 절세 정책 진단" in body
        assert "12/29" in body and "12/31" in body

        client.request("GET", u.path + "/desk/manager")
        m_resp = client.getresponse()
        m_body = m_resp.read().decode()
        assert m_resp.status == 200
        assert "2026 절세 배치" in m_body
