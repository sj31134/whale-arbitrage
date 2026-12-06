"""Visual Macro & Micro Crash-Risk Correlation Radar Page (/risks)."""

from html import escape

from . import evidence_pipeline, chat_page, crash_risk, store, visuals

e = escape


def _limits_summary(limits):
    days = limits["market_days"]
    dates = [f'{e(m)} {e(span[0])}' + (f' ~ {e(span[1])}' if span[0] != span[1] else '')
             for m, span in limits["price_dates"].items()]
    for field, label in (("balance_dates", "보유 원장"), ("cash_dates", "예수금 원장")):
        if limits.get(field):
            lo, hi = limits[field]
            dates.append(label + " " + e(lo) + (" ~ " + e(hi) if lo != hi else ""))
    coverage = limits.get("cash_coverage")
    if coverage:
        dates.append(f'계좌·통화 {int(coverage["expected"])}개 중 예수금 미기재 {int(coverage["missing"])}개'
                     f' · 기준시각 경과 {int(coverage["stale"])}개')
    if limits.get("fx_at"):
        dates.append("원/달러 " + e(limits["fx_at"]))
    if limits.get("usdt_at"):
        dates.append("USDT/USD " + e(limits["usdt_at"]))
    reasons = "".join(f"<li>{e(reason)}</li>" for reason in limits["reasons"])
    scenario = limits.get("cash_scenario")
    partial = (f'<p>보유 원장 수량을 기준으로 평가한 비현금 자산 {scenario["invested_krw"]:,.0f}원. '
               f'미기재 계좌의 실제 예수금 합계가 원화 환산 {scenario["needed_krw"]:,}원 이상이면 '
               '현금 비중 35%를 충족합니다.</p>') if scenario else ""
    return (f'<p><b>{e(limits["mode"])}</b> · AI·반도체 상한 {e(limits["ai_cap"])} · '
            f'현금 하한 {e(limits["cash_floor"])} · 점검 {e(limits["checked"])}</p>'
            f'<p>시장별 완료일 KR {e(days["KR"])} · US {e(days["US"])}</p>'
            + ('<p>자료 기준일·시각 ' + ' · '.join(dates) + '</p>' if dates else '')
            + (f'<ul>{reasons}</ul>' if reasons else '') + partial)


def _cash_form(limits, base, csrf):
    targets = limits.get("cash_targets", {})
    api = (f'<section id="cash-statement"><h2>계좌별 예수금</h2>'
           f'<form method="post" action="{e(base)}/desk/manager/cash-api">'
           f'<input type="hidden" name="csrf" value="{e(csrf)}"><button>메리츠 원화 예수금 API 조회</button></form>')
    if not targets:
        return api + "</section>"
    options = []
    for (provider, alias, currency), (status, _, _) in sorted(
            targets.items(), key=lambda item: (item[1][0] == "확인", item[0])):
        value = "|".join((provider, alias, currency))
        label = f"{store.PROVIDERS.get(provider, provider)} · {alias} · {currency} ({status})"
        options.append(f'<option value="{e(value)}">{e(label)}</option>')
    return (api + '<details><summary>별도 잔고 증빙 입력</summary>'
            f'<form method="post" action="{e(base)}/desk/manager/cash-statement" autocomplete="off">'
            f'<input type="hidden" name="csrf" value="{e(csrf)}">'
            '<label>계좌 · 통화 <select name="cash_key" required><option value="">선택</option>'
            + "".join(options) + '</select></label> '
            '<label>실제 예수금 <input name="balance" type="number" min="0" step="any" required></label> '
            '<label>잔고 기준시각 (한국시간) <input name="as_of" type="datetime-local" step="1" required></label> '
            '<button type="submit">예수금 저장</button></form>'
            '<p>계좌 잔고 화면에서 선택한 통화의 금액과 기준시각을 확인해 입력하세요. '
            '잔고가 0이면 0을 입력하세요.</p></details></section>')


