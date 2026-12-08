"""Public-market screens. Inputs are completed session dates, never a private watchlist."""
import json
import re
import statistics
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

from . import analyst_feeds as feeds, market_prices

ZONE = {"KR": ZoneInfo("Asia/Seoul"), "US": ZoneInfo("America/New_York")}
# Listed sector funds are samples, not cash flows or a full industry census.
SECTORS = {
    "KR": {"091160.KS": "반도체", "091170.KS": "은행", "117680.KS": "철강", "140710.KS": "운송"},
    "US": dict(XLK="기술", XLF="금융", XLE="에너지", XLV="헬스케어", XLI="산업재",
               XLY="임의소비재", XLP="필수소비재", XLC="커뮤니케이션", XLU="유틸리티",
               XLB="소재", XLRE="부동산 업종", SOXX="반도체"),
}
STOCKS = {"KR": {"005930.KS":"삼성전자", "000660.KS":"SK하이닉스", "005380.KS":"현대차"},
          "US": {"AAPL":"Apple", "NVDA":"NVIDIA", "MSFT":"Microsoft", "AMZN":"Amazon", "JPM":"JPMorgan"}}
TOKEN_SAMPLE = ("AAPL", "NVDA", "TSLA", "SPY")
TOKEN_URL = ("https://api.kraken.com/0/public/Ticker?asset_class=tokenized_asset&pair="
             + ",".join(s+"xUSD" for s in TOKEN_SAMPLE))
LIMIT = 5


def number(value):
    return float(feeds.num(str(value).replace(",", "")))


def spread_bps(bid, ask):
    bid, ask = number(bid), number(ask)
    if not 0 < bid <= ask:
        raise ValueError("비정상 호가")
    return round(20000 * (ask-bid) / (ask+bid), 3)


def listing(feed, data, day):
    market = "KR" if feed in market_prices.KOREA else "US"
    rows = []
    for item in json.loads(data)["stocks"]:
        try:
            at = datetime.fromisoformat(item["localTradedAt"])
            if (at.utcoffset() is None or at.astimezone(ZONE[market]).date().isoformat() != day
                    or item.get("marketStatus") not in ("CLOSE", "CLOSED", "END")):
                continue
            symbol = market_prices.listing_symbol(feed, item)
            move = number(item["fluctuationsRatio"])
            rows.append(dict(market=market, kind="종목", symbol=symbol, name=item["stockName"], day=day,
                             change_pct=move, source=market_prices.endpoint(feed), basis=feed+" 시총 첫 페이지"))
        except (KeyError, ValueError, TypeError, ArithmeticError):
            continue
    return rows


def _fill_closed_bar(doc, quote, adjusted, i, market, day):
    """Yahoo 일봉이 마지막 날 종가만 비워 보내는 경우가 있다(2026-11-30 XLC·XLRE).

    같은 응답의 시세 메타가 그날 정규장 종료 시각 이후의 가격을 주면 그 값으로 채운다.
    정규장이 끝나기 전이거나 날짜가 다르면 채우지 않는다.
    """
    if quote["close"][i] is not None and adjusted[i] is not None:
        return False
    meta = doc["meta"]
    try:
        at = int(meta["regularMarketTime"])
        end = int(meta["currentTradingPeriod"]["regular"]["end"])
        price = number(meta["regularMarketPrice"])
    except (KeyError, TypeError, ValueError):
        return False
    if (price <= 0 or at < end or datetime.fromtimestamp(at, ZONE[market]).date().isoformat() != day
            or datetime.fromtimestamp(end, ZONE[market]).date().isoformat() != day):
        return False
    if quote["close"][i] is None:
        quote["close"][i] = price
    if adjusted[i] is None:
        adjusted[i] = price
    for key, field in (("high", "regularMarketDayHigh"), ("low", "regularMarketDayLow")):
        if quote[key][i] is None and meta.get(field) is not None:
            quote[key][i] = meta[field]
    return True


