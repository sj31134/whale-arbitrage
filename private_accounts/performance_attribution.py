"""대조를 마친 기간 성과를 계좌·통화별 기여로 나눠 보여 준다.

입출금 대조가 끝난 기간(performance_reconciliations.json)만 쓴다. 대조하지 않은 기간은 입출금과 수익을
가를 수 없으므로 넣지 않는다. 통화가 다른 손익은 합치지 않는다. 지수 대비 비교는 아직 하지 않는다.
"""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from html import escape

from agents import intelligence as intel
from . import account_performance, daily_review, store


def reconciled(package):
    """기간별 최신 대조 결과에 계좌 정보를 붙인다."""
    ledger = intel.private_json(package, account_performance.FILE, {})
    out = []
    for key, (first, last) in account_performance.intervals(package).items():
        versions = ledger.get(key) or []
        if not versions:
            continue
        data = versions[-1]["data"]
        try:
            gain, base = Decimal(data["gain"]), Decimal(str(first["value"]))
            rate = Decimal(data["rate"]) if data.get("rate") is not None else None
        except (InvalidOperation, KeyError, TypeError):
            continue
        out.append(dict(provider=first["provider"], account=first["account"], currency=first["currency"],
                        begin=data["begin"], end=data["end"], gain=gain, rate=rate, base=base))
    return out


def summarize(rows):
    """통화별로 손익 합계, 기초 평가액 대비 수익률(근사), 계좌별 기여를 계산한다."""
    result = {}
    for row in rows:
        bucket = result.setdefault(row["currency"], dict(gain=Decimal(0), base=Decimal(0), accounts={}, begin=row["begin"], end=row["end"]))
        bucket["gain"] += row["gain"]
        bucket["base"] += row["base"]
        bucket["begin"], bucket["end"] = min(bucket["begin"], row["begin"]), max(bucket["end"], row["end"])
        key = (row["provider"], row["account"])
        account = bucket["accounts"].setdefault(key, dict(gain=Decimal(0), base=Decimal(0), periods=0))
        account["gain"] += row["gain"]
        account["base"] += row["base"]
        account["periods"] += 1
    for bucket in result.values():
        spread = sum(abs(a["gain"]) for a in bucket["accounts"].values())
        bucket["rate"] = bucket["gain"] * 100 / bucket["base"] if bucket["base"] > 0 else None
        for account in bucket["accounts"].values():
            account["share"] = account["gain"] * 100 / spread if spread else Decimal(0)
            account["rate"] = account["gain"] * 100 / account["base"] if account["base"] > 0 else None
    return result


def drawdowns(package):
    """계좌·통화별 평가액의 고점 대비 최대 하락률. 입출금을 가르지 않은 평가액 기준이다."""
    history = intel.private_json(package, daily_review.FILE, {})
    series = {}
    for day in sorted(history):
        for point in history[day].get("valuations", []):
            if point.get("value") is None:
                continue
            series.setdefault((point["provider"], point["account"], point["currency"]), {})[point["as_of"]] = Decimal(str(point["value"]))
    out = {}
    for key, points in series.items():
        peak, worst = None, Decimal(0)
        for stamp in sorted(points, key=datetime.fromisoformat):
            value = points[stamp]
            peak = value if peak is None or value > peak else peak
            if peak > 0:
                worst = min(worst, (value - peak) * 100 / peak)
        if len(points) >= 2:
            out[key] = worst
    return out


def _pct(value):
    return "미산출" if value is None else f"{value:+.2f}%"


def panel(package):
    summary = summarize(reconciled(package))
    out = ['<section id="attribution"><h2>성과 기여도</h2>']
    if not summary:
        out.append('<p class="action-empty">입출금 대조를 마친 기간이 없습니다. 아래 "입출금 조정 계좌 성과"에서 기간을 대조하면 '
                   "계좌별 손익과 기여 비중이 여기에 나옵니다.</p></section>")
        return "".join(out)
    falls = drawdowns(package)
    out.append("<p>입출금 대조를 마친 기간만 합쳤습니다. 통화가 다른 손익은 합치지 않습니다. "
               "수익률은 기초 평가액 대비 근사값이고, 고점 대비 하락은 입출금을 가르지 않은 평가액 기준입니다.</p>")
    for currency, bucket in sorted(summary.items()):
        out.append(f'<h3>{escape(currency)} · 손익 {escape(store.fixed(bucket["gain"]))} · {escape(_pct(bucket["rate"]))} · '
                   f'{escape(bucket["begin"][:10])} ~ {escape(bucket["end"][:10])}</h3>'
                   '<div class="comparison"><table><thead><tr><th>계좌</th><th>대조 기간</th><th>손익</th><th>수익률</th>'
                   "<th>기여 비중</th><th>평가액 고점 대비</th></tr></thead><tbody>")
        ranked = sorted(bucket["accounts"].items(), key=lambda pair: pair[1]["gain"], reverse=True)
        for (provider, account), row in ranked:
            share = row["share"]
            width = min(100, abs(share))
            fall = falls.get((provider, account, currency))
            out.append(f'<tr><td>{escape(store.PROVIDERS.get(provider, provider))} · {escape(account)}</td><td>{row["periods"]}개</td>'
                       f'<td class="{"amount-gain" if row["gain"] >= 0 else "amount-loss"}">{escape(store.fixed(row["gain"]))}</td>'
                       f'<td>{escape(_pct(row["rate"]))}</td>'
                       f'<td><span class="inline-meter"><i class="{"" if share >= 0 else "neg"}" style="width:{width:.1f}%"></i></span>{share:+.1f}%</td>'
                       f'<td>{escape(_pct(fall))}</td></tr>')
        out.append("</tbody></table></div>")
    return "".join(out) + "</section>"
