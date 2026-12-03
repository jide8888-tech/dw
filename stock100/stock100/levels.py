"""신호 가격이 그 종목의 '의미 있는 가격대' 어디에 있었나 — 위 저항까지 여유 / 아래 지지까지 거리 / 손익비.

신호 전에 알 수 있던 정보만 쓴다: 신호 전날까지의 일봉 (+ 당일 신호 전 1분봉 고점은 '당일 고점까지' 칸에만).
가격대 = 일봉 기준 (신호 가격보다 위면 저항, 아래면 지지 — 돌파한 고점은 지지로 바뀌는 것과 같은 이치):
  20일·60일 고점, 최근 급등일(+15%↑)의 고가·종가·시가·몸통 50%, 전일 고가·저가·종가, 20일 이동평균,
  매물대(최근 60일 가격대별 거래대금이 몰린 곳), 상한가(전일 종가 +30%, 위에 일봉 저항이 없을 때만)
당일 시가·당일 신호 전 고점·저점은 쓰지 않는다: 신호는 5분 동안 오른 직후라 거의 늘 당일 고점 바로 아래여서
'저항앞'이 의미 없어졌다 (12-01: 44건 중 19건, 누적 ① 322건 중 196건). 당일 고점까지 거리는 따로 lv_dayhi 로.
신호 가격 ±0.5% 안의 가격대는 '지금 가격'으로 보고 위·아래 계산에서 뺀다.
위치 표시: 신고가(60일 고점 위, 위 여유 = 상한가까지라 '위 여유' 구분에서는 뺌) / 급등일고가돌파(최근 급등일 고가 위,
신고가는 아님) / 저항앞(위 저항까지 3% 이내) / 지지근처(아래 지지까지 3% 이내) / 중간
"""
from __future__ import annotations

import datetime as dt

from .util import iso, to_date

COLS = ("lv_up", "lv_res", "lv_dn", "lv_sup", "lv_rr", "lv_pos", "lv_dayhi")


def lv_cfg(cfg) -> dict:
    lv = cfg["watch"].get("levels", {}) or {}
    return {"lookback": int(lv.get("lookback_days", 60)), "near": float(lv.get("near_pct", 3.0)),
            "surge": float(lv.get("surge_pct", 15.0)), "surge_days": int(lv.get("surge_lookback_days", 20)),
            "bins": int(lv.get("profile_bins", 40)), "hvn": float(lv.get("profile_ratio", 1.5)),
            "big": float(lv.get("room_big_pct", 10.0)), "gap": float(lv.get("same_price_pct", 0.5)),
            "limit": float(lv.get("price_limit_pct", 30.0))}


def fetch_daily(con, src, cfg, quiet=False) -> int:
    """매수 신호 종목의 일봉을 받아 daily_bars 에 저장 (과거 신호 포함, 이미 있으면 건너뜀). 받은 종목 수"""
    if not hasattr(src, "ohlcv"):
        return 0
    x = lv_cfg(cfg)
    back = dt.timedelta(days=int(x["lookback"] * 1.6) + 30)
    n = 0
    for r in con.execute("SELECT code, MIN(date) d0, MAX(date) d1 FROM watch_outcomes GROUP BY code").fetchall():
        start, end = to_date(r["d0"]) - back, to_date(r["d1"])
        have = con.execute("SELECT start, end FROM daily_fetch WHERE code=?", (r["code"],)).fetchone()
        if have and have["start"] <= iso(start) and have["end"] >= iso(end):
            continue
        try:
            df = src.ohlcv(r["code"], start, end)
        except Exception as e:
            if not quiet:
                print(f"[warn] 일봉 실패 {r['code']}: {e.__class__.__name__}")
            continue
        con.executemany("INSERT OR REPLACE INTO daily_bars VALUES (?,?,?,?,?,?,?)",
                        [(r["code"], iso(d), float(b.open), float(b.high), float(b.low), float(b.close),
                          int(b.volume or 0)) for d, b in df.iterrows()])
        if len(df):
            con.execute("INSERT OR REPLACE INTO daily_fetch VALUES (?,?,?)", (r["code"], iso(start), iso(end)))
            n += 1
    con.commit()
    return n


def profile_levels(hist, bins=40, ratio=1.5) -> list[float]:
    """매물대: 최근 일봉의 거래대금(거래량 × 평균가)을 그날 고가~저가 사이에 고르게 나눠 쌓고,
    평균의 ratio 배 이상이면서 양옆보다 많은 칸의 가운데 가격"""
    lo, hi = min(b["low"] for b in hist), max(b["high"] for b in hist)
    if hi <= lo or bins < 3:
        return []
    w = (hi - lo) / bins
    acc = [0.0] * bins
    for b in hist:
        val = (b["volume"] or 0) * (b["high"] + b["low"] + b["close"]) / 3
        i0, i1 = int((b["low"] - lo) / w), int((b["high"] - lo) / w)
        i0, i1 = max(0, min(bins - 1, i0)), max(0, min(bins - 1, i1))
        for i in range(i0, i1 + 1):
            acc[i] += val / (i1 - i0 + 1)
    nz = [a for a in acc if a > 0]
    if not nz:
        return []
    mean = sum(nz) / len(nz)
    out = []
    for i, a in enumerate(acc):
        left, right = acc[i - 1] if i else 0, acc[i + 1] if i < bins - 1 else 0
        if a >= ratio * mean and a >= left and a >= right:
            out.append(lo + (i + 0.5) * w)
    return out


