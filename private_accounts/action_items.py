"""오늘 확인할 일을 홈 한곳에 모은다.

새 자료를 수집하지 않는다. 한도 점검, 가설 원장, 예약 수집 기록처럼 이미 저장된 결과만 읽어
'무엇이 비어 있고 어디서 채우는지'를 건수로 보여 준다. 종목 이름과 금액은 다루지 않는다.
"""

from datetime import datetime, timedelta
from html import escape

from agents import intelligence as intel

LEVELS = ("필수", "권장", "참고")
MARKETS = {"KR": "한국장", "US": "미국장"}


def _item(level, title, detail, link, label):
    return dict(level=level, title=title, detail=detail, link=link, label=label)


def limit_items(limits, base):
    """한도 점검에서 비어 있는 입력을 꺼낸다."""
    if not limits:
        return []
    out = []
    cover = limits.get("cash_coverage") or {}
    missing, stale = cover.get("missing", 0), cover.get("stale", 0)
    if missing:
        out.append(_item("필수", f"예수금 미기재 {missing}건",
                         f"계좌 {cover.get('missing_accounts', 0)}개의 예수금을 입력하면 현금 하한을 다시 계산합니다. 없으면 0으로 입력합니다.",
                         f"{base}/risks#cash-statement", "예수금 입력"))
    if stale:
        out.append(_item("권장", f"예수금 기준시각 경과 {stale}건", "오래된 예수금 기록을 최신 잔고로 다시 입력합니다.",
                         f"{base}/risks#cash-statement", "예수금 갱신"))
    for reason in limits.get("reasons") or []:
        title, _, detail = str(reason).partition(" · ")
        if title.startswith("현금 기재") and (missing or stale):
            continue
        out.append(_item("필수", title, detail, f"{base}/risks", "점검 근거"))
    if limits.get("cash_floor") == "미달":
        out.append(_item("필수", "현금 하한 미달", "현금 비중이 정한 하한보다 낮습니다. 한도 점검 근거를 확인합니다.",
                         f"{base}/risks", "한도 보기"))
    if limits.get("ai_cap") == "초과":
        out.append(_item("필수", "AI·반도체 상한 초과", "편중 상한을 넘었습니다. 한도 점검 근거를 확인합니다.",
                         f"{base}/risks", "한도 보기"))
    if limits.get("concentration") == "초과":
        out.append(_item("필수", "종목 집중 한도 초과", "단일 종목이나 상위 3종목 합계가 한도를 넘었습니다. "
                         "한도 점검 근거를 확인합니다.", f"{base}/risks", "한도 보기"))
    return out


def hypothesis_items(entries, today, base):
    """가설 원장에서 평가일이 왔거나 시작 관측이 없는 가설을 센다."""
    open_rows = [row for row in entries if row.get("result") is None]
    due = [row for row in open_rows if str(row.get("due", ""))[:10] <= today.isoformat()]
    soon_limit = (today + timedelta(days=7)).isoformat()
    soon = [row for row in open_rows if today.isoformat() < str(row.get("due", ""))[:10] <= soon_limit]
    unstarted = [row for row in open_rows if row.get("start") is None]
    link = f"{base}/research"
    out = []
    if due:
        out.append(_item("필수", f"평가일이 온 가설 {len(due)}건", "결과를 기록해 지지·기각·보류를 판정합니다.", link, "가설 평가"))
    if unstarted:
        out.append(_item("권장", f"시작 관측이 없는 가설 {len(unstarted)}건",
                         "시작 가격이 없으면 이후 성과를 계산할 수 없습니다.", link, "시작 관측"))
    if soon:
        out.append(_item("참고", f"7일 안에 평가일이 오는 가설 {len(soon)}건", "평가에 쓸 근거를 미리 확인합니다.", link, "가설 보기"))
    return out


def batch_items(package, now, base):
    """가장 최근 예약 시각의 자동 수집이 끝났는지 본다."""
    from .market_schedule import SLOTS

    out = []
    for market, times in SLOTS.items():
        slots = [datetime.combine(now.date() + timedelta(days=offset), at, intel.KST)
                 for offset in (-1, 0) for at in times]
        past = [slot for slot in slots if slot <= now]
        if not past:
            continue
        due = max(past)
        log = intel.private_json(package, f"market_slots_{market}_{due.date()}.json", {})
        attempts = log.get(due.isoformat(), [])
        last = attempts[-1] if attempts else {}
        name, at = MARKETS.get(market, market), f"{due:%m.%d %H:%M}"
        link = f"{base}/desk/manager#market-batches"
        if not attempts:
            out.append(_item("권장", f"{name} 자동 수집 실행 기록 없음", f"예약 {at} KST 실행 기록이 없습니다. 예약 수집 설치와 Mac 절전 여부를 확인합니다.",
                             link, "수집 상태"))
        elif last.get("state") == "running":
            out.append(_item("참고", f"{name} 자동 수집 종료 미확인", f"예약 {at} KST에 시작했지만 종료 기록이 없습니다.", link, "수집 상태"))
        elif last.get("state") == "finished" and last.get("exit_code") != 0:
            out.append(_item("권장", f"{name} 자동 수집 일부 미완료", f"예약 {at} KST 실행이 일부 단계에서 멈췄습니다.", link, "수집 상태"))
    return out