def chart(market, symbol, label, kind, data, day, source):
    doc = json.loads(data)["chart"]["result"][0]
    if doc["meta"]["symbol"].upper() != symbol:
        raise ValueError("공개 종목 식별 불일치")
    q = doc["indicators"]["quote"][0]
    adjusted = doc["indicators"]["adjclose"][0]["adjclose"]
    entries = []
    for i, stamp in enumerate(doc["timestamp"]):
        d = datetime.fromtimestamp(stamp, ZONE[market]).date().isoformat()
        if d <= day:
            entries.append((d, i))
    entries.sort()
    if len(entries) < 2 or entries[-1][0] != day or len({d for d, _ in entries}) != len(entries):
        return []
    ids = [i for _, i in entries]
    i, prev = ids[-1], ids[-2]
    filled = _fill_closed_bar(doc, q, adjusted, i, market, day)
    def positive(value):
        n = number(value)
        if n <= 0:
            raise ValueError("가격 누락")
        return n
    last = positive(adjusted[i])
    change = (last/positive(adjusted[prev]) - 1)*100
    r = dict(market=market, kind=kind, symbol=symbol.partition(".")[0], name=label, day=day,
             change_pct=round(change, 3), basis="배당·분할 조정 종가", source=source)
    if filled:
        r["close_note"] = "일봉 종가 누락 · 정규장 종료 후 시세 메타의 가격으로 보완"
    high, low, close = (positive(q[k][i]) for k in ("high","low","close"))
    if low <= close <= high:
        r["range_pct"] = round((high-low)/close*100, 3)
    if len(ids) >= 6 and adjusted[ids[-6]]:
        r["five_day_pct"] = round((last/positive(adjusted[ids[-6]])-1)*100, 3)
    if len(ids) >= 22 and all(adjusted[j] and number(adjusted[j]) > 0 for j in ids[-22:]):
        prior = [100*(positive(adjusted[b])/positive(adjusted[a])-1)
                 for a,b in zip(ids[-22:-2],ids[-21:-1])]
        sd = statistics.stdev(prior)
        if sd > 0:
            r["prior_daily_sigma_pct"] = round(sd, 3)
            r["z"] = round((change-statistics.mean(prior))/sd, 3)
    if len(ids) >= 21 and all(q["volume"][j] is not None for j in ids[-21:]):
        volumes = [number(q["volume"][j]) for j in ids[-21:]]
        median = statistics.median(volumes[:-1])
        if median > 0 and min(volumes) >= 0:
            r["volume_multiple"] = round(volumes[-1]/median, 3)
    return [r]


class Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell = [], [], None
    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row = []
        if tag in ("th","td"):
            self.cell = []
    def handle_data(self, text):
        if self.cell is not None:
            self.cell.append(text)
    def handle_endtag(self, tag):
        if tag in ("th","td") and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        if tag == "tr" and self.row:
            self.rows.append(self.row)


def program(data, day, venue, source):
    try:
        html = data.decode("utf-8")
    except UnicodeDecodeError:
        html = data.decode("cp949")
    table = Table()
    table.feed(html)
    header = "".join("".join(row) for row in table.rows if not re.search(r"\d", "".join(row)))
    units = re.search(r"단위\s*[:：]?\s*(백만원|억원)", re.sub(r"<[^>]+>", " ", html))
    groups = re.search(r"(?<!비)차익.*?비차익.*?(?:전체|합계)", header)
    net_columns = any(len(row) >= 9 and all("순매수" in row[-9:][i] for i in (2,5,8))
                      for row in table.rows)
    if not units or not groups or not net_columns:
        raise ValueError("프로그램매매 헤더·단위 미확인")
    rows = []
    for row in table.rows:
        if len(row) != 10 or not re.fullmatch(r"(\d{2}|\d{4})\.\d{2}\.\d{2}", row[0]):
            continue
        key = ("20"+row[0] if len(row[0])==8 else row[0]).replace(".","-")
        if key <= day:
            rows.append((key, [number(row[i]) for i in (3,6,9)]))
    rows.sort(reverse=True)
    if not rows or rows[0][0] != day or len({r[0] for r in rows}) != len(rows):
        return []
    days = rows[:5]
    return [dict(venue=venue, day=day, category=label, unit=units[1], net=rows[0][1][i],
                 five_day_net=round(sum(r[1][i] for r in days), 3) if len(days)==5 else None,
                 sample_days=[r[0] for r in days], source=source)
            for i,label in enumerate(("차익","비차익","전체"))]


PROGRAM_DAILY = "https://stock.minemelon.com/?indicator=t1633"


