"""Authenticated Knockout Tournament Arena & Executive Champion Summary View."""

from html import escape

from . import chat_page, contrarian, signal_tournament, tournament

e = escape


def _card(title, badge, headline, body, links=""):
    return (
        '<article class="era-card">'
        f'<div class="spread"><strong>{e(title)}</strong><span class="badge-info">{e(badge)}</span></div>'
        f'<div style="font-size:1.05rem;font-weight:750;margin:.35rem 0;color:#0e3a32">{e(headline)}</div>'
        f'<p style="margin:0;font-size:.88rem;color:#354a4f">{e(body)}</p>{links}</article>'
    )


def current_board(package, *, now=None):
    """Read the current candidate inputs, report revisions and close windows without saving history."""
    return tournament.run_tournament(package, now=now, persist=False)


def _days(days):
    return " · ".join(f"{m} {d}" for m, d in days.items())


def _label(leader):
    return f'{leader["name"]} ({leader["symbol"]})'


def leader_review(board, key, leader):
    if key == "contrarian":
        return next((r for r in board.get("contrarian_evidence_updates", ())
                     if (r["market"], r["symbol"]) == (leader.get("market"), leader["symbol"])), None)


def review_breakdown(reviews):
    return " · ".join(f'{label} {reviews[field]}건' for field, label in (
        ("below_margin", "안전마진 미달"), ("missing_downside", "하방 검증 필요"),
        ("other", "추가 선발 조건 검토"), ("still_missing", "후속 평가 대기")) if reviews.get(field))


def _track_card(board, key, title):
    track = board["stocks"]["tracks"][key]
    leader = track["leader"]
    if leader:
        links = f'<p><a href="{e(leader["price_source"])}">종가 원문</a> · {e(leader["price_as_of"])}</p>'
        value = leader.get("valuation")
        if value:
            url = value.get("scenario_url") or value["multiple_url"]
            label = "사업부문별 가치 원문" if value.get("scenario_url") else "배수 근거"
            links += (f'<p><a href="{e(value["filing_url"])}">실적 공시</a> · '
                      f'<a href="{e(url)}">{label}</a> · '
                      f'가치평가 기준 {e(value["as_of"])}</p>')
        badge = "마감 당시 트랙 1위"
        update = leader_review(board, key, leader)
        if update:
            badge += " · 현재 근거 재검토"
            links += f'<p><strong>현재 가치평가 사용 보류</strong> · {e(update["review_status"])}</p>'
        return _card(title, badge, _label(leader), track["reason"], links)
    previous = board.get("last_track_results", {}).get(key)
    prior = (f' 직전 선발은 {_label(previous["leader"])} ({_days(previous["days"])})입니다.' if previous else "")
    state = {"partial": "마감 당시 일부 근거 대기", "unavailable": "종가 자료 대기",
             "no_qualifier": "확인된 적격 후보 없음"}.get(track["status"], "선발 결과 대기")
    info = f'목표 거래일 종가 확인 {track["count"]}건.{prior}'
    reviews = board.get("contrarian_review", {})
    if key == "contrarian" and reviews.get("reviewed"):
        state = "마감 후 재검토"
        return _card(title, state, review_breakdown(reviews),
                     f'마감 당시 {track["reason"]}. 이후 {reviews["reviewed"]}건의 가치평가를 확인했습니다. {info}')
    return _card(title, state, track["reason"], info)


def _post_close_reviews(board):
    reviews = board.get("post_close_reviews", ())
    if not reviews:
        return ""
    rows = []
    for r in reviews:
        value = r["valuation"]
        scenario_url = value.get("scenario_url") or value["multiple_url"]
        rows.append(f'<tr><td>{e(r["name"])} ({e(r["symbol"])})</td><td>{e(r["price_as_of"])}</td>'
                    f'<td>{float(r["price"]):,.2f} {e(r["currency"])}</td><td>{r["floor_price"]:,.2f} / {r["target_price"]:,.2f}</td>'
                    f'<td>{r["margin_pct"]:+.1f}%</td><td>{e(contrarian.VALUATION_GATE_LABELS[contrarian.valuation_gate(r)])}</td>'
                    f'<td><a href="{e(value["filing_url"])}">공시</a> · '
                    f'<a href="{e(scenario_url)}">평가 근거</a><br><small>게시 {e(value["published"])}</small></td></tr>')
    return ('<details open><summary>종가 이후 확인한 가치평가 ' + str(len(rows)) + '건</summary>'
            '<p>최근 완료 종가를 점검 시점에 알 수 있는 기준 시나리오와 비교했습니다. '
            '마감일 선발 이력은 당시 확인한 자료로 계산합니다.</p>'
            '<div class="comparison"><table><thead><tr><th>후보</th><th>종가 기준일</th><th>종가</th>'
            '<th>약세 / 기준 주당가치</th><th>안전마진</th><th>후속 판정</th><th>원문</th></tr></thead><tbody>'
            + ''.join(rows) + '</tbody></table></div></details>')


