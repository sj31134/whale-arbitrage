---
name: wt-dashboard-ui
description: whale_tracking 투자 대시보드의 화면 체계와 고치는 방법. monitor.css 토큰, 공통 메뉴, 패널 HTML 규칙, CSP 제약, 가짜 원장 미리보기(preview.py), 남은 재설계 2단계 목록. 대시보드의 디자인·레이아웃·UI/UX를 바꾸거나 새 패널을 꾸밀 때 읽는다.
---

# 대시보드 화면 체계

대시보드는 프레임워크 없이 `http.server`가 HTML 문자열을 내보낸다(`private_accounts/view.py`). 화면은 `*_page.py`, `monitor.py`, `chat_page.py`가 만들고 스타일은 `private_accounts/monitor.css` **한 파일**이다.

## 고정 규칙

- 색·글자 크기·모서리·그림자는 `monitor.css` 맨 위 `:root` 토큰만 쓴다. 새 규칙에 `#RRGGBB`를 직접 적지 않는다.
  - 바탕 `--paper` `--surface` `--sunken`, 선 `--line`, 글자 `--ink` `--muted`
  - 강조 `--accent`(#2447C7): 현재 위치, 주요 동작, 링크에만
  - 상태 `--gain` `--loss` `--warn`: 손익과 통과·경고에만. 장식으로 쓰지 않는다
  - 모서리 `--r-sm` `--r-md` `--r-lg` `--r-pill`, 그림자 `--shadow-1`, 메뉴 폭 `--nav-w`
- 글자 크기는 0.75~2.125rem의 기존 단계만. 숫자 칸은 `font-variant-numeric: tabular-nums`. 글꼴은 시스템 글꼴만(외부 글꼴·CDN 금지).
- 메뉴는 `chat_page.navigation(base, active)` 하나다. 넓은 화면은 왼쪽 세로 메뉴(핵심·연구실·분석팀), 960px 이하는 위쪽 가로 줄. `aria-label="투자 에이전트"`는 시험이 확인하므로 바꾸지 않는다. 이모지를 넣지 않는다.
- 응답의 CSP는 `default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; form-action 'self'`다. 외부 스크립트·이미지·글꼴은 막힌다. 인라인 `<script>`도 안 된다. 스크립트는 `live.js`에만 넣는다.
- 터치 대상은 최소 44px. 아이패드(사설망 접속)에서도 쓰므로 hover에만 의존하는 조작을 만들지 않는다.
- 문구는 한국어, 사실 위주. 값이 없으면 "미확인"·"자료 대기"로 쓰고 이유와 다음 행동을 한 줄로 붙인다.

## 종합 상황판 (홈)

홈은 `command_board.render()`의 네 구역(한눈 요약, 지금 볼 것, 보유 종목, 배경)이 먼저 나오고 나머지는 `<details id="board-detail">`에 접힌다. 홈에 새 정보를 넣고 싶을 때의 순서:

1. 장중 판단에 직접 쓰이는가? 아니면 상세 쪽 패널로 간다. 홈 구역을 늘리지 않는다.
2. 종목에 붙는 신호면 보유 종목 줄의 표지(`.chip`)로, 시장 전체 신호면 배경 칸(`.ctx`)으로 넣는다.
3. 숫자가 갱신 때 깜빡이게 하려면 `data-tick data-key data-value`를 붙인다(`live.js`의 `flash`).
4. 구역은 `_section()`으로 감싸 `data-revision`을 붙인다. 내용이 같으면 다시 그리지 않아 등장 효과가 반복되지 않는다.
5. 막대·위치 표시는 SVG 속성(`width`, `x`)으로 그린다. `preserveAspectRatio="none"`이라 원은 찌그러지므로 사각형을 쓴다.

움직임 규칙: 등장(0.45~0.7초, 한 번), 값 변화 깜빡임(1.4초), 시세 신선도 점의 맥박뿐이다. 계속 움직이는 장식은 넣지 않는다. `prefers-reduced-motion`에서는 모두 끈다. 상승·하락 색은 기존 토큰(`--gain`, `--loss`)을 그대로 쓴다.

## 패널 HTML

```python
out = ['<section id="my-panel" data-watch><h2>제목</h2>']      # data-watch: 5초 부분 갱신 대상
out.append(f'<p>{escape(text)}</p>')                              # 모든 값은 escape
return "".join(out) + "</section>"
```

스타일은 `monitor.css` 끝에 `/* 패널 이름 */` 주석과 함께 `#my-panel …` 규칙으로 추가한다. 파이썬 쪽에 `style="…"`을 새로 쓰지 않는다. 양식에는 `<input type="hidden" name="csrf" …>`가 있어야 하고 POST 경로는 `view.py`의 `posts`에 등록한다.

## 미리보기 (실제 계좌를 쓰지 않는다)

```sh
/usr/bin/python3 agents/skills/wt-dashboard-ui/preview.py     # 가짜 원장 서버. 주소를 출력한다
```

출력된 주소를 브라우저 도구로 열어 320px·390px·768px·960px·1024px·1440px에서 본다. 상세 항목을 펼치고 같은 페이지의 너비를 바꿔 가며 문서 폭이 뷰포트 폭을 넘는지 확인한다. 확인할 화면: `/desk/manager`, `/portfolio`, `/accounts`, `/research`, `/hold-replay`, `/quant`, `/strategies`, `/discover`, `/contrarian`, `/tournament`, `/risks`, `/desk/equities`, `/desk/crypto`. 실제 대시보드의 화면 캡처는 채팅이나 저장소에 넣지 않는다(`wt-privacy-guard`).

디자인 검토 도구(Impeccable, Taste, Playwright MCP 등)는 이 미리보기 주소에만 쓴다. 도구가 제안한 변경도 위 고정 규칙을 넘지 않는다.

## 검증

- `python3 -m pytest -q tests` — 화면 문구·구조를 확인하는 시험이 많다. 문구를 바꾸면 시험도 같이 본다.
- 14개 경로가 모두 200인지, 390px에서 가로 스크롤이 생기지 않는지, 표가 넘치면 표만 스크롤되는지.

## 재설계 2단계 (남은 일, 사용자 승인 후 진행)

1. `strategy_page.py`, `tournament_page.py`, `quant_page.py`, `crash_risk_page.py`, `visuals.py`의 인라인 스타일과 SVG 색상을 토큰으로 옮긴다.
2. `monitor.css`의 `#tournament-champions{…!important}` 임시 규칙을 지운다.
3. 화면에 그대로 나오는 ISO 시각을 `MM.DD HH:MM KST` 형식으로 바꾼다.
4. 홈과 계좌 화면의 구성(무엇이 먼저 보이는가)을 화면별로 다시 잡는다.
5. 어두운 화면 모드.

화면 체계의 사용 기준은 `private_accounts/README.md`의 "화면 체계"에도 있다. 둘이 어긋나면 README를 고치고 이 문서를 맞춘다.
