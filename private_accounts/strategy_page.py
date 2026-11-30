"""Authenticated research controls and locally evaluated instrument comparisons."""

from datetime import datetime, timezone
import hashlib
from html import escape
import sqlite3

from math import sqrt

from agents import intelligence as intel
from . import chat_page, quant, strategy_registry as registry, visuals
from .strategy_catalog import (
    AQR,
    CAPITAL_ALLOCATION_CHARTER,
    CATALOG,
    HISTORICAL_BACKTESTS,
    INTRADAY_POSTMORTEM,
    MISTAKE_NOTEBOOK,
    REGIME_PLAYBOOK,
    SOURCE_LABELS,
    STRATEGY_GUIDES,
    US_SESSION_POSTMORTEM,
    WINTON,
)

MISTAKE_FILE = "mistake_notes.json"


def save_mistake_note(package, fields):
    market = str(fields.get("market", "US")).strip().upper()[:12]
    category = str(fields.get("category", "")).strip()
    mistake = str(fields.get("mistake", "")).strip()
    why_wrong = str(fields.get("why_wrong", "")).strip()
    system_patch = str(fields.get("system_patch", "")).strip()
    if market not in ("KRX", "US", "US·RWA", "CRYPTO", "ALL"):
        raise ValueError("시장 구분을 선택하세요.")
    if not (0 < len(category) <= 60 and 0 < len(mistake) <= 260 and 0 < len(why_wrong) <= 320 and 0 < len(system_patch) <= 260):
        raise ValueError("오류 분류·틀린 예측·원인 분석·보완 규칙을 모두 입력하세요.")
    stamp = datetime.now(intel.KST).isoformat(timespec="seconds")
    nid = "USR-" + hashlib.sha256(f"{market}:{mistake}:{system_patch}".encode()).hexdigest()[:8].upper()
    rec = dict(
        id=nid,
        created=stamp,
        market=market,
        category=category,
        mistake=mistake,
        why_wrong=why_wrong,
        system_patch=system_patch,
    )

    def _upsert(old):
        items = [r for r in old.get("items", []) if r.get("id") != nid]
        items.insert(0, rec)
        return dict(updated=stamp, items=items[:100])

    intel.update_json(package, MISTAKE_FILE, {}, _upsert)
    return rec


def user_mistake_notes(package):
    if package is None:
        return []
    return intel.private_json(package, MISTAKE_FILE, {}).get("items", [])


def pct(n, suffix="%"):
    return f"{100*n:+.2f}{suffix}"


def kst(stamp):
    from agents import intelligence

    return (
        datetime.fromisoformat(stamp)
        .astimezone(intelligence.KST)
        .strftime("%Y-%m-%d %H:%M")
    )


def form(base, csrf, action, fields, label):
    hidden = dict(csrf=csrf, **fields)
    inputs = "".join(
        f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">'
        for k, v in hidden.items()
    )
    return f'<form method="post" action="{escape(base)}/desk/manager/{action}">{inputs}<button>{escape(label)}</button></form>'


