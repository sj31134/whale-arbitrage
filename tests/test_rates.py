import json
from datetime import date, datetime, timedelta, timezone
from urllib.error import URLError

import pytest

from agents import intelligence as intel
from private_accounts import rates

HEAD = 'Date,"1 Mo","1.5 Month","2 Mo","3 Mo","4 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"\n'
# 2026-12-02에 재무부 연간 CSV에서 받은 실제 두 줄
REAL = ("12/01/2026,4.30,4.32,4.30,4.32,4.41,4.52,4.69,4.84,4.85,4.89,4.96,5.06,5.46,5.41\n"
        "11/30/2026,4.28,4.29,4.31,4.32,4.40,4.50,4.64,4.74,4.74,4.76,4.83,4.93,5.35,5.31\n")
NOW = datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc)


def business_days(end, count):
    days, day = [], end
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days


def treasury_csv(count=30):
    older = business_days(date(2026, 11, 27), count)
    lines = [f"{d:%m/%d/%Y},4,4,4,4,4,4,4,{4.50 + i / 100:.2f},4,4,4,{4.80 + i / 100:.2f},5,5\n" for i, d in enumerate(older)]
    return (HEAD + REAL + "".join(lines)).encode()


def vix_csv():
    days = business_days(date(2026, 11, 30), 30)[::-1]
    return ("DATE,OPEN,HIGH,LOW,CLOSE\n" + "".join(
        f"{d:%m/%d/%Y},20,21,19,{18 + i / 10:.6f}\n" for i, d in enumerate(days))).encode()


def fred_csv(series, value):
    return (f"observation_date,{series}\n2026-11-27,4.0\n2026-11-28,.\n2026-11-30,{value}\n2026-12-01,{value + 0.1:.2f}\n").encode()


def hy_csv(count=60):
    days = business_days(date(2026, 12, 1), count)[::-1]
    return ("observation_date,BAMLH0A0HYM2\n" + "".join(
        f"{d:%Y-%m-%d},{3 + i / 100:.2f}\n" for i, d in enumerate(days))).encode()


def fetcher(overrides=None):
    calls = []
    def fetch(source):
        url = source["url"]
        calls.append(url)
        for key, result in (overrides or {}).items():
            if key in url:
                if isinstance(result, Exception):
                    raise result
                return result
        if "treasury.gov" in url:
            return treasury_csv()
        if "cboe.com" in url:
            return vix_csv()
        if "BAMLH0A0HYM2" in url:
            return hy_csv()
        return fred_csv("DGS2", 4.74) if "DGS2" in url else fred_csv("DGS10", 4.93)
    fetch.calls = calls
    return fetch


def test_official_curve_is_parsed_in_date_order_and_rejects_bad_files():
    rows = rates.parse_treasury(treasury_csv())
    assert rows[-1] == ("2026-12-01", 4.84, 5.06) and rows[-2] == ("2026-11-30", 4.74, 4.93)
    assert [r[0] for r in rows] == sorted(r[0] for r in rows) and len(rows) == 32
    with pytest.raises(ValueError):
        rates.parse_treasury(b"Date,2 Yr\n12/01/2026,4.8\n")
    with pytest.raises(ValueError):
        rates.parse_treasury((HEAD + REAL + REAL).encode())
    with pytest.raises(ValueError):
        rates.parse_treasury((HEAD + REAL.replace("5.06", "50.6")).encode())
    assert rates.parse_fred(fred_csv("DGS2", 4.74), "DGS2")[-2:] == [("2026-11-30", 4.74), ("2026-12-01", 4.84)]
    with pytest.raises(ValueError):
        rates.parse_fred(fred_csv("DGS2", 4.74), "DGS10")


