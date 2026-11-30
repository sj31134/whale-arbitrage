"""Authenticated Contrarian Variant-Perception & 12-Month Catalyst 1-Stock Concentrated Workbench."""

from datetime import datetime, timedelta
from html import escape
from urllib.parse import urlencode, urlsplit

from agents import intelligence as intel
from agents.portfolio import normalize, portfolio_accounts
from . import chat_page, contrarian, live_valuation

e = escape


def _fmt_px(val, ccy):
    if val is None or val == "":
        return "—"
    v = float(val)
    return f"{v:,.0f}원" if ccy == "KRW" else f"${v:,.2f}"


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


def _research_prefill(base, *, name, symbol, ccy, entry, floor, target, bull, url, catalyst, kill_switch, months=9):
    fmt = (lambda v: str(round(float(v)))) if ccy == "KRW" else (lambda v: f"{float(v):.2f}")
    due_day = (datetime.now(intel.KST).date() + timedelta(days=min(365, max(90, int(months) * 30)))).isoformat()
    params = dict(
        asset=f"{name} ({symbol})" if symbol not in name else name,
        currency=ccy,
        entry=fmt(entry),
        bear=fmt(floor),
        base=fmt(target),
        bull=fmt(bull),
        price_source=url,
        catalyst=catalyst[:220],
        invalidate=kill_switch[:200],
        due=due_day,
    )
    return e(base + "/research?" + urlencode(params) + "#create")


def _cot_guardrail_section():
    rows = "".join(f'<li><code>{e(r["code"])}</code> · {e(r["bias_name"])}</li>'
                   for r in contrarian.AGENT_COT_POSTMORTEM)
    return f'<details><summary>과거 판정 오류 기록</summary><ul>{rows}</ul></details>'


def _archetype_section():
    cards = []
    for a in contrarian.ARCHETYPES.values():
        srcs = " · ".join(
            f'<a href="{e(u)}" target="_blank" rel="noreferrer noopener">{e(lbl)} ↗</a>'
            for lbl, u in a["sources"]
        )
        cards.append(
            f'<article class="era-card">'
            f'<div class="spread"><span class="badge-info">{e(a["badge"])}</span>'
            f'<span class="badge-pass">집중 {e(a["target_weight_range"])} · 호흡 {e(a["horizon"])}</span></div>'
            f'<h3>{e(a["master"])}</h3>'
            f'<p><small><b>실증 트랙레코드:</b> {e(a["track_record"])}</small></p>'
            f'<div class="era-lesson">'
            f'<b>핵심 철학:</b> {e(a["core_quote"])}<br>'
            f'<b>① 대중의 시선 착시:</b> {e(a["crowd_blindspot"])}<br>'
            f'<b>② 12개월 내 승부 공식:</b> {e(a["edge_formula"])}<br>'
            f'<b>③ 초집중·시간손절 규칙 ({e(a["horizon"])}):</b> {e(a["execution_rule"])} · 최소 손익배수 <b>{a["min_asymmetry"]:.1f}배+</b>'
            f'</div><small>{srcs}</small></article>'
        )

    paper_rows = "".join(
        f'<tr><td><b>{e(p["title"])}</b><br><small>{e(p["authors"])}</small></td>'
        f'<td>{e(p["finding"])}</td>'
        f'<td><a href="{e(p["url"])}" target="_blank" rel="noreferrer noopener">원전 확인 ↗</a></td></tr>'
        for p in contrarian.ACADEMIC_RESEARCH
    )
    return (
        '<section><h2>역사적 전략 사례와 Half-Kelly 연구</h2>'
        '<p>아래 비중·승률과 전략 사례는 과거 연구의 가정입니다. 현재 후보의 권고비중은 검증된 기록이 확보될 때까지 보류합니다.</p>'
        f'<div class="era-grid">{"".join(cards)}</div>'
        '<details open><summary>선행 연구 · 표본과 가정 확인</summary>'
        '<div class="comparison"><table><thead><tr><th>논문 · 실증 원전</th><th>기존 연구 메모</th><th>출처</th></tr></thead>'
        f'<tbody>{paper_rows}</tbody></table></div></details>'
        + _cot_guardrail_section()
        + "</section>"
    )


