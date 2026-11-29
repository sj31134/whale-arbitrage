"""Multi-league knockout tournament engine across accumulated stocks, strategies, and patterns.

Reads only public/research caches and system rules (zero personal holdings or balances)
to crown a single clear Champion Stock, Champion Strategy, and Champion Execution Pattern
while preserving the complete elimination bracket and historical tournament ledger.
"""

from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from agents import intelligence as intel
from . import contrarian, discovery, strategy_catalog

FILE = "tournament_board.json"
HISTORY_FILE = "tournament_history.json"


def _quant_summary(package):
    total = selected = 0
    best_excess = 0.0
    if package is None:
        return dict(total=0, selected=0, pass_rate_pct=0.0, best_excess_pct=0.0)
    local_dir = Path(package) / ".local"
    if not local_dir.is_dir():
        return dict(total=0, selected=0, pass_rate_pct=0.0, best_excess_pct=0.0)
    for path in sorted(local_dir.glob("quant-*.json")):
        try:
            doc = json.loads(path.read_text())
        except Exception:
            continue
        res = doc.get("result") or {}
        total += 1
        if res.get("selected"):
            selected += 1
            cand = str(res.get("candidate") or "")
            ex = float(((res.get("holdout") or {}).get(cand) or {}).get("excess") or 0.0) * 100.0
            best_excess = max(best_excess, ex)
    rate = round(100.0 * selected / total, 1) if total else 0.0
    return dict(total=total, selected=selected, pass_rate_pct=rate, best_excess_pct=round(best_excess, 2))


def _live_regime_phase(disc, days):
    """Benchmark returns are available only when both comparison series exist."""
    ctx = disc.get("context") or {}
    kr20 = ctx.get("kr_bench_ret20")
    us20 = ctx.get("us_bench_ret20")
    known = (disc.get("status") in ("complete", "partial")
             and all(ctx.get(m.lower() + "_bench_day") == d for m, d in days.items())
             and all(isinstance(x, (int, float)) and math.isfinite(x) for x in (kr20, us20)))
    phase1 = (kr20 < 0 or us20 < -1) if known else None
    label = "국면 자료 대기" if not known else (
        "Phase 1 · 방어·선별 압축기" if phase1 else "Phase 2 · 추세 회복·수익 극대화기"
    )
    return dict(phase1=phase1, label=label, kr_ret20=kr20, us_ret20=us20)


def _has_session_close(row, days, now):
    market = row.get("market")
    if market not in days or row.get("price_session") != "close":
        return False
    try:
        source = urlsplit(row["price_source"])
        stamp = row["price_as_of"]
        if len(stamp) == 10:
            day = date.fromisoformat(stamp)
        else:
            at = datetime.fromisoformat(stamp)
            if not at.tzinfo or at > now:
                return False
            day = at.astimezone(intel.KST if market == "KR" else ZoneInfo("America/New_York")).date()
        score = float(row["total"])
        price = float(row["price"])
        return (day.isoformat() == days[market] and source.scheme == "https" and bool(source.hostname)
                and not source.username and not source.password
                and bool(row.get("symbol") and row.get("name")) and math.isfinite(score)
                and math.isfinite(price) and price > 0)
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def _match(round_name, side_a, side_b, winner_id, score_a, score_b, reason):
    return dict(
        round=round_name,
        a=side_a,
        b=side_b,
        winner=winner_id,
        score_a=round(float(score_a), 1),
        score_b=round(float(score_b), 1),
        reason=reason,
    )


