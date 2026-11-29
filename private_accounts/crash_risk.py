"""Daily Macro & Micro Portfolio Crash-Risk Correlation Scanner.

Combines public macro shock series (SOXX, VIX, US10Y, USD/KRW, BTC, KOSPI/SPY)
with in-memory local portfolio factor/custody/concentration exposures so the
dashboard surfaces the top correlated crash drivers without leaking balances.
"""

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
import json
import math
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from agents import intelligence as intel
from agents.equities.daily_bars import BSTOCKS
from agents.portfolio import CASH_NAMES, portfolio_accounts
from . import contrarian, live_valuation, local_sources, market_review, price_history, store

FILE = "crash_risk_radar.json"

MACRO_BENCHMARKS = (
    ("SOXX", "미국 반도체 ETF (SOXX)", -0.20, "AI·반도체 Capex 피크아웃 충격"),
    ("^VIX", "공포지수 (VIX)", +0.40, "변동성 급등 · 강제 반대매매 캐스케이드"),
    ("^TNX", "미 10년물 국채금리", +0.12, "장기금리 상승 · 멀티플 압축"),
    ("KRW=X", "원/달러 환율", +0.05, "원/달러 급등 · 외국인 현물 이탈"),
    ("BTC-USD", "비트코인 (BTC)", -0.25, "암호화폐 · 해외거래소 유동성 쇼크"),
    ("069500.KS", "KODEX 200 (KRX)", -0.15, "코스피 신용 반대매매·동반 급락"),
)


def _default_get(url):
    req = Request(url, headers={"User-Agent": "whale-tracking/1.0 local risk radar"})
    with urlopen(req, timeout=7) as resp:
        return resp.read(2_000_000)


def _benchmark_day(sym, now):
    if sym in ("BTC-USD", "KRW=X"):
        day = now.astimezone(timezone.utc).date() - timedelta(days=1)
        if sym == "KRW=X":
            while day.weekday() >= 5:
                day -= timedelta(days=1)
        return day
    return _last_session(now, us=sym != "069500.KS")


def _yahoo_closes(sym, url, cutoff, now, get_bytes):
    doc = json.loads(get_bytes(url))
    result = doc["chart"]["result"][0]
    meta = result["meta"]
    if meta.get("symbol") != sym or meta.get("dataGranularity") != "1d":
        return []
    zone = ZoneInfo(meta["exchangeTimezoneName"])
    today = now.astimezone(zone).date()
    session_end = meta.get("currentTradingPeriod", {}).get("regular", {}).get("end")
    ended = (isinstance(session_end, (int, float)) and datetime.fromtimestamp(session_end, zone).date() == today
             and now.timestamp() >= session_end + 1200)
    points = {}
    for stamp, value in zip(result["timestamp"], result["indicators"]["quote"][0]["close"]):
        day = datetime.fromtimestamp(stamp, zone).date()
        if day <= cutoff and (day < today or (day == today and ended)) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0:
            points[day.isoformat()] = value
    return sorted(points.items())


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


def _last_session(now, *, us=False):
    zone = ZoneInfo("America/New_York") if us else intel.KST
    local = now.astimezone(zone)
    day = local.date()
    close = time(13 if day.isoformat() in market_review.US_EARLY_CLOSE else 16) if us else time(15, 30)
    if local.time() < close:
        day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _fresh(stamp, day, zone, now):
    if not stamp:
        return False
    observed = datetime.fromisoformat(stamp)
    return observed.tzinfo is not None and observed <= now and observed.astimezone(zone).date() >= day


def _cash_in_currency(symbol, currency):
    name = symbol.strip().upper()
    return (name == currency or name in ("현금", "예수금") or
            (name, currency) in (("원화", "KRW"), ("달러", "USD")))


def _cash_coverage(accounts, package, now):
    # mark_account drops zero-quantity rows. An explicit workbook zero still evidences cash.
    workbook = None
    for account in accounts:
        marks = account["marks"]
        currencies = {m["currency"] for m in marks}
        cash = {m["currency"] for m in marks if _cash_in_currency(m["symbol"], m["currency"])}
        if currencies and currencies <= cash:
            continue
        if account["source"] != "workbook" or package is None:
            return False
        if workbook is None:
            workbook = local_sources.workbook_accounts(package / "accounts_stocks.xlsx")
        when, books = workbook
        book = books.get((account["provider"], account["account"]), {})
        if when != account["as_of"] or not book:
            return False
        recorded = {ccy for sym, ccy, *_ in book["rows"] if _cash_in_currency(sym, ccy)}
        if not recorded or not currencies <= recorded:
            return False
        for currency in recorded:
            us = currency == "USD"
            zone = ZoneInfo("America/New_York") if us else intel.KST
            if not _fresh(when, _last_session(now, us=us), zone, now):
                return False
    return True