def _validation_section():
    vm = contrarian.VALIDATION_MATRIX
    comp_rows = "".join(
        f"<tr><td><b>{e(axis)}</b></td><td>{e(maj)}</td><td><b>{e(con)}</b></td></tr>"
        for axis, maj, con in vm["comparison"]
    )
    grad_rows = "".join(
        f"<tr><td><b>{e(nm)}</b></td><td><span class='badge-muted'>{e(mult)}</span></td><td>{e(why)}</td></tr>"
        for nm, mult, why in contrarian.EX_TENBAGGER_GRADUATES
    )
    case_rows = "".join(
        f'<tr><td><b>{e(c["name"])}</b><br><small>{e(c["archetype"])}</small></td>'
        f'<td><span class="{"badge-warn" if "함정" in c["verdict"] else "badge-pass"}">{e(c["verdict"])}</span></td>'
        f'<td>{e(c["trough"])}<br>→ <b>{e(c["peak_or_now"])}</b></td>'
        f'<td><small><b>당시 대중 시선:</b> {e(c["crowd_then"])}<br><b>1년 내 승부 핵심 교훈:</b> {e(c["variant_edge"])}</small></td></tr>'
        for c in vm["cases"]
    )
    return (
        '<details open><summary>2. 전략·검증 · ‘기성 텐베거 뒷북’과 ‘촉매 없는 만년 저평가 시간함정(Time Trap)’ 동시 배제 원칙</summary>'
        f'<p>{e(vm["summary"])}</p>'
        '<div class="comparison"><table><thead><tr><th>비교 축</th><th>기존 다수결·추세 전략 (/discover)</th><th>12개월 촉매 · 미개화 1종목 초집중 전략 (/contrarian)</th></tr></thead>'
        f'<tbody>{comp_rows}</tbody></table></div>'
        '<h3>실시간 레이더에서 영구 제외된 2대 기피군 (기성 텐베거 &amp; 무촉매 만년 저PBR 시간함정)</h3>'
        '<div class="comparison"><table><thead><tr><th>제외 유형 · 종목 예시</th><th>상태</th><th>1년 승부 레이더에서 제외한 이유</th></tr></thead>'
        f'<tbody>{grad_rows}</tbody></table></div>'
        '<h3>역사적 ‘첫 12개월 폭발 구간’ 해부 vs 시간함정 반증</h3>'
        '<div class="comparison"><table><thead><tr><th>사례</th><th>1년 내 결과</th><th>진입 시점 촉매 → 12개월 성과</th><th>신규 종목 발굴에 적용할 기준</th></tr></thead>'
        f'<tbody>{case_rows}</tbody></table></div></details>'
    )


def _price_evidence(row):
    when = row.get("price_as_of")
    if not when:
        return "가격 기준시각 미확인"
    session = {"close": "종가", "intraday": "장중"}.get(row.get("price_session"), "세션 미확인")
    source = row.get("price_source") or ""
    label = f"{e(when)} · {session}"
    if urlsplit(source).scheme == "https":
        return f'{label} · <a href="{e(source)}" target="_blank" rel="noreferrer noopener">가격 원문</a>'
    return label


