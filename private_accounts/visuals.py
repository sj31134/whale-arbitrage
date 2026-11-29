"""Toss-clarity & TradingView-pro inline SVG charts, gauges, heatmaps, and flow diagrams."""

from html import escape
import math

e = escape


def gauge_svg(label, value, lo=0.0, hi=100.0, *, warn_at=45.0, danger_at=70.0, unit="", subtitle=""):
    """TradingView dark-terminal semicircular risk speedometer gauge."""
    val = max(lo, min(hi, float(value)))
    pct = (val - lo) / max(1e-9, hi - lo)
    ang = math.pi * (1.0 - pct)
    nx = 110 + 68 * math.cos(ang)
    ny = 104 - 68 * math.sin(ang)
    color = "#F23645" if val >= danger_at else ("#F59E0B" if val >= warn_at else "#089981")
    level = "위험 경보" if val >= danger_at else ("주의 구간" if val >= warn_at else "안전 범위")
    badge_cls = "badge-warn" if val >= warn_at else "badge-pass"
    return (
        '<div class="figure-card tv-dark">'
        f'<div class="spread"><b style="color:#F8FAFC">{e(label)}</b><span class="{badge_cls}">{level}</span></div>'
        '<svg viewBox="0 0 220 128" role="img" style="width:100%;max-width:240px;display:block;margin:4px auto">'
        '<path d="M 30 104 A 80 80 0 0 1 190 104" fill="none" stroke="#2A2E39" stroke-width="16" stroke-linecap="round"/>'
        '<path d="M 30 104 A 80 80 0 0 1 70 35" fill="none" stroke="#089981" stroke-width="16" stroke-linecap="round" opacity="0.45"/>'
        '<path d="M 70 35 A 80 80 0 0 1 150 35" fill="none" stroke="#F59E0B" stroke-width="16" opacity="0.45"/>'
        '<path d="M 150 35 A 80 80 0 0 1 190 104" fill="none" stroke="#F23645" stroke-width="16" stroke-linecap="round" opacity="0.45"/>'
        f'<line x1="110" y1="104" x2="{nx:.1f}" y2="{ny:.1f}" stroke="{color}" stroke-width="4" stroke-linecap="round"/>'
        f'<circle cx="110" cy="104" r="6" fill="{color}"/>'
        f'<text x="110" y="86" text-anchor="middle" font-size="24" font-weight="750" fill="{color}">{val:.0f}{e(unit)}</text>'
        f'<text x="30" y="122" font-size="10" fill="#94A3B8">{lo:g}{e(unit)}</text>'
        f'<text x="190" y="122" text-anchor="end" font-size="10" fill="#94A3B8">{hi:g}{e(unit)}</text>'
        '</svg>'
        + (f'<small style="display:block;text-align:center;color:#94A3B8">{e(subtitle)}</small>' if subtitle else "")
        + "</div>"
    )


def donut_svg(title, slices, center_label="", center_val=""):
    """Toss-clean donut ring chart + crisp side legend. slices=[(label, pct, color)]."""
    clean = [(lbl, max(0.0, float(val)), col) for lbl, val, col in slices if float(val) > 0]
    total = sum(v for _, v, _ in clean) or 1.0
    r = 44.0
    circ = 2.0 * math.pi * r
    offset = 0.0
    arcs = ['<circle cx="64" cy="64" r="44" fill="none" stroke="#F1F5F9" stroke-width="18"/>']
    legend = []
    for lbl, val, col in clean:
        share = val / total
        seg = circ * share
        arcs.append(
            f'<circle cx="64" cy="64" r="{r:.1f}" fill="none" stroke="{col}" stroke-width="18" '
            f'stroke-dasharray="{seg:.2f} {circ - seg:.2f}" stroke-dashoffset="{-offset:.2f}" '
            f'transform="rotate(-90 64 64)"><title>{e(lbl)}: {val:.1f}%</title></circle>'
        )
        offset += seg
        legend.append(
            f'<div class="legend-row"><i style="background:{col}"></i><span>{e(lbl)}</span><b>{val:.1f}%</b></div>'
        )
    if not clean:
        legend.append('<small>표시할 비중 자료 없음</small>')
    return (
        '<div class="figure-card">'
        f'<h3>{e(title)}</h3>'
        '<div class="donut-wrap">'
        '<svg viewBox="0 0 128 128" role="img" style="width:128px;height:128px;flex:none">'
        + "".join(arcs)
        + f'<text x="64" y="59" text-anchor="middle" font-size="10" fill="#64748B">{e(center_label)}</text>'
        f'<text x="64" y="76" text-anchor="middle" font-size="14.5" font-weight="750" fill="#0F172A">{e(center_val)}</text>'
        '</svg>'
        f'<div class="donut-legend">{"".join(legend)}</div></div></div>'
    )


