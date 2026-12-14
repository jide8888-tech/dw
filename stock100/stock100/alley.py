"""④ 길목 감시 — "동네 깡패가 애들 자주 드나드는 골목에서 기다린다" (TJR2세: 아는 가격대, 자신 있는 구간에서만).

기존 ①② 신호는 5분 동안 튀어 오를 때 따라 들어가는 추격형이다. 길목 감시는 반대로
  단골 종목 = 최근 20거래일에 매수 신호가 3일 이상 났거나 ② 급등 이력이 있는 종목 (최대 20개)
  길목     = 그 종목이 자주 드나든 지지 가격대 (저가가 3번↑ 닿고 버틴 곳, 매물대, 급등일 시가·몸통 50%)
에서 기다린다.
  🟡 길목 도착   : 위에서 내려와 길목 ±1% 안으로 들어옴
  🟢 매수 후보   : 도착 뒤 길목 -1.5% 를 깨지 않고, 그 뒤 최저가보다 +0.5% 이상 올라오며 5분 거래대금이 다시 붙음
                  (09:10~14:30 만, 손절 = 길목 -2%, 진입가와 손절 사이 1.5% 이상, 목표 = 위쪽 일봉 저항)
  ⚪ 길목 이탈   : 길목 -1.5% 아래로 내려감 → 그날 그 길목은 끝
  🟠 매수 보류   : 반등 조건은 됐지만 시장이 꺾인 뒤(시장꺾임·지수꺾임) 아직 회복 전 — 상승비율이 그날 최저보다
                  10%p 이상 올라와야 매수 후보 (TJR: 시장 동반 하락은 시장이 돌아서야 반등. 12-07: 하락 중 매수 한진칼 -4.3%,
                  회복 뒤 에이엘로봇 +4.3%). 보류도 성과는 기록해 규칙 D(전부) 와 D2(시장 회복 뒤만) 를 비교한다.
                  시장약세(거래대금 상위 100 중 오르는 종목 40% 이하)일 때도 보류 — 40% 를 넘으면 다시 봄
                  (12-11 폭락일: 장 시작부터 약해 '꺾임'이 없어 통과한 길목 매수 7건 -3%손절+종가 평균 -2.28%).
  ⚡ 매도소진→재유입: 길목에 오기 전 5분 대금이 말랐다가 매수 때 크게 터짐
  🔁 털고회복   : 매수 직전 20분 안에 1분봉 저가가 길목 아래(-0.2%~-3%)를 찍고(손절·매수잔량 털기) 5분 안에 종가가
                  길목 위로 돌아왔고, 그때 1분 거래량이 그 전 30분 중간값의 2배↑ (호가창 '매수잔량 한방에 털리고 재상승'의
                  1분봉 흔적). 장중엔 매수·보류 때 그 종목 1분봉을 받아 바로 붙이고, 저녁 리포트 때 받아 둔 1분봉으로 다시 계산
직접 지정 골목: config watch.groups.alley.manual 에 종목코드: [가격, ...] 또는 [{price, stop, target}, ...] 를 적으면
그 종목은 항상 단골이 되고 그 가격이 '직접 지정' 길목이 된다 (손절·목표를 적으면 그 값을 쓴다).
매수 후보는 ①② 와 똑같이 성과(30분·1시간·종가, 매도 방법별)를 기록하고, '하루2회시뮬레이션' 규칙 D 로 비교한다.
실제 주문은 하지 않는다.
"""
from __future__ import annotations

import datetime as dt
import math
import re
import statistics

import pandas as pd

from . import levels
from .util import iso, split_tags, to_date

GRP = "alley"


