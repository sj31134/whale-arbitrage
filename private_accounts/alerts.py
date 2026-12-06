"""한도 초과와 급락 경보를 기록으로 남기고, 새로 생긴 경보만 Mac 알림으로 띄운다.

기록과 알림에는 '현금 하한 미달' 같은 상태 이름만 쓴다. 종목 이름·금액·비중은 넣지 않는다.
알림은 이 Mac의 알림 센터에만 표시되고 외부로 보내지 않는다.
"""

import subprocess
import sys
from datetime import datetime
from html import escape

from agents import intelligence as intel

FILE = "alert_log.json"
KEEP = 200
RULES = {
    "cash_floor": ("현금 하한 미달", "현금 비중이 정한 하한보다 낮습니다."),
    "ai_cap": ("AI·반도체 상한 초과", "편중 상한을 넘었습니다."),
    "concentration": ("종목 집중 한도 초과", "단일 종목이나 상위 3종목 합계가 한도를 넘었습니다."),
    "stage_alert": ("경보 단계 경계", "시장 신호나 포트폴리오 낙폭이 경계 단계입니다. 헤지 검토안을 확인합니다."),
    "stage_danger": ("경보 단계 위험", "낙폭 여유로 헤지 규모와 교체 후보를 정할 단계입니다."),
    "stage_limit": ("경보 단계 한도", "포트폴리오 낙폭이 한도에 닿았습니다. 계속 보유·헤지·교체를 다시 정합니다."),
    "overnight": ("미국 반도체 급락 경보", "한국 반도체 시초가 갭 하락 위험이 있습니다."),
}


STAGE_KEYS = {"경계": "stage_alert", "위험": "stage_danger", "한도": "stage_limit"}


def evaluate(limits=None, watch=None, stage=None):
    """지금 켜져 있는 경보의 키 목록을 돌려준다. 미확인 상태와 주의 단계는 경보로 치지 않는다."""
    active = []
    if limits and limits.get("cash_floor") == "미달":
        active.append("cash_floor")
    if limits and limits.get("ai_cap") == "초과":
        active.append("ai_cap")
    if limits and limits.get("concentration") == "초과":
        active.append("concentration")
    if watch and str(watch.get("state", "")).startswith("경보"):
        active.append("overnight")
    if stage and stage.get("stage") in STAGE_KEYS:
        active.append(STAGE_KEYS[stage["stage"]])
    return active


def record(package, active, now=None):
    """상태가 바뀐 경보만 기록에 더하고, 새로 켜진 경보의 키를 돌려준다."""
    stamp = (now or datetime.now(intel.KST)).astimezone(intel.KST).isoformat(timespec="seconds")
    raised = []

    def update(doc):
        current = dict(doc.get("active", {}))
        log = list(doc.get("log", []))
        for key in active:
            if key in RULES and key not in current:
                current[key] = stamp
                log.append(dict(at=stamp, key=key, state="발생"))
                raised.append(key)
        for key in [k for k in current if k not in active]:
            del current[key]
            log.append(dict(at=stamp, key=key, state="해소"))
        return dict(active=current, log=log[-KEEP:], checked=stamp)

    intel.update_json(package, FILE, {}, update)
    return raised


def notify(keys, run=subprocess.run, platform=sys.platform):
    """새 경보를 Mac 알림으로 띄운다. macOS가 아니거나 실패하면 조용히 건너뛴다."""
    if platform != "darwin":
        return 0
    shown = 0
    for key in keys:
        title, detail = RULES[key]
        script = f'display notification "{detail}" with title "Whale Tracking" subtitle "{title}"'
        try:
            run(["/usr/bin/osascript", "-e", script], check=False, timeout=5, capture_output=True)
            shown += 1
        except (OSError, subprocess.SubprocessError):
            pass
    return shown


def panel(package):
    doc = intel.private_json(package, FILE, {})
    out = ['<section id="alert-log" data-watch><div class="spread"><h2>경보 기록</h2>']
    checked = doc.get("checked")
    out.append(f'<small>{"마지막 점검 " + escape(checked[5:16].replace("T", " ")) + " KST" if checked else "아직 점검하지 않음"}</small></div>')
    active = doc.get("active", {})
    if active:
        out.append('<ul class="action-list">' + "".join(
            f'<li><span class="badge-warn">켜짐</span><div><b>{escape(RULES[key][0])}</b><p>{escape(RULES[key][1])} '
            f'{escape(since[:16].replace("T", " "))}부터</p></div><span></span></li>'
            for key, since in sorted(active.items(), key=lambda pair: pair[1]) if key in RULES) + "</ul>")
    elif checked:
        out.append('<p class="action-empty">지금 켜진 경보가 없습니다. 미확인 상태(예수금·환율 미입력)는 경보로 치지 않습니다.</p>')
    else:
        out.append('<p class="action-empty">터미널에서 <code>python3 -m private_accounts alerts --notify</code>를 실행하면 '
                   "현금 하한·편중 상한·미국 반도체 급락을 점검해 기록하고, 새 경보를 Mac 알림으로 띄웁니다.</p>")
    log = [row for row in doc.get("log", []) if row.get("key") in RULES]
    if log:
        out.append("<details><summary>최근 기록 " + str(len(log)) + "건</summary><ul>" + "".join(
            f'<li>{escape(row["at"][:16].replace("T", " "))} · {escape(RULES[row["key"]][0])} · {escape(row["state"])}</li>'
            for row in reversed(log[-20:])) + "</ul></details>")
    return "".join(out) + "</section>"