def test_refresh_stores_three_sources_and_summary_cross_checks(tmp_path):
    fetch = fetcher()
    assert rates.refresh(tmp_path, fetcher=fetch, now=NOW) == dict.fromkeys(("treasury", "vix", "fred", "hy"), "수집 완료")
    # 하이일드는 약 3년 전부터 받는다(FRED는 이 계열을 3년치만 공개).
    hy_url, = (url for url in fetch.calls if "BAMLH0A0HYM2" in url)
    assert "cosd=2023-11-23" in hy_url
    assert sum("treasury.gov" in url for url in fetch.calls) == 1 and "par-yield-curve-rates-2026.csv" in fetch.calls[0]
    info = rates.summary(rates.read(tmp_path))
    assert (info["day"], info["y2"], info["y10"], info["slope"], info["origin"]) == ("2026-12-01", 4.84, 5.06, 0.22, "미 재무부")
    assert info["cross"] == "FRED와 일치" and info["y10_change"] is not None and info["vix"] == 20.9
    html = rates.panel(tmp_path)
    assert 'id="rates-panel"' in html and "5.06%" in html and "한국은행 통계 키" in html and "style=" not in html
    saved = (tmp_path / ".local" / rates.FILE)
    assert saved.stat().st_mode & 0o777 == 0o600 and len(json.loads(saved.read_text())["treasury"]["rows"]) == 32
    # 60일 동안 하루 0.01%p씩 올랐다: 지금 3.59%, 20영업일 전 3.39%, 저장 기간 중 가장 높다.
    assert (info["hy"], info["hy_change"], info["hy_rank"], info["hy_count"]) == (3.59, 0.2, 100, 60)
    assert "미 하이일드 스프레드" in html and "FRED(ICE BofA)" in html


def test_a_failed_source_keeps_the_last_good_rows_and_names_the_reason(tmp_path):
    rates.refresh(tmp_path, fetcher=fetcher(), now=NOW)
    states = rates.refresh(tmp_path, fetcher=fetcher({"treasury.gov": URLError(TimeoutError()), "cboe.com": b"<html>"}),
                           now=NOW + timedelta(hours=1))
    assert states == {"treasury": "원천 응답 시간 초과", "vix": "원천 형식·자료 확인 필요", "fred": "수집 완료", "hy": "수집 완료"}
    doc = rates.read(tmp_path)
    assert doc["treasury"]["rows"][-1][0] == "2026-12-01" and doc["treasury"]["success"] < doc["treasury"]["attempt"]
    assert "재무부 원천 응답 시간 초과" in rates.panel(tmp_path)


def test_fred_fills_in_when_treasury_was_never_received_and_mismatch_is_reported(tmp_path):
    rates.refresh(tmp_path, fetcher=fetcher({"treasury.gov": URLError(OSError())}), now=NOW)
    info = rates.summary(rates.read(tmp_path))
    assert info["origin"] == "FRED" and info["day"] == "2026-12-01" and info["y2_change"] is None
    other = tmp_path / "b"
    other.mkdir()
    rates.refresh(other, fetcher=fetcher({"DGS10": fred_csv("DGS10", 5.2)}), now=NOW)
    assert rates.summary(rates.read(other))["cross"] == "FRED와 최대 0.24%p 차이"
    assert "아직 받은 자료가 없습니다" in rates.panel(tmp_path / "empty")


def test_january_reads_the_previous_year_too(tmp_path):
    def fetch(source):
        fetch.urls.append(source["url"])
        if "2027" in source["url"]:
            return (HEAD + "01/04/2027,4,4,4,4,4,4,4,4.80,4,4,4,5.00,5,5\n").encode()
        if "treasury.gov" in source["url"]:
            return treasury_csv()
        return vix_csv() if "cboe" in source["url"] else fred_csv("DGS2" if "DGS2" in source["url"] else "DGS10", 4.8)
    fetch.urls = []
    rates.refresh(tmp_path, fetcher=fetch, now=datetime(2027, 1, 5, tzinfo=timezone.utc))
    assert [u[-8:] for u in fetch.urls if "treasury" in u] == ["2027.csv", "2026.csv"]
    assert rates.read(tmp_path)["treasury"]["rows"][-1] == ["2027-01-04", 4.8, 5.0]
