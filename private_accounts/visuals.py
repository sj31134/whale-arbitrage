"""CSP-safe inline SVG vector charts, gauges, heatmaps, and workflow figures."""

from html import escape
import math

e = escape


def gauge_svg(label, value, lo=0.0, hi=100.0, *, warn_at=45.0, danger_at=70.0, unit="", subtitle=""):
    """Semicircular SVG speedometer gauge (0..100 or custom range)."""
    val = max(lo, min(hi, float(value)))
    pct = (val - lo) / max(1e-9, hi - lo)
    ang = math.pi * (1.0 - pct)
    nx = 110 + 70 * math.cos(ang)
    ny = 105 - 70 * math.sin(ang)
    color = "#b93829" if val >= danger_at else ("#c26a1b" if val >= warn_at else "#0b5d46")
    level = "위험 경보" if val >= danger_at else ("주의 구간" if val >= warn_at else "안전 범위")
    return (
        '<div class="figure-card">'
        f'<div class="spread"><b>{e(label)}</b><span class="{"badge-warn" if val >= warn_at else "badge-pass"}">{level}</span></div>'
        '<svg viewBox="0 0 220 128" role="img" style="width:100%;max-width:240px;display:block;margin:4px auto">'
        '<path d="M 30 105 A 80 80 0 0 1 190 105" fill="none" stroke="#e4ece9" stroke-width="16" stroke-linecap="round"/>'
        f'<path d="M 30 105 A 80 80 0 0 1 70 36" fill="none" stroke="#0d7a5f" stroke-width="16" stroke-linecap="round" opacity="0.28"/>'
        f'<path d="M 70 36 A 80 80 0 0 1 150 36" fill="none" stroke="#c26a1b" stroke-width="16" opacity="0.28"/>'
        f'<path d="M 150 36 A 80 80 0 0 1 190 105" fill="none" stroke="#b93829" stroke-width="16" stroke-linecap="round" opacity="0.28"/>'
        f'<line x1="110" y1="105" x2="{nx:.1f}" y2="{ny:.1f}" stroke="{color}" stroke-width="4" stroke-linecap="round"/>'
        f'<circle cx="110" cy="105" r="6" fill="{color}"/>'
        f'<text x="110" y="88" text-anchor="middle" font-size="22" font-weight="700" fill="{color}">{val:.0f}{e(unit)}</text>'
        f'<text x="30" y="122" font-size="10" fill="#5b6e70">{lo:g}{e(unit)}</text>'
        f'<text x="190" y="122" text-anchor="end" font-size="10" fill="#5b6e70">{hi:g}{e(unit)}</text>'
        '</svg>'
        + (f'<small style="display:block;text-align:center">{e(subtitle)}</small>' if subtitle else "")
        + "</div>"
    )


def donut_svg(title, slices, center_label="", center_val=""):
    """Crisp SVG donut chart + side legend. slices=[(label, pct, color)]."""
    clean = [(lbl, max(0.0, float(val)), col) for lbl, val, col in slices if float(val) > 0]
    total = sum(v for _, v, _ in clean) or 1.0
    r = 44.0
    circ = 2.0 * math.pi * r
    offset = 0.0
    arcs = ['<circle cx="64" cy="64" r="44" fill="none" stroke="#edf2f0" stroke-width="18"/>']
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
        + f'<text x="64" y="61" text-anchor="middle" font-size="10" fill="#4b6261">{e(center_label)}</text>'
        f'<text x="64" y="76" text-anchor="middle" font-size="14" font-weight="700" fill="#152d36">{e(center_val)}</text>'
        '</svg>'
        f'<div class="donut-legend">{"".join(legend)}</div></div></div>'
    )


