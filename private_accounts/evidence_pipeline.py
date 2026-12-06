"""Public research observations. Account information is never an input to collection."""

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from html import escape
from http.client import IncompleteRead
import json
import re
from urllib.parse import urlsplit
from xml.etree import ElementTree

from agents import intelligence as intel
from . import price_history, live_valuation, quant, store

FILE = "public_research_evidence.json"
RSS = "https://dart.fss.or.kr/api/todayRSS.xml"
KINDS = (
    "잔액",
    "순거래",
    "평가변동",
    "운용자산",
    "투자자수익률",
    "제안",
    "가결",
    "부결",
    "철회",
    "이행",
    "영업지표",
)
EVENTS = {"제안", "가결", "부결", "철회", "이행"}
FACTORS = ("AI 설비투자", "금리", "환율", "전력투자")
CHAIN = {
    "payer": "지출 주체",
    "contract": "계약·제도 변화",
    "margin_path": "기업 마진·현금 회수",
    "per_share": "주당가치 전달 경로",
    "check_metric": "다음 확인 지표",
    "checkpoint": "중간 점검일",
    "factor": "공통 위험 요인",
}
PILOT = {
    "021240": "코웨이",
    "005830": "DB손해보험",
    "079940": "가비아",
    "248070": "솔루엠",
    "244920": "에이플러스에셋",
    "145720": "덴티움",
}


def typed_source(src, cutoff):
    from .research_book import public_url

    required = {"kind", "period", "unit", "first_public"}
    if not required <= src.keys() or src["kind"] not in KINDS:
        raise ValueError("근거 종류·대상 기간·단위·최초 공개시각을 확인하세요.")
    public_url(src, "url")
    raw_time = src["first_public"]
    if not isinstance(raw_time, str):
        raise ValueError("공개시각 형식을 확인하세요.")
    day_only = bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_time))
    # A Korean filing with date precision becomes usable only after the entire KST day.
    if day_only:
        if urlsplit(src["url"]).hostname not in ("dart.fss.or.kr", "kind.krx.co.kr"):
            raise ValueError(
                "국내 공시 이외의 자료는 시간대가 포함된 공개시각이 필요합니다."
            )
        raw_time = datetime.combine(
            date.fromisoformat(raw_time), time.max, intel.KST
        ).isoformat()
    stamp = store.timestamp(raw_time)
    if stamp > cutoff:
        raise ValueError("판단 이후 공개된 근거입니다.")
    result = dict(
        kind=src["kind"], first_public=stamp, precision="공시일" if day_only else "시각"
    )
    for key in ("period", "unit"):
        if not isinstance(src[key], str) or not 0 < len(src[key].strip()) <= 100:
            raise ValueError("대상 기간과 단위를 확인하세요.")
        result[key] = src[key].strip()
    if src["kind"] == "투자자수익률" and result["unit"] not in ("%", "퍼센트"):
        raise ValueError("투자자수익률은 퍼센트 단위로 입력하세요.")
    if src["kind"] in ("운용자산", "잔액", "순거래", "평가변동") and result["unit"] in (
        "%",
        "퍼센트",
        "안건",
    ):
        raise ValueError("금액 관측에는 통화 단위가 필요합니다.")
    if src["kind"] in EVENTS and result["unit"] != "안건":
        raise ValueError("주주제안 단계의 단위는 안건입니다.")
    return result


def read(package):
    return intel.private_json(package, FILE, {}) if package else {}


