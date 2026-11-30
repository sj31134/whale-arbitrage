from datetime import datetime

import pytest

from agents import intelligence
from private_accounts import market_batch as batch


@pytest.mark.parametrize("market", ["KR", "US"])
def test_scheduled_entry_point_records_each_stage_and_retry(tmp_path, monkeypatch, market):
    days = {"KR": "2025-05-20", "US": "2025-05-20"}
    monkeypatch.setattr(batch.discovery, "price_window", lambda key, now: (days[key], "2025-05-21"))
    monkeypatch.setattr(batch, "sleep", lambda _: None)
    calls = []

    def quotes(package, selected):
        calls.append(tuple(selected))
        states = dict.fromkeys(selected, "수집 완료")
        if len(calls) == 1:
            states["fx"] = "일부 누락"
        return states

    monkeypatch.setattr(batch.live_valuation, "refresh", quotes)
    venue = "KOSPI" if market == "KR" else "NYSE"
    stamp = datetime.now(intelligence.KST).isoformat()
    session = "market_session_2025-05-20_2025-05-20.json"
    retained = dict(rows=[dict(day=days[market])], success=stamp, section="moves", status="확인")
    intelligence.update_json(tmp_path, session, {}, lambda _: dict(feeds={venue: retained}))
    requests = []

    def scan(days, *, selected):
        requests.append(set(selected))
        return {key: dict(rows=[dict(day=days[market])], status="확인", section="moves") for key in selected}

    monkeypatch.setattr(batch.market_anomalies, "collect", scan)
    monkeypatch.setattr(batch.crash_risk, "refresh_macro", lambda *a, **kw:
                        ([dict(symbol="M", state="완료 일봉", checked=stamp)], {}))
    monkeypatch.setattr(batch.crash_risk, "refresh", lambda *a, **kw: {})
    monkeypatch.setattr(batch.public_variables, "refresh", lambda _: {"depth": "수집 완료"})
    monkeypatch.setattr(batch.intelligence, "collect", lambda _: {"fundamentals": "수집 완료"})
    monkeypatch.setattr(batch.evidence_pipeline, "collect", lambda _: "수신")
    monkeypatch.setattr(batch.price_history, "refresh", lambda _, **kw: dict(
        attempted=2, completed=2, failed=0, partial=0, listing_checked=True, listing_status="수집 완료"))

    result = batch.refresh(tmp_path, market)
    assert calls[1] == ("fx",)
    assert venue not in requests[0] and requests[1] == {"Kraken xStocks"}
    assert result["screen_available"][venue] == stamp
    assert result["screens"][venue] == "완료일 저장본"
    assert result["macro_available"] == {"M": stamp}
    assert batch.report(result) == 0
    def unavailable(_):
        raise OSError("private detail must stay out of the batch record")
    monkeypatch.setattr(batch.intelligence, "collect", unavailable)
    monkeypatch.setattr(batch.public_variables, "refresh", lambda _: {"depth": "HTTP 429"})
    result = batch.refresh(tmp_path, market)
    assert batch.report(result) == 2
    assert result["errors"] == {"analysts": "OSError"} and result["filings"] == "수신"
    assert result["history"]["completed"] == 2
    ledger = list((tmp_path / ".local").glob("market_batch_*.json"))
    assert len(ledger) == 1
    runs = intelligence.private_json(tmp_path, ledger[0].name, {})
    assert len(runs) == 2 and runs[result["started"]] == result


def test_review_retries_failed_and_expired_feeds_independently(tmp_path, monkeypatch):
    from datetime import timedelta, timezone
    from private_accounts import live_valuation
    now = datetime.now(timezone.utc)
    with live_valuation.connection(tmp_path, write=True) as db:
        for feed in batch.market_prices.LABELS:
            at = now - timedelta(minutes=10 if feed == "binance" else 1)
            status = "DNS 실패" if feed == "fx" else "수집 완료"
            db.execute("INSERT INTO source VALUES (?,?,?,?,1)", (feed, at.isoformat(), at.isoformat(), status))
    monkeypatch.setattr(live_valuation, "refresh", lambda _, selected: set(selected))
    assert live_valuation.refresh_due(tmp_path, now=now) == {"fx", "binance"}


def test_listing_suffix_and_rotation_retry_do_not_drop_other_pages(tmp_path):
    import json
    from urllib.parse import parse_qs, urlsplit
    live = batch.live_valuation
    def fetch(source):
        page = parse_qs(urlsplit(source["url"]).query)["page"][0]
        fields = dict(closePrice="101", localTradedAt="2025-05-20T16:00:00-04:00", marketStatus="CLOSE")
        records = [dict(fields, symbolCode="BRK B"), dict(fields, symbolCode="LEGO U")]
        if page == "2":
            records.append(dict(fields, symbolCode=None))
        return json.dumps(dict(stocks=records, totalCount=180)).encode()
    for next_page in (2, 2, 3):
        states = live.refresh(tmp_path, fetch, selected=("NYSE",))
        assert set(states) == {"NYSE"}
        with live.connection(tmp_path) as db:
            assert db.execute("SELECT next_page FROM source").fetchone()[0] == next_page
            assert {r[0] for r in db.execute("SELECT symbol FROM quote")} == {"BRK.B", "LEGO.U"}
    assert "일부 누락" in states["NYSE"]


def test_local_quote_result_survives_concurrent_failure(tmp_path):
    import json
    from datetime import timedelta, timezone
    live = batch.live_valuation
    def fetch(_):
        with live.connection(tmp_path, write=True) as db:
            later = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
            db.execute("INSERT INTO source VALUES ('fx',?,NULL,'DNS 실패',1)", (later,))
        return json.dumps(dict(exchangeInfo=dict(reutersCode="FX_USDKRW", closePrice="1400",
                                                localTradedAt="2025-05-20T10:00:00+09:00"))).encode()
    assert live.refresh(tmp_path, fetch, selected=("fx",)) == {"fx": "수집 완료"}
    with live.connection(tmp_path) as db:
        status, success = db.execute("SELECT status,success FROM source").fetchone()
        assert status == "DNS 실패" and success