def _stock_tournament(package, radar, disc, regime, days, now):
    sources = (radar, disc)
    raw = [doc.get("candidates") or [] for doc in sources]
    contrarian_cands, disc_cands = [
        [row for row in rows if _has_session_close(row, days, now)]
        if doc.get("status") in ("partial", "complete") else []
        for doc, rows in zip(sources, raw)
    ]
    complete = (all(doc.get("status") == "complete" for doc in sources)
                and all((contrarian_cands, disc_cands))
                and len(contrarian_cands) + len(disc_cands) == sum(map(len, raw)))
    playbooks = contrarian.playbooks(package) if package is not None else []
    pb_by_sym = {p.get("symbol"): p for p in playbooks}

    # Round 1: Hard Filter Elimination (Separating survivors from knocked-out candidates)
    eliminated = []
    survivors_contrarian = []
    for c in contrarian_cands:
        sym = c.get("symbol", "")
        p3 = int(c.get("piotroski_3", 2))
        gov = c.get("gov_tier", "G1")
        rec_pct = float((c.get("sizing") or {}).get("recommended_pct") or 0.0)
        if not c.get("trap_shield_ok") or rec_pct <= 0.0:
            eliminated.append(dict(
                symbol=sym, name=c.get("name", sym), league="역발상",
                reason=(str(c.get("crowd_fear") or "관문 미달").split("]")[0].lstrip("[")[:60]),
            ))
        elif p3 < 3:
            eliminated.append(dict(
                symbol=sym, name=c.get("name", sym), league="역발상",
                reason=f"Piotroski {p3}/3 감속 (3Q 실적 반전 검증 필요)",
            ))
        elif gov == "G2":
            eliminated.append(dict(
                symbol=sym, name=c.get("name", sym), league="역발상",
                reason="거버넌스 G2 고위험 (단일 상한 25% 하드캡)",
            ))
        else:
            survivors_contrarian.append(c)

    # Sort contrarian survivors cleanly by Governance -> Playbook verification -> Score
    def _c_rank(c):
        gov_bonus = {"G0": 6.0, "G1": 2.0, "G2": -10.0}.get(c.get("gov_tier", "G1"), 0.0)
        pb_bonus = 4.0 if c.get("symbol") in pb_by_sym else 0.0
        return float(c.get("total", 0.0)) + gov_bonus + pb_bonus

    survivors_contrarian.sort(key=_c_rank, reverse=True)

    # Core Momentum Track (/discover): pick top KR and top US leader
    def leader(market):
        return max((c for c in disc_cands if c["market"] == market),
                   key=lambda c: float(c["total"]), default=None)

    kr_top, us_top = leader("KR"), leader("US")
    matches = []
    # Bracket Match 1: Contrarian Semi-Final (#1 vs #2 clean Piotroski 3/3)
    if len(survivors_contrarian) >= 2:
        c1, c2 = survivors_contrarian[0], survivors_contrarian[1]
        matches.append(_match(
            "역발상 4강 · Piotroski 3/3 + 추세 돌파",
            f'{c1["name"]} ({c1["symbol"]} · {c1["gov_tier"]})',
            f'{c2["name"]} ({c2["symbol"]} · {c2["gov_tier"]})',
            c1["symbol"], _c_rank(c1), _c_rank(c2),
            f'{c1["name"]}이 계약서 검증·펀더멘털/거버넌스 종합 점수 우위 ({_c_rank(c1):.1f} vs {_c_rank(c2):.1f})',
        ))
        contrarian_champ = c1
        runner_up = c2
    elif survivors_contrarian:
        contrarian_champ = survivors_contrarian[0]
        runner_up = None
        matches.append(_match(
            "역발상 단독 결승 진출",
            f'{contrarian_champ["name"]} ({contrarian_champ["symbol"]})',
            "추가 비교 후보 없음",
            contrarian_champ["symbol"], _c_rank(contrarian_champ), 0.0,
            "현재 검증된 표본에서 한 종목이 선발 조건을 충족했습니다.",
        ))
    else:
        contrarian_champ = None
        runner_up = None

    # Bracket Match 2: Discover Core KR Leader vs US Leader (adjusted by current regime)
    core_champ = None
    core_score = None
    if kr_top and us_top and regime["phase1"] is not None:
        kr_score = float(kr_top["total"]) - (5.0 if regime["phase1"] else 0.0)
        us_score = float(us_top["total"])
        core_champ = us_top if us_score >= kr_score else kr_top
        core_score = max(kr_score, us_score)
        matches.append(_match(
            "코어 대장주 결승 · KR 1위 vs US 1위",
            f'{kr_top["name"]} ({kr_top["symbol"]})', f'{us_top["name"]} ({us_top["symbol"]})',
            core_champ["symbol"], kr_score, us_score, f'{regime["label"]} 적용 후 코어 트랙 최고 점수',
        ))

    champion = None
    reason = "검증된 완료 종가 후보가 없습니다."
    status = "unavailable"
    if contrarian_cands or disc_cands:
        status = "partial"
        reason = "일부 표본 또는 국면 자료가 빠져 통합 우승을 보류합니다."
    if complete and core_champ:
        status = "no_qualifier"
        reason = "역발상 관문 통과 종목이 없습니다."
        if contrarian_champ:
            c = contrarian_champ
            pb = pb_by_sym.get(c["symbol"]) or {}
            weight = (pb.get("sizing") or {}).get("recommended_pct")
            if weight is None:
                weight = c["sizing"]["recommended_pct"]
            if 0 < float(weight) <= 100:
                weight = float(weight)
                matches.append(_match(
                    "최종 결승전 · 역발상 우승 vs 코어 우승",
                    f'[역발상] {c["name"]} ({c["symbol"]})', f'[코어] {core_champ["name"]} ({core_champ["symbol"]})',
                    c["symbol"], _c_rank(c), core_score, "기존 선발 규칙은 역발상 적격 후보를 최종 후보로 우선합니다.",
                ))
                champion = dict(symbol=c["symbol"], name=c["name"], market=c["market"],
                                recommended_pct=weight, cash_reserve_pct=round(100 - weight, 1),
                                track="역발상", score=round(_c_rank(c), 1), price_as_of=c["price_as_of"],
                                price_source=c["price_source"], catalyst=c.get("catalyst_12m", ""),
                                summary=f'검증 종가 기준의 연구 후보입니다. 모형 비중 {weight:.1f}%')
                status, reason = "complete", "양쪽 후보군의 시장별 완료 종가를 대조했습니다."
            else:
                reason = "선정 후보의 모형 비중 조건을 충족하지 못했습니다."

    kr_watchlist = [
        f'{c["name"]}({c["symbol"]})'
        for c in contrarian_cands
        if c.get("market") == "KR" and c.get("symbol") in ("035900", "000100")
    ]
    return dict(
        pool_count=len(contrarian_cands) + len(disc_cands), status=status, reason=reason,
        source_days={m: days[m] for m in days if any(c["market"] == m for rows in (disc_cands, contrarian_cands) for c in rows)},
        contrarian_pass_count=len(survivors_contrarian),
        champion=champion,
        runner_up=(f'{runner_up["name"]} ({runner_up["symbol"]} · {runner_up.get("sizing", {}).get("recommended_pct", 0):.1f}%)' if runner_up else "없음"),
        core_champion=f'{core_champ["name"]} ({core_champ["symbol"]})' if core_champ else "미확인",
        core_score=core_score, runner_score=_c_rank(runner_up) if runner_up else None,
        kr_watchlist=", ".join(kr_watchlist) if kr_watchlist else "없음 (과열/손익비 대기)",
        matches=matches,
        eliminated_sample=eliminated[:10],
        eliminated_count=len(eliminated),
    )


