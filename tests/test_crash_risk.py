from datetime import datetime
import json
import math
import re
from urllib.parse import urlencode, urlsplit

from agents import intelligence as intel
from private_accounts import crash_risk, store


def _fake_macro_yahoo(url):
    closes = [100.0 * math.exp(-0.002 * i) for i in range(140)]
    ts = [1700000000 + i * 86400 for i in range(140)]
    return json.dumps({"chart": {"result": [{"timestamp": ts, "indicators": {"quote": [{"close": closes}]}}]}}).encode()


def test_crash_risk_correlation_and_privacy_isolation(tmp_path):
    pkg = tmp_path.resolve() / "project"
    directory = tmp_path.resolve() / "vault"
    pkg.mkdir()
    now = datetime(2026, 11, 29, 11, 30, tzinfo=intel.KST)

    # Local portfolio overloaded in AI/Semis + Tier 3 RWA + 0% cash
    with store.database(directory, True) as db:
        store.save(db, "kis", "main", now.isoformat(), [("NVDA", "USD", "10", "150"), ("005930", "KRW", "5", "180000")])
        store.save(db, "binance", "main", now.isoformat(), [("NVDAX", "USD", "10", "150")])

    doc = crash_risk.refresh(pkg, directory, fetcher=_fake_macro_yahoo, now=now)
    assert doc["exposures"]["ai_semi_pct"] > 45.0
    assert doc["exposures"]["cash_pct"] == 0.0
    assert doc["exposures"]["tier3_pct"] > 15.0
    assert doc["alert_count"] >= 2
    assert len(doc["risks"]) == 8
    assert doc["risks"][0]["score"] >= doc["risks"][-1]["score"]
    assert doc["worst_combo_dd"] < 0.0
    assert len(doc["heatmap"]["matrix"]) == 6

    # Verify zero private balance amounts or alias strings persisted in public radar json
    saved_text = (pkg / ".local" / crash_risk.FILE).read_text()
    assert "180000" not in saved_text and "main" not in saved_text


def test_risks_http_route_csrf_and_visual_charts_across_pages(tmp_path, dashboard_http, monkeypatch):
    pkg = tmp_path.resolve() / "project"
    directory = tmp_path.resolve() / "vault"
    pkg.mkdir()
    monkeypatch.setattr(crash_risk, "_default_get", _fake_macro_yahoo)

    with dashboard_http(directory, pkg) as (url, client):
        u = urlsplit(url)

        def req(method, path, fields=None):
            headers = {"Origin": "http://" + u.netloc, "Content-Type": "application/x-www-form-urlencoded"}
            client.request(method, u.path + path, urlencode(fields) if fields else None, headers)
            resp = client.getresponse()
            return resp.status, resp.read().decode(), resp.getheader("Location")

        code, page, _ = req("GET", "/risks")
        assert code == 200 and "포트폴리오 폭락 리스크 레이더" in page
        assert page.count("<svg") >= 4  # gauge, donut, tornado bars, heatmap, flow
        csrf = re.search(r'name="csrf" value="([^"]+)"', page)[1]
        assert req("POST", "/desk/manager/risks-run", {"csrf": "bad"})[0] == 403

        st, _, loc = req("POST", "/desk/manager/risks-run", {"csrf": csrf})
        assert st == 303 and loc.endswith("/risks?done=refreshed")
        code2, page2, _ = req("GET", "/risks?done=refreshed")
        assert code2 == 200 and "폭락 리스크 스캔을 갱신" in page2

        # Check manager dashboard includes Top-3 Risk Strip + SVG charts on core pages
        code_mgr, page_mgr, _ = req("GET", "/desk/manager")
        assert code_mgr == 200 and 'id="risk-alert-strip"' in page_mgr
        code_str, page_str, _ = req("GET", "/strategies")
        assert code_str == 200 and "<svg" in page_str