def _portfolio_exposure_snapshot(directory, package, now):
    """Aggregate locally. A missing balance, valuation or conversion blocks the denominator."""
    if directory is None:
        return None
    qb = live_valuation.read(package)
    accounts = portfolio_accounts(directory, package, quote_book=qb)
    if not _cash_coverage(accounts, package, now):
        return None
    present = {(a["provider"], a["account"]) for a in accounts}
    with store.database(directory) as db:
        if any(registered and (provider, alias) not in present
               for provider, alias, registered, _, _ in store.profiles(db)):
            return None
    kr_day, us_day = _last_session(now), _last_session(now, us=True)
    ny = ZoneInfo("America/New_York")
    fx = qb.fx or {}
    fx_dec = Decimal(fx["price"]) if fx.get("price") and _fresh(fx["at"], us_day, ny, now) else None
    ai_tokens = {
        "NVDA", "NVDAX", "AVGO", "AVGOX", "MU", "MUX", "TSM", "TSMX",
        "ASML", "SMH", "SOXX", "005930", "005935", "000660",
        "267260", "010120", "034020", "058470", "240810", "ONTO", "CEG",
        "삼성전자", "삼성전자우", "SK하이닉스", "HD현대일렉트릭", "리노공업", "원익IPS",
    }
    total_krw = Decimal(0)
    cash_krw = ai_krw = kr_krw = us_krw = crypto_krw = tier3_krw = g2_krw = Decimal(0)
    unknown_ai = Decimal(0)
    by_sym_krw = {}
    weighted_bars = []

    with live_valuation.connection(package) as db:
        has_bars = bool(db and db.execute("SELECT 1 FROM sqlite_master WHERE name='price_bar'").fetchone())
        for acc in accounts:
            prov = acc.get("provider", "")
            for m in acc.get("marks", ()):
                val = m.get("value")
                ccy = m.get("currency")
                if val is None or val < 0 or ccy not in ("USD", "KRW"):
                    return None
                if ccy == "USD" and (fx_dec is None or fx_dec <= 0):
                    return None
                sym = m["symbol"].strip()
                up = sym.upper()
                is_cash = up in CASH_NAMES
                inst = m.get("instrument")
                venue = inst[0] if inst else None
                if venue in ("KRAKEN_X", "BINANCE_B", "upbit"):
                    zone, day = timezone.utc, now.astimezone(timezone.utc).date() - timedelta(days=1)
                elif venue in ("AMEX", "NASDAQ", "NYSE") or (venue is None and ccy == "USD"):
                    zone, day = ny, us_day
                else:
                    zone, day = intel.KST, kr_day
                # A workbook's mtime alone does not establish a market price.
                stamp = m.get("at") if m.get("price") is not None else None
                if _cash_in_currency(sym, ccy) or (not stamp and acc["source"] == "snapshot"):
                    stamp = acc["as_of"]
                if not _fresh(stamp, day, zone, now):
                    return None
                if m.get("fx_at") and not _fresh(m["fx_at"], us_day, ny, now):
                    return None
                v_krw = Decimal(val) if ccy == "KRW" else Decimal(val) * fx_dec
                total_krw += v_krw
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
                    code = (inst[1] if inst else up).upper()
                    pid = intel.position_id(prov, acc["account"], sym, ccy)
                    tags = set(qb.tags.get(pid, ()))
                    if "factor:ai_semi" in tags and "factor:non_ai_semi" in tags:
                        unknown_ai += v_krw
                    elif "factor:ai_semi" in tags or code in ai_tokens or up in ai_tokens or "반도체" in up:
                        ai_krw += v_krw
                    elif "factor:non_ai_semi" not in tags and up not in ("USDT", "USDC"):
                        unknown_ai += v_krw
                    if contrarian.GOVERNANCE_AUDIT.get(code, ("G1",))[0] == "G2":
                        g2_krw += v_krw
                    if has_bars and inst:
                        rows, _ = price_history.series(db, inst)
                        if len(rows) >= 30:
                            weighted_bars.append((float(v_krw), [(r["day"], float(r["closing"])) for r in rows[-120:]]))
    if total_krw <= 0:
        return None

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
        cash_floor=("충족" if cash_krw * 100 >= total_krw * 35 else "미달"),
        ai_cap=("초과" if ai_krw * 100 > total_krw * 45 else
                "충족" if (ai_krw + unknown_ai) * 100 <= total_krw * 45 else "미확인"),
        unclassified_pct=pct(unknown_ai),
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

    exp = _portfolio_exposure_snapshot(directory, package, stamp_dt)
    port_series = exp.pop("series", []) if exp else []
    overnight = market_review.overnight_watch(package, stamp_dt)
    check = dict(checked=stamp, cash_floor=exp["cash_floor"] if exp else "미확인",
                 ai_cap=exp["ai_cap"] if exp else "미확인",
                 us_day=overnight["day"], us_alert=overnight["state"])

    macro_series = {}
    macro_stats = []
    previous = {r["symbol"]: r for r in read(package).get("macro_stats", []) if r.get("as_of")}
    for sym, title, shock, desc in MACRO_BENCHMARKS:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym, safe='')}?range=6mo&interval=1d"
        cutoff = _benchmark_day(sym, stamp_dt)
        try:
            pts = _yahoo_closes(sym, url, cutoff, stamp_dt, get_bytes)
        except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError):
            pts = []
        row = dict(symbol=sym, title=title, shock=shock, desc=desc, source=url,
                   cur=None, pct60=None, rv21=None, as_of=None, checked=None, state="미관측")
        if len(pts) >= 60:
            cl = [c for _, c in pts]
            cur = cl[-1]
            rets = [cl[i] / cl[i - 1] - 1 for i in range(-21, 0)]
            row.update(cur=round(cur, 2), pct60=round((cur / (sum(cl[-60:]) / 60) - 1) * 100, 1),
                       rv21=round(math.sqrt(sum(r * r for r in rets) / 21 * 252) * 100, 1),
                       as_of=pts[-1][0], checked=stamp, state="관측일 지연")
            if pts[-1][0] == cutoff.isoformat():
                macro_series[sym] = pts
                row["state"] = "완료 일봉"
        prior = previous.get(sym, {})
        if prior and (row["as_of"] is None or prior["as_of"] > row["as_of"]) and prior["as_of"] <= cutoff.isoformat():
            row.update({k: prior[k] for k in ("cur", "pct60", "rv21", "as_of", "checked")})
            row["state"] = "이전 관측"
        macro_stats.append(row)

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

    doc = dict(updated=stamp, exposures=exp, macro_stats=macro_stats, limits=check, risks=[],
               heatmap=dict(labels=hm_syms, matrix=matrix))
    if not exp or len(macro_series) != len(MACRO_BENCHMARKS):
        return _save(package, doc)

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
    metrics = {row["symbol"]: row for row in macro_stats}
    tnx_cur = metrics["^TNX"]["cur"]
    vix_cur = metrics["^VIX"]["cur"]
    soxx_ma = metrics["SOXX"]["pct60"]
    fx_cur = metrics["KRW=X"]["cur"]

    risks = [
        dict(
            id="MACRO-AI-SOXX", kind="매크로", title="AI·반도체 Capex 피크아웃 (SOXX 급락)",
            corr=soxx_rho, exposure_pct=ai_w,
            stress_loss_pct=round(-(0.20 * max(15.0, ai_w * 0.95 + us_w * 0.25) * (0.7 + abs(soxx_rho) * 0.5)), 1),
            trigger=f"SOXX 60일선 {soxx_ma:+.1f}% · 확인한 AI·반도체 노출 {ai_w:.1f}% 이상",
            status={"초과": "발동 경보", "미확인": "미확인", "충족": "주의"}[exp["ai_cap"]],
            action="AI·반도체 비핵심주 반등일 현금화 및 신규 편입은 SOXX ρ≈0 비AI 자산(NVO 등) 한정",
        ),
        dict(
            id="MACRO-VIX-LIQ", kind="매크로", title="VIX 30↑ 변동성 폭증 · 신용 반대매매",
            corr=vix_rho, exposure_pct=round(eq_w, 1),
            stress_loss_pct=round(-(0.18 * eq_w * (0.75 + abs(vix_rho) * 0.4)), 1),
            trigger=f"VIX {vix_cur:.1f}",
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
            status=("발동 경보" if cash_w < 15.0 else ("주의" if exp["cash_floor"] == "미달" else "안전")),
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
        dict(name="AI·반도체 편중", val=exp["ai_cap"], rule="IPS 한도 ≤45%", state={"초과":"red", "미확인":"amber", "충족":"green"}[exp["ai_cap"]]),
        dict(name="실현금 버퍼", val=exp["cash_floor"], rule="현금 하한 35%", state=("red" if exp["cash_floor"] == "미달" else "green")),
    ]

    doc.update(
        composite_score=composite_score,
        worst_combo_dd=worst_combo_dd,
        alert_count=alert_cnt,
        exposures=exp,
        triggers=triggers,
        macro_stats=macro_stats,
        heatmap=dict(labels=[m["symbol"] for m in macro_stats], matrix=matrix),
        risks=risks,
    )
    return _save(package, doc)


def _save(package, doc):
    # Merge under the existing private JSON lock: a delayed scan cannot replace a newer check.
    def merge(old):
        day = doc["updated"][:10]
        by_day = {row["checked"][:10]: row for row in old.get("limit_history", ())}
        if day not in by_day or by_day[day]["checked"] <= doc["updated"]:
            by_day[day] = doc["limits"]
        latest, earlier = (old, doc) if old.get("updated", "") > doc["updated"] else (doc, old)
        previous = {r["symbol"]: r for r in earlier.get("macro_stats", []) if r.get("as_of")}
        rows = []
        for row in latest["macro_stats"]:
            prior = previous.get(row["symbol"])
            if prior and (prior["as_of"], prior["checked"]) > (row.get("as_of") or "", row.get("checked") or ""):
                row = dict(prior, state="이전 관측")
            rows.append(row)
        return dict(latest, macro_stats=rows, limit_history=[by_day[d] for d in sorted(by_day)])

    if package is None:
        return merge({})
    intel.update_json(package, FILE, {}, merge)
    return read(package)


def read(package):
    if package is None:
        return {}
    return intel.private_json(package, FILE, {})
