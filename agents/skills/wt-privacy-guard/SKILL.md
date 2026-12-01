---
name: wt-privacy-guard
description: whale_tracking의 개인 계좌 자료를 다룰 때의 금지·허용 규칙과 안전한 점검 방법. 키, 계좌번호, 잔고, 보유 종목·수량·금액·비중, 대시보드 토큰 주소가 채팅·로그·명령 출력·Git에 나가지 않게 한다. .local 폴더, 원장, 대시보드 주소, 배치 기록을 읽거나 출력하기 전에 읽는다.
---

# 개인 자료 보호

저장소(`sj31134/whale-arbitrage`)는 공개다. 에이전트의 입력·출력은 사용자 Mac 밖으로 나간다. 그래서 개인 자료는 **로컬 코드 안에서만** 처리하고 에이전트는 상태와 건수만 본다.

## 절대 내보내지 않는 것

- 키·토큰·비밀번호, 계좌번호, 잔고 원본
- 실제 보유 종목명·수량·금액·비중 (`agent-view`, `portfolio-review` 출력 포함)
- 대시보드 토큰 주소(`http://127.0.0.1:<포트>/<64자>/…`, 사설망 주소 포함)와 그 QR
- 위 내용을 담은 화면 캡처

채팅, 명령 표준출력, 커밋, WORK.md·README 요약, 다른 에이전트에게 주는 프롬프트 모두 해당한다. 사용자가 붙여 넣으려 하면 붙이지 말라고 알린다.

## 하지 않는 것

- `private_accounts/.local/credentials.env`를 열지 않는다. 키는 사용자가 직접 넣는다(`read -s` 또는 편집기).
- 공개 수집기에 보유 목록을 인자로 넘기지 않는다. 시장 전체를 받아 온 뒤 로컬에서 대조한다. 새 수집 코드가 회사·종목 지정 값을 받으면 이 규칙이 깨진다.
- `remote-access --qr`, `--copy`를 에이전트가 실행해 출력을 받지 않는다. 사용자가 자기 터미널에서 실행한다.
- 봇 시작, 실주문, 주문 취소, 거래 권한 추가를 하지 않는다. 투자 판단을 대신 내리지 않는다.

## 안전하게 점검하는 방법

`.local`의 JSON·SQLite를 봐야 할 때는 **필드를 골라** 읽는다. 파일 전체를 `cat`하지 않는다.

```python
# 배치 기록: 원천 이름과 상태 문자열, 건수만
import json, collections
d = json.load(open("market_batch_KR_2026-12-01.json")); r = d[max(d)]
print(collections.Counter(r["screens"].values()), r["errors"], r["filings"])
```

- 읽어도 되는 것: `market_slots_*`, `market_batch_*`(공개 원천 상태), `market_*_tick.json`, `dashboard_endpoint.json`의 `port`, `remote_access_log.json`(사유만 있음), 파일 이름·크기·수정시각.
- 값의 종류와 길이만 볼 것: 식별 키 파일, 북마크(`*.webloc`). 주소가 필요하면 코드 안에서만 쓰고 포트·경로 길이만 출력한다.
- 열지 않는 것: 원장 엑셀·CSV, `account_marks.sqlite3`의 행, `portfolio_*`, `credentials.env`.
- 주소로 요청을 보내야 하면 명령 인자 대신 표준 입력으로 넘기고(`curl -K -`) 본문은 버리고 상태 코드만 출력한다.

## 보유 종목이 필요한 분석

보유 종목을 대상으로 하는 계산은 **건수만 출력하는 로컬 명령**으로 만든다. 결과(종목 이름, 수치)는 로컬 보고서와 가설 원장에 쓰고 사용자는 대시보드에서 본다. `holding-ideas --register`가 그 예다. 에이전트가 종목 이름을 받아 외부 검색으로 분석하는 방식은 쓰지 않는다. 사용자가 그런 분석을 원하면 종목이 에이전트와 검색 원천에 드러난다는 점을 먼저 알리고 명시적으로 허락받는다.

Mac 쪽 원격 셸(리눅스 VM)에서 `.local`의 SQLite를 읽으면 대시보드가 쓰는 중인 파일이라 "database disk image is malformed"가 나올 수 있다. 실제 손상이 아닐 수 있으니 Mac 터미널에서 `PRAGMA quick_check`로 확인하고, 원격 셸에서는 SQLite에 쓰는 명령을 돌리지 않는다.

## 시험과 미리보기

- 시험은 `tmp_path`에 만든 가짜 엑셀·DB·키만 쓴다. 실계좌 동기화나 실거래 봇을 돌리지 않는다.
- 화면 미리보기는 가짜 원장으로 띄운다(`wt-dashboard-ui`). 실제 화면을 캡처해 채팅이나 저장소에 넣지 않는다.

## 커밋 전 확인

```sh
git status --short            # .local, *.xlsx, *.csv 원장, .env, "Claude outputs/" 가 없어야 한다
git diff --cached | grep -nE "[0-9a-f]{64}|ts\.net/[A-Za-z0-9]|BEGIN .*PRIVATE KEY" && echo "멈춤: 비밀 의심"
```

## 알려진 미결

`agents/manager/WORK.md`의 2026-11-26~30 항목에 다른 에이전트가 적은 포트폴리오 수치가 공개 이력에 남아 있다. 지우려면 이력 재작성(강제 푸시)이 필요하므로 사용자 결정 없이는 손대지 않는다. 같은 종류의 기록을 새로 만들지 않는다.