def _value_panel(row):
    v = row.get("valuation")
    if not v:
        if row.get("forward_review"):
            return "<p>가격 관측 당시에는 검증된 가치평가가 없었습니다.</p>"
        if row.get("market") and contrarian.initial_gate_failure(row):
            return ""
        return f'<p>가치평가 근거 대기 · 가격 관측 당시 목표가·안전마진·권고비중 보류 · {e(row.get("review_status", ""))}</p>'
    ccy = row["currency"]
    prices = " / ".join(_fmt_px(row[k], ccy) for k in ("floor_price", "target_price", "bull_price"))
    if "scenario_prices" in v:
        method = "공개 연구기관의 사업부문별 합산가치(SOTP) 약세·기준·강세 주당가치"
        scenario_url, scenario_time = v["scenario_url"], v["scenario_as_of"]
    else:
        multiples = " / ".join(e(n) for n in v["multiples"])
        method = f'연간 희석 EPS {e(v["eps"][:12])} {e(v["unit"])} × 독립 P/E 가정 {multiples}배'
        scenario_url, scenario_time = v["multiple_url"], v["multiple_as_of"]
        if "reported_eps" in v:
            method += (f' · 공시 {e(v["reported_eps"])} {e(v["reported_unit"])} × ADR당 {e(v["shares_per_adr"])}주'
                       f' ÷ 연평균 환율 {e(v["average_fx"])} {e(v["fx_unit"])} · '
                       f'{chat_page.source_link(v["fx_url"])} · {chat_page.source_link(v["adr_url"])}')
    ratio = row["asymmetry"]
    ratio_text = "하방 손실 확인 필요" if ratio is None else f"{ratio:.2f}배"
    return (
        f'<div class="kpi-mini"><div><small>약세 / 기준 / 강세 가치</small><b>{prices}</b></div>'
        f'<div><small>안전마진</small><b>{row["margin_pct"]:.1f}%</b></div>'
        f'<div><small>기준 상방 / 약세 하방</small><b>{ratio_text}</b></div></div>'
        f'<details><summary>가치 산식과 출처</summary>'
        f'<p>{method}. '
        f'회계연도 말 {e(v["fiscal_end"])} · 공시 기준 {e(v["filing_as_of"])} · {chat_page.source_link(v["filing_url"])}</p>'
        f'<p>평가 근거 기준 {e(scenario_time)} · {chat_page.source_link(scenario_url)} · '
        f'보고서 기준 {e(v["as_of"])} · 유효 기한 {e(v["valid_until"])} · 보고서 <code>{e(v["report"])}</code></p></details>'
        '<p>권고비중 보류 · 독립적으로 확인한 승률과 손익분포가 필요합니다.</p>'
    )


def _candidate_card(rank, item, is_held, base):
    held_badge = ' <span class="badge-warn">내 보유 중</span>' if is_held else ""
    first_filter = contrarian.initial_gate_failure(item)
    if first_filter:
        status = first_filter
    elif item.get("forward_review"):
        status = "마감 후 검토 · " + contrarian.VALUATION_GATE_LABELS[contrarian.valuation_gate(item["forward_review"])]
    elif item.get("trap_shield_ok"):
        status = "가치·위험 관문 통과"
    elif item.get("valuation"):
        status = "가치·위험 관문 미달"
    else:
        status = "가치평가 대기"
    builder = e(base + "/contrarian?" + urlencode({"candidate": candidate_id(item)}) + "#playbook-builder")
    research = ""
    if (item.get("trap_shield_ok") and item["floor_price"] < item["price"] < item["target_price"] < item["bull_price"]):
        href = _research_prefill(base, name=item["name"], symbol=item["symbol"], ccy=item["currency"],
                                 entry=item["price"], floor=item["floor_price"], target=item["target_price"],
                                 bull=item["bull_price"], url=item["price_source"], catalyst=item["catalyst_12m"],
                                 kill_switch=item["kill_switch"], months=item["catalyst_months"])
        research = f' <a class="chip" href="{href}">가설 등록</a>'
    return (
        f'<article class="era-card"><span class="badge-info">#{rank} · {e(item["market"])} · {status}</span>{held_badge}'
        f'<h3>{e(item["name"])} <small>({e(item["symbol"])} · {e(item["archetype_badge"])})</small></h3>'
        f'<p>관측가 <b>{_fmt_px(item["price"], item["currency"])}</b> · {_price_evidence(item)}</p>'
        + _value_panel(item)
        + (f'<details open><summary>종가 이후 공개 근거로 계산한 후속 평가</summary>'
           f'<p>참조 종가 {e(item["forward_review"]["price_as_of"])} · 계산 {e(item["forward_review"]["reviewed_at"])} · '
           f'선발 순위는 가격 관측 당시 자료로 계산합니다.</p>{_value_panel(item["forward_review"])}</details>'
           if item.get("forward_review") else "")
        + f'<p><b>촉매 가설</b> {e(item["catalyst_12m"])}</p>'
        f'<details><summary>재무 · 거버넌스 · 철회 조건</summary>'
        f'<p>Piotroski {item["piotroski_3"]}/3 · {e(item["solvency_label"])} · {e(item["gov_tier"])} {e(item["gov_note"])}</p>'
        f'<p>{e(item["crowd_fear"])} · {e(item["moat_essence"])}</p><p>{e(item["time_stop"])} · {e(item["kill_switch"])}</p>'
        f'{chat_page.source_link(item["source_url"])}</details><a class="chip" href="{builder}">관찰 계획 작성</a>{research}</article>'
    )


