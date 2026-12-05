# 에이전트 명부

이 저장소를 다루는 도구(Claude Code·Codex·Cowork·Antigravity 등)가 역할을 나눠 일할 때 쓰는 에이전트 정의서다. 원본은 여기 하나이고 Git으로 공유된다. 형식은 Claude Code 서브에이전트 파일(머리말의 `name`, `description` + 본문)과 같다. 다른 도구는 해당 파일을 읽고 그 역할로 일한다.

[프로젝트 스킬](../skills/README.md)은 **작업 절차**이고, 이 명부는 **누가 어떤 범위로 어떤 스킬을 쓰는가**다. 절차를 여기에 다시 적지 않는다.

## 명부

| 에이전트 | 맡는 일 | 쓰는 스킬 | 결과 |
| --- | --- | --- | --- |
| [wt-manager](wt-manager.md) | 요청을 분야로 나누고 보고서를 종합, 금리·사건 영향 점검 | k-skill `market-event-impact`, `government-bond-analysis` | `publish-report manager` |
| [wt-whale](wt-whale.md) | 온체인 대형 이동 (**2026-12-05부터 사용 중지**) | 저장소 수집기 | `publish-report whale` |
| [wt-crypto](wt-crypto.md) | 코인 후보, 토큰화 주식 | 저장소 스크리너 | `publish-report crypto` |
| [wt-real-estate](wt-real-estate.md) | 실거래·경매 권리·필요 현금 (요청 시) | `real-estate-subagent`, k-skill 경매·공시가격 | `publish-report real_estate` |
| [wt-equities](wt-equities.md) | 주식·ETF 가치와 하방, 아침 브리핑 | `investor-principles`, k-skill 브리핑·기업 분석 | `publish-report equities` |
| [wt-us-small-cap](wt-us-small-cap.md) | 미국 소형·고베타 수급과 희석 | 저장소 수급 엔진 | `publish-report us_small_cap_high_beta` |
| [wt-thesis-keeper](wt-thesis-keeper.md) | 가설 등록·점검·판정 | `thesis-tracker` | 가설 ID와 판정 |
| [wt-catalyst-calendar](wt-catalyst-calendar.md) | 공개 일정 확인과 주간 미리보기 | `catalyst-calendar` | `schedule --add`, 미리보기 보고서 |
| [wt-dashboard-builder](wt-dashboard-builder.md) | 화면·움직임 구현 | `wt-dashboard-ui`, `wt-feature-module`, `animate` | 코드 변경 |
| [wt-dashboard-reviewer](wt-dashboard-reviewer.md) | 화면 검수 (읽기 전용) | `web-design-guidelines`, `review-animations` | 통과·보류 |
| [wt-batch-ops](wt-batch-ops.md) | 예약 수집·분석 배치 진단 | `wt-market-batch-ops` | 원천별 상태표 |
| [wt-privacy-reviewer](wt-privacy-reviewer.md) | 커밋 전 개인정보 검수 (읽기 전용) | `wt-privacy-guard` | 통과·멈춤 |
| [wt-skill-scout](wt-skill-scout.md) | 외부 스킬 탐색 (설치는 승인 뒤) | `find-skills`, `wt-external-skills` | 후보 목록 |

분석 담당 여섯의 관점과 재검토 조건은 [agents/personas.py](../personas.py)가 원본이다. 그 파일을 고치면 같은 커밋에서 해당 정의서를 고친다(`tests/test_agent_roster.py`가 역할 이름을 대조한다).

## 일의 흐름

- **투자 질문**: `wt-manager`가 분야를 고른다 → 담당이 분야 보고서를 게시한다 → 매니저가 보고서 ID를 인용해 종합한다. 가설은 `wt-thesis-keeper`, 일정은 `wt-catalyst-calendar`.
- **화면 변경**: `wt-dashboard-builder` → `wt-dashboard-reviewer` → `wt-privacy-reviewer` → 커밋.
- **수집 장애**: `wt-batch-ops` → (코드를 고쳤으면) `wt-privacy-reviewer` → 커밋.

어느 흐름이든 접수·검증·인계는 [wt-session-workflow](../skills/wt-session-workflow/SKILL.md)를 따른다. 작업 하나에 원장 접수 하나이고, 에이전트를 여럿 써도 선점한 세션이 접수·마감을 맡는다.

## 모든 에이전트의 공통 한계

