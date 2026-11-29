"""2026 Korean Tax-Optimization (Asset Location) & December Year-End Action Audit Engine.

Evaluates local accounts and holdings in-memory against 2026 Korean tax rules:
- Domestic equities capital gains tax exemption (FinInvTax abolished; major-holder 5B KRW; 0.20% STT)
- High-dividend separate taxation special regime (14% / 20% / 25% / 30%, 2026-2028) vs buyback compounders
- ISA (20M/yr, 100M total, 2M/4M tax-free + 9.9% separate; 60-day pension rollover +10% up to 3M)
- Pension Savings (6M) + IRP (combined 9M) year-end Dec 31 tax-credit cutoff (13.2% / 16.5%)
- Overseas taxable equity gains and domestic brokerage year-end settlement checks
- Crypto / Binance RWA tax classification review & 500M KRW foreign financial account reporting check
"""

import json
import re
from datetime import date, datetime
from decimal import Decimal
from html import escape

from agents import intelligence as intel
from agents.equities.daily_bars import BSTOCKS
from agents.portfolio import CASH_NAMES, portfolio_accounts
from . import live_valuation, local_sources, store, visuals

e = escape

OVERSEAS_FUND_KW = ("미국", "일본", "차이나", "중국", "글로벌", "인도", "유럽", "S&P", "나스닥", "필라델피아", "TDF", "반도체FACTSET")
DIV_FUND_KW = ("고배당", "배당", "커버드콜", "TOP3", "월배당")
ETF_BRAND_KW = ("KODEX", "TIGER", "PLUS", "HANARO", "ACE", "SOL", "RISE", "ARIRANG", "KBSTAR", "WOORI", "TIMEFOLIO", "ETF")
BUYBACK_CODES = {"138040"}  # 메리츠금융지주: 기업가치 제고 공시상 자사주 소각 중심

DEC_2026_TIMELINE = [
    ("12/28", "국내 배당 점검", "연말 기준일 공시 종목만 T+2 확인", "#2962FF"),
    ("12/29", "미국 결제 확인", "증권사별 귀속일·체결 마감 공지 대조", "#F23645"),
    ("12/30", "국내 증시 폐장", "2026년 마지막 거래일 (12/31 휴장)", "#F59E0B"),
    ("12/31", "연금·ISA 납입", "기관별 입금 인정 시각 확인", "#089981"),
]

PLAN_FILE = "tax_action_plan_2026_12.md"
PLAN_FIELDS = {"realized_net_krw", "pension_savings_paid_krw", "irp_paid_krw", "isa_remaining_krw"}


def _tax_inputs(package, today):
    """Read only the explicitly designated block. Never return private plan prose."""
    if package is None:
        return {}, "연간 입력 미확인"
    path = package / ".local" / PLAN_FILE
    try:
        if not path.exists():
            return {}, "연간 입력 미확인"
        local_sources.secure_directory(path.parent)
        with local_sources.open_private(path) as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError
        lines = raw.decode("utf-8-sig").splitlines()
        starts = [i for i, line in enumerate(lines) if line.strip() == "```tax-inputs-2026"]
        if not starts:
            return {}, "연간 입력 미확인"
        if len(starts) != 1:
            raise ValueError
        start = starts[0] + 1
        end = next((i for i in range(start, len(lines)) if lines[i].strip() == "```"), None)
        if end is None:
            raise ValueError
        data = json.loads("\n".join(lines[start:end]))
        if not isinstance(data, dict) or data.keys() - (PLAN_FIELDS | {"as_of"}):
            raise ValueError
        if "as_of" in data and all(value is None for value in data.values()):
            return {}, "연간 입력 대기 · 기실현손익·납입액 미확인"
        observed = date.fromisoformat(data["as_of"])
        if observed.year != 2026 or observed > today:
            raise ValueError
        amounts = {}
        for key in PLAN_FIELDS:
            raw = data.get(key)
            if raw is None:
                continue
            if type(raw) not in (int, str) or not re.fullmatch(r"-?[0-9]{1,16}", str(raw)):
                raise ValueError
            value = Decimal(raw)
            if value < 0 and key != "realized_net_krw":
                raise ValueError
            amounts[key] = value
        return amounts, f"연간 입력 기준 {observed.isoformat()}"
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        return {}, "연간 입력 오류 · 기준일·원 단위 정수·파일 권한 확인"


