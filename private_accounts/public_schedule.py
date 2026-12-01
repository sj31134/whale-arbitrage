"""공개 일정(통화정책 회의, 주요 지표 발표, 국채 입찰 등)을 원문 주소와 함께 적어 두고 홈에서 보여 준다.

자동 수집이 아니다. 에이전트나 사용자가 공식 일정표에서 확인한 날짜만 `schedule --add`로 넣는다.
시장 전체의 공개 일정만 다루며 종목이나 계좌와 연결하지 않는다.
"""
from datetime import date, datetime, timedelta
from html import escape
from urllib.parse import urlsplit

from agents import intelligence as intel

FILE = "public_schedule.json"
KINDS = ("통화정책", "지표", "국채 입찰", "실적", "기타")
LIMIT = 300


def _event(raw, checked):
    if not isinstance(raw, dict) or set(raw) != {"day", "title", "kind", "url"}:
        raise ValueError("일정은 day, title, kind, url 네 항목으로 적습니다.")
    day = date.fromisoformat(str(raw["day"])).isoformat()
    title = str(raw["title"]).strip()
    link = urlsplit(str(raw["url"]))
    if (not 0 < len(title) <= 120 or any(ord(c) < 32 for c in title) or raw["kind"] not in KINDS
            or link.scheme != "https" or not link.hostname or link.username or len(str(raw["url"])) > 500):
        raise ValueError("일정의 제목, 종류, 공식 원문 HTTPS 주소를 확인하세요.")
    return dict(day=day, title=title, kind=raw["kind"], url=str(raw["url"]), checked=checked)


def add(package, events, *, now=None):
    """확인한 일정을 더한다. 같은 날짜·제목은 새 확인 내용으로 바꾼다. 더한 건수를 돌려준다."""
    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    if not isinstance(events, list) or not 0 < len(events) <= 50:
        raise ValueError("일정 목록(1~50건)을 넣으세요.")
    rows = [_event(raw, now.isoformat(timespec="seconds")) for raw in events]

    def update(old):
        kept = {(r["day"], r["title"]): r for r in (old if isinstance(old, list) else []) if isinstance(r, dict)}
        for row in rows:
            kept[row["day"], row["title"]] = row
        floor = (now.date() - timedelta(days=30)).isoformat()
        return sorted((r for r in kept.values() if r["day"] >= floor), key=lambda r: (r["day"], r["title"]))[-LIMIT:]

    intel.update_json(package, FILE, [], update)
    return len(rows)


def upcoming(package, now=None, days=14):
    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    try:
        rows = intel.private_json(package, FILE, [])
    except (OSError, ValueError):
        return []
    first, last = now.date().isoformat(), (now.date() + timedelta(days=days)).isoformat()
    return [r for r in rows if isinstance(r, dict) and first <= str(r.get("day", "")) <= last] if isinstance(rows, list) else []


def panel(package, *, now=None, days=14):
    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    rows = upcoming(package, now, days)
    out = [f'<section id="public-schedule" data-watch><div class="spread"><h2>공개 일정</h2><small>앞으로 {days}일 · {len(rows)}건</small></div>']
    if not rows:
        out.append('<p class="action-empty">적어 둔 공개 일정이 없습니다. 공식 일정표에서 확인한 날짜를 '
                   '<code>python3 -m private_accounts schedule --add</code>로 넣습니다.</p>')
    else:
        out.append('<ul class="deadline-list">')
        for row in rows:
            left = (date.fromisoformat(row["day"]) - now.date()).days
            when = "오늘" if left == 0 else f"{left}일 뒤"
            out.append(f'<li><b>{escape(row["title"])}</b><span>{escape(row["day"])} · {escape(row["kind"])}</span>'
                       f'<span class="badge-{"warn" if left <= 2 else "muted"}">{when}</span>'
                       f'<a href="{escape(row["url"])}" target="_blank" rel="noreferrer noopener">원문</a></li>')
        out.append('</ul><p><small>날짜는 현지 기준이며 확인한 시점의 공식 일정표를 따릅니다. 일정이 바뀌면 다시 넣어야 합니다.</small></p>')
    return "".join(out) + "</section>"
