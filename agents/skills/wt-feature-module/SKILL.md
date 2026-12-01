---
name: wt-feature-module
description: whale_tracking 대시보드에 새 기능(패널·명령·수집)을 추가하는 정해진 순서와 구조. 모듈 분리, 패널 삽입 위치, CLI 명령 등록, 시험, FILE_MAP, 문서까지. 판단 지원·성과 분석·자료 수집 같은 기능을 새로 만들거나 기존 기능을 넓힐 때 읽는다.
---

# 새 기능 모듈 추가

지금까지 넣은 기능(오늘 확인할 일, 공시 일정, 성과 기여도, 시나리오 비교, 경보, QR, 원격 관문)은 모두 같은 틀을 따랐다. 같은 틀을 쓰면 다른 에이전트가 읽기 쉽다.

## 구조

| 조각 | 위치 | 규칙 |
| --- | --- | --- |
| 계산 | `private_accounts/<기능>.py` | 순수 함수 위주. 입력은 `package`(=`private_accounts` 폴더), `now`, 이미 읽은 `accounts`·`limits`. 시계는 인자로 받는다 |
| 저장 | `.local/<이름>.json` | `agents.intelligence.private_json`으로 읽고 `update_json`으로 쓴다(잠금, 원자적 교체, 0600). 직접 `open()`하지 않는다 |
| 패널 | 같은 모듈의 `panel(...)` | HTML 문자열을 돌려준다. 값은 모두 `html.escape`. 인라인 스타일·색상 값 금지(`wt-dashboard-ui`) |
| 삽입 | `chat_page.manager_sections` 또는 `monitor.py` | 홈은 `actions + alerts + decision + … + filings` 순서에 끼운다. 이동 링크(`#id`)도 추가 |
| 명령 | `private_accounts/__main__.py` | `args_for()`에 파서, `run()`에 분기. `run()` 안의 import는 별칭(`from . import alerts as _alerts`) |
| 제출 단추 | `view.py`의 `posts`와 `do_POST` | 허용 필드를 정확히 검사(`set(fields) == {...}`), CSRF 숨김 필드, 303으로 돌려보냄 |
| 시험 | `tests/test_<기능>.py` | `tmp_path`, 가짜 자료, 고정 시각 |

## 순서

1. `wt-session-workflow`대로 접수한다. 고칠 기존 파일만 `--write`에 넣는다.
2. 계산 모듈과 시험을 먼저 쓴다. 자료가 없을 때(파일 없음, 빈 값, 오래됨)의 결과를 시험에 넣는다.
3. 패널을 붙이고 가짜 원장 미리보기로 넓은 화면과 390px에서 본다.
4. 명령을 붙인다. 출력은 건수와 상태만. 보유 종목이나 금액을 찍지 않는다.
5. `agents/FILE_MAP.csv`에 새 파일을 등록하고 `check_agent_layout.py --write-tree`.
6. `private_accounts/README.md`의 해당 절에 사용법과 **한계**를 쓴다. `WORK.md`에 인계 항목.
7. 전체 시험 → 커밋 → 푸시 → Mac 반영 → `work verify`.

## 설계 원칙

- **미수집과 0을 구분한다.** 값이 없으면 "미확인"으로 두고 계산을 보류한다. 추정으로 채우지 않는다.
- **기준시각을 같이 보인다.** 원천 시각, 읽은 시각, 완료 거래일을 섞지 않는다.
- **실패해도 화면은 뜬다.** 읽기 오류는 그 패널만 "자료 대기"로 바꾼다. 설정 파일 하나가 깨졌다고 서버가 죽으면 안 된다(원격 접속 설정에서 실제로 겪음).
- **공개 수집은 시장 전체를 받는다.** 회사·종목을 지정하는 인자를 만들지 않는다. 보유 대조는 받은 뒤 로컬에서 한다(`filing_calendar.held_matches`가 예).
- **표준 라이브러리 우선.** 새 의존성을 `requirements.txt`에 넣으려면 호환 경로 승인이 필요하다. QR과 JWT 검증도 표준 라이브러리로 만들었다. 직접 구현한 알고리즘은 개발 중 외부 구현과 대조하고, 대조한 결과를 고정값 시험으로 남긴다.
- **행동은 사용자가 한다.** 패널은 확인할 일과 근거를 보여 주고, 매매 권유 문구나 자동 실행을 넣지 않는다.

## 이미 있는 것 (중복 금지)

`action_items.py`(오늘 확인할 일), `filing_calendar.py`(DART 정기공시 일정), `performance_attribution.py`(기여도·낙폭), `monitor.scenario_board`(시나리오 비교), `alerts.py`(현금 하한·편중·미국 반도체 급락 경보, Mac 알림), `qr_code.py`, `access_token.py`.

남은 후속: 기여도의 지수 대비 비교, 공시 대조를 이름이 아닌 종목코드로, `alerts`를 예약 배치에 연결할지 결정.
