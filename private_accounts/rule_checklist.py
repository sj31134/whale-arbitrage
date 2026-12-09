"""홈 맨 위의 '오늘의 규칙 점검표'. 사용자가 정한 규칙(CLAUDE.md 2~4절)과 검증 토너먼트 우승 규칙이
지금 보유분 어디에 걸렸는지, 규칙상 다음 단계가 무엇인지를 한 표로 모은다.

새로 계산하지 않고 이미 저장된 로컬 결과만 읽는다.
- 경보 단계·재점검 가격선·위험 공시·헤지 규모: `.local/risk_stage.json` (risk_stage.refresh)
- 현금·AI 편중·종목 집중·해외거래소 한도: `.local/crash_risk_radar.json` (crash_risk.refresh)
- 변동성 목표 규칙의 현재 노출: `.local/signal_tournament.json` (signal_tournament.run)

표의 종목·비중·금액은 이 Mac의 화면에만 그린다. 매수·매도 결정과 주문은 사용자가 한다.
"""

from datetime import datetime, timedelta
from html import escape as e

from agents import intelligence as intel
from decimal import Decimal, InvalidOperation

from . import crash_risk, research_book, risk_stage, signal_tournament

STALE = timedelta(hours=36)
STABLE = ("USDT", "USDC")
LEVELS = ("결정 필요", "확인 필요", "정상", "자료 대기")
TONE = {"결정 필요": "warn", "확인 필요": "info", "정상": "pass", "자료 대기": "muted"}
STAGE_STEP = {
    "정상": "아침 브리핑에 한 줄로 남깁니다.",
    "주의": "재점검 가격선·한도에 다가간 건수를 확인합니다.",
    "경계": "헤지 검토안을 확인합니다. 신규 편입은 매수 기준 세 가지와 1R 안에서만. 보유분 기대값 재평가를 앞당깁니다.",
    "위험": "헤지 규모를 확인하고 교체 후보를 검토한 뒤 계속 보유·헤지·교체를 결정합니다.",
    "한도": "계속 보유·헤지·교체 가운데 무엇으로 갈지 다시 정합니다.",
}
# 검증 토너먼트 시장과 헤지 계산의 노출 묶음. S&P 500은 나스닥100 묶음으로 대신 본다.
TRACKS = (("^SOX", "semi", "반도체 노출(국내·미국 합산)"), ("^GSPC", "ndx", "나스닥100 노출(S&P 500 대용)"))


def _row(area, rule, now, level, step, link):
    return dict(area=area, rule=rule, now=now, level=level, step=step, link=link)


def _fresh(stamp, now):
    try:
        return now - datetime.fromisoformat(stamp) <= STALE
    except (TypeError, ValueError):
        return False


def _limit(name, value, caution, limit, *, floor=False):
    """(상태, 규칙 문구). floor는 하한(현금), 아니면 상한."""
    if value is None:
        return "자료 대기", f"{'≥' if floor else '≤'} {limit}%"
    if floor:
        return ("결정 필요" if value < limit else "정상"), f"≥ {limit}%"
    if value > limit:
        return "결정 필요", f"≤ {limit}% (주의 {caution}%)" if caution else f"≤ {limit}%"
    if caution and value > caution:
        return "확인 필요", f"≤ {limit}% (주의 {caution}%)"
    return "정상", f"≤ {limit}%" + (f" (주의 {caution}%)" if caution else "")