def selected_panel(package, key):
    if not key or key[0] not in ("KRX", "AMEX", "NYSE", "NASDAQ"):
        return ""
    head = "<section><h2>선택 종목의 공개 전략 검토</h2>"
    try:
        _, meta, groups = registry.read_panel(package, tuple(key))
        selected = next((r for group in groups.values() for r in group), None)
        if not selected:
            return (
                head + "<p>검증된 공개 주식 표본에 해당 종목이 없습니다.</p></section>"
            )
        market = "KR" if key[0] == "KRX" else "US"
        lines = [
            head,
            f'<p>{escape(meta["days"][market])} 마감 · 최근 63거래일 · 같은 종목 단순 보유 대비</p>',
        ]
        if "bars" in selected and len(selected["bars"]) >= 60:
            closes = [b["close"] for b in selected["bars"]]
            vol = sqrt(registry.realized_variance(closes)) * 100
            sym_w = registry.target("variance-cap", closes) * 100
            down_w = registry.target("downside-cap", closes) * 100
            sma60 = sum(closes[-60:]) / 60
            above = closes[-1] >= sma60
            lines.append(
                '<div class="kpi-strip">'
                f'<div class="kpi-box info"><small>21일 연환산 변동성</small><strong>{vol:.1f}%</strong></div>'
                f'<div class="kpi-box warn"><small>1단계 대칭 변동성캡 권장 비중</small><strong>{sym_w:.0f}%</strong></div>'
                f'<div class="kpi-box pass"><small>2단계 하방 변동성캡 권장 비중</small><strong>{down_w:.0f}%</strong></div>'
                f'<div class="kpi-box {"pass" if above else "warn"}"><small>60일선 추세 위치</small>'
                f'<strong>{"60일선 위" if above else "60일선 아래"}</strong></div></div>'
            )
        lines.append("<ul>")
        with registry.database(package) as db:
            for name in registry.PRICE_IDS:
                reason = registry.hold_reason(selected, name)
                if registry.current_state(db, name) == "일시정지":
                    value = "연구 일시정지"
                elif reason:
                    value = reason
                else:
                    bars = selected["bars"]
                    cost = quant.costs(key[0])
                    trial = registry.simulate(bars, name, cost, 1)
                    hold = registry.simulate(bars, "hold", cost, 1)
                    value = (
                        pct(trial["net"] - hold["net"], "%p")
                        + " · 최대낙폭 "
                        + pct(trial["dd"])
                    )
                lines.append(
                    f'<li>{escape(CATALOG[name]["title"])} · {escape(value)}</li>'
                )
            for name in ("berkshire", "household"):
                if (
                    registry.current_state(db, name) == "연구 중"
                    and key[1] in registry.evidence(db, name, meta["cutoff"])["items"]
                ):
                    lines.append(
                        f'<li>{escape(CATALOG[name]["title"])} · 가격 입력 기준시각까지 확인된 공개 표본과 일치</li>'
                    )
        return "".join(lines) + "</ul></section>"
    except (ValueError, OSError, sqlite3.Error):
        return head + "<p>공개 원천 또는 독립 종가 대조를 기다립니다.</p></section>"


def playbook_section(base, package=None, csrf="", done=None, enter_note=False):
    cards = []
    for idx, item in enumerate(REGIME_PLAYBOOK, 1):
        cards.append(
            f'<article class="playbook-card phase{idx}">'
            f'<span class="{"badge-warn" if idx == 1 else "badge-pass"}">{escape(item["phase"])}</span>'
            f'<h3>{escape(item["action"])}</h3>'
            f'<small>적용 조건 · {escape(item["condition"])}</small>'
            f'<p>{escape(item["detail"])}</p></article>'
        )
    done_banner = (
        '<p role="status" class="badge-pass">새 실전 오답노트 항목을 저장하고 재발 방지 목록에 반영했습니다.</p>'
        if done == "mistake"
        else ""
    )
    return (
        done_banner
        + visuals.flow_svg("시장 국면별(Phase 1 ↔ Phase 2) 자본배분 실행 플로우", [
            ("1단계", "방어·현금 35%+", "60일선 아래 · variance-cap 가동", "#c26a1b"),
            ("2단계", "추세 전환 확인", "20·60MA 돌파 & 외인 3일 순매수", "#2b5b84"),
            ("3단계", "수익 극대화", "downside-cap · 12~18M 코어 보유", "#0b5d46"),
            ("별도슬리브", "1년 비대칭 압축", "Half-Kelly ≤50% · 3M/6M 점검", "#6c3fb5"),
        ])
        + '<div class="guide-banner"><h2>초보자용 전략 가이드 · 언제 현금을 쥐고 언제 집중하나요?</h2>'
        '<div class="chips"><a class="chip" href="#capital-charter">3단 바구니 &amp; 6대 페르소나</a>'
        f'<a class="chip" href="{escape(base)}/tournament">🏆 우승 토너먼트</a>'
        f'<a class="chip" href="{escape(base)}/risks">🚨 폭락 리스크</a>'
        f'<a class="chip" href="{escape(base)}/research">가설 연구장에서 집중 후보 고르기</a>'
        f'<a class="chip" href="{escape(base)}/quant">내 보유 종목 권장 비중 보기</a>'
        '<a class="chip" href="#us-postmortem-review">11/27 미국장 사전 vs 마감 복기</a>'
        '<a class="chip" href="#mistake-notes">실전 투자 오답노트 원장</a>'
        '<a class="chip" href="#postmortem-review">11/27 한국장 복기</a>'
        '<a class="chip" href="#historical-backtests">30년 4대 위기 백테스트 바로가기</a></div>'
        '<details><summary>상세 원리 보기 (초보자 2단계 레짐 설명)</summary>'
        '<p>적은 시드로 자산을 키우려면 <b>검증된 소수 종목 집중</b>이 필요하지만, 현금 버퍼 없이 폭락장을 맞으면 '
        '반토막(-55%~-74%)으로 복리가 깨집니다. 시장 온도에 따라 두 단계로 나누어 운용하세요.</p></details></div>'
        '<section><h2>2단계 시장 레짐 운용 원칙 (실전 복기 반영)</h2><div class="playbook-grid">'
        + "".join(cards)
        + "</div></section>"
        + charter_section(base)
        + us_postmortem_section()
        + mistake_note_section(package, base, csrf, enter_note)
        + postmortem_section()
    )


