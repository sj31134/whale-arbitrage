"""Authenticated non-portfolio leader discovery dashboard. Local portfolio filtering stays on Mac."""

from html import escape
from urllib.parse import urlencode

from agents.portfolio import normalize, portfolio_accounts
from . import chat_page, discovery, live_valuation, visuals

e = escape

AXIS_META = (
    ("flow", "수급·매집", 25),
    ("tech", "차트·상대강도", 25),
    ("value", "이슈·내재가치", 20),
    ("sns", "X·SNS 심리", 10),
    ("macro", "글로벌 흐름", 10),
    ("geo", "지정학·공급망", 10),
)


def _held_keys(directory, package):
    if directory is None and package is None:
        return set(), set()
    qb = live_valuation.read(package)
    accounts = portfolio_accounts(directory, package, quote_book=qb)
    codes, names = set(), set()
    for acc in accounts:
        for m in acc.get("marks", ()):
            sym = m["symbol"].strip()
            names.add(normalize(sym).replace(" ", ""))
            codes.add(sym.upper())
            if m.get("instrument"):
                codes.add(m["instrument"][1].upper())
    return codes, names


SORT_OPTIONS = (
    ("total", "종합 총점순"),
    ("flow", "수급·매집 1위순"),
    ("tech", "차트 상대강도순"),
    ("upside", "목표가 상승여력순"),
    ("geo", "지정학·공급망순"),
    ("sns", "X·SNS 화제순"),
)

SNS_BADGES = {
    "stealth": ('badge-pass', '조용한 기관 매집 · 루머 과열 없음'),
    "positive": ('badge-info', 'SNS·시장 건전 관심 확산'),
    "overheat": ('badge-warn', 'SNS·단기 추격 과열 주의'),
    "caution": ('badge-warn', 'SNS 악재·변동성 주의'),
}


def _fmt_px(val, ccy):
    if val is None:
        return "—"
    return f"{val:,.0f}원" if ccy == "KRW" else f"${val:,.2f}"


def _prefill_href(base, item):
    ccy = item["currency"]
    cur = item["price"]
    tech = item["tech"]
    bear_px = tech.get("stop_price") or (cur * 0.92)
    base_px = item.get("target_price") or (cur * 1.25)
    if base_px < cur * 1.20:
        base_px = cur * 1.25
    bull_px = base_px * 1.18
    fmt = (lambda v: str(round(v))) if ccy == "KRW" else (lambda v: f"{v:.2f}")
    src_url = (item.get("sources") or [{}])[0].get("url") or (
        f"https://m.stock.naver.com/domestic/stock/{item['symbol']}/total"
        if item["market"] == "KR"
        else f"https://stockanalysis.com/stocks/{item['symbol'].lower()}/"
    )
    params = dict(
        asset=f"{item['name']} ({item['symbol']})",
        currency=ccy,
        entry=fmt(cur),
        bear=fmt(bear_px),
        base=fmt(base_px),
        bull=fmt(bull_px),
        price_source=src_url,
        catalyst=f"[{item['theme']}] {item['flow_note']} · {item['value_note']}"[:220],
        invalidate=item["invalidate"][:200],
    )
    return e(base + "/research?" + urlencode(params) + "#create")


def _grade_badge(item):
    total = item["total"]
    rsi = item["tech"]["rsi"]
    if rsi > 78:
        return '<span class="badge-warn">단기 과열 · 눌림목 대기</span>'
    if total >= 76:
        return '<span class="badge-pass">S급 주도 대장주 · 최우선 후보</span>'
    if total >= 66:
        return '<span class="badge-info">A급 수급·해자 우위 후보</span>'
    return '<span class="badge-muted">관찰 · 추세 확인 대기</span>'


def _axis_bars(scores):
    rows = []
    for key, label, cap in AXIS_META:
        val = scores.get(key, 0)
        pct = min(100.0, max(4.0, 100.0 * val / cap))
        cls = "best" if pct >= 75 else ("pos" if pct >= 50 else "neg")
        rows.append(
            f'<div class="era-line"><span><b>{e(label)}</b></span>'
            f'<div class="meter"><i class="{cls}" style="width:{pct:.0f}%"></i></div>'
            f'<span><b>{val:g}</b> / {cap}</span></div>'
        )
    return '<div class="era-bars">' + "".join(rows) + "</div>"