def hbar_svg(title, rows, *, unit="%", limit=None, limit_label=""):
    """TradingView dark-grid horizontal comparison chart. rows=[(label, value, color, tag)]."""
    max_abs = max([abs(float(r[1])) for r in rows] + ([abs(float(limit))] if limit is not None else []) + [10.0])
    h = max(92, 28 + len(rows) * 32)
    svg_parts = []
    # Hairline gridlines
    for frac in (0.25, 0.5, 0.75, 1.0):
        gx = 168 + 235 * frac
        svg_parts.append(f'<line x1="{gx:.1f}" y1="14" x2="{gx:.1f}" y2="{h - 10}" stroke="#2A2E39" stroke-width="1"/>')
    if limit is not None:
        lx = 168 + 235 * (float(limit) / max_abs)
        svg_parts.append(
            f'<line x1="{lx:.1f}" y1="12" x2="{lx:.1f}" y2="{h - 10}" stroke="#F59E0B" stroke-width="1.6" stroke-dasharray="4 3"/>'
            f'<text x="{lx:.1f}" y="10" font-size="9.5" font-weight="700" fill="#F59E0B" text-anchor="middle">{e(limit_label)}</text>'
        )
    for idx, (lbl, val, col, tag) in enumerate(rows):
        y = 22 + idx * 32
        w = max(5.0, 235.0 * (abs(float(val)) / max_abs))
        svg_parts.append(
            f'<text x="4" y="{y + 13}" font-size="11.5" font-weight="600" fill="#E2E8F0">{e(lbl[:18])}</text>'
            f'<rect x="168" y="{y}" width="{w:.1f}" height="17" rx="4" fill="{col}" opacity="0.92"/>'
            f'<text x="{175 + w:.1f}" y="{y + 13}" font-size="11" font-weight="700" fill="#F8FAFC">'
            f'{float(val):+.1f}{e(unit)} {e(tag)}</text>'
        )
    return (
        '<div class="figure-card tv-dark">'
        f'<h3 style="color:#F8FAFC">{e(title)}</h3>'
        f'<svg viewBox="0 0 535 {h}" role="img" style="width:100%;height:auto;display:block">{"".join(svg_parts)}</svg>'
        "</div>"
    )


def heatmap_svg(title, row_labels, col_labels, matrix):
    """TradingView-style correlation heatmap (emerald inverse <-> coral contagion)."""
    cw, ch = 64, 30
    left = 112
    top = 28
    w = left + cw * len(col_labels) + 10
    h = top + ch * len(row_labels) + 12
    cells = []
    for j, c_lbl in enumerate(col_labels):
        cx = left + j * cw + cw / 2
        cells.append(f'<text x="{cx:.1f}" y="18" text-anchor="middle" font-size="10.5" font-weight="650" fill="#94A3B8">{e(c_lbl[:8])}</text>')
    for i, r_lbl in enumerate(row_labels):
        y = top + i * ch
        cells.append(f'<text x="4" y="{y + 19}" font-size="11" font-weight="650" fill="#E2E8F0">{e(r_lbl[:14])}</text>')
        for j, _ in enumerate(col_labels):
            v = matrix[i][j]
            label = "미확인" if v is None else f"{v:+.2f}"
            x = left + j * cw
            if v is None:
                bg, fg = "#334155", "#CBD5E1"
            elif v >= 0.65:
                bg, fg = "#F23645", "#fff"
            elif v >= 0.35:
                bg, fg = "#F59E0B", "#0F172A"
            elif v >= 0.10:
                bg, fg = "#334155", "#E2E8F0"
            elif v <= -0.15:
                bg, fg = "#089981", "#fff"
            else:
                bg, fg = "#1E293B", "#34D399"
            cells.append(
                f'<rect x="{x + 2}" y="{y + 2}" width="{cw - 4}" height="{ch - 4}" rx="5" fill="{bg}"/>'
                f'<text x="{x + cw / 2:.1f}" y="{y + 19}" text-anchor="middle" font-size="11" font-weight="700" fill="{fg}">{label}</text>'
            )
    return (
        '<div class="figure-card tv-dark">'
        f'<h3 style="color:#F8FAFC">{e(title)}</h3>'
        f'<svg viewBox="0 0 {w} {h}" role="img" style="width:100%;height:auto;display:block">{"".join(cells)}</svg>'
        '<small style="color:#94A3B8">에메랄드(역상관 분산 방어) ↔ 앰버/레드(+0.65↑ 동반 폭락 위험)</small>'
        "</div>"
    )