BRIEFING = "아침 브리핑"


def briefing_items(package, now, base):
    """평일 08:30 이후 오늘 기준시각의 아침 브리핑 보고서가 없으면 알린다. 제목이 '아침 브리핑'으로 시작하는 보고서를 본다."""
    from . import reports

    if now.weekday() >= 5 or (now.hour, now.minute) < (8, 30):
        return []
    for row in reports.read(package).values():
        try:
            day = datetime.fromisoformat(row["as_of"]).astimezone(intel.KST).date()
        except (KeyError, TypeError, ValueError):
            continue
        if day == now.date() and str(row.get("title", "")).startswith(BRIEFING):
            return []
    return [_item("참고", "오늘 아침 브리핑 미게시", "밤사이 시장 배경을 정리한 보고서가 아직 없습니다. 에이전트에게 아침 브리핑을 요청합니다.",
                  f"{base}/desk/equities", "주식 분석실")]


def filing_items(package, now, base):
    """공시 목록을 받은 적이 없거나 오래됐으면 알린다."""
    from . import filing_calendar

    if filing_calendar.is_stale(filing_calendar.read(package), now):
        return [_item("참고", "공시 목록이 없거나 3일 넘게 지남", "터미널에서 python3 -m private_accounts filings --refresh 를 실행합니다.",
                      f"{base}/desk/manager#filing-calendar", "공시 일정")]
    return []


STAGE_DETAIL = {
    "주의": ("권장", "재점검 가격선과 한도에 다가간 보유분을 확인합니다."),
    "경계": ("필수", "헤지 검토안을 보고, 신규 편입은 매수 기준 세 가지와 1R 안에서만 합니다."),
    "위험": ("필수", "낙폭 여유로 헤지 규모를 계산하고 교체 후보를 정합니다."),
    "한도": ("필수", "계속 보유·헤지·교체 가운데 하나를 다시 정합니다."),
}


def stage_items(stage, base):
    """경보 단계(정상·주의·경계·위험·한도)와 재점검선 이탈을 행동으로 바꾼다. 정상과 미확인은 넣지 않는다."""
    items = []
    name = (stage or {}).get("stage")
    if name in STAGE_DETAIL:
        level, detail = STAGE_DETAIL[name]
        items.append(_item(level, f"경보 단계 {name}", detail, f"{base}/risks#risk-stage", "단계 근거"))
    breached = ((stage or {}).get("holdings") or {}).get("breached") or 0
    if breached:
        items.append(_item("필수", f"재점검선 이탈 {breached}건",
                           "자동 매도가 아닙니다. 그날 안에 가설 유지·훼손·자료 부족 가운데 하나로 재점검 메모를 씁니다.",
                           f"{base}/risks#recheck-lines", "이탈 종목 보기"))
    return items


def collect(package, *, limits=None, base="", now=None):
    from . import research_book, risk_stage

    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    items = []
    for source in (lambda: stage_items(risk_stage.read(package), base),
                   lambda: limit_items(limits, base),
                   lambda: hypothesis_items(research_book.entries(package), now.date(), base),
                   lambda: batch_items(package, now, base),
                   lambda: briefing_items(package, now, base),
                   lambda: filing_items(package, now, base)):
        try:
            items += source()
        except Exception:
            items.append(_item("참고", "점검 항목 일부를 읽지 못함", "원장 파일과 읽기 권한을 확인합니다.", f"{base}/desk/manager", "새로고침"))
    return sorted(items, key=lambda item: LEVELS.index(item["level"]))


def panel(items, *, now=None):
    now = (now or datetime.now(intel.KST)).astimezone(intel.KST)
    counts = {level: sum(item["level"] == level for item in items) for level in LEVELS}
    summary = " · ".join(f"{level} {count}" for level, count in counts.items() if count) or "남은 일 없음"
    out = ['<section id="today-actions" data-watch><div class="spread"><h2>오늘 확인할 일</h2>'
           f'<small>{escape(summary)} · 점검 {now:%m.%d %H:%M} KST</small></div>']
    if not items:
        out.append('<p class="action-empty">입력이 비어 있거나 기한이 온 항목이 없습니다. '
                   '예수금·가설·자동 수집 기록을 기준으로 확인했습니다.</p>')
    else:
        tone = {"필수": "badge-warn", "권장": "badge-info", "참고": "badge-muted"}
        out.append('<ul class="action-list">')
        for item in items:
            out.append(f'<li><span class="{tone[item["level"]]}">{escape(item["level"])}</span>'
                       f'<div><b>{escape(item["title"])}</b><p>{escape(item["detail"])}</p></div>'
                       f'<a href="{escape(item["link"])}">{escape(item["label"])}</a></li>')
        out.append("</ul>")
    return "".join(out) + "</section>"
