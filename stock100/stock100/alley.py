"""④ 길목 감시 — "동네 깡패가 애들 자주 드나드는 골목에서 기다린다" (TJR2세: 아는 가격대, 자신 있는 구간에서만).

기존 ①② 신호는 5분 동안 튀어 오를 때 따라 들어가는 추격형이다. 길목 감시는 반대로
  단골 종목 = 최근 20거래일에 매수 신호가 3일 이상 났거나 ② 급등 이력이 있는 종목 (최대 20개)
  길목     = 그 종목이 자주 드나든 지지 가격대 (저가가 3번↑ 닿고 버틴 곳, 매물대, 급등일 시가·몸통 50%)
에서 기다린다.
  🟡 길목 도착   : 위에서 내려와 길목 ±1% 안으로 들어옴
  🟢 매수 후보   : 도착 뒤 길목 -1.5% 를 깨지 않고, 그 뒤 최저가보다 +0.5% 이상 올라오며 5분 거래대금이 다시 붙음
                  (09:10~14:30 만, 손절 = 길목 -2%, 진입가와 손절 사이 1.5% 이상, 목표 = 위쪽 일봉 저항)
  ⚪ 길목 이탈   : 길목 -1.5% 아래로 내려감 → 그날 그 길목은 끝
매수 후보는 ①② 와 똑같이 성과(30분·1시간·종가, 매도 방법별)를 기록하고, '하루2회시뮬레이션' 규칙 D 로 비교한다.
실제 주문은 하지 않는다.
"""
from __future__ import annotations

import datetime as dt
import math
import re

import pandas as pd

from . import levels
from .util import iso, to_date

GRP = "alley"


def acfg(cfg) -> dict:
    a = cfg["watch"]["groups"].get(GRP, {}) or {}
    return {"lookback": int(a.get("lookback_days", 20)), "min_days": int(a.get("min_signal_days", 3)),
            "history": bool(a.get("include_history", True)), "max": int(a.get("max_stocks", 20)),
            "zone": float(a.get("zone_pct", 1.0)) / 100, "brk": float(a.get("break_pct", 1.5)) / 100,
            "stop": float(a.get("stop_below_pct", 2.0)) / 100, "room": float(a.get("min_room_pct", 1.5)),
            "bounce": float(a.get("bounce_pct", 0.5)) / 100, "min_val": float(a.get("min_value_eok", 1.0)) * 1e8,
            "first": a.get("first_entry", "09:10"), "last": a.get("last_entry", "14:30"),
            "level_days": int(a.get("level_days", 60))}


def regulars(con, cfg, today, since, leaders: dict | None = None) -> list[dict]:
    """단골 종목: since~어제 매수 신호가 min_days 일 이상 + (선택) ② 급등 이력 종목. 신호 일수 많은 순으로 max 개"""
    from .watch import is_etf
    a = acfg(cfg)
    out: dict[str, dict] = {}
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
    return sorted(out.values(), key=lambda s: (-s["days"], s["name"]))[: a["max"]]


def _level_tag(lv) -> str:
    return f"길목 {lv['price']:,.0f}({lv['kind']})"


def _tag_price(tags) -> float | None:
    m = re.search(r"길목 ([\d,]+(?:\.\d+)?)", tags or "")
    return float(m.group(1).replace(",", "")) if m else None


class AlleyWatcher:
    grp = GRP

    def __init__(self, cfg, con, feed, stocks: list[dict], levels_by: dict, resist_by: dict, date, now=None):
        self.cfg, self.con, self.feed, self.w = cfg, con, feed, cfg["watch"]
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
                        stop = L * (1 - a["stop"])
                        room = (px - stop) / px * 100
                        if room >= a["room"]:
                            st["status"] = "매수"
                            kind = "매수"
                            st.update(stop=stop, target=self._target(code, px))
                if kind:
                    tag = _level_tag(lv)
                    qty = amount = 0
                    if kind == "매수":
                        qty = int(math.floor(float(w["cash"]) * w["buy_ratio"] / px))
                        amount = qty * px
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
    for s in stocks:
        hist = levels.history(con, s["code"], today, a["level_days"])
        lvs = levels.alley_levels(hist, cfg)
        if not lvs:
            continue
        lv_by[s["code"]] = lvs
        res_by[s["code"]] = sorted(v for _, v in levels.daily_levels(hist, x)[0])
        con.executemany("INSERT OR REPLACE INTO alley_levels VALUES (?,?,?,?,?,?,?)",
                        [(iso(today), s["code"], s["name"], lv["price"], lv["kind"], lv["touches"], s["why"])
                         for lv in lvs])
    con.commit()
    aw = AlleyWatcher(cfg, con, tf, stocks, lv_by, res_by, today)
    if not quiet:
        print(f"[감시] ④길목: 단골 {len(stocks)}종목 중 길목이 있는 {len(aw.codes)}종목 감시 (일봉 {n}종목 새로 받음)")
        for s in aw.stocks[:10]:
            print(f"   {s['name']}({s['code']}) {s['why']} · 길목 "
                  + ", ".join(f"{lv['price']:,.0f}({lv['kind']})" for lv in lv_by[s['code']][:3]))
    return aw


def print_tick(cfg, res):
    sig = res["signals"]
    print(f"[{res['time']}] ④길목 {res.get('n_watch', 0)}종목 · 🟡 도착 {sum(s['kind'] == '주목' for s in sig)} · "
          f"🟢 매수 후보 {sum(s['kind'] == '매수' for s in sig)} · ⚪ 이탈 {sum(s['kind'] == '이탈' for s in sig)}")
    w = cfg["watch"]
    for s in sig:
        lv = s["level"]
        if s["kind"] == "주목":
            print(f"   🟡 길목 도착 {s['name']}({s['code']}) {s['price']:,.0f}원 {s['pct']:+.2f}% → "
                  f"{lv['price']:,.0f}원 {lv['kind']} (받친 횟수 {lv['touches']})")
        elif s["kind"] == "이탈":
            print(f"   ⚪ 길목 이탈 {s['name']} {s['price']:,.0f}원 < {lv['price']:,.0f}원 -{acfg(cfg)['brk'] * 100:g}%")
        else:
            tgt = f"{s['target']:,.0f}원 ({(s['target'] / s['price'] - 1) * 100:+.1f}%)" if s.get("target") else "없음"
            print(f"   🟢 매수 후보 {s['name']}({s['code']}) {s['price']:,.0f}원 {s['pct']:+.2f}% · 길목 {lv['price']:,.0f}원"
                  f"({lv['kind']}) · 저점 {s['low']:,.0f} 에서 반등 · 5분 대금 {(s['d_value'] or 0) / 1e8:+.1f}억\n"
                  f"     → 손절 {s['stop']:,.0f}원 ({(s['stop'] / s['price'] - 1) * 100:+.1f}%) · 목표 {tgt} · "
                  f"보유금 {w['buy_ratio'] * 100:.0f}% {s['qty']:,}주 (모의)")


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
        k = {"주목": "도착", "매수": "매수 후보", "이탈": "이탈"}.get(r["kind"], r["kind"])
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
