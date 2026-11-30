"""Independent per-share scenarios from a published, source-tagged equities report."""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import ipaddress
import math
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from agents import intelligence as intel


MODEL = "reported_eps_multiple_v1"
SOTP = "published_sotp_scenarios_v1"
MODELS = (MODEL, SOTP)


def public_document(url):
    if not isinstance(url, str) or any(c.isspace() or c == chr(92) for c in url):
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port or not parsed.path.strip("/"):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return "." in host and not host.endswith((".local", ".internal", ".localhost"))
    except ValueError:
        return False


def _filing(url, market):
    if not public_document(url):
        return False
    link = urlsplit(url)
    host = (link.hostname or "").lower()
    if market == "US":
        return host in ("www.sec.gov", "sec.gov") and bool(re.fullmatch(
            r"/Archives/edgar/data/\d+/\d{18}/[^/]+\.(?:htm|html|xml)", link.path, re.I))
    if host == "opendart.fss.or.kr":
        return link.path == "/xbrl/viewer/main.do" and bool(re.fullmatch(r"rcpNo=\d{14}", link.query))
    if host in ("dart.fss.or.kr", "englishdart.fss.or.kr"):
        return (link.path in ("/dsaf001/main.do", "/dsbh001/main.do")
                and bool(re.search(r"(?:^|&)rcpNo=\d{14}(?:&|$)", link.query, re.I)))
    return host == "kind.krx.co.kr" and link.path.startswith("/external/") and link.path.endswith(".htm")


def _positive(raw):
    number = Decimal(raw)
    if not number.is_finite() or not Decimal("1e-12") <= number <= Decimal("1e15"):
        raise ValueError
    return number


def _latest(reports, market, symbol, cutoff):
    subject = f"{market}:{symbol}"
    found = []
    for key, row in reports.items():
        if not isinstance(row, dict) or row.get("desk") != "equities":
            continue
        tagged = []
        for src in row.get("sources") or ():
            if not isinstance(src, dict) or not isinstance(src.get("label"), str):
                continue
            fields = src["label"].split()
            if len(fields) >= 2 and fields[0] in ("EPS", "PE", "SOTP", "FX", "ADR") and fields[1] == subject:
                tagged.append((fields, src))
        if not tagged:
            continue
        try:
            published = datetime.fromisoformat(row["published"])
            observed = datetime.fromisoformat(row["as_of"])
            if observed <= published <= cutoff:
                found.append((observed, published, key, row, tagged))
        except (KeyError, ValueError, TypeError):
            continue
    return max(found, key=lambda item: item[:3]) if found else None