def acfg(cfg) -> dict:
    a = cfg["watch"]["groups"].get(GRP, {}) or {}
    return {"lookback": int(a.get("lookback_days", 20)), "min_days": int(a.get("min_signal_days", 3)),
            "history": bool(a.get("include_history", True)), "max": int(a.get("max_stocks", 20)),
            "zone": float(a.get("zone_pct", 1.0)) / 100, "brk": float(a.get("break_pct", 1.5)) / 100,
            "stop": float(a.get("stop_below_pct", 2.0)) / 100, "room": float(a.get("min_room_pct", 1.5)),
            "bounce": float(a.get("bounce_pct", 0.5)) / 100, "min_val": float(a.get("min_value_eok", 1.0)) * 1e8,
            "first": a.get("first_entry", "09:10"), "last": a.get("last_entry", "14:30"),
            "level_days": int(a.get("level_days", 60)),
            "need_recover": bool(a.get("need_market_recover", True)), "recover": float(a.get("market_recover_pts", 10.0)),
            "hold_weak": bool(a.get("hold_on_weak_market", True)),
            "ex_win": int(a.get("exhaust_window", 6)), "ex_dry": float(a.get("exhaust_dry_ratio", 0.5)),
            "ex_spike": float(a.get("exhaust_spike_ratio", 2.5)), "ex_min": float(a.get("exhaust_min_spike_eok", 5.0)) * 1e8,
            "sh_win": int(a.get("shake_window_min", 20)), "sh_min": float(a.get("shake_min_pct", 0.2)),
            "sh_max": float(a.get("shake_max_pct", 3.0)), "sh_rec": int(a.get("shake_recover_min", 5)),
            "sh_vol": float(a.get("shake_volume_ratio", 2.0)), "sh_live": bool(a.get("shake_live", True))}


def _eok(v) -> str:
    return f"{v / 1e8:.1f}억" if v < 10e8 else f"{v / 1e8:.0f}억"


def exhaustion_tag(series, cfg) -> str | None:
    """매도소진→재유입: 길목에 닿기 전 5분 거래대금이 말랐다가(소진) 지금 크게 터짐(재유입) — TJR '매도 소진 후 전환'.
    series = 그날 그 종목의 [(시각, 5분 거래대금 원)] 시각 순, 마지막이 지금.
      소진  : 직전 30분(6회) 중 가장 작은 5분 대금 ≤ 그날 그 전까지 평균 × 0.5
      재유입: 지금 5분 대금 ≥ 그 가장 작은 값 × 2.5 이고 5억 이상
    지니언스 12-07 09:35 (47억→138억), 12-09 13:50 (17억→107억) 같은 모양"""
    a = acfg(cfg)
    vals = [(t, v) for t, v in series if v is not None]
    if len(vals) < 4 or not series or vals[-1][0] != series[-1][0]:
        return None
    now = vals[-1][1]
    prior = vals[:-1]
    window = prior[-a["ex_win"]:]
    base = [v for _, v in prior if v > 0]
    if not base or not window:
        return None
    avg = sum(base) / len(base)
    dry = min(v for _, v in window)
    if dry <= a["ex_dry"] * avg and now >= a["ex_spike"] * max(dry, 1e6) and now >= a["ex_min"]:
        return f"매도소진→재유입({_eok(max(dry, 0))}→{_eok(now)})"
    return None


def value_series(con, date, code, upto, include=True) -> list:
    """그날 ④ 길목 5분 시세에 저장된 그 종목의 [(시각, 5분 거래대금)] (upto 까지)"""
    op = "<=" if include else "<"
    return [(r[0], r[1]) for r in con.execute(f"SELECT time, d_value FROM watch_ticks2 WHERE date=? AND grp=? AND code=? "
                                              f"AND time{op}? ORDER BY time", (iso(date), GRP, code, upto))]


def _plus(hm: str, minutes: int) -> str:
    return (dt.datetime.strptime(hm, "%H:%M") + dt.timedelta(minutes=minutes)).strftime("%H:%M")


def shakeout_tag(bars, level, hm, cfg) -> str | None:
    """털고회복: 호가창의 '매수잔량이 한방에 털리고 재상승' 을 1분봉으로 본 흔적 (TJR 유동성 털기 → 회복).
    bars = 그날 그 종목 1분봉 [(시각 'HH:MM', 저가, 종가, 거래량)] 시각 순. 신호 시각(hm) 이후 봉은 보지 않는다.
      털기 : 신호 전 20분 안 1분봉 중 가장 낮은 저가가 길목보다 0.2%~3% 아래 (그 아래 손절·매수잔량이 체결됨)
      회복 : 그 봉부터 5분 안에 종가가 길목 이상으로 돌아오고, 신호 직전 봉 종가도 길목 이상
      거래 : 털기~회복 사이 1분 거래량 최대가 털기 전 30분 1분 거래량 중간값의 2배 이상 (억지로 판 물량을 누가 받아 감)
    예) 털고회복(09:42 -0.8%·거래량 3.1배)"""
    a = acfg(cfg)
    if not level or not hm:
        return None
    bars = [b for b in bars if b[0] < hm and None not in b[:4]]
    since = _plus(hm, -a["sh_win"])
    win = [i for i, b in enumerate(bars) if b[0] >= since]
    if not win:
        return None
    i = min(win, key=lambda k: (bars[k][1], k))            # 털린 봉 = 창 안 가장 낮은 저가 (같으면 먼저 것)
    t, lo = bars[i][0], float(bars[i][1])
    depth = (lo / level - 1) * 100
    if not -a["sh_max"] <= depth <= -a["sh_min"]:
        return None
    lim = _plus(t, a["sh_rec"])
    rec = None
    for k in range(i, len(bars)):
        if bars[k][0] > lim:
            break
        if bars[k][2] >= level:
            rec = k
            break
    if rec is None or bars[-1][2] < level:
        return None
    base = [float(b[3]) for b in bars[max(0, i - 30):i] if b[3] and b[3] > 0]
    if len(base) < 3:
        return None
    med = statistics.median(base)
    burst = max(float(b[3] or 0) for b in bars[i:rec + 1])
    if med <= 0 or burst < a["sh_vol"] * med:
        return None
    return f"털고회복({t} {depth:+.1f}%·거래량 {burst / med:.1f}배)"


