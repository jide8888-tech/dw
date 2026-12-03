"""키움증권 REST API (https://openapi.kiwoom.com) 시세 소스.

- 인증: POST /oauth2/token {grant_type, appkey, secretkey} → Bearer 토큰 (파일에 캐시)
- 순위: /api/dostk/rkinfo  ka10032 거래대금상위, ka10027 등락률상위, ka10030 당일거래량상위
- 종목정보: /api/dostk/stkinfo  ka10099 종목 리스트(상장주식수 → 시가총액)
- 일봉: /api/dostk/chart  ka10081 주식일봉차트
순위 API 는 '오늘(실시간)'만 제공하므로 과거 날짜 movers 는 KRX 로 넘긴다.
주문 API 는 사용하지 않는다(조회 전용).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
from pathlib import Path

import pandas as pd
import requests

from ..util import to_date, ymd
from .prices import COLUMNS, BaseSource, _filter

REAL = "https://api.kiwoom.com"
MOCK = "https://mockapi.kiwoom.com"
MARKETS = {"KOSPI": ("001", "0"), "KOSDAQ": ("101", "10")}   # (순위 mrkt_tp, ka10099 mrkt_tp)


def _num(s) -> float | None:
    """'+12,345' / '-1.23' / '000123' → 숫자. 키움은 부호로 등락 방향을 표시하므로 가격은 abs 처리."""
    if s is None:
        return None
    t = re.sub(r"[^0-9.\-+]", "", str(s))
    if t in ("", "+", "-", "."):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def _code(s: str) -> str:
    s = str(s).strip().split("_")[0]
    if len(s) == 7 and s[0] == "A":
        s = s[1:]
    return s


def _enough(n):
    """연속조회 누적 n건 이상이면 중단"""
    acc = []

    def stop(page):
        acc.extend(page)
        return len(acc) >= n
    return stop


class KiwoomError(RuntimeError):
    pass


class KiwoomClient:
    def __init__(self, appkey: str, secretkey: str, cache_dir: Path, mock: bool = False, min_interval=0.25):
        if not (appkey and secretkey):
            raise KiwoomError("키움 appkey/secretkey 가 없습니다 (config keys.kiwoom_appkey / kiwoom_secretkey).")
        self.appkey, self.secretkey = appkey, secretkey
        self.base = MOCK if mock else REAL
        self.cache = cache_dir / ("kiwoom_token_mock.json" if mock else "kiwoom_token.json")
        self.s = requests.Session()
        self._token = None
        self._exp = None
        self._last = 0.0
        self.min_interval = min_interval

    # ---------------- 인증
    def token(self) -> str:
        now = dt.datetime.now()
        if self._token and self._exp and now < self._exp - dt.timedelta(minutes=5):
            return self._token
        if self.cache.exists():
            try:
                c = json.loads(self.cache.read_text(encoding="utf-8"))
                exp = dt.datetime.strptime(c["expires_dt"], "%Y%m%d%H%M%S")
                if c.get("appkey") == self.appkey[-6:] and now < exp - dt.timedelta(minutes=5):
                    self._token, self._exp = c["token"], exp
                    return self._token
            except Exception:
                pass
        r = self.s.post(f"{self.base}/oauth2/token", timeout=15,
                        headers={"Content-Type": "application/json;charset=UTF-8"},
                        json={"grant_type": "client_credentials", "appkey": self.appkey,
                              "secretkey": self.secretkey})
        data = r.json() if r.content else {}
        if r.status_code != 200 or not data.get("token"):
            msg = data.get('return_msg') or r.text[:200]
            hint = ""
            if "8001" in str(msg) or "Key" in str(msg):
                hint = (f"\n  확인: ① 키를 다시 복사(앱키/시크릿키 바뀜 여부) ② 모의투자용 키면 config 에 kiwoom: mock: true "
                        f"(지금 접속: {'모의' if self.base == MOCK else '실전'} 서버) ③ 환경변수 KIWOOM_APPKEY 가 옛 값인지")
            raise KiwoomError(f"토큰 발급 실패 (HTTP {r.status_code}): {msg}{hint}")
        self._token = data["token"]
        exp = data.get("expires_dt")
        self._exp = dt.datetime.strptime(exp, "%Y%m%d%H%M%S") if exp else now + dt.timedelta(hours=12)
        self.cache.write_text(json.dumps({"token": self._token, "expires_dt": self._exp.strftime("%Y%m%d%H%M%S"),
                                          "appkey": self.appkey[-6:]}), encoding="utf-8")
        return self._token

    # ---------------- 공통 호출 (연속조회 지원)
    def call(self, path: str, api_id: str, body: dict, max_pages: int = 1, stop=None) -> list[dict]:
        rows, cont, key = [], "N", ""
        for _ in range(max_pages):
            wait = self.min_interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            headers = {"Content-Type": "application/json;charset=UTF-8", "api-id": api_id,
                       "authorization": f"Bearer {self.token()}", "cont-yn": cont, "next-key": key}
            r = self.s.post(f"{self.base}{path}", headers=headers, json=body, timeout=20)
            self._last = time.time()
            if r.status_code == 429:
                time.sleep(1.5)
                continue
            data = r.json() if r.content else {}
            if r.status_code != 200 or data.get("return_code", 0) not in (0, "0"):
                raise KiwoomError(f"{api_id} 실패 (HTTP {r.status_code}): {data.get('return_msg') or r.text[:200]}")
            page = next((v for v in data.values() if isinstance(v, list)), [])
            rows += page
            cont = r.headers.get("cont-yn", "N")
            key = r.headers.get("next-key", "")
            if cont != "Y" or not page or (stop and stop(page)):
                break
        return rows


    def call_one(self, path: str, api_id: str, body: dict) -> dict:
        """연속조회 없는 단건 조회 — 응답 전체(dict)를 돌려준다 (목록이 아닌 값이 필요한 조회용)"""
        for _ in range(3):
            wait = self.min_interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            headers = {"Content-Type": "application/json;charset=UTF-8", "api-id": api_id,
                       "authorization": f"Bearer {self.token()}", "cont-yn": "N", "next-key": ""}
            r = self.s.post(f"{self.base}{path}", headers=headers, json=body, timeout=20)
            self._last = time.time()
            if r.status_code == 429:
                time.sleep(1.5)
                continue
            data = r.json() if r.content else {}
            if r.status_code != 200 or data.get("return_code", 0) not in (0, "0"):
                raise KiwoomError(f"{api_id} 실패 (HTTP {r.status_code}): {data.get('return_msg') or r.text[:200]}")
            return data
        raise KiwoomError(f"{api_id} 실패: 요청이 너무 많습니다 (429)")


class KiwoomSource(BaseSource):
    name = "kiwoom"

    def __init__(self, cfg):
        k = cfg.key
        self.cfg = cfg
        self.markets = cfg["markets"]
        self.c = KiwoomClient(k.get("kiwoom_appkey"), k.get("kiwoom_secretkey"), cfg.data_dir,
                              mock=bool(cfg.get("kiwoom", {}).get("mock", False)))
        self._shares: dict[str, tuple[str, float]] | None = None

    # ---------------- 상장주식수 (시가총액 계산용, 하루 1회 캐시)
    def shares(self) -> dict:
        if self._shares is not None:
            return self._shares
        p = self.cfg.data_dir / f"kiwoom_list_{dt.date.today():%Y%m%d}.json"
        if p.exists():
            cached = json.loads(p.read_text(encoding="utf-8"))
            if all(len(v) >= 4 for v in cached.values()):      # 예전 형식(상장일 없음)이면 다시 받음
                self._shares = cached
                return self._shares
        out = {}
        for m in self.markets:
            for r in self.c.call("/api/dostk/stkinfo", "ka10099", {"mrkt_tp": MARKETS[m][1]}, max_pages=20):
                out[_code(r.get("code", ""))] = [r.get("name", ""), _num(r.get("listCount")) or 0, m,
                                                 re.sub(r"\D", "", str(r.get("regDay") or ""))[:8]]
        p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        self._shares = out
        return out

    def new_listings(self, date) -> set[str]:
        """그날 상장한 종목코드 (ka10099 상장일 regDay 기준)"""
        d = ymd(date)
        return {c for c, v in self.shares().items() if len(v) >= 4 and v[3] == d}

    # ---------------- 오늘 상한가 / 천만주 / 거래대금 상위
    def movers(self, date, f):
        if to_date(date) != dt.date.today():
            raise KiwoomError("키움 순위 API 는 오늘 데이터만 제공합니다.")
        recs: dict[str, dict] = {}

        def add(r, market, value=None):
            code = _code(r.get("stk_cd", ""))
            if not code:
                return
            close = abs(_num(r.get("cur_prc")) or 0)
            vol = _num(r.get("now_trde_qty") or r.get("trde_qty")) or 0
            d = recs.setdefault(code, {"code": code, "name": r.get("stk_nm", "").strip(), "market": market,
                                       "open": None, "high": None, "low": None})
            d["close"] = close or d.get("close")
            d["change_pct"] = _num(r.get("flu_rt")) if r.get("flu_rt") is not None else d.get("change_pct")
            d["volume"] = max(vol, d.get("volume") or 0)
            if value:
                d["value"] = value

        pct_min = min(f.get("hot_pct_min", 10.0), f["upper_limit_pct"])
        val_min = f.get("value_min_eok", 100) * 1e8
        for m in self.markets:
            mt = MARKETS[m][0]
            # 1) 거래대금 상위 — 기준 미만이 나오면 중단
            rows = self.c.call("/api/dostk/rkinfo", "ka10032", {"mrkt_tp": mt, "mang_stk_incls": "1", "stex_tp": "1"},
                               max_pages=5, stop=lambda pg: self._value(pg[-1]) < val_min)
            for r in rows:
                add(r, m, self._value(r))
            # 2) 등락률 상위 (상한가 포함) — 기준 미만이 나오면 중단
            rows = self.c.call("/api/dostk/rkinfo", "ka10027",
                               {"mrkt_tp": mt, "sort_tp": "1", "trde_qty_cnd": "0000", "stk_cnd": "16",
                                "crd_cnd": "0", "updown_incls": "1", "pric_cnd": "0", "trde_prica_cnd": "0",
                                "stex_tp": "1"},
                               max_pages=5, stop=lambda pg: (_num(pg[-1].get("flu_rt")) or 0) < pct_min)
            for r in rows:
                add(r, m)
            # 3) 당일 거래량 상위 — 천만 주 미만이 나오면 중단
            rows = self.c.call("/api/dostk/rkinfo", "ka10030",
                               {"mrkt_tp": mt, "sort_tp": "1", "mang_stk_incls": "1", "crd_tp": "0",
                                "trde_qty_tp": "0", "pric_tp": "0", "trde_prica_tp": "0", "mrkt_open_tp": "0",
                                "stex_tp": "1"},
                               max_pages=5, stop=lambda pg: (_num(pg[-1].get("trde_qty")) or 0) < f["volume_min"])
            for r in rows:
                add(r, m)
        if not recs:
            return pd.DataFrame(columns=COLUMNS)
        df = pd.DataFrame(recs.values())
        try:
            sh = self.shares()
            df["marcap"] = [df.close[i] * (sh.get(c, [None, 0])[1] or 0) or None for i, c in enumerate(df.code)]
        except Exception as e:
            print(f"[warn] 키움 종목리스트 실패(시총 생략): {e}")
            df["marcap"] = None
        if "value" not in df:
            df["value"] = None
        return _filter(df[COLUMNS], f)[COLUMNS + ["is_upper", "is_volume", "is_hot"]]

    def value_top(self, date, n=100):
        """오늘 거래대금 상위 n (전체 시장, ka10032)"""
        if to_date(date) != dt.date.today():
            raise KiwoomError("키움 순위 API 는 오늘 데이터만 제공합니다.")
        rows = self.c.call("/api/dostk/rkinfo", "ka10032", {"mrkt_tp": "000", "mang_stk_incls": "1", "stex_tp": "1"},
                           max_pages=10, stop=_enough(n))
        out = []
        for i, r in enumerate(rows[:n], 1):
            out.append({"code": _code(r.get("stk_cd", "")), "name": (r.get("stk_nm") or "").strip(), "market": "",
                        "close": abs(_num(r.get("cur_prc")) or 0), "change_pct": _num(r.get("flu_rt")) or 0,
                        "value": self._value(r), "rank": int(_num(r.get("now_rank")) or i)})
        return pd.DataFrame(out, columns=["code", "name", "market", "close", "change_pct", "value", "rank"])

    def live_top(self, n: int = 200) -> pd.DataFrame:
        """지금 이 순간의 전체 시장 거래대금 상위 n (ka10032). 5분 감시 ① 그룹용"""
        df = self.value_top(dt.date.today(), n)
        return df.rename(columns={"close": "price", "change_pct": "pct"})[["code", "name", "price", "pct", "value",
                                                                           "rank"]]

    # ---------------- 5분 감시용 현재가 (관심종목정보 ka10095, 여러 종목 한 번에)
    def quotes(self, codes: list[str], chunk: int = 30) -> pd.DataFrame:
        out = []
        for i in range(0, len(codes), chunk):
            rows = self.c.call("/api/dostk/stkinfo", "ka10095", {"stk_cd": "|".join(codes[i:i + chunk])},
                               max_pages=3)
            for r in rows:
                out.append({"code": _code(r.get("stk_cd", "")), "name": (r.get("stk_nm") or "").strip(),
                            "price": abs(_num(r.get("cur_prc")) or 0), "pct": _num(r.get("flu_rt")) or 0.0,
                            "value": self._value(r), "strength": _num(r.get("cntr_str"))})
        return pd.DataFrame(out, columns=["code", "name", "price", "pct", "value", "strength"])

    def expected_top(self, n: int = 100) -> pd.DataFrame:
        """장전 예상체결 등락률 상위 (ka10029). ETF·ETN 제외, 1천 주·1천 원 이상은 서버에서 거른다.
        우선주·스팩은 서버 조건 하나로 같이 못 거르므로 watch 쪽에서 이름/코드로 거른다."""
        rows = self.c.call("/api/dostk/rkinfo", "ka10029",
                           {"mrkt_tp": "000", "sort_tp": "1", "trde_qty_cnd": "1", "stk_cnd": "16",
                            "crd_cnd": "0", "pric_cnd": "8", "stex_tp": "1"},
                           max_pages=10, stop=_enough(int(n * 1.6)))     # 거른 뒤 100개가 남도록 넉넉히
        out = []
        for i, r in enumerate(rows, 1):
            out.append({"code": _code(r.get("stk_cd", "")), "name": (r.get("stk_nm") or "").strip(),
                        "price": abs(_num(r.get("exp_cntr_pric")) or 0), "pct": _num(r.get("flu_rt")) or 0.0,
                        "qty": _num(r.get("exp_cntr_qty")) or 0, "rank": i})
        return pd.DataFrame(out, columns=["code", "name", "price", "pct", "qty", "rank"])

    def minute_bars(self, code: str, date) -> pd.DataFrame:
        """그날 1분봉 (ka10080). time = 'HH:MM'"""
        d = ymd(date)
        rows = self.c.call("/api/dostk/chart", "ka10080", {"stk_cd": code, "tic_scope": "1", "upd_stkpc_tp": "1"},
                           max_pages=10, stop=lambda pg: str(pg[-1].get("cntr_tm", "99999999"))[:8] < d)
        out = []
        for r in rows:
            tm = str(r.get("cntr_tm") or "")
            if len(tm) >= 12:
                if tm[:8] != d:
                    continue
                hhmm = f"{tm[8:10]}:{tm[10:12]}"
            elif len(tm) >= 4:
                hhmm = f"{tm[:2]}:{tm[2:4]}"
            else:
                continue
            out.append({"time": hhmm, "open": abs(_num(r.get("open_pric")) or 0),
                        "high": abs(_num(r.get("high_pric")) or 0), "low": abs(_num(r.get("low_pric")) or 0),
                        "close": abs(_num(r.get("cur_prc")) or 0), "volume": int(_num(r.get("trde_qty")) or 0)})
        return pd.DataFrame(out, columns=["time", "open", "high", "low", "close", "volume"]).drop_duplicates("time")

    def stock_themes(self, code: str) -> list[str]:
        """종목이 속한 키움 테마 이름들 (ka90001, 종목검색)"""
        rows = self.c.call("/api/dostk/thme", "ka90001",
                           {"qry_tp": "2", "stk_cd": code, "date_tp": "1", "thema_nm": "", "flu_pl_amt_tp": "3",
                            "stex_tp": "1"}, max_pages=2)
        return list(dict.fromkeys((r.get("thema_nm") or "").strip() for r in rows if r.get("thema_nm")))

    def theme_groups(self) -> list[tuple[str, str, int]]:
        """키움 테마 전체 목록 [(테마그룹코드, 테마명, 종목수)] (ka90001 전체검색)"""
        rows = self.c.call("/api/dostk/thme", "ka90001",
                           {"qry_tp": "0", "stk_cd": "", "date_tp": "1", "thema_nm": "", "flu_pl_amt_tp": "1",
                            "stex_tp": "1"}, max_pages=30)
        out: dict[str, tuple[str, str, int]] = {}
        for r in rows:
            cd, nm = str(r.get("thema_grp_cd") or "").strip(), (r.get("thema_nm") or "").strip()
            if cd and nm:
                out[cd] = (cd, nm, int(_num(r.get("stk_num")) or 0))
        return list(out.values())

    def theme_members(self, grp_cd: str) -> list[tuple[str, str]]:
        """한 테마의 구성 종목 [(코드, 종목명)] (ka90002)"""
        rows = self.c.call("/api/dostk/thme", "ka90002", {"date_tp": "1", "thema_grp_cd": grp_cd, "stex_tp": "1"},
                           max_pages=5)
        return [(_code(r.get("stk_cd", "")), (r.get("stk_nm") or "").strip()) for r in rows if r.get("stk_cd")]

    def theme_map(self, progress=None) -> dict[str, list[tuple[str, str]]]:
        """{테마명: [(코드, 종목명)]} — 전체 테마의 구성 종목. 종목별 테마 조회(ka90001 종목검색)는
        대표 종목 몇 개만 찾아 주는 것으로 보여(심텍·티엘비·라온시큐어 등이 빈 목록) 이 방식으로 받는다."""
        groups = self.theme_groups()
        out: dict[str, list[tuple[str, str]]] = {}
        for i, (cd, nm, _) in enumerate(groups, 1):
            try:
                out.setdefault(nm, []).extend(self.theme_members(cd))
            except KiwoomError as e:
                print(f"[warn] 테마 구성 종목 실패 {nm}: {str(e)[:80]}")
            if progress:
                progress(i, len(groups))
        return out

    def index_quotes(self) -> dict[str, tuple[float, float | None]]:
        """코스피·코스닥 종합지수 {이름: (지수, 전일 대비 %)} (ka20001 업종현재가, 코스피 0/001 · 코스닥 1/101)"""
        out = {}
        for name, mk, cd in (("KOSPI", "0", "001"), ("KOSDAQ", "1", "101")):
            d = self.c.call_one("/api/dostk/sect", "ka20001", {"mrkt_tp": mk, "inds_cd": cd})
            price = abs(_num(d.get("cur_prc")) or 0)
            pct = _num(d.get("flu_rt"))
            if pct is None:            # 등락률 칸이 없으면 전일 대비로 계산 (부호: pred_pre, 또는 4·5 = 하한·하락)
                diff = _num(d.get("pred_pre"))
                if diff is not None and price:
                    if str(d.get("pred_pre_sig") or "") in ("4", "5") and diff > 0:
                        diff = -diff
                    pct = round(diff / (price - diff) * 100, 2) if price != diff else None
            if price:
                out[name] = (price, pct)
        return out

    def market_rank(self, n: int = 300) -> dict[str, int]:
        rows = self.c.call("/api/dostk/rkinfo", "ka10032", {"mrkt_tp": "000", "mang_stk_incls": "1", "stex_tp": "1"},
                           max_pages=10, stop=_enough(n))
        return {_code(r.get("stk_cd", "")): int(_num(r.get("now_rank")) or i) for i, r in enumerate(rows[:n], 1)}

    @staticmethod
    def _value(r) -> float:
        """거래대금(원). 키움 순위의 trde_prica 단위(백만원/원)를 종가×거래량과 비교해 판별."""
        raw = _num(r.get("trde_prica")) or 0
        approx = abs(_num(r.get("cur_prc")) or 0) * (_num(r.get("now_trde_qty") or r.get("trde_qty")) or 0)
        if approx <= 0:
            return raw * 1e6
        for unit in (1e6, 1, 1e3, 1e8):
            if 0.3 < raw * unit / approx < 3:
                return raw * unit
        return approx

    # ---------------- 일봉
    def ohlcv(self, code, start, end):
        start, end = to_date(start), to_date(end)
        rows = self.c.call("/api/dostk/chart", "ka10081", {"stk_cd": code, "base_dt": ymd(end), "upd_stkpc_tp": "1"},
                           max_pages=10, stop=lambda pg: str(pg[-1].get("dt", "99999999")) < ymd(start))
        recs = []
        for r in rows:
            if not r.get("dt"):
                continue
            recs.append((pd.Timestamp(r["dt"]), abs(_num(r.get("open_pric")) or 0), abs(_num(r.get("high_pric")) or 0),
                         abs(_num(r.get("low_pric")) or 0), abs(_num(r.get("cur_prc")) or 0),
                         int(_num(r.get("trde_qty")) or 0)))
        df = pd.DataFrame(recs, columns=["date", "open", "high", "low", "close", "volume"]).drop_duplicates("date")
        df = df.set_index("date").sort_index()
        return df.loc[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]


def check(cfg) -> None:
    """연결 점검: 토큰 → 거래대금 상위 5 → 삼성전자 일봉 5개."""
    src = KiwoomSource(cfg)
    print(f"서버: {src.c.base}")
    src.c.token()
    print("① 토큰 발급 OK")
    rows = src.c.call("/api/dostk/rkinfo", "ka10032", {"mrkt_tp": "000", "mang_stk_incls": "1", "stex_tp": "1"})
    print(f"② 거래대금 상위 OK ({len(rows)}건). 상위 5:")
    for r in rows[:5]:
        print(f"   {r.get('stk_nm')}({_code(r.get('stk_cd', ''))}) {r.get('flu_rt')}% "
              f"거래대금≈{KiwoomSource._value(r) / 1e8:,.0f}억 (원본 trde_prica={r.get('trde_prica')})")
    df = src.ohlcv("005930", dt.date.today() - dt.timedelta(days=14), dt.date.today())
    print(f"③ 일봉 OK (삼성전자 {len(df)}일)")
    print(df.tail(5).to_string())
