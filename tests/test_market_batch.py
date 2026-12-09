from datetime import datetime

import pytest

from agents import intelligence
from private_accounts import market_batch as batch


@pytest.mark.parametrize("fresh", [False, True])
@pytest.mark.parametrize("market", ["KR", "US"])
def test_scheduled_entry_point_records_each_stage_and_retry(tmp_path, monkeypatch, market, fresh):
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
    with batch.live_valuation.connection(tmp_path, write=True) as db:
        db.execute("INSERT INTO source VALUES ('binance',?,?,?,1)", (stamp, stamp, "수집 완료"))
    requests = []

    def scan(days, *, selected):
        requests.append(set(selected))
        return {key: dict(rows=[dict(day=days[market])], status="확인", section="moves") for key in selected}

    monkeypatch.setattr(batch.market_anomalies, "collect", scan)
    monkeypatch.setattr(batch.crash_risk, "refresh_macro", lambda *a, **kw:
                        ([dict(symbol="M", state="완료 일봉", checked=stamp)], {}))
    analysis_calls = []
    def analyze(package, source_market, completed_days, started, macro):
        analysis_calls.append((source_market, completed_days, macro[0][0]["symbol"]))
        return dict(days=completed_days, status="complete", stages={"risk": {"status": "complete"}})
    monkeypatch.setattr(batch.market_analysis, "run", analyze)
    monkeypatch.setattr(batch.public_variables, "refresh", lambda _, **kw: {"depth": "수집 완료"})
    monkeypatch.setattr(batch.intelligence, "collect", lambda _, **kw: {"fundamentals": "수집 완료"})
    monkeypatch.setattr(batch.evidence_pipeline, "collect", lambda _: "수신")
    monkeypatch.setattr(batch.market_events, "collect", lambda *a, **kw: {"공개 원천": "수신"})
    monkeypatch.setattr(batch.market_events, "refresh_benchmark", lambda _, day: day)
    monkeypatch.setattr(batch.rates, "refresh", lambda _: {"treasury": "수집 완료", "vix": "수집 완료", "fred": "원천 응답 시간 초과"})
    monkeypatch.setattr(batch.price_history, "refresh", lambda _, **kw: dict(
        attempted=2, completed=2, failed=0, partial=0, listing_checked=True, listing_status="수집 완료",
        etn=dict(status="수집 완료", checked=True, day=days["KR"])))

    flow_calls = []
    def flow(package, day, *, fresh):
        flow_calls.append((day, fresh))
        return dict(matched=0, errors=0)
    monkeypatch.setattr(batch.program_flow, "refresh", flow)
    tournaments = []
    monkeypatch.setattr(batch.signal_tournament, "run", lambda package, now: tournaments.append(now) or {})
    result = batch.refresh(tmp_path, market, fresh=fresh)
    # 공개 지수 검증 토너먼트는 시험에서 네트워크를 타지 않는다. 결과가 없으면 대기로 남는다.
    assert len(tournaments) == 1 and result["signal_tournament"] == "검증 자료 대기"
    assert flow_calls == ([(days["KR"], fresh)] if market == "KR" else [])

    assert result["market_events"] == {"공개 원천": "수신"}
    assert result["event_benchmark"] == days["US"]
    assert calls[1] == ("fx",)
    if fresh:
        # 단추로 누른 실행은 방금 받은 시세도 다시 부른다.
        assert "binance" in calls[0] and result["quote_reused"] == {} and result["fresh"] is True
        return
    assert "binance" not in calls[0] and result["quote_reused"] == {"binance": stamp}
    assert result["quotes"]["binance"] == batch.RECENT_QUOTE
    assert venue not in requests[0] and requests[1] == {"Kraken xStocks"}
    assert result["screen_available"][venue] == stamp
    assert result["screens"][venue] == "완료일 저장본"
    assert result["macro_available"] == {"M": stamp}
    assert analysis_calls == [(market, days, "M")]
    assert batch.report(result) == 0 and result["rates"]["fred"] == "원천 응답 시간 초과"
    # 키를 넣지 않은 원천은 실패가 아니라 설정 대기다. 원천 연결 실패는 계속 미완료다.
    etn_missing = dict(result, history=dict(result["history"], etn={"status": "KRX ETN 조회 키 필요", "checked": False}))
    assert batch.report(etn_missing) == 0
    etn_down = dict(result, history=dict(result["history"], etn={"status": "원천 연결 실패", "checked": True}))
    assert batch.report(etn_down) == 2
    keys = dict(result, analysts={"fundamentals/dart": "DART 조회 키 필요", "fundamentals/edgar":
                                  "HTTP 403 · SEC_USER_AGENT 운영 연락처 설정 확인", "fundamentals/registry":
                                  "로컬 자료 읽음 · 관측 기준일 경과", "macro/UNRATE": "수집 완료"})
    assert batch.report(keys) == 0
    assert batch.report(dict(keys, analysts={**keys["analysts"], "macro/UNRATE": "원천 응답 시간 초과"})) == 2
    waiting = dict(result, analysis=dict(status="partial", stages={"risk": {"status": "partial"},
                                                                    "tournament": {"status": "complete"}}))
    assert batch.report(waiting) == 0
    for row in ({"status": "error"}, {"status": "blocked", "reason": "target_scan_missing"}):
        assert batch.report(dict(result, analysis=dict(status="partial", stages={"risk": row}))) == 2
    superseded = dict(status="partial", stages={"risk": {"status": "blocked", "reason": "newer_batch"}})
    assert batch.report(dict(result, analysis=superseded)) == 0
    def unavailable(_, **kw):
        raise OSError("private detail must stay out of the batch record")
    monkeypatch.setattr(batch.intelligence, "collect", unavailable)
    monkeypatch.setattr(batch.public_variables, "refresh", lambda _, **kw: {"depth": "HTTP 429"})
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


