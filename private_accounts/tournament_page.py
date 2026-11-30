"""Authenticated Knockout Tournament Arena & Executive Champion Summary View."""

from html import escape

from . import chat_page, contrarian, tournament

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
        + _track_card(board, "core", "코어 후보") + '</div>'
        + _post_close_reviews(board)
        + f'<p><strong>트랙 간 비교</strong> · {e(st["reason"])}</p>'
        + '<details><summary>전략과 오답 복기 규칙</summary><div class="era-grid">'
        + _card("국면별 전략", "연구 모형", strategy["name"] if strategy else "국면 자료 대기",
                "전략 점수는 사전에 설정한 과거 시나리오 비교값입니다.")
        + _card("오답 복기", "과거 사례", pt["champion"]["name"], pt["champion"]["rule"])
        + '</div></details></section>'
    )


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
        '<meta name="referrer" content="no-referrer"><title>트랙별 종목 선발 · Whale Tracking</title><style>',
        css,
        '.spread{display:flex;justify-content:space-between;align-items:center;gap:.8rem;flex-wrap:wrap}'
        '.era-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;margin:12px 0}'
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