def _limits_panel(doc, limits):
    rows = "".join(
        f'<tr><td>{e(row["checked"])}</td><td>{e(row.get("mode", "기존 기록 · 마감 미검증"))}</td>'
        f'<td>{e(row["ai_cap"])}</td><td>{e(row.get("concentration", "—"))}</td><td>{e(row["cash_floor"])}</td>'
        f'<td>{e(row["us_day"])} · {e(row["us_alert"])}</td></tr>'
        for row in reversed(doc.get("limit_history", [])[-10:])
    )
    return ('<section><h2>현재 한도 점검</h2>' + _limits_summary(limits)
            + '<h3>저장한 한도 점검 이력</h3>'
            + ('<table><thead><tr><th>점검 시각 (KST)</th><th>판정 기준</th>'
               f'<th>AI·반도체 ≤{crash_risk.AI_CAP_PCT}%</th>'
               f'<th>종목 집중 ≤{crash_risk.TOP1_LIMIT_PCT}%·{crash_risk.TOP3_LIMIT_PCT}%</th>'
               f'<th>현금 ≥{crash_risk.CASH_FLOOR_PCT}%</th><th>미국 거래일 · SOXX·NVDA 동반 급락</th></tr></thead>'
               f'<tbody>{rows}</tbody></table>' if rows else '<p>검증된 한도 점검 기록 대기</p>')
            + '</section>')


def _hedge_panel(hedge_doc, stage):
    if not hedge_doc:
        return ""
    active = stage in ("경계", "위험", "한도")
    badge = (f'<span class="badge-warn">경보 {e(stage)} · 방어 검토 활성</span>'
             if active else f'<span class="badge-info">경보 {e(stage)} · 사전 참고치</span>')
    if hedge_doc.get("calculated"):
        bear = hedge_doc.get("bear") or {}
        if bear.get("complete"):
            bear_txt = (f'동시 약세 시나리오 -{bear["loss_pct"]:.1f}% '
                        f'({bear["loss_krw"]:,}원 · 전 종목 {bear["matched"]}/{bear["total"]} 확인)')
        elif bear.get("matched"):
            unmatched = bear["total"] - bear["matched"]
            bear_txt = (f'보유분 약세 시나리오 확인분 -{bear["known_loss_pct"]:.1f}% '
                        f'({bear["known_loss_krw"]:,}원 · {bear["matched"]}/{bear["total"]}종목, '
                        f'미등록 {unmatched}종목 제외로 전체 합계 보류)')
        else:
            bear_txt = f'보유분 약세 시나리오 미등록 (0/{bear.get("total", 0)}종목)'
        need = (f'<b>헤지 필요분(C − R) {hedge_doc["need_pct"]:.1f}%p ({hedge_doc["need_krw"]:,}원)</b>'
                if hedge_doc["need_pct"] > 0
                else "<b>헤지 필요분(C − R) 0.0%p · 복합 위기 손실이 낙폭 여유 안이라 추가 헤지 불필요</b>")
        other_note = (f' · 비주식(코인·금·스테이블코인) 위기 손실 기여 {hedge_doc["other_crisis_loss_pct"]:.1f}%p'
                      if hedge_doc.get("other_crisis_loss_pct") else "")
        missing_cash = (f' (예수금 미기재 {hedge_doc["missing_cash_accounts"]}개 계좌는 보수적으로 0원 처리)'
                        if hedge_doc.get("missing_cash_accounts") else "")
        summary = (
            f'<p>{badge} · 손실 여유 R = {hedge_doc["room_pct"]:.1f}% ((0.25 − d) ÷ (1 − d)) · '
            f'복합 위기 손실 C = -{hedge_doc["crisis_loss_pct"]:.1f}% ({hedge_doc["crisis_loss_krw"]:,}원){other_note} · '
            f'{need}</p><p>{e(bear_txt)}</p>'
            f'<p><b>재원 점검</b>: 현금 {hedge_doc["cash_floor_pct"]}% 하한 유지 기준 현재 현금 {hedge_doc["cash_pct"]:.1f}%'
            f'{e(missing_cash)} · 하한 초과 현금 여력 {hedge_doc["cash_excess_pct"]:.1f}%p '
            f'({hedge_doc["cash_excess_krw"]:,}원)로 여력이 작으므로, 나머지는 보유분 기대값 재평가'
            '(기대수익률 &lt; 8% 또는 손익비 &lt; 2배) 교체분에서 조달합니다. 2배 이상 인버스·옵션·단순 현금화 매도는 기본 제외합니다.</p>'
        )
    else:
        room_txt = (f'손실 여유 R = {hedge_doc["room_pct"]:.1f}% · '
                    if hedge_doc.get("room_pct") is not None else "")
        summary = f'<p>{badge} · {room_txt}규모 산정 보류: {e(hedge_doc.get("reason") or "자료 대기")}</p>'

    rows = []
    for inst in hedge_doc.get("instruments", ()):
        exp = f'{inst["exposure_pct"]:.1f}%' if inst.get("exposure_pct") is not None else "—"
        if not inst.get("available"):
            split_cell = size_cell = "— (상장 1배 없음)"
        elif inst.get("size_pct") is None:
            split_cell = size_cell = "산정 보류"
        else:
            split_cell = f'{inst["split_pct"]:.1f}% ({inst["split_krw"]:,}원)'
            size_cell = f'{inst["size_pct"]:.1f}% ({inst["size_krw"]:,}원)'
        if inst.get("vol_pct") is not None and inst.get("monthly_drag_pct") is not None:
            cost_cell = (f'연 {inst["annual_drag_pct"]:+.1f}% · 월 {inst["monthly_drag_pct"]:+.1f}% '
                         f'<small>({inst["vol_pct"]:.1f}%, {e(inst["vol_day"])} {e(inst["vol_basis"])})</small>')
        else:
            cost_cell = "미확인"
        rows.append(
            f'<tr><td><b>{e(inst["index"])}</b></td><td>{e(inst["product"])}</td>'
            f'<td>{inst["shock_pct"]:+.0f}%</td><td>{exp}</td>'
            f'<td>{split_cell}</td><td>{size_cell}</td><td>{cost_cell}</td></tr>'
        )
    release = " · ".join(e(item) for item in hedge_doc.get("release", ()))
    invalidate = " · ".join(e(item) for item in hedge_doc.get("invalidate", ()))
    return (
        '<h3 id="hedge-review">헤지 검토안 · 낙폭 여유 기준 (이 Mac 화면 전용)</h3>'
        + summary
        + '<div class="comparison"><table><thead><tr><th>지수</th><th>공개 상장 1배 인버스</th><th>지수 위기 충격</th>'
        '<th>보유 노출 비중</th><th>노출 비례 배분 규모</th><th>단독 환산 규모 (필요분÷충격)</th>'
        '<th>예상 비용 (변동성 끌림)</th></tr></thead><tbody>'
        + "".join(rows)
        + '</tbody></table></div>'
        + f'<p><small><b>해제 조건</b>: {release}</small></p>'
        + f'<p><small><b>반증 조건</b>: {invalidate}</small></p>'
    )


