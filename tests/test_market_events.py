import json
from datetime import datetime, timedelta, timezone

from agents import portfolio
from private_accounts import market_events as events, risk_stage

NOW = datetime(2026, 12, 8, 1, tzinfo=timezone.utc)


def submission(cik, *, count=1):
    return json.dumps(dict(cik=cik, filings=dict(recent={
        "form": ["8-K"] * count,
        "acceptanceDateTime": ["2026-12-07T12:00:00Z"] * count,
        "accessionNumber": ["0001318605-26-000001"] * count,
        "primaryDocument": ["sample.htm"] * count,
        "items": ["8.01,9.01"] * count,
    }))).encode()


def test_collect_only_public_sources_and_keep_success_across_failure(tmp_path):
    requested = []
    def good(source):
        requested.append(source["url"])
        if source["kind"] == "sec_submissions":
            issuer = next(k for k, (_, url) in events.SOURCES.items() if url == source["url"])
            return submission(events.ISSUERS[issuer])
        if source["url"] == events.HOUSE:
            return b'Press Releases <a href="/media/press-releases/example">NVIDIA testimony</a>'
        return b"<main>Trading 23 hours</main>"

    assert set(events.collect(tmp_path, fetch=good, clock=lambda: NOW).values()) == {"수신"}
    assert requested == [url for _, url in events.SOURCES.values()]
    first = events.read(tmp_path)["TSLA"]
    assert first["rows"][0]["level"] == "원문 검토 대기"
    assert first["rows"][0]["at"] == "2026-12-07T12:00:00+00:00"
    events.collect(tmp_path, fetch=good, clock=lambda: NOW + timedelta(minutes=1))
    assert len(requested) == len(events.SOURCES)
    events.collect(tmp_path, fresh=True, fetch=lambda _: b"<html>Error</html>",
                   clock=lambda: NOW + timedelta(minutes=2))
    retry = events.read(tmp_path)["TSLA"]
    assert retry["status"] == "미수신" and retry["rows"] == first["rows"]
    assert retry["attempt"] != retry["success"] == first["success"]


def test_completed_benchmark_changes_priority_but_future_day_stays_unconfirmed(tmp_path, monkeypatch):
    day = "2026-12-07"
    bars = [((NOW - timedelta(days=200-i)).date().isoformat(), 100) for i in range(199)]
    monkeypatch.setattr(risk_stage, "macro_series", lambda _: {"SOXX": [*bars, (day, 80)]})
    reviews, _ = events.assess(tmp_path, {"US": day}, NOW)
    assert reviews["통제·수출"]["priority"] == "우선 재점검"
    assert reviews["통제·수출"]["ma200_gap_pct"] == -19.9
    stale, _ = events.assess(tmp_path, {"US": "2026-12-04"}, NOW)
    assert stale["통제·수출"]["ma200_gap_pct"] is None
    _, expired = events.assess(tmp_path, {"US": day}, NOW + timedelta(days=15))
    assert expired == []


def test_local_match_returns_counts_only(tmp_path, monkeypatch):
    marks = [dict(symbol="test private name", currency="USD", instrument=("NASDAQ", "NVDL", "USD")),
             dict(symbol="test unidentified", currency="USD")]
    monkeypatch.setattr(portfolio, "portfolio_accounts", lambda *args, **kwargs: [dict(marks=marks)])
    assert events.local_matches(tmp_path, tmp_path) == {"checked": 2, "direct": 1, "unidentified": 1}
