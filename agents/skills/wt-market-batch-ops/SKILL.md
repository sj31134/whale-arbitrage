---
name: wt-market-batch-ops
description: whale_tracking의 한국·미국 공개시장 예약 수집·분석 배치를 운영하고 진단하는 방법. 회차 시각, 실행 주체 3종(대시보드·launchd·독립 수집기), 종료 코드 판정, 기록 파일 읽는 법, 알려진 원천 문제, 수동 실행. 예약 배치가 안 돌았거나 '일부 미완료'가 뜨거나 수집 원천을 고칠 때 읽는다.
---

# 예약 수집·분석 배치

## 구조

- 회차(KST): 국내 08:00, 11:30, 16:00 / 미국 06:30, 21:00 (06:30은 미국장 마감이 겨울 06:00·여름 05:00 KST라서. 2026-12-03 이전에는 05:00이라 겨울에는 전전일 자료였다) (`market_schedule.SLOTS`)
- 한 회차 = 수집(시세, 시장 표본, 매크로, 분석 원천, 공개 변수, 공시, 공개 이벤트, 금리·VIX, 일봉) → 분석 12단계(미국장 표본, 계좌 평가, 시장·계좌 대조, 공시 성과, 보유 복기, 전략, 발굴, 역발상, 선발, 공개 이벤트 전략, 위험, 일일 검토). `market_batch.refresh()` → `market_analysis.run()`
- 실행 주체는 셋이고 같은 회차 기록을 읽어 한 번만 처리한다.

| 주체 | 어디서 도나 | 특징 |
| --- | --- | --- |
| `dashboard` | `dashboard --open`으로 띄운 서버 안 | 터미널에서 시작해 네트워크·문서 폴더 접근 가능. **이것만 켜져 있으면 충분하다** |
| `launchd` | 로그인 서비스가 매분 호출 | macOS가 백그라운드의 문서 폴더 접근을 막으면 종료 코드 1로 즉시 끝난다. 로그: `~/Library/Logs/whale_tracking/market-collection.log` |
| `standalone` | 설치기가 띄우는 보조 프로세스 | 네트워크가 막힌 에이전트 환경에서 띄우면 아무것도 못 받는다. 지금은 환율 한 건을 먼저 받아 보고 실패하면 회차를 기록하지 않는다 |
| `cli` | `scripts/maintenance/market_update.command KR --force` (또는 US), 화면의 "지금 수집·분석" | 정각에서 15분이 지나면 예약 회차와 별도 기록 |

## 전체 업데이트 (단추 하나로 전부)

- 매니저 홈 맨 위 **전체 업데이트** = `python3 -m private_accounts full-update`. 단계: 코드 반영(`origin/main` 빨리감기만) → 거래소 잔고 API → 메리츠 예수금 API → 국내 → 미국(`fresh=True`, 재사용 창 없이 다시 수집) → 경보 → 공시. 구현 `private_accounts/full_update.py`, 기록 `.local/full_update.json`(단계 상태·건수만).
- 서버는 코드 반영만 하고 나머지는 `full-update --child` 새 프로세스로 돈다. 코드가 바뀌었으면 끝난 뒤 `dashboard_launcher.ensure_running`으로 새 버전 서버로 교체한다. **코드를 고친 뒤 사용자가 `dashboard --open`을 잊어도 단추 한 번이면 반영된다.**
- 대시보드 예약 회차는 끝난 뒤 `full_update.after_slot`(계좌 API·경보)을 붙여 돈다. 결과는 `full_update.json`의 `scheduled`.
- 진단: 단계가 "건너뜀"이면 설정 대기(키 없음, 작업 중 변경)이고 "실패"면 원인 클래스 이름이 detail에 있다.

국내·미국 배치는 한 번에 하나만 돈다(`market_schedule.serial`, `.local/market_batch_all.lock`). 동시에 돌면 같은 일봉 DB를 써서 SQLite 잠금 오류가 난다.

## 진단 순서

모두 `private_accounts/.local/`에 있다. 원천 이름과 상태 문자열만 읽는다(`wt-privacy-guard`).