def _stage_panel(package):
    """경보 단계(CLAUDE.md 3절). 로컬 화면이라 포트폴리오 낙폭 수치와 헤지 규모도 보인다."""
    from . import risk_stage
    doc = risk_stage.read(package)
    if not doc.get("stage"):
        return ('<section id="risk-stage"><h2>경보 단계</h2><p>아직 계산하지 않았습니다. 예약 수집이 돌거나 '
                '<code>python3 -m private_accounts risk-stage</code>를 실행하면 채워집니다.</p></section>')
    portfolio, market, counts = doc.get("portfolio") or {}, doc.get("market") or {}, doc.get("holdings") or {}
    if portfolio.get("drawdown_pct") is not None:
        loss = (f'기록 고점({e(portfolio.get("peak_day"))}) 대비 {portfolio["drawdown_pct"]:+.1f}% · '
                f'{e(portfolio.get("first_day"))}~{e(portfolio.get("last_day"))} {portfolio.get("days")}일 기록')
    else:
        loss = f'기록 {portfolio.get("days", 0)}일 · 낙폭 판정 보류'
    rows = "".join(f'<tr><td>{e(s["name"])}</td><td>{e(s["state"])}</td><td>{e(s["evidence"])}</td>'
                   f'<td>{e(s["source"])}</td></tr>' for s in doc.get("signals", []))
    held = (f'재점검선 이탈 {counts.get("breached", 0)}건 · 10% 이내 {counts.get("near", 0)}건 · '
            f'점검 {counts.get("checked", 0)}건 · 일봉 부족 {counts.get("no_bars", 0)}건'
            if counts else "보유분 재점검선 미점검")
    listed = counts.get("rows") or []
    lines = ""
    if listed:
        lines = ('<h3 id="recheck-lines">재점검선에 닿거나 다가간 보유 종목 (이 Mac 화면 전용)</h3>'
                 '<div class="comparison"><table><thead><tr><th>종목</th><th>상태</th><th>재점검선</th><th>가격</th><th>선 대비</th>'
                 '<th>일봉 기준일</th></tr></thead><tbody>'
                 + "".join(f'<tr><td>{e(r["symbol"])}</td><td>{e(r["state"])}</td><td>{e(r["line"])} {e(r["currency"])}</td>'
                           f'<td>{e(r["price"])}</td><td>{r["gap_pct"]:+.1f}%</td><td>{e(r["day"])}</td></tr>'
                           for r in listed)
                 + '</tbody></table></div><p><small>재점검선 = 22거래일 최고가 − 3×ATR(22). 이탈은 자동 매도가 아니라 '
                   '그날 안에 재점검 메모(가설 유지·훼손·자료 부족)를 쓰는 신호다.</small></p>')
    hedge_html = _hedge_panel(doc.get("hedge"), doc["stage"])
    return (f'<section id="risk-stage"><h2>경보 단계 · {e(doc["stage"])}</h2>'
            f'<p>시장 {e(market.get("stage", "미확인"))} (경계 {market.get("alert", 0)}개 · 주의 {market.get("caution", 0)}개)'
            f' · 포트폴리오 {e(portfolio.get("stage", "미확인"))} · {loss}</p>'
            f'<p>{held} · 점검 {e(doc.get("checked"))}</p>'
            '<div class="comparison"><table><thead><tr><th>신호</th><th>상태</th><th>근거</th><th>출처</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>' + hedge_html + lines +
            f'<p><small>받지 않는 신호: {e(" · ".join(doc.get("not_collected", [])))}</small></p></section>')


