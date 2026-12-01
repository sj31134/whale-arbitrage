---
name: wt-remote-access
description: whale_tracking 대시보드를 다른 기기(아이패드 등)에서 여는 구성과 문제 해결. Tailscale Serve 사설망 관문, Cloudflare Access 방식, remote_access.json, remote-access 명령, 404·502 증상별 원인. 다른 기기 접속이 안 되거나 원격 접속 코드를 고칠 때 읽는다.
---

# 다른 기기에서 대시보드 열기

서버는 항상 `127.0.0.1`에서만 듣는다. 같은 Mac의 Tailscale Serve가 사설망(tailnet) 요청을 넘겨주고, 대시보드는 세 가지가 모두 맞을 때만 받는다. 하나라도 틀리면 404이고 화면은 사유를 구분해 보여 주지 않는다.

1. Host가 설정한 주소와 같다
2. `Tailscale-User-Login` 헤더가 정확히 한 개이고 허용 목록에 있다
3. 경로가 64자 토큰 주소다

## 구성 (사용자가 Mac에서 한다)

```sh
/usr/bin/python3 -m private_accounts remote-access        # 상태, 포트, 연결 명령, 최근 거부 사유
tailscale serve --bg <포트>                                # 포트는 위 명령이 알려 준다 (18765~18767)
```

`private_accounts/.local/remote_access.json` (권한 600):

```json
{"host": "<기기>.<tailnet>.ts.net", "identities": ["<Tailscale 로그인>"]}
```

주소 옮기기: `remote-access --qr`(터미널 QR) 또는 `--copy`(Mac 클립보드). **에이전트는 이 두 명령을 실행하지 않는다.** 출력이 곧 토큰 주소다.

## 증상별 원인

| 증상 | 원인 | 확인 |
| --- | --- | --- |
| 대시보드의 404 안내 화면 | 토큰 경로 없이 주소만 넣음(가장 흔함) | `remote-access`의 최근 거부 기록이 "토큰 주소가 다름" |
| 404, 거부 기록 "허용 목록에 없는 로그인" | `identities` 값이 다름 | GitHub 가입 계정은 `이름@github` 꼴. `.com`을 붙이지 않는다 |
| 404, "설정이 꺼져 있음" | 설정 파일 없음·권한이 600 아님·형식 오류 | `remote-access` 첫 줄의 상태 설명 |
| 404, 거부 기록 자체가 없음 | 서버가 원격 코드 이전 판 | `dashboard --open`으로 새 판 적용 |
| 502 또는 연결 안 됨 | Serve가 다른 포트로 연결됨, 서버 꺼짐, Mac 잠듦 | `tailscale serve status`의 포트와 `remote-access`의 포트 비교 |
| `tailscale: command not found` | App Store판 | `/Applications/Tailscale.app/Contents/MacOS/Tailscale serve …` |
| 저장 단추가 403 | 화면이 오래됨 또는 Origin 불일치 | 새로 고침. Origin은 `https://<설정한 주소>`만 받는다 |

에이전트가 직접 볼 때는 Mac에서 사설망 주소로 요청해 **상태 코드만** 본다(토큰 경로는 코드 안에서 북마크 파일로부터 읽고 출력하지 않는다). 토큰 경로 200, 주소만 404면 서버와 관문은 정상이다.

## 다른 기기에서 되는 것과 안 되는 것

화면 보기, 부분 갱신, 모든 제출 단추(지금 수집·분석, 다시 계산, 예수금 입력, 가설 등록 등)는 된다. Mac 브라우저를 여는 `/start`만 막혀 있다. 서버 시작·새 판 적용, 키가 필요한 명령, Mac 알림, 보고서 게시, 작업 원장은 Mac 터미널에서만 된다. 계산과 저장은 모두 Mac에서 일어나므로 Mac이 꺼지면 열리지 않는다.

## 코드 위치

- `view.py`: `remote_settings()`·`_gate()`(설정 검증), `Handler.local()`·`remote_refusal()`·`remote()`·`refuse()`·`allowed()`, `current_gate()`(파일이 바뀌면 다시 읽음), `note_refusal()`
- `access_token.py`: Cloudflare Access JWT(RS256) 검증. 표준 라이브러리만 사용
- `qr_code.py`, `dashboard_launcher.remote_entry()`
- 시험: `tests/test_remote_access.py`, `tests/test_access_token.py`, `tests/test_qr_code.py`

## 고칠 때 지킬 것

- 판정을 느슨하게 만들지 않는다. 프록시 흔적(`X-Forwarded-*`, `Cf-*`, `Tailscale-*`)이 하나라도 있으면 로컬 요청이 아니다.
- 로그인이 확인됐다고 토큰 없이 열어 주는 편의 기능(`/` 자동 이동)을 넣지 않는다. 같은 Mac의 다른 계정이 헤더를 꾸며 루프백으로 요청할 수 있다.
- 거부 기록에 요청 주소·토큰을 적지 않는다. 응답 화면에 사유를 구분해 내보내지 않는다.
- 설정 파일 오류는 원격 접속만 끄고 서버는 계속 뜨게 한다.
- `tailscale funnel`(인터넷 공개)은 쓰지 않는다. 공개 주소가 필요하면 Cloudflare Tunnel + Access 방식(`mode: cloudflare_access`, README의 "공개 주소로 보기")을 쓰되 도메인이 있어야 하고 화면 내용이 중간 사업자를 평문으로 지난다는 점을 사용자에게 먼저 알린다.

Tailscale Serve는 Host를 원래 주소 그대로 넘긴다(2026-12-01 실제 확인). 코드는 Host가 `127.0.0.1:<포트>`로 바뀌고 `X-Forwarded-Host`가 설정 주소인 경우도 받는다.
