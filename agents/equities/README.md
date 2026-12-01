# 주식

보유 기업의 이익·현금흐름과 ETF 편입 중복을 점검한다. 신규 후보는 공시와 현재 가격을 대조해 기대수익, 하방과 가설 철회 조건을 제시한다. [공통 투자 지침과 정보 범주](../INVESTMENT_MANDATE.md)

[10개 정보 애널리스트](../../data/analysts/README.md)의 종목 근거와 공통 변수를 함께 받으려면 아래 조회 명령에 `--signals`를 추가한다. 로컬 보유분 조회는 `python3 -m private_accounts portfolio-review equities`를 사용한다.

일반 주식 분석은 하나의 투자 실행기가 시장별 스크리너를 선택해 후보를 평가한다.

| 시장 | 투자 CLI 옵션 | 구현 |
| --- | --- | --- |
| 미국 | `--universe us_equities` | [미국 주식 스크리너](screeners/us_equity_screener.py) |
| 한국 | `--universe kr_equities` | [한국 주식 스크리너](screeners/kr_equity_screener.py) |
| 일본 | `--universe jp_equities` | [일본 주식 스크리너](screeners/jp_equity_screener.py) |
| 중국 | `--universe cn_equities` | [중국 주식 스크리너](screeners/cn_equity_screener.py) |

옵션은 [투자 CLI](../../branch/investor_agent/main.py)에서 선택한다. 미국 주식 후보의 단기 수급과 가격 변곡점은 [미국 소형·고베타 주식 분야](../us_small_cap_high_beta/)에서 다룬다.

## 국내·미국 상장 종목 이동평균 검증

