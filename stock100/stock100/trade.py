"""규칙 E 자동매매 — 5분 감시(watch)의 매수 신호 중 규칙 E(B 먼저 + D2)의 그날 1·2번째만 산다.

산 다음: 실제 체결가 -3% 에 손절(시장가) / 15:20 이후 남은 종목은 시장가 매도 → 종가 동시호가에서 체결.
다음 날로 넘기지 않는다. 시뮬레이션 '하루2회시뮬레이션'의 E · '-3% 손절 + 종가 보유' 와 같은 방식.

  trade.enabled: false (기본) → 주문 없음. 콘솔에 ★E 1/2 표시만 (직접 매매할 때 참고)
  trade.mode: dry  = 연습. 주문을 보내지 않고 그때 시세로 체결된 셈 치고 기록
              mock = 키움 모의투자 서버로 실제 주문 (모의투자용 앱 키: keys.kiwoom_mock_appkey / kiwoom_mock_secretkey)
              real = 실계좌 주문 (keys.kiwoom_appkey — 지금 시세 조회에 쓰는 실전 키)

안전장치: 하루 최대 max_trades(2)건 · 건당 amount(50만원) · 같은 종목 하루 1번 · 계좌에 이미 있는 종목은 안 삼 ·
누적 실현 손실이 max_loss_total(10만원) 이상이면 매수 중단 · 매수 주문 오류가 나면 그날 매수 중단 ·
팔기 전 잔고(매매가능수량) 확인 → 영웅문 자동감시주문이 먼저 팔았거나 매도 주문이 걸려 있으면 두 번 팔지 않음 ·
주문 전에 DB 에 먼저 기록 → 프로그램을 다시 켜도 그날 산 종목을 이어서 지켜봄.

키움 REST: kt10000 매수 / kt10001 매도 (/api/dostk/ordr, trde_tp 3 = 시장가),
kt00018 계좌평가잔고내역 / ka10076 체결 (/api/dostk/acnt).
"""
from __future__ import annotations

import datetime as dt

from .util import iso

MODES = {"dry": "연습", "mock": "모의투자", "real": "실계좌"}
OPEN = ("매수주문", "보유", "매도주문")


def tcfg(cfg) -> dict:
    t = cfg.get("trade") or {}
    mode = str(t.get("mode", "dry")).strip().lower()       # 잘못 적은 값은 make_broker 에서 막음 (감시는 계속)
    return {"enabled": bool(t.get("enabled", False)), "mode": mode,
            "amount": float(t.get("amount", 500_000)), "max_trades": int(t.get("max_trades", 2)),
            "stop_pct": float(t.get("stop_pct", 3.0)), "check_sec": max(3.0, float(t.get("check_sec", 10))),
            "buy_until": str(t.get("buy_until", "15:00")), "sell_time": str(t.get("sell_time", "15:20")),
            "close_time": str(t.get("close_time", "15:30")),
            "max_loss_total": float(t.get("max_loss_total", 100_000)),
            "exchange": str(t.get("exchange", "KRX")),
            "fill_wait_min": float(t.get("fill_wait_min", 5)), "resend_min": float(t.get("resend_min", 3)),
            "cost_pct": float(t.get("cost_pct", 0.25))}


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if v != v else v


def _hms(now: dt.datetime) -> str:
    return now.strftime("%H:%M:%S")


def _since(now: dt.datetime, hms: str | None) -> float:
    """오늘 hms('HH:MM:SS') 부터 지금까지 분 (기록이 없으면 아주 큰 값)"""
    if not hms:
        return 1e9
    t = dt.datetime.combine(now.date(), dt.datetime.strptime(hms, "%H:%M:%S").time())
    return (now - t).total_seconds() / 60