def compute(con, cfg, o) -> dict | None:
    """매수 신호 한 건(watch_outcomes 행)의 위 저항·아래 지지·손익비·위치"""
    x = lv_cfg(cfg)
    p, d, code = o["entry"], o["date"], o["code"]
    if not p:
        return None
    rows = con.execute("SELECT date, open, high, low, close, volume FROM daily_bars WHERE code=? AND date<=? "
                       "ORDER BY date DESC LIMIT ?", (code, d, x["lookback"] + 1)).fetchall()
    hist = [r for r in rows if r["date"] < d][: x["lookback"]][::-1]          # 오래된 날 → 전날
    if len(hist) < 5:
        return None
    prev = hist[-1]
    lv: list[tuple[str, float]] = []
    h20 = max(b["high"] for b in hist[-20:])
    h60 = max(b["high"] for b in hist)
    lv += [("20일 고점", h20), (f"{len(hist)}일 고점", h60)]
    surge_hi = None
    for i in range(len(hist) - 1, max(0, len(hist) - x["surge_days"]) - 1, -1):     # 가장 최근 급등일
        if i and hist[i - 1]["close"] and hist[i]["close"] / hist[i - 1]["close"] - 1 >= x["surge"] / 100:
            s = hist[i]
            surge_hi = s["high"]
            tag = s["date"][5:]
            lv += [(f"급등일({tag}) 고가", s["high"]), (f"급등일({tag}) 종가", s["close"]),
                   (f"급등일({tag}) 시가", s["open"]), (f"급등일({tag}) 몸통 50%", (s["open"] + s["close"]) / 2)]
            break
    lv += [("전일 고가", prev["high"]), ("전일 저가", prev["low"]), ("전일 종가", prev["close"]),
           ("20일 이동평균", sum(b["close"] for b in hist[-20:]) / len(hist[-20:]))]
    lv += [("매물대", v) for v in profile_levels(hist, x["bins"], x["hvn"])]
    m = con.execute("SELECT MAX(high) FROM minute_bars WHERE date=? AND code=? AND time<?",
                    (d, code, o["time"])).fetchone()
    dayhi = round((m[0] / p - 1) * 100, 2) if m and m[0] else None       # 당일 신호 전 고점까지 (참고용)
    ceiling = prev["close"] * (1 + x["limit"] / 100)
    g = x["gap"] / 100
    above = [(v, n) for n, v in lv if v > p * (1 + g)]
    if not above:
        above = [(ceiling, "상한가")]
    below = [(v, n) for n, v in lv if 0 < v < p * (1 - g)]

    def pick(cands, nearest):
        v = nearest(c[0] for c in cands)
        near = sorted((c for c in cands if abs(c[0] / v - 1) <= g), key=lambda c: abs(c[0] - v))
        names = list(dict.fromkeys(n for _, n in near))     # 거의 같은 가격대는 가까운 것부터 이름을 함께
        return v, f"{'·'.join(names[:3])} {v:,.0f}"

    res_v, res = pick(above, min)
    up = round((res_v / p - 1) * 100, 2)
    sup_v, sup, dn = (None, None, None)
    if below:
        sup_v, sup = pick(below, max)
        dn = round((1 - sup_v / p) * 100, 2)
    new_high = p > h60 * (1 + g)
    broke = surge_hi is not None and not new_high and p > surge_hi * (1 + g)
    pos = (["신고가"] if new_high else []) + (["급등일고가돌파"] if broke else []) + \
          (["저항앞"] if up <= x["near"] else []) + (["지지근처"] if dn is not None and dn <= x["near"] else [])
    return {"lv_up": up, "lv_res": res, "lv_dn": dn, "lv_sup": sup,
            "lv_rr": round(up / dn, 2) if dn else None, "lv_pos": ",".join(pos) or "중간", "lv_dayhi": dayhi}


def fill(con, cfg) -> int:
    """모든 매수 신호의 가격대 값을 (다시) 계산해 watch_outcomes 에 저장. 계산한 건수"""
    n = 0
    for o in con.execute("SELECT rowid AS rid, * FROM watch_outcomes").fetchall():
        v = compute(con, cfg, o)
        if v is None:
            continue
        con.execute(f"UPDATE watch_outcomes SET {', '.join(f'{c}=?' for c in COLS)} WHERE rowid=?",
                    (*[v[c] for c in COLS], o["rid"]))
        n += 1
    con.commit()
    return n
