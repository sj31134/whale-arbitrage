"""Cloudflare Access 로그인 토큰(RS256 JWT) 검증. 표준 라이브러리만 쓴다.

공개 주소로 들어온 요청은 Cloudflare가 붙인 이메일 헤더가 아니라 서명된 토큰으로만 확인한다.
서명, 발급자, 대상 앱(AUD), 유효 시간을 모두 맞춰야 하고 하나라도 어긋나면 거부한다.
"""

import base64
import hashlib
import hmac
import json
import re
import threading
import time
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

TEAM = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.cloudflareaccess\.com")
AUDIENCE = re.compile(r"[0-9a-f]{32,128}")
HEADER = "Cf-Access-Jwt-Assertion"
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
MAX_TOKEN = 8192
SKEW = 60
REFRESH = 6 * 3600
RETRY = 60


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch_keys(url):
    """팀 도메인의 공개 서명 키 목록을 받는다. 프록시와 리다이렉트는 따르지 않는다."""
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    with opener.open(Request(url, headers={"User-Agent": "whale-tracking/1.0 access key check"}), timeout=5) as response:
        raw = response.read(200_001)
    if len(raw) > 200_000:
        raise ValueError("키 목록 크기")
    return raw


def _decode(part):
    if not part or not re.fullmatch(r"[A-Za-z0-9_-]+", part):
        raise ValueError("토큰 형식")
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def parse_keys(raw):
    """JWKS에서 2048비트 이상, 지수 65537인 RSA 서명 키만 고른다."""
    keys = {}
    for item in json.loads(raw).get("keys", []):
        try:
            if item.get("kty") != "RSA" or item.get("alg", "RS256") != "RS256" or item.get("use", "sig") != "sig":
                continue
            kid = item["kid"]
            n = int.from_bytes(_decode(item["n"]), "big")
            e = int.from_bytes(_decode(item["e"]), "big")
        except (KeyError, TypeError, ValueError):
            continue
        if isinstance(kid, str) and 0 < len(kid) <= 128 and n.bit_length() >= 2048 and e == 65537:
            keys[kid] = (n, e)
    return keys


def rsa_verify(key, signed, signature):
    """RSASSA-PKCS1-v1_5(SHA-256). 기대하는 인코딩 전체를 만들어 통째로 비교한다."""
    n, e = key
    size = (n.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    value = int.from_bytes(signature, "big")
    if value >= n:
        return False
    digest = hashlib.sha256(signed).digest()
    padding = size - 3 - len(SHA256_PREFIX) - len(digest)
    expected = b"\x00\x01" + b"\xff" * padding + b"\x00" + SHA256_PREFIX + digest
    return hmac.compare_digest(pow(value, e, n).to_bytes(size, "big"), expected)


def verify(token, key_for, *, issuer, audience, now=None):
    """토큰이 유효하면 로그인 이메일(소문자)을, 아니면 None을 돌려준다."""
    now = time.time() if now is None else now
    try:
        if not isinstance(token, str) or len(token) > MAX_TOKEN or token.count(".") != 2:
            return None
        head, body, sign = token.split(".")
        header = json.loads(_decode(head))
        if not isinstance(header, dict) or header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            return None
        key = key_for(header["kid"])
        if key is None or not rsa_verify(key, f"{head}.{body}".encode(), _decode(sign)):
            return None
        claims = json.loads(_decode(body))
        if not isinstance(claims, dict) or claims.get("iss") != issuer:
            return None
        aud = claims.get("aud")
        if audience not in (aud if isinstance(aud, list) else [aud]):
            return None
        exp, nbf, iat = claims.get("exp"), claims.get("nbf"), claims.get("iat")
        if type(exp) is not int or now >= exp:
            return None
        if any(stamp is not None and (type(stamp) is not int or stamp > now + SKEW) for stamp in (nbf, iat)):
            return None
        email = claims.get("email")
        if claims.get("type", "app") != "app" or not isinstance(email, str) or not email:
            return None
        return email.strip().casefold()
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


class KeySet:
    """팀 도메인의 서명 키를 받아 기억한다. 받지 못하면 검증은 실패한다(열어 주지 않는다)."""

    def __init__(self, team):
        if not TEAM.fullmatch(team):
            raise ValueError("팀 도메인")
        self.issuer = "https://" + team
        self.url = self.issuer + "/cdn-cgi/access/certs"
        self.keys, self.fetched, self.lock = {}, 0.0, threading.Lock()

    def key_for(self, kid, now=None):
        now = time.time() if now is None else now
        with self.lock:
            age = now - self.fetched
            if not self.fetched or age > REFRESH or (kid not in self.keys and age > RETRY):
                self.fetched = now
                try:
                    fresh = parse_keys(fetch_keys(self.url))
                    if fresh:
                        self.keys = fresh
                except Exception:
                    pass
            return self.keys.get(kid)