def hbar_svg(title, rows, *, unit="%", limit=None, limit_label=""):
    """Horizontal SVG impact/comparison chart. rows=[(label, value, color, tag)]."""
    max_abs = max([abs(float(r[1])) for r in rows] + ([abs(float(limit))] if limit is not None else []) + [10.0])
    h = max(90, 26 + len(rows) * 32)
    svg_parts = []
    if limit is not None:
        lx = 165 + 240 * (float(limit) / max_abs)
        svg_parts.append(
            f'<line x1="{lx:.1f}" y1="10" x2="{lx:.1f}" y2="{h - 14}" stroke="#8c4b0e" stroke-width="1.5" stroke-dasharray="4 3"/>'
            f'<text x="{lx:.1f}" y="10" font-size="9.5" fill="#8c4b0e" text-anchor="middle">{e(limit_label)}</text>'
        )
    for idx, (lbl, val, col, tag) in enumerate(rows):
        y = 20 + idx * 32
        w = max(4.0, 240.0 * (abs(float(val)) / max_abs))
        svg_parts.append(
            f'<text x="4" y="{y + 13}" font-size="11.5" font-weight="600" fill="#162a2c">{e(lbl[:18])}</text>'
            f'<rect x="165" y="{y}" width="{w:.1f}" height="17" rx="4" fill="{col}" opacity="0.88"/>'
            f'<text x="{171 + w:.1f}" y="{y + 13}" font-size="11" font-weight="700" fill="#162a2c">'
            f'{float(val):+.1f}{e(unit)} {e(tag)}</text>'
        )
    return (
        '<div class="figure-card">'
        f'<h3>{e(title)}</h3>'
        f'<svg viewBox="0 0 530 {h}" role="img" style="width:100%;height:auto;display:block">{"".join(svg_parts)}</svg>'
        "</div>"
    )


def heatmap_svg(title, row_labels, col_labels, matrix):
    """SVG correlation / contagion matrix heatmap (values -1..+1)."""
    cw, ch = 64, 30
    left = 112
    top = 28
    w = left + cw * len(col_labels) + 10
    h = top + ch * len(row_labels) + 12
    cells = []
    for j, c_lbl in enumerate(col_labels):
        cx = left + j * cw + cw / 2
        cells.append(f'<text x="{cx:.1f}" y="18" text-anchor="middle" font-size="10.5" font-weight="650" fill="#32484b">{e(c_lbl[:8])}</text>')
    for i, r_lbl in enumerate(row_labels):
        y = top + i * ch
        cells.append(f'<text x="4" y="{y + 19}" font-size="11" font-weight="650" fill="#152d36">{e(r_lbl[:14])}</text>')
        for j, _ in enumerate(col_labels):
            v = float(matrix[i][j])
            x = left + j * cw
            if v >= 0.65:
                bg, fg = "#b93829", "#fff"
            elif v >= 0.35:
                bg, fg = "#e68a4d", "#1a1a1a"
            elif v >= 0.10:
                bg, fg = "#f6dfb8", "#3d2a10"
            elif v <= -0.15:
                bg, fg = "#0d7a5f", "#fff"
            else:
                bg, fg = "#e4f2ec", "#14483a"
            cells.append(
                f'<rect x="{x + 2}" y="{y + 2}" width="{cw - 4}" height="{ch - 4}" rx="5" fill="{bg}"/>'
                f'<text x="{x + cw / 2:.1f}" y="{y + 19}" text-anchor="middle" font-size="11" font-weight="700" fill="{fg}">{v:+.2f}</text>'
            )
    return (
        '<div class="figure-card">'
        f'<h3>{e(title)}</h3>'
        f'<svg viewBox="0 0 {w} {h}" role="img" style="width:100%;height:auto;display:block">{"".join(cells)}</svg>'
        '<small>초록(음의 상관 = 방어 분산) ↔ 주황·적색(+0.65↑ = 폭락 동조 위험)</small>'
        "</div>"
    )


