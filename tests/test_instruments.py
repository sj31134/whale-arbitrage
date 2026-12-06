from private_accounts import instruments


def test_listed_leverage_and_inverse_codes_carry_underlying_and_multiplier():
    assert instruments.profile("122630") == dict(kind="leveraged", underlying="KOSPI200", multiplier=2, index=True)
    assert instruments.profile("114800")["multiplier"] == -1
    assert instruments.profile("252670")["multiplier"] == -2
    assert instruments.profile("soxs") == dict(kind="leveraged", underlying="SOX", multiplier=-3, index=True)
    # 단일종목 레버리지는 지수가 아니라 기초 종목으로 센다.
    assert instruments.profile("NVDL") == dict(kind="leveraged", underlying="NVDA", multiplier=2, index=False)


def test_korean_product_names_are_classified_by_rule():
    inverse = instruments.profile("KODEX 200선물인버스2X")
    assert (inverse["kind"], inverse["underlying"], inverse["multiplier"], inverse["index"]) == (
        "leveraged", "KOSPI200", -2, True)
    assert instruments.profile("TIGER 미국나스닥100레버리지(합성)")["underlying"] == "NDX"
    assert instruments.profile("KODEX 레버리지")["underlying"] == "KR_INDEX"
    single = instruments.profile("KODEX 삼성전자우레버리지")
    assert (single["underlying"], single["multiplier"], single["index"]) == ("005935", 2, False)
    semi = instruments.profile("TIGER 반도체레버리지")
    assert semi["underlying"] == "KR_SEMI" and semi["underlying"] in instruments.AI_INDEXES
    assert instruments.profile("ACE KRX금현물")["kind"] == "gold"
    assert instruments.profile("KODEX 골드선물(H)")["kind"] == "gold"
    assert instruments.profile("TIGER 미국S&P500")["kind"] == "index_etf"
    assert instruments.profile("SPY")["kind"] == "index_etf"
    assert instruments.profile("GLD")["kind"] == "gold"
    for plain in ("005930", "삼성전자", "NVDA", "BTC", ""):
        assert instruments.profile(plain) == dict(kind="stock", underlying=None, multiplier=1, index=False)


def test_lookup_uses_first_classified_symbol_and_holding_key_merges_names_and_codes():
    assert instruments.lookup("A123456", "KODEX 인버스")["multiplier"] == -1
    assert instruments.lookup("005930", "삼성전자")["kind"] == "stock"
    assert instruments.holding_key("삼성전자", "") == "005930"
    assert instruments.holding_key("삼성전자", "005930") == "005930"
    assert instruments.holding_key("nvda", "NVDA") == "NVDA"
    assert instruments.holding_key("BTC", "KRW-BTC") == "BTC"
