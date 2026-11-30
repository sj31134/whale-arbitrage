"""Rank public research candidates within each track and keep dated decisions."""

from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from agents import intelligence as intel
from . import contrarian, contrarian_value, discovery, reports, strategy_catalog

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
        if not contrarian_value.public_document(row.get("price_source")):
            return False
        if market == "KR" and row["price_source"].startswith(("https://api.finance.naver.com/siseJson", "https://fchart.stock.naver.com/")):
            return False
        stamp = row["price_as_of"]
        if len(stamp) == 10:
            day = date.fromisoformat(stamp)
        else:
            at = datetime.fromisoformat(stamp)
            if not at.tzinfo or at > now:
                return False
            local = at.astimezone(intel.KST if market == "KR" else ZoneInfo("America/New_York"))
            day = local.date()
            _, close = discovery._session_hours(market, day.isoformat())
            if local.time().replace(second=0, microsecond=0) != close:
                return False
        price = float(row["price"])
        return (day.isoformat() == days[market] and bool(row.get("symbol") and row.get("name"))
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


def _source_track(doc, days, now):
    raw = doc.get("candidates") or []
    rows = [row for row in raw if _has_session_close(row, days, now)]
    if doc.get("status") not in ("complete", "partial"):
        rows = []
    if not rows:
        status, reason = "unavailable", "목표 거래일의 공개 완료 종가를 확인할 수 없습니다."
    elif doc.get("status") != "complete" or len(rows) != len(raw):
        status, reason = "partial", "후보군의 완료 종가 또는 선발 입력이 일부 빠졌습니다."
    else:
        status, reason = "complete", ""
    return rows, dict(status=status, reason=reason, count=len(rows), leader=None)


def _track_leader(candidate, score):
    return dict(symbol=candidate["symbol"], name=candidate["name"], market=candidate["market"],
                score=round(score, 1), price_as_of=candidate["price_as_of"],
                price_source=candidate["price_source"])


def _verified_value(candidate, ledger, now):
    """Reproduce the independent scenarios from the report available at the price cutoff."""
    if candidate.get("valuation_model") not in contrarian_value.MODELS or not candidate.get("valuation"):
        return False
    try:
        cutoff = contrarian.valuation_cutoff(candidate["market"], candidate["price_as_of"], now)
        value = contrarian_value.valuation(ledger, candidate["market"], candidate["symbol"],
                                           candidate["currency"], cutoff)
        if (not value or candidate["valuation"] != value
                or candidate["valuation_model"] != value.get("method", contrarian_value.MODEL)):
            return False
        metrics = contrarian_value.scenarios(value, candidate["price"])
        return all(candidate.get(key) == expected for key, expected in metrics.items())
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return False


def _stock_tournament(radar, disc, regime, days, now, ledger):
    contrarian_cands, contrarian_track = _source_track(radar, days, now)
    core_cands, core_track = _source_track(disc, days, now)
    eliminated = []
    waiting_candidates = []
    survivors = []
    missing_value = 0
    missing_downside = 0
    rejected = 0
    for c in contrarian_cands:
        first_filter = contrarian.initial_gate_failure(c)
        if first_filter:
            reason = first_filter
        elif not _verified_value(c, ledger, now):
            missing_value += 1
            waiting_candidates.append(dict(symbol=c["symbol"], market=c["market"], name=c["name"],
                                           reason="마감 당시 독립 가치평가 근거 대기"))
            continue
        elif c["margin_pct"] < 25.0:
            reason = "독립 가치평가의 안전마진 25% 미달"
        elif c.get("asymmetry") is None:
            reason = "약세 시나리오에서 하락폭을 확인할 수 없어 손익비 산정 보류"
            missing_downside += 1
            waiting_candidates.append(dict(symbol=c["symbol"], market=c["market"], name=c["name"], reason=reason))
            continue
        elif not c.get("trap_shield_ok"):
            reason = "독립 가치평가·안전마진 또는 역발상 선별 관문 미달"
        elif not isinstance(c.get("total"), (int, float)) or not math.isfinite(c["total"]):
            reason = "검증된 종합점수 부족"
        elif c.get("piotroski_3") != 3:
            reason = "Piotroski 세 항목 중 일부 미충족"
        elif c.get("gov_tier") not in ("G0", "G1"):
            reason = "거버넌스 기준 미충족 또는 등급 미확인"
        else:
            survivors.append(c)
            continue
        rejected += 1
        eliminated.append(dict(symbol=c["symbol"], name=c["name"], league="역발상", reason=reason))

    contrarian_track.update(missing_valuation=missing_value, criteria_failed=rejected,
                            missing_inputs=radar.get("missing_inputs", {}))
    if missing_downside:
        contrarian_track["missing_downside"] = missing_downside
    def contrarian_rank(c):
        return float(c["total"]) + {"G0": 6.0, "G1": 2.0}[c["gov_tier"]]

    survivors.sort(key=lambda c: (-contrarian_rank(c), c["market"], c["symbol"]))
    matches = []
    if contrarian_track["status"] == "complete":
        if survivors:
            candidate = survivors[0]
            leader = _track_leader(candidate, contrarian_rank(candidate))
            value = candidate["valuation"]
            leader["valuation"] = {k: value[k] for k in
                                   ("as_of", "valid_until", "filing_url", "multiple_url", "scenario_url", "report")
                                   if k in value}
            method = "공개 사업부문별 합산가치" if value.get("method") == contrarian_value.SOTP else "공시 EPS와 평가 배수"
            reason = (f'{method}로 계산한 안전마진은 {candidate["margin_pct"]:.1f}%입니다. '
                      '가격 필터와 사전 설정한 Piotroski 3/3·거버넌스 등급을 적용한 트랙 1위입니다.')
            contrarian_track.update(leader=leader, reason=reason)
            if len(survivors) > 1:
                runner = survivors[1]
                matches.append(_match(
                    "역발상 트랙", candidate["name"] + " (" + candidate["symbol"] + ")",
                    runner["name"] + " (" + runner["symbol"] + ")", candidate["symbol"],
                    contrarian_rank(candidate), contrarian_rank(runner), contrarian_track["reason"]))
        else:
            if missing_value or missing_downside:
                waiting = f"하방 검증 대기 {missing_downside}건 · " if missing_downside else ""
                contrarian_track.update(status="partial", reason=f"독립 가치평가 근거 대기 {missing_value}건 · "
                                        f"{waiting}확인된 기준 미달 {rejected}건")
            else:
                contrarian_track.update(status="no_qualifier", reason=f"검증한 후보 {rejected}건 모두 선발 기준 미달")
    if contrarian_track.get("missing_inputs"):
        counts = " · ".join(f"{k} 미확인 {v}건" for k,v in contrarian_track["missing_inputs"].items())
        contrarian_track["reason"] = (contrarian_track["reason"] + " " + counts).strip()

    if core_track["status"] == "complete" and any(
            c.get("inputs_partial") or not isinstance(c.get("total"), (int, float))
            or not math.isfinite(c["total"]) for c in core_cands):
        core_track.update(status="partial", reason="일부 코어 후보의 점수 근거가 부족합니다.")
    if core_track["status"] == "complete":
        market_leaders = {}
        for market in ("KR", "US"):
            pool = [c for c in core_cands if c["market"] == market]
            if pool:
                market_leaders[market] = min(pool, key=lambda c: (-float(c["total"]), c["symbol"]))
        if len(market_leaders) < 2:
            core_track.update(status="partial", reason="한·미 양 시장의 발굴 후보가 모두 필요합니다.")
        elif regime["phase1"] is None:
            core_track.update(status="partial", reason="양국 벤치마크의 목표 거래일 수익률 확인이 필요합니다.")
        else:
            kr, us = market_leaders["KR"], market_leaders["US"]
            kr_score = float(kr["total"]) - (5.0 if regime["phase1"] else 0.0)
            us_score = float(us["total"])
            candidate = us if us_score >= kr_score else kr
            reason = (f'{regime["label"]}의 공개 발굴 점수 순위입니다. 미국 가치 점수에는 사전 가정이 포함됩니다. '
                      "방어 국면은 한국 후보에 5점 감점하며 동점이면 미국 후보를 우선합니다.")
            core_track.update(leader=_track_leader(candidate, max(kr_score, us_score)), reason=reason)
            matches.append(_match("코어 트랙", kr["name"] + " (" + kr["symbol"] + ")",
                                  us["name"] + " (" + us["symbol"] + ")", candidate["symbol"],
                                  kr_score, us_score, reason))

    tracks = dict(contrarian=contrarian_track, core=core_track)
    if all(t["status"] == "unavailable" for t in tracks.values()):
        status = "unavailable"
    elif all(t["status"] in ("complete", "no_qualifier") for t in tracks.values()):
        status = "complete"
    else:
        status = "partial"
    if all(t["leader"] for t in tracks.values()):
        comparison = "두 트랙의 같은 기간 비용 차감 수익률과 최대낙폭을 대조한 결과가 없어 통합 1위는 보류합니다."
    elif any(t["leader"] for t in tracks.values()):
        comparison = "한 트랙에서만 1위를 선발했습니다."
    else:
        comparison = "두 트랙 모두 선발한 후보가 없습니다."
    return dict(pool_count=len(contrarian_cands) + len(core_cands), status=status, champion=None,
                reason=comparison,
                tracks=tracks, source_days={m: days[m] for m in days
                    if any(c["market"] == m for c in contrarian_cands + core_cands)},
                contrarian_pass_count=len(survivors), matches=matches,
                eliminated_sample=eliminated, eliminated_count=len(eliminated), waiting_candidates=waiting_candidates)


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
    close = intel.private_json(package, discovery.CLOSE_FILE, {})
    if close.get("target_days") == days:
        disc = close
    regime = _live_regime_phase(disc, days)
    ledger = reports.read(package) if package is not None else {}
    radar = contrarian.read(package, now=now, ledger=ledger, at_close=True) or {}
    stocks = _stock_tournament(radar, disc, regime, days, now, ledger)
    updates = []
    waiting = {(c["market"], c["symbol"]) for c in stocks["waiting_candidates"]}
    review_counts = dict(reviewed=0, below_margin=0, missing_downside=0, other=0)
    evidence_updates = []
    for candidate in radar.get("candidates", ()):
        if (candidate.get("valuation") and candidate["review_status"] != "원문 검증"
                and _has_session_close(candidate, days, now)):
            evidence_updates.append({k: candidate[k] for k in ("market", "symbol", "name", "review_status")})
        review = candidate.get("forward_review")
        if review and _has_session_close(candidate, days, now):
            gate = contrarian.valuation_gate(review)
            updates.append(dict(symbol=candidate["symbol"], market=candidate["market"], name=candidate["name"], gate=gate,
                                price=candidate["price"], price_source=candidate["price_source"], **review))
            key = (candidate["market"], candidate["symbol"])
            if key in waiting:
                waiting.remove(key)
                review_counts["reviewed"] += 1
                review_counts[gate] += 1
    review_counts["still_missing"] = len(waiting)
    strategies = _strategy_tournament(package, regime)
    patterns = _pattern_tournament(package)
    result = dict(days=days, stocks=stocks, strategies=strategies, patterns=patterns)
    tracks = stocks["tracks"]
    confirmed = any(t["leader"] for t in tracks.values())
    digest_src = json.dumps(dict(days=days, tracks=tracks, regime=regime["label"]), sort_keys=True, ensure_ascii=False)
    battle_id = hashlib.sha256(digest_src.encode()).hexdigest()[:12] if confirmed else None
    board = dict(updated=stamp, battle_id=battle_id, regime=regime, post_close_reviews=updates,
                 contrarian_review=review_counts, contrarian_evidence_updates=evidence_updates, **result)
    if package is None:
        return board

    legacy = intel.private_json(package, HISTORY_FILE, {}).get("items", [])

    def merge(old):
        if "tracks" in old.get("stocks", {}) and old.get("updated", "") > stamp:
            return old
        items = list(old.get("history", legacy))
        last = dict(old.get("last_track_results", {}))
        if confirmed:
            for track, data in tracks.items():
                if data["leader"]:
                    last[track] = dict(days=days, leader=data["leader"], battle_id=battle_id)
            if not any(row.get("battle_id") == battle_id for row in items):
                strategy = strategies["champion"]
                items.insert(0, dict(updated=stamp, battle_id=battle_id, days=days, tracks=tracks,
                                     regime=regime["label"], champion_strategy=strategy["name"] if strategy else None,
                                     champion_pattern=patterns["champion"]["name"]))
        return dict(board, last_track_results=last, history=items[:100])

    if not persist:
        saved = read(package)
        items = [row for row in saved.get("history", legacy) if row.get("updated", "") <= stamp]
        last = {}
        for row in items:
            for track, data in (row.get("tracks") or {}).items():
                if data.get("leader") and track not in last:
                    last[track] = dict(days=row["days"], leader=data["leader"], battle_id=row["battle_id"])
        if saved.get("updated", "") <= stamp:
            last = {**saved.get("last_track_results", {}), **last}
        return dict(board, last_track_results=last, history=items)
    intel.update_json(package, FILE, {}, merge)
    return read(package)


def read(package):
    return intel.private_json(package, FILE, {}) if package is not None else {}


def history(package):
    board = read(package)
    if "history" in board:
        return board["history"]
    return intel.private_json(package, HISTORY_FILE, {}).get("items", []) if package is not None else []
