"""Public quotes, native exchange balance readers and the read-only Meritz deposit API."""
import json
import os
import platform
import subprocess
import sys
import tempfile
from decimal import Decimal, localcontext
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, build_opener

from .store import ROOT, holding, number

READER = ROOT / ".local-build/account-reader"
SOURCE = Path(__file__).resolve().parent / "native/AccountReader.swift"
TICKERS = {"upbit": "https://api.upbit.com/v1/ticker/all?quote_currencies=KRW",
           "binance": "https://api.binance.com/api/v3/ticker/price"}


def build_reader():
    if platform.system() != "Darwin":
        raise ValueError("키체인 수집기는 macOS에서 빌드하세요.")
    READER.parent.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=READER.parent) as temp:
        exe = Path(temp) / READER.name
        subprocess.run(["/usr/bin/swiftc", "-parse-as-library", "-O", "-module-cache-path",
                        str(Path(temp) / "modules"), str(SOURCE), "-o", str(exe)], check=True)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--identifier",
                        "local.whale-tracking.account-reader", str(exe)], check=True)
        exe.chmod(0o700)
        os.replace(exe, READER)


def native(action, provider, alias, credentials=None):
    if not READER.is_file():
        raise ValueError("먼저 python3 -m private_accounts build 를 실행하세요.")
    payload = None
    if action == "connect-env":
        # Detect an older binary before handing any key material to it.
        check = subprocess.run([str(READER), "--supports-env"], capture_output=True, env={"PATH": "/usr/bin:/bin"})
        if check.returncode != 0 or check.stdout.strip() != b"1":
            raise ValueError("환경파일 등록을 사용하려면 먼저 수집기를 새 버전으로 빌드하세요.")
        payload = json.dumps(credentials).encode("utf-8")
    proc = subprocess.run([str(READER), action, provider, alias], check=True,
                          input=payload, stdout=subprocess.PIPE, env={"PATH": "/usr/bin:/bin"})
    if action == "sync":
        return json.loads(proc.stdout)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_prices(provider):
    with build_opener(NoRedirect()).open(TICKERS[provider], timeout=12) as response:
        data = response.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("시세 응답이 너무 큽니다.")
    quotes = json.loads(data, parse_float=Decimal, parse_int=Decimal)
    prices = {}
    for row in quotes:
        if provider == "upbit" and row["market"].startswith("KRW-"):
            prices[row["market"][4:]] = number(row["trade_price"])
        elif provider == "binance" and row["symbol"].endswith("USDT"):
            prices[row["symbol"][:-4]] = number(row["price"])
    return prices


def sync_rows(provider, alias):
    balances = native("sync", provider, alias)
    try:
        prices = public_prices(provider)
    except (ValueError, TypeError, KeyError, OSError, HTTPError, URLError):
        print("공개 시세를 받지 못해 시세가 필요한 평가액은 비워 둡니다.", file=sys.stderr)
        prices = {}
    currency = "KRW" if provider == "upbit" else "USDT"
    prices[currency] = Decimal(1)
    with localcontext() as ctx:
        ctx.prec = 100
        rows = []
        for row in balances:
            symbol = row["symbol"]
            quantity = number(row["free"]) + number(row["locked"])
            price = prices.get(symbol)
            value = quantity * price if price is not None and price > 0 else None
            rows.append(holding(symbol, quantity, currency, value))
        return rows


def meritz_deposit(pair):
    """Fetch only today's KRW deposit for the account bound to this app key."""
    import socket
    import uuid
    from urllib.parse import urlencode
    from urllib.request import ProxyHandler, Request

    base = "https://openapi.imeritz.com:9443"
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def read(request):
        try:
            with opener.open(request, timeout=15) as response:
                payload = response.read(65537)
            if len(payload) > 65536:
                raise ValueError
            data = json.loads(payload)
            if not isinstance(data, dict):
                raise ValueError
            return data
        except HTTPError as exc:
            raise ValueError(f"메리츠 인증·조회 거절 (HTTP {exc.code})") from None
        except URLError as exc:
            reason = "DNS 실패" if isinstance(exc.reason, socket.gaierror) else "연결 실패"
            raise ValueError(f"메리츠 API {reason}") from None
        except (OSError, ValueError):
            raise ValueError("메리츠 응답 확인 실패") from None

    auth = urlencode(dict(grant_type="client_credentials", client_id=pair["key"],
                          client_secret=pair["secret"], scope="login")).encode("ascii")
    token = read(Request(base + "/oauth2/token", data=auth)).get("access_token")
    if not isinstance(token, str) or not token or not all(33 <= ord(c) <= 126 for c in token):
        raise ValueError("메리츠 접근토큰 발급 실패")
    reply = read(Request(base + "/accounts/v1/me/deposit", headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json; charset=utf-8",
        "mac_address": f"{uuid.getnode():012X}"}))
    return meritz_deposit_value(reply)


def meritz_deposit_value(reply):
    data = reply.get("data")
    value = data.get("tfam") if isinstance(data, dict) else None
    if (reply.get("rsp_cd") != "5766" or reply.get("tr_cont") != "0"
            or type(value) is not int or not 0 <= value < 10**19):
        raise ValueError("메리츠 원화 예수금 확인 실패 · 이전 관측 유지")
    return Decimal(value)


def sync_meritz_deposit(package):
    from datetime import datetime, timezone
    from . import local_sources

    _, accounts = local_sources.workbook_accounts(package / "accounts_stocks.xlsx")
    groups = local_sources.credential_groups(package / ".local/credentials.env")
    matches = []
    for prefix, pair in groups.items():
        if local_sources.PROVIDER_NAMES.get(prefix.partition("_")[0]) != "meritz":
            continue
        if local_sources.fields_ready(pair):
            for key in local_sources.bindings(accounts, {prefix: pair}):
                matches.append((key, pair))
    if len(matches) != 1:
        raise ValueError("메리츠 조회 키와 원장 계좌의 단일 연결을 확인하세요.")
    (provider, alias), pair = matches[0]
    amount = meritz_deposit(pair)
    received = datetime.now(timezone.utc)
    local_sources.save_cash_observation(package, (provider, alias, "KRW"), amount, received, received)