def minute_rows(con, date, code, upto) -> list:
    """저녁에 받아 둔 그 종목 1분봉 [(시각, 저가, 종가, 거래량)] (upto 전까지)"""
    return [tuple(r) for r in con.execute("SELECT time, low, close, volume FROM minute_bars WHERE date=? AND code=? "
                                          "AND time<? ORDER BY time", (iso(date), code, upto))]


def manual_levels(cfg) -> dict[str, list[dict]]:
    """config 의 직접 지정 골목 {종목코드: [{price, kind='직접 지정', touches, stop, target}]}.
    값은 [45300, 50500] 처럼 가격만 써도 되고 [{price: 45300, stop: 44000, target: 50200}] 처럼 써도 된다"""
    raw = (cfg["watch"]["groups"].get(GRP, {}) or {}).get("manual") or {}
    out: dict[str, list[dict]] = {}
    for code, items in raw.items():
        lst = []
        for it in (items if isinstance(items, list) else [items]):
            d = it if isinstance(it, dict) else {"price": it}
            try:
                price = float(d.get("price"))
            except (TypeError, ValueError):
                continue
            num = lambda v: float(v) if v not in (None, "") else None
            lst.append({"price": int(round(price)), "kind": "직접 지정", "touches": None,
                        "stop": num(d.get("stop")), "target": num(d.get("target"))})
        if lst:
            out[str(code).strip().zfill(6)] = sorted(lst, key=lambda v: -v["price"])
    return out


def weak_pct(cfg) -> float:
    return float(cfg["watch"].get("tags", {}).get("market_weak_pct", 40.0))


def gate_from_state(cfg, st) -> tuple[bool, str]:
    """길목 매수 시장 조건 (통과 여부, 표시).
      시장약세(상승비율 ≤ 40%) 면 보류 → '시장하락중(약세 31%)'
      시장꺾임·지수꺾임이 없으면 통과. 있으면 상승비율이 그날 최저보다 recover %p 이상 회복해야 통과"""
    from .watch import turn_tags
    a = acfg(cfg)
    br, low = st.get("br"), st.get("br_low")
    if a["hold_weak"] and br is not None and br <= weak_pct(cfg):
        return False, f"시장하락중(약세 {br:.0f}%)"
    if not a["need_recover"] or not turn_tags(cfg["watch"].get("tags", {}), st):
        return True, ""
    if br is None or low is None:
        return True, ""
    if br >= low + a["recover"]:
        return True, f"시장회복({low:.0f}→{br:.0f})"
    return False, f"시장하락중({br:.0f}·최저 {low:.0f})"


