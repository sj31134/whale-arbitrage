from datetime import date, timedelta

import pytest

from private_accounts import evidence_pipeline as pipeline, reports


def observation(**updates):
    row = dict(
        subject="KRX:123456",
        kind="제안",
        value="배당 확대",
        period="2024 주총",
        unit="안건",
        first_public="2024-02-01",
        url="https://kind.krx.co.kr/example.htm",
    )
    return dict(row, **updates)


def test_events_stay_distinct_and_repeated_import_preserves_receipt(tmp_path):
    p = tmp_path.resolve()
    row = observation()
    pipeline.ingest(p, [row])
    recorded = pipeline.read(p)["observations"]
    pipeline.ingest(p, [row, dict(row, kind="부결", first_public="2024-03-02")])
    events = pipeline.read(p)["observations"]
    assert len(events) == 2 and all(events[k] == v for k, v in recorded.items())
    assert {event["kind"] for event in events.values()} == {"제안", "부결"}
    assert next(iter(recorded.values()))["first_public"].startswith(
        "2024-02-01T14:59:59"
    )
    with pytest.raises(ValueError):
        pipeline.ingest(p, [dict(row, url="https://example.org/p")])
    with pytest.raises(ValueError):
        pipeline.ingest(p, [dict(row, kind="순거래", value="추정")])
    with pytest.raises(ValueError):
        pipeline.typed_source(row, "2024-02-01T00:00:00+00:00")


def test_rss_failure_preserves_last_success_and_never_promotes_title(tmp_path):
    p = tmp_path.resolve()
    xml = (
        b"<rss><channel><item><title>"
        + "주주총회".encode()
        + b"</title><link>https://dart.fss.or.kr/dsaf001/main.do?rcpNo=1</link></item></channel></rss>"
    )
    assert pipeline.collect(p, lambda _: xml) == "수신"
    before = pipeline.read(p)
    assert pipeline.collect(p, lambda _: b"bad") == "원천 미수신"
    after = pipeline.read(p)
    assert before["success"] == after["success"] and before["leads"] == after["leads"]
    assert not after.get("observations")

    def interrupted_after_newer_success(_):
        from http.client import IncompleteRead

        assert pipeline.collect(p, lambda _: xml) == "수신"
        raise IncompleteRead(b"<rss>")

    assert pipeline.collect(p, interrupted_after_newer_success) == "원천 미수신"
    latest = pipeline.read(p)
    assert latest["attempt"] == latest["success"] and latest["status"] == "수신"
    assert latest["leads"] == before["leads"]


def test_report_disallows_using_later_review(tmp_path):
    p = tmp_path.resolve()
    pipeline.ingest(p, [observation()])
    key = next(iter(pipeline.read(p)["observations"]))
    doc = dict(
        title="확인",
        conclusion="관찰",
        downside="부결",
        revisit="총회",
        status="관찰",
        as_of="2024-05-01T12:00:00+09:00",
        sources=[dict(evidence_id=key)],
    )
    with pytest.raises(ValueError):
        reports.publish(p, "equities", doc)


def test_event_window_uses_following_open_and_costs(monkeypatch):
    start = date(2025, 1, 1)
    days = [(start + timedelta(days=i)).isoformat() for i in range(23)]

    def series(db, key):
        return [
            dict(day=d, opening=100, closing=(110 if key[1] == "111111" else 105))
            for d in days
        ], "https://example.com/public"

    monkeypatch.setattr(pipeline.price_history, "series", series)
    report = pipeline.event_returns(
        None, "111111", "222222", days[0] + "T15:00:00+09:00", set(days)
    )
    assert report["first"] == days[1] and report["last"] == days[20]
    assert 0 < report["excess"] < 0.05 and len(report["inputs"]) == 2
    assert (
        pipeline.event_returns(
            None, "111111", "222222", days[-3] + "T15:00:00+09:00", set(days)
        )
        is None
    )


def test_percent_is_not_an_asset_balance(tmp_path):
    with pytest.raises(ValueError):
        pipeline.ingest(tmp_path, [observation(kind="운용자산", value="10", unit="%")])