def charter_section(base):
    ch = CAPITAL_ALLOCATION_CHARTER
    b_cards = "".join(
        f'<article class="era-card"><span class="badge-info">{escape(b["owner"])}</span>'
        f'<h3>{escape(b["name"])}</h3>'
        f'<p><b>권장 한도:</b> {escape(b["target"])}</p>'
        f'<details><summary>상세 운용 원칙</summary><p class="era-lesson">{escape(b["rule"])}</p></details></article>'
        for b in ch["buckets"]
    )
    ips_rows = "".join(
        f"<tr><td><b>{escape(axis)}</b></td><td><b>{escape(lim)}</b></td><td>{escape(why)}</td></tr>"
        for axis, lim, why in ch["ips_guardrails"]
    )
    p_rows = "".join(
        f"<tr><td><b>{escape(p)}</b></td><td>{escape(guide)}</td></tr>"
        for p, guide in ch["persona_modes"]
    )
    return (
        '<section id="capital-charter"><h2>통합 자본배분 3단 바구니 &amp; 기관형 리스크 한도 헌장 (6대 페르소나 VOC 반영)</h2>'
        f'<p>{escape(ch["summary"])} '
        f'<a class="chip" href="{escape(base)}/discover">바구니 2 · 추세 대장주 발굴 →</a> '
        f'<a class="chip" href="{escape(base)}/contrarian">바구니 3 · 역발상 비대칭 설계 →</a></p>'
        f'<div class="era-grid">{b_cards}</div>'
        '<details open><summary>기관·은행·헤지펀드 4대 포트폴리오 하드 가드레일 (IPS · 상관 팩터 · 수탁 한도)</summary>'
        '<div class="strategy-scroll"><table><thead><tr><th>리스크 통제 축</th><th>허용 한도 (Hard Cap)</th><th>실전 운용 및 서킷브레이커 규칙</th></tr></thead>'
        f'<tbody>{ips_rows}</tbody></table></div></details>'
        '<details><summary>6대 투자자·기관 페르소나별 시스템 활용 가이드 요약</summary>'
        '<div class="strategy-scroll"><table><thead><tr><th>투자자 유형</th><th>핵심 점검 메뉴 및 자본배분·실행 규칙</th></tr></thead>'
        f'<tbody>{p_rows}</tbody></table></div></details></section>'
    )


def us_postmortem_section():
    pm = US_SESSION_POSTMORTEM
    ok_rows = "".join(
        f'<tr><td><span class="badge-pass">적중 · 확정</span> <b>{escape(item)}</b></td>'
        f"<td>{escape(obs)}</td><td><b>{escape(rule)}</b></td></tr>"
        for item, obs, rule in pm["validated"]
    )
    fix_rows = "".join(
        f'<tr><td><span class="badge-warn">오답 · 보정</span> <b>{escape(item)}</b></td>'
        f"<td>{escape(obs)}</td><td><b>{escape(rule)}</b></td></tr>"
        for item, obs, rule in pm["corrected"]
    )
    return (
        f'<section id="us-postmortem-review"><h2>미국장 사전 시나리오 vs 마감 추세 복기 ({escape(pm["date"])})</h2>'
        f'<div class="kpi-strip"><div class="kpi-box pass"><small>적중 · 확정</small><strong>{len(pm["validated"])}건</strong></div>'
        f'<div class="kpi-box warn"><small>오답 · 보정</small><strong>{len(pm["corrected"])}건</strong></div></div>'
        f'<details><summary>상세 정오답 검증표 열기 ({escape(pm["benchmark_summary"][:90])}...)</summary>'
        f'<p><small>실측 기준 · {escape(pm["benchmark_summary"])}</small></p>'
        '<div class="strategy-scroll"><table><thead><tr>'
        '<th>개장 전 분석 근거·전략</th><th>실제 미국장 장중·종가 검증 및 정오답 이유(Why)</th><th>시스템·전략 보정 결과</th>'
        f'</tr></thead><tbody>{ok_rows}{fix_rows}</tbody></table></div></details></section>'
    )