def champion_banner(package, base, board=None):
    board = board or current_board(package)
    st, sg, pt = board["stocks"], board["strategies"], board["patterns"]
    strategy = sg["champion"]
    return (
        '<section id="tournament-champions" data-watch style="background:#f4fbf8;border:2px solid #0b5d46;border-radius:12px;padding:1rem;margin:1rem 0">'
        '<div class="spread"><div><h2 style="margin:0">트랙별 종목 선발</h2>'
        f'<small>목표 마감일 {e(_days(board["days"]))} · 점검 시각 {e(board["updated"])}</small></div>'
        f'<a class="desk-link" href="{e(base)}/tournament">대진표와 선발 이력 ↗</a></div>'
        '<div class="era-grid" style="margin-top:.75rem">' + _track_card(board, "contrarian", "역발상 후보")
        + _track_card(board, "core", "코어 후보") + signal_card(package, base) + '</div>'
        + _post_close_reviews(board)
        + f'<p><strong>트랙 간 비교</strong> · {e(st["reason"])}</p>'
        + '<details><summary>전략과 오답 복기 규칙</summary><div class="era-grid">'
        + _card("국면별 전략", "연구 모형", strategy["name"] if strategy else "국면 자료 대기",
                "전략 점수는 사전에 설정한 과거 시나리오 비교값입니다.")
        + _card("오답 복기", "과거 사례", pt["champion"]["name"], pt["champion"]["rule"])
        + '</div></details></section>'
    )


def _stamp(text):
    return text[5:16].replace("-", ".").replace("T", " ") + " KST" if text else "미확인"


def signal_card(package, base):
    """데이터 검증 토너먼트의 우승 규칙 한 줄. 상세는 토너먼트 화면의 표로 연다."""
    doc = signal_tournament.read(package)
    title, note = signal_tournament.summary(doc)
    badge = "검증 " + _stamp(doc.get("checked", "")) if doc.get("checked") else "실행 전"
    return _card("검증 토너먼트 우승", badge, title, note,
                 f'<p><a class="desk-link" href="{e(base)}/tournament#signal-bracket">규칙별 표본 외 결과 ↗</a></p>')


def _forward_line(doc):
    """우승 규칙을 실행 때마다 기록한 노출로만 잰 실전 성과. 표본 외 검증과 따로 본다."""
    champ = doc.get("champion")
    if not champ:
        return ""
    parts = []
    for sym in champ["passed"]:
        row = (doc.get("forward") or {}).get(sym, {}).get(champ["key"])
        label = doc["markets"][sym]["label"]
        if not row or not row["days"]:
            parts.append(f"{label} 기록 시작 전")
            continue
        parts.append(f'{label} {row["since"][5:].replace("-", ".")}부터 {row["days"]}거래일 규칙 '
                     f'{row["rule"] * 100:+.1f}% · 매수보유 {row["hold"] * 100:+.1f}%')
    return f'<p><b>실전 추적</b> · {e(" / ".join(parts))} · 실행 때 기록한 노출만 씁니다.</p>'


