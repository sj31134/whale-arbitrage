from datetime import datetime, timedelta
import json
import re
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

import pytest

from agents import intelligence
from private_accounts import contrarian, contrarian_page, contrarian_value, reports, store


def _fake_yahoo_uncrowded(url):
    # Simulate an uncrowded pre-tenbagger monopoly: 5Y low ~85, 52W peak 200, current selloff to 112 (5Y low mult = 1.32x <= 3.6x)
    if "range=5y" in url:
        closes = [85.0 + 0.3 * (i % 40) for i in range(180)] + [200.0 - 1.1 * i for i in range(80)]
    else:
        closes = [200.0 - 0.52 * i for i in range(170)] + [112.0 + (0.1 if i % 2 == 0 else -0.1) for i in range(82)]
    symbol = urlsplit(url).path.rsplit("/", 1)[-1]
    korean = symbol.endswith((".KS", ".KQ"))
    zone = ZoneInfo("Asia/Seoul" if korean else "America/New_York")
    weekly = "range=5y" in url
    last = datetime(2026, 11, 23 if weekly else 27, 9, 30, tzinfo=zone)
    days = []
    while len(days) < len(closes):
        if last.weekday() < 5:
            days.append(int(last.timestamp()))
        last -= timedelta(days=7 if weekly else 1)
    meta = dict(symbol=symbol, currency="KRW" if korean else "USD", dataGranularity="1wk" if weekly else "1d")
    end = datetime(2026, 11, 27, 15 if korean else 13, 30 if korean else 0, tzinfo=zone)
    meta["currentTradingPeriod"] = {"regular": {"end": int(end.timestamp())}}
    return json.dumps({"chart": {"result": [{"meta": meta, "timestamp": days[::-1], "indicators": {
        "quote": [{key: closes for key in ("open", "high", "low", "close")}],
    }}]}}).encode()


