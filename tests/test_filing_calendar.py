import json
from datetime import date, datetime

from agents import intelligence as intel
from private_accounts import filing_calendar as fc

NOW = datetime(2026, 11, 30, 23, 0, tzinfo=intel.KST)


def package_dir(tmp_path):
    package = tmp_path.resolve() / "private_accounts"
    package.mkdir()
    (package / ".local").mkdir(mode=0o700)
    return package


def page(n, total, items):
    return json.dumps(dict(status="000", page_no=n, total_page=total, list=items)).encode()


def item(no, corp, name="분기보고서 (2026.09)", day="20261113", code="000001"):
    return dict(rcept_no=no, corp_name=corp, stock_code=code, corp_cls="Y", report_nm=name, rcept_dt=day)


def test_deadlines_roll_weekends_forward_and_stay_in_window():
    rows = fc.upcoming_deadlines(date(2026, 11, 1), days=160)
    assert [(r["name"], r["due"]) for r in rows] == [("3분기보고서", "2026-11-16"), ("사업보고서", "2027-03-31")]
    assert rows[0]["left"] == 15


def test_collect_pages_market_wide_list_without_company_filter(tmp_path):
    package, asked = package_dir(tmp_path), []

    def fetch(source):
        asked.append(dict(source))
        n = source["page_no"]
        return page(n, 2, [item(f"2026111300000{n}", f"시험회사{n}"), dict(rcept_no="bad", rcept_dt="x")])

    result = fc.collect(package, fetch=fetch, now=NOW)
    assert result == dict(status="수집 완료", rows=2, pages=2)
    assert [s["page_no"] for s in asked] == [1, 2] and all(set(s) == {"kind", "url", "page_no"} for s in asked)
    saved = fc.read(package)
    assert saved["rows"][0]["no"] == "20261113000002" and saved["rows"][0]["date"] == "2026-11-13"


def test_failed_collect_keeps_previous_rows(tmp_path):
    package = package_dir(tmp_path)
    fc.collect(package, fetch=lambda s: page(1, 1, [item("20261113000001", "시험회사")]), now=NOW)

    def broken(source):
        raise OSError("network down")

    result = fc.collect(package, fetch=broken, now=NOW)
    assert result["rows"] == 0 and result["status"].startswith("수집 실패")
    saved = fc.read(package)
    assert len(saved["rows"]) == 1 and saved["status"].startswith("수집 실패")


def test_panel_matches_holdings_locally_and_explains_empty_states(tmp_path):
    package = package_dir(tmp_path)
    empty = fc.panel(package, [], now=NOW)
    assert 'id="filing-calendar"' in empty and "filings --refresh" in empty and "사업보고서" in empty
    fc.collect(package, fetch=lambda s: page(1, 1, [item("20261113000001", "(주)시험 회사"), item("20261113000002", "다른회사")]), now=NOW)
    accounts = [dict(holdings=[dict(symbol="시험회사", currency="KRW")])]
    html = fc.panel(package, accounts, now=NOW)
    assert "rcpNo=20261113000001" in html and "rcpNo=20261113000002" not in html
    assert "이름이 같은 회사가 없습니다" in fc.panel(package, [dict(holdings=[dict(symbol="없는종목")])], now=NOW)
    assert fc.is_stale({}, NOW) and not fc.is_stale(fc.read(package), NOW)