def _candidate_card(rank, item, is_held, base):
    ccy = item["currency"]
    tech = item["tech"]
    streak_badge = (
        '<span class="badge-pass">NEW 신규 포착</span>'
        if item.get("is_new")
        else f'<span class="badge-muted">{item.get("streak", 1)}일 연속 추적</span>'
    )
    sns_cls_lbl = SNS_BADGES.get(item.get("sns_state", ""))
    sns_badge = f' <span class="{sns_cls_lbl[0]}">{sns_cls_lbl[1]}</span>' if sns_cls_lbl else ""
    delta = item.get("score_delta")
    delta_txt = f" ({delta:+.1f}점)" if delta is not None else ""
    held_tag = ' <span class="badge-warn">내 보유 중</span>' if is_held else ""
    chg = item.get("change_pct")
    chg_html = ""
    if chg is not None:
        c_dir = "gain" if chg > 0 else ("loss" if chg < 0 else "flat")
        chg_html = f' <span class="amount-{c_dir}">({chg:+.2f}%)</span>'
    srcs = " · ".join(
        f'<a href="{e(s["url"])}" target="_blank" rel="noreferrer noopener">{e(s["label"])} ↗</a>'
        for s in item.get("sources", ())
    )
    target_txt = (
        f" · 목표가 {_fmt_px(item['target_price'], ccy)} ({item['upside_pct']:+.1f}%)"
        if item.get("target_price") and item.get("upside_pct") is not None
        else ""
    )
    cur = float(item["price"] or 0)
    session = "장중" if item.get("price_session") == "intraday" else "종가"
    price_detail = f'{session} {e(item["price_as_of"])} · <a href="{e(item["price_source"])}" target="_blank" rel="noreferrer noopener">시세 원문</a>'
    if item.get("inputs_partial"):
        price_detail += " · 분석 자료 일부 미확인"
    e1 = tech.get("entry_1")
    e2 = tech.get("entry_2")
    sp = tech.get("stop_price")
    rsi = tech.get("rsi", 50.0)
    stop_gap_pct = max(3.0, (1.0 - sp / cur) * 100.0) if (sp and cur > 0 and sp < cur) else 8.0
    one_r_pct = min(20.0, round(1.2 / ((stop_gap_pct + 0.8) / 100.0), 1))
    plan_line = ""
    if e1 and sp:
        chase_warn = (
            ' · <span class="badge-warn">단기 과열(RSI≥75) · 종가 추격 금지, 2차 눌림선 대기</span>'
            if rsi >= 75
            else ""
        )
        plan_line = (
            f'<p><small>실전 가격·리스크 사이징 · <b>1R(계좌 손실 1.2% 한도) 1차 권장 비중 {one_r_pct:.1f}%</b> · '
            f'<b>1차 분할진입 {_fmt_px(e1, ccy)}</b>'
            + (f' · <b>2차 눌림/돌파 {_fmt_px(e2, ccy)}</b>' if e2 else '')
            + f' · <b>방어·점검선(-{stop_gap_pct:.1f}%) {_fmt_px(sp, ccy)}</b>{chase_warn}</small></p>'
        )
    return (
        f'<article class="era-card">'
        f'<div class="spread"><div><span class="badge-info">#{rank} · {e(item["market"])} · {e(item["theme"])}</span> '
        f'{_grade_badge(item)} {streak_badge}{sns_badge}{held_tag}</div>'
        f'<strong>{item["total"]:.1f}점{e(delta_txt)}</strong></div>'
        f'<h3>{e(item["name"])} <small>({e(item["symbol"])})</small></h3>'
        f'<div class="kpi-mini">'
        f'<div><small>관측가{chg_html}</small><b>{_fmt_px(item["price"], ccy)}</b><small>{price_detail}</small></div>'
        f'<div><small>1차 분할 / 방어(-{stop_gap_pct:.0f}%)</small><b>{_fmt_px(e1 or cur, ccy)} / {_fmt_px(sp or cur * 0.92, ccy)}</b></div>'
        f'<div><small>1R 비중 (하방변동성 권장 비중 상한 {tech["down_cap"]}%)</small><b>{one_r_pct:.1f}%</b></div>'
        f'</div>'
        + _axis_bars(item["scores"])
        + f'<p style="margin:.35rem 0;font-size:.83rem;color:#334155"><b>타이밍:</b> {e(tech["status"])} → <b>{e(tech["entry_hint"])}</b></p>'
        '<details><summary>수급 · 가치 · SNS · 지정학 · 손절 상세</summary>'
        '<div class="era-lesson">'
        f'<b>① 수급·가치:</b> {e(item["flow_note"])} / {e(item["value_note"])}{e(target_txt)}<br>'
        f'<b>② SNS·글로벌·지정학:</b> {e(item["sns_note"])} · {e(item["macro_note"])} · {e(item["geo_note"])}<br>'
        f'<b>③ 가설 철회:</b> {e(item["invalidate"])}'
        f'{plan_line}'
        '</div></details>'
        f'<div class="spread"><small>{srcs}</small>'
        f'<a class="chip" href="{_prefill_href(base, item)}">이 종목으로 가설 자동 채우기 →</a></div></article>'
    )