def test_contrarian_half_kelly_piotroski_and_dual_time_stop(tmp_path):
    pkg, directory = tmp_path.resolve() / "project", tmp_path.resolve() / "vault"
    pkg.mkdir()
    now = datetime(2026, 11, 28, 19, 35, tzinfo=intelligence.KST)

    # 1. Verify CoT Post-Mortem registry, 6 <=12M archetypes & literature-backed academic research
    assert len(contrarian.AGENT_COT_POSTMORTEM) == 4
    assert len(contrarian.ARCHETYPES) == 6
    assert "greenblatt_catalyst" in contrarian.ARCHETYPES and "nomad_ses" not in contrarian.ARCHETYPES
    assert all(contrarian.parse_horizon_months(a["horizon"]) <= 12 for a in contrarian.ARCHETYPES.values())
    assert len(contrarian.ACADEMIC_RESEARCH) == 4

    # Ex-post tenbaggers AND catalyst-less dead-money traps must be EXCLUDED from the live universe
    universe_syms = {s[0] for s in contrarian.CONTRARIAN_UNIVERSE}
    assert universe_syms.isdisjoint({
        "000660", "003230", "267260", "298040", "012450", "NVDA", "MSFT", "AVGO", "LLY", "TSM",
        "111770", "086280", "241560", "383220", "DECK", "ENTG", "012330",
    })
    assert {"214150", "058470", "240810", "000100", "035900", "ACLS", "ONTO", "CELH", "FOUR", "LULU", "MOH"} <= universe_syms

    with store.database(directory, True) as db:
        store.save(db, "kis", "main", (now - timedelta(days=1)).isoformat(), [("214150", "KRW", "50", "1135000")])

    doc = contrarian.refresh(pkg, fetcher=_fake_yahoo_uncrowded, now=now)
    assert doc["count"] == 20
    for cand in doc["candidates"]:
        contrarian.validate_contrarian_invariants(cand)
        assert cand["catalyst_months"] <= contrarian.MAX_HORIZON_MONTHS
        assert cand["catalyst_12m"] and cand["time_stop"]
        assert cand["piotroski_3"] in (1, 2, 3)
        assert not cand["trap_shield_ok"]
        assert all(cand[k] is None for k in ("target_price", "margin_pct", "asymmetry", "total"))
        assert cand["sizing"]["recommended_pct"] is None
    top = doc["candidates"][0]

    # 2. CoT-ERR-01 & COT-ERR-04 Guardrails: >3.6x run-up, recent bubble hangover, AND falling knives are blocked to 0%
    bars_1y = [200.0 - 0.3 * i for i in range(150)] + [150.0 for _ in range(102)]
    bars_5y_run = [20.0] * 50 + [150.0] * 200  # 150 / 20 = 7.5x > 3.6x ceiling
    already_ran = contrarian._score_candidate(contrarian.CONTRARIAN_UNIVERSE[0], bars_1y, 150.0, five_yr_closes=bars_5y_run)
    assert already_ran["ex_tenbagger"] and not already_ran["trap_shield_ok"] and already_ran["sizing"]["recommended_pct"] is None

    # COT-ERR-04a: Spiked 4.5x above 5Y low in past 52W, then crashed below 60MA (bubble hangover, even if cur/5Y_low <= 3.6)
    bars_bubble_1y = [90.0 - 0.25 * i for i in range(200)] + [40.0 for _ in range(52)]
    bubble_hang = contrarian._score_candidate(contrarian.CONTRARIAN_UNIVERSE[0], bars_bubble_1y, 35.0, five_yr_closes=[20.0] * 100 + bars_bubble_1y)
    assert bubble_hang["ex_tenbagger"] and not bubble_hang["trap_shield_ok"] and bubble_hang["sizing"]["recommended_pct"] is None

    # COT-ERR-04b: Falling knife strictly below both 20MA (-1.5%+) and 60MA (-3.0%+)
    bars_knife = [160.0] * 120 + [140.0 - 0.45 * i for i in range(132)]
    knife_res = contrarian._score_candidate(contrarian.CONTRARIAN_UNIVERSE[0], bars_knife, 75.0, five_yr_closes=[85.0] * 100 + bars_knife)
    assert not knife_res["trap_shield_ok"] and knife_res["sizing"]["recommended_pct"] is None and "낙하하는 칼날" in knife_res["crowd_fear"]

    for weight in (0, 8, 25, 35, 65):
        with pytest.raises(ValueError, match="권고비중"):
            contrarian.validate_contrarian_invariants(dict(top, sizing=dict(recommended_pct=weight)))

    # 4. CoT-ERR-03 Guardrail: >12M multi-year buy-and-hold horizons are strictly rejected
    for bad_horizon in ("24개월", "36개월", "3년", "5~10년 존버", "장기보유"):
        with pytest.raises(ValueError):
            contrarian.parse_horizon_months(bad_horizon)
    assert contrarian.parse_horizon_months("6~9개월") == 9
    assert contrarian.parse_horizon_months("2~3분기") == 9
    assert contrarian.parse_horizon_months("1년") == 12

    # 5. Validate bespoke <=12M Half-Kelly + Piotroski playbook & security checks
    with pytest.raises(ValueError, match="1년"):
        contrarian.save_playbook(pkg, dict(
            market="KR", symbol="058470", name="리노공업", archetype="hynix_bottleneck",
            entry="52400", floor="44000", target="118000", horizon="24개월",
            crowd_view="스마트폰 둔화 우려", variant_insight="AI 칩 R&D 소켓 독점", kill_switch="점유율 이탈",
            url="https://dart.fss.or.kr/",
        ))
    with pytest.raises(ValueError):
        contrarian.save_playbook(pkg, dict(
            market="KR", symbol="058470", name="리노공업", archetype="hynix_bottleneck",
            entry="-1", floor="60000", target="120000", horizon="6~9개월",
            crowd_view="스마트폰 둔화 우려", variant_insight="AI 칩 R&D 소켓 독점", kill_switch="점유율 이탈",
            url="https://dart.fss.or.kr/",
        ))
    with pytest.raises(ValueError):
        contrarian.save_playbook(pkg, dict(
            market="KR", symbol="058470", name="리노공업", archetype="hynix_bottleneck",
            entry="52400", floor="44000", target="120000", horizon="6~9개월",
            crowd_view="스마트폰 둔화 우려", variant_insight="AI 칩 R&D 소켓 독점", kill_switch="점유율 이탈",
            url="http://127.0.0.1/private",
        ))
    saved = contrarian.save_playbook(pkg, dict(
        market="KR", symbol="058470", name="리노공업", archetype="hynix_bottleneck",
        solvency="net_cash", gov_tier="G2", piotroski_3="3", win_prob="65",
        entry="52300", floor="44000", target="118000", horizon="6~9개월",
        catalyst_12m="파업 종료 후 4Q 출하 정상화 + 부산 에코델타시티(EDC) 2배 신공장 가동 및 AI 소켓 수주",
        time_stop="3M 1차 점검(4Q OPM 45%+ 정상화 미확인 시 조기 철수) / 6M 본 Time-Stop(EDC 매출 미확인 시 전량 교체)",
        crowd_view="스마트폰 업황 둔화·일회성 파업 감익으로 -59% 과매도", variant_insight="OPM 47.7% + 2배 증설 가동 임박",
        kill_switch="초미세 소켓 점유율 하락", url="https://dart.fss.or.kr/",
    ))
    assert not saved["passes"] and saved["horizon_months"] == 9 and saved["piotroski_3"] == 3 and saved["gov_tier"] == "G2"
    assert saved["sizing"]["recommended_pct"] is None and saved["target_price"] is None
    assert "tranches" not in saved and "win_prob" not in saved

    # Distressed / dilution-prone stock is rejected to 0% (never 5% "probe")
    blocked = contrarian.save_playbook(pkg, dict(
        market="KR", symbol="035720", name="모의한계기업", archetype="burry_asymmetry",
        solvency="distressed_block", piotroski_3="1", entry="30000", floor="25000", target="75000", horizon="6개월",
        crowd_view="단순 낙폭과대", variant_insight="비용 절감",
        kill_switch="유상증자", url="https://dart.fss.or.kr/",
    ))
    assert not blocked["passes"] and blocked["sizing"]["recommended_pct"] is None

    # Render /contrarian: held 214150 hidden by default, shown with include_held=1
    html_def = contrarian_page.render(directory, pkg, "/unit", "csrf1", {}, "").decode()
    for keyword in (
        "과거 판정 오류 기록",
        "COT-ERR-03",
        "Half-Kelly",
        "Bessembinder",
        "Piotroski",
        "권고비중 보류",
        "가치평가 근거 대기",
    ):
        assert keyword in html_def
    assert "(214150 ·" not in html_def
    html_inc = contrarian_page.render(directory, pkg, "/unit", "csrf1", {"include_held": "1"}, "").decode()
    assert "(214150 ·" in html_inc and "내 보유 중" in html_inc