국내 일봉에서 시가·고가·저가·종가는 한 거래소·한 거래일·한 원천 단위로 사용한다. ETN 시장 전체의 과거 일봉은 이용 권한을 갖춘 KRX Open API로 수집한다. 개별 공개 정규장 종가가 다른 원천의 네 가격과 모두 일치하면 해당 종목·거래일만 채운다. 일반 주식의 공개 CSV는 한국주식데이터가 가공한 금융위원회·KRX의 전 영업일 확정 시세이며, 거래장·코드·실제 기준일·양의 거래량을 대조한다. 분석 기간의 결측 거래일은 그대로 남긴다. [수집 상태와 원천 범위](../../private_accounts/README.md#한국미국-공개시장-예약-수집) · [시세 파일의 기준일과 조건](https://aikstockdata.com/downloads/history)

저장소 루트에서 `python3 -m private_accounts.equity_screen --help`로 실행 인자를 확인한다. `--as-of`는 시간대가 있는 공개 시세 수집 기준시각, `--kr-day`와 `--us-day`는 각 시장의 마지막 완료 거래일이다. `--actions`에 공개 연구 DB를 지정하면 해당 원천에 기록된 분할·병합일이 분석 기간에 있는 종목을 별도로 보류한다. 사건 원장이 없는 종목은 가격 단절 검사만 적용된다. 배당·현금 이자·상장폐지 종목의 누락은 별도로 검토한다.

결과 경로를 `private_accounts/.local/equity_screens/YYYYMMDDTHHMMSS.sqlite3`로 지정하면 완료된 결과가 인증된 퀀트 화면에 표시된다. 시각은 실제 실행의 KST 시각으로 바꿔 사용한다. 시장별 합계, 공개 종목 검색, 현재 선택한 보유 종목과의 로컬 대조를 지원한다. 결과 DB는 종목별 입력·원천·비용·입력 해시와 마지막 63일의 116개 이동평균 성과를 저장한다.

## 아침 브리핑 (R1)

평일 국내 08:00 회차 뒤에 밤사이 시장 배경을 주식 분석실 보고서로 올린다. 사용자가 요청할 때 에이전트가 수동으로 실행한다. 조사 절차와 제약은 [wt-external-skills](../skills/wt-external-skills/SKILL.md)의 `multi-asset-morning-briefing`을 따른다.

- **제목**은 `아침 브리핑 YYYY-MM-DD`로 시작한다. 홈의 "오늘 확인할 일"이 이 제목과 오늘 기준시각으로 게시 여부를 판정한다.
- **담는 것**: 미국 주요 지수 종가와 주도 업종, 미 국채 2년·10년 금리와 기울기, 달러·유가·금·변동성, 직전 국내장 마감(지수·수급), 향후 5거래일의 공개 일정. 각 항목에 원문 주소와 기준시각을 붙인다.
- **담지 않는 것**: 보유 종목, 계좌 수치, 매매 권유. 시장 전체와 공개 정보만 쓴다.
- **원천이 어긋나면** 다수가 일치하는 값을 쓰고, 어긋난 원천과 차이를 `downside`에 적는다. 받지 못한 항목은 추정하지 않고 빈칸 사유를 적는다.
- **판정**은 `관찰`을 기본으로 한다. 근거가 없으면 `판단 보류`.
- 매니저 종합 보고서는 분야 보고서 ID를 인용해야 게시되므로 브리핑은 주식 분석실에 올리고, 매니저가 종합할 때 이 ID를 `inputs`에 넣는다.

```sh
/usr/bin/python3 -m private_accounts publish-report equities < briefing.json   # briefing.json은 저장소 밖에 두고 게시 후 지운다
```

## 금리 점검 (R4)과 사건 영향 (R3)

둘 다 주식 분석실에 올리고 매니저가 종합할 때 인용한다. 조사 절차는 [wt-external-skills](../skills/wt-external-skills/SKILL.md)의 `government-bond-analysis`, `market-event-impact`.

- **금리 점검**(주 1회 또는 큰 변동 뒤): 제목 `금리 점검 YYYY-MM-DD`. 수치는 수집기가 받은 미 재무부 값(`python3 -m private_accounts rates --refresh`)을 쓰고 FRED 대조 결과를 함께 적는다. 2년·10년 수준, 20거래일 변화, 기울기, VIX, 앞으로의 공개 일정을 담는다. 한국 금리는 한국은행 키가 없으면 "받지 못함"으로 적는다.
- **사건 영향**(정례 발표나 돌발 사건 뒤): 제목 `사건 영향 YYYY-MM-DD: …`. 사건의 수치와 예상치, 전후 금리·지수의 공식 수치, 보도가 드는 원인을 적는다. 원인별 기여를 나눌 근거가 없으면 그렇게 쓴다. 가설 등록(`research-register`)은 사용자가 정한 뒤에 한다.
- 확인한 일정은 `python3 -m private_accounts schedule --add`로 넣는다. 공식 일정표에서 날짜를 직접 확인한 것만 넣고, 보도로 확인한 것은 제목에 그렇게 적는다.

## 이 폴더의 파일

[이동평균 검증 결과와 전진검증 표본](memos/2026-11-24-sma-study.md) · [전체 메모](memos/) · [스크리너](screeners/)

보호 경로와 공용 저장소에 있는 담당 파일은 [전체 분류표](../FILE_MAP.csv)의 `owner=equities`로 찾을 수 있다.

## 공개 전략 관리

인증된 대시보드 **전략 관리**에서 규칙, 버전, 논문·공시, 계산 표본, 보류 사유, 비용 두 배 결과와 실행 이력을 확인한다. 가격 규칙은 `trend-252`(12개월 추세), `trend-vote`(3·6·12개월 추세 합의), `variance-cap`(대칭 변동성 노출 축소 · 1단계 방어), `downside-cap`(하방 변동성 노출 축소 · 2단계 회복·집중) 네 가지를 운영하며, 상단에 2단계 시장 레짐 가이드, 3단 자본배분 바구니·IPS 리스크 헌장, **한국·미국 장전 vs 장마감 실전 복기 표 및 누적 투자 오답노트 원장(`#mistake-notes`, 사용자 직접 기록 포함)**, 1997~2026년 4대 매크로 위기(`1997~1999`, `2006~2008`, `2017~2019`, `2023~2026`) 실증 백테스트 비교 막대를 함께 표시한다. 가격 규칙의 일시정지는 다음 실험부터 적용한다. 공시 관찰을 일시정지하면 종목별 대조에서 제외하며 원문 기록은 조회할 수 있다. **퀀트 연구**에서 선택한 종목과의 대조(21일 실현변동성, 대칭·하방 변동성캡 권장 비중, 60일선 추세 위치 포함)는 Mac 안에서 처리한다. [조사 근거와 최초 실험](memos/2026-11-24-strategy-evidence.md)

```sh
python3 -m private_accounts strategies list
python3 -m private_accounts strategies run
python3 -m private_accounts strategies history variance-cap
python3 -m private_accounts strategies history downside-cap
python3 -m private_accounts strategies evidence berkshire --as-of 2026-11-16T16:00:03-05:00
python3 -m private_accounts discover --refresh
```

**신규 대장주 발굴(`/discover`)**은 보유 목록 입력 없이 국내·미국 상장 후보의 공개 수급·일봉 상대강도·컨센서스/공시·SNS 관심도·환율/연준 흐름·유엔 안보 지정학 변수를 100점 만점으로 일별 추적하며, 개인 보유분 제외 대조는 Mac 화면 렌더링 시점에만 수행한다.

`daily-review`와 수동 재계산은 최신 완료된 공개 시세 실험과 같은 시각표의 독립 종가 검증을 읽는다. 새 검증본이 없으면 마지막 결과와 시장 마감일을 유지한다. 새 원문을 검토한 담당은 `strategies import-event` 표준입력에 `strategy, effective, available, url, items`를 넣는다. 날짜·공개시각·HTTPS 원문은 문자열, `items`는 해당 기준일에 원문에서 확인한 공개 발행인 표본의 전체 목록이다. 같은 기준일의 정정은 실제 정정 공개시각에 새 버전으로 추가한다. 13F는 분기 말과 SEC 접수시각, PTR은 거래일과 실제 공개 확인시각을 구분한다. 가격 규칙은 전략 명세 및 검증된 계산 코드를 추가하고 버전을 올린다.

## 가치평가와 홀드 복기

역발상 후보는 주식 담당이 원문에서 전사한 희석 EPS와 독립 비교배수로 평가한다. 검토를 마친 공개 보고서의 원문·확인시각·통화·유효기간을 종가 시점과 대조한다. 코어와 역발상의 적격 후보는 각각 기록한다. 보유 판단을 복기할 때는 당시 보고서의 근거 표지, 저장된 경보와 판단 후 검증 일봉의 판본을 연결한다. [입력 규격과 복기](../../private_accounts/README.md#당시-보유-판단과-이후-가격-경로-복기)

공개 사례 6개사의 안건과 부결 공시는 `filing_pilot_2026.json`에 있다. 공시일은 인용 문서의 발행일이다. 정정·재공시는 최초 캠페인 발표일과 다를 수 있다. 결과를 알고 선정한 소표본의 시장 대비 성과는 탐색 자료로 사용한다. 종목별 가설에는 지출 주체, 계약·정책 변화, 현금 회수 및 주당가치에 이르는 경로를 적고 점검일의 실제 관측과 유지·재검토·철회 사유를 별도 기록한다.

국내 보통주 과거 시세는 한국주식데이터가 재배포한 종목별 파일에서도 보완한다. 먼저 같은 배포처의 전시장 CSV에서 거래일·종목·시장을 확인하고, 종목별 파일의 같은 날 시가·고가·저가·종가가 모두 일치하는지 검사한다. 양의 거래량이 있는 완료일만 원문 URL별로 저장한다. 이 표 대조는 한 배포처 내부의 정합성 검사이며, 원거래소의 별도 수신 여부와 전체 기간의 누락은 따로 점검한다.