1. **회차가 돌았나**: `market_slots_{KR,US}_<날짜>.json` → 회차 시각별 시도 목록. `owner`, `state`, `exit_code`, `received_public_data`, `retryable`, `batch_started`
2. **무엇이 미완료인가**: `market_batch_{KR,US}_<날짜>.json` → `batch_started`와 같은 키의 기록. `errors`, `quotes`, `screens`, `macro_fetch`, `analysts`, `variables`, `filings`, `market_events`, `event_benchmark`, `token_spread`, `history`, `analysis.stages`
3. **누가 살아 있나**: `/usr/bin/python3 -m private_accounts.market_launchd status`, `market_standalone_worker.json`(PID, 갱신 시각), `market_launchd_tick.json`(없으면 launchd가 한 번도 못 돈 것), `market_offline.json`(네트워크 없음 확인 기록)
4. **수동 실행**: `market_manual_run.json`

```python
import json, collections
d = json.load(open("market_batch_KR_2026-12-01.json")); r = d[max(d)]
for sec in ("quotes", "screens", "macro_fetch", "analysts", "variables"):
    print(sec, dict(collections.Counter(r[sec].values())))
print(r["errors"], r["filings"], r["token_spread"], {k: v["status"] for k, v in r["analysis"]["stages"].items()})
```

보유분 공시 신호는 회차의 DART RSS 수신 뒤 Mac에서 계산한다. 신호가 미확인이면 마지막 위험 공시 수집 성공 시각(36시간 이내), 최신 시도 상태, 국내 발행사 대조 가능 여부를 확인한다. 공개 RSS에는 보유 정보를 전달하지 않는다. 점검 출력에는 일치 접수 건수만 남긴다.

공개 이벤트는 SEC 제출 목록, 미 하원 보도자료, Nasdaq·NYSE 공식 페이지를 수집한다. 원천별 수신과 전략 분석 단계는 배치 기록에서 확인한다. 상세 원문과 200일선 대조는 매니저의 공개 이벤트 영역에서 확인한다.

## 종료 코드 (0 완료 / 2 일부 미완료)

미완료로 **세지 않는** 것: 키·연락처를 넣지 않은 원천(`DART_API_KEY`, `X_BEARER_TOKEN`, `SEC_USER_AGENT`, `KRX_AUTH_KEY`), 기준일이 지난 로컬 원천, 입력·이력 부족으로 '일부 자료'인 분석, 최신 배치에 넘긴 분석(`blocked · newer_batch`).
미완료로 **세는** 것: 연결 실패·시간 초과·형식 오류, `errors`에 든 단계 예외, 분석의 `error`와 선행 자료 대기.

화면의 **자동 수집·분석** 칸이 미수신 원천을 "키·연락처 필요 / 연결 실패 / 로컬 자료 갱신 필요 / 그 밖"으로 묶어 보여 준다(`market_panel.failure_reasons`).

## 증상별 원인 (실제로 겪은 것)

| 증상 | 원인 | 조치 |
| --- | --- | --- |
| `standalone`만 기록되고 `received_public_data: false`, 화면 표본 전부 연결 실패 | 네트워크 없는 환경에서 띄운 보조 프로세스 | 프로세스 명령줄이 `private_accounts.market_launchd supervise`인지 확인한 뒤 사용자가 종료. 대시보드를 켜 둔다 |
| launchd 등록은 있는데 `market_launchd_tick.json` 없음, 최근 종료 1 | 백그라운드의 문서 폴더 접근 차단(추정) | 로그 마지막 줄 확인. `Operation not permitted`면 대시보드 상시 실행으로 운영하거나 사용자가 전체 디스크 접근 권한을 판단 |
| 재설치가 "다른 구성으로 등록" 거부 | 예전 등록의 경로 대소문자(`Github`/`GitHub`)·설치 위치 차이 | 현재 코드는 같은 프로젝트의 예전 등록을 내리고 다시 올린다 |
| `errors: {"history": "OperationalError"}`, 분석 전부 `newer_batch` | 두 시장 배치 동시 실행 | `serial` 잠금으로 해결됨. 잠금을 우회하는 호출을 만들지 않는다 |
| FRED 여러 건 `원천 응답 시간 초과` | 7초 제한 + 동시 요청 | FRED만 20초, 오늘 받은 값 6시간 재사용 |
| 미국 섹터 ETF 일부 `원천 형식·자료 확인 필요` | Yahoo 일봉의 마지막 종가가 null | 정규장 종료 후 메타 가격으로 보완(`market_anomalies._fill_closed_bar`), `close_note` 표시 |
| `프로그램 KOSPI/KOSDAQ` `프로그램 일별 표 수신 실패` | 옛 원천(stock.minemelon.com) 연결 불가, 네이버 예전 주소 410 | 2026-12-05부터 한경 마켓 화면(`market_anomalies.PROGRAM_HANKYUNG`, Nuxt 초기 상태)을 먼저 읽고 확인되지 않은 시장만 minemelon으로 다시 시도한다. 상태는 마지막으로 시도한 원천의 것이다. 한경에서 `형식 미확인`이 나오면 페이지 구조가 바뀐 것이다. 재배포 금지 조건이 있어 값은 개인 화면에만 둔다 |
| 국내 회차 `program_flow.errors` 2, 홈 수급 칸 `원천 재확인`, 마감 집계(`close`) 미저장 | 장 종료 뒤 한경 지수 원문의 체결시각(`chetime`)이 `888100` 같은 종료 표지로 바뀌어 시각 파싱 예외(2026-12-08 16:00) | `4350cde`부터 종료 표지면 네이버 지수의 같은 날 마감 시각을 관측시각으로 쓴다. 지수 마감 원문은 다음 개장(09:00) 때 바뀌므로 그 전에 `program_flow.refresh`로 다시 받는다. 고친 코드는 대시보드 서버를 다시 띄워야 회차에 반영된다 |
| 화면에 "일부 미완료"인데 08:00에 자료는 들어옴 | 상태 코드 2는 실패가 아니라 일부 원천 미수신 | 사유 묶음을 본다 |