def mistake_note_section(package, base, csrf, enter_note=False):
    custom = user_mistake_notes(package)
    all_notes = list(custom) + list(MISTAKE_NOTEBOOK)
    rows = "".join(
        f'<tr><td><code>{escape(n["id"])}</code><br><span class="badge-info">{escape(n["market"])}</span></td>'
        f'<td><b>{escape(n["category"])}</b><br><small>{escape(n.get("created", "2026-11-28")[:10])}</small></td>'
        f"<td>{escape(n['mistake'])}</td>"
        f"<td>{escape(n['why_wrong'])}</td>"
        f'<td><span class="badge-pass">시스템 반영</span> <b>{escape(n["system_patch"])}</b></td></tr>'
        for n in all_notes
    )
    form_html = f'<a class="chip" href="{escape(base)}/strategies?entry=note#mistake-notes">새 오답 기록</a>' if csrf else ""
    if csrf and enter_note:
        form_html = (
            '<details open><summary>새 실전 오답노트 직접 기록·누적하기 (틀린 예측 → 원인 → 재발방지 규칙)</summary>'
            f'<form class="research-form" method="post" action="{escape(base)}/desk/manager/mistake-note">'
            f'<input type="hidden" name="csrf" value="{escape(csrf)}">'
            '<label>대상 시장<select name="market"><option value="US">미국 주식 (US)</option>'
            '<option value="US·RWA">미국·RWA 토큰 (US·RWA)</option><option value="KRX">한국 주식 (KRX)</option>'
            '<option value="CRYPTO">코인 (CRYPTO)</option><option value="ALL">전 자산 공통 (ALL)</option></select></label>'
            + chat_page.selection("category", "오답 유형 분류",
                                  ((c, c) for c in sorted({r["category"] for r in all_notes})), prompt="유형 선택")
            + '<label>① 무엇을 잘못 예측·실행했나 (틀린 가정·행동)<textarea name="mistake" rows="2" required maxlength="260" placeholder="예: 프리마켓 개별토큰 +4%만 보고 본주 강세를 확신함"></textarea></label>'
            '<label>② 왜 틀렸나 (시장 미시구조·금리·수급 근본 원인)<textarea name="why_wrong" rows="2" required maxlength="320" placeholder="예: 휴장 중 선물 헤지 부재로 소액 리테일 매수에 과장됐고 개장 후 금리 반등에 차익실현 출회"></textarea></label>'
            '<label>③ 다음부터 적용할 재발 방지 시스템 규칙<textarea name="system_patch" rows="2" required maxlength="260" placeholder="예: 지수 토큰(SPYx·QQQx)과 개별 토큰 괴리가 1.35배 벌어지면 추격 금지"></textarea></label>'
            '<button>오답노트 영구 기록</button></form></details>'
        )
    return (
        '<section id="mistake-notes"><h2>누적 투자 오답노트 &amp; 재발 방지 규칙 원장 (한국장 + 미국·RWA장 통합)</h2>'
        f'<div class="kpi-strip"><div class="kpi-box warn"><small>시스템 누적 오답 가드</small><strong>{len(all_notes)}건 반영</strong></div>'
        '<div class="kpi-box pass"><small>직접 추가 기록</small><strong>' + str(len(custom)) + '건</strong></div></div>'
        '<details><summary>누적 오답노트 전체 표 열기 (MN · COT · LIT · GOV · BUBBLE)</summary>'
        '<div class="strategy-scroll"><table><thead><tr>'
        '<th>코드 · 시장</th><th>오답 유형</th><th>무엇이 틀렸나 (사전 오류)</th><th>왜 틀렸나 (근본 원인 규명)</th><th>재발 방지 시스템·전략 보정</th>'
        f'</tr></thead><tbody>{rows}</tbody></table></div></details>{form_html}</section>'
    )


