"""Render the daily public market brief and the local-only matching ledger."""
import hashlib
from datetime import datetime, timedelta
from html import escape
from urllib.parse import urlsplit

from agents import intelligence as intel
from . import market_review

VIEWS = {"all":"전체", "KR":"국내", "US":"미국", "XT":"토큰화 주식"}
MARKET = {"KR":"국내", "US":"미국", "XT":"토큰화 주식"}


def e(value):
    return escape(str(value), quote=True)


def when(stamp):
    return datetime.fromisoformat(stamp).astimezone(intel.KST).strftime("%m.%d %H:%M KST") if stamp else "기록 없음"


def decision_status(package, *, now=None, board=None, limits=None, base=None):
    from . import discovery, market_analysis, tournament_page
    local = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    state = intel.private_json(package, market_analysis.FILE, {})
    days = {market: discovery.price_window(market, local)[0] for market in ("KR", "US")}
    finished = state.get("finished")
    title = '<section id="batch-decision" data-watch><h2>현재 트랙 선발과 계좌 점검</h2>'
    current_batch = (finished and state.get("days") == days
                     and datetime.fromisoformat(finished).astimezone(intel.KST).date() == local.date())
    if (board is not None and board.get("days") != days) or (board is None and not current_batch):
        return title + f'<p>최근 실행 {e(when(finished))} · 현재 거래일 기준 재계산 대기</p></section>'
    stages = state.get("stages", {}) if current_batch else {}
    bracket = stages.get("tournament", {})
    tracks = bracket.get("tracks", {})
    labels = {"complete": "후보 선발", "partial": "일부 근거 대기", "unavailable": "자료 대기",
              "no_qualifier": "검증 완료 · 적격 후보 없음"}
    selection = " · ".join(f'{label} {labels.get(tracks.get(key), "결과 대기")}'
                           for key, label in (("core", "코어"), ("contrarian", "역발상")))
    if board is not None:
        rows = board["stocks"]["tracks"]
        tracks = {key: row["status"] for key, row in rows.items()}
        parts = []
        for key, label in (("core", "코어"), ("contrarian", "역발상")):
            track = rows[key]
            leader = track.get("leader")
            reviews = board.get("contrarian_review", {}) if key == "contrarian" else {}
            if leader:
                update = tournament_page.leader_review(board, key, leader)
                parts.append(f'{label} 마감 당시 1위 · {leader["symbol"]} · {update["review_status"]}'
                             if update else f'{label} 후보 선발 · {leader["symbol"]}')
            elif reviews.get("reviewed"):
                parts.append(f'{label} 마감 후 재검토 {reviews["reviewed"]}건 · '
                             + tournament_page.review_breakdown(reviews))
            else:
                parts.append(f'{label} · {track.get("reason") or labels.get(track["status"], "결과 대기")}')
        selection = " / ".join(parts)
    elif bracket.get("post_close_valuations"):
        selection += (f' · 마감 당시 가치평가 대기 {bracket["close_missing_valuation"]}건'
                      f' · 마감 후 확인한 가치평가 {bracket["post_close_valuations"]}건')
    risk = limits if limits is not None else stages.get("risk", {})
    coverage = risk.get("cash_coverage", {})
    missing = coverage.get("missing", 0)
    cash, cap = risk.get("cash_floor", "미확인"), risk.get("ai_cap", "미확인")
    if missing and coverage.get("expected"):
        expected = coverage["expected"]
        action = (f"예수금 기재 {expected - missing}/{expected}건 · 계좌·통화별 예수금 {missing}건을 입력하면 "
                  "현금 하한을 다시 계산합니다.")
    elif coverage.get("stale"):
        action = f'예수금 {coverage["stale"]}건의 기준시각이 지났습니다. 현재 잔액과 확인 시각을 갱신하세요.'
    elif risk.get("mode") == "기존 보유수량 기준 추정":
        action = "예수금은 갱신됐습니다. 보유 수량의 기준시각이 오래돼 신규·추가매수 금액 산정을 보류합니다."
    elif cash == "미달":
        action = "현금이 운용 하한보다 적습니다. 신규 편입 전에 현금 확보 필요액을 확인하세요."
    elif cash != "충족":
        action = "현금 하한을 확인할 수 없어 신규·추가매수에 쓸 금액 산정을 보류합니다."
    elif cap == "초과":
        action = "AI·반도체 노출이 한도를 넘었습니다. 같은 위험을 늘리는 편입은 재검토하세요."
    elif cap != "충족":
        action = "AI·반도체 노출 한도를 확인할 수 없어 해당 분야 추가 편입의 적정 비중을 보류합니다."
    elif "complete" in tracks.values():
        action = "선발 후보의 현재 호가와 기존 보유 중복을 확인한 후 편입 여부를 검토하세요."
    else:
        action = "두 트랙에서 신규 편입 후보를 확정하지 못했습니다."
    cash_link = (f' <a href="{e(base)}/risks#cash-statement">예수금 입력</a>'
                 if base and (missing or coverage.get("stale")) else "")
    checked = board.get("updated") if board is not None else finished
    return (title + f'<p><b>{e(action)}</b>{cash_link}</p><p>{e(selection)}</p>'
            f'<small>선발 점검 {e(when(checked))} · 마지막 배치 종료 {e(when(finished))} · '
            f'한국 종가 {e(days["KR"])} · 미국 종가 {e(days["US"])}</small></section>')