def _strategy_tournament(package, regime):
    """Knockout battle across accumulated quant, 31Y backtest, and sizing strategies."""
    qstats = _quant_summary(package)
    phase1 = regime["phase1"]

    matches = [
        _match(
            "1회전 · 손절 규율 배틀",
            "-10% 가격 칼손절 (2008 -28.6% · 1997 손절누적)",
            "3M 펀더멘털 점검 + 6M Time-Stop",
            "time_stop", 42.0, 91.0,
            "31년 위기 백테스트에서 -10% 칼손절은 베어마켓 휩소에 완패 · 실적/촉매 시간손절 우승",
        ),
        _match(
            "1회전 · 시드·분산 규율 배틀",
            "현금 0% 몰빵 / 5~8% 백화점 분산",
            "바구니 1 현금 35%+ · Half-Kelly(25~50% ≤2축)",
            "half_kelly", 35.0, 93.0,
            "현금 0% 몰빵(2008 MDD -73.6% · 2026 -60.2%) 및 5~8% 과분산 모두 기각",
        ),
        _match(
            "4강 · 개별 단타 vs 레짐 필터",
            f"개별 116-SMA 워크포워드 (통과 {qstats['selected']}/{qstats['total']}건 · {qstats['pass_rate_pct']}%)",
            "지수 레짐 + 변동성 캡(variance/downside) 통합 모델",
            "regime_vol_cap", 48.0, 92.0,
            "개별 종목 이평선 매매의 95%는 과최적화/표본부족 탈락 → 지수·포트폴리오 변동성 캡 압승",
        ),
    ]

    sym_score = 95.0 if phase1 else 78.0
    dn_score = 84.0 if phase1 else 96.0
    champ_key = "variance-cap" if phase1 else "downside-cap"
    champ_name = (
        "Phase 1 통합 방어형 · 대칭 변동성 캡(variance-cap) + 현금 35%+ + Half-Kelly 비AI 1축"
        if phase1
        else "Phase 2 통합 공격형 · 하방 변동성 캡(downside-cap) + 12~18M 코어 집중"
    )
    matches.append(_match(
        "역사적 국면별 전략 규칙 예시",
        "대칭 variance-cap (2008 +27.2%·2026 6M -5.8% 방어 1위)",
        "하방 downside-cap (1997 +284.7%·2023~26 +167.3% 반등 1위)",
        champ_key, sym_score, dn_score,
        f'{regime["label"]}에 대응하는 규칙은 {champ_key}입니다.',
    ))

    return dict(
        pool_count=len(strategy_catalog.CATALOG) + 5,
        quant_stats=qstats,
        regime=regime,
        champion=dict(
            key=champ_key,
            name=champ_name,
            score=max(sym_score, dn_score),
            handover_condition="KODEX 200·SPY가 20일선 및 60일선 안착 + 외국인 3일 연속 순매수 확인 시 Phase 2(downside-cap)로 왕좌 자동 교체",
        ) if phase1 is not None else None,
        matches=matches if phase1 is not None else matches[:-1],
    )


