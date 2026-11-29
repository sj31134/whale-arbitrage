"""Visual Macro & Micro Crash-Risk Correlation Radar Page (/risks)."""

from html import escape

from . import chat_page, crash_risk, visuals

e = escape


def alert_strip(directory, package, base):
    """Compact Top-3 Crash-Risk strip embedded cleanly inside ★ 종합 상황판."""
    doc = crash_risk.read(package)
    if not doc:
        doc = crash_risk.refresh(package, directory)
    top3 = doc["risks"][:3]
    cards = []
    for idx, r in enumerate(top3, 1):
        cls = "badge-warn" if r["status"] == "발동 경보" else "badge-info"
        cards.append(
            '<article class="era-card">'
            f'<div class="spread"><b>#{idx} [{e(r["kind"])}] {e(r["title"])}</b>'
            f'<span class="{cls}">{e(r["status"])} · ρ {r["corr"]:+.2f}</span></div>'
            f'<div style="font-size:1.08rem;font-weight:750;margin:.35rem 0;color:#933327">'
            f'-20% 충격 시 {r["stress_loss_pct"]:+.1f}% (노출 {r["exposure_pct"]:.1f}%)</div>'
            f'<small>대응: {e(r["action"])}</small></article>'
        )
    return (
        '<section id="risk-alert-strip" style="background:#fffaf6;border:2px solid #c26a1b;border-radius:12px;padding:1rem;margin:1rem 0">'
        '<div class="spread">'
        f'<div><h2 style="margin:0">🚨 내 포트폴리오 핵심 폭락 리스크 TOP 3 (위험점수 {doc["composite_score"]:.0f}/100)</h2>'
        f'<small>복합충격 예상낙폭 <b>{doc["worst_combo_dd"]:+.1f}%</b> · 발동 경보 <b>{doc["alert_count"]}건</b></small></div>'
        f'<a class="desk-link" href="{e(base)}/risks"><b>전체 매크로·마이크로 차트 &amp; 히트맵 열기 ↗</b></a>'
        '</div>'
        f'<div class="era-grid" style="margin-top:.75rem">{"".join(cards)}</div></section>'
    )


def render(directory, package, base, csrf, query, css):
    q = query or {}
    doc = crash_risk.read(package)
    if not doc:
        doc = crash_risk.refresh(package, directory)
    exp = doc["exposures"]
    done_banner = (
        '<p class="badge-pass" style="padding:8px 12px;display:inline-block">실시간 매크로·마이크로 상관계수 및 포트폴리오 폭락 리스크 스캔을 갱신했습니다.</p>'
        if q.get("done") == "refreshed"
        else ""
    )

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
        (r["title"][:16], r["stress_loss_pct"], "#b93829" if r["status"] == "발동 경보" else "#c26a1b", f'ρ {r["corr"]:+.2f}')
        for r in doc["risks"][:6]
    ]
    non_ai = max(0.0, round(exp["kr_eq_pct"] + exp["us_rwa_pct"] - exp["ai_semi_pct"], 1))
    donut_slices = [
        ("AI·반도체 편중 (한도 45%)", exp["ai_semi_pct"], "#b93829"),
        ("비AI 본주·성장/가치", non_ai, "#0d7a5f"),
        ("코인·해외Tier3", exp["crypto_pct"], "#c26a1b"),
        ("현금·단기채 버퍼", exp["cash_pct"], "#2b5b84"),
    ]

    hm = doc["heatmap"]
    rows_html = []
    for idx, r in enumerate(doc["risks"], 1):
        cls = "badge-warn" if r["status"] == "발동 경보" else ("badge-info" if r["status"] == "주의" else "badge-pass")
        rows_html.append(
            f'<tr><td><b>#{idx}</b></td>'
            f'<td><span class="badge-info">{e(r["kind"])}</span></td>'
            f'<td><b>{e(r["title"])}</b><br><small>{e(r["trigger"])}</small></td>'
            f'<td class="num"><b>{r["corr"]:+.2f}</b></td>'
            f'<td class="num">{r["exposure_pct"]:.1f}%</td>'
            f'<td class="num" style="color:#933327;font-weight:700">{r["stress_loss_pct"]:+.1f}%</td>'
            f'<td><span class="{cls}">{e(r["status"])}</span><br><small>{e(r["action"])}</small></td></tr>'
        )

    body = [
        '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta name="referrer" content="no-referrer"><title>폭락 리스크 레이더 · Whale Tracking</title><style>',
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
        '<div class="spread" style="margin-top:1rem"><div><h1 style="margin:0">🚨 포트폴리오 폭락 리스크 레이더</h1>'
        f'<small>내 실제 계좌 노출과 가장 상관성 높은 매크로·마이크로 폭락 요인을 매일 자동 선별 · 갱신 {e(doc["updated"])}</small></div>'
        f'<form method="post" action="{e(base)}/desk/manager/risks-run"><input type="hidden" name="csrf" value="{e(csrf)}">'
        '<button type="submit">오늘 폭락 리스크 재스캔</button></form></div>',
        done_banner,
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
        + visuals.heatmap_svg("6대 매크로 충격 지표 간 동조(상관) 히트맵", hm["labels"], hm["labels"], hm["matrix"])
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