def postmortem_section():
    pm = INTRADAY_POSTMORTEM
    ok_rows = "".join(
        f'<tr><td><span class="badge-pass">타당 · 유지</span> <b>{escape(item)}</b></td>'
        f"<td>{escape(obs)}</td><td><b>{escape(rule)}</b></td></tr>"
        for item, obs, rule in pm["validated"]
    )
    fix_rows = "".join(
        f'<tr><td><span class="badge-warn">오류 · 보정</span> <b>{escape(item)}</b></td>'
        f"<td>{escape(obs)}</td><td><b>{escape(rule)}</b></td></tr>"
        for item, obs, rule in pm["corrected"]
    )
    return (
        f'<section id="postmortem-review"><h2>실전 시나리오 대조 복기 &amp; 전략 업데이트 ({escape(pm["date"])} 개장 전 vs 장마감)</h2>'
        f'<div class="kpi-strip"><div class="kpi-box pass"><small>유지 규칙</small><strong>{len(pm["validated"])}건</strong></div>'
        f'<div class="kpi-box warn"><small>수정 규칙</small><strong>{len(pm["corrected"])}건</strong></div></div>'
        f'<details><summary>한국장 11/27 실측 검증표 열기</summary>'
        f'<p><small>실측 기준 · {escape(pm["benchmark_summary"])}</small></p>'
        '<div class="strategy-scroll"><table><thead><tr>'
        '<th>개장 전 시나리오·가정</th><th>장중·마감 실제 시장 데이터 검증</th><th>전략·집행 규칙 업데이트</th>'
        f'</tr></thead><tbody>{ok_rows}{fix_rows}</tbody></table></div></details></section>'
    )


def historical_section():
    cards = []
    for era in HISTORICAL_BACKTESTS["eras"]:
        peak = max(abs(r[1]) for r in era["rows"]) or 1.0
        bars = []
        for name, ret, mdd, note in era["rows"]:
            width = min(100.0, max(3.0, 100.0 * abs(ret) / peak))
            cls = "neg" if ret < 0 else ("best" if "하방변동성" in name or ("대칭 변동성" in name and ret > 20) else "pos")
            bars.append(
                f'<div class="era-line"><span><b>{escape(name)}</b><br><small>{escape(note)}</small></span>'
                f'<div class="meter"><i class="{cls}" style="width:{width:.0f}%"></i></div>'
                f'<span><b>{ret:+.1f}%</b> <small>(낙폭 {mdd:.1f}%)</small></span></div>'
            )
        cards.append(
            f'<article class="era-card"><span class="badge-info">{escape(era["period"])}</span>'
            f'<h3>{escape(era["title"])}</h3><small>{escape(era["shock"])}</small>'
            f'<div class="era-bars">{"".join(bars)}</div>'
            f'<p class="era-lesson"><b>핵심 교훈:</b> {escape(era["lesson"])}</p></article>'
        )
    entries = "".join(
        f"<tr><td><b>{escape(w)}</b></td><td>{escape(s5)}</td><td><b>{escape(s6)}</b></td><td>{escape(note)}</td></tr>"
        for w, s5, s6, note in HISTORICAL_BACKTESTS["crash_entries"]
    )
    crisis_summary = []
    for key_lbl, match_tok, col in (
        ("하방변동성 캡 + 코어", "하방변동성 캡", "#0b5d46"),
        ("대칭 변동성 축소", "대칭 변동성", "#2b5b84"),
        ("-10% 칼손절 집중", "-10% 칼손절", "#c26a1b"),
        ("20일 이동평균 단타", "20일 이동평균", "#8a999d"),
        ("현금0% 3종목 몰빵(MDD)", "인기주 3종목", "#b93829"),
    ):
        vals = [r[2 if "MDD" in key_lbl else 1] for era in HISTORICAL_BACKTESTS["eras"] for r in era["rows"] if match_tok in r[0]]
        avg_v = sum(vals) / len(vals) if vals else 0.0
        crisis_summary.append((key_lbl, round(avg_v, 1), col, "4대 위기 평균"))
    return (
        '<section id="historical-backtests"><h2>4대 매크로 위기 백테스트 비교 (1997~2026)</h2>'
        + visuals.hbar_svg("1997~2026 4대 매크로 위기 구간별 전략 평균 수익률 / 최악 MDD 비교", crisis_summary, unit="%")
        + '<p><small>막대 길이는 누적 수익률, 괄호 안은 <abbr title="고점 대비 최대 하락률">최대낙폭(MDD)</abbr>, 비용 50bp 차감.</small></p>'
        f'<div class="era-grid">{"".join(cards)}</div>'
        '<details><summary>폭락 한복판 진입 시점별 12~24개월 실전 비교 (-10% 칼손절 vs 하방변동성 캡)</summary>'
        '<div class="strategy-scroll"><table><thead><tr><th>진입 시점 · 보유 기간</th>'
        '<th>-10% 가격 칼손절 집중</th><th>하방변동성 캡 + 코어 집중</th><th>초보자 해석</th></tr></thead>'
        f'<tbody>{entries}</tbody></table></div></details>'
        f'<small>{escape(HISTORICAL_BACKTESTS["basis"])}</small></section>'
    )


