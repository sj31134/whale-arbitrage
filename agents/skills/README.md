# 프로젝트 스킬

이 저장소를 다루는 에이전트(Codex·Claude·Cowork·Antigravity 등)가 작업 종류별로 먼저 읽는 절차서다. 원본은 여기 하나이고 Git으로 공유된다. 형식은 각 도구가 쓰는 `SKILL.md`(머리말의 `name`, `description` + 본문)와 같다.

| 스킬 | 읽을 때 |
| --- | --- |
| [wt-session-workflow](wt-session-workflow/SKILL.md) | 이 저장소에서 작업을 시작·마감할 때 (항상) |
| [wt-privacy-guard](wt-privacy-guard/SKILL.md) | `.local`, 원장, 대시보드 주소, 배치 기록을 읽거나 출력하기 전 (항상) |
| [wt-feature-module](wt-feature-module/SKILL.md) | 패널·명령·수집 기능을 새로 넣을 때 |
| [wt-dashboard-ui](wt-dashboard-ui/SKILL.md) | 화면 디자인·레이아웃을 바꿀 때 |
| [wt-remote-access](wt-remote-access/SKILL.md) | 다른 기기 접속 문제, 원격 접속 코드 |
| [wt-market-batch-ops](wt-market-batch-ops/SKILL.md) | 예약 수집·분석 배치 운영과 진단 |
| [wt-external-skills](wt-external-skills/SKILL.md) | 외부 k-skill로 공개 자료를 찾아 보고서를 쓸 때 |

투자 분석 자체의 원칙은 `.agents/skills/investor-principles`와 `.agents/skills/real-estate-subagent`에 있다(호환 경로, 변경 시 사전 승인).

누가 어떤 스킬을 쓰는지는 [에이전트 명부](../roster/README.md)에 있다.

## 각 도구에 연결하기

스킬을 자동으로 찾는 도구에는 한 번 연결해 둔다. 원본을 가리키는 링크라서 `git pull`만 하면 최신이 된다.

```sh
scripts/maintenance/install_agent_skills.sh           # 링크로 연결
scripts/maintenance/install_agent_skills.sh --copy    # 링크를 따라가지 못하는 도구용 복사 (pull 뒤 다시 실행)
scripts/maintenance/install_agent_skills.sh --remove  # 연결 해제
```

연결하지 않아도 `AGENTS.md`의 "프로젝트 스킬" 절이 이 폴더를 가리키므로, `AGENTS.md`를 읽는 도구는 파일을 직접 열어 쓸 수 있다.

## 고칠 때

- 절차가 바뀌면 같은 커밋에서 해당 스킬을 고친다. README·WORK.md와 어긋나면 사실을 확인해 둘 다 맞춘다.
- 스킬에 보유 종목·금액·토큰 주소·키를 적지 않는다. 저장소는 공개다.
- 새 스킬은 `agents/skills/<이름>/SKILL.md`로 만들고 이 표, `AGENTS.md`, `agents/FILE_MAP.csv`에 등록한다.
