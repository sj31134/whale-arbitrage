import http.client
import json
import threading

import pytest

from private_accounts import view

HOST = "mac.example-tailnet.ts.net"
ME = "me@example.com"


def start(tmp_path, config=None):
    package = tmp_path.resolve() / "project" / "private_accounts"
    package.mkdir(parents=True)
    (package / ".local").mkdir(mode=0o700)
    if config is not None:
        path = package / ".local" / view.REMOTE_FILE
        path.write_text(json.dumps(config))
        path.chmod(0o600)
    server, url = view.server(tmp_path.resolve() / "private", port=0, package=package)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, url.split("/", 3)[3]


def ask(server, path, headers, method="GET", body=None):
    con = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    con.putrequest(method, path, skip_host=True)
    for name, value in headers:
        con.putheader(name, value)
    if body is not None:
        con.putheader("Content-Length", str(len(body)))
    con.endheaders(body)
    res = con.getresponse()
    data = res.read().decode(errors="replace")
    con.close()
    return res.status, data


def via_proxy(host=HOST, login=ME):
    return [("Host", host), ("X-Forwarded-For", "100.64.0.2"), ("X-Forwarded-Proto", "https"), ("Tailscale-User-Login", login)]


@pytest.mark.parametrize("config", [
    {}, {"host": HOST}, {"host": HOST, "identities": []}, {"host": "127.0.0.1", "identities": [ME]},
    {"host": "localhost", "identities": [ME]}, {"host": "Mac.TS.net", "identities": [ME]},
    {"host": HOST, "identities": ["not-an-address"]}, {"host": HOST + ":443", "identities": [ME]}, [HOST, ME],
])
def test_incomplete_or_local_looking_settings_keep_remote_access_off(tmp_path, config):
    package = tmp_path.resolve() / "private_accounts"
    package.mkdir()
    (package / ".local").mkdir(mode=0o700)
    (package / ".local" / view.REMOTE_FILE).write_text(json.dumps(config))
    (package / ".local" / view.REMOTE_FILE).chmod(0o600)
    assert view.remote_gate(package) is None


def test_without_settings_only_this_mac_can_open_the_token_address(tmp_path):
    server, token = start(tmp_path)
    try:
        local = [("Host", f"127.0.0.1:{server.server_port}")]
        assert ask(server, f"/{token}/live.js", local)[0] == 200
        assert ask(server, f"/{token}/live.js", via_proxy())[0] == 404
        assert ask(server, f"/{token}/live.js", local + [("X-Forwarded-For", "203.0.113.9")])[0] == 404
    finally:
        server.shutdown()


def test_remote_needs_named_host_one_allowed_login_and_the_token(tmp_path):
    server, token = start(tmp_path, {"host": HOST, "identities": [ME.upper()]})
    try:
        path = f"/{token}/live.js"
        assert ask(server, path, via_proxy())[0] == 200
        rewritten = [("Host", f"127.0.0.1:{server.server_port}"), ("X-Forwarded-Host", HOST), ("Tailscale-User-Login", ME)]
        assert ask(server, path, rewritten)[0] == 200
        assert ask(server, path, via_proxy(login="someone@else.example"))[0] == 404
        assert ask(server, path, via_proxy(host="evil.example.com"))[0] == 404
        assert ask(server, path, [("Host", HOST), ("X-Forwarded-For", "100.64.0.2")])[0] == 404
        assert ask(server, path, via_proxy() + [("Tailscale-User-Login", "someone@else.example")])[0] == 404
        assert ask(server, "/wrong-token/live.js", via_proxy())[0] == 404
        assert ask(server, "/start", via_proxy())[0] == 404
    finally:
        server.shutdown()


def test_remote_form_posts_must_come_from_the_named_https_origin(tmp_path):
    server, token = start(tmp_path, {"host": HOST, "identities": [ME]})
    try:
        form = [("Content-Type", "application/x-www-form-urlencoded")]
        body = b"csrf=wrong"
        local_origin = via_proxy() + form + [("Origin", f"http://127.0.0.1:{server.server_port}")]
        status, text = ask(server, f"/{token}/manage", local_origin, "POST", body)
        assert status == 403 and "다시 제출" in text
        status, text = ask(server, f"/{token}/manage", via_proxy() + form + [("Origin", "https://" + HOST)], "POST", body)
        assert "사설망 주소로 연 화면" not in text and status != 200
    finally:
        server.shutdown()


def test_broken_settings_file_turns_remote_off_without_stopping_the_dashboard(tmp_path):
    package = tmp_path.resolve() / "private_accounts"
    package.mkdir()
    (package / ".local").mkdir(mode=0o700)
    path = package / ".local" / view.REMOTE_FILE
    assert view.remote_settings(package) == (None, "꺼짐 · 설정 파일 없음")
    path.write_text(json.dumps({"host": HOST, "identities": [ME]}))
    path.chmod(0o644)
    gate, why = view.remote_settings(package)
    assert gate is None and "읽지 못함" in why and "0600" in why
    path.chmod(0o600)
    gate, why = view.remote_settings(package)
    assert gate["host"] == HOST and why == f"켜짐 · Tailscale · https://{HOST} · 허용 로그인 1개"
    path.write_text("{not json")
    assert view.remote_settings(package)[0] is None
    path.write_text(json.dumps({"host": HOST, "identities": ["sj@github"]}))
    assert view.remote_gate(package)["people"] == {"sj@github"}
    server, _ = view.server(tmp_path.resolve() / "private", port=0, package=package)
    server.server_close()


