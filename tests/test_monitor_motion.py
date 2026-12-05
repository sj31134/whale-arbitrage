"""대시보드 화면 규칙(wt-dashboard-ui) 중 움직임·터치·토큰 회귀를 막는다."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "private_accounts" / "monitor.css").read_text(encoding="utf-8")
JS = (ROOT / "private_accounts" / "live.js").read_text(encoding="utf-8")


def _reduced_blocks():
    parts = CSS.split("@media (prefers-reduced-motion:reduce){")[1:]
    return [part.split("\n}", 1)[0] for part in parts]


def test_every_animated_class_stops_under_reduced_motion():
    reduced = " ".join(_reduced_blocks())
    for name in ("board-block", "act", "hold", "bar-fill", "track-now", "pulse-live", "tick-up", "tick-down"):
        assert f".{name}" in reduced, name
    assert ".board-detail>summary::before" in reduced


def test_no_forbidden_motion_patterns():
    assert "transition:all" not in CSS.replace(" ", "")
    assert "scale(0)" not in CSS
    # 허용된 움직임(등장·값 깜빡임·신선도 점) 밖의 무한 반복은 신선도 점뿐이다.
    infinite = re.findall(r"([^{}]+)\{[^{}]*animation:[^;}]*infinite", CSS)
    assert [sel.strip() for sel in infinite] == [".pulse-live"]


def test_refresh_keeps_freshness_pulse_and_hover_needs_a_mouse():
    assert ".no-enter *{" not in CSS
    assert not re.search(r"\.(act|ctx):hover,\.\1:focus-visible\{transform", CSS)
    assert "@media (hover:hover) and (pointer:fine){.act:hover" in CSS


def test_board_chips_do_not_restyle_other_pages():
    assert not re.search(r"(^|\n)\.chip(-\w+)?\{", CSS.split("종합 상황판")[1])


def test_colours_come_from_tokens_and_touch_targets_are_44px():
    body = CSS.split("}", 1)[1]  # :root 토큰 정의 뒤
    assert not re.search(r"#[0-9A-Fa-f]{3,6}\b|:white\b|\bwhite;", body)
    coarse = CSS.split("@media (pointer:coarse){", 1)[1]
    assert "min-height:44px" in coarse


def test_refresh_restores_keyboard_focus_on_links_and_buttons():
    assert 'querySelectorAll("a[href],button,summary")' in JS
    assert "focusables(next)[focus]?.focus" in JS