class ProgramTables(Table):
    """Bind rows to the venue printed in the daily table title or caption."""
    def __init__(self):
        super().__init__()
        self.title = None
        self.venue = None
        self.tables = {}

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag in ("h2", "h3", "caption"):
            self.title = []
        if tag == "table":
            self.rows = []

    def handle_data(self, text):
        super().handle_data(text)
        if self.title is not None:
            self.title.append(text)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag in ("h2", "h3", "caption") and self.title is not None:
            title = "".join(self.title).strip()
            match = re.match(r"(코스피|코스닥)\s*프로그램매매 일별 추이", title)
            self.venue = {"코스피": "KOSPI", "코스닥": "KOSDAQ"}[match[1]] if match else None
            self.title = None
        if tag == "table" and self.venue and self.rows:
            self.tables[self.venue] = self.rows
            self.venue = None


def daily_program(data, venue, day):
    parser = ProgramTables()
    parser.feed(data.decode("utf-8"))
    table = parser.tables.get(venue, [])
    if not table:
        return []
    header = [re.sub(r"\s+", "", col) for col in table[0]]
    names = ["차익거래순매수(백만원)", "비차익거래순매수(백만원)", "전체순매수(백만원)"]
    indexes = [header.index(key) for key in names]
    dates = {}
    for row in table[1:]:
        dt = row[header.index("일자")].split()[0]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt) or dt > day:
            continue
        values = [int(row[i].replace(",", "")) for i in indexes]
        if dt in dates or abs(values[0] + values[1] - values[2]) > 2:
            raise ValueError("거래일 또는 순매수 합계 불일치")
        dates[dt] = values
    if day not in dates:
        return []
    days = sorted(dates, reverse=True)[:5]
    return [dict(venue=venue, day=day, category=label, unit="백만원", net=dates[day][i],
                 five_day_net=sum(dates[d][i] for d in days) if len(days) == 5 else None,
                 sample_days=days, source=PROGRAM_DAILY,
                 daily_net={d: dates[d][i] for d in sorted(dates)[-10:]})
            for i, label in enumerate(("차익", "비차익", "전체"))]