def regulars(con, cfg, today, since, leaders: dict | None = None) -> list[dict]:
    """단골 종목: since~어제 매수 신호가 min_days 일 이상 + (선택) ② 급등 이력 종목. 신호 일수 많은 순으로 max 개"""
    from .watch import is_etf
    a = acfg(cfg)
    out: dict[str, dict] = {}
    manual = {}
    for code in manual_levels(cfg):            # 직접 지정 종목은 항상 단골 (개수 제한에 안 걸림)
        nm = con.execute("SELECT name FROM watch_signals2 WHERE code=? UNION ALL SELECT name FROM value_rank_daily "
                         "WHERE code=? UNION ALL SELECT name FROM theme_members WHERE code=? LIMIT 1",
                         (code, code, code)).fetchone()
        n = con.execute("SELECT COUNT(DISTINCT date) FROM watch_signals2 WHERE kind='매수' AND code=? AND date>=? "
                        "AND date<?", (code, iso(since), iso(today))).fetchone()[0]
        manual[code] = {"code": code, "name": nm[0] if nm else code, "days": n, "manual": True,
                        "why": "직접 지정" + (f" · 신호 {n}일" if n else "")}
    for r in con.execute("SELECT code, MAX(name) name, COUNT(DISTINCT date) n FROM watch_signals2 WHERE kind='매수' "
                         "AND grp IN ('live','history') AND date>=? AND date<? GROUP BY code",
                         (iso(since), iso(today))).fetchall():
        if r["n"] >= a["min_days"] and not is_etf(r["name"]):
            out[r["code"]] = {"code": r["code"], "name": r["name"], "days": r["n"], "why": f"최근 매수 신호 {r['n']}일"}
    if a["history"]:
        for code, name in (leaders or {}).items():
            if code in out or is_etf(name):
                continue
            n = con.execute("SELECT COUNT(DISTINCT date) FROM watch_signals2 WHERE kind='매수' AND code=? AND date>=? "
                            "AND date<?", (code, iso(since), iso(today))).fetchone()[0]
            out[code] = {"code": code, "name": name, "days": n, "why": "② 최근 급등 이력" + (f" · 신호 {n}일" if n else "")}
    rest = sorted((v for c, v in out.items() if c not in manual), key=lambda s: (-s["days"], s["name"]))
    return list(manual.values()) + rest[: a["max"]]


def _level_tag(lv) -> str:
    return f"길목 {lv['price']:,.0f}({lv['kind']})"


def _tag_price(tags) -> float | None:
    m = re.search(r"길목 ([\d,]+(?:\.\d+)?)", tags or "")
    return float(m.group(1).replace(",", "")) if m else None


