from __future__ import annotations

import copy
import datetime as dt
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULTS = {
    "mode": "full",
    "challenge_start": None,
    "data_dir": "data",
    "markets": ["KOSPI", "KOSDAQ"],
    "filters": {"upper_limit_pct": 29.5, "volume_min": 10_000_000, "value_min_eok": 100, "hot_pct_min": 10.0},
    "themes": {},
    "excel": True,
    "focus_sectors": {},
    "sources": {"prices": "auto", "news": ["google", "naver"]},
    "keys": {"dart": "", "naver_client_id": "", "naver_client_secret": "",
             "krx_id": "", "krx_pw": "", "kiwoom_appkey": "", "kiwoom_secretkey": "",
             "kiwoom_mock_appkey": "", "kiwoom_mock_secretkey": ""},     # 모의투자 주문용 (trade.mode: mock)
    "kiwoom": {"mock": False},
    "watch": {"interval_min": 5, "start": "09:00", "end": "15:30",
              "groups": {
                  # ① 5분마다 그 시각의 전체 시장 거래대금 상위 100
                  # 매수 = 5분 동안 거래대금 순위 상승 + 5분 전 가격 대비 +1.5% 상승 (ETF 포함 100개 전부)
                  "live": {"enabled": True, "label": "①거래대금상위", "top_n": 100, "fetch_n": 200,
                           "exclude_etf": False, "exclude_etf_signals": True,
                           "pct_mode": "ret", "pct_delta": 1.5, "value_delta_eok": 0},
                  # (사용 안 함) 장 시작 직전 예상체결 등락률 상위 — enabled: true 로 다시 켤 수 있음
                  "expected": {"enabled": False, "label": "③예상체결", "top_n": 100,
                               "pick_times": ["08:55", "08:59"], "min_qty": 1000, "min_price": 1000,
                               "exclude_pref_spac": True},
                  # ② 최근 N거래일 거래대금 상위 + 급등 이력
                  "history": {"enabled": True, "label": "②거래대금이력", "lookback_days": 10, "top_n": 100,
                              "min_pct": 15.0, "exclude_etf": True},
                  # ④ 길목 감시 (alley.py): 단골 종목이 자주 드나든 지지 가격대에서 기다림 (TJR2세: 아는 가격대에서만)
                  "alley": {"enabled": True, "label": "④길목", "lookback_days": 20, "min_signal_days": 3,
                            "include_history": True, "max_stocks": 20, "level_days": 60, "band_pct": 1.0,
                            "min_touches": 3, "zone_pct": 1.0, "break_pct": 1.5, "stop_below_pct": 2.0,
                            "min_room_pct": 1.5, "bounce_pct": 0.5, "min_value_eok": 1.0,
                            "first_entry": "09:10", "last_entry": "14:30",
                            # 시장꺾임·지수꺾임 뒤에는 상승비율이 그날 최저보다 10%p 이상 회복해야 매수 후보 (아니면 보류)
                            "need_market_recover": True, "market_recover_pts": 10.0,
                            # 시장약세(상승비율 ≤ tags.market_weak_pct 40%) 면 보류, 그보다 오르면 다시 봄
                            "hold_on_weak_market": True,
                            # 매도소진→재유입 표시: 직전 30분(6회) 중 최소 5분 대금 ≤ 그날 평균 × 0.5, 지금 ≥ 그 최소 × 2.5 & 5억↑
                            "exhaust_window": 6, "exhaust_dry_ratio": 0.5, "exhaust_spike_ratio": 2.5,
                            "exhaust_min_spike_eok": 5.0,
                            # 털고회복 표시: 매수 직전 20분 안 1분봉 저가가 길목 -0.2%~-3% 를 찍고 5분 안에 종가로 길목 회복,
                            # 그 사이 1분 거래량 ≥ 그 전 30분 중간값 × 2 (shake_live = 장중 매수·보류 때 1분봉을 받아 바로 표시)
                            "shake_window_min": 20, "shake_min_pct": 0.2, "shake_max_pct": 3.0,
                            "shake_recover_min": 5, "shake_volume_ratio": 2.0, "shake_live": True,
                            # 직접 지정 골목 {종목코드: [가격, ...] 또는 [{price, stop, target}, ...]}
                            "manual": {}},
              },
              "extra_codes": [],
              "value_delta_eok": 5.0, "pct_delta": 1.5,
              "rank_basis": "watchlist", "rank_up_min": 1, "buy_rule": "both",
              "cash": 10_000_000, "buy_ratio": 0.2, "sizing": "fixed", "beep": True,
              "exit": {"take_profit_pct": 3.0, "stop_loss_pct": 3.0, "end_time": "15:20",
                       "trail_pcts": [3.0, 5.0], "half_take_pct": 3.0, "half_trail_pct": 5.0,
                       "confirm_min": 10, "confirm_drop_pct": 1.0, "confirm_trail_pct": 3.0,
                       "hold_stop_pct": 3.0},      # -3% 손절 + 종가 보유
              "exclude_new_listing": True,     # 상장 첫날 종목은 신호 제외
              # 가격대 분석 (저녁에 신호 종목 일봉으로 위 저항·아래 지지·손익비 계산, 표시만)
              "levels": {"lookback_days": 60, "near_pct": 3.0, "surge_pct": 15.0, "surge_lookback_days": 20,
                         "profile_bins": 40, "profile_ratio": 1.5, "room_big_pct": 10.0, "same_price_pct": 0.5,
                         "price_limit_pct": 30.0},
              # 신호 표시: 테마동반 = 15분 안에 같은 테마 3종목 이상(계열사는 1개로) 신호 / 급락반등 = 전일 대비 -10% 이하
              "tags": {"theme_window_min": 15, "theme_min_stocks": 3, "crash_pct": -10.0,
                       "rs_min_pct": 4.0, "rs_max_pct": 15.0,      # 상대강도 = 신호 때 전일 대비 +4~+15%
                       "weak_min_pct": 0.0, "weak_max_pct": 4.0,    # 약한상승 = 신호 때 0~+4% 미만
                       "prev_surge_pct": 15.0, "prev_surge_top_n": 100,  # 전일급등 = 전 거래일 100위 안 +15%↑
                       # 시장강세 / 시장약세 = 신호 때 상위 100(ETF 제외) 중 상승 종목 85%↑ / 40%↓ (20종목 미만이면 계산 안 함)
                       # (11-30·12-01: 85%↑ 종가 플러스 62% / 75~85% 31% → 70% 는 너무 낮아 85% 로)
                       "market_strong_pct": 85.0, "market_weak_pct": 40.0, "market_min_stocks": 20,
                       # 시장꺾임 = 상승비율이 그날 고점보다 10%p↓ / 지수꺾임 = 코스닥이 그날 고점보다 1%p↓
                       "market_drop_pts": 10.0, "index_drop_pct": 1.0,
                       "upper_limit_pct": 29.5},        # 상한가 = 신호 때 +29.5% 이상 (살 수 없음 → 매수 신호·성과에서 뺌)
              "exclude_upper_limit": True,
              "record_index": True},   # 5분마다 코스피·코스닥 지수 기록 (키움 ka20001)
    # 규칙 E 자동매매 (trade.py) — 기본 꺼짐. mode: dry 연습(주문 안 보냄) → mock 키움 모의투자 → real 실계좌
    "trade": {"enabled": False, "mode": "dry", "amount": 500_000, "max_trades": 2, "stop_pct": 3.0,
              "check_sec": 10, "buy_until": "15:00", "sell_time": "15:20", "close_time": "15:30",
              "max_loss_total": 100_000, "exchange": "KRX", "fill_wait_min": 5, "resend_min": 3, "cost_pct": 0.25},
    "morning": {"queries": ["특징주", "상한가", "공급계약", "수주"], "min_score": 2},
    "track": {"horizons": [1, 3, 5], "hit_pct": 3.0},
    "paper": {"enabled": True, "take_profit_pct": 3.0, "stop_loss_pct": 3.0, "max_per_day": 1},
}

