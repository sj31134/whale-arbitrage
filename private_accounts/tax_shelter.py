"""2026 Korean Tax-Optimization (Asset Location) & December Year-End Action Audit Engine.

Evaluates local accounts and holdings in-memory against 2026 Korean tax rules:
- Domestic equities capital gains tax exemption (FinInvTax abolished; major-holder 5B KRW; 0.20% STT)
- High-dividend separate taxation special regime (14% / 20% / 25% / 30%, 2026-2028) vs buyback compounders
- ISA (20M/yr, 100M total, 2M/4M tax-free + 9.9% separate; 60-day pension rollover +10% up to 3M)
- Pension Savings (6M) + IRP (combined 9M) year-end Dec 31 tax-credit cutoff (13.2% / 16.5%)
- Overseas direct stocks 2.5M KRW annual deduction & Tax-Loss Harvesting / Step-Up (US T+1 Dec 29 cutoff)
- Crypto / Binance RWA tax deferral (2029 proposed) & 500M KRW foreign financial account reporting check
"""

from datetime import date, datetime
from decimal import Decimal
from html import escape

from agents import intelligence as intel
from agents.equities.daily_bars import BSTOCKS
from agents.portfolio import CASH_NAMES, portfolio_accounts
from . import live_valuation, store, visuals

e = escape

OVERSEAS_FUND_KW = ("미국", "일본", "차이나", "중국", "글로벌", "인도", "유럽", "S&P", "나스닥", "필라델피아", "TDF", "반도체FACTSET")
DIV_FUND_KW = ("고배당", "배당", "커버드콜", "TOP3", "월배당")
ETF_BRAND_KW = ("KODEX", "TIGER", "PLUS", "HANARO", "ACE", "SOL", "RISE", "ARIRANG", "KBSTAR", "WOORI", "TIMEFOLIO", "ETF")
BUYBACK_SEPARATE_EXEMPT_CODES = {"138040"}  # 메리츠금융지주: 기업가치 제고 공시상 자사주 소각 집중(고배당 분리과세 특례 미해당)

DEC_2026_TIMELINE = [
    ("12/28", "국내 배당 마감", "T+2 결제 기준 최종매수(12/29 배당락)", "#2962FF"),
    ("12/29", "미국 양도세 마감", "T+1 결제 안전권 · 손익통산/StepUp", "#F23645"),
    ("12/30", "국내 증시 폐장", "2026년 마지막 거래일 (12/31 휴장)", "#F59E0B"),
    ("12/31", "연금·ISA 납입", "연금·IRP 900만 / ISA 2천만 한도", "#089981"),
]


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
    if currency == "USD":
        return "us_direct", "해외 직접주식 (USD)"

    is_etf = any(k in up_name for k in ETF_BRAND_KW) or bool(instrument and instrument[1] and len(instrument[1]) == 6 and not instrument[1].isdigit())
    if is_etf and any(k in up_name for k in OVERSEAS_FUND_KW):
        return "kr_overseas_etf", "국내상장 해외·혼합 ETF"
    if is_etf and any(k in up_name for k in DIV_FUND_KW):
        return "kr_div_etf", "국내 고배당 ETF"
    if is_etf:
        return "kr_etf", "국내상장 일반 ETF"
    if code in BUYBACK_SEPARATE_EXEMPT_CODES:
        return "kr_buyback_stock", "국내 개별주 (자사주소각 중심)"
    return "kr_stock", "국내 개별주식"


