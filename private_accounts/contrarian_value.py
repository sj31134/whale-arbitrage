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
    if host in ("dart.fss.or.kr", "englishdart.fss.or.kr"):
        return (link.path in ("/dsaf001/main.do", "/dsbh001/main.do")
                and bool(re.search(r"(?:^|&)rcpNo=\d{14}(?:&|$)", link.query, re.I)))
    return host == "kind.krx.co.kr" and link.path.startswith("/external/") and link.path.endswith(".htm")


def _positive(raw):
    number = Decimal(raw)
    if not number.is_finite() or not Decimal("1e-12") <= number <= Decimal("1e15"):
        raise ValueError
    return number


def valuation(reports, market, symbol, currency, cutoff, report_id=None):
    """Use the newest available tagged report, never silently revive an invalidated older one.

    Sources are analyst-transcribed from the links, not independently fetched here.
    EPS <market:symbol> <CCY/share> <FY-end> <diluted EPS>
    PE <market:symbol> <bear> <base> <bull> <valid-through>
    """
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
            if len(fields) >= 2 and fields[0] in ("EPS", "PE") and fields[1] == subject:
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
    if not found:
        return None
    as_of, published, key, row, tagged = max(found, key=lambda item: item[:3])
    if (report_id and key != report_id) or row.get("status") != "검토 완료" or len(tagged) != 2:
        return None
    try:
        eps_fields, eps_source = next(item for item in tagged if item[0][0] == "EPS")
        pe_fields, pe_source = next(item for item in tagged if item[0][0] == "PE")
        _, _, unit, fiscal_end, eps = eps_fields
        _, _, low, base, high, valid_until = pe_fields
        end = date.fromisoformat(fiscal_end)
        valid = date.fromisoformat(valid_until)
        zone = intel.KST if market == "KR" else ZoneInfo("America/New_York")
        day = cutoff.astimezone(zone).date()
        filing_time = datetime.fromisoformat(eps_source["as_of"])
        multiple_time = datetime.fromisoformat(pe_source["as_of"])
        if not (unit == f"{currency}/share" and _filing(eps_source.get("url"), market)
                and public_document(pe_source.get("url"))
                and pe_source["url"].split("#")[0] != eps_source["url"].split("#")[0]
                and filing_time <= as_of and cutoff - timedelta(days=366) <= multiple_time <= as_of
                and end <= filing_time.astimezone(zone).date() and end >= day - timedelta(days=548)
                and day <= valid <= (as_of + timedelta(days=366)).astimezone(zone).date()):
            return None
        earnings, bear, mid, bull = map(_positive, (eps, low, base, high))
        if not bear < mid < bull:
            return None
    except (InvalidOperation, KeyError, TypeError, ValueError, StopIteration, OverflowError):
        return None
    return dict(report=key, market=market, symbol=symbol, currency=currency, unit=unit,
                fiscal_end=fiscal_end, eps=str(earnings), multiples=[str(bear), str(mid), str(bull)],
                filing_url=eps_source["url"], filing_as_of=eps_source["as_of"],
                multiple_url=pe_source["url"], multiple_as_of=pe_source["as_of"],
                as_of=as_of.isoformat(), published=published.isoformat(), valid_until=valid_until)


def scenarios(value, entry):
    """The price is used only for comparing the independently derived scenarios."""
    output = dict(valuation=value, valuation_model=MODEL if value else None, floor_price=None,
                  target_price=None, bull_price=None, upside_pct=None, downside_pct=None,
                  margin_pct=None, asymmetry=None)
    if value:
        price = Decimal(str(entry))
        eps = Decimal(value["eps"])
        low, base, high = (eps * Decimal(x) for x in value["multiples"])
        down = max(Decimal(0), (1 - low / price) * 100)
        up = (base / price - 1) * 100
        ratio = float(up / down) if down > 0 else None
        output.update(floor_price=float(low), target_price=float(base), bull_price=float(high),
                      downside_pct=float(down), upside_pct=float(up), margin_pct=float((1 - price / base) * 100),
                      asymmetry=ratio if ratio is not None and math.isfinite(ratio) else None)
    return output
