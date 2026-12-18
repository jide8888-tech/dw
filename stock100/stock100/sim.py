"""하루 2번 매매 시뮬레이션 — 실시간처럼, 그날 규칙을 통과한 매수 신호 중 시간순으로 먼저 온 2종목만 산다고 가정한다.

같은 시각에 여러 신호가 나면 5분 거래대금이 큰 쪽을 먼저, 같은 종목은 하루 한 번만 산다.
규칙 E (B 먼저 + D2) 는 B·D2 신호를 합쳐 시간순 2개, 같은 시각이면 B 를 먼저 산다 — 그날 B 가 올지는 미리 알 수 없으므로
'B 가 있는 날은 B 만' 이 아니라 실제로 따라 할 수 있는 시간순으로 합친다.
매도 방법별 결과는 evaluate.py 가 계산한 값(1분봉이 있으면 1분봉)을 그대로 쓴다. 상한가 신호는 이미 빠져 있다.
"""
from __future__ import annotations

import statistics as st


def _strong(x):
    return lambda r: r.get("breadth") is not None and r["breadth"] >= x["strong"]


def _either(first, then):
    """first 또는 then 을 통과한 신호. picks 가 같은 시각이면 first 쪽을 먼저 고르도록 우선순위를 붙인다"""
    f = lambda r: first(r) or then(r)
    f.first = lambda r: 0 if first(r) else 1
    return f


def e_parts(cfg):
    """규칙 E 의 두 부분 (B, D2) — 시뮬레이션과 실시간 자동매매(trade.py)가 같은 기준을 쓰도록 한 곳에서 정의.
    B = ①② 추격형 매수 신호 중 신호 때 상위 100 상승비율 ≥ 시장강세 기준(85%) / D2 = ④ 길목 매수 후보 중 시장하락중 아님"""
    tg = cfg["watch"].get("tags", {})
    strong = _strong({"strong": float(tg.get("market_strong_pct", 85.0))})
    b = lambda r: r.get("grp") != "alley" and strong(r)
    d2 = lambda r: r.get("grp") == "alley" and "시장하락중" not in (r.get("tags") or "")
    return b, d2


def rules(cfg) -> list[tuple[str, object]]:
    tg = cfg["watch"].get("tags", {})
    x = {"strong": float(tg.get("market_strong_pct", 85.0))}
    strong = _strong(x)
    chase = lambda r: r.get("grp") != "alley"         # A·B·C = ①② 추격형 신호, D = ④ 길목 매수 후보
    b, d2 = e_parts(cfg)
    return [
        ("A 전체", chase),
        (f"B 시장강세({x['strong']:g}%↑)만", b),
        ("C 시장강세 + 전일급등·신고가 제외", lambda r: chase(r) and strong(r) and "전일급등" not in (r.get("tags") or "")
         and "신고가" not in (r.get("lv_pos") or "")),
        ("D ④길목 매수 후보 (시장 상관없이)", lambda r: r.get("grp") == "alley"),
        ("D2 ④길목 시장 회복 뒤만", d2),
        ("D3 ④길목 시장 회복 뒤 + 매도소진→재유입", lambda r: r.get("grp") == "alley"
         and "시장하락중" not in (r.get("tags") or "") and "매도소진" in (r.get("tags") or "")),
        ("D4 ④길목 시장 회복 뒤 + 털고회복", lambda r: r.get("grp") == "alley"
         and "시장하락중" not in (r.get("tags") or "") and "털고회복" in (r.get("tags") or "")),
        ("E B 먼저 + D2 (합쳐서 하루 2개)", _either(b, d2)),
    ]


def exits(cfg) -> list[tuple[str, str]]:
    from .evaluate import strategies
    names = dict(strategies(cfg))
    return [(k, names[k]) for k in ("stopclose", "confirm", "fixed") if k in names]


def _val(r, k):
    v = (r.get("strat") or {}).get(k)
    return v[0] if v and v[0] is not None else None


def picks(rows, rule, exit_keys, dval=None, n=2) -> dict[str, list[dict]]:
    """{날짜: [그날 산 신호(최대 n개)]} — 결과를 계산할 수 없는 신호(가격 기록 없음)는 건너뜀"""
    dval = dval or {}
    days = sorted({r["date"] for r in rows})
    out = {}
    for d in days:
        cand = [r for r in rows if r["date"] == d and rule(r) and all(_val(r, k) is not None for k in exit_keys)]
        pri = getattr(rule, "first", None)          # 규칙 E: 같은 시각이면 B 먼저
        cand.sort(key=lambda r: (r["time"], pri(r) if pri else 0,
                                 -(dval.get((r["date"], r["grp"], r["time"], r["code"])) or 0), r["grp"] != "live"))
        got, seen = [], set()
        for r in cand:
            if r["code"] in seen:
                continue
            got.append(r)
            seen.add(r["code"])
            if len(got) == n:
                break
        out[d] = got
    return out


