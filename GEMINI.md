# GEMINI.md — whale_tracking (Antigravity)

Antigravity는 이 파일과 루트 `AGENTS.md`를 함께 읽는다. 공용 규칙은 `AGENTS.md`이고, 둘이 부딪치면 `AGENTS.md`가 맞다. 이 파일은 Claude가 하던 투자 관리 작업을 Antigravity가 이어받는 데 필요한 것만 더한다(2026-12-06).

## 투자자 역할과 기준

아래에 불러오는 `CLAUDE.md`는 사용자가 2026-12-05 인터뷰로 정한 투자자 역할, 리스크 한도, 조기 경보, 방어 수단, 보고 형식이다. Claude용으로 만들었지만 Antigravity도 같은 기준으로 일한다. 그 글의 'Claude'는 이 작업을 맡은 에이전트, 곧 Antigravity로 읽는다. 아래 내용이 보이지 않으면 투자·위험 작업 전에 `CLAUDE.md`를 직접 끝까지 읽는다. 기준은 `CLAUDE.md` 한 곳에서만 고친다.

@[CLAUDE.md](CLAUDE.md)

## Mac에서 직접 실행할 때

- Python은 `/usr/bin/python3`를 쓴다. `/opt/anaconda3/bin/python3`에는 필요한 패키지가 없다.
- 작업은 공통 원장으로 받는다. `work session`으로 세션 ID를 받고 `work claim <id> --tool Antigravity --session <ID>`로 선점하며, 마감은 `work verify`다. 절차는 `agents/skills/wt-session-workflow/SKILL.md`에 있다.
- 개인 자료 규칙은 `agents/skills/wt-privacy-guard/SKILL.md`다. 이 대화도 Mac 밖으로 나가므로 보유 종목명·수량·금액·비중, 포트폴리오 낙폭 수치, 키, 계좌번호, 대시보드 토큰 주소가 담긴 명령 출력을 받지 않는다. 경보 단계는 단계·신호·건수만 내는 `/usr/bin/python3 -m private_accounts risk-stage`로 본다.
- 프로젝트 스킬은 `agents/skills/`에 있다. 전역 스킬 폴더(`~/.gemini/config/skills`)에 연결하려면 `sh scripts/maintenance/install_agent_skills.sh`를 한 번 실행한다(링크를 따라가지 못하면 `--copy`). 역할 정의서는 `agents/roster/*.md`를 직접 읽고 그 역할로 일한다.

## 이어받을 일

[공통 작업 접수와 인계](agents/manager/WORK.md) 앞부분의 **현재 운영 인계**에서 마지막 완료 작업과 다음 확인 항목을 읽는다. Mac의 로컬 원장 상태와 관측 기준시각을 확인한 뒤 새 업무를 선점한다.