def ingest(package, rows):
    """Append reviewed observations by content hash, preserving earlier versions."""
    if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
        raise ValueError("공개 관측 목록을 확인하세요.")
    observed = store.timestamp(datetime.now(intel.KST).isoformat())
    batch = {}
    for row in rows:
        fields = {"subject", "kind", "period", "unit", "first_public", "url", "value"}
        if (
            not isinstance(row, dict)
            or set(row) != fields
            or not all(isinstance(v, str) for v in row.values())
        ):
            raise ValueError("공개 관측 필드를 확인하세요.")
        clean = typed_source(row, observed)
        for k in ("subject", "value"):
            if not 0 < len(row[k].strip()) <= 300:
                raise ValueError("관측 대상·값을 확인하세요.")
        if row["kind"] in EVENTS and (
            not re.fullmatch(r"KRX:[0-9A-Z]{6}", row["subject"])
            or urlsplit(row["url"]).hostname not in ("dart.fss.or.kr", "kind.krx.co.kr")
        ):
            raise ValueError("공개 종목코드와 전자공시 원문을 확인하세요.")
        if row["kind"] in ("잔액", "순거래", "평가변동", "운용자산", "투자자수익률"):
            try:
                value = Decimal(row["value"])
            except InvalidOperation:
                raise ValueError("수치 근거에는 숫자와 단위가 필요합니다.") from None
            if not value.is_finite() or (value < 0 and row["kind"] == "운용자산"):
                raise ValueError("유효한 관측값을 입력하세요.")
        item = dict(row, **clean)
        key = sha256(
            json.dumps(item, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        batch[key] = dict(item, recorded=observed)

    def merge(old):
        return dict(old, observations={**batch, **old.get("observations", {})})

    intel.update_json(package, FILE, {}, merge)
    return len(batch)


# RSS 제목만으로 위험 사건을 식별할 수 있는 경우. 일반 지분 보고는 매도를 확정하지 않는다.
RISK_FILING = re.compile(
    r"유상증자결정|전환사채권?발행결정|감사의견(?:거절|한정|부적정|비적정)|"
    r"(?:한정|부적정|의견거절).*감사의견|(?:최대주주|대주주|주요주주).*(?:매도|주식처분)"
)
FILING_WINDOW = timedelta(days=3)
DART_RECEIPT = re.compile(r"https?://dart\.fss\.or\.kr/(?:api/link\.jsp|dsaf001/main\.do)\?rcpNo=(\d{14})")


def collect(package, fetch=None):
    """DART's public latest-filings RSS discovers leads; a filing title cannot establish approval."""
    now = datetime.now(intel.KST).isoformat()
    try:
        if fetch is None:
            raw = intel.feeds.fetch({"kind": "rss", "url": RSS})
        else:
            raw = fetch(RSS)
        if len(raw) > 2_000_000 or b"<!ENTITY" in raw.upper():
            raise ValueError("RSS 형식")
        channel = ElementTree.fromstring(raw).find("channel")
        if channel is None:
            raise ValueError("RSS 채널")
        leads = {}
        receipts = {}
        risk_filings = {}
        risk_complete = True
        for item in channel.findall("item"):
            title = (item.findtext("title") or "").strip()
            url = (item.findtext("link") or "").strip()
            u = urlsplit(url)
            company = (item.findtext("{http://purl.org/dc/elements/1.1/}creator") or "").strip()
            category = (item.findtext("category") or "").strip()
            prefix = f"({category}){company} - "
            if RISK_FILING.search(re.sub(r"\s+", "", title)):
                receipt = DART_RECEIPT.fullmatch(url)
                published = item.findtext("{http://purl.org/dc/elements/1.1/}date") or item.findtext("pubDate")
                try:
                    stamp = intel.feeds.normalized_time(published)
                    age = datetime.fromisoformat(now) - datetime.fromisoformat(stamp)
                except (TypeError, ValueError, OverflowError):
                    age = None
                if not receipt or not company or not title.startswith(prefix) or age is None or age < timedelta(0):
                    risk_complete = False
                elif age <= FILING_WINDOW and RISK_FILING.search(re.sub(r"\s+", "", title[len(prefix):])):
                    risk_filings[receipt[1]] = dict(company=company, published=stamp)
            if company and title.startswith(prefix):
                report = title[len(prefix):].strip()
                if re.match(r"^(?:\[[^\]]+\]\s*)*(?:분기|반기|사업)보고서\s*\(", report):
                    receipt = DART_RECEIPT.fullmatch(url)
                    if not receipt:
                        raise ValueError("DART 정기공시 원문 주소")
                    origin = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + receipt[1]
                    published = item.findtext("{http://purl.org/dc/elements/1.1/}date") or item.findtext("pubDate")
                    row = intel.feeds.observation(company + " · " + report, "정기공시", published, origin,
                        "DART 최근 50건 RSS 중 확인된 정기보고서 · 정정 여부와 내용은 원문 확인", [company], ["equities"])
                    if len(row["as_of"]) == 10 or datetime.fromisoformat(row["as_of"]) > datetime.now(intel.KST):
                        raise ValueError("DART 공시시각")
                    receipts[origin] = row
            if (
                u.hostname == "dart.fss.or.kr"
                and u.scheme in ("http", "https")
                and not u.username
                and any(
                    term in title
                    for term in ("주주총회", "주주제안", "주주환원", "기업가치제고")
                )
            ):
                url = u._replace(scheme="https").geturl()
                leads[url] = dict(title=title[:300], url=url, seen=now)
    except (OSError, IncompleteRead, ValueError, ElementTree.ParseError):
        leads = None

    def merge(old):
        result = dict(old)
        if now >= (old.get("attempt") or ""):
            result.update(attempt=now, status=status)
        if leads is not None:
            result["success"] = max(now, old.get("success") or "")
            result["leads"] = {**leads, **old.get("leads", {})}
            cutoff = datetime.fromisoformat(result["success"]) - FILING_WINDOW
            saved = {**old.get("risk_filings", {}), **risk_filings}
            result["risk_filings"] = {key: row for key, row in saved.items()
                                      if datetime.fromisoformat(row["published"]) >= cutoff}
            if now >= (old.get("risk_checked") or ""):
                result.update(risk_checked=now, risk_complete=risk_complete)
            result["rss_regular"] = {**old.get("rss_regular", {}), **receipts}
        return result

    status = "수신" if leads is not None else "원천 미수신"
    intel.update_json(package, FILE, {}, merge)
    return status


def event_returns(db, symbol, peer, disclosed, sessions, horizon=20):
    """Common next-session open to horizon close, with the same domestic cost model."""
    if peer == symbol or not re.fullmatch(r"[0-9A-Z]{6}", peer):
        raise ValueError("다른 비교 종목이 필요합니다.")
    day = datetime.fromisoformat(disclosed).astimezone(intel.KST).date().isoformat()
    window = sorted(d for d in sessions if d > day)[:horizon]
    if not any(d <= day for d in sessions) or len(window) != horizon:
        return None
    fee = quant.costs("KRX")
    returns = []
    inputs = []
    drawdowns = []
    for code in (symbol, peer):
        rows, url = price_history.series(db, ("KRX", code, "KRW"))
        bars = {r["day"]: r for r in rows}
        if any(d not in bars for d in window):
            return None
        opening, closing = bars[window[0]]["opening"], bars[window[-1]]["closing"]
        if not opening or not closing or min(float(opening), float(closing)) <= 0:
            return None
        path = [float(bars[d]["closing"]) for d in window]
        if any(c <= 0 for c in path) or any(
            abs(b / a - 1) > 0.31 for a, b in zip(path, path[1:])
        ):
            return None
        peak = float(opening)
        drawdown = 0.0
        for close in path:
            peak = max(peak, close)
            drawdown = min(drawdown, close / peak - 1)
        drawdowns.append(drawdown)
        inputs.append(
            dict(code=code, source=url, opening=str(opening), closing=str(closing))
        )
        returns.append(
            float(closing)
            * (1 - fee.side(True, 1))
            / (float(opening) * (1 + fee.side(False, 1)))
            - 1
        )
    return dict(
        first=window[0],
        last=window[-1],
        asset=returns[0],
        peer=returns[1],
        excess=returns[0] - returns[1],
        inputs=inputs,
        asset_price_drawdown=drawdowns[0],
        peer_price_drawdown=drawdowns[1],
    )


def panel(package):
    doc = read(package)
    rows = sorted(
        doc.get("observations", {}).values(),
        key=lambda r: r["first_public"],
        reverse=True,
    )
    leads = list(doc.get("leads", {}).values())
    output = [
        "<section><h2>공개 근거와 주주제안</h2>",
        f'<p>DART 수집 {escape(doc.get("status","대기"))} · 마지막 성공 {escape(doc.get("success","없음"))} · 검토 대기 공시 {len(leads)}건</p>',
    ]
    for r in rows[:50]:
        output.append(
            f'<p>{escape(r["subject"])} · {escape(r["kind"])} · {escape(r["value"])} · {escape(r["period"])} · {escape(r["unit"])} · {escape(r["precision"])} {escape(r["first_public"][:10] if r["precision"]=="공시일" else r["first_public"])} · <a href="{escape(r["url"])}" rel="noreferrer">원문</a></p>'
        )
    for r in sorted(leads, key=lambda r: r["seen"], reverse=True)[:12]:
        output.append(
            f'<p>검토 대기 · <a href="{escape(r["url"])}" rel="noreferrer">{escape(r["title"])}</a></p>'
        )
    output.append(
        "<p>기준일은 인용 공시의 공개일입니다. 정정·재공시가 최초 캠페인 발표보다 늦을 수 있습니다. 수익률 비교는 인과효과를 측정하지 않습니다.</p>"
    )
    stages = {r["subject"] for r in rows if r["kind"] in EVENTS}
    output.append(
        f"<p>예시 6개사 공시 확인 {len(stages & {'KRX:'+k for k in PILOT})}/6 · 동일 업종·규모 비교 · 다음 거래일 시가부터 20거래일 종가까지</p>"
    )
    for row in doc.get("study", {}).values():
        result = row.get("performance")
        detail = (
            ""
            if not result
            else f' · 비용 후 초과 {result["excess"]:+.2%} · {result["first"]} ~ {result["last"]}'
        )
        if row.get("market"):
            detail += f' · KODEX 200 대비 {row["market"]["excess"]:+.2%}p'
            if "asset_price_drawdown" in row["market"]:
                detail += f' · 구간 중 종가 기준 최대낙폭 {row["market"]["asset_price_drawdown"]:.2%}'
        sample = "사전등록 비교군" if row.get("prospective") else "탐색 비교"
        output.append(
            f'<p>{escape(row["subject"])} · {escape(row["status"])} · {sample}{detail}</p>'
        )
    return "".join(output) + "</section>"


def set_control(package, spec):
    """Lock a public peer specification; subsequent changes cannot rewrite an earlier match."""
    from .research_book import public_url

    if (
        not isinstance(spec, dict)
        or set(spec) != {"symbol", "peer", "industry", "size_basis", "url"}
        or not all(
            isinstance(v, str) and 0 < len(v.strip()) <= 300 for v in spec.values()
        )
        or not all(re.fullmatch(r"[A-Z0-9]{6}", spec[k]) for k in ("symbol", "peer"))
        or spec["symbol"] == spec["peer"]
    ):
        raise ValueError("비교군 종목·동종업종·규모 근거를 확인하세요.")
    public_url(spec, "url")
    spec = dict(spec, registered=datetime.now(intel.KST).isoformat())

    def merge(old):
        controls = dict(old.get("controls", {}))
        if spec["symbol"] in controls:
            if any(
                controls[spec["symbol"]][k] != v
                for k, v in spec.items()
                if k != "registered"
            ):
                raise ValueError("등록된 비교군은 고정되어 있습니다.")
        else:
            controls[spec["symbol"]] = spec
        return dict(old, controls=controls)

    intel.update_json(package, FILE, {}, merge)


def study(package):
    data = read(package)
    outcomes = {}
    with live_valuation.connection(package) as db:
        bars = bool(
            db
            and db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='price_bar'"
            ).fetchone()
        )
        sessions = price_history.known_sessions(db, "KRX") if bars else set()
        for key, r in data.get("observations", {}).items():
            previous = data.get("study", {}).get(key, {})
            if previous.get("performance"):
                outcomes[key] = previous
                continue
            if r["kind"] != "제안":
                continue
            code = r["subject"][4:]
            control = data.get("controls", {}).get(code)
            item = dict(
                subject=r["subject"], source=r["url"], status="업종·규모 비교군 미등록"
            )
            item["market"] = (
                (
                    previous.get("market")
                    if "asset_price_drawdown" in (previous.get("market") or {})
                    else None
                )
                or event_returns(db, code, "069500", r["first_public"], sessions)
                if code != "069500"
                else None
            )
            if control:
                prospective = (
                    datetime.fromisoformat(control["registered"])
                    < datetime.fromisoformat(r["first_public"])
                    and r["precision"] == "시각"
                    and datetime.fromisoformat(r["recorded"]).date()
                    == datetime.fromisoformat(r["first_public"]).date()
                )
                performance = event_returns(
                    db, code, control["peer"], r["first_public"], sessions
                )
                item.update(
                    status="거래일·가격 대기" if not performance else "비교 완료",
                    prospective=prospective,
                    performance=performance,
                    control=control,
                )
            outcomes[key] = item

    def merge(old):
        current = dict(old.get("study", {}))
        for key, item in outcomes.items():
            if not current.get(key, {}).get("performance") and not (
                current.get(key, {}).get("control") and not item.get("control")
            ):
                current[key] = item
        return dict(old, study=current)

    intel.update_json(package, FILE, {}, merge)
    return len(outcomes)


def chain_panel(chain):
    return (
        "<details open><summary>주당 현금흐름 경로와 중간 점검</summary>"
        + "".join(
            f"<p>{escape(label)} · {escape(chain[key])}</p>"
            for key, label in CHAIN.items()
        )
        + "</details>"
    )


def factor_panel(package, directory=None):
    from agents.portfolio import portfolio_accounts
    from . import research_book, hold_replay

    if not package:
        return ""
    today = datetime.now(intel.KST).date().isoformat()
    ideas = [
        r
        for r in research_book.entries(package)
        if r["a"].get("chain") and not r["result"] and r["due"] >= today
    ]
    out = ["<section><h2>가설별 공통 위험 요인</h2>"]
    if not ideas:
        return out[0] + "<p>현금흐름 경로와 연결된 유효 가설 대기</p></section>"
    held = set()
    if directory:
        accounts = portfolio_accounts(
            directory, package, quote_book=live_valuation.read(package)
        )
        held = {
            tuple(m["instrument"])
            for a in accounts
            for m in a.get("marks", [])
            if m.get("instrument")
        }
    for factor in (*FACTORS, "기타"):
        group = [r for r in ideas if r["a"]["chain"]["factor"] == factor]
        if group:
            matches = {hold_replay.instrument(r) for r in group} & held
            out.append(
                f"<h3>{escape(factor)}</h3><p>가설 {len(group)}건 · 원장과 식별 일치 {len(matches)}종목 · 분석 가정</p>"
            )
            for r in group:
                chain = r["a"]["chain"]
                out.append(
                    f'<p>{escape(r["a"]["asset"])} · {escape(chain["payer"])} · {escape(chain["contract"])} · {escape(chain["margin_path"])}</p>'
                )
    return "".join(out) + "</section>"