# ------------------------------------------------------------------ 규칙 E 실시간 선택
class EPicker:
    """그날 규칙 E 의 1·2번째 매수 신호를 고른다. 순서는 sim.picks 와 같음: 시간순 → 같은 시각이면 B 먼저 →
    5분 대금 큰 쪽 → ① 먼저. 같은 종목은 하루 한 번. 고른 것은 e_picks 에 남겨 다시 켜도 이어진다.
    자동매매가 건너뛴 신호도 그날의 1·2번째로 센다 (3번째로 대신 사지 않음 → 시뮬레이션과 같은 종목)."""

    def __init__(self, cfg, con, date, n: int | None = None):
        from .sim import e_parts
        self.cfg, self.con, self.date = cfg, con, iso(date)
        self.b, self.d2 = e_parts(cfg)
        self.n = n or tcfg(cfg)["max_trades"]
        self.got = [dict(r) for r in con.execute("SELECT * FROM e_picks WHERE date=? ORDER BY seq", (self.date,))]

    def rule(self, s) -> str | None:
        if s.get("kind") != "매수":
            return None
        return "B" if self.b(s) else ("D2" if self.d2(s) else None)

    def pick(self, results) -> list[dict]:
        cand = [s for res in results for s in res.get("signals", []) if self.rule(s)]
        cand.sort(key=lambda s: (s["time"], 0 if self.rule(s) == "B" else 1, -(_f(s.get("d_value")) or 0),
                                 s.get("grp") != "live"))
        seen = {p["code"] for p in self.got}
        new = []
        for s in cand:
            if len(self.got) >= self.n:
                break
            if s["code"] in seen:
                continue
            p = {"date": self.date, "time": s["time"], "seq": len(self.got) + 1, "code": s["code"],
                 "name": s.get("name") or s["code"], "rule": self.rule(s), "grp": s.get("grp"),
                 "price": _f(s.get("price")), "d_value": _f(s.get("d_value"))}
            self.con.execute("INSERT OR IGNORE INTO e_picks (date, time, seq, code, name, rule, grp, price, d_value) "
                             "VALUES (?,?,?,?,?,?,?,?,?)", tuple(p.values()))
            self.got.append(p)
            seen.add(s["code"])
            new.append(p)
        if new:
            self.con.commit()
        return new

    def line(self, p, trading: str | None = None) -> str:
        head = f"   ★ E {p['seq']}/{self.n} [{p['rule']}] {p['name']}({p['code']}) {p['price'] or 0:,.0f}원"
        if trading:
            return head + f" → 자동매수({trading})"
        return head + f" — 오늘 규칙 E {p['seq']}번째 매수 (자동매매 꺼짐: 직접 매수할 때 참고)"


# ------------------------------------------------------------------ 주문 창구
class DryBroker:
    """연습: 주문을 보내지 않고 시세로 체결된 셈 친다. 매수·손절은 그때 가격, 종가 동시호가 시간(15:20~15:30)의
    매도는 15:30 이후 처음 확인한 가격(= 종가)으로."""
    label = "연습"

    def __init__(self, feed, auction_from="15:20", close_time="15:30"):
        self.feed, self.auction_from, self.close_time = feed, auction_from, close_time
        self.hold: dict[str, dict] = {}            # code → {qty, avg}
        self.pending: dict[str, tuple[str, int]] = {}  # 종가 매도 대기 code → (주문번호, 수량)
        self.fills: dict[str, float] = {}
        self.k = 0

    def _no(self):
        self.k += 1
        return f"D{self.k:04d}"

    def _price(self, code, hint=None):
        if hint:
            return float(hint)
        q = self.feed.quotes([code])
        px = {c: _f(p) for c, p in zip(q["code"], q["price"])}.get(code) if len(q) else None
        if not px:
            raise RuntimeError(f"{code} 현재가를 받지 못함")
        return px

    def buy(self, code, qty, hint=None, now=None):
        px, no = self._price(code, hint), self._no()
        h = self.hold.setdefault(code, {"qty": 0, "avg": 0.0})
        h["avg"] = (h["avg"] * h["qty"] + px * qty) / (h["qty"] + qty)
        h["qty"] += qty
        self.fills[no] = px
        return no

    def sell(self, code, qty, hint=None, now=None):
        h = self.hold.get(code)
        if not h or h["qty"] < qty:
            raise RuntimeError(f"{code} 매도 가능 수량 부족")
        no = self._no()
        hm = (now or dt.datetime.now()).strftime("%H:%M")
        if self.auction_from <= hm < self.close_time:        # 종가 동시호가: 장 마감 때 한 번에 체결
            self.pending[code] = (no, qty)
            return no
        self.fills[no] = self._price(code, hint)
        h["qty"] -= qty
        if h["qty"] <= 0:
            del self.hold[code]
        return no

    def holdings(self, now=None) -> dict[str, dict]:
        if self.pending and (now or dt.datetime.now()).strftime("%H:%M") >= self.close_time:
            q = self.feed.quotes(list(self.pending))
            px = {c: _f(p) for c, p in zip(q["code"], q["price"])} if len(q) else {}
            for code, (no, qty) in list(self.pending.items()):
                h = self.hold[code]
                self.fills[no] = px.get(code) or h["avg"]
                h["qty"] -= qty
                if h["qty"] <= 0:
                    del self.hold[code]
                del self.pending[code]
        return {c: {"qty": h["qty"], "sellable": h["qty"] - (self.pending[c][1] if c in self.pending else 0),
                    "avg": h["avg"], "name": ""} for c, h in self.hold.items()}

    def fill_price(self, code, ord_no, now=None):
        return self.fills.get(ord_no)

    def restore(self, rows):
        """다시 켰을 때: 오늘 연습으로 산 종목을 다시 들고 있는 것으로"""
        for r in rows:
            if r["status"] in ("보유", "매도주문") and r["qty"] and r["buy_price"]:
                self.hold[r["code"]] = {"qty": int(r["qty"]), "avg": float(r["buy_price"])}
                if r["status"] == "매도주문" and r["sell_reason"] == "종가":
                    self.pending[r["code"]] = (r["sell_ord"] or self._no(), int(r["qty"]))