def holding_value(name, price, idea):
    """가설 원장의 약세·기준·강세 목표를 현재가로 다시 재서 매수·보유 유지 기준(CLAUDE.md 2·5절)과 대조한다."""
    if not idea:
        return None
    a = idea["a"]
    # 토큰화 주식은 USDT·USDC로 표시된다. 달러 가설과는 1:1로 보고 그 가정을 적는다.
    pegged = bool(price and price[1] in STABLE and a.get("currency") == "USD")
    if pegged:
        price = (price[0], "USD")
    if not price or price[1] != a.get("currency"):
        return _row(f"보유 판정 · {name}", "5절 보유분 기대값 재평가", f'현재가 통화가 가설({a.get("currency")})과 달라 재평가 불가',
                    "자료 대기", "같은 통화의 현재가가 들어오면 다시 잽니다.", "/research")
    try:
        m = research_book.metrics(dict(a, entry=str(Decimal(price[0]))))
    except (InvalidOperation, KeyError, ZeroDivisionError, ValueError):
        return None
    payoff = "산정 불가" if m["payoff"] is None else f'{m["payoff"]:.1f}배'
    now = (f'현재가 {price[0]} {price[1]} · 기대수익률 {m["expected"]:+.1f}% · 손익비 {payoff} · 안전마진 {m["margin"]:+.1f}%'
           f' · 가설 만기 {idea["due"]}' + (" · 스테이블코인 1:1 가정" if pegged else ""))
    held = m["expected"] >= 8 and m["payoff"] is not None and m["payoff"] >= 2
    if m["qualifies"]:
        return _row(f"보유 판정 · {name}", "매수 기준 통과(≥12% · ≥3배 · ≥20%)", now, "확인 필요",
                    "추가 편입 후보입니다. 크기는 1R(계좌 손실 1.2%)로 잡고 종목 집중·AI 편중 한도와 먼저 대조합니다.", "/research")
    if held:
        return _row(f"보유 판정 · {name}", "보유 유지 기준 충족(≥8% · ≥2배)", now, "정상",
                    "유지 구간입니다. 매수 기준에는 못 미쳐 추가 편입 근거는 없습니다.", "/research")
    return _row(f"보유 판정 · {name}", "보유 유지 기준 미달(<8% 또는 <2배)", now, "결정 필요",
                "교체 검토 구간입니다. 같은 위험 예산의 후보와 비용·세금을 뺀 기대값으로 비교해 유지·축소·교체를 정합니다.", "/research")


