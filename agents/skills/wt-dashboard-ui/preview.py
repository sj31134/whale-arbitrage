"""가짜 원장으로 대시보드를 띄운다. 실제 계좌 자료는 읽지 않는다.

사용: /usr/bin/python3 agents/skills/wt-dashboard-ui/preview.py [저장소 경로]
      출력된 주소를 브라우저 도구(Playwright MCP, agent-browser 등)로 연다. Ctrl+C 로 끝낸다.
화면: <주소>의 /desk/manager 를 /portfolio /accounts /research /hold-replay /quant /strategies
      /discover /contrarian /tournament /risks /desk/equities /desk/crypto 로 바꿔 본다.
주의: 기관 이름은 store.PROVIDERS에 있는 것만, 파일은 0600·폴더는 0700이어야 서버가 읽는다.
"""
import os
import pathlib
import shutil
import sys
import tempfile

repo = pathlib.Path(sys.argv[1]).expanduser().resolve() if len(sys.argv) > 1 else pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(repo))
from openpyxl import Workbook  # noqa: E402
from private_accounts import local_sources, view  # noqa: E402

tmp = pathlib.Path(tempfile.mkdtemp(prefix="wt-demo-")).resolve()
root = tmp / "project"
package = root / "private_accounts"
package.mkdir(parents=True)
book = Workbook()
sheet = book.active
sheet.append(local_sources.FIELDS)
ROWS = [
    ("한국투자증권", "IRP", "시험 반도체 ETF", 12, 1840000, '"₩"#,##0', 0.084),
    ("한국투자증권", "IRP", "시험 채권 ETF", 40, 2210000, '"₩"#,##0', -0.012),
    ("한국투자증권", "IRP", "시험 현금", 1, 650000, '"₩"#,##0', 0.0),
    ("한국투자증권", "ISA", "시험 배당주", 25, 1320000, '"₩"#,##0', 0.031),
    ("한국투자증권", "ISA", "시험 미국지수", 8, 2400, '"US$"#,##0', 0.152),
    ("나무증권", "위탁", "시험 성장주", 5, 910000, '"₩"#,##0', -0.207),
    ("바이낸스", "현물", "TEST", 1.5, 3100, '"US$"#,##0', 0.41),
    ("업비트", "현물", "DEMO", 300, 480000, '"₩"#,##0', -0.063),
]
for provider, account, name, qty, value, fmt, rate in ROWS:
    sheet.append([provider, account, name, -3, rate, qty, value, None, None])
    sheet.cell(sheet.max_row, 5).number_format = "0%"
    sheet.cell(sheet.max_row, 7).number_format = fmt
book.save(package / "accounts_stocks.xlsx")
(root / ".env").write_text("market_api_key=market-only\n")
for path in (package / "accounts_stocks.xlsx", root / ".env"):
    os.chmod(path, 0o600)
for folder in (root, package):
    os.chmod(folder, 0o700)

server, url = view.server(tmp / "private", port=0, package=package)
print("가짜 데이터 미리보기 주소:", url, flush=True)
try:
    server.serve_forever()
except KeyboardInterrupt:
    pass
finally:
    server.server_close()
    shutil.rmtree(tmp, ignore_errors=True)
