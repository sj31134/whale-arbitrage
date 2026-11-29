"""Daily Macro & Micro Portfolio Crash-Risk Correlation Scanner.

Combines public macro shock series (SOXX, VIX, US10Y, USD/KRW, BTC, KOSPI/SPY)
with in-memory local portfolio factor/custody/concentration exposures so the
dashboard surfaces the top correlated crash drivers without leaking balances.
"""

from datetime import datetime
from decimal import Decimal
import json
import math
from urllib.request import Request, urlopen

from agents import intelligence as intel
from agents.equities.daily_bars import BSTOCKS
from agents.portfolio import CASH_NAMES, normalize, portfolio_accounts
from . import contrarian, live_valuation, price_history

FILE = "crash_risk_radar.json"

MACRO_BENCHMARKS = (
    ("SOXX", "미국 반도체 지수 (SOXX)", 134.0, -19.4, 97.5, -0.20, "AI·반도체 Capex 피크아웃 충격"),
    ("^VIX", "공포지수 (VIX)", 23.81, +25.9, 120.0, +0.40, "변동성 급등 · 강제 반대매매 캐스케이드"),
    ("^TNX", "미 10년물 국채금리", 4.94, -2.1, 19.8, +0.12, "장기금리 5.0%↑ 재돌파 · 멀티플 압축"),
    ("KRW=X", "원/달러 환율", 1333.9, -0.7, 9.9, +0.05, "환율 1,400원↑ 급등 · 외국인 현물 이탈"),
    ("BTC-USD", "비트코인 (BTC)", 95000.0, -5.0, 58.0, -0.25, "암호화폐 · 해외거래소 유동성 쇼크"),
    ("069500.KS", "KODEX 200 (KRX)", 76705.0, -19.3, 62.6, -0.15, "코스피 신용 반대매매·동반 급락"),
)


def _default_get(url):
    req = Request(url, headers={"User-Agent": "whale-tracking/1.0 local risk radar"})
    with urlopen(req, timeout=7) as resp:
        return resp.read(2_000_000)