def assess(directory, package, quote_book=None, accounts=None, today=None):
    """Run full 2026 Korean tax-placement and December action audit in-memory."""
    qb = quote_book if quote_book is not None else live_valuation.read(package)
    accs = accounts if accounts is not None else portfolio_accounts(directory, package, include_pnl=True, quote_book=qb)
    today_d = today or datetime.now(intel.KST).date()
    fx = Decimal(str(qb.fx["price"])) if (qb is not None and getattr(qb, "fx", None) and qb.fx.get("price")) else Decimal("1335")
    usdt_usd = Decimal(str(qb.usdt_usd["price"])) if (qb is not None and getattr(qb, "usdt_usd", None) and qb.usdt_usd.get("price")) else Decimal(1)

    holding_rows = []
    acc_stats = {}
    usd_gains = []
    usd_losses = []
    binance_total_krw = Decimal(0)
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
            mult = Decimal(1) if ccy == "KRW" else (fx * usdt_usd if ccy == "USDT" else fx)
            val_krw = val_raw * mult if val_raw is not None else None
            gain_krw = gain_raw * mult if gain_raw is not None else None

            if val_krw is not None:
                ast["total_krw"] += val_krw
                if prov == "binance":
                    binance_total_krw += val_krw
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

            total_non_cash += 1
            ast["count"] += 1
            inst = m.get("instrument")
            code = (inst[1] if inst else up).upper()
            q = qb.match(prov, sym, ccy, (f"stock:KR:{code}",) if inst and inst[0] == "KRX" else ()) if qb else None
            disp_name = (q or {}).get("name") or sym
            is_rwa = prov == "binance" and up in BSTOCKS
            asset_cls, asset_lbl = classify_asset(prov, sym, ccy, inst, disp_name, is_rwa=is_rwa)

            if asset_cls in ("kr_div_etf", "kr_stock"):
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
                    reason = "일반계좌 보유 시 분배금·매매차익(국내상장 해외ETF 보유기간 과세)에 15.4% 과세 및 금융소득종합과세 합산."
                    dec_action = "ISA·연금저축 한도 여유가 있다면 일반계좌 축소 후 절세계좌 내 편입 우선 검토"
                    improve_count += 1
                    ast["improve"] += 1
            elif asset_cls in ("kr_stock", "kr_buyback_stock", "kr_etf"):
                if sheltered:
                    fit = "기회비용 주의"
                    fit_kind = "info"
                    note_bb = " (자사주 소각형은 고배당 분리과세 미해당)" if asset_cls == "kr_buyback_stock" else ""
                    reason = f"소액주주 국내 장내 매매차익은 일반계좌에서도 비과세(금투세 폐지·대주주 50억). 절세계좌 한도는 15.4% 과세 ETF에 쓰는 편이 유리{note_bb}."
                    dec_action = "인출하면 한도가 축소되므로 기존 물량은 계좌 내부에서 지수·배당·해외ETF로 점진 교체 검토"
                    caution_count += 1
                    ast["caution"] += 1
                else:
                    fit = "적정 배치"
                    fit_kind = "pass"
                    if asset_cls == "kr_buyback_stock":
                        reason = "국내 소액주주 매매차익 비과세 + 자사주 소각 주당가치 복리(과세이연). 2026 고배당 분리과세 특례 미해당으로 일반계좌가 최적."
                        dec_action = "2026 증권거래세 0.20% 적용으로 불필요한 단타 회피 · 12/28(배당 기준) 여부만 공시 확인"
                    else:
                        reason = "국내 상장주식 매매차익 비과세(금투세 폐지·대주주 50억) 적용 구간. 일반계좌 배치가 합리적."
                        dec_action = "국내주식 손실은 해외주식과 손익통산 불가하므로 세금 목적 연말 손절 불필요(펀더멘털 판단만)"
                    optimal_count += 1
                    ast["optimal"] += 1
            elif asset_cls == "us_direct":
                has_general_usd = True
                if gain_krw is not None:
                    if gain_krw > 0:
                        usd_gains.append((sym, gain_krw))
                    elif gain_krw < 0:
                        usd_losses.append((sym, gain_krw))
                if gain_krw is not None and gain_krw < 0:
                    fit = "손익통산 타깃"
                    fit_kind = "warn"
                    reason = "해외주식 연간 양도세(250만 공제 후 22%)는 올해 실현 이익과 손실 매도를 상계 가능. 평가손 상태만으로는 공제 불가."
                    dec_action = "올해 기실현 해외주식 순이익 >250만 원이면 12/29(T+1) 전 매도 확정해 세금 22% 절감 가능"
                    improve_count += 1
                    ast["improve"] += 1
                else:
                    fit = "양도세 관리 대상"
                    fit_kind = "info"
                    reason = "ISA·연금 편입 불가 자산이므로 일반계좌 보유가 정상이나, 연 250만 원 기본공제 초과분 22% 과세 대상."
                    dec_action = "올해 기실현 손익이 <250만 원이면 잔여 비과세 한도 내 익절·재매수로 취득가 상향(Step-Up) 가능"
                    optimal_count += 1
                    ast["optimal"] += 1
            else:
                fit = "유예 · 신고/수탁 점검"
                fit_kind = "info"
                reason = "2026년 국내 가상자산 과세 유예 추진(2029년 연기) 대상. 단 해외주식 250만 원 손익통산 불가 및 플랫폼 수탁 위험 존재."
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
    usd_net_unrealized = usd_gain_sum + usd_loss_sum
    deduction = Decimal("2500000")
    if not has_general_usd:
        usd_strategy = "일반계좌 보유 해외 직접주식 없음"
        usd_tax_estimate = Decimal(0)
        usd_potential_saving = Decimal(0)
    elif usd_gains and usd_losses:
        # Both gains and losses exist -> concrete tax-loss harvesting opportunity if net/gains exceed 2.5M
        tax_without_tlh = max(Decimal(0), usd_gain_sum - deduction) * Decimal("0.22")
        tax_with_tlh = max(Decimal(0), usd_net_unrealized - deduction) * Decimal("0.22")
        usd_potential_saving = max(Decimal(0), tax_without_tlh - tax_with_tlh)
        usd_tax_estimate = tax_with_tlh
        if usd_gain_sum > deduction:
            usd_strategy = (
                f"일반계좌 해외주식 평가익 {len(usd_gains)}건 vs 평가손 {len(usd_losses)}건 공존 → "
                "올해 이미 확정했거나 연내 익절 시, 손실 종목 12/29(T+1) 전 동반 매도(손익통산)로 세금 절감 가능"
            )
        else:
            usd_strategy = (
                "미실현 평가익 합계가 250만 원 기본공제 이하 → 기실현 이익이 적다면 연내 비과세 한도 내 취득단가 리셋(Step-Up) 가능"
            )
    elif usd_net_unrealized > deduction:
        usd_tax_estimate = (usd_net_unrealized - deduction) * Decimal("0.22")
        usd_potential_saving = Decimal("550000")  # Up to 2.5M * 22% per tax year by splitting Dec vs Jan sales
        usd_strategy = "미실현 이익이 250만 원 초과 → 전량 동시 매도 대신 올해 말 250만 공제분 + 내년 1월 분할 매도로 연 55만 원 절세"
    elif usd_net_unrealized > 0:
        usd_tax_estimate = Decimal(0)
        usd_potential_saving = usd_net_unrealized * Decimal("0.22")
        usd_strategy = "미실현 순이익이 250만 원 이하 → 올해 기실현 이익 없으면 연내 매도→재매수(Step-Up)로 내년 양도세 면제 한도 선점"
    else:
        usd_tax_estimate = Decimal(0)
        usd_potential_saving = Decimal(0)
        usd_strategy = "해외주식 순평가손실 상태 → 올해 기실현 해외 양도차익이 있는 경우에만 12/29 전 손실 확정 매도 검토"

    placement_score = round((optimal_count / total_non_cash * 100), 1) if total_non_cash > 0 else 100.0

    # December actionable checklist customized to user's portfolio composition
    dec_actions = []
    if has_pension:
        dec_actions.append(
            dict(
                deadline="2026-12-31 (목)",
                priority="1순위 · 세액공제 확인",
                title="연금저축(600만) + IRP(합산 900만) 당해 납입한도 잔여 확인",
                detail="총급여 5,500만 이하 16.5%(최대 148.5만 환급) / 초과 13.2%(최대 118.8만 환급). 엑셀 잔고표는 올해 납입액 구분이 불가하므로 증권사 앱 '연금 한도 조회'에서 미달 시 12/31 전 입금 완료. (단, 향후 유동성·현금 35% 버퍼 훼손 금지 — 55세 전 출금 시 16.5% 추징)",
            )
        )
    if has_isa:
        dec_actions.append(
            dict(
                deadline="2026-12-31 (목)",
                priority="1순위 · 비과세·만기전환",
                title="중개형 ISA 연 2,000만 납입한도 & 3년 만기 연금전환(+300만 추가공제) 점검",
                detail="ISA는 일반형 200만(서민 400만) 비과세·초과 9.9% 분리과세이며, 미사용 한도는 이월되나 올해 만기(3년) 도래 계좌라면 해지 후 60일 내 연금계좌 전환 시 전환액 10%(최대 300만 원 추가 세액공제 = 합산 1,200만 한도) 활용 가능. 현재 평가손 상태면 해지 대신 보유 유지가 원칙.",
            )
        )
    if not has_sheltered:
        dec_actions.append(
            dict(
                deadline="2026-12-31 (목)",
                priority="계좌 신설 검토",
                title="중개형 ISA · 연금저축 계좌 개설 (2026년 납입 한도 확보)",
                detail="12/31 이전 중개형 ISA 계좌를 1만원만 개설해도 2026년 연 2,000만 원 납입한도 이월 권리가 생성됩니다.",
            )
        )
    if has_general_usd:
        dec_actions.append(
            dict(
                deadline="2026-12-29 (화) US 정규장 마감 전",
                priority="1순위 · 양도세 22% 절감",
                title="해외 직접주식(USD) 기실현 손익 대조 & 손익통산 / 250만 원 Step-Up 실행",
                detail=f"{usd_strategy}. 미국 T+1 결제 기준으로 12/29(화) 정규장 체결(한국 12/30 06:00 전)까지가 2026년 귀속 안전권(증권사 연말 최종 매매일 공지 확인 필수).",
            )
        )
    if has_kr_dividend_asset:
        dec_actions.append(
            dict(
                deadline="2026-12-28 (월) 국내장 마감 전",
                priority="2순위 · 배당기준일·분리과세",
                title="12월 결산 배당기준일(12/28 최종 매수) & 2026 배당소득 분리과세 특례 대조",
                detail="2026년 폐장일은 12/30(수), 휴장은 12/31(목)이므로 T+2 기준 12월 말 배당 매수 마감은 12/28(월). 선배당·후기준일 기업(2~4월 기준일) 및 2026년 신설 고배당 분리과세(2천만 이하 14% 등) 요건 충족 여부를 DART 공시로 확인.",
            )
        )
    if binance_total_krw > 0:
        over_5eok = binance_total_krw >= Decimal("500000000")
        dec_actions.append(
            dict(
                deadline="매월 말일 (2026-12-31 포함)",
                priority="수탁 · 신고 관리",
                title="해외거래소(바이낸스·RWA) 과세 유예 점검 및 해외금융계좌 5억 신고 기준 확인",
                detail=(
                    "가상자산 과세는 2029년 추가 유예 기조로 2026년 매매차익 세부담은 없으나 RWA 토큰은 해외주식 250만 공제·손익통산 불가. "
                    + ("현재 바이낸스 추정 평가액이 5억 원 이상이므로 매월 말 기준 합계 초과 시 익년 6월 해외금융계좌 신고 필수!" if over_5eok else "매월 말 기준 전체 해외금융계좌 합계가 5억 원을 넘지 않는지 확인하세요.")
                ),
            )
        )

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
        binance_total_krw=binance_total_krw,
        account_rows=sorted(acc_stats.values(), key=lambda x: (not x["sheltered"], x["provider"], x["alias"])),
        holding_rows=holding_rows,
        dec_actions=dec_actions,
    )