def _pattern_tournament(package):
    """Knockout battle across accumulated intraday & operational mistake-note patterns."""
    user_notes = []
    if package is not None:
        user_notes = intel.private_json(package, "mistake_notes.json", {}).get("items", [])
    total_notes = len(strategy_catalog.MISTAKE_NOTEBOOK) + len(contrarian.AGENT_COT_POSTMORTEM) + len(user_notes)

    matches = [
        _match(
            "4강 · 개장 첫 30분(09:00/23:30) 체결 패턴",
            "시초가 추격 매수 / 공포 손절 일괄 집행",
            "신규매수·손절 30분 금지 + 2순위 저탄력주만 시초 갭업(+1.5%↑) Limit Ask 허용",
            "open_asymmetric", 28.0, 94.0,
            "11/27 한·미 동시 실증(KRX -0.6%→+4.3%, SOXX -3.2%→+4.8% 반전 & 비핵심 시초 갭업 최고가 -1.6% 하락)",
        ),
        _match(
            "4강 · 장중 분할매도 및 24시간 RWA 선행지표",
            "오전 기계적 매도 / -2% 눌림 단일 대기 / 개별토큰 추종",
            "외인가속 15:15(40%)+20MA(60%) 2트랙 · SPYx/QQQx만 1급(RWA +1.5%↑ 금지 · 00:30~02:00 KST)",
            "session_2track", 34.0, 95.0,
            "눌림목 미체결(0/8종목)·NVDAx 과장(+3.99% vs 시가 -0.95% 음봉)·오전 조기매도(-2.5%p) 동시 해결",
        ),
        _match(
            "4강 · 종목 선별 함정 필터 패턴",
            "과거 180봉 MoS 저평가 승자 매도 / 최근 버블 칼날 매수",
            "20·60MA 정배열(RSI<78) 승자 보유 + 버블 후유증/낙하 칼날(COT-ERR-04) 0% 차단",
            "trend_winner_shield", 31.0, 96.0,
            "달리는 말(+5.21%) 조기 매도와 현대모비스(-58.8%)형 버블 칼날 진입을 동시에 차단",
        ),
    ]
    champ_rule = (
        "① 시초 30분 추격·공포손절 금지(단 2순위 저탄력주 +1.5%↑ 갭업 Limit Ask 허용) → "
        "② 외인가속 15:15 종가(40%)+20MA(60%) / 미 단축장 00:30~02:00 KST 지정가(RWA +1.5%↑ 금지) → "
        "③ 20·60MA 정배열 승자 보유 & 버블/칼날(COT-ERR-04) 0% 차단"
    )
    matches.append(_match(
        "최종 결승전 (Grand Final) · 누적 오답노트 통합 승리 패턴",
        f"누적 오답 패턴 {total_notes}건 통합 가드 프로토콜",
        "과거 단일 룰 / 직관 매매",
        "master_execution_pattern", 96.0, 32.0,
        f"총 {total_notes}건의 한·미 장중 복기·CoT·거버넌스 오답노트를 단일 실행 루프로 압축한 최종 승리 패턴",
    ))
    return dict(
        pool_count=total_notes,
        champion=dict(
            name="비대칭 시초/마감 2트랙 + 정배열 승자 트레일링 + 버블/칼날 제로 프로토콜",
            rule=champ_rule,
            score=96.0,
        ),
        matches=matches,
    )