def _sns_form(base, csrf, notes, candidates, entering=False):
    symbols = {(market, symbol): data[0] for market, universe in (("KR", discovery.KR_UNIVERSE), ("US", discovery.US_UNIVERSE))
               for symbol, data in universe.items()}
    symbols.update({(r["market"], r["symbol"]): r["name"] for r in candidates})
    picker = chat_page.selection("instrument", "관측 종목", ((f"{market}:{symbol}", f"{name} · {market}:{symbol}")
                                 for (market, symbol), name in sorted(symbols.items())), prompt="종목 선택")
    opts = "".join(f"<option>{e(t)}</option>" for t in discovery.SNS_TONES)
    recent = "".join(
        f'<div class="row"><span class="badge-muted">{e(n["market"])}:{e(n["symbol"])}</span> '
        f'<b>{e(n["tone"])}</b> · {e(n["summary"])} '
        f'<small>{e(n["recorded"][:16].replace("T", " "))} · {chat_page.source_link(n["url"])}</small></div>'
        for n in notes[:8]
    )
    if not entering:
        return ('<details id="sns-radar"><summary>SNS 관측 근거</summary>' + recent
                + f'<a class="chip" href="{e(base)}/discover?entry=sns#sns-radar">새 원문 등록</a></details>')
    return (
        '<details open id="sns-radar"><summary>X(트위터)·SNS 이슈 및 감성 직접 검증·등록 (루머·과열 필터)</summary>'
        "<p>X나 커뮤니티에서 급속도로 퍼지는 종목 이슈·호재·루머가 있다면 원문 링크와 분위기를 기록하세요. "
        "다음 대장주 분석 때 공식 공시·수급과 교차해 가점 또는 과열 경고를 즉시 반영합니다.</p>"
        f'<form class="research-form" method="post" action="{e(base)}/desk/manager/discover-sns">'
        f'<input type="hidden" name="csrf" value="{e(csrf)}">'
        + picker +
        f'<label>SNS 감성 판정<select name="tone">{opts}</select></label>'
        '<label>핵심 주장·분위기 요약<input name="summary" required maxlength="240" placeholder="예: 유럽 대규모 추가 수주설 확산"></label>'
        '<label>X·게시물 원문 URL<input name="url" type="url" required placeholder="https://x.com/..."></label>'
        "<button>SNS 관측 저장 및 반영</button></form>"
        + (recent or "<small>아직 수동 등록한 X·SNS 검증 메모가 없습니다.</small>")
        + "</details>"
    )