def _confirmed(value):
    return f"{value:,.0f}원" if value is not None else "미확인"


def _timeline(as_of):
    rows = []
    for day, label, basis, color in DEC_2026_TIMELINE:
        remaining = (date(2026, 12, int(day[-2:])) - as_of).days
        countdown = f"D-{remaining}" if remaining > 0 else ("오늘" if remaining == 0 else "경과")
        rows.append((f"{day} · {countdown}", label, basis, color))
    return rows


def _fmt_krw(val):
    n = Decimal(val)
    sign = "+" if n > 0 else ""
    man = n / Decimal(10000)
    if abs(n) >= Decimal("100000000"):
        return f"{sign}{n:,.0f}원 ({sign}{n / Decimal('100000000'):,.2f}억)"
    if abs(n) >= Decimal(10000):
        return f"{sign}{n:,.0f}원 ({sign}{man:,.0f}만)"
    return f"{sign}{n:,.0f}원"


def account_tax_bucket(provider, alias):
    """Classify an account into one of the 2026 Korean tax buckets."""
    low = (alias or "").lower()
    if provider == "upbit":
        return "crypto_kr", "국내 가상자산 (업비트)"
    if provider == "binance":
        return "crypto_global", "해외 거래소·RWA (바이낸스)"
    if "isa" in low:
        return "isa", "중개형 ISA (절세)"
    if any(tok in low for tok in ("pension", "irp", "연금", "퇴직", "절세")):
        return "pension_irp", "연금저축·IRP (절세)"
    return "general", "일반 위탁계좌 (과세)"


def classify_asset(provider, symbol, currency, instrument, display_name, is_rwa=False):
    """Classify a holding for 2026 tax asset-location rules."""
    up_sym = (symbol or "").upper()
    up_name = (display_name or symbol or "").upper()
    code = (instrument[1] if instrument else up_sym).upper()

    if is_rwa or (provider in store.CRYPTO and up_sym in BSTOCKS):
        return "rwa_stock", "미국주식 RWA 토큰"
    if provider in store.CRYPTO:
        return "crypto", "가상자산 현물"
    if instrument and instrument[0] in {"NASDAQ", "NYSE", "AMEX", "US"}:
        return "us_direct", "미국 상장 주식·ETF"
    if not instrument and currency == "USD":
        return "unverified", "거래시장 미확인"

    is_etf = any(k in up_name for k in ETF_BRAND_KW) or bool(instrument and instrument[1] and len(instrument[1]) == 6 and not instrument[1].isdigit())
    if is_etf and any(k in up_name for k in OVERSEAS_FUND_KW):
        return "kr_overseas_etf", "국내상장 해외·혼합 ETF"
    if is_etf and any(k in up_name for k in DIV_FUND_KW):
        return "kr_div_etf", "국내 고배당 ETF"
    if is_etf:
        return "kr_etf", "국내상장 일반 ETF"
    if code in BUYBACK_CODES:
        return "kr_buyback_stock", "국내 개별주 (자사주소각 중심)"
    return "kr_stock", "국내 개별주식"