OK_STATES = {"수집 완료", "확인", "완료 일봉", "수신", "완료일 저장본", "기준일 저장본 재사용",
             "최근 성공 시세 재사용", "최근 성공 원천 재사용", "공개 ETN 대상 없음", "단계 미완료"}


def failure_reasons(receipt):
    """배치 기록에서 받지 못한 원천을 이유별로 묶는다. 공개 원천 이름과 상태만 쓴다."""
    groups = {"키·연락처 필요": [], "연결 실패": [], "로컬 자료 갱신 필요": [], "그 밖의 미수신": []}
    def add(name, state):
        if not isinstance(state, str) or state in OK_STATES:
            return
        if any(word in state for word in ("키 필요", "토큰 필요", "SEC_USER_AGENT")):
            groups["키·연락처 필요"].append(name.rsplit("/", 1)[-1])
        elif any(word in state for word in ("연결 실패", "DNS", "시간 초과", "HTTP 5", "수신 실패", "전송 중단")):
            groups["연결 실패"].append(name.rsplit("/", 1)[-1])
        elif "관측 기준일 경과" in state:
            groups["로컬 자료 갱신 필요"].append(name.rsplit("/", 1)[-1])
        else:
            groups["그 밖의 미수신"].append(name.rsplit("/", 1)[-1])
    for section in ("quotes", "screens", "macro_fetch", "analysts", "variables"):
        for name, state in (receipt.get(section) or {}).items():
            add(name, state)
    for name, state in (receipt.get("rates") or {}).items():
        add({"treasury": "미 재무부 금리", "fred": "FRED 금리", "vix": "Cboe VIX"}.get(name, name), state)
    add("DART 공시", receipt.get("filings"))
    add("토큰화 주식 호가", receipt.get("token_spread"))
    add("KRX ETN", ((receipt.get("history") or {}).get("etn") or {}).get("status"))
    return {key: names for key, names in groups.items() if names}