def simulate(rows, cfg, dval=None, n=2) -> dict:
    """규칙 × 매도 방법별 요약과 날짜별 내역"""
    w = cfg["watch"]
    per_trade = float(w["cash"]) * float(w["buy_ratio"])
    ex = exits(cfg)
    keys = [k for k, _ in ex]
    summary, daily = [], []
    names = dict(__import__("stock100.evaluate", fromlist=["strategies"]).strategies(cfg))
    for rname, rule in rules(cfg):
        pk = picks(rows, rule, keys, dval, n)
        ex_rule = ex + ([("alley", names["alley"])] if rname.startswith("D") and "alley" in names else [])
        days = sorted(pk)
        cum = {k: 0.0 for k in keys}
        for d in days:
            day = {k: round(sum(_val(r, k) for r in pk[d]), 2) for k in keys}
            for k in keys:
                cum[k] = round(cum[k] + day[k], 2)
            daily.append({"date": d, "rule": rname, "picks": pk[d], "day": day, "cum": dict(cum)})
        half = len(days) // 2
        for k, kname in ex_rule:
            trades = [_val(r, k) for d in days for r in pk[d] if _val(r, k) is not None]
            day_sum = [sum(_val(r, k) or 0 for r in pk[d]) for d in days if pk[d]]
            first = [_val(r, k) for d in days[:half] for r in pk[d] if _val(r, k) is not None]
            second = [_val(r, k) for d in days[half:] for r in pk[d] if _val(r, k) is not None]
            summary.append({
                "rule": rname, "exit": kname, "trades": len(trades), "days": sum(1 for d in days if pk[d]),
                "all_days": len(days), "avg": round(st.mean(trades), 2) if trades else None,
                "win": round(sum(t > 0 for t in trades) / len(trades) * 100, 1) if trades else None,
                "sum": round(sum(trades), 2), "won": round(sum(trades) / 100 * per_trade),
                "worst": round(min(day_sum), 2) if day_sum else None, "best": round(max(day_sum), 2) if day_sum else None,
                "plus_days": round(sum(s > 0 for s in day_sum) / len(day_sum) * 100, 1) if day_sum else None,
                "first": round(st.mean(first), 2) if first else None,
                "second": round(st.mean(second), 2) if second else None})
    return {"summary": summary, "daily": daily, "exits": ex, "per_trade": per_trade}


def write_sheet(wb, cfg, con, rows, sheet_fn):
    """엑셀 '하루2회시뮬레이션' 시트 (누적 전체 날짜)"""
    dval, pct = {}, {}
    for r in con.execute("SELECT date, grp, time, code, d_value, pct FROM watch_signals2 WHERE kind='매수'"):
        dval[(r["date"], r["grp"], r["time"], r["code"])] = r["d_value"]
        pct[(r["date"], r["grp"], r["time"], r["code"])] = r["pct"]
    res = simulate(rows, cfg, dval)
    ex = res["exits"]
    ws = sheet_fn(wb, "하루2회시뮬레이션", ["규칙", "매도 방법", "매매 수", "매매한 날", "전체 날", "1회 평균(%)", "승률(%)",
                                     "합계(%)", f"손익(원, 1회 {res['per_trade']:,.0f}원)", "최악의 날(%)", "최고의 날(%)",
                                     "플러스 날(%)", "앞 절반 날 1회 평균(%)", "뒤 절반 날 1회 평균(%)"],
                  [30, 22, 8, 9, 8, 11, 8, 9, 20, 11, 11, 11, 18, 18])
    for s in res["summary"]:
        ws.append([s["rule"], s["exit"], s["trades"], s["days"], s["all_days"], s["avg"], s["win"], s["sum"], s["won"],
                   s["worst"], s["best"], s["plus_days"], s["first"], s["second"]])
    ws.append([])
    for line in ("하루 2번 매매 가정: 그날 규칙을 통과한 매수 신호 중 시간순으로 먼저 온 2종목 (같은 시각이면 5분 거래대금이 큰 쪽, "
                 "같은 종목은 하루 한 번). 지나간 결과를 보고 고르지 않으므로 실제로 따라 할 수 있는 방식.",
                 "규칙 A = ①② 추격형 신호 전체 / B = 신호 때 상위 100 상승비율이 시장강세 기준 이상 / C = B 에서 전일급등·신고가 "
                 "위치 제외 / D = ④ 길목 매수 후보 전부 (시장이 빠지는 중의 '보류' 포함) / D2 = 그중 시장약세(상승비율 40% 이하)가 아니고 "
                 "시장꺾임 뒤 상승비율이 그날 최저보다 10%p 이상 회복한 뒤(또는 꺾임이 없을 때)만 / D3 = D2 중 길목에 오기 전 5분 대금이 말랐다가 "
                 "매수 때 크게 터진 것(매도소진→재유입) / D4 = D2 중 매수 직전 1분봉이 길목 아래를 털고 거래량 터지며 돌아온 것"
                 "(털고회복). '길목 손절·목표' 매도 포함. / E = B 와 D2 신호를 합쳐 시간순으로 먼저 온 2개 (같은 시각이면 B 먼저). "
                 "그날 B 가 올지는 미리 알 수 없으므로 실제로 따라 할 수 있게 시간순으로 합침 — 아래 날짜별 줄에 [B]/[D2] 표시.",
                 "앞·뒤 절반 = 날짜를 반으로 나눠 따로 본 평균. 두 값이 비슷해야 우연이 아닌 규칙. 상한가 신호는 살 수 없어 뺌.",
                 "아래 = 날짜별로 산 종목과 그날 합계 (각 매도 방법), 누적 합계."):
        ws.append([line])
    ws.append([])
    ws.append(["날짜", "규칙", "1번째", "2번째"] + [f"{n} 그날(%)" for _, n in ex] + [f"{n} 누적(%)" for _, n in ex])
    for dd in res["daily"]:
        desc = []
        for r in dd["picks"]:
            p = pct.get((r["date"], r["grp"], r["time"], r["code"]))
            via = ("[D2] " if r["grp"] == "alley" else "[B] ") if dd["rule"].startswith("E") else ""
            desc.append(f"{via}{r['time']} {r['name']}" + (f" ({p:+.1f}%)" if p is not None else ""))
        desc += [""] * (2 - len(desc))
        ws.append([dd["date"], dd["rule"], desc[0], desc[1]] + [dd["day"][k] for k, _ in ex] + [dd["cum"][k] for k, _ in ex])
    return res
