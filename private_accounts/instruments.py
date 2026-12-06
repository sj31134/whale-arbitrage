"""상품 분류: 금, 레버리지·인버스, 분산 ETF. 종목 집중과 위기 충격 계산에 쓴다(CLAUDE.md 2절).

공개 상품 목록만 담는다. 보유 목록을 입력으로 받지 않으며, 보유분과의 대조는 부르는 쪽의 로컬 코드에서 한다.
계좌 원장이 종목명을 기호로 쓰는 경우가 있어 코드·티커 목록과 이름 규칙을 함께 둔다.

- 분산 ETF·금·지수 레버리지·인버스는 단일 종목 집중에서 뺀다. 구성 종목 비중 원천이 없어 펼치지는 못한다.
- 단일종목 레버리지 상품은 기초 종목 노출 × 배율로 센다. 인버스는 음수 배율이다.
- 위기 충격에서 레버리지·인버스는 기초 충격 × 배율로 근사한다. 경로 의존과 변동성 끌림은 넣지 않는다.
"""

import re

# 기호 → (기초, 배율). 배율이 음수면 인버스다.
LEVERAGED = {
    "122630": ("KOSPI200", 2),      # KODEX 레버리지
    "114800": ("KOSPI200", -1),     # KODEX 인버스
    "123310": ("KOSPI200", -1),     # TIGER 인버스
    "252670": ("KOSPI200", -2),     # KODEX 200선물인버스2X
    "252710": ("KOSPI200", -2),     # TIGER 200선물인버스2X
    "233740": ("KOSDAQ150", 2),     # KODEX 코스닥150레버리지
    "251340": ("KOSDAQ150", -1),    # KODEX 코스닥150선물인버스
    "SSO": ("SPX", 2), "UPRO": ("SPX", 3), "SH": ("SPX", -1), "SDS": ("SPX", -2), "SPXU": ("SPX", -3),
    "QLD": ("NDX", 2), "TQQQ": ("NDX", 3), "PSQ": ("NDX", -1), "QID": ("NDX", -2), "SQQQ": ("NDX", -3),
    "SOXL": ("SOX", 3), "SOXS": ("SOX", -3),
    "NVDL": ("NVDA", 2), "NVDU": ("NVDA", 2), "TSLL": ("TSLA", 2), "CONL": ("COIN", 2), "MSTU": ("MSTR", 2),
}
# 지수 기초와 그 통화. 이름 규칙으로만 알 수 있는 국내 지수 상품은 KR_INDEX로 둔다.
INDEXES = {"KOSPI200": "KRW", "KOSDAQ150": "KRW", "KR_INDEX": "KRW", "KR_SEMI": "KRW",
           "SPX": "USD", "NDX": "USD", "SOX": "USD"}
AI_INDEXES = frozenset({"SOX", "KR_SEMI"})
GOLD = frozenset({"GLD", "IAU", "GLDM", "SGOL", "IAUM",
                  "132030",   # KODEX 골드선물(H)
                  "319640",   # TIGER 골드선물(H)
                  "411060"})  # ACE KRX금현물
INDEX_ETFS = frozenset({
    "069500", "102110", "148020", "278530", "229200", "091160", "091230",
    "SPY", "VOO", "IVV", "QQQ", "QQQM", "VTI", "DIA", "IWM", "SOXX", "SMH", "XLK", "SCHD",
    "VEA", "VWO", "EWY", "SGOV", "BIL", "SHV", "TLT", "IEF", "SHY", "AGG", "BND",
})
ETF_BRANDS = ("KODEX", "TIGER", "ACE ", "RISE", "SOL ", "PLUS", "HANARO", "KOSEF", "ARIRANG", "KIWOOM",
              "KBSTAR", "TIMEFOLIO", "WON ")
# 국내 지수 레버리지·인버스 상품명의 기초 지수. 앞에 있는 이름을 먼저 본다.
INDEX_NAMES = (("필라델피아반도체", "SOX"), ("미국반도체", "SOX"), ("나스닥", "NDX"), ("S&P", "SPX"),
               ("코스닥", "KOSDAQ150"), ("반도체", "KR_SEMI"), ("200", "KOSPI200"))
# 국내 단일종목 레버리지·인버스 상품명에서 기초 종목을 찾는 이름(긴 이름을 먼저 본다).
# 종목코드로 바꿔 같은 종목의 원주 보유분과 합산한다.
STOCK_NAMES = {"삼성전자우": "005935", "삼성전자": "005930", "SK하이닉스": "000660", "HD현대일렉트릭": "267260",
               "한화에어로스페이스": "012450", "현대차": "005380", "LG에너지솔루션": "373220", "셀트리온": "068270",
               "NAVER": "035420", "카카오": "035720"}


def profile(symbol):
    """kind(stock·index_etf·gold·leveraged), underlying, multiplier, index(단일 종목 집중에서 빼는지)."""
    raw = str(symbol or "").strip()
    key = raw.upper()
    if key in LEVERAGED:
        base, multiplier = LEVERAGED[key]
        return dict(kind="leveraged", underlying=base, multiplier=multiplier, index=base in INDEXES)
    if key in GOLD or "금현물" in raw or ("골드" in raw and (key.startswith(ETF_BRANDS) or "선물" in raw)):
        return dict(kind="gold", underlying=None, multiplier=1, index=True)
    if "인버스" in raw or "레버리지" in raw:
        multiplier = -1 if "인버스" in raw else 2
        if re.search(r"2\s*X|2배", raw, re.IGNORECASE):
            multiplier = 2 if multiplier > 0 else -2
        base = next((code for name, code in STOCK_NAMES.items() if name in raw), None)
        index = base or next((code for name, code in INDEX_NAMES if name in key), "KR_INDEX")
        return dict(kind="leveraged", underlying=index, multiplier=multiplier, index=base is None)
    if key in INDEX_ETFS or key.startswith(ETF_BRANDS):
        return dict(kind="index_etf", underlying=None, multiplier=1, index=True)
    return dict(kind="stock", underlying=None, multiplier=1, index=False)


def holding_key(symbol, code):
    """종목 집중을 합산할 열쇠. 국내 종목은 이름·코드 어느 쪽으로 적혀도 종목코드로 모은다."""
    name = str(symbol or "").strip()
    code = str(code or "").strip().upper()
    if name in STOCK_NAMES:
        return STOCK_NAMES[name]
    return code if code.isdigit() and len(code) == 6 else name.upper()


def lookup(*symbols):
    """여러 기호(상품 코드, 원장 기호·이름) 가운데 처음으로 분류되는 것을 쓴다. 없으면 개별 종목."""
    for symbol in symbols:
        found = profile(symbol)
        if found["kind"] != "stock":
            return found
    return profile(symbols[0] if symbols else "")