class AlleyWatcher:
    grp = GRP

    def __init__(self, cfg, con, feed, stocks: list[dict], levels_by: dict, resist_by: dict, date, now=None, src=None):
        self.cfg, self.con, self.feed, self.w = cfg, con, feed, cfg["watch"]
        self.src = src
        self._bars: dict[tuple[str, str], list] = {}
        self.a = acfg(cfg)
        self.date = iso(date)
        self.stocks = [s for s in stocks if levels_by.get(s["code"])]
        self.codes = [s["code"] for s in self.stocks]
        self.names = {s["code"]: s["name"] for s in self.stocks}
        self.levels = levels_by
        self.resist = resist_by
        self.uni = pd.DataFrame({"code": self.codes, "name": [self.names[c] for c in self.codes],
                                 "rank": [None] * len(self.codes),
                                 "reason": [f"{s['why']} · 길목 " + ", ".join(f"{lv['price']:,.0f}({lv['kind']})"
                                                                            for lv in levels_by[s['code']][:3])
                                            for s in self.stocks]})
        # 같은 날 다시 켰을 때: 길목별 상태(도착·이탈·매수)와 마지막 가격·대금을 이어받는다
        self.state: dict[tuple[str, float], dict] = {}
        self.bought: set[str] = set()
        for r in con.execute("SELECT time, code, kind, price, tags FROM watch_signals2 WHERE date=? AND grp=? ORDER BY time",
                             (self.date, GRP)).fetchall():
            lvp = _tag_price(r["tags"])
            if lvp is None:
                continue
            st = self.state.setdefault((r["code"], lvp), {})
            if r["kind"] == "주목":
                st.update(status="도착", low=r["price"], at=r["time"])
            elif r["kind"] == "이탈":
                st["status"] = "이탈"
            elif r["kind"] == "매수":
                st["status"] = "매수"
                self.bought.add(r["code"])
            elif r["kind"] == "보류":
                st["held"] = True
        for (code, _), st in self.state.items():      # 도착 뒤 최저가는 저장된 5분 시세로 다시 계산
            if st.get("status") == "도착":
                lo = con.execute("SELECT MIN(price) FROM watch_ticks2 WHERE date=? AND grp=? AND code=? AND time>=?",
                                 (self.date, GRP, code, st["at"])).fetchone()[0]
                if lo:
                    st["low"] = min(st["low"], lo)
        last = con.execute("SELECT MAX(time) FROM watch_ticks2 WHERE date=? AND grp=?", (self.date, GRP)).fetchone()[0]
        self.prev: dict[str, dict] = {}
        if last:
            for r in con.execute("SELECT code, price, value, d_value FROM watch_ticks2 WHERE date=? AND grp=? AND time=?",
                                 (self.date, GRP, last)):
                self.prev[r["code"]] = {"price": r["price"], "value": r["value"], "d_value": r["d_value"]}

    def bought_codes(self):
        return list(self.bought)

    def _market(self, hm) -> dict:
        from .watch import market_series, market_state
        return market_state(market_series(self.con, self.date, (self.w.get("start", "09:00"),)), hm)

    def _live_bars(self, code, hm) -> list:
        """매수·보류 순간 그 종목의 오늘 1분봉 (키움 ka10080, 한 회차에 종목당 한 번). 못 받으면 []"""
        key = (code, hm)
        if key not in self._bars:
            k = getattr(self.src, "kiwoom", None) or (self.src if hasattr(self.src, "minute_bars") else None)
            rows = []
            if self.a["sh_live"] and k is not None and hasattr(k, "minute_bars"):
                try:
                    df = k.minute_bars(code, self.date)
                    rows = [(r.time, r.low, r.close, r.volume) for r in df.sort_values("time").itertuples()]
                except Exception:
                    rows = []
            self._bars[key] = rows
        return self._bars[key]

    def _target(self, code, px):
        above = [v for v in self.resist.get(code, []) if v > px * 1.005]
        return min(above) if above else None

    def tick(self, now: dt.datetime, final=False) -> dict:
        from .watch import _f, update_outcomes
        a, w = self.a, self.w
        hm = now.strftime("%H:%M")
        q = self.feed.quotes(self.codes)
        rows, signals = [], []
        if q.empty:
            return {"grp": GRP, "time": hm, "rows": pd.DataFrame(), "signals": [], "alley": True, "n_watch": len(self.codes)}
        q = q.drop_duplicates("code").set_index("code")
        can_buy = a["first"] <= hm < a["last"]
        for code in self.codes:
            if code not in q.index:
                continue
            r = q.loc[code]
            px, val = _f(r["price"]), _f(r["value"]) or 0.0
            if not px:
                continue
            pv = self.prev.get(code)
            d_val = (val - pv["value"]) if pv and pv.get("value") else None
            prev_px = pv["price"] if pv else None
            for lv in self.levels[code]:
                L = lv["price"]
                st = self.state.setdefault((code, L), {})
                status = st.get("status")
                zone_hi, brk = L * (1 + a["zone"]), L * (1 - a["brk"])
                kind = None
                if status is None:
                    if prev_px is not None and prev_px > zone_hi and brk <= px <= zone_hi:
                        st.update(status="도착", low=px, at=hm)
                        kind = "주목"
                elif status == "도착":
                    st["low"] = min(st.get("low") or px, px)
                    if px < brk or st["low"] < brk:
                        st["status"] = "이탈"
                        kind = "이탈"
                    elif (can_buy and code not in self.bought and px >= st["low"] * (1 + a["bounce"])
                          and d_val is not None and d_val >= a["min_val"]
                          and (pv.get("d_value") is None or d_val >= (pv.get("d_value") or 0))):
                        stop = lv.get("stop") or L * (1 - a["stop"])          # 직접 지정 손절·목표가 있으면 그 값
                        room = (px - stop) / px * 100
                        if room >= a["room"]:
                            ok, gtag = gate_from_state(self.cfg, self._market(hm))
                            if ok:
                                st["status"] = "매수"
                                kind = "매수"
                            elif not st.get("held"):              # 시장 하락 중: 한 번만 '보류'로 남기고 회복을 기다림
                                st["held"] = True
                                kind = "보류"
                            st.update(stop=stop, target=lv.get("target") or self._target(code, px), gate=gtag)
                if kind:
                    tag = _level_tag(lv) + (f",{st['gate']}" if kind in ("매수", "보류") and st.get("gate") else "")
                    if kind in ("매수", "보류"):              # 길목에 오기 전 대금이 말랐다가 지금 터졌나
                        ex = exhaustion_tag(value_series(self.con, self.date, code, hm, include=False) + [(hm, d_val)],
                                            self.cfg)
                        if ex:
                            tag += f",{ex}"
                        sh = shakeout_tag(self._live_bars(code, hm), L, hm, self.cfg)   # 길목 아래 털고 돌아왔나
                        if sh:
                            tag += f",{sh}"
                    qty = amount = 0
                    if kind in ("매수", "보류"):              # 보류도 성과는 기록 (규칙 D 와 D2 비교)
                        qty = int(math.floor(float(w["cash"]) * w["buy_ratio"] / px))
                        amount = qty * px
                        if kind == "매수":
                            self.bought.add(code)
                        self.con.execute("INSERT OR REPLACE INTO watch_outcomes (date, grp, time, code, name, entry, qty, r30, r60, "
                                         "rclose, rmax, tags, alley_level, alley_stop, alley_target) "
                                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                         (self.date, GRP, hm, code, self.names[code], px, qty, None, None, None, 0.0, tag,
                                          L, round(st["stop"], 2), st.get("target")))
                    sig = {"grp": GRP, "time": hm, "code": code, "name": self.names[code], "kind": kind, "price": px,
                           "pct": _f(r["pct"]), "level": lv, "low": st.get("low"), "stop": st.get("stop"),
                           "target": st.get("target"), "d_value": d_val, "qty": qty, "amount": amount, "tags": tag}
                    signals.append(sig)
                    self.con.execute("INSERT OR REPLACE INTO watch_signals2 (date, time, grp, code, name, kind, price, pct, "
                                     "d_value, qty, amount, tags) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                     (self.date, hm, GRP, code, self.names[code], kind, px, _f(r["pct"]), d_val, qty,
                                      amount, tag))
            self.prev[code] = {"price": px, "value": val, "d_value": d_val}
            rows.append({"code": code, "name": self.names[code], "price": px, "pct": _f(r["pct"]), "value": val,
                         "d_value": d_val})
            self.con.execute("INSERT OR REPLACE INTO watch_ticks2 (date, time, grp, code, name, price, pct, value, d_value, "
                             "red, buy, wl_rank) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                             (self.date, hm, GRP, code, self.names[code], px, _f(r["pct"]), val, d_val,
                              int(any(s["code"] == code and s["kind"] == "주목" for s in signals)),
                              int(any(s["code"] == code and s["kind"] == "매수" for s in signals)), len(rows)))
        update_outcomes(self.con, self.date, GRP, now, q["price"], final)
        self.con.commit()
        return {"grp": GRP, "time": hm, "rows": pd.DataFrame(rows), "signals": signals, "alley": True,
                "n_watch": len(self.codes)}