def batch_status(package, *, now=None, base=None, csrf=None):
    """Show the last scheduled slot separately from the most recent completed batch."""
    from .market_schedule import MANUAL, SLOTS
    local = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    labels = {"discovery": "후보 발굴", "contrarian": "역발상", "tournament": "트랙 선발",
              "risk": "하방 위험", "daily_review": "일일 검토", "strategies": "전략 검증",
              "hold_replay": "보유 복기", "crosscheck": "시장·계좌 대조", "event_study": "공시 성과", "event_strategy": "공개 이벤트 전략",
              "snapshots": "계좌 평가", "overnight": "미국장 표본"}
    states = {"complete": "완료", "partial": "일부 자료", "error": "오류", "blocked": "선행 자료 대기",
              "unavailable": "자료 대기"}
    out = ['<section id="market-batches" data-watch><h2>자동 수집·분석</h2>']
    manual = intel.private_json(package, MANUAL, {}) if package else {}
    if base and csrf:
        buttons = "".join(
            f'<button name="market" value="{m}"{" disabled" if manual.get(m, {}).get("state") == "running" else ""}>'
            f'{MARKET[m]} 지금 수집·분석</button>' for m in SLOTS)
        out.append(f'<form method="post" action="{e(base)}/desk/manager/market-run" class="inline-actions">'
                   f'<input type="hidden" name="csrf" value="{e(csrf)}">{buttons}'
                   '<small>예약 회차와 별도로 기록합니다. 몇 분 걸리며 끝나면 아래 최근 배치가 바뀝니다.</small></form>')
    for market, row in manual.items():
        if market in MARKET and row.get("state") == "running":
            out.append(f'<p><b>{MARKET[market]} 수동 수집·분석 진행 또는 대기 중</b> · 시작 {e(when(row.get("started_utc")))}</p>')
        elif market in MARKET and row.get("finished_utc"):
            out.append(f'<p><small>{MARKET[market]} 수동 실행 {e(when(row.get("finished_utc")))} 종료 · '
                       f'{"완료" if row.get("exit_code") == 0 else "일부 미완료"}</small></p>')
    for market, times in SLOTS.items():
        slots = [datetime.combine(local.date() + timedelta(days=offset), at, intel.KST)
                 for offset in (-1, 0, 1) for at in times]
        due = max(slot for slot in slots if slot <= local)
        upcoming = min(slot for slot in slots if slot > local)
        log = intel.private_json(package, f"market_slots_{market}_{due.date()}.json", {})
        attempts = log.get(due.isoformat(), [])
        last = attempts[-1] if attempts else {}
        slot_state = "실행 기록 없음"
        if last.get("state") == "running":
            slot_state = "시작 기록 있음 · 종료 미확인"
        elif last.get("state") == "finished":
            slot_state = "완료" if last.get("exit_code") == 0 else "일부 미완료"
            if any(a.get("received_public_data") for a in attempts):
                slot_state += " · 외부 자료 수신"
            elif attempts:
                slot_state += " · 외부 자료 수신 없음"
        files = sorted((package / ".local").glob(f"market_batch_{market}_????-??-??.json")) if package else []
        receipt = {}
        for path in reversed(files):
            records = intel.private_json(package, path.name, {})
            if records:
                receipt = max(records.values(), key=lambda r: r.get("finished", ""))
                break
        title = f'{MARKET[market]} · 예약 {due:%m.%d %H:%M} {slot_state} · 다음 {upcoming:%m.%d %H:%M} KST'
        out.append(f'<details><summary>{e(title)}</summary>')
        if receipt:
            quotes, screens = receipt.get("quotes", {}), receipt.get("screens", {})
            received = sum(status == "수집 완료" for status in quotes.values())
            reused = len(receipt.get("quote_reused", {}))
            partial = sum("일부" in status for status in quotes.values())
            out.append(f'<p>최근 배치 종료 {e(when(receipt.get("finished")))} · 완료 거래일 {e(receipt.get("target_day", "미확인"))}'
                       f' · 시세 전체 수신 {received}/{len(quotes)} (이번 배치 직접 수신) · 최근 수신본 재사용 {reused}건'
                       f' · 일부 페이지 수신 {partial}건'
                       f' · 해당일 스캔 보유 {len(receipt.get("screen_available", {}))}/{len(screens)}</p>')
            for group, names in failure_reasons(receipt).items():
                shown = ", ".join(sorted(set(names))[:6]) + (" 외" if len(set(names)) > 6 else "")
                out.append(f'<div><small>{e(group)} {len(names)}건 · {e(shown)}</small></div>')
            stages = receipt.get("analysis", {}).get("stages", {})
            for name, row in stages.items():
                status = states.get(row.get("status"), row.get("status") or "상태 미확인")
                source_days = " · ".join(f'{key} {val}' for key, val in row.get("source_days", {}).items())
                out.append(f'<div><small>{e(labels.get(name, name))} · {e(status)} · {e(when(row.get("finished")))}'
                           + (f' · 원천 거래일 {e(source_days)}' if source_days else '') + '</small></div>')
            if not stages:
                out.append('<p>이 배치에는 후속 분석 실행 기록이 없습니다.</p>')
        else:
            out.append('<p>완료된 배치 기록을 기다리고 있습니다.</p>')
        out.append('</details>')
    return "".join(out) + "</section>"


def link(url):
    return f'<a href="{e(url)}" target="_blank" rel="noreferrer noopener">{e(urlsplit(url).hostname)} ↗</a>'


def signed(value):
    return f"{value:+.2f}%"


def details(row):
    fields = [("판정",row.get("evidence","원인 미확인")),("이슈",row.get("issue")),("수급",row.get("flow")),
              ("추세",row.get("trend")),("연구 의견",row.get("insight")),("재검토",row.get("revisit"))]
    for key, label, unit in (("range_pct","장중 범위","%"),("five_day_pct","5거래일","%"),
                             ("z","직전 20일 대비","σ"),("volume_multiple","거래량 / 직전 20일 중앙값","배")):
        if key in row:
            fields.append((label,f"{row[key]:g}{unit}"))
    items = "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k,v in fields if v)
    refs = dict.fromkeys([row["source"],*row.get("refs",[])])
    return '<dl class="signal-facts">'+items+'</dl><p class="signal-refs">'+" · ".join(link(u) for u in refs)+'</p>'


