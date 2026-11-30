import base64
import hashlib
import http.client
import json
import random
import threading

import pytest

from private_accounts import access_token as at, view

TEAM = "example-team.cloudflareaccess.com"
ISS = "https://" + TEAM
AUD = "a" * 64
HOST = "dash.example.com"
ME = "me@example.com"
NOW = 1_800_000_000


def _prime(rng, bits):
    while True:
        n = rng.getrandbits(bits) | (1 << (bits - 1)) | 1
        if all(n % p for p in (3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37)) and all(pow(a, n - 1, n) == 1 for a in (2, 3, 5, 7)):
            return n


def _key(bits, seed):
    rng = random.Random(seed)  # 시험 전용 키. 실제 비밀이 아니다.
    while True:
        p, q = _prime(rng, bits // 2), _prime(rng, bits // 2)
        n, phi = p * q, (p - 1) * (q - 1)
        if p != q and n.bit_length() == bits and phi % 65537:
            return n, pow(65537, -1, phi)


@pytest.fixture(scope="module")
def rsa():
    return _key(2048, 20261201)


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def jwk(n, kid="k1"):
    return dict(kid=kid, kty="RSA", alg="RS256", use="sig", n=b64(n.to_bytes((n.bit_length() + 7) // 8, "big")), e="AQAB")


def token(key, claims=None, header=None, **changes):
    n, d = key
    head = b64(json.dumps(header or dict(alg="RS256", kid="k1", typ="JWT")).encode())
    body = dict(aud=[AUD], email=ME, exp=NOW + 600, iat=NOW - 5, nbf=NOW - 5, iss=ISS, type="app", sub="x")
    body.update(claims or {})
    body.update(changes)
    payload = b64(json.dumps(body).encode())
    signed = f"{head}.{payload}".encode()
    size = (n.bit_length() + 7) // 8
    digest = hashlib.sha256(signed).digest()
    em = b"\x00\x01" + b"\xff" * (size - 3 - len(at.SHA256_PREFIX) - 32) + b"\x00" + at.SHA256_PREFIX + digest
    return f"{head}.{payload}.{b64(pow(int.from_bytes(em, 'big'), d, n).to_bytes(size, 'big'))}"


def check(tok, keys, **kw):
    return at.verify(tok, keys.get, issuer=kw.get("issuer", ISS), audience=kw.get("audience", AUD), now=kw.get("now", NOW))


def test_valid_token_returns_the_email_and_every_mismatch_is_refused(rsa):
    keys = at.parse_keys(json.dumps(dict(keys=[jwk(rsa[0])])))
    good = token(rsa)
    assert check(good, keys) == ME
    assert check(token(rsa, email="Me@Example.com"), keys) == ME
    assert check(good, keys, audience="b" * 64) is None
    assert check(good, keys, issuer="https://other.cloudflareaccess.com") is None
    assert check(good, keys, now=NOW + 600) is None
    assert check(token(rsa, nbf=NOW + 3600), keys) is None
    assert check(token(rsa, exp="soon"), keys) is None
    assert check(token(rsa, type="org"), keys) is None
    assert check(token(rsa, email=""), keys) is None
    assert check(good, {}) is None
    assert check(token(rsa, aud=AUD), keys) == ME


def test_tampering_wrong_algorithm_and_malformed_tokens_are_refused(rsa):
    keys = at.parse_keys(json.dumps(dict(keys=[jwk(rsa[0])])))
    head, body, sign = token(rsa).split(".")
    forged = b64(json.dumps(dict(aud=[AUD], email="thief@example.com", exp=NOW + 600, iss=ISS, type="app")).encode())
    assert check(f"{head}.{forged}.{sign}", keys) is None
    assert check(f"{head}.{body}.{sign[:-2]}AA", keys) is None
    assert check(f"{head}.{body}.", keys) is None
    assert check(f"{head}.{body}", keys) is None
    assert check(token(rsa, header=dict(alg="none", kid="k1")), keys) is None
    assert check(token(rsa, header=dict(alg="HS256", kid="k1")), keys) is None
    assert check(token(rsa, header=dict(alg="RS256")), keys) is None
    assert check("a.b.c" + "x" * at.MAX_TOKEN, keys) is None
    assert check(None, keys) is None and check("not a token", keys) is None


def test_only_strong_rs256_keys_are_accepted():
    weak = _key(1024, 7)
    listed = [jwk(weak[0], "weak"), dict(kid="ec", kty="EC"), dict(kid="bad", kty="RSA", n="!!", e="AQAB"),
              dict(jwk(weak[0], "e3"), e="Aw")]
    assert at.parse_keys(json.dumps(dict(keys=listed))) == {}
    assert at.parse_keys(json.dumps(dict(public_certs=[]))) == {}


def test_key_set_caches_refetches_for_unknown_ids_slowly_and_fails_closed(rsa, monkeypatch):
    calls = []

    def fetch(url):
        calls.append(url)
        if len(calls) == 2:
            raise OSError("down")
        return json.dumps(dict(keys=[jwk(rsa[0])])).encode()

    monkeypatch.setattr(at, "fetch_keys", fetch)
    keys = at.KeySet(TEAM)
    assert keys.key_for("k1", now=1000) and keys.key_for("k1", now=1001) and len(calls) == 1
    assert calls[0] == ISS + "/cdn-cgi/access/certs"
    assert keys.key_for("new", now=1010) is None and len(calls) == 1
    assert keys.key_for("new", now=1100) is None and len(calls) == 2
    assert keys.key_for("k1", now=1101) is not None
    with pytest.raises(ValueError):
        at.KeySet("evil.example.com")
    monkeypatch.setattr(at, "fetch_keys", lambda url: (_ for _ in ()).throw(OSError("down")))
    assert at.KeySet(TEAM).key_for("k1", now=5) is None


def test_public_address_needs_a_signed_token_not_just_an_email_header(rsa, tmp_path, monkeypatch):
    monkeypatch.setattr(at, "fetch_keys", lambda url: json.dumps(dict(keys=[jwk(rsa[0])])).encode())
    monkeypatch.setattr(at.time, "time", lambda: NOW)
    package = tmp_path.resolve() / "project" / "private_accounts"
    package.mkdir(parents=True)
    (package / ".local").mkdir(mode=0o700)
    config = package / ".local" / view.REMOTE_FILE
    config.write_text(json.dumps(dict(mode="cloudflare_access", host=HOST, team=TEAM, audience=AUD, identities=[ME])))
    config.chmod(0o600)
    server, url = view.server(tmp_path.resolve() / "private", port=0, package=package)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    path = "/" + url.split("/", 3)[3] + "/live.js"

    def ask(headers):
        con = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        con.putrequest("GET", path, skip_host=True)
        for name, value in [("Host", HOST), ("Cf-Ray", "1"), *headers]:
            con.putheader(name, value)
        con.endheaders()
        status = con.getresponse().status
        con.close()
        return status

    try:
        assert ask([(at.HEADER, token(rsa))]) == 200
        assert ask([("Cf-Access-Authenticated-User-Email", ME)]) == 404
        assert ask([(at.HEADER, token(rsa, email="other@example.com"))]) == 404
        assert ask([(at.HEADER, token(rsa, exp=NOW - 1))]) == 404
        assert ask([(at.HEADER, token(rsa)), (at.HEADER, token(rsa))]) == 404
        assert ask([("Tailscale-User-Login", ME)]) == 404
    finally:
        server.shutdown()


@pytest.mark.parametrize("change", [dict(team="evil.example.com"), dict(audience="short"), dict(extra=1), dict(mode="other")])
def test_incomplete_public_settings_keep_remote_access_off(tmp_path, change):
    package = tmp_path.resolve() / "private_accounts"
    package.mkdir()
    (package / ".local").mkdir(mode=0o700)
    doc = dict(mode="cloudflare_access", host=HOST, team=TEAM, audience=AUD, identities=[ME])
    doc.update(change)
    (package / ".local" / view.REMOTE_FILE).write_text(json.dumps(doc))
    (package / ".local" / view.REMOTE_FILE).chmod(0o600)
    assert view.remote_gate(package) is None