def build(cfg, con, src, tf, today, since, leaders: dict | None = None, quiet=False) -> AlleyWatcher | None:
    """단골 종목을 고르고, 일봉으로 길목을 계산해 감시를 준비한다 (길목이 없는 종목은 뺌)"""
    stocks = regulars(con, cfg, today, since, leaders)
    if not stocks:
        if not quiet:
            print("[감시] ④길목: 단골 종목이 아직 없습니다 (최근 매수 신호 3일 이상 종목이 쌓이면 시작).")
        return None
    a = acfg(cfg)
    x = levels.lv_cfg(cfg)
    n = levels.fetch_codes(con, src, cfg, [s["code"] for s in stocks], to_date(today) - dt.timedelta(days=1), quiet=quiet)
    lv_by, res_by = {}, {}
    con.execute("DELETE FROM alley_levels WHERE date=?", (iso(today),))
    man = manual_levels(cfg)
    band = float((cfg["watch"]["groups"].get(GRP, {}) or {}).get("band_pct", 1.0)) / 100
    for s in stocks:
        hist = levels.history(con, s["code"], today, a["level_days"])
        lvs = levels.alley_levels(hist, cfg) if len(hist) else []
        if s["code"] in man:               # 직접 지정 골목이 먼저, 그 근처(±2%) 자동 길목은 뺌
            mine = [dict(v, touches=levels.touches(hist, v["price"], band) if hist else None) for v in man[s["code"]]]
            lvs = sorted(mine + [v for v in lvs if all(abs(v["price"] / m["price"] - 1) > 2 * band for m in mine)],
                         key=lambda v: -v["price"])
        if not lvs:
            continue
        lv_by[s["code"]] = lvs
        res_by[s["code"]] = sorted(v for _, v in levels.daily_levels(hist, x)[0]) if len(hist) >= 5 else []
        con.executemany("INSERT OR REPLACE INTO alley_levels VALUES (?,?,?,?,?,?,?)",
                        [(iso(today), s["code"], s["name"], lv["price"], lv["kind"], lv["touches"], s["why"])
                         for lv in lvs])
    con.commit()
    aw = AlleyWatcher(cfg, con, tf, stocks, lv_by, res_by, today, src=src)
    if not quiet:
        print(f"[감시] ④길목: 단골 {len(stocks)}종목 중 길목이 있는 {len(aw.codes)}종목 감시 (일봉 {n}종목 새로 받음)")
        for s in aw.stocks[:10]:
            print(f"   {s['name']}({s['code']}) {s['why']} · 길목 "
                  + ", ".join(f"{lv['price']:,.0f}({lv['kind']})" for lv in lv_by[s['code']][:3]))
    return aw