def test_only_current_complete_provider_receipts_can_be_reused(tmp_path, monkeypatch):
    from datetime import timedelta
    now = datetime.now(intelligence.KST)
    stamp = now.isoformat()
    expired = (now - timedelta(minutes=31)).isoformat()
    sources = [{"id": key, "url": "https://example.test"} for key in ("ok", "old", "failed", "empty", "ancient")]
    sources.append({"id": "local"})
    monkeypatch.setattr(intelligence, "catalog", lambda: [{"id": "macro", "stale_days": 7, "sources": sources}])
    common = dict(attempt=stamp, collected=stamp, success_attempt=stamp, via="공개 API", status="수집 완료",
                  items=[dict(origin="https://example.test", as_of=now.date().isoformat())])
    cache = {"macro/" + s["id"]: dict(common) for s in sources}
    cache["macro/old"].update(attempt=expired, success_attempt=expired, collected=expired)
    cache["macro/failed"]["status"] = "HTTP 403"
    cache["macro/empty"]["items"] = []
    cache["macro/ancient"]["items"] = [dict(origin="https://example.test", as_of="2024-05-01")]
    intelligence.update_json(tmp_path, intelligence.CACHE, {}, lambda _: cache)
    assert batch._existing_analysts(tmp_path, now) == {"macro/ok": stamp}
    cache["macro/ok"].pop("success_attempt")
    intelligence.update_json(tmp_path, intelligence.CACHE, {}, lambda _: cache)
    assert batch._existing_analysts(tmp_path, now) == {"macro/ok": stamp}
    url = batch.public_variables.URLS["depth"]
    depth = dict(status="수집 완료", attempt=stamp, success=stamp, rows=[
        dict(origin=url, asset=s, observed=stamp, checked=stamp) for s in ("BTC", "ETH")])
    intelligence.update_json(tmp_path, batch.public_variables.CACHE, {}, lambda _: {"depth": depth})
    assert batch._existing_variables(tmp_path, now) == {"depth": stamp}
    for item in depth["rows"]:
        item.pop("checked")
    intelligence.update_json(tmp_path, batch.public_variables.CACHE, {}, lambda _: {"depth": depth})
    assert batch._existing_variables(tmp_path, now) == {"depth": stamp}
    depth["rows"][0]["observed"] = expired
    intelligence.update_json(tmp_path, batch.public_variables.CACHE, {}, lambda _: {"depth": depth})
    assert not batch._existing_variables(tmp_path, now)


def test_slow_fred_series_received_today_is_reused_after_a_failed_retry(tmp_path, monkeypatch):
    from datetime import timedelta
    now = datetime.now(intelligence.KST)
    sources = [{"id": "UNRATE", "kind": "fred", "url": "https://fred.example"},
               {"id": "rss", "kind": "rss", "url": "https://rss.example"}]
    monkeypatch.setattr(intelligence, "catalog", lambda: [{"id": "macro", "stale_days": 60, "sources": sources}])
    ok, retry = (now - timedelta(hours=2)).isoformat(), (now - timedelta(minutes=5)).isoformat()
    row = dict(status="원천 응답 시간 초과", attempt=retry, collected=ok, success_attempt=ok, via="공개 API",
               items=[dict(origin="https://fred.example", as_of=(now.date() - timedelta(days=40)).isoformat())])
    cache = {"macro/UNRATE": row, "macro/rss": dict(row)}
    intelligence.update_json(tmp_path, intelligence.CACHE, {}, lambda _: cache)
    assert set(batch._existing_analysts(tmp_path, now)) == {"macro/UNRATE"}
    old = (now - timedelta(hours=7)).isoformat()
    cache["macro/UNRATE"].update(collected=old, success_attempt=old)
    intelligence.update_json(tmp_path, intelligence.CACHE, {}, lambda _: cache)
    assert batch._existing_analysts(tmp_path, now) == {}