class KiwoomBroker:
    """키움 REST 주문·잔고. 주문은 시장가만 (trde_tp 3). 오류 응답(return_code ≠ 0)은 KiwoomClient 가 예외로 바꾼다.
    주문은 재시도하지 않는다 (응답이 늦게 와도 실제로는 들어갔을 수 있음 → 잔고로 확인)."""

    def __init__(self, client, label: str, exchange: str = "KRX"):
        self.c, self.label, self.ex = client, label, exchange

    def _order(self, api_id, code, qty):
        from .sources.kiwoom import KiwoomError
        d = self.c.call_one("/api/dostk/ordr", api_id, {"dmst_stex_tp": self.ex, "stk_cd": code,
                                                         "ord_qty": str(int(qty)), "ord_uv": "", "trde_tp": "3",
                                                         "cond_uv": ""})
        no = str(d.get("ord_no") or "").strip()
        if not no:
            raise KiwoomError(f"{api_id} 주문번호가 없습니다: {d.get('return_msg') or d}")
        return no

    def buy(self, code, qty, hint=None, now=None):
        return self._order("kt10000", code, qty)

    def sell(self, code, qty, hint=None, now=None):
        return self._order("kt10001", code, qty)

    def holdings(self, now=None) -> dict[str, dict]:
        from .sources.kiwoom import KiwoomError, _code, _num
        try:
            rows = self.c.call("/api/dostk/acnt", "kt00018", {"qry_tp": "1", "dmst_stex_tp": self.ex}, max_pages=5)
        except KiwoomError as e:
            if "없" in str(e):           # '조회할 내역이 없습니다' 처럼 빈 계좌를 오류로 주는 경우 = 보유 없음
                return {}
            raise
        out = {}
        for r in rows:
            code, qty = _code(r.get("stk_cd", "")), int(abs(_num(r.get("rmnd_qty")) or 0))
            if code and qty > 0:
                out[code] = {"qty": qty, "sellable": int(abs(_num(r.get("trde_able_qty")) or 0)),
                             "avg": abs(_num(r.get("pur_pric")) or 0), "name": (r.get("stk_nm") or "").strip()}
        return out

    def fill_price(self, code, ord_no, now=None):
        """주문번호의 평균 체결가 (ka10076 체결 조회). 못 찾으면 None"""
        from .sources.kiwoom import _num
        key = str(ord_no or "").strip().lstrip("0")
        if not key:
            return None
        rows = self.c.call("/api/dostk/acnt", "ka10076", {"qry_tp": "1", "sell_tp": "0", "stex_tp": "0",
                                                           "stk_cd": code}, max_pages=3)
        n = s = 0.0
        for r in rows:
            if str(r.get("ord_no", "")).strip().lstrip("0") != key:
                continue
            px, q = abs(_num(r.get("cntr_pric")) or 0), abs(_num(r.get("cntr_qty")) or 0)
            if px and q:
                n, s = n + q, s + px * q
        return round(s / n, 2) if n else None


