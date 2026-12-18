from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS stocks (
    code TEXT PRIMARY KEY, name TEXT, market TEXT, sector TEXT,
    marcap INTEGER, major_holder_pct REAL, homepage TEXT,
    first_seen TEXT, last_seen TEXT, updated TEXT
);
CREATE TABLE IF NOT EXISTS events (            -- 상한가 / 천만주 기록 (복습)
    date TEXT, code TEXT, type TEXT, close REAL, change_pct REAL,
    volume INTEGER, value INTEGER, marcap INTEGER, reason TEXT, keywords TEXT,
    focus TEXT, PRIMARY KEY (date, code, type)
);
CREATE TABLE IF NOT EXISTS news (
    code TEXT, date TEXT, title TEXT, link TEXT, source TEXT,
    PRIMARY KEY (code, link)
);
CREATE TABLE IF NOT EXISTS keywords (
    code TEXT, keyword TEXT, count INTEGER, PRIMARY KEY (code, keyword)
);
CREATE TABLE IF NOT EXISTS relations (          -- 기사에 함께 등장한 종목 (예: 에스엠랩 ↔ DSC인베스트먼트)
    code_a TEXT, code_b TEXT, count INTEGER, PRIMARY KEY (code_a, code_b)
);
CREATE TABLE IF NOT EXISTS disclosures (
    code TEXT, date TEXT, title TEXT, rcept_no TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS financials (
    code TEXT, year INTEGER, revenue INTEGER, op_income INTEGER, net_income INTEGER,
    PRIMARY KEY (code, year)
);
CREATE TABLE IF NOT EXISTS headlines (          -- 새벽 예습에서 읽은 뉴스
    date TEXT, title TEXT, link TEXT, source TEXT, PRIMARY KEY (date, link)
);
CREATE TABLE IF NOT EXISTS signals (            -- 지식 → 시그널 → 추정
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT, code TEXT, score REAL, basis TEXT, headline TEXT, link TEXT,
    estimate TEXT, base_close REAL, ret_json TEXT, max_ret REAL,
    hit INTEGER, status TEXT DEFAULT 'open',
    UNIQUE (date, code)
);
CREATE TABLE IF NOT EXISTS theme_daily (        -- 날짜별 테마 구성 (테마 형성·확산 추적)
    date TEXT, theme TEXT, code TEXT, change_pct REAL, value INTEGER, is_leader INTEGER,
    PRIMARY KEY (date, theme, code)
);
CREATE TABLE IF NOT EXISTS value_rank_daily (   -- 날짜별 거래대금 상위 100 (5분 감시 대상 선정용)
    date TEXT, code TEXT, name TEXT, rank INTEGER, value REAL, change_pct REAL, close REAL,
    PRIMARY KEY (date, code)
);
CREATE TABLE IF NOT EXISTS watch_ticks (        -- 5분 감시 스냅샷
    date TEXT, time TEXT, code TEXT, name TEXT, price REAL, pct REAL, value REAL, strength REAL,
    wl_rank INTEGER, mk_rank INTEGER, d_value REAL, d_pct REAL, d_strength REAL, per_won REAL,
    rank_prev INTEGER, rank_up INTEGER, red INTEGER, buy INTEGER,
    PRIMARY KEY (date, time, code)
);
CREATE TABLE IF NOT EXISTS watch_signals (
    date TEXT, time TEXT, code TEXT, name TEXT, kind TEXT, price REAL, pct REAL, d_value REAL, d_pct REAL,
    rank_prev INTEGER, rank_now INTEGER, qty INTEGER, amount REAL, cash_left REAL,
    PRIMARY KEY (date, time, code, kind)
);
CREATE TABLE IF NOT EXISTS watch_universe (     -- 그룹별 그날 감시 종목
    date TEXT, grp TEXT, code TEXT, name TEXT, rank INTEGER, reason TEXT, picked_at TEXT,
    PRIMARY KEY (date, grp, code)
);
CREATE TABLE IF NOT EXISTS watch_ticks2 (
    date TEXT, time TEXT, grp TEXT, code TEXT, name TEXT, price REAL, pct REAL, value REAL, strength REAL,
    wl_rank INTEGER, mk_rank INTEGER, d_value REAL, d_pct REAL, d_strength REAL, per_won REAL,
    rank_prev INTEGER, rank_up INTEGER, red INTEGER, buy INTEGER,
    PRIMARY KEY (date, time, grp, code)
);
CREATE TABLE IF NOT EXISTS watch_signals2 (
    date TEXT, time TEXT, grp TEXT, code TEXT, name TEXT, kind TEXT, price REAL, pct REAL, d_value REAL,
    d_pct REAL, rank_prev INTEGER, rank_now INTEGER, qty INTEGER, amount REAL, cash_left REAL,
    PRIMARY KEY (date, time, grp, code, kind)
);
CREATE TABLE IF NOT EXISTS watch_outcomes (     -- 매수 신호 이후 성과 (그룹 비교용)
    date TEXT, grp TEXT, time TEXT, code TEXT, name TEXT, entry REAL, qty INTEGER,
    r30 REAL, r60 REAL, rclose REAL, rmax REAL,
    PRIMARY KEY (date, grp, time, code)
);
CREATE TABLE IF NOT EXISTS minute_bars (        -- 매수 신호 종목의 1분봉 (저녁에 받아 신호 후 움직임 계산)
    date TEXT, code TEXT, time TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER,
    PRIMARY KEY (date, code, time)
);
CREATE TABLE IF NOT EXISTS stock_themes (       -- 종목이 속한 테마 (키움 종목별 테마 조회, 7일 캐시)
    code TEXT PRIMARY KEY, themes TEXT, updated TEXT
);
CREATE TABLE IF NOT EXISTS daily_bars (         -- 매수 신호 종목의 일봉 (가격대 분석: 저항·지지·매물대)
    code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER,
    PRIMARY KEY (code, date)
);
CREATE TABLE IF NOT EXISTS market_tick (        -- 5분마다 시장 흐름: 거래대금 상위 100 상승비율, 코스피·코스닥 지수
    date TEXT, time TEXT, breadth REAL, kospi REAL, kospi_pct REAL, kosdaq REAL, kosdaq_pct REAL,
    PRIMARY KEY (date, time)
);
CREATE TABLE IF NOT EXISTS alley_levels (       -- ④ 길목 감시: 그날 단골 종목의 길목 가격 (받친 횟수)
    date TEXT, code TEXT, name TEXT, price REAL, kind TEXT, touches INTEGER, why TEXT,
    PRIMARY KEY (date, code, price)
);
CREATE TABLE IF NOT EXISTS daily_fetch (        -- 일봉을 어느 기간까지 받아 두었나 (상장 직후처럼 일봉이 짧아도 다시 안 받게)
    code TEXT PRIMARY KEY, start TEXT, end TEXT
);
CREATE TABLE IF NOT EXISTS theme_members (      -- 키움 전체 테마의 구성 종목 (ka90001 전체 + ka90002, 주 1회)
    theme TEXT, code TEXT, name TEXT, updated TEXT,
    PRIMARY KEY (theme, code)
);
CREATE TABLE IF NOT EXISTS e_picks (            -- 규칙 E 실시간 선택: 그날 1·2번째 (★E 표시, 자동매매)
    date TEXT, time TEXT, seq INTEGER, code TEXT, name TEXT, rule TEXT, grp TEXT, price REAL, d_value REAL,
    PRIMARY KEY (date, code)
);
CREATE TABLE IF NOT EXISTS auto_trades (        -- 자동매매 기록 (mode: dry 연습 / mock 모의투자 / real 실계좌)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT, mode TEXT, rule TEXT, code TEXT, name TEXT, grp TEXT, sig_time TEXT, sig_price REAL,
    ord_qty INTEGER, qty INTEGER, buy_ord TEXT, buy_at TEXT, filled_at TEXT, buy_price REAL, stop_price REAL,
    sell_ord TEXT, sell_reason TEXT, sell_sent TEXT, sell_hint REAL, sell_at TEXT, sell_price REAL,
    pnl REAL, pnl_pct REAL, status TEXT, note TEXT,
    UNIQUE (date, mode, code)
);
CREATE TABLE IF NOT EXISTS paper_trades (       -- Day 71~ 소액 매매 (모의)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT, code TEXT, stage TEXT, qty INTEGER, entry REAL, exit REAL,
    exit_reason TEXT, pnl REAL, pnl_pct REAL, signal_id INTEGER,
    UNIQUE (date, code)
);
"""


def connect(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    for table, col in (("watch_ticks2", "d_ret REAL"), ("watch_signals2", "d_ret REAL"),   # 이전 DB 이어 쓰기
                       ("watch_signals2", "tags TEXT"), ("watch_outcomes", "tags TEXT"),
                       ("watch_signals2", "breadth REAL"), ("watch_outcomes", "breadth REAL"),   # 시장 상승비율(%)
                       # 가격대: 위 저항까지 % / 위 저항 / 아래 지지까지 % / 아래 지지 / 손익비 / 위치
                       ("watch_outcomes", "lv_up REAL"), ("watch_outcomes", "lv_res TEXT"),
                       ("watch_outcomes", "lv_dn REAL"), ("watch_outcomes", "lv_sup TEXT"),
                       ("watch_outcomes", "lv_rr REAL"), ("watch_outcomes", "lv_pos TEXT"),
                       ("watch_outcomes", "lv_dayhi REAL"),         # 당일 신호 전 고점까지 %
                       ("watch_outcomes", "kq REAL"), ("watch_outcomes", "kp REAL"),    # 신호 때 코스닥·코스피 %
                       # ④ 길목 매수 후보: 길목 가격 / 손절가(길목 -2%) / 목표가(위쪽 일봉 저항)
                       ("watch_outcomes", "alley_level REAL"), ("watch_outcomes", "alley_stop REAL"),
                       ("watch_outcomes", "alley_target REAL")):
        if col.split()[0] not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
    return con
