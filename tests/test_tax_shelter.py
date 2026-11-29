import json
from datetime import date, datetime
from urllib.parse import urlsplit

from agents import intelligence as intel
from private_accounts import live_valuation, local_sources, store, tax_shelter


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
    assert res["usd_potential_saving"] is None
    assert res["usd_tax_estimate"] is None
    assert res["usd_net_unrealized"] is None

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


def _plan(pkg, **fields):
    local = pkg / ".local"
    local.mkdir(mode=0o700, exist_ok=True)
    path = local / tax_shelter.PLAN_FILE
    data = {"as_of": "2026-11-29", **fields}
    path.write_text("PERSONAL-PROSE\n```tax-inputs-2026\n" + json.dumps(data) + "\n```\n")
    path.chmod(0o600)
    return path


def test_confirmed_inputs_and_marked_losses_are_separate(tmp_path):
    pkg = tmp_path.resolve()
    book = live_valuation.QuoteBook([], [])
    book.fx = {"price": "1000"}
    accounts = [{"provider": "kis", "account": "synthetic", "marks": [
        {"symbol": "FIXTURE", "instrument": ("NASDAQ", "FIXTURE"), "currency": "USD",
         "value": "300", "gain": "-100"},
    ]}]

    def assess(**fields):
        _plan(pkg, **fields)
        return tax_shelter.assess(None, pkg, accounts=accounts, quote_book=book, today=date(2026, 11, 29))

    observed = assess(realized_net_krw=2600000, pension_savings_paid_krw=8000000, irp_paid_krw=1000000)
    assert observed["usd_tax_estimate"] == observed["usd_potential_saving"] == 22000
    assert observed["pension_room"] == 2000000
    partial = assess(realized_net_krw=0, irp_paid_krw=0)
    assert partial["usd_tax_estimate"] == partial["usd_potential_saving"] == 0
    assert partial["pension_room"] is None
    full = assess(pension_savings_paid_krw=0, irp_paid_krw=0)
    assert full["usd_potential_saving"] is None
    assert full["pension_room"] == 9000000
    for raw in ({"as_of": "2026-12-31"}, {"as_of": "2025-12-31"}, {"irp_paid_krw": -1},
                {"realized_net_krw": "1e10"}, {"isa_remaining_krw": True}):
        invalid = assess(**raw)
        assert not invalid["annual"] and "입력 오류" in invalid["input_status"]


def test_tax_pages_reread_workbook_and_private_plan(tmp_path, dashboard_http):
    from openpyxl import Workbook

    pkg = tmp_path.resolve() / "project"
    directory = tmp_path.resolve() / "vault"
    pkg.mkdir()
    plan = _plan(pkg, realized_net_krw=-123, isa_remaining_krw=98765)
    book = Workbook()
    sheet = book.active
    sheet.append([*local_sources.FIELDS, "시장", "종목코드"])
    sheet.append(["한국투자증권", "ISA", "EXAMPLE", 0, None, 2, 12340, 6170, 6170, "US", "EXAMPLE"])
    for col in (4, 7, 8, 9):
        sheet.cell(2, col).number_format = '"₩"#,##0'
    workbook = pkg / "accounts_stocks.xlsx"
    book.save(workbook)
    workbook.chmod(0o600)
    with dashboard_http(directory, pkg) as (url, client):
        def page(route):
            client.request("GET", urlsplit(url).path + route)
            response = client.getresponse()
            html = response.read().decode()
            assert response.status == 200
            assert "PERSONAL-PROSE" not in html
            return html

        first = page("/portfolio").split('id="tax-audit"', 1)[1].split("</section>", 1)[0]
        assert "12,340원" in first and "98,765원" in first and "-123원" in first
        _plan(pkg, realized_net_krw=0, isa_remaining_krw=34567)
        sheet.cell(2, 7).value = 45670
        book.save(workbook)
        second = page("/portfolio").split('id="tax-audit"', 1)[1].split("</section>", 1)[0]
        assert "45,670원" in second and "34,567원" in second and "98,765원" not in second
        assert "기실현 순손익 0원" in second and "34,567원" in page("/desk/manager")
        plan.write_text("PERSONAL-PROSE\n```tax-inputs-2026\n{")
        failed = page("/portfolio")
        assert "연간 입력 오류" in failed and "34,567원" not in failed