def review(reports, market, symbol, currency, cutoff, report_id=None):
    found = _latest(reports, market, symbol, cutoff)
    if not found:
        return None, "공개 평가 근거 대기"
    as_of, published, key, row, tagged = found
    by_tag = {fields[0]: (fields, src) for fields, src in tagged}
    if report_id and key != report_id:
        return None, "보고서 변경"
    if row.get("status") != "검토 완료":
        return None, "보고서 재검토"
    if len(by_tag) != len(tagged):
        return None, "중복 근거"
    tags = set(by_tag)
    if tags not in ({"EPS", "PE"}, {"EPS", "PE", "FX", "ADR"}, {"EPS", "SOTP"}):
        return None, "공시·평가 근거 일부 미확인"
    method = "SOTP" if "SOTP" in tags else "PE"
    try:
        eps_fields, eps_source = by_tag["EPS"]
        _, _, unit, fiscal_end, eps = eps_fields
        fields, scenario_source = by_tag[method]
        if method == "SOTP":
            _, _, value_unit, low, base, high, valid_until = fields
            if value_unit != f"{currency}/share":
                raise ValueError
        else:
            _, _, low, base, high, valid_until = fields
        end = date.fromisoformat(fiscal_end)
        valid = date.fromisoformat(valid_until)
        zone = intel.KST if market == "KR" else ZoneInfo("America/New_York")
        day = cutoff.astimezone(zone).date()
        filing_time = datetime.fromisoformat(eps_source["as_of"])
        scenario_time = datetime.fromisoformat(scenario_source["as_of"])
        if not (_filing(eps_source.get("url"), market) and public_document(scenario_source.get("url"))
                and scenario_source["url"].split("#")[0] != eps_source["url"].split("#")[0]
                and filing_time <= as_of and cutoff - timedelta(days=366) <= scenario_time <= as_of
                and end <= filing_time.astimezone(zone).date() and end >= day - timedelta(days=548)
                and day <= valid <= (as_of + timedelta(days=366)).astimezone(zone).date()):
            raise ValueError
        extra = {}
        earnings = Decimal(eps)
        if not earnings.is_finite() or earnings.copy_abs() > Decimal("1e15"):
            raise ValueError
        if "FX" in tags:
            _, _, fx_unit, fx_end, fx = by_tag["FX"][0]
            _, _, adr_unit, ratio = by_tag["ADR"][0]
            if (market != "US" or unit == f"{currency}/share" or not re.fullmatch(r"[A-Z]{3}/share", unit)
                    or fx_unit != f"{unit[:3]}/{currency}" or fx_end != fiscal_end or adr_unit != "shares/ADR"):
                raise ValueError
            for tag in ("FX", "ADR"):
                src = by_tag[tag][1]
                if not (_filing(src.get("url"), market) and datetime.fromisoformat(src["as_of"]) <= as_of):
                    raise ValueError
            extra.update(reported_eps=eps, reported_unit=unit, average_fx=fx, fx_unit=fx_unit,
                         shares_per_adr=ratio, fx_url=by_tag["FX"][1]["url"], adr_url=by_tag["ADR"][1]["url"])
            earnings = earnings * _positive(ratio) / _positive(fx)
        elif unit != f"{currency}/share":
            raise ValueError
        if method == "PE" and earnings <= 0:
            return None, "공시 EPS 0 이하 · P/E 적용 불가"
        if method == "PE":
            earnings = _positive(earnings)
        bear, mid, bull = map(_positive, (low, base, high))
        if not bear < mid < bull:
            raise ValueError
    except (InvalidOperation, KeyError, TypeError, ValueError, OverflowError):
        return None, "출처·단위·기간 또는 시나리오 부적합"
    value = dict(report=key, market=market, symbol=symbol, currency=currency, unit=f"{currency}/share",
                 fiscal_end=fiscal_end, eps=str(earnings), filing_url=eps_source["url"],
                 filing_as_of=eps_source["as_of"], as_of=as_of.isoformat(), published=published.isoformat(),
                 valid_until=valid_until, **extra)
    levels = [str(bear), str(mid), str(bull)]
    if method == "PE":
        value.update(multiples=levels, multiple_url=scenario_source["url"], multiple_as_of=scenario_source["as_of"])
    else:
        value.update(method=SOTP, scenario_prices=levels, scenario_url=scenario_source["url"],
                     scenario_as_of=scenario_source["as_of"])
    return value, "원문 검증"


def valuation(reports, market, symbol, currency, cutoff, report_id=None):
    """Reconstruct the newest reviewed report actually published by the cutoff."""
    return review(reports, market, symbol, currency, cutoff, report_id)[0]


def scenarios(value, entry):
    """The price is used only for comparing the independently derived scenarios."""
    output = dict(valuation=value, valuation_model=value.get("method", MODEL) if value else None, floor_price=None,
                  target_price=None, bull_price=None, upside_pct=None, downside_pct=None,
                  margin_pct=None, asymmetry=None)
    if value:
        price = Decimal(str(entry))
        if value.get("method") == SOTP:
            low, base, high = map(Decimal, value["scenario_prices"])
        else:
            low, base, high = (Decimal(value["eps"]) * Decimal(x) for x in value["multiples"])
        down = max(Decimal(0), (1 - low / price) * 100)
        up = (base / price - 1) * 100
        ratio = float(up / down) if down > 0 else None
        output.update(floor_price=float(low), target_price=float(base), bull_price=float(high),
                      downside_pct=float(down), upside_pct=float(up), margin_pct=float((1 - price / base) * 100),
                      asymmetry=ratio if ratio is not None and math.isfinite(ratio) else None)
    return output