- 봇 시작, 실주문, 주문 취소, 거래 권한 추가를 하지 않는다. 투자 결정은 사용자가 한다.
- 보유 종목·수량·금액·비중, 키, 계좌번호, 대시보드 토큰 주소는 출력·보고서·인계 기록·다른 에이전트에게 주는 프롬프트에 싣지 않는다.
- 외부 스킬과 저장소 규칙이 부딪치면 저장소 규칙이 맞다. 외부 스킬이 설치돼 있지 않으면 정의서의 "하는 일"만으로 진행한다.

## 각 도구에 연결하기

```sh
scripts/maintenance/install_agent_roster.sh            # ~/.claude/agents 에 링크로 연결
scripts/maintenance/install_agent_roster.sh --remove   # 이 스크립트가 만든 연결만 해제
```

Claude Code는 연결한 뒤 새 세션에서 에이전트를 찾는다. 서브에이전트 폴더가 없는 도구는 `AGENTS.md`의 "에이전트 명부" 절을 따라 이 폴더의 파일을 직접 읽는다.

## 외부 스킬

정의서가 가리키는 외부 스킬은 저장소에 들어 있지 않다. 2026-12-05에 Claude 앱 계정 스킬로 전달했다. Mac의 다른 도구에서도 쓰려면 사용자가 `whale_tracking` **밖**의 폴더에서 설치한다.

| 스킬 | 출처 | 쓰는 에이전트 |
| --- | --- | --- |
| `find-skills` | `vercel-labs/skills` | wt-skill-scout |
| `thesis-tracker`, `catalyst-calendar` | `anthropics/financial-services` | wt-thesis-keeper, wt-catalyst-calendar |
| `web-design-guidelines` | `vercel-labs/agent-skills` | wt-dashboard-reviewer |
| `animate`, `review-animations` | `emilkowalski/skills` | wt-dashboard-builder, wt-dashboard-reviewer |

Mac의 Claude Code에 넣는 명령이다. 2026-12-05에 아래 커밋의 모든 파일(마크다운뿐, 스크립트 없음)을 읽었고, 임시 홈 폴더에서 같은 명령으로 설치해 원본과 같은지 확인했다. CLI 판과 스킬 커밋을 고정했다. `npx … update`는 고정을 풀므로 사용자 확인 없이 실행하지 않는다.

```zsh
mkdir -p ~/agent-tools && cd ~/agent-tools     # whale_tracking 안에서 실행하지 않는다
node --version                                  # v22.20 이상
ls ~/.claude/skills 2>/dev/null                 # 같은 이름이 있으면 덮어쓴다
export DISABLE_TELEMETRY=1 DO_NOT_TRACK=1
SK='skills@1.10.1'
npx -y $SK add vercel-labs/skills@71e158fd4abf3aa2f1c9d51d06e83d74a1cfa862 --skill find-skills -g -a claude-code -y
npx -y $SK add anthropics/financial-services@18162e3e891fc005e5e44523e392e73a1a202da8 --skill thesis-tracker --skill catalyst-calendar -g -a claude-code -y
npx -y $SK add vercel-labs/agent-skills@5a37a6329fbad3666c3207392a6a7c0110e92efb --skill web-design-guidelines -g -a claude-code -y
npx -y $SK add emilkowalski/skills@f2a50de0df80919bea4a498af1c7d2b38bce5ebf --skill animate --skill review-animations -g -a claude-code -y
npx -y $SK ls -g
# 되돌리기: npx -y $SK remove -g -a claude-code -y find-skills thesis-tracker catalyst-calendar web-design-guidelines animate review-animations
```

- `review-animations`는 자동으로 불리지 않는다. Claude Code에서 `/review-animations`로 부른다.
- `find-skills` 본문은 바로 설치(`-y`)를 권하지만 이 저장소에서는 검색·추천에만 쓰고 설치는 사용자 승인 뒤에 한다.
- `thesis-tracker`·`catalyst-calendar`의 포지션·매매 칸은 쓰지 않는다. 보유 종목을 넣지 않는다.

k-skill은 [wt-external-skills](../skills/wt-external-skills/SKILL.md)를 따른다.

## 고칠 때

- 새 에이전트는 `agents/roster/wt-<이름>.md`로 만들고 이 표, `AGENTS.md`, `agents/FILE_MAP.csv`에 등록한다.
- 정의서에는 "먼저 읽을 것", "하는 일", "하지 않는 것", "결과" 절이 있어야 한다.
- 정의서에 보유 종목·금액·토큰 주소·키를 적지 않는다. 저장소는 공개다.