def test_contrarian_partial_failure_keeps_prior_evidence_out_of_current_candidates(tmp_path, monkeypatch):
    specs = (contrarian.CONTRARIAN_UNIVERSE[0], contrarian.CONTRARIAN_UNIVERSE[-1])
    monkeypatch.setattr(contrarian, "CONTRARIAN_UNIVERSE", specs)
    saturday = datetime(2026, 11, 28, 12, tzinfo=intelligence.KST)
    first = contrarian.refresh(tmp_path, fetcher=_fake_yahoo_uncrowded, now=saturday)
    assert first["status"] == "complete"
    assert {r["price_as_of"] for r in first["candidates"]} == {"2026-11-27"}
    assert all(r["price_session"] == "close" and r["price_source"].startswith("https://") for r in first["candidates"])

    def partial(url):
        if specs[0][0] in url:
            raise OSError("offline")
        return _fake_yahoo_uncrowded(url)

    second = contrarian.refresh(tmp_path, fetcher=partial, now=saturday + timedelta(hours=1))
    assert second["status"] == "partial"
    assert [r["symbol"] for r in second["candidates"]] == [specs[1][0]]
    assert [r["symbol"] for r in second["previous_candidates"]] == [specs[0][0]]

    monday_close = datetime(2026, 11, 30, 18, tzinfo=intelligence.KST)
    third = contrarian.refresh(tmp_path, fetcher=_fake_yahoo_uncrowded, now=monday_close,
                              completed_days={"KR": "2026-11-30", "US": "2026-11-27"})
    assert [r["market"] for r in third["candidates"]] == ["US"]

    def wrong_currency(url):
        doc = json.loads(_fake_yahoo_uncrowded(url))
        doc["chart"]["result"][0]["meta"]["currency"] = "INVALID"
        return json.dumps(doc).encode()

    failed = contrarian.refresh(tmp_path, fetcher=wrong_currency, now=monday_close + timedelta(minutes=1))
    assert failed["status"] == "unavailable" and not failed["candidates"]
    assert failed["attempt"] != failed["updated"]
    assert {r["symbol"] for r in failed["previous_candidates"]} == {s[0] for s in specs}
    html = contrarian_page.render(tmp_path / "vault", tmp_path, "/test", "example", {}, "").decode()
    assert "이번 점검에서 확인하지 못한 이전 후보" in html and "2026-11-27 · 종가" in html


