"""미국 국채 금리와 변동성 지수, 하이일드 신용 스프레드를 공식 원천에서 받아 금리 패널과 경보 단계에 쓴다.

미 재무부의 연간 일별 수익률 곡선 CSV가 기준이고, FRED의 같은 계열로 교차 확인한다. VIX는 Cboe의 일별 CSV다.
하이일드 스프레드는 FRED의 ICE BofA 계열(BAMLH0A0HYM2)을 약 3년치 받는다(FRED는 이 계열을 3년치만 공개한다).
공개 시장 자료만 다루며 보유 목록을 입력으로 받지 않는다. 받지 못하면 마지막으로 받은 값을 그대로 둔다.
"""
import csv
import io
from datetime import date, datetime, timedelta, timezone
from html import escape

from agents import analyst_feeds as feeds, intelligence as intel

FILE = "public_rates.json"
TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
            "daily-treasury-rate-archives/par-yield-curve-rates-{year}.csv")
TREASURY_PAGE = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                 "TextView?type=daily_treasury_yield_curve")
VIX = "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
VIX_PAGE = "https://www.cboe.com/tradable_products/vix/vix_historical_data/"
FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}&cosd={start}"
KEEP = 70
HY = "BAMLH0A0HYM2"
HY_KEEP = 800   # 약 3년치 영업일
TOLERANCE = 0.03


def _number(text, low, high):
    value = float(text)
    if not low < value < high:
        raise ValueError("범위 밖의 값")
    return value


def _us_day(text):
    month, day, year = text.strip().split("/")
    return date(int(year), int(month), int(day)).isoformat()


def parse_treasury(data):
    """[(날짜, 2년, 10년)] 날짜 오름차순. 머리글과 값의 범위, 날짜 중복을 확인한다."""
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    if not rows or not {"Date", "2 Yr", "10 Yr"} <= set(rows[0]):
        raise ValueError("재무부 수익률 곡선의 머리글을 확인하세요.")
    out = {}
    for row in rows:
        if not row["2 Yr"] or not row["10 Yr"] or row["2 Yr"] == "N/A" or row["10 Yr"] == "N/A":
            continue
        day = _us_day(row["Date"])
        if day in out:
            raise ValueError("재무부 수익률 곡선에 같은 날짜가 두 번 있습니다.")
        out[day] = (_number(row["2 Yr"], 0, 25), _number(row["10 Yr"], 0, 25))
    return [(day, *out[day]) for day in sorted(out)]


def parse_vix(data):
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    if not rows or not {"DATE", "CLOSE"} <= set(rows[0]):
        raise ValueError("VIX 일별 자료의 머리글을 확인하세요.")
    out = {}
    for row in rows[-KEEP * 2:]:
        out[_us_day(row["DATE"])] = _number(row["CLOSE"], 0, 200)
    return [(day, out[day]) for day in sorted(out)]


def parse_fred(data, series):
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    if not rows or len(rows[0]) != 2 or rows[0][1] != series:
        raise ValueError("FRED 계열 이름을 확인하세요.")
    out = []
    for day, value in rows[1:]:
        if value in ("", "."):
            continue
        out.append((date.fromisoformat(day).isoformat(), _number(value, 0, 25)))
    return out


