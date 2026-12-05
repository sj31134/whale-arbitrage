"""에이전트 명부(agents/roster)의 형식과 다른 문서와의 일치를 확인한다."""
import os
import re
import subprocess
from pathlib import Path

from agents.personas import PERSONAS

ROOT = Path(__file__).resolve().parents[1]
ROSTER = ROOT / "agents" / "roster"
DESKS = {
    "manager": "wt-manager",
    "whale": "wt-whale",
    "crypto": "wt-crypto",
    "real_estate": "wt-real-estate",
    "equities": "wt-equities",
    "us_small_cap_high_beta": "wt-us-small-cap",
}
SECTIONS = ("## 먼저 읽을 것", "## 하는 일", "## 하지 않는 것", "## 결과")


def _agents():
    return sorted(ROSTER.glob("wt-*.md"))


def _front(text):
    head = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert head, "머리말이 없다"
    return dict(line.split(": ", 1) for line in head.group(1).splitlines())


def test_every_definition_has_front_matter_and_sections():
    assert len(_agents()) >= 13
    for path in _agents():
        text = path.read_text(encoding="utf-8")
        front = _front(text)
        assert front["name"] == path.stem
        assert len(front["description"]) > 20
        for section in SECTIONS:
            assert section in text, f"{path.name}: {section}"
        assert "주문" in text and "보유" in text, f"{path.name}: 공통 한계가 빠졌다"


def test_desk_definitions_follow_personas():
    assert set(DESKS) == set(PERSONAS)
    for key, name in DESKS.items():
        text = (ROSTER / f"{name}.md").read_text(encoding="utf-8")
        assert PERSONAS[key].role in text
        assert f"publish-report {key}" in text


def test_definitions_point_at_real_files_and_agents():
    names = {path.stem for path in _agents()}
    for path in _agents():
        text = path.read_text(encoding="utf-8")
        for ref in re.findall(r"`((?:agents|private_accounts|scripts)/[^`\s]+\.(?:md|py|sh|csv))`", text):
            assert (ROOT / ref).exists(), f"{path.name}: {ref}"
        for other in re.findall(r"`(wt-[a-z-]+)`", text):
            assert other in names or (ROOT / "agents" / "skills" / other).is_dir(), f"{path.name}: {other}"


def test_roster_is_listed_everywhere():
    readme = (ROSTER / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    file_map = (ROOT / "agents" / "FILE_MAP.csv").read_text(encoding="utf-8")
    for path in _agents():
        assert f"({path.name})" in readme
        assert f"agents/roster/{path.name}" in guide
        assert f"agents/roster/{path.name}," in file_map


def test_definitions_hold_no_secrets():
    for path in list(_agents()) + [ROSTER / "README.md"]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"[0-9a-f]{64}|ts\.net/[A-Za-z0-9]", text), path.name


def test_install_links_and_removes_only_its_own(tmp_path):
    script = ROOT / "scripts" / "maintenance" / "install_agent_roster.sh"
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    foreign = tmp_path / ".claude" / "agents" / "wt-manager.md"
    foreign.write_text("다른 에이전트", encoding="utf-8")
    env = dict(os.environ, HOME=str(tmp_path))
    subprocess.run(["sh", str(script)], env=env, check=True, capture_output=True)
    linked = tmp_path / ".claude" / "agents" / "wt-equities.md"
    assert linked.is_symlink() and linked.resolve() == (ROSTER / "wt-equities.md").resolve()
    assert foreign.read_text(encoding="utf-8") == "다른 에이전트"
    subprocess.run(["sh", str(script), "--remove"], env=env, check=True, capture_output=True)
    assert not linked.exists() and foreign.exists()