def panel(directory, package, route, quote_book=None, accounts=None):
    """Render 2026 Korean tax-optimization & December action audit panel inside /portfolio."""
    res = assess(directory, package, quote_book=quote_book, accounts=accounts)
    if not res["account_rows"]:
        return ""

    badge_cls = "badge-pass" if res["placement_score"] >= 75 else ("badge-info" if res["placement_score"] >= 50 else "badge-warn")
    usd_net_txt = _fmt_krw(res["usd_net_unrealized"]) if res["has_general_usd"] else "보유 없음"
    usd_save_txt = _fmt_krw(res["usd_potential_saving"]) if res["usd_potential_saving"] > 0 else "0원"

    acc_trs = []
    for a in res["account_rows"]:
        if a["sheltered"]:
            role_note = "비과세·과세이연 계좌 (해외ETF·배당주 최적 · 출금 금지)"
        elif a["provider"] == "binance":
            role_note = "2026 과세 유예 추진 · 5억 초과 해외계좌 신고·수탁 15% 체크"
        elif a["provider"] == "upbit":
            role_note = "2026 과세 유예 추진 (원화 가상자산)"
        else:
            role_note = "국내주식 비과세(50억↑ 제외) · 해외주식 250만 공제·손익통산"
        pnl_s = _fmt_krw(a["gain_krw"]) if a["has_gain"] else "—"
        acc_trs.append(
            f"<tr><td><b>{e(store.PROVIDERS.get(a['provider'], a['provider']))}</b> · {e(a['alias'])}</td>"
            f"<td>{e(a['bucket_label'])}</td>"
            f"<td class='num'>{_fmt_krw(a['total_krw'])}</td>"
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
        f'<div><small>2026 절세 배치 적정률</small><strong>{res["placement_score"]:.1f}%</strong></div>'
        f'<div><small>적정 / 개선 / 기회주의</small><strong>{res["optimal_count"]} / {res["improve_count"]} / {res["caution_count"]}건</strong></div>'
        f'<div><small>일반계좌 해외 미실현 순손익</small><strong>{e(usd_net_txt)}</strong></div>'
        f'<div><small>해외 12월 손익통산·절세 여지</small><strong>{e(usd_save_txt)}</strong></div>'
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
            f"{res['placement_score']:.0f}%",
        )
        + visuals.flow_svg("2026년 12월 연말 절세·결제 마감 타임라인", DEC_2026_TIMELINE)
        + '</div>'
    )

    law_summary = (
        '<details><summary>2026년 한국 금융세제 핵심 기준 (금투세 폐지 · 거래세 0.20% · 배당 분리과세 · ISA/연금 · 해외 250만 · 코인 유예)</summary>'
        '<ul>'
        '<li><b>국내 상장주식:</b> 금투세 폐지로 소액주주 장내 매매차익 비과세 유지(대주주 종목당 50억 원 이상 유지). 단 2026년 증권거래세는 코스피 0.20%(거래세 0.05%+농특세 0.15%)·코스닥 0.20% 적용(국내 ETF 매도 거래세 0%).</li>'
        '<li><b>고배당 분리과세 특례(2026~2028):</b> 요건 충족 고배당 상장기업 배당은 종합과세 대신 분리과세(2천만 이하 14% · 3억 이하 20% · 50억 이하 25% · 초과 30%). 자사주 소각 중심주(예: 메리츠금융지주)는 미해당이나 주당가치 복리로 과세이연.</li>'
        '<li><b>국내상장 해외·고배당 ETF:</b> 일반계좌 보유 시 매매차익·분배금 15.4% 배당소득세 + 연 2,000만 원 초과 시 금융소득종합과세 합산 → <b>ISA·연금계좌 우선 배치 필수</b>.</li>'
        '<li><b>ISA · 연금저축 · IRP:</b> ISA 연 2,000만(총 1억)·일반 200만(서민 400만) 비과세·초과 9.9% 분리과세(만기 60일 내 연금전환 10% 최대 300만 추가공제). 연금저축 600만+IRP 합산 900만 세액공제(13.2%~16.5%) 납입 마감 <b>12/31</b>.</li>'
        '<li><b>해외 직접주식(USD):</b> 연 250만 원 기본공제 후 22% 양도세(결제일 기준 1/1~12/31 합산). 2026년 미국 <b>T+1 결제 기준 12/29(화)</b> 체결까지 손익통산 또는 250만 한도 내 Step-Up 가능.</li>'
        '<li><b>가상자산 · RWA:</b> 과세 2029.1.1 유예 추진으로 2026년 매매차익 비과세 기조. 단 해외거래소 포함 해외금융계좌 월말 합계 5억 원 초과 시 차년도 6월 신고 의무 대상.</li>'
        '</ul></details>'
    )

    return (
        '<section id="tax-audit" class="cockpit" data-watch>'
        '<div class="cockpit-head"><div><h2>🛡️ 2026 한국 절세 정책 진단 &amp; 12월 잔여일 실행 점검</h2>'
        f'<small>기준일 {e(res["as_of"])} · 적용 환율 {res["fx"]:,.1f}원/USD · '
        f'<span class="{badge_cls}">절세 배치 적정률 {res["placement_score"]:.1f}%</span></small></div></div>'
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
        + '</section>'
    )