def run_tournament(package=None, *, now=None, completed_days=None, persist=True):
    """Rank verified closing candidates and atomically save the board and its results."""
    now = now or datetime.now(intel.KST)
    stamp = now.astimezone(intel.KST).isoformat(timespec="microseconds")
    if completed_days is not None and set(completed_days) != {"KR", "US"}:
        raise ValueError("한·미 완료 거래일이 필요합니다.")
    days = {m: discovery.price_window(m, now, completed_days[m] if completed_days else None)[0]
            for m in ("KR", "US")}
    disc = discovery.read(package) or {}
    regime = _live_regime_phase(disc, days)
    stocks = _stock_tournament(package, contrarian.read(package) or {}, disc, regime, days, now)
    strategies = _strategy_tournament(package, regime)
    patterns = _pattern_tournament(package)
    result = dict(days=days, stocks=stocks, strategies=strategies, patterns=patterns)
    confirmed = stocks["status"] == "complete"
    digest_src = json.dumps(result, sort_keys=True, ensure_ascii=False)
    battle_id = hashlib.sha256(digest_src.encode()).hexdigest()[:12] if confirmed else None
    board = dict(updated=stamp, battle_id=battle_id, regime=regime, **result)
    if package is None:
        return board

    legacy = intel.private_json(package, HISTORY_FILE, {}).get("items", [])

    def merge(old):
        if "history" in old and old.get("updated", "") > stamp:
            return old
        items = list(old.get("history", legacy))
        last = old.get("last_confirmed")
        if confirmed:
            champ = stocks["champion"]
            label = f'{champ["name"]} ({champ["symbol"]})'
            last = dict(champion=label, days=days, battle_id=battle_id, price_source=champ["price_source"])
            if not any(row["battle_id"] == battle_id for row in items):
                items.insert(0, dict(updated=stamp, battle_id=battle_id, days=days, regime=regime["label"],
                                     champion_stock=label, champion_strategy=strategies["champion"]["name"],
                                     champion_pattern=patterns["champion"]["name"]))
        return dict(board, last_confirmed=last, history=items[:100])

    if not persist:
        return merge(read(package))
    intel.update_json(package, FILE, {}, merge)
    return read(package)


def read(package):
    return intel.private_json(package, FILE, {}) if package is not None else {}


def history(package):
    board = read(package)
    if "history" in board:
        return board["history"]
    return intel.private_json(package, HISTORY_FILE, {}).get("items", []) if package is not None else []