ENV_KEYS = {
    "dart": "DART_API_KEY",
    "naver_client_id": "NAVER_CLIENT_ID",
    "naver_client_secret": "NAVER_CLIENT_SECRET",
    "krx_id": "KRX_ID",
    "krx_pw": "KRX_PW",
    "kiwoom_appkey": "KIWOOM_APPKEY",
    "kiwoom_secretkey": "KIWOOM_SECRETKEY",
    "kiwoom_mock_appkey": "KIWOOM_MOCK_APPKEY",
    "kiwoom_mock_secretkey": "KIWOOM_MOCK_SECRETKEY",
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


@dataclass
class Config:
    raw: dict
    root: Path
    today: dt.date = field(default_factory=dt.date.today)

    @classmethod
    def load(cls, path: str | os.PathLike | None = None, overrides: dict | None = None) -> "Config":
        raw: dict = {}
        root = Path.cwd()
        if path is None:
            for cand in ("config.yaml", "config.example.yaml"):
                if Path(cand).exists():
                    path = cand
                    break
        if path is not None:
            p = Path(path)
            root = p.resolve().parent
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        merged = _merge(DEFAULTS, raw)
        merged = _merge(merged, overrides or {})
        for k, env in ENV_KEYS.items():
            if os.getenv(env):
                merged["keys"][k] = os.environ[env]
        # 복사·붙여넣기 때 섞인 앞뒤 공백/줄바꿈 제거
        merged["keys"] = {k: (str(v).strip() if v is not None else "") for k, v in merged["keys"].items()}
        # pykrx 는 KRX_ID / KRX_PW 환경변수로 로그인한다
        if merged["keys"].get("krx_id") and not os.getenv("KRX_ID"):
            os.environ["KRX_ID"] = merged["keys"]["krx_id"]
            os.environ["KRX_PW"] = merged["keys"].get("krx_pw", "")
        return cls(raw=merged, root=root)

    def __getitem__(self, key):
        return self.raw[key]

    def get(self, key, default=None):
        return self.raw.get(key, default)

    @property
    def data_dir(self) -> Path:
        d = Path(self.raw["data_dir"])
        if not d.is_absolute():
            d = self.root / d
        d.mkdir(parents=True, exist_ok=True)
        return d

    def sub(self, name: str) -> Path:
        p = self.data_dir / name
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def key(self) -> dict:
        return self.raw["keys"]