def make_broker(cfg, src, feed, t: dict | None = None):
    t = t or tcfg(cfg)
    if t["mode"] not in MODES:
        raise ValueError(f"trade.mode 는 dry / mock / real 중 하나여야 합니다 (지금: {t['mode']})")
    if t["mode"] == "dry":
        return DryBroker(feed, t["sell_time"], t["close_time"])
    from .sources.kiwoom import REAL, KiwoomClient
    k = cfg.key
    if t["mode"] == "mock":
        ak, sk = k.get("kiwoom_mock_appkey"), k.get("kiwoom_mock_secretkey")
        if not (ak and sk) and cfg.get("kiwoom", {}).get("mock"):
            ak, sk = k.get("kiwoom_appkey"), k.get("kiwoom_secretkey")
        if not (ak and sk):
            raise RuntimeError("모의투자 주문용 키가 없습니다: config.yaml 의 keys.kiwoom_mock_appkey / kiwoom_mock_secretkey "
                               "(키움 모의투자 신청 후 openapi.kiwoom.com 에서 모의투자용 앱 키 발급)")
        return KiwoomBroker(KiwoomClient(ak, sk, cfg.data_dir, mock=True), "모의투자", t["exchange"])
    if cfg.get("kiwoom", {}).get("mock"):
        raise RuntimeError("trade.mode: real 인데 kiwoom.mock: true 입니다. 실계좌 주문은 실전 키로만 합니다 (kiwoom.mock: false).")
    kw = getattr(src, "kiwoom", None) or src
    c = getattr(kw, "c", None)
    if c is None or getattr(c, "base", None) != REAL:
        c = KiwoomClient(k.get("kiwoom_appkey"), k.get("kiwoom_secretkey"), cfg.data_dir, mock=False)
    return KiwoomBroker(c, "실계좌", t["exchange"])