def scatter_svg(title, x_label, y_label, points, *, x_max=35.0, y_max=180.0):
    """2D Risk-Reward Scatter SVG. points=[(label, downside_pct, upside_pct, weight_pct, state)]."""
    w, h = 540, 245
    pad_l, pad_r, pad_t, pad_b = 46, 20, 18, 36
    pw, ph = w - pad_l - pad_r, h - pad_t - pad_b

    def sx(v):
        return pad_l + pw * min(1.0, max(0.0, float(v) / max(1.0, x_max)))

    def sy(v):
        return pad_t + ph * (1.0 - min(1.0, max(0.0, float(v) / max(1.0, y_max))))

    # Sweet spot zone: low downside (<=18%) + high upside (>=60%)
    zone_w = sx(min(18.0, x_max)) - pad_l
    zone_h = sy(60.0) - pad_t
    shapes = [
        f'<rect x="{pad_l}" y="{pad_t}" width="{max(0, zone_w):.1f}" height="{max(0, zone_h):.1f}" fill="#dff5ec" opacity="0.65"/>',
        f'<text x="{pad_l + 6}" y="{pad_t + 14}" font-size="10" font-weight="700" fill="#0b5d46">최적 스윗스팟 (하방≤18% · 상승≥60%)</text>',
        f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{pad_t + ph}" stroke="#8da2a6" stroke-width="1"/>',
        f'<line x1="{pad_l}" y1="{pad_t + ph}" x2="{pad_l + pw}" y2="{pad_t + ph}" stroke="#8da2a6" stroke-width="1"/>',
        f'<text x="{pad_l + pw / 2}" y="{h - 8}" text-anchor="middle" font-size="10.5" fill="#4b6261">{e(x_label)}</text>',
        f'<text x="14" y="{pad_t + ph / 2}" text-anchor="middle" font-size="10.5" fill="#4b6261" transform="rotate(-90 14 {pad_t + ph / 2})">{e(y_label)}</text>',
    ]
    for lbl, dn, up, wt, state in points:
        cx, cy = sx(dn), sy(up)
        rad = 6.0 if wt <= 0 else min(15.0, 6.0 + wt * 0.22)
        if state == "pass":
            col, op = "#0b5d46", "0.88"
        elif state == "wait":
            col, op = "#c26a1b", "0.72"
        else:
            col, op = "#8a999d", "0.35"
        shapes.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{rad:.1f}" fill="{col}" opacity="{op}" stroke="#fff" stroke-width="1.2">'
            f'<title>{e(lbl)}: 하방 -{dn:.1f}% / 상승 +{up:.1f}% / 비중 {wt:.1f}%</title></circle>'
        )
        if state in ("pass", "wait"):
            shapes.append(
                f'<text x="{cx + rad + 3:.1f}" y="{cy + 4:.1f}" font-size="10" font-weight="700" fill="#152d36">{e(lbl)}</text>'
            )
    return (
        '<div class="figure-card">'
        f'<h3>{e(title)}</h3>'
        f'<svg viewBox="0 0 {w} {h}" role="img" style="width:100%;height:auto;display:block">{"".join(shapes)}</svg>'
        '<small>초록 원=완전 통과 · 주황=과열/실적 대기 · 회색=버블·칼날 차단 (원 크기=Half-Kelly 비중)</small>'
        "</div>"
    )


def flow_svg(title, steps):
    """Horizontal SVG pipeline diagram. steps=[(num, title, subtitle, color)]."""
    n = max(1, len(steps))
    bw, gap, pad = 138, 20, 8
    w = pad * 2 + n * bw + (n - 1) * gap
    h = 78
    nodes = []
    for idx, (num, st_title, sub, col) in enumerate(steps):
        x = pad + idx * (bw + gap)
        nodes.append(
            f'<rect x="{x}" y="8" width="{bw}" height="62" rx="9" fill="#fff" stroke="{col}" stroke-width="1.8"/>'
            f'<rect x="{x}" y="8" width="{bw}" height="20" rx="9" fill="{col}"/>'
            f'<text x="{x + 8}" y="22" font-size="10.5" font-weight="700" fill="#fff">{e(num)} · {e(st_title[:12])}</text>'
            f'<text x="{x + 8}" y="44" font-size="10" font-weight="650" fill="#152d36">{e(sub[:18])}</text>'
            f'<text x="{x + 8}" y="59" font-size="9.2" fill="#4b6261">{e(sub[18:36])}</text>'
        )
        if idx < n - 1:
            ax1 = x + bw + 2
            ax2 = ax1 + gap - 5
            nodes.append(
                f'<line x1="{ax1}" y1="39" x2="{ax2}" y2="39" stroke="#607b79" stroke-width="2"/>'
                f'<polygon points="{ax2},35 {ax2 + 6},39 {ax2},43" fill="#607b79"/>'
            )
    return (
        '<div class="figure-card">'
        f'<h3>{e(title)}</h3>'
        f'<svg viewBox="0 0 {w} {h}" role="img" style="width:100%;height:auto;display:block">{"".join(nodes)}</svg>'
        "</div>"
    )