def test_contrarian_http_routes_and_csrf(tmp_path, dashboard_http, monkeypatch):
    pkg, directory = tmp_path.resolve() / "project", tmp_path.resolve() / "vault"
    pkg.mkdir()
    monkeypatch.setattr(contrarian, "_default_get", _fake_yahoo_uncrowded)
    with dashboard_http(directory, pkg) as (url, client):
        u = urlsplit(url)

        def req(method, path, fields=None):
            headers = {"Origin": "http://" + u.netloc, "Content-Type": "application/x-www-form-urlencoded"}
            client.request(method, u.path + path, urlencode(fields) if fields else None, headers)
            resp = client.getresponse()
            return resp.status, resp.read().decode(), resp.getheader("Location")

        code, page, _ = req("GET", "/contrarian")
        assert code == 200 and "역발상 · 공시 기반 가치평가" in page
        csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
        assert req("POST", "/desk/manager/contrarian-run", {"csrf": "bad"})[0] == 403
        st, _, loc = req("POST", "/desk/manager/contrarian-run", {"csrf": csrf})
        assert st == 303 and loc.endswith("/contrarian?done=refreshed")

        # Multi-year horizon via HTTP POST returns 400 validation error
        st_bad, page_bad, _ = req("POST", "/desk/manager/contrarian-plan", {
            "csrf": csrf, "market": "US", "symbol": "LULU", "name": "Lululemon",
            "archetype": "greenblatt_catalyst", "solvency": "net_cash", "piotroski_3": "3", "win_prob": "62",
            "entry": "108", "floor": "92", "target": "220",
            "horizon": "36개월", "crowd_view": "북미 성장 둔화 공포",
            "variant_insight": "무차입 ROIC 30%+", "kill_switch": "마진 붕괴",
            "url": "https://www.sec.gov/edgar/searchedgar/companysearch",
        })
        assert st_bad == 400 and "1년 내 승부 원칙 위반" in page_bad

        st2, _, loc2 = req("POST", "/desk/manager/contrarian-plan", {
            "csrf": csrf, "market": "US", "symbol": "ONTO", "name": "Onto Innovation",
            "archetype": "hynix_bottleneck", "solvency": "net_cash", "piotroski_3": "3", "win_prob": "64",
            "entry": "178.42", "floor": "152.00", "target": "320.00",
            "horizon": "6~9개월",
            "catalyst_12m": "4Q 매출 $430~450M 가이던스 + $1.3B 수주잔고 기반 2027 Dragonfly G5 2배 PO 가동",
            "time_stop": "3M 1차 점검: 4Q 총마진 56%+ 유지 확인 / 6M 본 Time-Stop: 패키징 수주잔고 꺾임 시 즉시 교체",
            "crowd_view": "반도체 장비 섹터 투매로 3Q26 매출 +88% 사상최대에도 52주 고점 대비 반토막",
            "variant_insight": "HBM4·CoWoS 수율 독점 계측 백로그 $1.3B 확보 (Piotroski 3/3 최고 기대오차)",
            "kill_switch": "Dragonfly G5 고객사 발주 취소", "url": "https://www.sec.gov/edgar/searchedgar/companysearch",
        })
        assert st2 == 303 and loc2.endswith("/contrarian?done=saved#my-playbooks")
        code3, page3, _ = req("GET", "/contrarian")
        assert code3 == 200 and "Onto Innovation (US:ONTO)" in page3 and "Piotroski 3/3" in page3 and "Half-Kelly" in page3