def assess(directory, package, quote_book=None, accounts=None, today=None):
    """Run full 2026 Korean tax-placement and December action audit in-memory."""
    qb = quote_book if quote_book is not None else live_valuation.read(package)
    accs = accounts if accounts is not None else portfolio_accounts(directory, package, include_pnl=True, quote_book=qb)
    today_d = today or datetime.now(intel.KST).date()
    fx = Decimal(str(qb.fx["price"])) if (qb is not None and getattr(qb, "fx", None) and qb.fx.get("price")) else None
    usdt_usd = Decimal(str(qb.usdt_usd["price"])) if (qb is not None and getattr(qb, "usdt_usd", None) and qb.usdt_usd.get("price")) else None
    conversions = {"KRW": Decimal(1), "USD": fx, "USDT": fx * usdt_usd if fx and usdt_usd else None}
    annual, input_status = _tax_inputs(package, today_d)
    realized = annual.get("realized_net_krw")

    holding_rows = []
    acc_stats = {}
    usd_gains = []
    usd_losses = []
    has_binance = False
    complete_usd_marks = True
    has_sheltered = False
    has_isa = False
    has_pension = False
    has_general_usd = False
    has_kr_dividend_asset = False

    optimal_count = 0
    improve_count = 0
    caution_count = 0
    total_non_cash = 0

    for acc in accs:
        prov = acc.get("provider", "")
        alias = acc.get("account", "")
        has_binance |= prov == "binance"
        bucket_id, bucket_label = account_tax_bucket(prov, alias)
        sheltered = bucket_id in ("isa", "pension_irp")
        if bucket_id == "isa":
            has_sheltered = True
            has_isa = True
        elif bucket_id == "pension_irp":
            has_sheltered = True
            has_pension = True

        ast = acc_stats.setdefault(
            (prov, alias),
            dict(
                provider=prov,
                alias=alias,
                bucket_id=bucket_id,
                bucket_label=bucket_label,
                sheltered=sheltered,
                total_krw=Decimal(0),
                incomplete_value=False,
                incomplete_gain=False,
                cash_krw=Decimal(0),
                gain_krw=Decimal(0),
                has_gain=False,
                optimal=0,
                improve=0,
                caution=0,
                count=0,
            ),
        )

        for m in acc.get("marks", ()):
            ccy = m.get("currency", "KRW")
            val_raw = Decimal(m["value"]) if m.get("value") is not None else None
            gain_raw = Decimal(m["gain"]) if m.get("gain") is not None else None
            mult = conversions.get(ccy)
            val_krw = val_raw * mult if val_raw is not None and mult is not None else None
            gain_krw = gain_raw * mult if gain_raw is not None and mult is not None else None

            if val_krw is not None:
                ast["total_krw"] += val_krw
            else:
                ast["incomplete_value"] = True
            if gain_krw is not None:
                ast["gain_krw"] += gain_krw
                ast["has_gain"] = True

            sym = (m.get("symbol") or "").strip()
            up = sym.upper()
            is_cash = up in CASH_NAMES or str(m.get("state", "")).startswith("통화 잔액")
            if is_cash:
                if val_krw is not None:
                    ast["cash_krw"] += val_krw
                continue

            if gain_krw is None:
                ast["incomplete_gain"] = True
            total_non_cash += 1
            ast["count"] += 1
            inst = m.get("instrument")
            if inst is None:
                ids = [key.split(":") for key in m.get("direct_ids", ()) if key.startswith(("stock:US:", "stock:KR:"))]
                if len(ids) == 1 and len(ids[0]) == 3:
                    inst = ("US" if ids[0][1] == "US" else "KRX", ids[0][2])
            code = (inst[1] if inst else up).upper()
            q = qb.match(prov, sym, ccy, (f"stock:KR:{code}",) if inst and inst[0] == "KRX" else ()) if qb else None
            disp_name = (q or {}).get("name") or sym
            is_rwa = prov == "binance" and up in BSTOCKS
            asset_cls, asset_lbl = classify_asset(prov, sym, ccy, inst, disp_name, is_rwa=is_rwa)

            if asset_cls in ("kr_div_etf", "kr_stock", "kr_buyback_stock"):
                has_kr_dividend_asset = True

            # Tax asset-location rule verdict
            if asset_cls in ("kr_overseas_etf", "kr_div_etf"):
                if sheltered:
                    fit = "최적 배치"
                    fit_kind = "pass"
                    reason = "15.4% 배당소득세·금융소득종합과세(2,000만) 회피 및 과세이연(ISA 200/400만 비과세·초과 9.9%, 연금 3.3~5.5%) 수혜."
                    dec_action = "계좌 밖 인출 시 절세한도가 훼손되므로 교체 시 계좌 내부에서만 실행" + (" (평가손 구간 · 조기해지 금지)" if gain_krw is not None and gain_krw < 0 else "")
                    optimal_count += 1
                    ast["optimal"] += 1
                else:
                    fit = "이전 검토 (과세 누수)"
                    fit_kind = "warn"
                    reason = "ETF 분배금의 과세대상 부분과 해외형 등 기타 ETF의 과표기준가 증가분을 확인. 국내주식형 ETF의 장내 매매차익은 비과세."
                    dec_action = "ISA·연금저축 한도 여유가 있다면 일반계좌 축소 후 절세계좌 내 편입 우선 검토"
                    improve_count += 1
                    ast["improve"] += 1
            elif asset_cls in ("kr_stock", "kr_buyback_stock", "kr_etf"):
                if sheltered:
                    fit = "기회비용 주의"
                    fit_kind = "info"
                    note_bb = " (고배당 분리과세 적격 여부는 해당 연도 공시 확인)" if asset_cls == "kr_buyback_stock" else ""
                    reason = f"소액주주 국내 장내 매매차익은 일반계좌에서도 비과세(금투세 폐지·대주주 50억). 절세계좌 한도는 15.4% 과세 ETF에 쓰는 편이 유리{note_bb}."
                    dec_action = "인출하면 한도가 축소되므로 기존 물량은 계좌 내부에서 지수·배당·해외ETF로 점진 교체 검토"
                    caution_count += 1
                    ast["caution"] += 1
                else:
                    fit = "적정 배치"
                    fit_kind = "pass"
                    if asset_cls == "kr_buyback_stock":
                        reason = "국내 소액주주 매매차익 비과세 + 자사주 소각 주당가치 복리(과세이연). 고배당 특례는 해당 연도 적격 공시 확인 필요."
                        dec_action = "배당기준일과 고배당 특례 적격 여부를 해당 연도 공시에서 확인"
                    else:
                        reason = "국내 상장주식 매매차익 비과세(금투세 폐지·대주주 50억) 적용 구간. 일반계좌 배치가 합리적."
                        dec_action = "비과세 국내주식의 손실은 해외주식과 손익통산 불가하므로 세금 목적 연말 손절 불필요(펀더멘털 판단만)"
                    optimal_count += 1
                    ast["optimal"] += 1
            elif asset_cls == "us_direct":
                has_general_usd = True
                complete_usd_marks &= gain_krw is not None
                if gain_krw is not None:
                    if gain_krw > 0:
                        usd_gains.append((sym, gain_krw))
                    elif gain_krw < 0:
                        usd_losses.append((sym, gain_krw))
                if gain_raw is not None and gain_raw < 0:
                    fit = "손익통산 타깃"
                    fit_kind = "warn"
                    reason = "해외주식 연간 양도세(250만 공제 후 22%)는 올해 실현 이익과 손실 매도를 상계 가능. 평가손 상태만으로는 공제 불가."
                    dec_action = "올해 기실현 해외주식 순이익 >250만 원이면 해당 증권사의 연내 결제 인정 시각과 거래비용을 대조"
                    improve_count += 1
                    ast["improve"] += 1
                else:
                    fit = "양도세 관리 대상"
                    fit_kind = "info"
                    reason = "ISA·연금 편입 불가 자산이므로 일반계좌 보유가 정상이나, 연 250만 원 기본공제 초과분 22% 과세 대상."
                    dec_action = "올해 기실현 손익이 <250만 원이면 잔여 비과세 한도 내 익절·재매수로 취득가 상향(Step-Up) 가능"
                    optimal_count += 1
                    ast["optimal"] += 1
            elif asset_cls == "unverified":
                fit, fit_kind = "판단 보류", "info"
                reason = "평가통화만으로 자산의 상장시장과 세제를 확정할 수 없습니다."
                dec_action = "원장의 시장·종목코드를 확인하세요."
                complete_usd_marks = False
                caution_count += 1
                ast["caution"] += 1
            else:
                fit = "유예 · 신고/수탁 점검"
                fit_kind = "info"
                reason = "현물 가상자산과 토큰화 주식의 법적 성격·과세 시점을 원문에서 확인해야 합니다. 해외주식 양도손익 계산에는 포함하지 않습니다."
                dec_action = "매월 말 해외금융계좌·거래소 합산 5억 초과 시 익년 6월 신고 의무 점검 및 증권사 본주 일원화 검토"
                caution_count += 1
                ast["caution"] += 1

            holding_rows.append(
                dict(
                    provider=prov,
                    prov_name=store.PROVIDERS.get(prov, prov),
                    alias=alias,
                    bucket_label=bucket_label,
                    symbol=sym,
                    name=disp_name,
                    currency=ccy,
                    asset_cls=asset_cls,
                    asset_label=asset_lbl,
                    val_krw=val_krw,
                    gain_krw=gain_krw,
                    rate=m.get("rate"),
                    fit=fit,
                    fit_kind=fit_kind,
                    reason=reason,
                    dec_action=dec_action,
                )
            )

    # Overseas direct stock (USD) tax-loss harvesting vs 250만 step-up computation
    usd_gain_sum = sum((g for _, g in usd_gains), Decimal(0))
    usd_loss_sum = sum((g for _, g in usd_losses), Decimal(0))  # negative
    usd_net_unrealized = usd_gain_sum + usd_loss_sum if complete_usd_marks else None
    deduction = Decimal("2500000")
    usd_tax_estimate = None
    usd_potential_saving = None
    if realized is None:
        usd_strategy = "기실현 과세손익 미확인 · 증권사 연간 양도손익 자료 필요"
    else:
        # A single-rate comparison only. Actual taxable disposal gains use settlement FX and tax basis.
        taxable = max(Decimal(0), realized - deduction)
        usd_tax_estimate = taxable * Decimal("0.22")
        usd_strategy = f"확인된 기실현 순손익 {_confirmed(realized)} · 기본공제 후 금액 {_confirmed(taxable)}"
        if complete_usd_marks and has_general_usd:
            usd_potential_saving = min(taxable, -usd_loss_sum) * Decimal("0.22")

    placement_score = round(optimal_count / total_non_cash * 100, 1) if total_non_cash else None

    # December actionable checklist customized to user's portfolio composition
    dec_actions = []
    pension = annual.get("pension_savings_paid_krw")
    irp = annual.get("irp_paid_krw")
    isa_room = annual.get("isa_remaining_krw")
    pension_room = None
    if pension is not None and irp is not None:
        pension_room = max(Decimal(0), Decimal("9000000") - min(pension, Decimal("6000000")) - irp)
    if has_pension or pension is not None or irp is not None:
        dec_actions.append(dict(
            deadline="2026-12-31 (목) 기관별 입금 마감 확인",
            priority="세액공제 대상액",
            title="연금저축·IRP 일반 세액공제 한도",
            detail=f"공제 대상 본인 납입액 기준 연금저축 {_confirmed(pension)}, IRP 등 퇴직연금 {_confirmed(irp)}. "
                   f"합산 공제대상 추가 납입 여지 {_confirmed(pension_room)}. 연금저축은 연 600만 원, 합산 900만 원 한도. "
                   "ISA 만기전환분은 별도. 적용 세율·실제 공제액은 소득과 산출세액 확인 필요.",
        ))
    if has_isa or isa_room is not None:
        dec_actions.append(dict(
            deadline="2026-12-31 (목) 기관별 입금 마감 확인",
            priority="이월 한도·만기전환",
            title="ISA 납입 가능액과 만기전환 확인",
            detail=f"증권사가 확인한 이월 포함 잔여 납입한도 {_confirmed(isa_room)}. 만기 후 60일 내 적격 연금전환 시 "
                   "전환액의 10%(최대 300만 원)가 세액공제 대상 납입한도에 추가됩니다.",
        ))
    if accs and not has_sheltered and pension is None and irp is None and isa_room is None:
        dec_actions.append(
            dict(
                deadline="2026-12-31 (목)",
                priority="계좌 신설 검토",
                title="중개형 ISA · 연금저축 계좌 개설 (2026년 납입 한도 확보)",
                detail="가입 요건과 미사용 납입한도 이월 가능액, 계좌 개설·입금 처리 시각을 해당 금융기관에서 확인하세요.",
            )
        )
    if has_general_usd or realized is not None:
        dec_actions.append(dict(
            deadline="2026-12-29 (화) 증권사 일정 대조",
            priority="연도 귀속 확인",
            title="미국 주식의 결제일과 기실현 순손익 대조",
            detail=f"{usd_strategy}. 미국 현지 표준 결제주기는 T+1입니다. "
                   "2026년 귀속 최종 체결일·시각은 이용 증권사의 공지와 원화 양도손익 자료에서 확인하세요.",
        ))
    if has_kr_dividend_asset:
        dec_actions.append(dict(
            deadline="2026-12-28 (월) 연말 기준일 종목",
            priority="배당기준일 공시 대조",
            title="연말을 배당기준일로 공시한 종목의 최종 매수일 확인",
            detail="12/30 폐장·12/31 연말휴장과 T+2 결제 기준. 종목별 기준일·배당락일을 공시에서 확인하세요.",
        ))
    if has_binance:
        dec_actions.append(dict(
            deadline="매월 말일 (2026-12-31 포함)",
            priority="해외금융계좌 신고 요건",
            title="해외금융계좌의 월말 잔액 합계 확인",
            detail="거주자의 전체 신고대상 해외금융계좌 합계가 연중 어느 월말이라도 5억 원을 초과하면 다음해 6월 신고 요건과 면제 여부를 확인하세요.",
        ))

    return dict(
        as_of=today_d.isoformat(),
        fx=fx,
        total_non_cash=total_non_cash,
        optimal_count=optimal_count,
        improve_count=improve_count,
        caution_count=caution_count,
        placement_score=placement_score,
        has_sheltered=has_sheltered,
        has_isa=has_isa,
        has_pension=has_pension,
        has_general_usd=has_general_usd,
        usd_gain_sum=usd_gain_sum,
        usd_loss_sum=usd_loss_sum,
        usd_net_unrealized=usd_net_unrealized,
        usd_tax_estimate=usd_tax_estimate,
        usd_potential_saving=usd_potential_saving,
        usd_strategy=usd_strategy,
        input_status=input_status,
        annual=annual,
        pension_room=pension_room,
        account_rows=sorted(acc_stats.values(), key=lambda x: (not x["sheltered"], x["provider"], x["alias"])),
        holding_rows=holding_rows,
        dec_actions=dec_actions,
    )