def refresh(package, *, fetcher=feeds.fetch, now=None):
    """세 원천을 각각 받는다. 한 원천이 실패해도 나머지는 저장한다. 상태 문자열을 돌려준다."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    today = now.astimezone(intel.KST).date()
    start = (today - timedelta(days=120)).isoformat()

    def treasury():
        rows = parse_treasury(fetcher(dict(kind="quotes", url=TREASURY.format(year=today.year))))
        if len(rows) < 25:
            rows = parse_treasury(fetcher(dict(kind="quotes", url=TREASURY.format(year=today.year - 1)))) + rows
        return [list(row) for row in rows[-KEEP:]]

    def vix():
        return [list(row) for row in parse_vix(fetcher(dict(kind="quotes", url=VIX)))[-KEEP:]]

    def fred():
        short = dict(parse_fred(fetcher(dict(kind="fred", url=FRED.format(series="DGS2", start=start))), "DGS2"))
        long = dict(parse_fred(fetcher(dict(kind="fred", url=FRED.format(series="DGS10", start=start))), "DGS10"))
        return [[day, short[day], long[day]] for day in sorted(set(short) & set(long))][-KEEP:]

    def hy():
        since = (today - timedelta(days=3 * 365 + 10)).isoformat()
        rows = parse_fred(fetcher(dict(kind="fred", url=FRED.format(series=HY, start=since))), HY)
        return [list(row) for row in rows[-HY_KEEP:]]

    states, results = {}, {}
    for name, job in (("treasury", treasury), ("vix", vix), ("fred", fred), ("hy", hy)):
        try:
            rows = job()
            if not rows or rows[-1][0] > today.isoformat():
                raise ValueError("빈 자료 또는 미래 날짜")
            results[name], states[name] = rows, "수집 완료"
        except feeds.SourceUnavailable as exc:
            states[name] = str(exc)
        except (OSError, ValueError, KeyError, TypeError, IndexError, csv.Error) as exc:
            states[name] = feeds.network_status(exc) if isinstance(exc, OSError) else "원천 형식·자료 확인 필요"

    def update(old):
        doc = dict(old) if isinstance(old, dict) else {}
        for name, state in states.items():
            entry = dict(doc.get(name) or {})
            entry.update(status=state, attempt=stamp)
            if name in results:
                entry.update(rows=results[name], success=stamp)
            doc[name] = entry
        return doc

    intel.update_json(package, FILE, {}, update)
    return states


def read(package):
    try:
        doc = intel.private_json(package, FILE, {})
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _change(rows, index, back=20):
    if len(rows) <= back:
        return None
    return round(rows[-1][index] - rows[-1 - back][index], 2)


def summary(doc):
    """패널과 명령이 함께 쓰는 요약. 자료가 없으면 None 값을 둔다."""
    out = dict(day=None, y2=None, y10=None, slope=None, y2_change=None, y10_change=None, slope_change=None,
               cross="교차 확인 자료 없음", vix_day=None, vix=None, vix_change=None,
               hy_day=None, hy=None, hy_change=None, hy_rank=None, hy_count=0)
    rows = (doc.get("treasury") or {}).get("rows") or []
    origin = "미 재무부"
    if not rows:
        rows, origin = (doc.get("fred") or {}).get("rows") or [], "FRED"
    if rows:
        day, y2, y10 = rows[-1]
        slopes = [[r[0], round(r[2] - r[1], 2)] for r in rows]
        out.update(day=day, y2=y2, y10=y10, slope=round(y10 - y2, 2), origin=origin, y2_change=_change(rows, 1),
                   y10_change=_change(rows, 2), slope_change=_change(slopes, 1))
        other = dict((r[0], r[1:]) for r in (doc.get("fred") or {}).get("rows") or []) if origin == "미 재무부" else {}
        if day in other:
            gap = max(abs(other[day][0] - y2), abs(other[day][1] - y10))
            out["cross"] = "FRED와 일치" if gap <= TOLERANCE else f"FRED와 최대 {gap:.2f}%p 차이"
        elif other:
            out["cross"] = f"FRED는 {max(other)}까지 (같은 날짜 없음)"
    vix_rows = (doc.get("vix") or {}).get("rows") or []
    if vix_rows:
        out.update(vix_day=vix_rows[-1][0], vix=vix_rows[-1][1], vix_change=_change(vix_rows, 1))
    hy_rows = (doc.get("hy") or {}).get("rows") or []
    if hy_rows:
        values = [row[1] for row in hy_rows]
        # 백분위: 저장한 기간(최대 약 3년) 안에서 지금 값 이하인 날의 비율.
        out.update(hy_day=hy_rows[-1][0], hy=values[-1], hy_change=_change(hy_rows, 1), hy_count=len(values),
                   hy_rank=round(sum(v <= values[-1] for v in values) / len(values) * 100))
    return out


def _signed(value, unit):
    return "미확인" if value is None else f"{value:+.2f}{unit}"


def panel(package):
    doc = read(package)
    info = summary(doc)
    out = ['<section id="rates-panel"><h2>금리와 변동성</h2>']
    if info["day"] is None and info["vix"] is None and info["hy"] is None:
        out.append('<p>아직 받은 자료가 없습니다. 예약 수집이 한 번 돌거나 '
                   '<code>python3 -m private_accounts rates --refresh</code>를 실행하면 채워집니다.</p>')
    else:
        cells = []
        if info["day"] is not None:
            cells += [("미 국채 2년", f'{info["y2"]:.2f}%', f'20거래일 {_signed(info["y2_change"], "%p")}'),
                      ("미 국채 10년", f'{info["y10"]:.2f}%', f'20거래일 {_signed(info["y10_change"], "%p")}'),
                      ("10년−2년 기울기", f'{info["slope"]:+.2f}%p', f'20거래일 {_signed(info["slope_change"], "%p")}')]
        if info["vix"] is not None:
            cells.append(("VIX 종가", f'{info["vix"]:.2f}', f'20거래일 {_signed(info["vix_change"], "")}'))
        if info["hy"] is not None:
            cells.append(("미 하이일드 스프레드", f'{info["hy"]:.2f}%',
                          f'20영업일 {_signed(info["hy_change"], "%p")} · {info["hy_count"]}일 중 백분위 {info["hy_rank"]}'))
        out.append('<div class="rate-grid">' + "".join(
            f'<div><small>{escape(label)}</small><b>{escape(value)}</b><small>{escape(note)}</small></div>'
            for label, value, note in cells) + '</div>')
        notes = []
        if info["day"] is not None:
            notes.append(f'금리 기준일 {info["day"]} · 출처 {info["origin"]} · {info["cross"]}')
        if info["vix_day"] is not None:
            notes.append(f'VIX 기준일 {info["vix_day"]} · 출처 Cboe')
        if info["hy_day"] is not None:
            notes.append(f'하이일드 기준일 {info["hy_day"]} · 출처 FRED(ICE BofA)')
        out.append(f'<p><small>{escape(" · ".join(notes))}</small></p>')
    states = " · ".join(f'{label} {escape(str((doc.get(key) or {}).get("status", "기록 없음")))}'
                        for key, label in (("treasury", "재무부"), ("fred", "FRED"), ("vix", "Cboe"),
                                           ("hy", "FRED 하이일드")))
    out.append(f'<p><small>수집 상태: {states}. 한국 국채 금리와 한·미 금리차는 한국은행 통계 키가 있어야 받을 수 있어 표시하지 않습니다.</small></p>'
               f'<p><small><a href="{TREASURY_PAGE}" rel="noreferrer">재무부 원문</a> · '
               f'<a href="{VIX_PAGE}" rel="noreferrer">Cboe 원문</a></small></p>')
    return "".join(out) + "</section>"