def movement(group):
    rows = group["leaders"]
    out = [f'<section class="signal-board"><div class="signal-head"><h3>{MARKET[group["market"]]} · {e(group["kind"])}</h3>'
           f'<small>{e(group["basis"])} · 표본 {group["coverage"]:,} · 기준 통과 {group["flagged"]:,}</small></div>']
    if not rows:
        return out[0] + '<p class="quiet-state">이 표본에서 선별 기준을 넘은 종목이 없습니다.</p></section>'
    scale = max(abs(r["change_pct"]) for r in rows) or 1
    for r in rows:
        size = min(50,abs(r["change_pct"])/scale*50)
        side = "up" if r["change_pct"] >= 0 else "down"
        out.append(f'<details class="signal-row"><summary><span class="signal-name">{e(r["name"])}'
                   f'<small>{e(r["symbol"])}</small></span><span class="signal-track {side}" aria-hidden="true">'
                   f'<i style="width:{size:.2f}%"></i></span><b class="signal-num {side}">{signed(r["change_pct"])}</b>'
                   f'<span class="disclose" aria-hidden="true">⌄</span></summary>{details(r)}</details>')
    return "".join(out)+"</section>"


def cross_panel(package, snap, base):
    record = intel.private_json(package,market_review.MATCHES,{})
    if not record or record.get("scan_at") != snap["at"]:
        return '<details class="signal-detail"><summary>포트폴리오 대조 <small>이번 점검 대기</small></summary></details>'
    rows = record["matched"]
    state = ("공개 표본 부족" if not record["has_public"] else "계좌 원천 미수집" if not record["has_accounts"]
             else "상품 식별 대기" if not record["identified"] else f'연결 근거 {len(rows)}건')
    out = [f'<details class="signal-detail"><summary>포트폴리오 대조 <small>{e(state)}</small></summary>']
    for r in rows:
        out.append(f'<p><a href="{e(base)}/portfolio?position={e(r["position"])}#position">{e(r["holding"])}</a>'
                   f' · {e(r["relation"])} · {e(r["name"])}<br>{e(r["signal"])}<br>재검토 · {e(r["revisit"])}</p>')
    if not rows:
        out.append('<p>공개 표본과 검증된 상품·기초자산·섹터 식별자의 교집합에서 표시할 연결이 없습니다.</p>')
    return "".join(out)+'</details>'