def test_published_scenarios_filter_price_instead_of_following_it(tmp_path, monkeypatch):
    spec = next(s for s in contrarian.CONTRARIAN_UNIVERSE if s[1] == "US" and s[7] >= 30 and s[8] == 3)
    market, symbol = spec[1], spec[0]
    now = datetime(2026, 11, 27, 9, 0, tzinfo=intelligence.KST)
    publish_time = now
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return publish_time.astimezone(tz)

    monkeypatch.setattr(reports, "datetime", Clock)
    monkeypatch.setattr(contrarian, "datetime", Clock)
    filing = "https://www.sec.gov/Archives/edgar/data/123/000000012326000001/synthetic.htm"
    peer = "https://example.org/research/peer-comparison.pdf"
    stamp = now.isoformat()
    doc = dict(title="합성 가치평가", as_of=stamp, status="검토 완료", conclusion="모의 비교군 배수",
               downside="실적 둔화", revisit="EPS 수정 또는 비교군 변동",
               sources=[dict(label=f"EPS {market}:{symbol} USD/share 2025-12-31 10", as_of=stamp, url=filing),
                        dict(label=f"PE {market}:{symbol} 10 16 20 2027-05-31", as_of=stamp, url=peer)])
    report_id = reports.publish(tmp_path, "equities", doc)
    v = contrarian_value.valuation(reports.read(tmp_path), market, symbol, "USD", now)
    assert v["report"] == report_id and v["eps"] == "10" and v["multiples"] == ["10", "16", "20"]
    assert v["filing_url"] == filing and v["multiple_url"] == peer
    monkeypatch.setattr(contrarian, "CONTRARIAN_UNIVERSE", (spec,))
    after = now + timedelta(days=1)
    scan = contrarian.refresh(tmp_path, fetcher=_fake_yahoo_uncrowded, now=after)
    first, = scan["candidates"]
    assert first["trap_shield_ok"] and first["target_price"] == 160 and first["margin_pct"] > 25
    assert first["sizing"]["recommended_pct"] is None
    assert peer in contrarian_page.render(tmp_path / "vault", tmp_path, "/test", "csrf", {}, "").decode()

    # Use the same observations and same independent report; only the price at review changes.
    bars = [180.0] * 120 + [100.0 if i % 2 else 140.0 for i in range(120)]
    cheap = contrarian._score_candidate(spec, bars, 119.99, [80, 180], valuation=v)
    dear = contrarian._score_candidate(spec, bars, 120.01, [80, 180], valuation=v)
    assert cheap["target_price"] == dear["target_price"] == 160
    assert cheap["margin_pct"] > 25 > dear["margin_pct"]
    assert not cheap["overheated"] and not dear["overheated"]
    # At the 25% boundary, isolate the margin rule with a separate peer downside assumption.
    doc["sources"][1] = dict(label=f"PE {market}:{symbol} 11.8 16 20 2027-05-31", as_of=stamp, url=peer)
    publish_time += timedelta(minutes=1)
    new_ref = reports.publish(tmp_path, "equities", doc)
    v = contrarian_value.valuation(reports.read(tmp_path), market, symbol, "USD", publish_time)
    cheap = contrarian._score_candidate(spec, bars, 119.99, [80, 180], valuation=v)
    dear = contrarian._score_candidate(spec, bars, 120.01, [80, 180], valuation=v)
    assert cheap["trap_shield_ok"] and not dear["trap_shield_ok"] and dear["asymmetry"] > 10
    assert cheap["target_price"] == dear["target_price"] == 160 and cheap["valuation"] == dear["valuation"]
    assert contrarian_value.scenarios(v, 170)["margin_pct"] < 0
    assert contrarian_value.scenarios(v, 110)["asymmetry"] is None

    fields = dict(market=market, symbol=symbol, name="합성", archetype=spec[5], entry="119.99", horizon="6개월",
                  crowd_view="합성", variant_insight="합성", kill_switch="합성", url=filing,
                  valuation_report=new_ref, floor="119", target="9999", win_prob="99")
    saved = contrarian.save_playbook(tmp_path, fields)
    assert saved["target_price"] == 160 and saved["passes"] and saved["sizing"]["recommended_pct"] is None
    assert contrarian.playbooks(tmp_path)[0] == saved
    assert contrarian_value.valuation(reports.read(tmp_path), market, symbol, "USD", publish_time, report_id) is None
    assert contrarian_value.valuation(reports.read(tmp_path), market, symbol, "USD", now - timedelta(seconds=1)) is None
    assert contrarian_value.valuation(reports.read(tmp_path), market, symbol, "USD", now + timedelta(days=230)) is None
    assert contrarian_value.valuation(reports.read(tmp_path), market, symbol, "KRW", publish_time) is None

    # A subsequent incomplete/invalidation report cannot silently reinstate prior values.
    publish_time += timedelta(minutes=1)
    reports.publish(tmp_path, "equities", dict(doc, status="판단 보류", sources=doc["sources"][:1]))
    assert contrarian_value.valuation(reports.read(tmp_path), market, symbol, "USD", publish_time) is None
    plan, = contrarian.playbooks(tmp_path)
    assert not plan["passes"] and plan["target_price"] is None
    assert contrarian.read(tmp_path)["candidates"][0]["valuation"] is None