def signal_section(package):
    doc = signal_tournament.read(package)
    if not doc.get("markets"):
        return ('<section id="signal-bracket"><h2>0. 데이터 검증 토너먼트</h2>'
                '<p>자료 대기 · 저장소 루트에서 <code>python3 -m private_accounts signal-tournament</code>를 실행하면 채워집니다.</p></section>')
    markets = doc["markets"]
    pct = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    rows = []
    for row in doc["board"]:
        won = doc.get("champion") and doc["champion"]["key"] == row["key"]
        passed = " · ".join(markets[s]["label"] for s in row["passed"]) or "없음"
        rows.append(
            f'<tr><td>{"🏆 " if won else ""}<b>{e(row["label"])}</b><br><small>{e(row["rule"])}</small></td>'
            f'<td>{len(row["passed"])}/{row["tested"]}<br><small>{e(passed)}</small></td>'
            f'<td>{e(signal_tournament.drawdown(row["mdd_change"]))}</td><td>{row["sharpe_change"]:+.2f}</td>'
            f'<td>{len(row["significant"])}</td></tr>')
    market_rows = []
    for sym, m in markets.items():
        champ = doc.get("champion")
        rule = m["rules"].get(champ["key"]) if champ else None
        base = m["rules"]["BH"]["oos"]
        cell = "—" if not rule else (
            f'{"통과" if rule["gates"]["passed"] else "탈락"} · 샤프 {rule["oos"]["sharpe"]:.2f}/{base["sharpe"]:.2f}'
            f' · 최대낙폭 {pct(rule["oos"]["mdd"])}/{pct(base["mdd"])} · 지금 노출 {rule["now"]:.0%}')
        ev = m["events"]
        events = " · ".join(f'{signal_tournament.EVENTS[k]} n={v["n"]}'
                            + (f' 20일 {pct(v["mean"])} (평소 {pct(v["base"])})' if v.get("mean") is not None else "")
                            for k, v in ev.items())
        market_rows.append(
            f'<tr><td><b>{e(m["label"])}</b><br><small>{e(m["first"])}~{e(m["last"])} · 표본 외 {e(m["oos_from"])}~</small></td>'
            f'<td>200일선 {pct(m["now"]["dev200"])} · 21일 변동성 {m["now"]["rv21"] * 100:.0f}%</td>'
            f'<td>{e(cell)}</td><td><small>{e(events)}</small></td></tr>')
    a = doc["assumptions"]
    return (
        '<section id="signal-bracket"><h2>0. 데이터 검증 토너먼트</h2>'
        f'<p>공개 지수 일봉 · 점검 {e(_stamp(doc["checked"]))} · 매개변수 사전 고정 · 하루 늦은 체결 · 비용 {a["cost_bp"]}bp'
        f' · 인버스 보수 연 {a["inverse_fee_pct"]}% · 현금 수익 0. 우승은 표본 외 칼마 개선·샤프 유지, 표본 내 유지,'
        f' 하위 구간 또는 낙폭 개선을 두 시장 이상에서 통과한 규칙입니다. 샤프 우위가 유의한(부트스트랩 p&lt;0.10) 시장 수는 따로 셉니다.</p>'
        '<div class="comparison"><table><thead><tr><th>규칙</th><th>통과 시장</th><th>평균 최대낙폭 변화</th>'
        f'<th>평균 샤프 변화</th><th>유의</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
        f'{_forward_line(doc)}'
        '<details><summary>시장별 우승 규칙 결과와 오늘 특이점의 과거 사례</summary>'
        '<div class="comparison"><table><thead><tr><th>시장</th><th>지금</th><th>우승 규칙 (규칙/매수보유)</th>'
        f'<th>특이점 이벤트</th></tr></thead><tbody>{"".join(market_rows)}</tbody></table></div></details></section>')


def _match_table(matches):
    rows = []
    for m in matches:
        if m["winner"] in m["a"]:
            win_a = True
        elif m["winner"] in m["b"]:
            win_a = False
        else:
            win_a = m["score_a"] >= m["score_b"]
        a_txt = f'<b>🏆 {e(m["a"])}</b>' if win_a else e(m["a"])
        b_txt = f'<b>🏆 {e(m["b"])}</b>' if not win_a else e(m["b"])
        rows.append(
            f'<tr><td><span class="badge-info">{e(m["round"])}</span></td>'
            f'<td>{a_txt} <small>({m["score_a"]:.1f})</small></td>'
            f'<td>vs</td>'
            f'<td>{b_txt} <small>({m["score_b"]:.1f})</small></td>'
            f'<td>{e(m["reason"])}</td></tr>'
        )
    return (
        '<div class="comparison"><table><thead><tr>'
        '<th>라운드</th><th>대진 A</th><th></th><th>대진 B</th><th>판정 근거</th>'
        f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
    )