def panel(directory, package, route, quote_book=None, accounts=None):
    """Render 2026 Korean tax-optimization & December action audit panel inside /portfolio."""
    res = assess(directory, package, quote_book=quote_book, accounts=accounts)
    if not res["account_rows"] and not res["annual"] and res["input_status"] == "연간 입력 미확인":
        return ""

    score = res["placement_score"]
    score_txt = f"{score:.1f}%" if score is not None else "평가 표본 없음"
    badge_cls = "badge-info" if score is None or 50 <= score < 75 else ("badge-pass" if score >= 75 else "badge-warn")
    usd_net_txt = _confirmed(res["usd_net_unrealized"]) if res["has_general_usd"] else "보유 없음"
    usd_save_txt = _confirmed(res["usd_potential_saving"])

    acc_trs = []
    for a in res["account_rows"]:
        if a["sheltered"]:
            role_note = "비과세·과세이연 계좌 (해외ETF·배당주 최적 · 출금 금지)"
        elif a["provider"] == "binance":
            role_note = "해외금융계좌 월말 잔액·수탁 위험 확인"
        elif a["provider"] == "upbit":
            role_note = "국내 가상자산 과세 시행일 확인"
        else:
            role_note = "국내주식 비과세(50억↑ 제외) · 해외주식 250만 공제·손익통산"
        pnl_s = _fmt_krw(a["gain_krw"]) if a["has_gain"] and not a["incomplete_gain"] else "미확인"
        acc_trs.append(
            f"<tr><td><b>{e(store.PROVIDERS.get(a['provider'], a['provider']))}</b> · {e(a['alias'])}</td>"
            f"<td>{e(a['bucket_label'])}</td>"
            f"<td class='num'>{'미확인' if a['incomplete_value'] else _fmt_krw(a['total_krw'])}</td>"
            f"<td class='num'>{pnl_s}</td>"
            f"<td>적정 {a['optimal']} · 개선 {a['improve']} · 주의 {a['caution']}</td>"
            f"<td><small>{e(role_note)}</small></td></tr>"
        )

    act_rows = []
    for act in res["dec_actions"]:
        act_rows.append(
            f"<tr><td><b>{e(act['deadline'])}</b></td>"
            f"<td><span class='badge-info'>{e(act['priority'])}</span></td>"
            f"<td><b>{e(act['title'])}</b><br><small>{e(act['detail'])}</small></td></tr>"
        )

    hold_trs = []
    for h in res["holding_rows"]:
        b_cls = "badge-pass" if h["fit_kind"] == "pass" else ("badge-warn" if h["fit_kind"] == "warn" else "badge-info")
        pnl_s = _fmt_krw(h["gain_krw"]) if h["gain_krw"] is not None else "—"
        hold_trs.append(
            f"<tr><td><span class='{b_cls}'>{e(h['fit'])}</span></td>"
            f"<td><b>{e(h['name'])}</b><br><small>{e(h['prov_name'])} · {e(h['alias'])} ({e(h['asset_label'])})</small></td>"
            f"<td class='num'>{pnl_s}</td>"
            f"<td><small><b>{e(h['reason'])}</b><br>👉 {e(h['dec_action'])}</small></td></tr>"
        )

    kpis = (
        '<div class="kpi-mini">'
        f'<div><small>2026 절세 배치 적정률</small><strong>{score_txt}</strong></div>'
        f'<div><small>적정 / 개선 / 기회주의</small><strong>{res["optimal_count"]} / {res["improve_count"]} / {res["caution_count"]}건</strong></div>'
        f'<div><small>일반계좌 해외 미실현 순손익</small><strong>{e(usd_net_txt)}</strong></div>'
        f'<div><small>평가손 전액 실현 가정 시 세액차 (22% 단일세율 가정)</small><strong>{e(usd_save_txt)}</strong></div>'
        '</div>'
    )

    tot_cnt = max(1, res["total_non_cash"])
    opt_pct = round(res["optimal_count"] / tot_cnt * 100, 1)
    imp_pct = round(res["improve_count"] / tot_cnt * 100, 1)
    caut_pct = round(max(0.0, 100.0 - opt_pct - imp_pct), 1) if res["caution_count"] else 0.0
    figs = (
        '<div class="cockpit-grid">'
        + visuals.donut_svg(
            "2026 절세 배치 분포",
            [
                ("적정·최적 배치", opt_pct, "#089981"),
                ("개선·손익통산 타깃", imp_pct, "#F23645"),
                ("유예·기회주의 점검", caut_pct, "#F59E0B"),
            ],
            "배치 적정률",
            score_txt,
        )
        + visuals.flow_svg("2026년 12월 연말 절세·결제 점검 (한국 날짜)", _timeline(date.fromisoformat(res["as_of"])))
        + '</div>'
    )

    law_summary = (
        '<details><summary>2026년 한국 금융세제 핵심 기준 (금투세 폐지 · 거래세 0.20% · 배당 분리과세 · ISA/연금 · 해외 250만 · 코인 유예)</summary>'
        '<ul>'
        '<li><b>국내 상장주식:</b> 금투세 폐지로 소액주주 장내 매매차익 비과세 유지(대주주 종목당 50억 원 이상 유지). 단 2026년 증권거래세는 코스피 0.20%(거래세 0.05%+농특세 0.15%)·코스닥 0.20% 적용(국내 ETF 매도 거래세 0%).</li>'
        '<li><b>고배당 분리과세 특례(2026~2028):</b> 요건 충족 고배당 상장기업 배당은 종합과세 대신 분리과세(2천만 이하 14% · 3억 이하 20% · 50억 이하 25% · 초과 30%). 개별 기업의 적격 여부와 적용 신청 절차는 해당 사업연도 공시를 확인.</li>'
        '<li><b>국내상장 해외·고배당 ETF:</b> 분배금의 과세대상 부분과 매매차익을 구분합니다. 국내주식형 ETF 장내 매매차익은 비과세이며 해외형 등 기타 ETF는 과표기준가 등을 확인하세요.</li>'
        '<li><b>ISA · 연금저축 · IRP:</b> ISA 연 2,000만(총 1억)·일반 200만(서민 400만) 비과세·초과 9.9% 분리과세(만기 60일 내 연금전환 10% 최대 300만 추가 공제대상액). 연금저축 600만+IRP 합산 900만 세액공제(13.2%~16.5%) 연내 납입 인정 시각은 금융기관별로 확인.</li>'
        '<li><b>해외 직접주식(USD):</b> 과세대상 국내·국외 주식의 기본공제는 합산 연 250만 원입니다. 화면의 세액차는 일반 해외주식 22%(지방세 포함) 단일세율 가정입니다. 취득·양도일 환율, 필요경비, 다른 세율 적용 거래를 포함한 실제 세액은 증권사 양도손익 자료로 확인하세요.</li>'
        '<li><b>가상자산 · RWA:</b> 국세청의 과세 시행일과 해당 자산의 법적 분류를 확인하세요. 단 해외거래소 포함 해외금융계좌 월말 합계 5억 원 초과 시 차년도 6월 신고 의무 대상.</li>'
        '</ul></details>'
    )

    return (
        '<section id="tax-audit" class="cockpit" data-watch>'
        '<div class="cockpit-head"><div><h2>🛡️ 2026 한국 절세 정책 진단 &amp; 12월 잔여일 실행 점검</h2>'
        f'<small>기준일 {e(res["as_of"])} · {e(res["input_status"])} · 원/달러 {e(_confirmed(res["fx"]))} · '
        f'<span class="{badge_cls}">절세 배치 적정률 {score_txt}</span></small></div></div>'
        + kpis
        + figs
        + '<div class="comparison"><h3>1. 계좌별 2026 세제 성격 &amp; 배치 진단</h3>'
        '<table><thead><tr><th>계좌</th><th>세제 유형</th><th>현재 평가액</th><th>미실현 손익</th><th>보유 배치 현황</th><th>계좌 운용 원칙</th></tr></thead>'
        f'<tbody>{"".join(acc_trs)}</tbody></table></div>'
        '<div class="comparison"><h3>2. 남은 12월 필수 절세·결제 마감 체크리스트</h3>'
        '<table><thead><tr><th>마감일</th><th>우선순위</th><th>실행 점검 내용</th></tr></thead>'
        f'<tbody>{"".join(act_rows)}</tbody></table></div>'
        '<details><summary>3. 보유 전 종목 2026 절세 적합도 상세표 ('
        f'{len(res["holding_rows"])}행 · 클릭해 펼치기)</summary>'
        '<div class="comparison"><table><thead><tr><th>판정</th><th>종목 · 계좌</th><th>미실현 손익</th><th>세제 판단 &amp; 12월 액션</th></tr></thead>'
        f'<tbody>{"".join(hold_trs)}</tbody></table></div></details>'
        + law_summary
        + '<p><a href="https://kind.krx.co.kr/external/dst/reference/11625/2026%20%EC%BD%94%EC%8A%A4%EB%8B%A5%EC%8B%9C%EC%9E%A5%20%EA%B3%B5%EC%8B%9C%EC%9D%BC%EC%A0%95%20%EC%BA%98%EB%A6%B0%EB%8D%94_vF.pdf" rel="noreferrer">KRX 2026 공시일정</a> · '
        '<a href="https://www.investor.gov/introduction-investing/investing-basics/glossary/settling-securities-transactions-t1" rel="noreferrer">미 SEC 결제주기</a> · '
        '<a href="https://www.nts.go.kr/nts/cm/cntnts/cntntsView.do?cntntsId=8800&amp;mi=12274" rel="noreferrer">국세청 주식 양도손익</a> · '
        '<a href="https://www.law.go.kr/lsLinkCommonInfo.do?chrClsCd=010202&amp;lsJoLnkSeq=1030454707" rel="noreferrer">소득세법 제59조의3</a></p>'
        + '</section>'
    )