def test_legacy_valuation_and_sizing_are_quarantined_in_local_views(tmp_path):
    row = dict(name="합성", market="US", symbol="DEMO", currency="USD", price=50, entry="50",
               scores=dict(asymmetry=99), target=9999, tranches=[49, 48, 47], margin_pct=80,
               sizing=dict(recommended_pct=49), trap_shield_ok=True, passes=True)
    intelligence.update_json(tmp_path, contrarian.PLAYBOOK_FILE, {}, lambda _: dict(items=[row]))
    intelligence.update_json(tmp_path, contrarian.FILE, {}, lambda _: dict(candidates=[row]))
    for view in (contrarian.playbooks(tmp_path)[0], contrarian.read(tmp_path)["candidates"][0]):
        assert view["target_price"] is None and view["margin_pct"] is None and view["total"] is None
        assert not view["trap_shield_ok"] and not view["passes"] and view["sizing"]["recommended_pct"] is None
        assert "tranches" not in view and "target" not in view and view["scores"]["asymmetry"] is None


@pytest.mark.parametrize(("eps_change", "pe_change"), [
    ({"url": "https://dart.fss.or.kr/"}, {}),
    ({"url": "https://example.org/dsaf001/main.do?rcpNo=20260317000001"}, {}),
    ({"label": "EPS KR:000001 USD/share 2025-12-31 1000"}, {}),
    ({"label": "EPS KR:000001 KRW/share 2023-12-31 1000"}, {}),
    ({"label": "EPS KR:000001 KRW/share 2026-12-31 1000"}, {}),
    ({"label": "EPS KR:000001 KRW/share 2025-12-31 NaN"}, {}),
    ({}, {"label": "PE KR:000001 6 5 8 2027-01-31"}),
    ({}, {"label": "PE KR:000001 6 8 9 2029-01-31"}),
    ({}, {"as_of": "2024-03-01T16:00:00+09:00"}),
    ({}, {"as_of": "2026-11-27T16:00:00+09:00"}),
    ({}, {"url": "https://localhost/peers"}),
    ({}, {"url": "https://example.org/"}),
    ({}, {"url": "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260317000001#source"}),
])
def test_unusable_valuation_evidence_is_withheld(eps_change, pe_change):
    now = datetime(2026, 11, 27, 15, 30, tzinfo=intelligence.KST)
    stamp = now.isoformat()
    eps = dict(label="EPS KR:000001 KRW/share 2025-12-31 1000", as_of=stamp,
               url="https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260317000001")
    pe = dict(label="PE KR:000001 6 8 9 2027-01-31", as_of=stamp, url="https://example.org/peers")
    row = dict(desk="equities", status="검토 완료", as_of=stamp, published=stamp, sources=[eps, pe])
    assert contrarian_value.valuation({"r": row}, "KR", "000001", "KRW", now) is not None
    eps.update(eps_change)
    pe.update(pe_change)
    assert contrarian_value.valuation({"r": row}, "KR", "000001", "KRW", now) is None