def render(package, base, csrf, query, css):
    q = query or {}
    board = current_board(package)
    logs = board.get("history", [])
    st, sg, pt = board["stocks"], board["strategies"], board["patterns"]
    done_banner = "<p>트랙별 선발 상태를 갱신했습니다.</p>" if q.get("done") == "battled" else ""

    elim_rows = "".join(
        f'<tr><td><code>{e(x["symbol"])}</code></td><td><b>{e(x["name"])}</b></td>'
        f'<td>{e(x["league"])}</td><td>{e(x["reason"])}</td></tr>'
        for x in st["eliminated_sample"]
    )
    waiting_rows = "".join(f'<tr><td><code>{e(row["symbol"])}</code></td><td>{e(row["name"])}</td>'
                           f'<td>{e(row["reason"])}</td></tr>' for row in st["waiting_candidates"])
    log_rows = []
    for row in logs[:25]:
        tracks = row.get("tracks")
        if tracks:
            results = "".join(
                f'<td>{e(_label(tracks[k]["leader"]) if tracks[k]["leader"] else tracks[k]["reason"])}</td>'
                for k in ("contrarian", "core")
            )
        else:
            results = f'<td colspan="2">이전 단일 선발 기록 · {e(row.get("champion_stock") or "종목 미확인")}</td>'
        log_rows.append(
            f'<tr><td>{e(_days(row["days"]) if row.get("days") else "원천일 미확인")}</td>'
            f'<td><code>{e(row.get("battle_id") or "—")}</code></td>{results}'
            f'<td>{e(row.get("champion_strategy") or "미확인")}</td>'
            f'<td>{e(row.get("champion_pattern") or "미확인")}</td></tr>'
        )
    history_rows = "".join(log_rows) or '<tr><td colspan="6">확정 결과가 없습니다.</td></tr>'

    body = [
        '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<title>트랙별 종목 선발 · Whale Tracking</title><style>',
        css,
        '.spread{display:flex;justify-content:space-between;align-items:center;gap:.8rem;flex-wrap:wrap}'
        '.era-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));gap:14px;margin:12px 0}'
        '.era-card{background:white;border:1px solid #cbd7d5;border-radius:10px;padding:14px}'
        '.badge-pass{background:#e4f6ee;color:#0b5d46;padding:2px 8px;border-radius:999px;font-size:.8rem;font-weight:700}'
        '.badge-info{background:#e7f0fb;color:#17477a;padding:2px 8px;border-radius:999px;font-size:.8rem;font-weight:650}',
        '</style><header><div><strong>Whale Tracking</strong><small>로컬 투자 관리 · 트랙별 종목 선발</small></div></header><main>',
        chat_page.navigation(base, "tournament"),
        '<div class="spread" style="margin-top:1rem"><div><h1 style="margin:0">종목·전략·패턴 토너먼트</h1>'
        f'<small>검증된 완료 종가 {_days(st["source_days"]) or "미확인"}</small></div>'
        f'<form method="post" action="{e(base)}/desk/manager/tournament-run"><input type="hidden" name="csrf" value="{e(csrf)}">'
        '<button type="submit">트랙별 선발 갱신</button></form></div>',
        done_banner,
        champion_banner(package, base, board),
        signal_section(package),
        '<section id="stock-bracket"><h2>1. 종목 대진표</h2>'
        f'<p>검증 {st["pool_count"]}건 · 역발상 통과 {st["contrarian_pass_count"]}건 · {e(st["reason"])}</p>'
        + (_match_table(st["matches"]) if st["matches"] else "")
        + f'<details><summary>마감 당시 선발 기준 미달 {st["eliminated_count"]}건</summary>'
        '<div class="comparison"><table><thead><tr><th>티커</th><th>종목명</th><th>트랙</th><th>1라운드 탈락 사유</th></tr></thead>'
        f'<tbody>{elim_rows}</tbody></table></div></details>'
        + (f'<details><summary>마감 당시 근거 대기 {len(st["waiting_candidates"])}건</summary>'
           '<div class="comparison"><table><thead><tr><th>티커</th><th>종목명</th><th>당시 부족한 근거</th></tr></thead>'
           f'<tbody>{waiting_rows}</tbody></table></div></details>' if waiting_rows else "") + "</section>",
        '<section id="strategy-bracket"><h2>2. 사전 설정 전략 점수와 과거 비교 (/quant 워크포워드 '
        f'{sg["quant_stats"]["selected"]}/{sg["quant_stats"]["total"]} 통과 반영)</h2>'
        + _match_table(sg["matches"]) + '</section>',
        '<section id="pattern-bracket"><h2>3. 과거 복기 규칙과 예시 점수 (누적 오답노트 ' + str(pt["pool_count"]) + '건 통합)</h2>'
        + _match_table(pt["matches"]) + '</section>',
        f'<details><summary>과거 토너먼트 배틀 로그 이력 ({len(logs)}회 누적 보존)</summary>'
        '<div class="comparison"><table><thead><tr><th>마감일</th><th>배틀 ID</th><th>역발상</th><th>코어</th><th>전략 규칙</th><th>복기 규칙</th></tr></thead>'
        f'<tbody>{history_rows}</tbody></table></div></details>',
        '</main></html>',
    ]
    return "".join(body).encode()