def print_tick(cfg, res):
    sig = res["signals"]
    print(f"[{res['time']}] ④길목 {res.get('n_watch', 0)}종목 · 🟡 도착 {sum(s['kind'] == '주목' for s in sig)} · "
          f"🟢 매수 후보 {sum(s['kind'] == '매수' for s in sig)} · 🟠 보류 {sum(s['kind'] == '보류' for s in sig)} · "
          f"⚪ 이탈 {sum(s['kind'] == '이탈' for s in sig)}")
    w = cfg["watch"]
    for s in sig:
        lv = s["level"]
        if s["kind"] == "주목":
            print(f"   🟡 길목 도착 {s['name']}({s['code']}) {s['price']:,.0f}원 {s['pct']:+.2f}% → "
                  f"{lv['price']:,.0f}원 {lv['kind']} (받친 횟수 {lv['touches']})")
        elif s["kind"] == "이탈":
            print(f"   ⚪ 길목 이탈 {s['name']} {s['price']:,.0f}원 < {lv['price']:,.0f}원 -{acfg(cfg)['brk'] * 100:g}%")
        elif s["kind"] == "보류":
            why = next((t for t in split_tags(s["tags"]) if t.startswith("시장하락중")), "시장 하락 중")
            again = (f"상승비율이 {weak_pct(cfg):g}% 를 넘으면" if "(약세" in why
                     else f"상승비율이 최저보다 {acfg(cfg)['recover']:g}%p 오르면")
            print(f"   🟠 매수 보류 {s['name']}({s['code']}) {s['price']:,.0f}원 · 길목 {lv['price']:,.0f}원 반등이지만 "
                  f"{why} → {again} 다시 봄")
        else:
            tgt = f"{s['target']:,.0f}원 ({(s['target'] / s['price'] - 1) * 100:+.1f}%)" if s.get("target") else "없음"
            print(f"   🟢 매수 후보 {s['name']}({s['code']}) {s['price']:,.0f}원 {s['pct']:+.2f}% · 길목 {lv['price']:,.0f}원"
                  f"({lv['kind']}) · 저점 {s['low']:,.0f} 에서 반등 · 5분 대금 {(s['d_value'] or 0) / 1e8:+.1f}억"
                  + "".join(f"  ⚡ {t}" for t in split_tags(s["tags"]) if t.startswith("매도소진"))
                  + "".join(f"  🔁 {t}" for t in split_tags(s["tags"]) if t.startswith("털고회복")) + "\n"
                  f"     → 손절 {s['stop']:,.0f}원 ({(s['stop'] / s['price'] - 1) * 100:+.1f}%) · 목표 {tgt} · "
                  f"보유금 {w['buy_ratio'] * 100:.0f}% {s['qty']:,}주 (모의)")


def _level_kind(tags) -> str | None:
    m = re.search(r"길목 [\d,.]+\(([^)]*)\)", tags or "")
    return m.group(1) if m else None