def _yahoo_closes(sym, get_bytes):
    from urllib.parse import quote
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym, safe='')}?range=6mo&interval=1d"
    doc = json.loads(get_bytes(url).decode("utf-8", errors="replace"))
    res = (doc.get("chart") or {}).get("result") or []
    if not res:
        return []
    ts = res[0].get("timestamp") or []
    cl = ((res[0].get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    out = []
    for t, c in zip(ts, cl):
        if c is not None and float(c) > 0:
            day = datetime.fromtimestamp(t).strftime("%Y-%m-%d")
            out.append((day, float(c)))
    return out


def _corr(series_a, series_b):
    da = dict(series_a)
    db = dict(series_b)
    common = sorted(set(da) & set(db))
    if len(common) < 25:
        return None
    ra = [math.log(da[common[i]] / da[common[i - 1]]) for i in range(1, len(common))]
    rb = [math.log(db[common[i]] / db[common[i - 1]]) for i in range(1, len(common))]
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((a - ma) * (b - mb) for a, b in zip(ra, rb))
    va = sum((a - ma) ** 2 for a in ra)
    vb = sum((b - mb) ** 2 for b in rb)
    if va <= 0 or vb <= 0:
        return 0.0
    return round(max(-1.0, min(1.0, cov / math.sqrt(va * vb))), 3)


def _portfolio_exposure_snapshot(directory, package):
    """Compute strictly anonymized aggregate exposure percentages in-memory."""
    if directory is None and package is None:
        return dict(
            cash_pct=35.0, ai_semi_pct=0.0, kr_eq_pct=0.0, us_rwa_pct=0.0,
            crypto_pct=0.0, tier3_pct=0.0, top1_pct=0.0, top3_pct=0.0,
            g2_pct=0.0, count=0, series=[],
        )
    qb = live_valuation.read(package)
    accounts = portfolio_accounts(directory, package, quote_book=qb)
    fx_dec = Decimal(str(qb.fx["price"])) if getattr(qb, "fx", None) and qb.fx.get("price") else Decimal("1335")
    ai_tokens = {
        "NVDA", "NVDAX", "AVGO", "AVGOX", "MU", "MUX", "TSM", "TSMX",
        "ASML", "SMH", "SOXX", "QQQ", "QQQX", "005930", "005935", "000660",
        "267260", "010120", "034020", "058470", "240810", "ONTO", "CEG",
        "삼성전자", "삼성전자우", "SK하이닉스", "HD현대일렉트릭", "리노공업", "원익IPS",
    }
    total_krw = Decimal(0)
    cash_krw = ai_krw = kr_krw = us_krw = crypto_krw = tier3_krw = g2_krw = Decimal(0)
    by_sym_krw = {}
    weighted_bars = []

    with live_valuation.connection(package) as db:
        has_bars = bool(db and db.execute("SELECT 1 FROM sqlite_master WHERE name='price_bar'").fetchone())
        for acc in accounts:
            prov = acc.get("provider", "")
            for m in acc.get("marks", ()):
                val = m.get("value")
                if val is None or val <= 0:
                    continue
                ccy = m.get("currency", "KRW")
                v_krw = Decimal(val) if ccy == "KRW" else Decimal(val) * fx_dec
                total_krw += v_krw
                sym = m.get("symbol", "").strip()
                up = sym.upper()
                norm = normalize(sym).replace(" ", "")
                is_cash = norm in CASH_NAMES or up in ("KRW", "USD", "USDT", "USDC")
                if is_cash:
                    cash_krw += v_krw
                else:
                    by_sym_krw[up] = by_sym_krw.get(up, Decimal(0)) + v_krw
                    is_rwa = prov == "binance" and up in BSTOCKS
                    if prov in ("upbit", "binance") and not is_rwa:
                        crypto_krw += v_krw
                    elif ccy == "USD" or is_rwa:
                        us_krw += v_krw
                    else:
                        kr_krw += v_krw
                    if prov == "binance":
                        tier3_krw += v_krw
                    if up in ai_tokens or any(t in up for t in ("반도체", "하이닉스", "삼성전자", "일렉트릭", "NVIDIA", "BROADCOM", "MICRON")):
                        ai_krw += v_krw
                    inst = m.get("instrument")
                    code = (inst[1] if inst else up).upper()
                    if contrarian.GOVERNANCE_AUDIT.get(code, ("G1",))[0] == "G2":
                        g2_krw += v_krw
                    if has_bars and inst:
                        rows, _ = price_history.series(db, inst)
                        if len(rows) >= 30:
                            weighted_bars.append((float(v_krw), [(r["day"], float(r["closing"])) for r in rows[-120:]]))
            if prov == "binance":
                for m in acc.get("marks", ()):
                    if (m.get("symbol") or "").upper() in ("USDT", "USDC") and m.get("value"):
                        v_krw = Decimal(m["value"]) * fx_dec
                        tier3_krw += v_krw

    if total_krw <= 0:
        return dict(
            cash_pct=0.0, ai_semi_pct=0.0, kr_eq_pct=0.0, us_rwa_pct=0.0,
            crypto_pct=0.0, tier3_pct=0.0, top1_pct=0.0, top3_pct=0.0,
            g2_pct=0.0, count=0, series=[],
        )

    pct = lambda x: round(float(x / total_krw * 100), 1)
    top_vals = sorted(by_sym_krw.values(), reverse=True)
    top1 = pct(top_vals[0]) if top_vals else 0.0
    top3 = pct(sum(top_vals[:3])) if top_vals else 0.0

    # Aggregate portfolio synthetic daily return index (when price bars exist)
    port_series = []
    if weighted_bars:
        all_days = sorted(set.intersection(*(set(dict(s).keys()) for _, s in weighted_bars)))[-90:]
        if len(all_days) >= 25:
            tot_w = sum(w for w, _ in weighted_bars) or 1.0
            maps = [(w / tot_w, dict(s)) for w, s in weighted_bars]
            level = 100.0
            port_series.append((all_days[0], level))
            for i in range(1, len(all_days)):
                d0, d1 = all_days[i - 1], all_days[i]
                ret = sum(w * (mp[d1] / mp[d0] - 1.0) for w, mp in maps if mp[d0] > 0)
                level *= (1.0 + ret)
                port_series.append((d1, level))

    return dict(
        cash_pct=pct(cash_krw),
        ai_semi_pct=pct(ai_krw),
        kr_eq_pct=pct(kr_krw),
        us_rwa_pct=pct(us_krw),
        crypto_pct=pct(crypto_krw),
        tier3_pct=min(100.0, pct(tier3_krw)),
        top1_pct=top1,
        top3_pct=top3,
        g2_pct=pct(g2_krw),
        count=len(by_sym_krw),
        series=port_series,
    )


def refresh(package, directory=None, *, fetcher=None, now=None):
    """Fetch public macro shock benchmarks and rank correlated macro/micro crash risks."""
    get_bytes = fetcher or _default_get
    stamp_dt = now or datetime.now(intel.KST)
    stamp = stamp_dt.astimezone(intel.KST).isoformat(timespec="seconds")

    exp = _portfolio_exposure_snapshot(directory, package)
    port_series = exp.pop("series", [])

    macro_series = {}
    macro_stats = []
    for sym, title, d_px, d_ma60, d_rv, d_shock, desc in MACRO_BENCHMARKS:
        pts = []
        try:
            pts = _yahoo_closes(sym, get_bytes)
        except Exception:
            pts = []
        if len(pts) >= 60:
            cl = [c for _, c in pts]
            cur = cl[-1]
            ma60 = sum(cl[-60:]) / 60
            pct60 = round((cur / ma60 - 1) * 100, 1)
            rets = [cl[i] / cl[i - 1] - 1 for i in range(-21, 0)]
            rv21 = round(math.sqrt(sum(r * r for r in rets) / 21 * 252) * 100, 1)
            macro_series[sym] = pts
        else:
            cur, pct60, rv21 = d_px, d_ma60, d_rv
        macro_stats.append(dict(symbol=sym, title=title, cur=round(cur, 2), pct60=pct60, rv21=rv21, shock=d_shock, desc=desc))

    # Build correlation matrix across core macro benchmarks (fallback to empirical regime priors if empty)
    prior_corr = {
        ("SOXX", "SOXX"): 1.0, ("SOXX", "069500.KS"): 0.56, ("SOXX", "^VIX"): -0.58, ("SOXX", "^TNX"): -0.32, ("SOXX", "KRW=X"): -0.38, ("SOXX", "BTC-USD"): 0.44,
        ("069500.KS", "069500.KS"): 1.0, ("069500.KS", "^VIX"): -0.51, ("069500.KS", "^TNX"): -0.24, ("069500.KS", "KRW=X"): -0.49, ("069500.KS", "BTC-USD"): 0.31,
        ("^VIX", "^VIX"): 1.0, ("^VIX", "^TNX"): 0.19, ("^VIX", "KRW=X"): 0.42, ("^VIX", "BTC-USD"): -0.41,
        ("^TNX", "^TNX"): 1.0, ("^TNX", "KRW=X"): 0.46, ("^TNX", "BTC-USD"): -0.27,
        ("KRW=X", "KRW=X"): 1.0, ("KRW=X", "BTC-USD"): -0.18,
        ("BTC-USD", "BTC-USD"): 1.0,
    }
    hm_syms = [m["symbol"] for m in macro_stats]
    matrix = []
    for sa in hm_syms:
        row = []
        for sb in hm_syms:
            c = None
            if sa == sb:
                c = 1.0
            elif sa in macro_series and sb in macro_series:
                c = _corr(macro_series[sa], macro_series[sb])
            if c is None:
                c = prior_corr.get((sa, sb), prior_corr.get((sb, sa), 0.15))
            row.append(round(c, 2))
        matrix.append(row)

    # Portfolio correlation to each macro driver (live price series if aligned, else structural factor-beta ρ)
    ai_w = exp["ai_semi_pct"]
    kr_w = exp["kr_eq_pct"]
    us_w = exp["us_rwa_pct"]
    cry_w = exp["crypto_pct"]
    cash_w = exp["cash_pct"]
    eq_w = max(0.0, 100.0 - cash_w)

    def _est_port_corr(sym, analytical_rho):
        if port_series and sym in macro_series:
            c = _corr(port_series, macro_series[sym])
            if c is not None:
                return c
        return round(analytical_rho, 2)

    soxx_rho = _est_port_corr("SOXX", min(0.95, 0.25 + 0.011 * ai_w + 0.002 * us_w))
    vix_rho = _est_port_corr("^VIX", -min(0.92, 0.20 + 0.008 * eq_w))
    tnx_rho = _est_port_corr("^TNX", -min(0.85, 0.15 + 0.006 * ai_w + 0.004 * us_w))
    fx_rho = _est_port_corr("KRW=X", -min(0.80, 0.10 + 0.007 * kr_w - 0.002 * us_w))
    kr_rho = _est_port_corr("069500.KS", min(0.95, 0.20 + 0.0085 * kr_w))
    btc_rho = _est_port_corr("BTC-USD", min(0.90, 0.10 + 0.014 * cry_w + 0.006 * exp["tier3_pct"]))

    # Construct Macro + Micro Ranked Crash Risks
    tnx_cur = next((m["cur"] for m in macro_stats if m["symbol"] == "^TNX"), 4.94)
    vix_cur = next((m["cur"] for m in macro_stats if m["symbol"] == "^VIX"), 23.8)
    soxx_ma = next((m["pct60"] for m in macro_stats if m["symbol"] == "SOXX"), -19.4)
    fx_cur = next((m["cur"] for m in macro_stats if m["symbol"] == "KRW=X"), 1333.9)

    risks = [
        dict(
            id="MACRO-AI-SOXX", kind="매크로", title="AI·반도체 Capex 피크아웃 (SOXX 급락)",
            corr=soxx_rho, exposure_pct=ai_w,
            stress_loss_pct=round(-(0.20 * max(15.0, ai_w * 0.95 + us_w * 0.25) * (0.7 + abs(soxx_rho) * 0.5)), 1),
            trigger=f"SOXX 60일선 {soxx_ma:+.1f}% (한도 ≤45% vs 현재 {ai_w:.1f}%)",
            status=("발동 경보" if ai_w > 45.0 else "주의"),
            action="AI·반도체 비핵심주 반등일 현금화 및 신규 편입은 SOXX ρ≈0 비AI 자산(NVO 등) 한정",
        ),
        dict(
            id="MACRO-VIX-LIQ", kind="매크로", title="VIX 30↑ 변동성 폭증 · 신용 반대매매",
            corr=vix_rho, exposure_pct=round(eq_w, 1),
            stress_loss_pct=round(-(0.18 * eq_w * (0.75 + abs(vix_rho) * 0.4)), 1),
            trigger=f"VIX {vix_cur:.1f} · KRX 21일 변동성 58~63%",
            status=("발동 경보" if vix_cur >= 25.0 or cash_w < 15.0 else "주의"),
            action="현금 버퍼 35%+ 확보 전 추격 매수 전면 금지 · 대칭 variance-cap 방어 모드 유지",
        ),
        dict(
            id="MACRO-TNX-5PCT", kind="매크로", title="미 10년물 국채금리 5.0%↑ 재돌파",
            corr=tnx_rho, exposure_pct=round(ai_w + us_w * 0.5, 1),
            stress_loss_pct=round(-(0.14 * (ai_w * 0.8 + us_w * 0.4) * (0.65 + abs(tnx_rho) * 0.4)), 1),
            trigger=f"US 10Y {tnx_cur:.2f}% (경계선 5.00%)",
            status=("발동 경보" if tnx_cur >= 4.90 else "관찰"),
            action="5.0% 돌파 시 고PER 메가캡 축소 · 현금(SGOV 4.5%) & 무차입 고FCF 가치주 비중 확대",
        ),
        dict(
            id="MACRO-KR-FX", kind="매크로", title="원/달러 1,400원↑ · 외국인 현물 이탈",
            corr=fx_rho, exposure_pct=kr_w,
            stress_loss_pct=round(-(0.15 * kr_w * (0.65 + abs(kr_rho) * 0.4)), 1),
            trigger=f"USD/KRW {fx_cur:,.1f}원 · KODEX200 60일선 하회",
            status=("주의" if kr_w >= 50.0 else "관찰"),
            action="장 초반 09:00~09:30 투매 손절 금지 · 외인 3일 순매수 확인 전 Phase 1 유지",
        ),
        dict(
            id="MICRO-CASH-ZERO", kind="마이크로", title="현금(D+0) 버퍼 고갈 · 하락장 탄약 부재",
            corr=-0.92 if cash_w < 15.0 else -0.45, exposure_pct=round(max(0.0, 35.0 - cash_w), 1),
            stress_loss_pct=round(-max(3.0, (35.0 - cash_w) * 0.45), 1),
            trigger=f"실현금 {cash_w:.1f}% vs Phase 1 권장 35.0% (부족 {max(0.0, 35.0 - cash_w):.1f}%p)",
            status=("발동 경보" if cash_w < 15.0 else ("주의" if cash_w < 35.0 else "안전")),
            action="2순위 저탄력 비핵심주 반등일(시초 갭업/15:15) 매도로 RP(3.25%)·SGOV(4.5%) 충전",
        ),
        dict(
            id="MICRO-CONCENTRATION", kind="마이크로", title="상위 1~3종목 과집중 · 위기 시 ρ→1 동반하락",
            corr=round(min(0.95, 0.35 + exp["top3_pct"] * 0.008), 2), exposure_pct=exp["top3_pct"],
            stress_loss_pct=round(-(exp["top3_pct"] * 0.25), 1),
            trigger=f"상위 1종목 {exp['top1_pct']:.1f}% · 상위 3종목 {exp['top3_pct']:.1f}%",
            status=("발동 경보" if exp["top1_pct"] > 35.0 or exp["top3_pct"] > 65.0 else "주의"),
            action="Half-Kelly 상한(단일 ≤50% / G1 ≤35%) 엄수 · 비AI 역상관 2축 이상 분산",
        ),
        dict(
            id="MICRO-TIER3-RWA", kind="마이크로", title="해외거래소(Tier 3)·RWA 괴리/페그 이탈",
            corr=btc_rho, exposure_pct=exp["tier3_pct"],
            stress_loss_pct=round(-(exp["tier3_pct"] * 0.30), 1),
            trigger=f"Tier 3 해외·RWA 비중 {exp['tier3_pct']:.1f}% vs 한도 ≤15.0%",
            status=("발동 경보" if exp["tier3_pct"] > 15.0 else "안전"),
            action="15% 초과 시 RWA 추가 매수 차단 → 제도권 증권사 본주로 이관 · 본장 전 +1.5%↑ 매수금지",
        ),
        dict(
            id="MICRO-FUND-GOV", kind="마이크로", title="실적 감속(Piotroski≤2)·버블칼날·G2 거버넌스",
            corr=0.68 if exp["g2_pct"] > 0 else 0.35, exposure_pct=exp["g2_pct"],
            stress_loss_pct=round(-(max(3.0, exp["g2_pct"] * 0.30)), 1),
            trigger=f"G2 고위험 노출 {exp['g2_pct']:.1f}% (오너사익·중대재해·종전 피크아웃)",
            status=("발동 경보" if exp["g2_pct"] > 25.0 else ("주의" if exp["g2_pct"] > 0 else "안전")),
            action="3M 숫자 점검·6M Time-Stop 및 COT-ERR-04 버블/칼날 차단(현대모비스·풍산형 배제)",
        ),
    ]

    for r in risks:
        r["score"] = round(min(100.0, abs(r["corr"]) * 40.0 + abs(r["stress_loss_pct"]) * 2.4 + (15.0 if r["status"] == "발동 경보" else 0.0)), 1)
    risks.sort(key=lambda r: (-r["score"], r["stress_loss_pct"]))

    # Composite Portfolio Crash Score (0..100)
    top3_avg = sum(r["score"] for r in risks[:3]) / 3.0
    alert_cnt = sum(1 for r in risks if r["status"] == "발동 경보")
    composite_score = round(min(98.0, top3_avg * 0.85 + alert_cnt * 4.0), 1)
    worst_combo_dd = round(max(-45.0, sum(r["stress_loss_pct"] for r in risks[:3]) * 0.55), 1)

    triggers = [
        dict(name="미 10년물 금리", val=f"{tnx_cur:.2f}%", rule="5.00%↑ 경보", state=("red" if tnx_cur >= 5.0 else ("amber" if tnx_cur >= 4.85 else "green"))),
        dict(name="공포지수 (VIX)", val=f"{vix_cur:.1f}", rule="25↑ 경계 · 30↑ 위기", state=("red" if vix_cur >= 30 else ("amber" if vix_cur >= 23 else "green"))),
        dict(name="AI·반도체 편중", val=f"{ai_w:.1f}%", rule="IPS 한도 ≤45%", state=("red" if ai_w > 45.0 else ("amber" if ai_w > 35.0 else "green"))),
        dict(name="실현금 버퍼", val=f"{cash_w:.1f}%", rule="Phase 1 권장 35%+", state=("red" if cash_w < 15.0 else ("amber" if cash_w < 35.0 else "green"))),
    ]

    doc = dict(
        updated=stamp,
        composite_score=composite_score,
        worst_combo_dd=worst_combo_dd,
        alert_count=alert_cnt,
        exposures=exp,
        triggers=triggers,
        macro_stats=macro_stats,
        heatmap=dict(labels=[m["symbol"] for m in macro_stats], matrix=matrix),
        risks=risks,
    )
    if package is not None:
        intel.update_json(package, FILE, {}, lambda _: doc)
        return intel.private_json(package, FILE, {})
    return doc


def read(package):
    if package is None:
        return {}
    return intel.private_json(package, FILE, {})