def scatter_svg(title, x_label, y_label, points, *, x_max=35.0, y_max=180.0):
    """TradingView obsidian 2D Risk-Reward Scatter SVG."""
    w, h = 540, 245
    pad_l, pad_r, pad_t, pad_b = 46, 20, 18, 36
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b

    def sx(v):
        return pad_l + pw * min(1.0, max(0.0, float(v) / max(1.0, x_max)))

    def sy(v):
        return pad_t + ph * (1.0 - min(1.0, max(0.0, float(v) / max(1.0, y_max))))

    zone_w = sx(min(18.0, x_max)) - pad_l
    zone_h = sy(60.0) - pad_t
    shapes = [
        f'<rect x="{pad_l}" y="{pad_t}" width="{max(0, zone_w):.1f}" height="{max(0, zone_h):.1f}" fill="#089981" opacity="0.16"/>',
        f'<text x="{pad_l + 6}" y="{pad_t + 14}" font-size="10" font-weight="700" fill="#34D399">최적 스윗스팟 (하방≤18% · 상승≥60%)</text>',
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}" stroke="#334155" stroke-width="1"/>',
        f'<line x1="{pad_l}" y1="{pad_t + ph}" x2="{pad_l + pw}" y2="{pad_t + ph}" stroke="#334155" stroke-width="1"/>',
        f'<text x="{pad_l + pw / 2}" y="{h - 8}" text-anchor="middle" font-size="10.5" fill="#94A3B8">{e(x_label)}</text>',
        f'<text x="14" y="{pad_t + ph / 2}" text-anchor="middle" font-size="10.5" fill="#94A3B8" transform="rotate(-90 14 {pad_t + ph / 2})">{e(y_label)}</text>',
    ]
    for lbl, dn, up, wt, state in points:
        cx, cy = sx(dn), sy(up)
        rad = 6.0 if wt <= 0 else min(15.0, 6.0 + wt * 0.22)
        if state == "pass":
            col, op = "#089981", "0.94"
        elif state == "wait":
            col, op = "#F59E0B", "0.80"
        else:
            col, op = "#64748B", "0.40"
        shapes.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{rad:.1f}" fill="{col}" opacity="{op}" stroke="#0F172A" stroke-width="1.2">'
            f'<title>{e(lbl)}: 하방 -{dn:.1f}% / 상승 +{up:.1f}% / 비중 {wt:.1f}%</title></circle>'
        )
        if state in ("pass", "wait"):
            shapes.append(
                f'<text x="{cx + rad + 3:.1f}" y="{cy + 4:.1f}" font-size="10" font-weight="700" fill="#F8FAFC">{e(lbl)}</text>'
            )
    return (
        '<div class="figure-card tv-dark">'
        f'<h3 style="color:#F8FAFC">{e(title)}</h3>'
        f'<svg viewBox="0 0 {w} {h}" role="img" style="width:100%;height:auto;display:block">{"".join(shapes)}</svg>'
        '<small style="color:#94A3B8">에메랄드=완전 통과 · 앰버=과열/실적 대기 · 슬레이트=버블·칼날 차단 (크기=비중)</small>'
        "</div>"
    )


def flow_svg(title, steps):
    """Toss-clean horizontal process flow SVG. steps=[(num, title, subtitle, color)]."""
    n = max(1, len(steps))
    bw, gap, pad = 138, 20, 8
    w = pad * 2 + n * bw + (n - 1) * gap
    h = 78
    nodes = []
    for idx, (num, st_title, sub, col) in enumerate(steps):
        x = pad + idx * (bw + gap)
        nodes.append(
            f'<rect x="{x}" y="8" width="{bw}" height="62" rx="10" fill="#FFFFFF" stroke="{col}" stroke-width="1.8"/>'
            f'<rect x="{x}" y="8" width="{bw}" height="21" rx="9" fill="{col}"/>'
            f'<text x="{x + 9}" y="22" font-size="10.5" font-weight="700" fill="#FFFFFF">{e(num)} · {e(st_title[:12])}</text>'
            f'<text x="{x + 9}" y="44" font-size="10" font-weight="650" fill="#0F172A">{e(sub[:18])}</text>'
            f'<text x="{x + 9}" y="59" font-size="9.2" fill="#64748B">{e(sub[18:36])}</text>'
        )
        if idx < n - 1:
            ax1 = x + bw + 2
            ax2 = ax1 + gap - 5
            nodes.append(
                f'<line x1="{ax1}" y1="39" x2="{ax2}" y2="39" stroke="#94A3B8" stroke-width="2"/>'
                f'<polygon points="{ax2},35 {ax2 + 6},39 {ax2},43" fill="#94A3B8"/>'
            )
    return (
        '<div class="figure-card">'
        f'<h3>{e(title)}</h3>'
        f'<svg viewBox="0 0 {w} {h}" role="img" style="width:100%;height:auto;display:block">{"".join(nodes)}</svg>'
        "</div>"
    )