def test_newly_published_sotp_is_forward_only_and_expires(tmp_path, monkeypatch):
    now = datetime(2026, 11, 30, 11, 10, tzinfo=intelligence.KST)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(reports, "datetime", Clock)
    stamp = now.isoformat()
    filing = "https://opendart.fss.or.kr/xbrl/viewer/main.do?rcpNo=20260317000001"
    independent = "https://example.org/research/scenarios.pdf"
    report = dict(title="합성 SOTP", status="검토 완료", as_of=stamp, conclusion="사업부 평가", downside="현금흐름", revisit="공시",
                  sources=[dict(label="EPS KR:000001 KRW/share 2025-12-31 150", as_of=stamp, url=filing),
                           dict(label="SOTP KR:000001 KRW/share 750 1250 1500 2026-12-04", as_of=stamp, url=independent)])
    ref = reports.publish(tmp_path, "equities", report)
    row = dict(market="KR", symbol="000001", currency="KRW", price=1000, price_source="https://example.org/prices",
               price_as_of="2026-11-27", price_session="close")
    intelligence.update_json(tmp_path, contrarian.FILE, {}, lambda _: dict(candidates=[row]))
    closed = contrarian.valuation_cutoff("KR", row["price_as_of"], now)
    assert not contrarian.read(tmp_path, now=closed)["candidates"][0].get("forward_review")
    candidate, = contrarian.read(tmp_path, now=now)["candidates"]
    assert candidate["valuation"] is None and candidate["target_price"] is None
    fwd = candidate["forward_review"]
    assert fwd["price_as_of"] == row["price_as_of"] and fwd["valuation"]["report"] == ref
    assert fwd["valuation_model"] == contrarian_value.SOTP and fwd["target_price"] == 1250
    assert "합산가치" in contrarian_page._value_panel(fwd)
    assert not contrarian.read(tmp_path, now=now + timedelta(days=1))["candidates"][0].get("forward_review")

    # A later valid analyst report coexists with the valuation available at the earlier close.
    now -= timedelta(days=4)
    old_stamp = now.isoformat()
    old = dict(report, as_of=old_stamp, sources=[
        dict(report["sources"][0], as_of=old_stamp),
        dict(report["sources"][1], as_of=old_stamp, label="SOTP KR:000001 KRW/share 700 1200 1300 2026-12-04")])
    old_ref = reports.publish(tmp_path, "equities", old)
    old_v = contrarian_value.valuation(reports.read(tmp_path), "KR", "000001", "KRW", closed)
    row.update(contrarian_value.scenarios(old_v, row["price"]))
    intelligence.update_json(tmp_path, contrarian.FILE, {}, lambda _: dict(candidates=[row]))
    now += timedelta(days=4)
    reread, = contrarian.read(tmp_path, now=now)["candidates"]
    assert reread["valuation"]["report"] == old_ref and reread["target_price"] == 1200
    assert reread["forward_review"]["valuation"]["report"] == ref and reread["forward_review"]["target_price"] == 1250


def test_adr_conversion_requires_official_fx_ratio_and_dated_inputs():
    now = datetime(2026, 11, 30, 11, tzinfo=intelligence.KST)
    stamp = now.isoformat()
    filing = "https://www.sec.gov/Archives/edgar/data/123/000000012326000001/annual.htm"
    def src(label, url=filing):
        return dict(label=label, url=url, as_of=stamp)
    docs = dict(r=dict(desk="equities", status="검토 완료", as_of=stamp, published=stamp,
                       sources=[src("EPS US:ADR DKK/share 2025-12-31 12"), src("FX US:ADR DKK/USD 2025-12-31 6"),
                                src("ADR US:ADR shares/ADR 2"), src("PE US:ADR 2 3 4 2026-12-04", "https://example.org/peers")]))
    val, _ = contrarian_value.review(docs, "US", "ADR", "USD", now)
    assert val["eps"] == "4" and contrarian_value.scenarios(val, 10)["target_price"] == 12
    data = docs["r"]["sources"]
    data[0] = src("EPS US:ADR DKK/share 2025-12-31 -12")
    assert contrarian_value.review(docs, "US", "ADR", "USD", now)[1] == "공시 EPS 0 이하 · P/E 적용 불가"
    data[2] = src("ADR US:ADR shares/ADR 2", "https://example.org/not-a-filing")
    assert contrarian_value.valuation(docs, "US", "ADR", "USD", now) is None
    data.pop(2)
    assert contrarian_value.review(docs, "US", "ADR", "USD", now)[1] == "공시·평가 근거 일부 미확인"