def _rates_panel(package):
    from . import rates
    try:
        return rates.panel(package)
    except Exception:
        return '<section id="rates-panel"><h2>금리와 변동성</h2><p>자료를 읽지 못했습니다.</p></section>'


def _macro_panel(doc):
    rows = []
    for row in doc.get("macro_stats", []):
        day = row.get("as_of")
        label = e(row["title"])
        if day:
            label = f'<a href="{e(row["source"])}" rel="noreferrer">{label}</a>'
        receipt = row.get("checked") or "—"
        status = " · ".join(filter(None, [row.get("state", "기준일 미확인"), row.get("fetch_status")]))
        rows.append(f'<tr><td>{label}</td><td>{e(day or "—")}</td>'
                    f'<td>{row["cur"] if day else "—"}</td><td>{e(status)}</td><td>{e(receipt)}</td></tr>')
    return ('<section><h2>매크로 관측 근거</h2><table><thead><tr><th>원천</th><th>완료 일봉</th>'
            '<th>종가</th><th>수집 상태</th><th>원천 확인시각</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></section>')


def _current_ranking(doc, limits):
    saved = doc.get("limits", {})
    evidence = ("mode", "market_days", "price_dates", "balance_dates", "cash_dates", "cash_coverage",
                "fx_at", "usdt_at", "ai_cap", "cash_floor")
    return (limits["cash_floor"] != "미확인" and doc.get("risks") and doc.get("heatmap", {}).get("observed_only")
            and all(limits.get(key) == saved.get(key) for key in evidence))


def _public_alerts(doc, limits):
    day = limits["market_days"]["US"]
    triggers = crash_risk.market_triggers(doc.get("macro_stats", ()), day)
    if not triggers:
        return ""
    labels = {"red": "경보", "amber": "주의", "green": "기준 이내"}
    items = " · ".join(f'{e(t["name"])} {e(t["val"])} ({labels[t["state"]]})' for t in triggers)
    return f'<p><b>시장 경보 지표</b> · 미국 {e(day)} 종가 · {items}</p>'