def candidate_id(item):
    return item["market"] + ":" + item["symbol"]


def candidate_fields(item):
    pid = (item.get("valuation") or {}).get("report", "")
    return dict(pb_market=item["market"], pb_symbol=item["symbol"], pb_name=item["name"],
                  pb_arch=item["archetype"], pb_solvency=item.get("solvency_tier", ""),
                  pb_gov=item["gov_tier"], pb_fscore=str(item["piotroski_3"]), pb_entry=str(item["price"]),
                  pb_report=pid, pb_horizon=f'{item["catalyst_months"]}개월', pb_catalyst=item["catalyst_12m"],
                  pb_tstop=item["time_stop"], pb_crowd=item["crowd_fear"], pb_insight=item["moat_essence"],
                  pb_kill=item["kill_switch"], pb_url=item["source_url"])


def _builder_section(base, csrf, query, saved, candidates):
    selected_id = query.get("candidate") or (query.get("pb_market", "") + ":" + query.get("pb_symbol", ""))
    items = {candidate_id(r): r for r in candidates}
    item = items.get(selected_id)
    picker = chat_page.selection
    choose = ('<form action="#playbook-builder">'
              + picker("candidate", "관찰 후보", ((k, f'{r["name"]} · {k}') for k, r in items.items()),
                       selected_id, prompt="종목 선택") + '<button>후보 불러오기</button></form>')
    fields = []
    if item:
        q = candidate_fields(item)
        for label, name, key in (
                ("시장", "market", "pb_market"), ("종목", "symbol", "pb_symbol"), ("종목명", "name", "pb_name"),
                ("유형", "archetype", "pb_arch"), ("재무 등급", "solvency", "pb_solvency"),
                ("거버넌스", "gov_tier", "pb_gov"), ("Piotroski", "piotroski_3", "pb_fscore"),
                ("기준가", "entry", "pb_entry"), ("검토 기한", "horizon", "pb_horizon"),
                ("촉매", "catalyst_12m", "pb_catalyst"), ("재검토 조건", "time_stop", "pb_tstop"),
                ("시장 시각", "crowd_view", "pb_crowd"), ("가치 가설", "variant_insight", "pb_insight"),
                ("철회 조건", "kill_switch", "pb_kill"), ("공개 근거", "url", "pb_url")):
            if name == "horizon":
                horizons = sorted({int(r["catalyst_months"]) for r in items.values()})
                fields.append(picker(name, label, ((f"{m}개월", f"{m}개월") for m in horizons), q[key]))
            elif name == "archetype":
                fields.append(picker(name, label, ((k, v["badge"]) for k, v in contrarian.ARCHETYPES.items()), q[key]))
            elif q[key]:
                fields.append(f'<input type="hidden" name="{name}" value="{e(q[key])}">'
                              f'<p><b>{label}</b> · {e(q[key])}</p>')
        fields.append(f'<input type="hidden" name="valuation_report" value="{e(q["pb_report"])}">')
    cards = []
    for row in saved:
        status = "저장 당시 가치·재무 관문 통과" if row.get("passes") else "관찰 계획"
        cards.append(
            f'<article class="investment-report"><h3>{e(row["name"])} ({e(row["market"])}:{e(row["symbol"])})</h3>'
            f'<p>{status} · 계획 기준가 {_fmt_px(row.get("entry"), row["currency"])} · Piotroski {row.get("piotroski_3", "—")}/3</p>'
            + _value_panel(row) + f'<p>{e(row.get("catalyst_12m", ""))} · {e(row.get("kill_switch", ""))}</p></article>'
        )
    return (
        '<section id="playbook-builder"><details open><summary>관찰 계획 작성</summary>'
        + choose
        + (f'<form method="post" action="{e(base)}/desk/manager/contrarian-plan">'
           f'<input type="hidden" name="csrf" value="{e(csrf)}">' + "".join(fields)
           + '<button>관찰 계획 저장</button></form>' if item else '<p>시세와 근거가 확보된 후보를 선택하세요.</p>')
        + '</details>'
        + '<div id="my-playbooks">' + ("".join(cards) or "<p>저장한 계획이 없습니다.</p>") + "</div></section>"
    )