def render(package, base, selected="all"):
    selected = selected if selected in VIEWS else "all"
    from . import discovery, program_flow

    snap = market_review.snapshot(package)
    out = ['<section id="market-desk" data-watch class="signal-desk" aria-label="시장 브리핑">']
    if not snap:
        return out[0]+'<div class="signal-hero"><h2>오늘의 시장 브리핑</h2><p id="flow-evidence">첫 공개 시장 점검을 기다리고 있습니다.</p></div></section>'
    belongs = lambda r: selected == "all" or r["market"] == selected
    cases = sorted((r for r in snap["cases"] if belongs(r) and "change_pct" in r),
                   key=lambda r:(r["evidence"] != "공시 확인",-abs(r["change_pct"]),r["symbol"]))
    day = datetime.fromisoformat(snap["at"]).astimezone(intel.KST)
    out.append(f'<div class="signal-hero"><div class="signal-intro"><small>{day:%Y.%m.%d} &nbsp;/&nbsp; {day:%H:%M} KST</small>'
               f'<h2>오늘의 시장 브리핑</h2><p>마지막 완료 거래일 &nbsp; 국내 {e(snap["days"]["KR"])} · 미국 {e(snap["days"]["US"])}</p></div>')
    if cases:
        r = cases[0]
        out.append(f'<div class="signal-lead"><small>{MARKET[r["market"]]} · {e(r["name"])} · 일간</small>'
                   f'<strong>{signed(r["change_pct"])}</strong><span>{e(r["evidence"])}</span></div>')
    out.append('</div><div class="signal-toolbar"><nav class="signal-nav" aria-label="시장 필터">')
    for k,v in VIEWS.items():
        current = ' aria-current="page"' if k == selected else ''
        out.append(f'<a href="{e(base)}/desk/manager?screen={k}#market-desk"{current}>{v}</a>')
    states = {k: v for k, v in snap["sources"].items() if belongs(v)}
    close_states = [v for v in states.values() if v["section"] != "spreads"]
    count = sum(bool(v["rows"]) for v in close_states)
    summary = f'완료일 자료 {count}/{len(close_states)}개 원천' if close_states else '완료일 원천 없음'
    quote_count = sum(v["rows"] for v in states.values() if v["section"] == "spreads")
    if selected == "XT":
        summary = f'기준일 호가 관측 {quote_count}건'
    case_count = sum(belongs(r) for r in snap["cases"])
    out.append(f'</nav><a class="signal-state" href="#signal-sources">{summary} · 독립 확인 {case_count}건</a></div>'
               '<div class="signal-boards">')
    groups = [g for g in snap["groups"] if belongs(g)]
    extra, seen = [], set()
    for g in sorted(groups, key=lambda g:(not g["flagged"],g["basis"]!="공개 마감자료 표본",g["kind"]!="종목",g["market"])):
        if g["market"] in seen:
            extra.append(movement(g))
        else:
            out.append(movement(g))
        seen.add(g["market"])
    if not groups:
        out.append('<p class="quiet-state">해당 표본의 종가 변동 자료가 없습니다.</p>')
    out.append('</div>')
    if extra:
        out.append('<details class="signal-detail"><summary>다른 종목·섹터 표본 <small>'
                   + str(len(extra)) + '개 그룹</small></summary>' + "".join(extra) + '</details>')
    spreads = [r for r in snap["spreads"] if belongs(r)]
    out.append(f'<details class="signal-detail"><summary>매수·매도 호가 차이 <small>관측 {len(spreads)}건 · bp</small></summary>')
    for r in spreads:
        out.append(f'<p>{e(r["name"])} · <b>{r["spread_bps"]:g} bp</b> · {e(r["venue"])} · {when(r["observed"])}'
                   f' · {e(r["basis"])} · 동일 시각 표본 {r["rank"]}/{r["sample"]}위 · {link(r["source"])}</p>')
    if not spreads:
        out.append('<p>같은 거래소·시각의 유효 양방향 호가 미확보.</p>')
    out.append('</details>')
    if selected != "XT" or any(belongs(r) for r in snap["structure"]):
        notices = [r for r in snap["structure"] if belongs(r)]
        out.append(f'<details class="signal-detail program-detail"><summary>프로그램매매·시장구조 <small>공개 이슈 {len(notices)}건</small></summary>')
        if selected in ("all", "KR"):
            target, _ = discovery.price_window("KR", datetime.now(intel.KST))
            _, _, lines = program_flow.display(package, target)
            out.append('<div id="flow-evidence"><b>국내 마감 수급</b>')
            out.extend(f'<p>{e(line)}</p>' for line in lines or ["첫 마감 자료 대기"])
            out.append('<small>한경 마켓 마감 집계 60일 이상부터 관찰합니다. 한국주식데이터 표본은 참고용입니다.</small></div>')
        for r in notices:
            out.append(f'<p><b>{e(r["venue"])} · {e(r["title"])}</b><br>{e(r["kind"])} · 관측 {when(r["as_of"])}'
                       f' · 발표 {when(r["published"])}<br>{e(r["implication"])}<br>재검토 · {e(r["revisit"])} · {link(r["source"])}</p>')
        for r in snap["program"] if selected in ("all","KR") else []:
            week = "미확보" if r["five_day_net"] is None else f'{r["five_day_net"]:+,.0f} {e(r["unit"])}'
            out.append(f'<p>{e(r["venue"])} · {e(r["category"])} · {e(r["day"])} · 일간 {r["net"]:+,.0f} {e(r["unit"])}'
                       f' · 최근 관측 5일 {week} · {link(r["source"])}</p>')
        if not snap["program"] and selected in ("all","KR"):
            out.append('<p>해당 거래일의 거래소별 차익·비차익 순매수 미확보.</p>')
        out.append('<p>공개 프로그램 집계로 개별 퀀트·HFT·AI 운용주체를 식별할 수 없습니다.</p></details>')
    out.append(cross_panel(package,snap,base))
    good = sum(v["status"] == "확인" for v in states.values())
    out.append(f'<details id="signal-sources" class="signal-detail"><summary>자료 상태 <small>{summary} · 최근 요청 성공 {good}/{len(states)}개 원천</small></summary>')
    for k,v in states.items():
        out.append(f'<p>{e(k)} · {e(v["day"] or "")} 자료 {v["rows"]}건 · 마지막 수신 {when(v["success"])}'
                   f' · 최근 요청 {when(v["attempt"])} {e(v["status"])}</p>')
    html = "".join(out)+'</details></section>'
    revision = hashlib.sha256(html.encode()).hexdigest()[:16]
    return html.replace("data-watch ",f'data-watch data-revision="{revision}" ',1)
