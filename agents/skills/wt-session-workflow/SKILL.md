---
name: wt-session-workflow
description: whale_tracking 저장소에서 분석·구현 작업을 시작하고 마감하는 절차. 작업 접수(work register/claim/verify), Python 실행 환경, 시험, FILE_MAP, 커밋·푸시, WORK.md 인계 기록. 이 저장소에서 코드를 고치거나 다른 에이전트에게서 작업을 이어받을 때 먼저 읽는다.
---

# whale_tracking 작업 시작과 마감

이 저장소는 Codex·Claude·Cowork·Antigravity가 함께 쓴다. 다른 도구가 Git과 문서만 보고 이어받을 수 있게 남기는 것이 목표다. 개인 자료 규칙은 `wt-privacy-guard`를 함께 따른다.

## 1. 시작 전에 읽을 것

1. `AGENTS.md` (운영 지침, 호환 경로, 검증 명령)
2. `agents/manager/WORK.md`의 마지막 날짜 항목 3~5개 (직전 세션이 남긴 미완료·주의)
3. `git log --oneline -15`와 `git status` (미커밋 변경이 있으면 누구 것인지 WORK.md에서 확인하고, 모르면 건드리지 않고 사용자에게 묻는다)

## 2. 작업 접수 (기본 worktree에서)

```sh
PY=/usr/bin/python3            # Mac. /opt/anaconda3/bin/python3 은 쓰지 않는다
$PY -m private_accounts work session                      # 로컬 세션 ID 발급 (한 세션에 한 번)
$PY -m private_accounts work register '계좌 최신성 감사' --development \
    --as-of <지금 KST ISO 시각, 미래 불가> --day KR=<완료 거래일> --day US=<완료 거래일> \
    --write <고칠 기존 파일> --write <…>
$PY -m private_accounts work claim <work-id> --tool <Codex|Claude|Cowork|Antigravity> --session <세션 ID>
# … 작업 …
$PY -m private_accounts work verify <work-id> --session <세션 ID>   # 담당 회귀시험을 직접 돌린다. 수 분 걸림
```

- 요청 문구는 접수 분류에 쓰인다. 코드 변경은 `계좌 최신성 감사`(audit) 또는 SMA 구현 문구로만 접수된다.
- `--write`에는 **이미 있는 파일**만 넣을 수 있고 경로는 `private_accounts/`, `agents/`, `tests/`로 시작해야 한다. `agents/FILE_MAP.csv`, `agents/FILE_TREE.md`와 새 파일은 넣을 수 없다. 넣으면 "파일 담당 또는 허용 쓰기 범위" 오류가 난다.
- `--as-of`가 현재보다 뒤면 거부된다. `TZ=Asia/Seoul date +%Y-%m-%dT%H:%M:00+09:00`로 만든다.
- 출력 JSON은 길다. `"상태"` 줄만 확인한다(`queued` → `running` → `done`).

## 3. 구현 중 규칙

- 파일을 추가·이동하면 `agents/FILE_MAP.csv`에 `shared,<경로>,,shared`(또는 담당에 맞는 값) 한 줄을 넣고 `$PY scripts/maintenance/check_agent_layout.py --write-tree`를 실행한다.
- 호환 경로(`app/`, `trading_bot/`, `scripts/subprojects/{arbitrage,risk_ai}/`, `data/`, `.agents/skills/`, `requirements.txt`, `runtime.txt`)는 사용자 사전 승인 없이 바꾸지 않는다.
- 봇 시작, 실주문, 주문 취소, 거래 권한 추가는 하지 않는다.
- 새 기능을 넣는 순서는 `wt-feature-module`, 화면은 `wt-dashboard-ui`를 본다.

## 4. 검증

```sh
$PY scripts/maintenance/check_agent_layout.py
$PY -m pytest -q tests
$PY -m pytest -q branch/investor_agent/tests     # 투자 실행기를 건드렸을 때
$PY -m pytest -q trading_bot/tests               # 거래 모듈을 건드렸을 때
git diff --check
```

실행 환경에 streamlit·plotly가 없으면 `tests/test_deployment.py`의 import 시험 2개만 실패한다. 그 밖의 실패는 직접 원인을 본다. 건너뛴 시험과 실패한 시험, 실제 Mac에서 확인하지 못한 것을 구분해 보고한다.

## 5. 커밋과 푸시

- 기능 단위로 커밋한다. 메시지에 무엇을 왜 바꿨는지 쓴다. 저자는 직전 커밋과 같게 둔다(`--author="$(git log -1 --format='%an <%ae>')"`).
- 스테이징 목록에 개인 입력, 키, 빌드 산출물, `Claude outputs/` 폴더가 없는지 본다. 저장소는 **공개**다.
- `origin/main`으로의 일반(fast-forward) 푸시는 사용자가 상시 허용했다. 강제 푸시, 이력 재작성, 파괴적 Git 명령은 매번 사용자 확인을 받는다.
- 다른 환경에서 개발했다면 Mac 작업 폴더에서 `git fetch origin main && git merge --ff-only origin/main` 후 `git status`가 깨끗한지 확인하고 `work verify`로 마감한다.

## 6. 인계 기록

`agents/manager/WORK.md` 끝에 `### YYYY-MM-DD · 제목 (도구 이름)` 항목을 추가한다. 다음을 적는다.

- 작업 원장 ID
- 사실(관측한 것)과 원인, 바뀐 것, **하지 않은 것**, 검증 범위, 남은 일
- 실행 환경의 제약과 확인하지 못한 가정

보유 종목·수량·금액·비중, 토큰 주소, 키는 요약으로도 적지 않는다. 구조·명령·판정 기준이 바뀌면 같은 커밋에서 해당 README도 고친다.

## 흔한 실수

- `private_accounts/__main__.py`의 `run()` 안에서 모듈 수준 이름과 같은 이름을 `from . import x`로 다시 가져오면 함수 전체에서 지역 변수가 되어 다른 명령이 `UnboundLocalError`로 죽는다. 별칭(`as _x`)으로 가져온다.
- 구버전 git(2.36 미만)에서는 `work` 명령이 쓰는 `git worktree list --porcelain -z`가 실패한다. 줄바꿈을 NUL로 바꿔 주는 래퍼를 PATH 앞에 둔다.
- Claude 데스크톱 앱은 채팅으로 보낸 파일을 작업 폴더의 `Claude outputs/`에 저장한다. 추적되지 않고 무시 목록에도 없으니 커밋 전에 지운다.