def build(package, now=None, holdings=None):
    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    stage = risk_stage.read(package)
    radar = crash_risk.read(package)
    tour = signal_tournament.read(package)
    rows = []

    # 1. 경보 단계
    if stage.get("stage") and _fresh(stage.get("checked"), now):
        level = "결정 필요" if stage["stage"] in ("위험", "한도") else "확인 필요" if stage["stage"] in ("주의", "경계") else "정상"
        market = stage.get("market") or {}
        rows.append(_row("경보 단계", "3절 경보 단계표", f'{stage["stage"]} · 경계 {market.get("alert", 0)}개 · 주의 {market.get("caution", 0)}개',
                         level, STAGE_STEP.get(stage["stage"], "단계를 확인합니다."), "/risks#risk-stage"))
    else:
        rows.append(_row("경보 단계", "3절 경보 단계표", "36시간 안의 계산 없음", "자료 대기",
                         "예약 수집이 돌거나 risk-stage를 실행하면 채워집니다.", "/risks#risk-stage"))

    # 2. 재점검 가격선 (종목별)
    held = stage.get("holdings") or {}
    if held.get("checked") and _fresh(held.get("at"), now):
        broken = [r for r in held.get("rows", ()) if r["state"] == "이탈"]
        near = [r for r in held.get("rows", ()) if r["state"] != "이탈"]
        for r in broken:
            rows.append(_row(f'재점검선 · {r["symbol"]}', "4절 재점검 가격선(22일 고가 − 3×ATR)",
                             f'선 {r["line"]} · 현재 {r["price"]} ({r["gap_pct"]:+.1f}%) · {r["day"]}', "결정 필요",
                             "오늘 안에 재점검 메모: 가설 유지·훼손·자료 부족. 자동 매도 아님.", "/risks#hedge-review"))
        if near:
            rows.append(_row(f"재점검선 근접 {len(near)}건", "선까지 10% 이내",
                             " · ".join(f'{r["symbol"]} {r["gap_pct"]:+.1f}%' for r in near), "확인 필요",
                             "이탈하면 그날 재점검 메모를 씁니다.", "/risks#hedge-review"))
        if not broken and not near:
            rows.append(_row("재점검선", "4절 재점검 가격선", f'{held["checked"]}종목 모두 선에서 10% 넘게 위', "정상",
                             "다음 수집 회차에 다시 잽니다.", "/risks#hedge-review"))
    else:
        rows.append(_row("재점검선", "4절 재점검 가격선", "36시간 안의 계좌 대조 없음", "자료 대기",
                         "계좌 원장을 갱신하면 채워집니다.", "/risks#hedge-review"))

    # 3. 위험 공시
    filing = next((s for s in stage.get("signals", ()) if s["name"] == "보유분 공시"), None)
    if filing and filing["state"] != "미확인":
        rows.append(_row("보유분 공시", "증자·전환사채·감사의견·대주주 매도", filing["evidence"],
                         "결정 필요" if filing["state"] == "경계" else "정상",
                         "공시 원문을 열어 가설에 미치는 영향을 적습니다." if filing["state"] == "경계" else "새 공시를 기다립니다.",
                         "/research"))

    # 4. 집중 한도 (2절)
    exp = radar.get("exposures") or {}
    checked = (radar.get("limits") or {}).get("checked")
    if exp and _fresh(checked, now):
        for name, key, caution, limit, floor, step in (
            ("현금 비중", "cash_pct", None, crash_risk.CASH_FLOOR_PCT, True, "하한 미달 — 현금을 채울 재원을 정합니다."),
            ("단일 종목", "top1_pct", crash_risk.TOP1_CAUTION_PCT, crash_risk.TOP1_LIMIT_PCT, False,
             "한도 초과분은 기대값 재평가로 교체 후보를 검토합니다."),
            ("상위 3종목 합계", "top3_pct", crash_risk.TOP3_CAUTION_PCT, crash_risk.TOP3_LIMIT_PCT, False,
             "한도 초과분은 기대값 재평가로 교체 후보를 검토합니다."),
            ("AI·반도체 편중", "ai_semi_pct", crash_risk.AI_CAUTION_PCT, crash_risk.AI_CAP_PCT, False,
             "한도 초과 시 반도체·나스닥100 1배 인버스 헤지 검토안을 봅니다."),
            ("해외거래소·RWA", "tier3_pct", None, crash_risk.TIER3_CAP_PCT, False, "한도 초과분의 수탁처 이전을 검토합니다."),
        ):
            value = exp.get(key)
            level, rule = _limit(name, value, caution, limit, floor=floor)
            if key == "ai_semi_pct" and exp.get("unclassified_pct"):
                note = f' · 미분류 {exp["unclassified_pct"]:.1f}%'
            else:
                note = ""
            rows.append(_row(name, f"2절 한도 {rule}", "미확인" if value is None else f"{value:.1f}%{note}", level,
                             step if level != "정상" else "한도 안입니다.", "/risks"))
    else:
        reasons = (radar.get("limits") or {}).get("reasons") or []
        cash = any("예수금" in reason for reason in reasons)
        rows.append(_row("집중 한도", "2절 리스크 한도",
                         " · ".join(reasons) if reasons and _fresh(checked, now) else "36시간 안의 한도 점검 없음",
                         "확인 필요" if cash else "자료 대기",
                         "계좌별 예수금을 입력해야 현금·종목 집중·AI 편중 한도를 잴 수 있습니다(실제 0도 입력)."
                         if cash else "예약 수집의 분석 단계가 돌면 채워집니다.", "/risks#cash-statement"))

    # 5. 헤지 규모 (4절, 사용자가 고른 1배 인버스)
    hedge = stage.get("hedge") or {}
    tracks = {r["key"]: r for r in hedge.get("instruments", ())}
    if hedge.get("calculated"):
        need = hedge.get("need_pct") or 0
        sized = [r for r in hedge["instruments"] if r.get("available") and r.get("split_pct")]
        detail = " · ".join(f'{r["index"]} {r["product"]} {r["split_pct"]:.1f}%({r["split_krw"]:,}원)' for r in sized)
        rows.append(_row("헤지 규모", "4절 낙폭 여유로 1배 인버스 규모",
                         f'위기 손실 {hedge["crisis_loss_pct"]:.1f}% · 낙폭 여유 {hedge["room_pct"]:.1f}% · 필요분 {need:.1f}%'
                         + (f" · {detail}" if detail else ""),
                         "결정 필요" if need > 0 else "정상",
                         "헤지할지, 얼마나, 해제 조건은 무엇으로 할지 정합니다. 사건 헤지(수일~수주)용이고 변동성 끌림 비용이 있습니다."
                         if need > 0 else "낙폭 여유 안입니다.", "/risks#hedge-review"))
    else:
        rows.append(_row("헤지 규모", "4절 낙폭 여유로 1배 인버스 규모", hedge.get("reason") or "계산 전", "자료 대기",
                         "일별 평가 기록이 5일 쌓이고 계좌 대조가 끝나면 계산합니다.", "/risks#hedge-review"))

    # 6. 검증 토너먼트 우승 규칙
    champ = tour.get("champion")
    if champ and _fresh(tour.get("checked"), now):
        for sym, key, label in TRACKS:
            if sym not in champ["passed"]:
                continue
            rule_now = champ["positions"][sym]
            have = (tracks.get(key) or {}).get("exposure_pct")
            if have is None:
                now_text, level = f"규칙 노출 {rule_now:.0%} · 내 노출 미확인", "자료 대기"
            else:
                now_text = f"{label} {have:.1f}% · 규칙 노출 {rule_now:.0%} → 규칙 계산값 {have * rule_now:.1f}%"
                level = "확인 필요" if have > 0 and rule_now < 1 else "정상"
            rows.append(_row(f'검증 규칙 · {tour["markets"][sym]["label"]}', f'{champ["label"]} (표본 외 통과)', now_text, level,
                             "규칙대로 줄일지, 1배 인버스로 덮을지, 그대로 둘지 정합니다. 검증은 지수 기준이고 수익이 아니라 낙폭을 줄이는 규칙입니다."
                             if level == "확인 필요" else "규칙과 맞습니다.", "/tournament#signal-bracket"))
    else:
        rows.append(_row("검증 규칙", "데이터 검증 토너먼트", "36시간 안의 우승 규칙 없음", "자료 대기",
                         "예약 수집 회차가 signal-tournament를 돌리면 채워집니다.", "/tournament#signal-bracket"))
    # 7. 보유 종목별 기대값 재평가 (5절)
    if holdings is not None:
        missing = []
        for h in holdings:
            row = holding_value(h["name"], h["price"], h["idea"])
            if row:
                rows.append(row)
            else:
                missing.append(h["name"])
        if missing:
            rows.append(_row(f"가설 미등록 {len(missing)}종목", "5절 보유분 기대값 재평가", " · ".join(missing), "자료 대기",
                             "약세·기준·강세 목표를 가설 원장에 등록해야 정리·유지·추가 편입을 규칙으로 판정할 수 있습니다.",
                             "/research"))
    rows.sort(key=lambda r: LEVELS.index(r["level"]))
    return dict(checked=now.isoformat(timespec="seconds"), rows=rows,
                counts={level: sum(r["level"] == level for r in rows) for level in LEVELS})