def render(directory, package, base, csrf, query, css):
    doc = contrarian.read(package)
    arch_filter = query.get("archetype", "all")
    if arch_filter not in ("all", *contrarian.ARCHETYPES):
        arch_filter = "all"
    market_filter = query.get("market", "all")
    if market_filter not in ("all", "KR", "US"):
        market_filter = "all"
    include_held = query.get("include_held") == "1"
    done = query.get("done")

    held_codes, held_names = _held_keys(directory, package)

    def is_held(item):
        return (
            item["symbol"].upper() in held_codes
            or normalize(item["name"]).replace(" ", "") in held_names
        )

    previous = list(doc.get("previous_candidates", []))
    all_cands = []
    for row in doc.get("candidates", []):
        if row.get("price_as_of") and row.get("price_source") and row.get("price_session") in {"close", "intraday"}:
            all_cands.append(row)
        else:
            previous.append(row)
    filtered = [
        c for c in all_cands
        if (include_held or not is_held(c))
        and (market_filter == "all" or c["market"] == market_filter)
        and (arch_filter == "all" or c["archetype"] == arch_filter)
    ]

    def link(m_val=market_filter, a_val=arch_filter, inc=include_held):
        params = {}
        if m_val != "all":
            params["market"] = m_val
        if a_val != "all":
            params["archetype"] = a_val
        if inc:
            params["include_held"] = "1"
        q_str = ("?" + urlencode(params)) if params else ""
        return e(base + "/contrarian" + q_str)

    saved_plans = contrarian.playbooks(package)
    pass_count = sum(1 for c in filtered if c.get("trap_shield_ok"))
    fast_6m_count = sum(1 for c in filtered if c.get("trap_shield_ok") and c.get("catalyst_months", 12) <= 6)

    out = [
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>역발상 · 공시 기반 가치평가 · Whale Tracking</title><style>{css}</style></head><body>"
        "<header><div><strong>Whale Tracking</strong><small>로컬 투자 관리</small></div></header>",
        chat_page.navigation(base, "contrarian"), '<main class="desk-main">',
        '<div class="spread"><div><h1>역발상 · 공시 기반 가치평가</h1>'
        '<p>12개월 내 촉매와 공시 기반 시나리오를 검토합니다. 안전마진은 기준가치 대비 관측가 할인율입니다.</p></div>',
        f'<form method="post" action="{e(base)}/desk/manager/contrarian-run">'
        f'<input type="hidden" name="csrf" value="{e(csrf)}">'
        "<button>12개월 촉매 · 미개화 괴리 스캔</button></form></div>",
    ]
    if done == "refreshed" and doc.get("status") == "complete":
        out.append('<p role="status">후보 가격과 가치평가 근거를 갱신했습니다.</p>')
    elif done == "saved":
        out.append('<p role="status">관찰 계획을 저장했습니다.</p>')

    # Section 3: 12-Month Catalyst Uncrowded Radar
    out.append('<section id="contrarian-radar"><h2>3. 실시간 ‘3~12개월 내 촉매 임박’ 미개화 발굴 레이더</h2>')
    out.append('<div class="chips"><small>시장:</small>')
    for m_code, m_lbl in (("all", "한·미 12개월 촉매 전체 (20선)"), ("KR", "한국 1년 승부 씨앗 (10선)"), ("US", "미국 1년 승부 씨앗 (10선)")):
        cls = "chip active" if market_filter == m_code else "chip"
        out.append(f'<a class="{cls}" href="{link(m_val=m_code)}">{m_lbl}</a>')
    inc_cls = "chip active" if include_held else "chip"
    out.append(
        f'<a class="{inc_cls}" href="{link(inc=not include_held)}">'
        f'{"내 보유 종목 숨기기" if include_held else "내 보유 종목도 12개월 촉매 점검"}</a></div>'
    )
    out.append('<div class="chips"><small>6대 1년 승부 아키타입:</small>')
    out.append(f'<a class="{"chip active" if arch_filter == "all" else "chip"}" href="{link(a_val="all")}">전체 유형 (6종)</a>')
    for k, v in contrarian.ARCHETYPES.items():
        cls = "chip active" if arch_filter == k else "chip"
        out.append(f'<a class="{cls}" href="{link(a_val=k)}">{e(v["badge"])}</a>')
    out.append("</div>")

    if doc:
        status = {"complete": "완료", "partial": "일부 확인", "unavailable": "자료 부족"}.get(doc.get("status"), "기준일 재확인 필요")
        out.append(f'<p>최근 점검 {e(doc.get("attempt") or doc.get("updated") or "미확인")} · '
                   f'{status} · 가격과 이력을 확인한 후보 {len(all_cands)}건</p>')
    if previous:
        rows = "".join(f'<li>{e(c["name"])} ({e(c["symbol"])}) · {_price_evidence(c)}</li>' for c in previous
                       if (include_held or not is_held(c)) and (market_filter == "all" or c["market"] == market_filter)
                       and (arch_filter == "all" or c.get("archetype") == arch_filter))
        if rows:
            out.append(f'<details><summary>이번 점검에서 확인하지 못한 이전 후보</summary><ul>{rows}</ul></details>')

    if not all_cands:
        out.append(
            '<div class="rebalance-bar">우측 상단 <b>12개월 촉매 · 미개화 괴리 스캔</b> 버튼을 누르거나 '
            '<code>python3 -m private_accounts contrarian --refresh</code>를 실행하세요.</div>'
        )
    else:
        out.append(
            '<div class="kpi-strip">'
            f'<div class="kpi-box info"><small>최근 스캔 시각</small><strong>{e(doc.get("updated", "")[:16].replace("T", " "))}</strong></div>'
            f'<div class="kpi-box pass"><small>가치·위험 관문 통과</small><strong>{pass_count}종목</strong></div>'
            f'<div class="kpi-box pass"><small>6개월 이내 임박 촉매</small><strong>{fast_6m_count}종목</strong></div>'
            f'<div class="kpi-box warn"><small>저장된 내 1년 승부안</small><strong>{len(saved_plans)}건</strong></div>'
            '</div>'
            + '<div class="era-grid">'
        )
        for idx, item in enumerate(filtered, 1):
            out.append(_candidate_card(idx, item, is_held(item), base))
        if not filtered:
            out.append("<p>선택한 필터에 해당하는 미개화 12개월 촉매 종목이 없습니다.</p>")
        out.append("</div>")
    out.append("</section>")

    out.append(_builder_section(base, csrf, query, saved_plans, all_cands))
    out.append('<details><summary>전략 연구와 과거 사례</summary>' + _archetype_section() + _validation_section() + '</details>')
    out.append("</main></body></html>")
    return "".join(out).encode()