def compact_strip(directory, package, base, quote_book=None, accounts=None):
    """Compact 1-line summary strip for /desk/manager linking to /portfolio#tax-audit."""
    res = assess(directory, package, quote_book=quote_book, accounts=accounts)
    if not res["account_rows"]:
        return ""
    cls = "badge-pass" if res["placement_score"] >= 75 else ("badge-info" if res["placement_score"] >= 50 else "badge-warn")
    usd_note = (
        f" · 해외(USD) {res['usd_strategy']}"
        if res["has_general_usd"] else ""
    )
    return (
        '<div class="rebalance-bar">'
        f'<div><b>🛡️ 2026 절세 배치 &amp; 12월 점검:</b> '
        f'<span class="{cls}">배치 적정률 {res["placement_score"]:.1f}%</span> '
        f'(적정 {res["optimal_count"]} · 개선 {res["improve_count"]} · 기회주의 {res["caution_count"]}) '
        f'· <a class="chip" href="{e(base)}/portfolio#tax-audit">계좌별·12월 마감 액션 {len(res["dec_actions"])}건 보기 →</a></div>'
        f'<small>금투세 폐지 · 거래세 0.20% · 연금·ISA 마감 12/31 · 미국 T+1 마감 12/29{e(usd_note)}</small>'
        '</div>'
    )