# 한국경제 마켓의 프로그램매매 화면. 로그인·키 없이 열리고, 페이지에 넣어 둔 Nuxt 초기 상태에
# 코스피·코스닥 일별 차익·비차익 매수·매도 금액(백만원)이 들어 있다. 같은 자료의 JSON 주소는 403이라
# 쓰지 않는다. 재배포 금지 조건이 있어 이 개인 화면 안에서만 쓰고 저장소·배포 자료에는 값을 싣지 않는다.
# 2026-11-27 대조: 차익은 기존 원천(minemelon, LS t1633)과 같고 비차익은 0.1% 안에서 다르다.
PROGRAM_HANKYUNG = "https://markets.hankyung.com/investment/program-trading"
_JS_NUMBER = re.compile(r"-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _nuxt_state(html):
    """Return (body, names) of window.__NUXT__=(function(<params>){...}(<literal args>)).

    Only plain literals are accepted as arguments; anything else is a format change.
    """
    start = html.find("window.__NUXT__=(function(")
    if start < 0:
        raise ValueError("Nuxt 초기 상태 없음")
    end = html.find("</script>", start)
    blob = html[start:end if end > 0 else None]
    params = blob[len("window.__NUXT__=(function("):blob.index(")")].split(",")
    cut = blob.rfind("}(")
    tail = blob[cut + 2:blob.rfind("))")]
    tokens = re.findall(r'"(?:[^"\\]|\\.)*"|[^,]+', tail)
    literals = {"true": True, "false": False, "null": None}
    args = []
    for tok in tokens:
        if tok.startswith('"'):
            args.append(json.loads(tok))
        elif tok in literals:
            args.append(literals[tok])
        elif _JS_NUMBER.fullmatch(tok):
            args.append(float(tok))
        else:
            raise ValueError("Nuxt 인자 형식 미확인")
    if len(args) != len(params):
        raise ValueError("Nuxt 인자 수 불일치")
    return blob[:cut], dict(zip(params, args))


def hankyung_close(data, venue, day):
    """지수 마감 원문의 거래대금(백만원)과 상승·하락·보합 합계만 읽는다."""
    html = data.decode("utf-8")
    if "거래대금(백만)" not in html:
        raise ValueError("지수 거래대금 단위 확인")
    body, names = _nuxt_state(html)
    def fields(key):
        match = re.search(key + r":\{([^{}]*)\}", body)
        if not match:
            raise ValueError("지수 원문 형식 확인")
        result = {}
        for pair in match[1].split(","):
            name, token = pair.split(":", 1)
            result[name] = names.get(token, token.strip('"'))
        return result
    trade, stats = fields("index_trader"), fields("index_updown")
    code = {"KOSPI": "1001", "KOSDAQ": "2001"}[venue]
    if str(trade["upcode"]) != code or str(stats["upcode"]) != code:
        raise ValueError("마감 시장 식별 불일치")
    if str(trade["workdate"]) != day.replace("-", ""):
        return None
    stamp = str(trade["chetime"])
    # 장 종료 뒤에는 체결시각 칸이 '888100' 같은 종료 표지로 바뀐다(2026-12-08 16:00·16:30 KST 관측).
    # 시각이 없으므로 observed는 비우고 호출자가 독립 원천의 같은 날 마감 시각으로 채운다.
    at = None
    if not re.fullmatch(r"888\d{3}", stamp):
        at = datetime.strptime(str(trade["workdate"]) + stamp, "%Y%m%d%H%M%S")
        if at.strftime("%H%M") < "1530":
            return None
    up, down, flat, total, upper, lower = (int(stats[k]) for k in
        ("upcnt", "downcnt", "nochgcnt", "totcount", "topcnt", "botcnt"))
    amount = int(trade["amount"])
    if (amount <= 0 or min(up, down, flat, upper, lower) < 0 or total <= 0
            or up + down + flat != total or upper > up or lower > down):
        raise ValueError("시장 폭·거래대금 확인")
    return dict(turnover=amount * 1_000_000, up=up, down=down, flat=flat,
                observed=at and at.replace(tzinfo=ZONE["KR"]).isoformat())


def hankyung_program(data, venue, day):
    body, names = _nuxt_state(data.decode("utf-8"))
    key = {"KOSPI": "kospiProgramInvestments", "KOSDAQ": "kosdaqProgramInvestments"}[venue]
    found = re.search(key + r":\{data:\[(.*?)\]\}", body)
    if not found:
        raise ValueError("프로그램매매 표 없음")
    fields = ("mrg_bids_amt", "mrg_asks_amt", "nmg_bids_amt", "nmg_asks_amt")
    dates = {}
    for raw in re.findall(r"\{([^{}]*)\}", found[1]):
        row = {}
        for pair in raw.split(","):
            name, value = pair.split(":", 1)
            row[name] = float(value) if _JS_NUMBER.fullmatch(value) else names[value]
        stamp = str(row["workdate"])
        if not re.fullmatch(r"\d{8}", stamp) or not all(isinstance(row[f], (int, float)) for f in fields):
            raise ValueError("프로그램매매 행 형식 미확인")
        dt = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}"
        if dt > day:
            continue
        if dt in dates:
            raise ValueError("거래일 중복")
        arb = row["mrg_bids_amt"] - row["mrg_asks_amt"]
        rest = row["nmg_bids_amt"] - row["nmg_asks_amt"]
        dates[dt] = [round(arb), round(rest), round(arb + rest)]
    if day not in dates:
        return []
    days = sorted(dates, reverse=True)[:5]
    return [dict(venue=venue, day=day, category=label, unit="백만원", net=dates[day][i],
                 five_day_net=sum(dates[d][i] for d in days) if len(days) == 5 else None,
                 sample_days=days, source=PROGRAM_HANKYUNG,
                 daily_net={d: dates[d][i] for d in sorted(dates)[-10:]})
            for i, label in enumerate(("차익", "비차익", "전체"))]


def token_book(data, checked):
    obj = json.loads(data)
    if obj["error"]:
        raise ValueError("공개 호가 응답 오류")
    rows = []
    for symbol in TOKEN_SAMPLE:
        row = next((v for k,v in obj["result"].items() if k.upper()==symbol+"XUSD"), None)
        if not row:
            continue
        try:
            spread = spread_bps(row["b"][0], row["a"][0])
        except (ValueError, ArithmeticError, KeyError, IndexError):
            continue
        rows.append(dict(market="XT",kind="토큰",symbol=symbol+"x",name=symbol+"x",venue="Kraken USD",
                         bid=row["b"][0],ask=row["a"][0],spread_bps=spread,observed=checked.isoformat(),
                         day=checked.astimezone(timezone.utc).date().isoformat(),basis="조회 순간 · 원천 호가시각 미제공",source=TOKEN_URL))
    return rows