def alert_strip(directory, package, base, limits=None):
    """Compact Top-3 Crash-Risk strip embedded cleanly inside ★ 종합 상황판."""
    doc = crash_risk.read(package)
    if limits is None:
        limits = crash_risk.cash_limits(directory, package)
    if not _current_ranking(doc, limits):
        return ('<section id="risk-alert-strip" data-watch><h2>폭락 리스크 점검</h2>'
                + _public_alerts(doc, limits) + _limits_summary(limits)
                + (f'<p><a href="{e(base)}/risks#cash-statement">계좌별 예수금 조회·증빙</a></p>'
                   if limits.get("cash_coverage", {}).get("missing_accounts") or limits.get("cash_coverage", {}).get("stale") else "")
                + f'<p>현재 자료 기준 복합충격 순위 산정 대기 · <a href="{e(base)}/risks">한도·근거 확인</a></p></section>')
    top3 = doc["risks"][:3]
    cards = []
    for idx, r in enumerate(top3, 1):
        cls = "badge-warn" if r["status"] == "발동 경보" else "badge-info"
        cards.append(
            '<article class="era-card">'
            f'<div class="spread"><b>#{idx} [{e(r["kind"])}] {e(r["title"])}</b>'
            f'<span class="{cls}">{e(r["status"])} · {e(r["corr_basis"])} ρ {r["corr"]:+.2f}</span></div>'
            f'<div style="font-size:1.08rem;font-weight:750;margin:.35rem 0;color:#933327">'
            f'-20% 충격 시 {r["stress_loss_pct"]:+.1f}% (노출 {r["exposure_pct"]:.1f}%)</div>'
            f'<small>대응: {e(r["action"])}</small></article>'
        )
    return (
        '<section id="risk-alert-strip" data-watch style="background:#fffaf6;border:2px solid #c26a1b;border-radius:12px;padding:1rem;margin:1rem 0">'
        '<div class="spread">'
        f'<div><h2 style="margin:0">🚨 내 포트폴리오 핵심 폭락 리스크 TOP 3 (위험점수 {doc["composite_score"]:.0f}/100)</h2>'
        f'<small>저장한 스캔 {e(doc["updated"])} · 복합충격 예상낙폭 <b>{doc["worst_combo_dd"]:+.1f}%</b> · 발동 경보 <b>{doc["alert_count"]}건</b></small></div>'
        f'<a class="desk-link" href="{e(base)}/risks"><b>전체 매크로·마이크로 차트 &amp; 히트맵 열기 ↗</b></a>'
        '</div>'
        f'<div class="era-grid" style="margin-top:.75rem">{"".join(cards)}</div></section>'
    )