def write_history_sheet(wb, cfg, ev_all: list[dict], sheet_fn):
    """엑셀 '길목매수기록' 시트: 지금까지 ④ 길목 매수 후보·보류 전부 (최근 날짜부터) — 어느 날 어느 종목이 🔁 털고회복·
    ⚡ 매도소진이었고 결과가 어땠는지 한눈에. ev_all = evaluate.evaluate(con, cfg) (전체 기간)"""
    from openpyxl.styles import PatternFill
    from .evaluate import exit_cfg
    rows = sorted((r for r in ev_all if r.get("grp") == GRP), key=lambda r: (r["date"], r["time"]), reverse=True)
    if not rows:
        return
    hold_sl = exit_cfg(cfg)["hold_sl"]
    ws = sheet_fn(wb, "길목매수기록",
                  ["날짜", "시각", "종목명", "코드", "구분", "매수가", "길목", "길목 종류", "길목 위(%)", "손절", "목표",
                   "시장 상승비율(%)", "털고회복", "매도소진→재유입", "최고 상승(%)", "최고 시각", "최대 하락(%)", "먼저 온 것",
                   f"-{hold_sl:g}% 손절 + 종가 보유(%)", "길목 손절·목표(%)", "종가 보유(%)", "태그"],
                  [11, 7, 16, 9, 18, 10, 10, 18, 10, 10, 10, 12, 26, 24, 11, 9, 11, 10, 14, 13, 11, 60])
    SHAKE = PatternFill("solid", fgColor="C6EFCE")
    first = lambda tags, key: next((t for t in split_tags(tags) if t.startswith(key)), None)
    res = lambda r, k: (r["strat"].get(k) or (None,))[0]
    for r in rows:
        tags = r.get("tags") or ""
        gate = first(tags, "시장하락중")
        kind = ("매수 보류(시장약세)" if gate and "(약세" in gate else "매수 보류(꺾임 뒤)" if gate else "매수 후보")
        lv = r.get("alley_level") or _tag_price(tags)
        ws.append([r["date"], r["time"], r["name"], r["code"], kind, r["entry"], lv, _level_kind(tags),
                   round((r["entry"] / lv - 1) * 100, 2) if lv and r["entry"] else None,
                   r.get("alley_stop"), r.get("alley_target"), r.get("breadth"),
                   first(tags, "털고회복"), first(tags, "매도소진"), r.get("up"), r.get("up_time"), r.get("down"),
                   r.get("first"), res(r, "stopclose"), res(r, "alley"), res(r, "close"), tags])
        if first(tags, "털고회복"):
            for c in ws[ws.max_row]:
                c.fill = SHAKE
    ws.append([])
    ws.append([f"④ 길목 매수 후보와 보류 전부 (최근 날짜부터 {len(rows)}건). 초록 줄 = 🔁 털고회복 (매수 직전 1분봉이 길목 아래를 "
               f"털고 거래량 터지며 돌아옴). 길목 위(%) = 매수가가 길목보다 얼마나 위였나. 보류도 그때 샀다면의 결과를 기록. "
               f"모아 보기는 '태그별성과'의 [길목] 구분."])


def write_sheet(wb, cfg, con, date, sheet_fn):
    """엑셀 '길목' 시트: 단골 종목·길목 가격·지금 위치·오늘 상태"""
    d = iso(date)
    lv = con.execute("SELECT code, name, price, kind, touches, why FROM alley_levels WHERE date=? ORDER BY code, price DESC",
                     (d,)).fetchall()
    if not lv:
        return
    last = con.execute("SELECT MAX(time) FROM watch_ticks2 WHERE date=? AND grp=?", (d, GRP)).fetchone()[0]
    px = {r["code"]: r["price"] for r in con.execute("SELECT code, price FROM watch_ticks2 WHERE date=? AND grp=? AND time=?",
                                                     (d, GRP, last))} if last else {}
    ev: dict[tuple[str, float], list[str]] = {}
    for r in con.execute("SELECT time, code, kind, tags FROM watch_signals2 WHERE date=? AND grp=? ORDER BY time", (d, GRP)):
        k = {"주목": "도착", "매수": "매수 후보", "이탈": "이탈", "보류": "매수 보류(시장 하락 중)"}.get(r["kind"], r["kind"])
        ev.setdefault((r["code"], _tag_price(r["tags"])), []).append(f"{r['time']} {k}")
    ws = sheet_fn(wb, "길목", ["종목명", "코드", "단골 이유", "길목 가격", "길목 종류", "받친 횟수", f"지금가({last or '-'})",
                             "길목까지(%)", "오늘 상태"], [16, 9, 22, 11, 22, 9, 13, 11, 34])
    for r in lv:
        cur = px.get(r["code"])
        ws.append([r["name"], r["code"], r["why"], r["price"], r["kind"], r["touches"], cur,
                   round((r["price"] / cur - 1) * 100, 2) if cur else None,
                   " → ".join(ev.get((r["code"], round(r["price"], 2)), ev.get((r["code"], r["price"]), [])))])
    ws.append([])
    a = acfg(cfg)
    ws.append([f"길목 = 최근 {a['level_days']}거래일 일봉에서 저가가 여러 번 닿고 버틴 가격·매물대·급등일 시가와 몸통 50%. "
               f"도착 = 위에서 내려와 길목 ±{a['zone'] * 100:g}% 안 / 매수 후보 = 길목 -{a['brk'] * 100:g}% 를 지키고 "
               f"최저가에서 +{a['bounce'] * 100:g}% 올라오며 5분 거래대금이 다시 붙음 ({a['first']}~{a['last']}, "
               f"손절 = 길목 -{a['stop'] * 100:g}%, 목표 = 위쪽 일봉 저항) / 이탈 = 길목 -{a['brk'] * 100:g}% 아래."])
