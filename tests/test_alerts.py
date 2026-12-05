from datetime import datetime

from agents import intelligence as intel
from private_accounts import alerts

T1 = datetime(2026, 11, 30, 9, 0, tzinfo=intel.KST)
T2 = datetime(2026, 11, 30, 16, 0, tzinfo=intel.KST)


def package_dir(tmp_path):
    package = tmp_path.resolve() / "private_accounts"
    package.mkdir()
    (package / ".local").mkdir(mode=0o700)
    return package


def test_unverified_states_are_not_alerts():
    assert alerts.evaluate(dict(cash_floor="미확인", ai_cap="미확인"), dict(state="판단 보류")) == []
    assert alerts.evaluate(dict(cash_floor="미달", ai_cap="초과"), dict(state="경보 · 갭 하락 위험")) == ["cash_floor", "ai_cap", "overnight"]
    # 주의선은 알림이 아니고, 종목 집중은 한도를 넘을 때만 알린다.
    assert alerts.evaluate(dict(cash_floor="충족", ai_cap="주의", concentration="주의")) == []
    assert alerts.evaluate(dict(cash_floor="충족", ai_cap="충족", concentration="초과")) == ["concentration"]


def test_only_changes_are_logged_and_only_new_alerts_are_returned(tmp_path):
    package = package_dir(tmp_path)
    assert alerts.record(package, ["cash_floor"], T1) == ["cash_floor"]
    assert alerts.record(package, ["cash_floor"], T2) == []
    assert alerts.record(package, ["ai_cap"], T2) == ["ai_cap"]
    doc = intel.private_json(package, alerts.FILE, {})
    assert list(doc["active"]) == ["ai_cap"]
    assert [(row["key"], row["state"]) for row in doc["log"]] == [("cash_floor", "발생"), ("ai_cap", "발생"), ("cash_floor", "해소")]
    html = alerts.panel(package)
    assert "AI·반도체 상한 초과" in html and "켜짐" in html and "최근 기록 3건" in html


def test_notification_text_is_fixed_and_only_sent_on_macos(tmp_path):
    calls = []
    assert alerts.notify(["cash_floor"], run=lambda *a, **k: calls.append(a[0]), platform="linux") == 0 and not calls
    assert alerts.notify(["cash_floor", "overnight"], run=lambda *a, **k: calls.append(a[0]), platform="darwin") == 2
    assert calls[0][:2] == ["/usr/bin/osascript", "-e"] and "현금 하한 미달" in calls[0][2]
    assert "alerts --notify" in alerts.panel(package_dir(tmp_path))