def render(package, base, now=None, holdings=None):
    doc = build(package, now, holdings)
    counts = doc["counts"]
    summary = " · ".join(f"{level} {n}" for level, n in counts.items() if n)
    body = [f'<div class="spread"><h2>오늘의 규칙 점검표</h2><small>{e(summary)}</small></div>',
            '<p class="rules-note">직접 정한 한도·재점검선·헤지 규칙과 검증된 규칙이 지금 어디에 걸렸는지와 규칙상 다음 단계입니다. '
            '매수·매도·비중 결정과 주문은 직접 하십니다.</p>',
            '<div class="comparison"><table><thead><tr><th>판정</th><th>항목</th><th>지금</th><th>규칙</th><th>다음 단계</th></tr></thead><tbody>']
    def line(r):
        return (f'<tr><td><span class="badge-{TONE[r["level"]]}">{e(r["level"])}</span></td>'
                f'<td><a href="{e(base + r["link"])}"><b>{e(r["area"])}</b></a></td><td>{e(r["now"])}</td>'
                f'<td><small>{e(r["rule"])}</small></td><td>{e(r["step"])}</td></tr>')

    shown = [r for r in doc["rows"] if r["level"] != "정상"]
    calm = [r for r in doc["rows"] if r["level"] == "정상"]
    body.extend(line(r) for r in shown)
    body.append("</tbody></table></div>")
    if calm:
        body.append(f'<details class="rules-calm"><summary>정상 {len(calm)}건 보기</summary><div class="comparison"><table><tbody>'
                    + "".join(line(r) for r in calm) + "</tbody></table></div></details>")
    return "".join(body)