def collect(days, fetcher=feeds.fetch, *, selected=None):
    jobs = []
    for feed in (*market_prices.KOREA,*market_prices.AMERICA):
        m = "KR" if feed in market_prices.KOREA else "US"
        jobs.append((feed,market_prices.endpoint(feed),"moves",lambda b,f=feed,d=days[m]: listing(f,b,d)))
    for m in ZONE:
        for kind,items in (("섹터 ETF 표본",SECTORS[m]),("종목",STOCKS[m])):
            for symbol,label in items.items():
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=3mo&interval=1d"
                jobs.append((symbol,url,"moves",lambda b,m=m,s=symbol,n=label,k=kind,u=url: chart(m,s,n,k,b,days[m],u)))
    jobs.append(("Kraken xStocks",TOKEN_URL,"spreads",lambda b: token_book(b,datetime.now(timezone.utc))))
    if selected is not None:
        jobs = [job for job in jobs if job[0] in selected]
    def run(job):
        key,url,section,parse = job
        try:
            rows = parse(fetcher(dict(kind="quotes",url=url)))
            status = "확인" if rows else "해당 기준일·유효 관측 없음"
            if section == "spreads" and 0 < len(rows) < len(TOKEN_SAMPLE):
                status = "일부 호가 누락"
        except HTTPError as e:
            rows,status = [],f"HTTP {e.code}"
        except (OSError,URLError):
            rows,status = [],"연결 실패"
        except (ValueError,ArithmeticError,KeyError,IndexError,TypeError,AttributeError):
            rows,status = [],"원천 형식·자료 확인 필요"
        return key,section,status,rows
    with ThreadPoolExecutor(max_workers=5) as pool:
        result = list(pool.map(run,jobs))
    observations = {k:dict(section=s,status=status,rows=rows) for k,s,status,rows in result}
    # The former Naver programDealTrendDay endpoint returns 410. Both venues share one
    # document per source; validate each venue independently. 한경 화면을 먼저 읽고,
    # 확인되지 않은 시장만 예전 원천(minemelon)으로 한 번 더 시도한다.
    pending = [v for v in market_prices.KOREA if selected is None or "프로그램 " + v in selected]
    results = {}
    for url, parse in ((PROGRAM_HANKYUNG, hankyung_program), (PROGRAM_DAILY, daily_program)):
        if not pending:
            break
        try:
            raw, error = fetcher(dict(kind="quotes", url=url)), None
        except HTTPError as exc:
            raw, error = None, f"HTTP {exc.code}"
        except (OSError, ValueError):
            raw, error = None, "프로그램 일별 표 수신 실패"
        for venue in pending:
            rows = []
            if raw is None:
                status = error
            else:
                try:
                    rows = parse(raw, venue, days["KR"])
                    status = "확인" if rows else "프로그램 일별 표 해당일 없음"
                except (ValueError, KeyError, IndexError, TypeError, ArithmeticError, UnicodeDecodeError):
                    status = "프로그램 일별 표 형식 미확인"
            results[venue] = dict(section="program", status=status, rows=rows)  # 마지막으로 시도한 원천의 상태
        pending = [v for v in pending if results[v]["status"] != "확인"]
    for venue, value in results.items():
        observations["프로그램 " + venue] = value
    return observations


def rankings(feeds_by_key):
    # Keep distinct return definitions in separate samples. Rank both tails by magnitude.
    groups = {}
    for feed in feeds_by_key.values():
        if feed["section"] != "moves":
            continue
        for r in feed["rows"]:
            key = (r["market"],r["day"],r["kind"],r["basis"])
            groups.setdefault(key,{})[r["symbol"]] = r
    result = []
    for (m,day,kind,basis),by_symbol in sorted(groups.items()):
        flags = [r for r in by_symbol.values() if abs(r["change_pct"]) >= 3 or abs(r.get("z",0)) >= 2
                 or r.get("range_pct",0) >= 5]
        result.append(dict(market=m,day=day,kind=kind,basis=basis,coverage=len(by_symbol),flagged=len(flags),
                           leaders=sorted(flags,key=lambda r:(-abs(r["change_pct"]),r["symbol"]))[:LIMIT]))
    return result