def render(directory, package, base, csrf, query, css):
    doc = discovery.read(package)
    market_filter = query.get("market", "all")
    if market_filter not in ("all", "KR", "US"):
        market_filter = "all"
    theme_filter = query.get("theme", "")
    include_held = query.get("include_held") == "1"
    sort_by = query.get("sort", "total")
    if sort_by not in {k for k, _ in SORT_OPTIONS}:
        sort_by = "total"
    show_all = query.get("show") == "all"
    done = query.get("done")

    held_codes, held_names = _held_keys(directory, package)

    def is_held(item):
        return (
            item["symbol"].upper() in held_codes
            or normalize(item["name"]).replace(" ", "") in held_names
        )

    all_cands = [r for r in doc.get("candidates", []) if r.get("price_as_of") and r.get("price_source")]
    prior_rows = doc.get("previous_candidates", []) + [r for r in doc.get("candidates", []) if not r.get("price_as_of")]
    excluded_held = sum(1 for c in all_cands if is_held(c))
    themes = sorted({c["theme"] for c in all_cands})

    filtered = []
    for c in all_cands:
        if not include_held and is_held(c):
            continue
        if market_filter != "all" and c["market"] != market_filter:
            continue
        if theme_filter and c["theme"] != theme_filter:
            continue
        filtered.append(c)

    sort_fn = {
        "total": lambda c: (-c["total"], -c["scores"]["flow"], c["symbol"]),
        "flow": lambda c: (-c["scores"]["flow"], -c["total"], c["symbol"]),
        "tech": lambda c: (-c["scores"]["tech"], -c["tech"].get("rs20", 0), c["symbol"]),
        "upside": lambda c: (-(c["upside_pct"] if c.get("upside_pct") is not None else -999.0), -c["total"], c["symbol"]),
        "geo": lambda c: (-c["scores"]["geo"], -c["total"], c["symbol"]),
        "sns": lambda c: (-c["scores"]["sns"], -c["total"], c["symbol"]),
    }[sort_by]
    filtered.sort(key=sort_fn)

    def link(m_val, t_val="", inc=include_held, srt=sort_by, shw=show_all):
        params = {}
        if m_val != "all":
            params["market"] = m_val
        if t_val:
            params["theme"] = t_val
        if inc:
            params["include_held"] = "1"
        if srt != "total":
            params["sort"] = srt
        if shw:
            params["show"] = "all"
        q_str = ("?" + urlencode(params)) if params else ""
        return e(base + "/discover" + q_str)

    ctx = doc.get("context", {})
    fx = f'{ctx["fx_rate"]:,.1f}원' if ctx.get("fx_rate") is not None else "미확인"
    kr_ret = f'{ctx["kr_bench_ret20"]:+.1f}%' if ctx.get("kr_bench_ret20") is not None else "미확인"
    us_ret = f'{ctx["us_bench_ret20"]:+.1f}%' if ctx.get("us_bench_ret20") is not None else "미확인"
    sns_top_txt = (
        ", ".join(f"{r['symbol']}({r['mentions']}건)" for r in ctx.get("sns_top", [])[:5])
        or "수집 대기"
    )

    out = [
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>신규 대장주 발굴 · Whale Tracking</title><style>{css}</style></head><body>"
        "<header><div><strong>Whale Tracking</strong><small>로컬 투자 관리 · 신규 대장주 발굴</small></div></header>",
        chat_page.navigation(base, "discover"),
        '<main class="desk-main">',
        '<div class="spread"><div><h1>포트폴리오 외 신규 대장주 발굴</h1>'
        "<p>내 계좌에 없는 외부 종목 가운데 <b>수급 · 기술적 상대강도 · 이슈/가치 · X/SNS 심리 · 글로벌 흐름 · 지정학</b> "
        "6대 변수가 동시에 모이는 시장 주도주를 매일 추적합니다.</p></div>"
        f'<form method="post" action="{e(base)}/desk/manager/discover-run">'
        f'<input type="hidden" name="csrf" value="{e(csrf)}">'
        "<button>오늘의 대장주 새로 분석하기</button></form></div>",
    ]
    if doc:
        state = {"complete": "현재 후보 시세 확인", "partial": "일부 후보·분석 자료 미확인",
                 "unavailable": "이번 수집에서 기준일 시세 미확인"}.get(doc.get("status"), "기존 결과의 시세 기준일 미확인")
        out.append(f'<p role="status">{e(state)} · 최근 시도 {e(doc.get("attempt") or doc.get("updated") or "미확인")}</p>')
        checked = list((doc.get("public_source_times") or {}).values())
        if checked:
            out.append(f'<p>순위·수급·SNS 공개 자료 관측 {e(min(checked))} ~ {e(max(checked))}</p>')
    if done == "sns":
        out.append('<p role="status" class="badge-pass">X·SNS 관측을 저장하고 대장주 감성 점수에 반영했습니다.</p>')

    out.append(
        '<div class="rebalance-bar"><b>자금 바구니 안내 (어느 돈으로 사나요?):</b> '
        '전체 자산을 ① <b>현금·단기금리(RP·SGOV) 버퍼 35%+</b>, ② <b>이 메뉴(<code>/discover</code>)의 추세 대장주 코어 45~50%</b>(종목당 1R 권장 비중 13~20% 이내), '
        f'③ <a href="{e(base)}/contrarian"><b>역발상·1종목 비대칭(<code>/contrarian</code>)</b></a> <b>소액 스나이퍼 슬리브(총자산 최대 10~15% 상한)</b>로 나누어 운용하세요.</div>'
        '<div class="guide-banner"><h2>오늘의 6대 변수 레이더 요약</h2>'
        '<div class="step-flow">'
        f'<div class="step-box"><b><span class="step-num">1</span>글로벌·환율 흐름</b>'
        f'<small>원·달러 {fx} · 한국지수 20일 {kr_ret} / 미국지수 20일 {us_ret}</small></div>'
        f'<div class="step-box"><b><span class="step-num">2</span>지정학·정책 핵심</b>'
        f'<small>유엔 안보: {e(ctx.get("un_headline", "점검 대기")[:70])}<br>연준: {e(ctx.get("fed_headline", "점검 대기")[:60])}</small></div>'
        f'<div class="step-box"><b><span class="step-num">3</span>X · 글로벌 SNS 심리</b>'
        f'<small>X 공식 API: {e(ctx.get("x_status", "토큰 미설정"))}<br>커뮤니티 최다 언급: {e(sns_top_txt)}</small></div>'
        f'<div class="step-box"><b><span class="step-num">4</span>내 보유 종목 분리</b>'
        f'<small>전체 후보 {len(all_cands)}종목 중 <b>내 보유 {excluded_held}종목 자동 제외</b> · 순수 신규 후보만 집중 탐색</small></div>'
        "</div></div>"
    )

    # Filter chips
    out.append('<div class="chips">')
    for m_code, m_label in (("all", "전체 (한·미 통합)"), ("KR", "한국 대장주 (KRX)"), ("US", "미국 글로벌 대장주 (US)")):
        cls = "chip active" if market_filter == m_code and not theme_filter else "chip"
        out.append(f'<a class="{cls}" href="{link(m_code, "")}">{m_label}</a>')
    toggle_cls = "chip active" if include_held else "chip"
    out.append(
        f'<a class="{toggle_cls}" href="{link(market_filter, theme_filter, not include_held)}">'
        f'{"내 보유 종목 숨기기" if include_held else f"내 보유 종목({excluded_held}개) 함께 비교"}</a>'
    )
    out.append(f'<a class="chip" href="{e(base)}/research?open=create#create">가설 연구장에 새 후보 등록하기 →</a></div>')

    # Sort chips + Show-All toggle
    out.append('<div class="chips"><small>정렬 기준:</small>')
    for s_key, s_label in SORT_OPTIONS:
        cls = "chip active" if sort_by == s_key else "chip"
        out.append(f'<a class="{cls}" href="{link(market_filter, theme_filter, include_held, s_key, show_all)}">{s_label}</a>')
    if len(filtered) > 16:
        all_cls = "chip active" if show_all else "chip"
        all_lbl = "상위 16종목 요약 보기" if show_all else f"전체 {len(filtered)}종목 모두 보기"
        out.append(f'<a class="{all_cls}" href="{link(market_filter, theme_filter, include_held, sort_by, not show_all)}">{all_lbl}</a>')
    out.append("</div>")

    if themes:
        out.append('<div class="chips"><small>테마 필터:</small>')
        for th in themes:
            cls = "chip active" if theme_filter == th else "chip"
            out.append(f'<a class="{cls}" href="{link(market_filter, "" if theme_filter == th else th)}">{e(th)}</a>')
        out.append("</div>")

    if not all_cands:
        out.append(
            '<section class="card"><h2>기준일 시세 확인 대기</h2>'
            "<p>우측 상단 <b>오늘의 대장주 새로 분석하기</b> 버튼을 누르거나 터미널에서 "
            "<code>python3 -m private_accounts discover --refresh</code>를 실행하면 6대 변수 대장주 순위가 생성됩니다.</p></section>"
        )
    else:
        s_count = sum(1 for c in filtered if c["total"] >= 76 and c["tech"]["rsi"] <= 78)
        new_count = sum(1 for c in filtered if c.get("is_new"))
        visible = filtered if show_all else filtered[:16]
        sort_title = dict(SORT_OPTIONS).get(sort_by, "종합 총점순")
        top_bars = [
            (f'[{c["market"]}] {c["name"]}', c["total"], "#0b5d46" if c["total"] >= 76 else "#2b5b84", c.get("theme", "")[:8])
            for c in filtered[:6]
        ]
        out.append(
            '<div class="kpi-strip">'
            f'<div class="kpi-box info"><small>최근 분석 기준시각</small><strong>{e(doc.get("updated", "")[:16].replace("T", " "))}</strong></div>'
            f'<div class="kpi-box pass"><small>S급 주도 대장주 (≥76점)</small><strong>{s_count}종목</strong></div>'
            f'<div class="kpi-box info"><small>표시 / 조건 일치 후보</small><strong>{len(visible)} / {len(filtered)}종목</strong></div>'
            f'<div class="kpi-box warn"><small>오늘 새로 진입(NEW)</small><strong>{new_count}종목</strong></div>'
            "</div>"
            + visuals.hbar_svg("상위 6대 대장주 6축 종합 점수 비교 (S급 기준 76점)", top_bars, unit="점", limit=76.0, limit_label="S급 76점")
        )
        out.append(f'<section><h2>포트폴리오 외 대장주 순위 ({e(sort_title)})</h2><div class="era-grid">')
        for idx, item in enumerate(visible, 1):
            out.append(_candidate_card(idx, item, is_held(item), base))
        if not filtered:
            out.append("<p>선택한 시장·테마 조건에 해당하는 포트폴리오 외 종목이 없습니다.</p>")
        out.append("</div></section>")

    prior_rows = [r for r in prior_rows if (include_held or not is_held(r))
                  and (market_filter == "all" or r["market"] == market_filter)
                  and (not theme_filter or r["theme"] == theme_filter)]
    if prior_rows:
        links = "".join(f'<li>{e(r["name"])} · {e(r.get("price_as_of") or "원천 시각 미확인")}</li>' for r in prior_rows)
        out.append(f'<details><summary>이전 수집 결과 {len(prior_rows)}건</summary><ul>{links}</ul></details>')
    out.append(_sns_form(base, csrf, discovery.sns_notes(package), all_cands, query.get("entry") == "sns"))

    # Daily tracking history summary
    hist = doc.get("history", {})
    if hist:
        out.append(
            '<details><summary>일자별 대장주 추적 이력 (최근 기록)</summary>'
            '<div class="comparison"><table><thead><tr><th>날짜</th><th>상위 포착 종목 (총점 · 연속일)</th></tr></thead><tbody>'
        )
        for d in sorted(hist, reverse=True)[:10]:
            day_map = hist[d]
            top_items = sorted(day_map.items(), key=lambda kv: -kv[1]["total"])[:5]
            summary = " · ".join(
                f'{v["name"]}({k.split(":")[1]}, {v["total"]:.1f}점, {v["streak"]}일차)'
                for k, v in top_items
            )
            out.append(f"<tr><td><b>{e(d)}</b></td><td>{e(summary)}</td></tr>")
        out.append("</tbody></table></div></details>")

    out.append("</main></body></html>")
    return "".join(out).encode()