def test_settings_changes_apply_without_restarting_the_server(tmp_path):
    server, token = start(tmp_path)
    try:
        path = f"/{token}/live.js"
        config = tmp_path.resolve() / "project" / "private_accounts" / ".local" / view.REMOTE_FILE
        assert ask(server, path, via_proxy())[0] == 404
        config.write_text(json.dumps({"host": HOST, "identities": [ME]}))
        config.chmod(0o600)
        assert ask(server, path, via_proxy())[0] == 200
        config.write_text(json.dumps({"host": HOST, "identities": ["other@example.com"]}))
        assert ask(server, path, via_proxy())[0] == 404
        config.unlink()
        assert ask(server, path, via_proxy())[0] == 404
        assert ask(server, path, [("Host", f"127.0.0.1:{server.server_port}")])[0] == 200
    finally:
        server.shutdown()


def test_refused_remote_requests_leave_a_reason_but_never_the_address(tmp_path):
    server, token = start(tmp_path, {"host": HOST, "identities": [ME]})
    package = tmp_path.resolve() / "project" / "private_accounts"
    try:
        status, page = ask(server, "/", via_proxy())
        assert status == 404 and "remote-access --qr" in page
        assert ask(server, f"/{token}/live.js", via_proxy(login="Other@Example.com"))[0] == 404
        assert ask(server, f"/{token}/live.js", via_proxy(host="evil.example.com"))[0] == 404
        assert ask(server, "/favicon.ico", via_proxy())[0] == 404
        # 이 Mac에서 주소를 잘못 넣은 요청과 통과한 요청은 적지 않는다.
        local = ask(server, "/nope", [("Host", f"127.0.0.1:{server.server_port}")])
        assert local[0] == 404 and "remote-access" not in local[1]
        assert ask(server, f"/{token}/live.js", via_proxy())[0] == 200
    finally:
        server.shutdown()
    rows = view.remote_refusals(package)
    assert [row["reason"] for row in rows] == [
        "관문은 통과했으나 토큰 주소가 다름", "허용 목록에 없는 로그인", "설정한 주소와 다른 주소로 들어옴"]
    assert [row.get("login") for row in rows] == [None, "other@example.com", None]
    saved = (package / ".local" / view.REMOTE_LOG).read_text()
    assert token not in saved and "live.js" not in saved
    assert (package / ".local" / view.REMOTE_LOG).stat().st_mode & 0o777 == 0o600


def test_refusal_record_is_short_and_ignores_unprintable_logins(tmp_path):
    server, token = start(tmp_path, {"host": HOST, "identities": [ME]})
    package = tmp_path.resolve() / "project" / "private_accounts"
    try:
        for _ in range(5):
            ask(server, "/", via_proxy())
        ask(server, f"/{token}/live.js", via_proxy(login="a b@example.com"))
    finally:
        server.shutdown()
    rows = view.remote_refusals(package)
    assert len(rows) == 2 and "login" not in rows[1]
    assert view.remote_refusals(tmp_path / "missing") == []


def cli(tmp_path, monkeypatch, config, *flags):
    from private_accounts import __main__ as main
    package = tmp_path.resolve() / "project" / "private_accounts"
    (package / ".local").mkdir(parents=True, mode=0o700)
    if config is not None:
        (package / ".local" / view.REMOTE_FILE).write_text(json.dumps(config))
        (package / ".local" / view.REMOTE_FILE).chmod(0o600)
    copied = []
    monkeypatch.setattr(main.subprocess, "run", lambda cmd, **kw: copied.append((cmd, kw["input"].decode())))
    main.run(["remote-access", *flags], tmp_path.resolve() / "private", package.parent)
    return copied


def test_copy_puts_the_remote_address_on_the_clipboard_without_printing_it(tmp_path, monkeypatch, capsys):
    copied = cli(tmp_path, monkeypatch, {"host": HOST, "identities": [ME]}, "--copy")
    (command, address), = copied
    assert command == ["/usr/bin/pbcopy"]
    assert address.startswith(f"https://{HOST}/") and address.endswith("/desk/manager")
    token = address.split("/")[3]
    assert len(token) == 64 and token not in capsys.readouterr().out


def test_qr_is_drawn_only_on_a_terminal_and_needs_remote_access_on(tmp_path, monkeypatch, capsys):
    with pytest.raises(ValueError, match="터미널에서 직접"):
        cli(tmp_path, monkeypatch, {"host": HOST, "identities": [ME]}, "--qr")
    assert "█" not in capsys.readouterr().out
    with pytest.raises(ValueError, match="꺼져 있어"):
        cli(tmp_path / "off", monkeypatch, None, "--copy")


def test_market_run_button_works_from_another_device(tmp_path, monkeypatch):
    from private_accounts import market_schedule
    names = iter(f"t{i}" for i in range(10))
    monkeypatch.setattr(view.secrets, "token_urlsafe", lambda n=32: next(names))
    started = []
    monkeypatch.setattr(market_schedule, "start_manual", lambda package, market: started.append(market) or True)
    server, token = start(tmp_path, {"host": HOST, "identities": [ME]})
    assert token.startswith("t0")
    form = via_proxy() + [("Content-Type", "application/x-www-form-urlencoded"), ("Origin", "https://" + HOST)]
    try:
        con = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        con.putrequest("POST", "/t0/desk/manager/market-run", skip_host=True)
        body = b"csrf=t1&market=KR"
        for name, value in form + [("Content-Length", str(len(body)))]:
            con.putheader(name, value)
        con.endheaders(body)
        res = con.getresponse()
        res.read()
        assert res.status == 303 and res.getheader("Location").endswith("/desk/manager#market-batches")
        con.close()
        assert ask(server, "/t0/desk/manager/market-run", form, "POST", b"csrf=t1&market=KR&extra=1")[0] == 400
        assert ask(server, "/t0/desk/manager/market-run", form, "POST", b"csrf=bad&market=US")[0] == 403
    finally:
        server.shutdown()
    assert started == ["KR"]