금리·VIX(`rates` 단계, `private_accounts/rates.py`, `.local/public_rates.json`)는 완료 판정에 넣지 않는다. 실패하면 화면 사유 묶음에 "미 재무부 금리", "FRED 금리", "Cboe VIX"로 나온다. 미 재무부는 2026년에 주소 체계를 바꿨다. 예전 `daily-treasury-rates.csv/<연도>/all`과 `pages/xml`은 404이고 `daily-treasury-rate-archives/par-yield-curve-rates-<연도>.csv`가 응답한다. Cboe는 `cdn.cboe.com`이 `cdn-api.cboe.com`으로 넘긴다(수집기는 넘김을 따라가지 않으므로 새 주소를 직접 쓴다).

## 원천을 고치거나 바꿀 때

- 공개 수집기는 완료 거래일만 입력으로 받는다. 보유 목록·종목 지정 인자를 추가하지 않는다.
- 실패 시 마지막 성공값을 보존하고, 성공 시각과 시도 시각을 따로 남긴다. 실패한 재시도가 성공 값을 가리지 않게 한다.
- 원천이 주는 값을 보완·대체하면 행에 표지를 남긴다(`close_note`처럼). 장중 값을 종가처럼 저장하지 않는다.
- 새 원천은 기존 원천과 같은 날짜·같은 항목으로 숫자를 대조한 뒤에 넣고, 대조 범위를 WORK.md에 적는다.
- 재시도 판정(`market_schedule._retryable`)과 완료 판정(`market_batch.report`)은 다른 것이다. 한쪽을 바꿀 때 다른 쪽 시험도 본다.
- 시험: `tests/test_market_batch.py`, `test_market_schedule.py`, `test_market_launchd.py`, `test_market_review.py`.

## 에이전트가 하지 않는 것

실행 중인 수집 프로세스 종료, LaunchAgent 설치·제거, 시스템 권한 변경, 키 입력. 모두 사용자가 Mac 터미널·시스템 설정에서 한다. 에이전트는 명령과 확인 방법을 준다. 에이전트 작업 환경에서 배치를 돌려 회차를 소모하지 않는다(네트워크가 없으면 실패 기록만 남는다).

국내 수급 관찰은 국내 회차와 전체 업데이트의 스캔 뒤에 실행한다. 배치의 `program_flow.matched`는 대상일에 수급과 마감 집계 또는 참고 시세 표본이 함께 있는 시장 수이고 `errors`는 원천 오류 건수다. 기준일 표가 아직 게시되지 않으면 정상 대기, 원천 연결·형식 오류는 일부 미완료다. 홈에서 시장별 시각·표본 기준을 확인한다. 원문은 한경 마켓 지수·프로그램 일별표와 한국주식데이터 날짜별 시세 목록이다. 날짜가 다른 두 원천을 합치지 않는다. 장중 지수 현재값을 마감으로 기록하지 않는다. CSV 참고 표본은 경보 순위에서 제외한다.