# ------------------------------------------------------------------ 자동매매
class Trader:
    def __init__(self, cfg, con, date, broker, feed, out=print, alarm=None):
        self.cfg, self.con, self.t = cfg, con, tcfg(cfg)
        self.date, self.mode = iso(date), self.t["mode"]
        self.label = MODES[self.mode]
        self.broker, self.feed, self.out = broker, feed, out
        self.alarm = alarm or (lambda: None)
        self.halted: str | None = None
        self._warned: dict[str, dt.datetime] = {}
        rows = self.open()
        if hasattr(broker, "restore"):
            broker.restore(rows)
        if rows:
            self.say(f"오늘 이어서 지켜볼 종목 {len(rows)}개: " + ", ".join(f"{r['name']}({r['status']})" for r in rows))

    @property
    def check_sec(self) -> float:
        return self.t["check_sec"]

    # ---------------- 기록
    def rows(self, where="", args=()):
        return [dict(r) for r in self.con.execute(
            f"SELECT * FROM auto_trades WHERE date=? AND mode=? {where} ORDER BY id", (self.date, self.mode, *args))]

    def open(self):
        return self.rows(f"AND status IN ({','.join('?' * len(OPEN))})", OPEN)

    def active(self) -> bool:
        return bool(self.open())

    def loss_total(self) -> float:
        v = self.con.execute("SELECT SUM(pnl) FROM auto_trades WHERE mode=? AND status='완료'", (self.mode,)).fetchone()[0]
        return float(v or 0)

    def _insert(self, p, **kw) -> int:
        cols = {"date": self.date, "mode": self.mode, "rule": p["rule"], "code": p["code"], "name": p["name"],
                "grp": p.get("grp"), "sig_time": p["time"], "sig_price": p["price"], **kw}
        cur = self.con.execute(f"INSERT OR IGNORE INTO auto_trades ({', '.join(cols)}) "
                               f"VALUES ({', '.join('?' * len(cols))})", tuple(cols.values()))
        self.con.commit()
        return cur.lastrowid

    def _upd(self, rid, **kw):
        self.con.execute(f"UPDATE auto_trades SET {', '.join(f'{k}=?' for k in kw)} WHERE id=?", (*kw.values(), rid))
        self.con.commit()

    def say(self, msg):
        self.out(f"   [자동매매·{self.label}] {msg}")

    def _warn(self, key, msg, now):
        """같은 경고는 1분에 한 번만"""
        last = self._warned.get(key)
        if last is None or (now - last).total_seconds() >= 60:
            self._warned[key] = now
            self.say(msg)

    def banner(self) -> str:
        t = self.t
        head = {"dry": "연습 (주문 안 보냄, 시세로 체결된 셈 치고 기록)", "mock": "키움 모의투자 서버로 주문",
                "real": "⚠ 실계좌 주문"}[self.mode]
        return (f"[자동매매] 켜짐 · {head} · 규칙 E 하루 {t['max_trades']}건 · 건당 {t['amount']:,.0f}원 · "
                f"손절 체결가 -{t['stop_pct']:g}% · {t['sell_time']} 이후 종가 매도 · 매수는 {t['buy_until']} 전까지 · "
                f"누적 손실 한도 {t['max_loss_total']:,.0f}원 (지금까지 {self.loss_total():+,.0f}원)")

    # ---------------- 매수
    def buy(self, picks, now):
        for p in picks:
            self._buy(p, now)

    def _buy(self, p, now):
        t = self.t
        if self.rows("AND code=?", (p["code"],)):
            return

        def skip(why):
            self._insert(p, status="건너뜀", note=why)
            self.say(f"매수 안 함 {p['name']}: {why}")

        if self.halted:
            return skip(f"오늘 자동매수 중단됨 ({self.halted})")
        if now.strftime("%H:%M") >= t["buy_until"]:
            return skip(f"{t['buy_until']} 이후라 매수 안 함")
        lt = self.loss_total()
        if lt <= -t["max_loss_total"]:
            return skip(f"누적 손실 {lt:+,.0f}원이 한도 {t['max_loss_total']:,.0f}원에 닿음 → 점검 전까지 매수 중단 "
                        f"(config trade.max_loss_total)")
        placed = [r for r in self.rows() if r["status"] not in ("건너뜀", "실패")]
        if len(placed) >= t["max_trades"]:
            return skip(f"오늘 이미 {len(placed)}건 매수")
        px = p["price"]
        if not px:
            return skip("신호 가격 없음")
        qty = int(t["amount"] // px)
        if qty < 1:
            return skip(f"1주 {px:,.0f}원이 한 종목 금액 {t['amount']:,.0f}원보다 큼")
        try:
            held = self.broker.holdings(now)
        except Exception as e:
            return skip(f"잔고 조회 실패라 주문 안 함: {str(e)[:120]}")
        if p["code"] in held:
            return skip("계좌에 이미 있는 종목 (직접 산 것과 섞이지 않게 건너뜀)")
        rid = self._insert(p, status="매수주문", ord_qty=qty, qty=qty, buy_at=_hms(now))   # 주문 전에 먼저 기록
        try:
            no = self.broker.buy(p["code"], qty, hint=px, now=now)
        except Exception as e:
            self._upd(rid, buy_ord="", note=f"매수 주문 오류: {str(e)[:150]} (체결됐는지 잔고로 계속 확인)")
            self.halted = "매수 주문 오류"
            self.alarm()
            self.say(f"⚠ 매수 주문 오류 {p['name']}: {str(e)[:150]} → 오늘 자동매수 중단 "
                     f"(혹시 체결됐는지 {t['fill_wait_min']:g}분 동안 잔고로 확인 · 원인을 고친 뒤 watch 를 다시 켜면 다시 시작)")
            return
        self._upd(rid, buy_ord=no)
        self.say(f"매수 주문 {p['name']}({p['code']}) {qty:,}주 시장가 · 신호가 {px:,.0f}원 (약 {qty * px:,.0f}원) · "
                 f"주문번호 {no}")

    # ---------------- 확인 (5분 감시 사이사이 check_sec 마다)
    def poll(self, now):
        rows = self.open()
        if not rows:
            return
        try:
            hold = self.broker.holdings(now)
        except Exception as e:
            self._warn("hold", f"⚠ 잔고 조회 실패: {str(e)[:150]}", now)
            hold = None
        price = {}
        need = [r["code"] for r in rows if r["status"] == "보유"]
        if need and now.strftime("%H:%M") < self.t["sell_time"]:
            try:
                q = self.feed.quotes(need)
                price = {c: _f(p) for c, p in zip(q["code"], q["price"]) if _f(p)} if len(q) else {}
            except Exception as e:
                self._warn("quote", f"⚠ 현재가 조회 실패: {str(e)[:150]}", now)
        for r in rows:
            {"매수주문": self._pending_buy, "보유": self._holding, "매도주문": self._pending_sell}[r["status"]](
                r, now, hold, price)

    def _pending_buy(self, r, now, hold, price):
        if hold is None:
            return
        h = hold.get(r["code"])
        if h and h["qty"] > 0:
            fp = None
            if r["buy_ord"]:
                try:
                    fp = self.broker.fill_price(r["code"], r["buy_ord"], now=now)
                except Exception:
                    fp = None
            bp = fp or h["avg"] or r["sig_price"]
            qty = min(h["qty"], r["ord_qty"] or h["qty"])
            stop = round(bp * (1 - self.t["stop_pct"] / 100), 2)
            self._upd(r["id"], status="보유", qty=qty, buy_price=bp, stop_price=stop, filled_at=_hms(now))
            gap = (bp / r["sig_price"] - 1) * 100 if r["sig_price"] else 0.0
            self.say(f"매수 체결 {r['name']} {qty:,}주 @ {bp:,.0f}원 (신호가 대비 {gap:+.2f}%) → 손절 {stop:,.0f}원 "
                     f"(-{self.t['stop_pct']:g}%), {self.t['sell_time']} 이후 종가 매도")
            return
        if _since(now, r["buy_at"]) >= self.t["fill_wait_min"]:
            self._upd(r["id"], status="실패", note=((r["note"] or "") + f" / {self.t['fill_wait_min']:g}분 안에 체결 안 됨"
                                                                      f" — 영웅문에서 미체결 주문 확인").strip(" /"))
            self.alarm()
            self.say(f"⚠ {r['name']} 매수가 {self.t['fill_wait_min']:g}분 안에 체결되지 않음 → 영웅문에서 미체결 주문을 "
                     f"확인·취소하세요")

    def _holding(self, r, now, hold, price):
        code = r["code"]
        h = None if hold is None else hold.get(code)
        if hold is not None and not h:          # 프로그램이 팔기 전에 잔고에서 사라짐 → 영웅문 자동감시주문 등으로 팔림
            return self._done(r, price.get(code) or self._quote(code), "외부 매도(자동감시주문 등)", now,
                              note="매도가는 그때 현재가로 추정 — 실제 체결가는 영웅문에서 확인")
        if h and r["ord_qty"] and h["qty"] != r["qty"] and h["qty"] <= r["ord_qty"]:
            self._upd(r["id"], qty=h["qty"])     # 나눠서 체결된 경우
            r = dict(r, qty=h["qty"])
        if now.strftime("%H:%M") >= self.t["sell_time"]:
            return self._sell(r, "종가", now, h, None)
        px = price.get(code)
        if px is not None and r["stop_price"] and px <= r["stop_price"]:
            return self._sell(r, "손절", now, h, px)

    def _sell(self, r, reason, now, h, px):
        qty = int(r["qty"] or 0)
        if h is not None:
            qty = min(qty, int(h["sellable"]))
            if qty <= 0:
                return self._warn(f"lock{r['id']}", f"{r['name']} 매매가능수량 0 — 이미 걸린 매도 주문이 있어 기다림 "
                                                    f"(영웅문 자동감시주문 등)", now)
        try:
            no = self.broker.sell(r["code"], qty, hint=px if reason == "손절" else None, now=now)
        except Exception as e:
            self.alarm()
            return self._warn(f"sell{r['id']}", f"⚠ {reason} 매도 주문 오류 {r['name']}: {str(e)[:150]} → "
                                                f"{self.check_sec:g}초마다 다시 시도", now)
        self._upd(r["id"], status="매도주문", sell_ord=no, sell_reason=reason, sell_sent=_hms(now), sell_hint=px)
        why = (f"현재가 {px:,.0f}원 ≤ 손절 {r['stop_price']:,.0f}원" if reason == "손절" and px
               else ("종가 동시호가에서 체결" if reason == "종가" else ""))
        self.say(f"{reason} 매도 주문 {r['name']} {qty:,}주 시장가" + (f" ({why})" if why else "") + f" · 주문번호 {no}")

    def _pending_sell(self, r, now, hold, price):
        if hold is None:
            return
        h = hold.get(r["code"])
        if not h or h["qty"] <= 0:
            fp = None
            try:
                fp = self.broker.fill_price(r["code"], r["sell_ord"], now=now)
            except Exception:
                fp = None
            note = None
            if not fp:
                fp = r["sell_hint"] or price.get(r["code"]) or self._quote(r["code"])
                note = "매도가는 추정 — 실제 체결가는 영웅문에서 확인"
            return self._done(r, fp, r["sell_reason"], now, note=note)
        hm = now.strftime("%H:%M")
        if r["sell_reason"] == "종가" and hm < self.t["close_time"]:
            return                                # 종가 동시호가 체결(15:30)을 기다림
        if _since(now, r["sell_sent"]) < self.t["resend_min"]:
            return
        if hm >= self.t["close_time"] and r["sell_reason"] == "종가":
            self._upd(r["id"], status="확인필요", note=f"장 마감 뒤에도 {h['qty']}주 남아 있음 — 영웅문에서 확인 (시간외 매도 등)")
            self.alarm()
            return self.say(f"⚠ {r['name']} 장 마감 뒤에도 {h['qty']}주 남아 있음 → 영웅문에서 확인하세요")
        if h["sellable"] > 0:                    # 걸린 주문이 없는데 남아 있음 = 주문이 안 들어감 → 다시 주문
            self.say(f"{r['name']} 매도 주문이 {self.t['resend_min']:g}분 넘게 체결되지 않아 다시 주문합니다")
            self._sell(dict(r, qty=h["qty"]), r["sell_reason"], now, h, price.get(r["code"]))

    def _quote(self, code):
        try:
            q = self.feed.quotes([code])
            return {c: _f(p) for c, p in zip(q["code"], q["price"])}.get(code) if len(q) else None
        except Exception:
            return None

    def _done(self, r, sp, reason, now, note=None):
        bp, qty = r["buy_price"], int(r["qty"] or 0)
        pnl = round((sp - bp) * qty) if sp and bp else None
        pct = round((sp / bp - 1) * 100, 2) if sp and bp else None
        kw = {"status": "완료", "sell_price": sp, "sell_reason": reason, "sell_at": _hms(now), "pnl": pnl, "pnl_pct": pct}
        if note:
            kw["note"] = ((r["note"] or "") + " / " + note).strip(" /")
        self._upd(r["id"], **kw)
        self.say(f"매도 완료 {r['name']} {qty:,}주 @ {sp or 0:,.0f}원 ({reason}) → 손익 "
                 + (f"{pnl:+,.0f}원 ({pct:+.2f}%)" if pnl is not None else "계산 불가"))

    # ---------------- 장 마감 뒤
    def finish(self, clock, sleep, wait_min=10.0):
        end = clock() + dt.timedelta(minutes=wait_min)
        while self.active() and clock() < end:
            self.poll(clock())
            if self.active():
                sleep(self.check_sec)
        left = self.open()
        for r in left:
            self.say(f"⚠ {r['name']} 아직 '{r['status']}' — 영웅문에서 잔고·미체결을 확인하세요")
        if left:
            self.alarm()
        done = [r for r in self.rows() if r["status"] == "완료" and r["pnl"] is not None]
        if done:
            tot = sum(r["pnl"] for r in done)
            self.say(f"오늘 {len(done)}건 · 손익 {tot:+,.0f}원 (" +
                     ", ".join(f"{r['name']} {r['pnl_pct']:+.2f}%" for r in done) +
                     f") · 누적 {self.loss_total():+,.0f}원")


# ------------------------------------------------------------------ 점검 (python -m stock100 trade)
def check(app):
    cfg, con = app.cfg, app.con
    t = tcfg(cfg)
    print(f"[자동매매] {'켜짐' if t['enabled'] else '꺼짐 (config.yaml trade.enabled: true 로 켬)'} · 모드 {t['mode']} = "
          f"{MODES.get(t['mode'], '잘못된 값 (dry / mock / real)')} · 건당 {t['amount']:,.0f}원 · 하루 {t['max_trades']}건 · 손절 -{t['stop_pct']:g}% · "
          f"{t['sell_time']} 종가 매도 · 누적 손실 한도 {t['max_loss_total']:,.0f}원")
    if t["mode"] == "dry":
        print("  연습 모드: 주문·잔고 조회를 하지 않습니다.")
    else:
        b = make_broker(cfg, app.src, None, t)
        h = b.holdings()
        print(f"  {b.label} 계좌 연결 OK · 보유 {len(h)}종목")
        for c, x in h.items():
            print(f"   - {x['name']}({c}) {x['qty']:,}주 (매도 가능 {x['sellable']:,}) 평균 {x['avg']:,.0f}원")
    for m, lab in MODES.items():
        rs = [dict(r) for r in con.execute("SELECT * FROM auto_trades WHERE mode=? ORDER BY date, id", (m,))]
        if not rs:
            continue
        done = [r for r in rs if r["status"] == "완료" and r["pnl"] is not None]
        tot = sum(r["pnl"] for r in done)
        win = sum(r["pnl"] > 0 for r in done)
        print(f"  {lab}: 기록 {len(rs)}건 · 완료 {len(done)}건 · 이익 {win}건 · 누적 손익 {tot:+,.0f}원")
        for r in rs[-6:]:
            print(f"   - {r['date']} {r['sig_time']} [{r['rule']}] {r['name']} {r['status']}"
                  + (f" {r['pnl']:+,.0f}원 ({r['pnl_pct']:+.2f}%, {r['sell_reason']})" if r["pnl"] is not None else "")
                  + (f" · {r['note']}" if r["note"] else ""))


# ------------------------------------------------------------------ 엑셀 '자동매매' 시트
def write_sheet(wb, cfg, con, sim_res, sheet_fn):
    rows = [dict(r) for r in con.execute("SELECT * FROM auto_trades ORDER BY date DESC, sig_time DESC, id DESC")]
    if not rows:
        return None
    from openpyxl.styles import PatternFill
    t = tcfg(cfg)
    sim_e = {}
    for dd in (sim_res or {}).get("daily", []):
        if dd["rule"].startswith("E"):
            for r in dd["picks"]:
                v = (r.get("strat") or {}).get("stopclose")
                sim_e[(dd["date"], r["code"])] = v[0] if v else None
    ws = sheet_fn(wb, "자동매매", ["날짜", "모드", "규칙", "종목명", "코드", "신호 시각", "신호가", "매수 주문", "체결가",
                                "체결 차이(%)", "수량", "매수금액", "손절가", "매도 시각", "매도가", "매도 이유", "손익(원)",
                                "수익률(%)", f"비용 뺀 손익(원, 왕복 {t['cost_pct']:g}%)", "시뮬 E(%)", "상태", "메모"],
                  [11, 9, 6, 14, 8, 8, 10, 9, 10, 10, 7, 11, 10, 9, 10, 18, 11, 9, 16, 9, 9, 40])
    green, red, grey = (PatternFill("solid", fgColor=c) for c in ("C6EFCE", "FFC7CE", "EDEDED"))
    for r in rows:
        gap = round((r["buy_price"] / r["sig_price"] - 1) * 100, 2) if r["buy_price"] and r["sig_price"] else None
        amt = round(r["buy_price"] * r["qty"]) if r["buy_price"] and r["qty"] else None
        net = round(r["pnl"] - amt * t["cost_pct"] / 100) if r["pnl"] is not None and amt else None
        ws.append([r["date"], MODES.get(r["mode"], r["mode"]), r["rule"], r["name"], r["code"], r["sig_time"],
                   r["sig_price"], r["buy_at"], r["buy_price"], gap, r["qty"], amt, r["stop_price"], r["sell_at"],
                   r["sell_price"], r["sell_reason"], r["pnl"], r["pnl_pct"], net, sim_e.get((r["date"], r["code"])),
                   r["status"], r["note"]])
        fill = (green if (r["pnl"] or 0) > 0 else red) if r["pnl"] is not None else (
            grey if r["status"] in ("건너뜀", "실패") else None)
        if fill:
            for c in ws[ws.max_row]:
                c.fill = fill
    ws.append([])
    for m, lab in MODES.items():
        rs = [r for r in rows if r["mode"] == m]
        if not rs:
            continue
        done = [r for r in rs if r["status"] == "완료" and r["pnl"] is not None]
        if not done:
            ws.append([f"{lab}: 기록 {len(rs)}건, 끝난 매매 없음"])
            continue
        tot = sum(r["pnl"] for r in done)
        amts = [r["buy_price"] * r["qty"] for r in done if r["buy_price"] and r["qty"]]
        net = tot - sum(amts) * t["cost_pct"] / 100
        gaps = [(r["buy_price"] / r["sig_price"] - 1) * 100 for r in done if r["buy_price"] and r["sig_price"]]
        sims = [sim_e[(r["date"], r["code"])] for r in done if sim_e.get((r["date"], r["code"])) is not None]
        win = sum(r["pnl"] > 0 for r in done)
        ws.append([f"{lab} 누적: 끝난 매매 {len(done)}건 · 이익 {win}건 ({win / len(done) * 100:.0f}%) · 손익 {tot:+,.0f}원 · "
                   f"비용 뺀 {net:+,.0f}원 · 1회 평균 {sum(r['pnl_pct'] for r in done) / len(done):+.2f}%"
                   + (f" · 평균 체결 차이(신호가 대비) {sum(gaps) / len(gaps):+.2f}%" if gaps else "")
                   + (f" · 같은 종목 시뮬 E 1회 평균 {sum(sims) / len(sims):+.2f}%" if sims else "")])
    for line in ("규칙 E = B(①② 매수 신호 + 시장강세 85%↑)와 D2(④ 길목 매수 후보, 시장하락중 아님)를 합쳐 그날 시간순 1·2번째. "
                 "산 뒤 실제 체결가 -3% 손절, 15:20 이후 시장가 매도(종가 동시호가). 연습 = 주문 없이 시세로 체결된 셈.",
                 "체결 차이 = 신호 가격 대비 실제 체결가 (+면 비싸게 삼). 시뮬 E = '하루2회시뮬레이션' E 의 같은 종목 "
                 "'-3% 손절 + 종가 보유' 결과 (신호가로 샀다고 가정) — 둘의 차이가 실제 매매에서 새는 부분.",
                 "비용 = 수수료+세금 추정 (config trade.cost_pct). 실제 금액은 영웅문 체결내역에서 확인."):
        ws.append([line])
    return ws
