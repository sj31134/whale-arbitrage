"""정기공시 일정과 최근 접수 목록.

DART의 시장 전체 정기공시 목록(최근 13일)만 받는다. 회사나 종목을 지정해 조회하지 않으므로
보유 목록이 밖으로 나가지 않는다. 보유 종목과의 대조는 받은 목록을 이 Mac 안에서 이름으로 비교한다.
미국 기업의 실적 발표일은 다루지 않는다.
"""

import json
import re
from datetime import date, datetime, timedelta
from html import escape

from agents import intelligence as intel

FILE = "filing_calendar.json"
LIST_URL = "https://opendart.fss.or.kr/api/list.json"
VIEW_URL = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="
MAX_PAGES = 10
STALE = timedelta(days=3)
# 12월 결산 법인의 정기보고서 법정 제출기한(사업보고서 90일, 분기·반기보고서 45일).
DEADLINES = ((3, 31, "사업보고서"), (5, 15, "1분기보고서"), (8, 14, "반기보고서"), (11, 14, "3분기보고서"))


def upcoming_deadlines(today, days=150):
    """기한이 주말이면 다음 영업일로 넘긴다. 공휴일은 반영하지 않는다."""
    out = []
    for year in (today.year, today.year + 1):
        for month, day, name in DEADLINES:
            due = date(year, month, day)
            while due.weekday() >= 5:
                due += timedelta(days=1)
            if today <= due <= today + timedelta(days=days):
                out.append(dict(due=due.isoformat(), name=name, left=(due - today).days))
    return sorted(out, key=lambda row: row["due"])


def read(package):
    return intel.private_json(package, FILE, {})


def collect(package, fetch=None, now=None):
    """시장 전체 정기공시 목록을 쪽 단위로 받아 저장하고, 받은 건수만 돌려준다."""
    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    fetch = fetch or intel.feeds.fetch
    rows, pages, status = {}, 0, "수집 완료"
    try:
        total = 1
        while pages < min(total, MAX_PAGES):
            raw = fetch({"kind": "dart", "url": LIST_URL, "page_no": pages + 1})
            doc = json.loads(raw)
            if doc.get("status") == "013":
                break
            if doc.get("status") != "000":
                raise ValueError("DART 응답 상태 " + str(doc.get("status"))[:8])
            for item in doc.get("list", []):
                number = str(item.get("rcept_no", ""))
                day = str(item.get("rcept_dt", ""))
                if not re.fullmatch(r"\d{14}", number) or not re.fullmatch(r"\d{8}", day):
                    continue
                rows[number] = dict(no=number, corp=str(item.get("corp_name", ""))[:80],
                                    code=str(item.get("stock_code") or "")[:6], market=str(item.get("corp_cls", ""))[:1],
                                    name=str(item.get("report_nm", "")).strip()[:120],
                                    date=f"{day[:4]}-{day[4:6]}-{day[6:]}")
            total = int(doc.get("total_page") or 1)
            pages += 1
        if pages >= MAX_PAGES and total > MAX_PAGES:
            status = f"일부 수집 · 전체 {total}쪽 중 {MAX_PAGES}쪽"
    except Exception as error:
        status = "수집 실패 · " + (str(error)[:60] or type(error).__name__)
        if not rows:
            intel.update_json(package, FILE, {}, lambda doc: {**doc, "attempted": now.isoformat(timespec="seconds"), "status": status})
            return dict(status=status, rows=0, pages=pages)
    ordered = sorted(rows.values(), key=lambda row: (row["date"], row["no"]), reverse=True)
    stamp = now.isoformat(timespec="seconds")
    intel.update_json(package, FILE, {}, lambda doc: dict(checked=stamp, attempted=stamp, status=status, pages=pages, rows=ordered))
    return dict(status=status, rows=len(ordered), pages=pages)


def _plain(name):
    return re.sub(r"\(주\)|㈜|주식회사|\s", "", str(name)).casefold()


def held_matches(rows, accounts):
    """받은 목록에서 보유 원장의 종목 이름과 회사 이름이 같은 접수만 고른다. 이 Mac 안에서만 비교한다."""
    held = {_plain(row["symbol"]) for account in accounts or [] for row in account.get("holdings", [])}
    held.discard("")
    return [row for row in rows if _plain(row["corp"]) in held]


def is_stale(doc, now):
    checked = doc.get("checked")
    if not checked:
        return True
    return now - datetime.fromisoformat(checked) > STALE


def panel(package, accounts=None, *, now=None):
    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    doc = read(package)
    rows = doc.get("rows", [])
    out = ['<section id="filing-calendar" data-watch><div class="spread"><h2>공시 일정</h2>']
    if doc.get("checked"):
        when = datetime.fromisoformat(doc["checked"]).astimezone(intel.KST)
        out.append(f'<small>{escape(doc.get("status", ""))} · 시장 전체 정기공시 {len(rows)}건 · 조회 {when:%m.%d %H:%M} KST</small>')
    else:
        out.append(f'<small>{escape(doc.get("status") or "아직 수집하지 않음")}</small>')
    out.append("</div>")
    deadlines = upcoming_deadlines(now.date())
    if deadlines:
        out.append('<ul class="deadline-list">' + "".join(
            f'<li><b>{escape(row["name"])}</b><span>{escape(row["due"])} 제출기한</span>'
            f'<span class="badge-{"warn" if row["left"] <= 14 else "muted"}">{row["left"]}일 남음</span></li>'
            for row in deadlines[:3]) + "</ul><p><small>12월 결산 법인의 법정 기한입니다. 공휴일과 결산월이 다른 회사는 반영하지 않습니다.</small></p>")
    if not doc.get("checked"):
        out.append('<p class="action-empty">접수 목록이 없습니다. 터미널에서 <code>python3 -m private_accounts filings --refresh</code>를 실행하면 '
                   '시장 전체 정기공시 목록을 받아 보유 종목과 이 Mac 안에서 대조합니다.</p>')
        return "".join(out) + "</section>"
    matched = held_matches(rows, accounts)
    if matched:
        out.append('<h3>보유 종목의 최근 정기공시</h3><div class="comparison"><table><thead><tr><th>접수일</th><th>회사</th><th>보고서</th>'
                   "<th>원문</th></tr></thead><tbody>" + "".join(
                       f'<tr><td>{escape(row["date"])}</td><td>{escape(row["corp"])}</td><td>{escape(row["name"])}</td>'
                       f'<td><a href="{VIEW_URL}{escape(row["no"])}" target="_blank" rel="noreferrer noopener">DART 원문</a></td></tr>'
                       for row in matched[:20]) + "</tbody></table></div>")
    else:
        out.append('<p class="action-empty">최근 13일 접수 목록에 보유 종목과 이름이 같은 회사가 없습니다. '
                   "원장의 종목 이름이 회사 이름과 다르면(ETF, 영문 표기) 대조되지 않습니다.</p>")
    return "".join(out) + "</section>"