def compact_strip(directory, package, base, quote_book=None, accounts=None):
    """Compact 1-line summary strip for /desk/manager linking to /portfolio#tax-audit."""
    res = assess(directory, package, quote_book=quote_book, accounts=accounts)
    if not res["account_rows"] and not res["annual"] and res["input_status"] == "연간 입력 미확인":
        return ""
    score = res["placement_score"]
    score_txt = f"{score:.1f}%" if score is not None else "평가 표본 없음"
    cls = "badge-info" if score is None or 50 <= score < 75 else ("badge-pass" if score >= 75 else "badge-warn")
    usd_note = (
        f" · 해외(USD) {res['usd_strategy']}"
        if res["has_general_usd"] or "realized_net_krw" in res["annual"] else ""
    )
    return (
        '<div class="rebalance-bar">'
        f'<div><b>🛡️ 2026 절세 배치 &amp; 12월 점검:</b> '
        f'<span class="{cls}">배치 적정률 {score_txt}</span> '
        f'(적정 {res["optimal_count"]} · 개선 {res["improve_count"]} · 기회주의 {res["caution_count"]}) '
        f'· <a class="chip" href="{e(base)}/portfolio#tax-audit">계좌별·12월 마감 액션 {len(res["dec_actions"])}건 보기 →</a></div>'
        f'<small>금투세 폐지 · 거래세 0.20% · 12/31 연금·ISA 기관별 마감 확인 · 12/29 미국 결제 일정 대조 · {e(res["input_status"])} · 연금 합산 잔여 {_confirmed(res["pension_room"])} · ISA 잔여 {_confirmed(res["annual"].get("isa_remaining_krw"))}{e(usd_note)}</small>'
        '</div>'
    )