def render(package, base, csrf, css, query=None):
    now = datetime.now(timezone.utc).isoformat()
    q = query or {}
    html = [
        '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>전략 관리</title><style>',
        css,
        ".strategy-row{display:flex;align-items:center;justify-content:space-between;gap:1em;flex-wrap:wrap}"
        ".strategy-list details{padding:12px 0;border-bottom:1px solid #ccd5d9}.strategy-list summary{cursor:pointer}"
        ".strategy-scroll{overflow:auto}.strategy-scroll table{white-space:nowrap}.strategy-list p{max-width:82ch}</style>"
        "<header><div><strong>Whale Tracking</strong><small>로컬 투자 관리 · 전략·백테스트</small></div></header>"
        "<main>",
        chat_page.navigation(base, "strategies"),
        '<div class="strategy-row"><h1>전략 관리</h1>',
        form(base, csrf, "strategy-run", {}, "공개 일봉으로 재계산"),
        "</div>",
        playbook_section(base, package=package, csrf=csrf, done=q.get("done"), enter_note=q.get("entry") == "note"),
    ]
    with registry.database(package) as db:
        refresh = db.execute(
            "SELECT attempted,status FROM refresh_status WHERE id=1"
        ).fetchone()
        cohort = db.execute(
            "SELECT registered FROM cohort WHERE rule='public-stock-sample-v1'"
        ).fetchone()
        if cohort:
            html.append(
                f"<small>공개 표본 고정 {kst(cohort[0])} KST · 이후 누락 종목도 분모에 유지</small>"
            )
        if refresh:
            html.append(
                f'<p>최근 점검 {kst(refresh["attempted"])} KST · {escape(refresh["status"])}</p>'
            )
        html.append(
            "<section><h2>최근 63거래일 연구 결과</h2><p>시장당 32개 공개 종목 표본. 종목별 비용 차감 수익률과 최대낙폭의 중앙값입니다. 초과수익은 같은 종목을 같은 기간 보유했을 때와 비교했습니다.</p>"
        )
        html.append(
            '<div class="strategy-scroll"><table><thead><tr><th>시장 · 마감</th><th>규칙</th><th>용도</th><th>계산 / 표본</th><th>순수익</th><th>초과수익</th><th>비용 2배 초과</th><th>최대낙폭</th></tr></thead><tbody>'
        )
        history = {k: registry.summary(db, k) for k in registry.PRICE_IDS}
        for market in ("KR", "US"):
            for key, runs in history.items():
                result = next(
                    (
                        r["result"]
                        for r in runs
                        if r["result"]["version"] == CATALOG[key]["version"]
                    ),
                    None,
                )
                if not result:
                    continue
                row = result["markets"][market]
                metrics = row["summary"]
                role_label = STRATEGY_GUIDES.get(key, ("가격 규칙", ""))[0]
                cells = [
                    escape(market + " · " + result["days"][market]),
                    "<b>" + escape(CATALOG[key]["title"]) + "</b>",
                    f'<span class="badge-info">{escape(role_label)}</span>',
                    escape(f'{row["n"]} / {row["sampled"]}'),
                ]
                for k in ("net", "excess", "stress", "dd"):
                    if not metrics:
                        cells.append("보류")
                    else:
                        txt = escape(pct(metrics[k], "%p" if k in ("excess", "stress") else "%"))
                        if k == "excess":
                            cls = "badge-pass" if metrics[k] >= 0 else "badge-warn"
                            txt = f'<span class="{cls}">{txt}</span>'
                        cells.append(txt)
                html.append(
                    "<tr>"
                    + "".join("<td>" + c + "</td>" for c in cells)
                    + "</tr>"
                )
        html.append(
            "</tbody></table></div><small>현지통화 가격 기준 · 배당·현금이자·환전 제외 · 다음 시가 체결 가정 · 시장 간 합산 없음</small></section>"
        )
        html.append(historical_section())
        html.append(
            "<details><summary>운용사가 공표한 펀드 표본 성과</summary>"
            "<p>2026년 10월 30일 미국 달러 총수익률. AQR AQMIX는 연초 이후 +14.52%, 10월 −3.69%, "
            "Winton Class I는 각각 +12.52%, −2.09%였다. 두 운용사의 3개월 미국 국고단기채 비교지수는 "
            "같은 기간 +3.01%, +0.35%였다. 위 주식 실험은 현금과 주식만 사용한다.</p>"
            f'<p><a href="{AQR}" rel="noreferrer">AQR 공표표</a> · <a href="{WINTON}" rel="noreferrer">Winton 공표표</a></p></details>'
        )
        for kind, label in (
            ("price", "가격 규칙"),
            ("event", "인물·기관 공시"),
            ("existing", "기존 분석 엔진"),
        ):
            html.append(f'<section class="strategy-list"><h2>{label}</h2>')
            for key, entry in CATALOG.items():
                if entry["kind"] != kind:
                    continue
                state = registry.current_state(db, key)
                title = entry["title"]
                role_label, easy_desc = STRATEGY_GUIDES.get(key, ("", ""))
                badge = f' <span class="badge-muted">{escape(role_label)}</span>' if role_label else ""
                html.append(
                    f'<details><summary><strong>{escape(title)}</strong> · {escape(entry["version"])} · '
                    + ("연결됨" if kind == "existing" else state)
                    + badge
                    + "</summary>"
                )
                if easy_desc:
                    html.append(f"<p><b>쉬운 설명:</b> {escape(easy_desc)}</p>")
                html.extend(
                    "<p>" + escape(entry[k]) + "</p>"
                    for k in ("rule", "downside", "revisit")
                )
                links = [
                    f'<a href="{escape(u)}" rel="noreferrer noopener" target="_blank">{escape(SOURCE_LABELS[u])}</a>'
                    for u in entry["sources"]
                ]
                if links:
                    html.append("<p>" + " · ".join(links) + "</p>")
                if kind == "price":
                    for run in history[key]:
                        result = run["result"]
                        reasons = [
                            f"{m} {why} {n}개"
                            for m, g in result["markets"].items()
                            for why, n in g["held"].items()
                        ]
                        html.append(
                            f'<p><code>{run["id"][:12]}</code> · v{escape(result["version"])} · 입력 {kst(result["cutoff"])} KST · '
                            + escape(", ".join(reasons) or "전 표본 계산")
                            + "</p>"
                        )
                if kind == "event":
                    ev = registry.evidence(db, key, now)
                    html.append(
                        "<p>확인된 표본 · "
                        + escape(", ".join(ev["items"]) or "자료 대기")
                        + "</p>"
                    )
                    for r in ev["records"][-4:]:
                        html.append(
                            f'<small>기준일 {r["effective"]} · 사용 가능 {kst(r["available"])} KST · '
                            f'<a href="{escape(r["url"])}" target="_blank" rel="noreferrer noopener">공시·발표 원문</a></small><br>'
                        )
                if kind != "existing":
                    new = "일시정지" if state == "연구 중" else "연구 중"
                    html.append(
                        form(
                            base,
                            csrf,
                            "strategy-state",
                            dict(strategy=key, state=new),
                            "연구 일시정지" if state == "연구 중" else "연구 재개",
                        )
                        + "<small>공개 종목 표본 백그라운드 모의실험만 일시정지하며, 내 계좌 방어 기준에는 영향을 주지 않습니다.</small>"
                    )
                elif key == "sma":
                    html.append(
                        f'<p><a href="{escape(base)}/quant">퀀트 연구 열기</a></p>'
                    )
                html.append("</details>")
            html.append("</section>")
    html.append("</main></html>")
    return "".join(html).encode()
