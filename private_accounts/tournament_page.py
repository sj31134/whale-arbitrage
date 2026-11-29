"""Authenticated Knockout Tournament Arena & Executive Champion Summary View."""

from html import escape

from . import chat_page, tournament, visuals

e = escape


def _card(title, badge, headline, body, detail_link=None):
    link = f'<p style="margin:.45rem 0 0"><a href="{e(detail_link)}">토너먼트 대진표·탈락 사유 확인 ↗</a></p>' if detail_link else ""
    return (
        '<article class="era-card">'
        f'<div class="spread"><strong>{e(title)}</strong><span class="badge-pass">{e(badge)}</span></div>'
        f'<div style="font-size:1.05rem;font-weight:750;margin:.35rem 0;color:#0e3a32">{e(headline)}</div>'
        f'<p style="margin:0;font-size:.88rem;color:#354a4f">{e(body)}</p>'
        f'{link}</article>'
    )


def _board(package):
    board = tournament.read(package)
    if "status" not in board.get("stocks", {}):
        return tournament.run_tournament(package, persist=False)
    return board


def _days(days):
    return " · ".join(f"{m} {d}" for m, d in days.items())


def champion_banner(package, base, board=None):
    board = board or _board(package)
    st, sg, pt = board["stocks"], board["strategies"], board["patterns"]
    sc = st["champion"]
    if sc:
        stock = _card("① 최종 우승 종목", f'{st["pool_count"]}개 종가 후보',
                      f'{sc["name"]} ({sc["symbol"]})', sc["summary"])
    else:
        previous = board.get("last_confirmed")
        previous_text = (f' 직전 확인 종목 {previous["champion"]} ({_days(previous["days"])})'
                         if previous else "")
        stock = _card("① 최종 우승 종목", "판단 보류", st["reason"], previous_text)
    strategy = sg["champion"]
    return (
        '<section id="tournament-champions" style="background:#f4fbf8;border:2px solid #0b5d46;border-radius:12px;padding:1rem;margin:1rem 0">'
        '<div class="spread"><div><h2 style="margin:0">🏆 최종 우승 종목과 연구 규칙</h2>'
        f'<small>목표 마감일 {e(_days(board["days"]))} · 점검 시각 {e(board["updated"])}</small></div>'
        f'<a class="desk-link" href="{e(base)}/tournament">전체 대진표·이력 열기 ↗</a></div>'
        '<div class="era-grid" style="margin-top:.75rem">' + stock
        + _card("② 국면별 전략 규칙", "연구 모형", strategy["name"] if strategy else "국면 자료 대기",
                "전략 점수는 사전에 설정한 과거 시나리오 비교값입니다.")
        + _card("③ 오답 복기 규칙", "과거 사례", pt["champion"]["name"], pt["champion"]["rule"])
        + '</div></section>'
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
    board = _board(package)
    logs = tournament.history(package)
    st, sg, pt = board["stocks"], board["strategies"], board["patterns"]
    sc = st["champion"]
    done_banner = ""
    if q.get("done") == "battled":
        done_banner = f'<p>{e(st["reason"])}</p>'
    source_link = (f'<p><a href="{e(sc["price_source"])}">우승 후보 종가 원문</a> · {e(sc["price_as_of"])}</p>'
                   if sc else "")
    scores = []
    if sc:
        scores.append((f'{sc["name"]} ({sc["symbol"]})', sc["score"], "#0b5d46", "역발상"))
    if st["core_score"] is not None:
        scores.append((st["core_champion"], st["core_score"], "#2b5b84", "코어"))
    if st["runner_score"] is not None:
        scores.append((st["runner_up"], st["runner_score"], "#c26a1b", "차선"))

    elim_rows = "".join(
        f'<tr><td><code>{e(x["symbol"])}</code></td><td><b>{e(x["name"])}</b></td>'
        f'<td>{e(x["league"])}</td><td>{e(x["reason"])}</td></tr>'
        for x in st["eliminated_sample"]
    )
    log_rows = "".join(
        f'<tr><td>{e(_days(r["days"]) if r.get("days") else "과거 기록 · 원천일 미확인")}</td><td><code>{e(r["battle_id"])}</code></td>'
        f'<td>{e(r["regime"])}</td><td><b>{e(r["champion_stock"])}</b></td>'
        f'<td>{e(r["champion_strategy"])}</td><td>{e(r["champion_pattern"])}</td></tr>'
        for r in logs[:25]
    )

    body = [
        '<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta name="referrer" content="no-referrer"><title>최종 우승 토너먼트 · Whale Tracking</title><style>',
        css,
        '.spread{display:flex;justify-content:space-between;align-items:center;gap:.8rem;flex-wrap:wrap}'
        '.era-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:14px;margin:12px 0}'
        '.era-card{background:white;border:1px solid #cbd7d5;border-radius:10px;padding:14px}'
        '.badge-pass{background:#e4f6ee;color:#0b5d46;padding:2px 8px;border-radius:999px;font-size:.8rem;font-weight:700}'
        '.badge-info{background:#e7f0fb;color:#17477a;padding:2px 8px;border-radius:999px;font-size:.8rem;font-weight:650}',
        '</style><header><div><strong>Whale Tracking</strong><small>로컬 투자 관리 · 누적 토너먼트 결승</small></div></header><main>',
        chat_page.navigation(base, "tournament"),
        '<div class="spread" style="margin-top:1rem"><div><h1 style="margin:0">🏆 누적 종목·전략·패턴 토너먼트 결승실</h1>'
        f'<small>검증된 완료 종가 {_days(st["source_days"]) or "미확인"}</small></div>'
        f'<form method="post" action="{e(base)}/desk/manager/tournament-run"><input type="hidden" name="csrf" value="{e(csrf)}">'
        '<button type="submit">토너먼트 재배틀 실행</button></form></div>',
        done_banner,
        champion_banner(package, base, board),
        visuals.hbar_svg("관측된 후보의 선발 점수", scores, unit="점") if scores else "",
        '<section id="stock-bracket"><h2>1. 종목 대진표</h2>'
        f'<p>검증 {st["pool_count"]}건 · 역발상 통과 {st["contrarian_pass_count"]}건 · {e(st["reason"])}</p>'
        + source_link + _match_table(st["matches"])
        + f'<details><summary>1라운드 탈락 후보 {st["eliminated_count"]}건 탈락 사유 보기 (로그 보존)</summary>'
        '<div class="comparison"><table><thead><tr><th>티커</th><th>종목명</th><th>트랙</th><th>1라운드 탈락 사유</th></tr></thead>'
        f'<tbody>{elim_rows}</tbody></table></div></details></section>',
        '<section id="strategy-bracket"><h2>2. 사전 설정 전략 점수와 과거 비교 (/quant 워크포워드 '
        f'{sg["quant_stats"]["selected"]}/{sg["quant_stats"]["total"]} 통과 반영)</h2>'
        + _match_table(sg["matches"]) + '</section>',
        '<section id="pattern-bracket"><h2>3. 과거 복기 규칙과 예시 점수 (누적 오답노트 ' + str(pt["pool_count"]) + '건 통합)</h2>'
        + _match_table(pt["matches"]) + '</section>',
        f'<details><summary>과거 토너먼트 배틀 로그 이력 ({len(logs)}회 누적 보존)</summary>'
        '<div class="comparison"><table><thead><tr><th>마감일</th><th>배틀 ID</th><th>국면</th><th>우승 종목</th><th>우승 전략</th><th>승리 패턴</th></tr></thead>'
        f'<tbody>{log_rows or "<tr><td colspan=6>확정 결과가 없습니다.</td></tr>"}</tbody></table></div></details>',
        '</main></html>',
    ]
    return "".join(body).encode()