def render(directory, package, base, csrf, query, css):
    q = query or {}
    doc = crash_risk.read(package)
    done_banner = (
        '<p class="badge-info">폭락 리스크 스캔을 갱신했습니다.</p>'
        if q.get("done") == "refreshed" else
        '<p class="badge-info">예수금을 저장하고 현재 한도를 다시 계산했습니다.</p>' if q.get("done") == "cash" else ""
    )
    header = (
        '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>폭락 리스크 레이더 · Whale Tracking</title>'
    )
    toolbar = (
        '<div class="spread"><div><h1>포트폴리오 폭락 리스크 레이더</h1>'
        f'<small>최근 점검 {e(doc.get("updated") or "기록 대기")}</small></div>'
        f'<form method="post" action="{e(base)}/desk/manager/risks-run"><input type="hidden" name="csrf" value="{e(csrf)}">'
        '<button type="submit">오늘 폭락 리스크 재스캔</button></form></div>'
    )
    live_limits = crash_risk.cash_limits(directory, package)
    evidence = (_stage_panel(package) + _limits_panel(doc, live_limits) + _cash_form(live_limits, base, csrf)
                + _rates_panel(package) + _macro_panel(doc) + evidence_pipeline.factor_panel(package,directory))
    if not _current_ranking(doc, live_limits):
        return (header + '<style>' + css + '</style><main>' + chat_page.navigation(base, "risks")
                + toolbar + done_banner + _public_alerts(doc, live_limits) + evidence
                + '<p>포트폴리오 평가 또는 매크로 완료 일봉을 확인할 때까지 복합충격 순위 산정을 보류합니다.</p></main></html>').encode()
    exp = doc["exposures"]
    trig_pills = []
    for t in doc["triggers"]:
        cls = "badge-warn" if t["state"] in ("red", "amber") else "badge-pass"
        icon = "🔴" if t["state"] == "red" else ("🟡" if t["state"] == "amber" else "🟢")
        trig_pills.append(
            f'<div class="kpi-box {"warn" if t["state"] != "green" else "pass"}">'
            f'<small>{icon} {e(t["name"])} · {e(t["rule"])}</small>'
            f'<strong>{e(t["val"])}</strong><span class="{cls}">{e(t["state"].upper())}</span></div>'
        )

    risk_bars = [
        (r["title"][:16], r["stress_loss_pct"], "#b93829" if r["status"] == "발동 경보" else "#c26a1b", f'{r["corr_basis"]} ρ {r["corr"]:+.2f}')
        for r in doc["risks"][:6]
    ]
    non_ai = max(0.0, round(exp["kr_eq_pct"] + exp["us_rwa_pct"] - exp["ai_semi_pct"], 1))
    donut_slices = [
        ("AI·반도체 편중 (한도 45%)", exp["ai_semi_pct"], "#b93829"),
        ("기타 주식·ETF (미분류 포함)", non_ai, "#0d7a5f"),
        ("코인·해외Tier3", exp["crypto_pct"], "#c26a1b"),
        ("법정통화 현금", exp["cash_pct"], "#2b5b84"),
    ]

    hm = doc["heatmap"]
    rows_html = []
    for idx, r in enumerate(doc["risks"], 1):
        cls = "badge-warn" if r["status"] == "발동 경보" else ("badge-info" if r["status"] in ("주의", "미확인") else "badge-pass")
        rows_html.append(
            f'<tr><td><b>#{idx}</b></td>'
            f'<td><span class="badge-info">{e(r["kind"])}</span></td>'
            f'<td><b>{e(r["title"])}</b><br><small>{e(r["trigger"])}</small></td>'
            f'<td class="num"><b>{r["corr"]:+.2f}</b><br><small>{e(r["corr_basis"])}</small></td>'
            f'<td class="num">{r["exposure_pct"]:.1f}%</td>'
            f'<td class="num" style="color:#933327;font-weight:700">{r["stress_loss_pct"]:+.1f}%</td>'
            f'<td><span class="{cls}">{e(r["status"])}</span><br><small>{e(r["action"])}</small></td></tr>'
        )

    body = [
        header + '<style>',
        css,
        '.figure-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr));gap:14px;margin:14px 0}'
        '.figure-card{background:#fff;border:1px solid #cbd7d5;border-radius:12px;padding:14px}'
        '.figure-card h3{margin:0 0 8px;font-size:.98rem}'
        '.donut-wrap{display:flex;align-items:center;gap:14px;flex-wrap:wrap}'
        '.donut-legend{flex:1;min-width:160px;display:grid;gap:6px}'
        '.legend-row{display:flex;align-items:center;gap:7px;font-size:.83rem}'
        '.legend-row i{width:10px;height:10px;border-radius:3px;display:inline-block;flex:none}'
        '.legend-row b{margin-left:auto;font-variant-numeric:tabular-nums}',
        '</style><header><div><strong>Whale Tracking</strong><small>로컬 투자 관리 · 매크로·마이크로 폭락 리스크</small></div></header><main>',
        chat_page.navigation(base, "risks"),
        toolbar,
        done_banner,
        evidence,
        f'<div class="kpi-strip">{"".join(trig_pills)}</div>',
        '<div class="figure-grid">'
        + visuals.gauge_svg(
            "종합 폭락 위험 지수", doc["composite_score"], 0, 100,
            warn_at=45, danger_at=68, subtitle=f'복합 위기 시 예상 최대낙폭 {doc["worst_combo_dd"]:+.1f}% (허용 ≤-20%)'
        )
        + visuals.donut_svg("실제 계좌 위험 노출 구조", donut_slices, "현금", f'{exp["cash_pct"]:.1f}%')
        + visuals.hbar_svg("상위 6대 리스크 -20% 충격 시 계좌 손실(%)", risk_bars, unit="%", limit=20, limit_label="MDD 한도 -20%")
        + '</div>',
        '<div class="figure-grid">'
        + visuals.heatmap_svg("6대 매크로 상관 · 공통 종가 25일 이상", hm["labels"], hm["labels"], hm["matrix"])
        + visuals.flow_svg("매일 폭락 리스크 방어 루틴", [
            ("1단계", "트리거 확인", "10Y≥5%·VIX≥25·AI>45% 적신호 체크", "#b93829"),
            ("2단계", "현금 35% 충전", "반등일 비핵심주 매도→RP/SGOV", "#c26a1b"),
            ("3단계", "상관 ρ 희석", "SOXX ρ≈0 비AI 자산으로 교체", "#0b5d46"),
        ])
        + '</div>',
        '<section id="risk-ranking"><h2>매크로·마이크로 상관성 순위 (가장 위험한 순서)</h2>'
        '<div class="comparison"><table><thead><tr>'
        '<th>순위</th><th>구분</th><th>리스크 요인 · 현재 발동 조건</th><th>상관계수 ρ</th><th>노출 비중</th><th>-20% 충격 시 손실</th><th>상태 · 즉시 행동</th>'
        f'</tr></thead><tbody>{"".join(rows_html)}</tbody></table></div></section>',
        '</main></html>',
    ]
    return "".join(body).encode()
