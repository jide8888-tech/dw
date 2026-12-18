import datetime as dt
import io

import pandas as pd

from stock100 import analyze, challenge
from stock100.__main__ import App
from stock100.config import Config
from stock100.sources.news import Article
from stock100.sources.prices import NaverSource
from stock100 import preview


def test_keywords_and_reason():
    titles = ["[특징주] 에스엠랩, 폭스바겐과 배터리 합작사 설립에 상한가",
              "에스엠랩 세계 최초 니켈 기술 구현… DSC인베스트먼트 급등"]
    kws = [k for k, _ in analyze.keywords(titles, exclude={"에스엠랩"})]
    assert "폭스바겐" in kws and "상한가" not in kws and "상한" not in kws
    assert analyze.reason("에스엠랩", titles).startswith("[특징주]")


def test_stage_sizes():
    cfg = Config.load(None, {"mode": "challenge", "challenge_start": "2026-01-01"})
    s = challenge.current(cfg, dt.date(2026, 1, 1) + dt.timedelta(days=74))
    assert s.day == 75 and s.position_size(50_000) == 1
    s = challenge.current(cfg, dt.date(2026, 1, 1) + dt.timedelta(days=87))
    assert s.position_size(10_000) == 100
    s = challenge.current(cfg, dt.date(2026, 1, 1) + dt.timedelta(days=95))
    assert s.position_size(10_000) == 500
    assert "preview" not in challenge.current(cfg, dt.date(2026, 1, 20)).features


def test_naver_table_parse():
    html = """<table><tr><th>N</th><th>종목명</th><th>현재가</th><th>전일비</th><th>등락률</th>
    <th>거래량</th><th>거래대금</th><th>시가총액</th></tr>
    <tr><td>1</td><td><a href="/item/main.naver?code=053610" class="tltle">프로텍</a></td>
    <td>27,400</td><td>6,300</td><td>+29.86%</td><td>12,345,678</td><td>330,000</td><td>3,003</td></tr></table>"""
    src = NaverSource()
    names = dict((n, c) for c, n in src.LINK.findall(html))
    t = pd.read_html(io.StringIO(html))[0]
    out = src._norm(t, names, "KOSDAQ")
    r = out.iloc[0]
    assert r.code == "053610" and r.close == 27400 and abs(r.change_pct - 29.86) < 1e-6
    assert r.volume == 12345678 and r.marcap == 3003e8


def test_demo_end_to_end(tmp_path):
    cfg = Config.load(None, {"sources": {"prices": "demo"}, "data_dir": str(tmp_path), "mode": "full",
                             "filters": {"volume_min": 3_000_000}})
    app = App(cfg)
    days = app.src.trading_days(dt.date.today(), 25)
    for d in days:
        app.morning(d, quiet=True)
        app.evening(d, quiet=True)
    assert app.con.execute("SELECT COUNT(*) FROM events").fetchone()[0] > 0
    assert app.con.execute("SELECT COUNT(*) FROM signals WHERE status='closed'").fetchone()[0] > 0
    assert app.con.execute("SELECT COUNT(*) FROM paper_trades").fetchone()[0] > 0
    assert list((tmp_path / "notes").glob("053610_*.md"))
    assert list((tmp_path / "reports").glob("*_morning.md"))
    # 연관 종목 시그널: 삼성전자 뉴스 → 프로텍
    heads = [Article("삼성전자, 차세대 HBM 패키징 투자 확대", "x", "")]
    sc = {s["code"]: s for s in preview.score_headlines(app.con, heads, cfg["focus_sectors"])}
    assert "053610" in sc and "연관" in sc["053610"]["basis"][0] + "".join(sc["053610"]["basis"])


def test_theme_assign_and_excel(tmp_path, monkeypatch):
    from stock100 import excel, theme
    monkeypatch.chdir(tmp_path)           # config.example.yaml 의 사용자 테마 영향 제거
    cfg = Config.load(None, {"data_dir": str(tmp_path)})
    mk = lambda code, name, pct, titles, kws: {  # noqa: E731
        "code": code, "name": name, "market": "KOSDAQ", "types": "대금상위", "close": 1000, "change_pct": pct,
        "volume": 1, "value": 300e8, "marcap": 1e11, "reason": titles[0], "keywords": kws, "focus": [],
        "is_hot": True, "repeat": [], "repeat_n": 0,
        "articles": [{"title": t, "link": "https://x/" + code, "date": "2026-10-30", "source": "s"} for t in titles]}
    items = [mk("1", "가", 29.9, ["가, 휴머노이드 로봇 공개"], ["휴머노이드"]),
             mk("2", "나", 15.0, ["나, 로봇 부품 공급"], ["부품"]),
             mk("3", "다", 20.0, ["다, 양자암호 칩 개발"], ["양자암호", "칩"]),
             mk("4", "라", 12.0, ["라, 양자암호 통신 수주"], ["양자암호", "통신"]),
             mk("5", "마", 11.0, ["마, 최대주주 변경"], ["최대주주"])]
    con = __import__("stock100.db", fromlist=["connect"]).connect(tmp_path / "kb.sqlite")
    res = theme.build(cfg, con, {"date": "2026-10-30", "items": items})
    by = {t["theme"]: t for t in res["themes"]}
    assert by["로봇"]["n"] == 2 and by["로봇"]["leader"]["name"] == "가"
    assert by["로봇"]["status"] == "신규 형성"
    assert "#양자암호" in by and by["#양자암호"]["n"] == 2       # 사전에 없던 테마를 공통 키워드로 포착
    assert by["개별 이슈"]["n"] == 1
    p = excel.write(cfg, res, tmp_path / "t.xlsx")
    import openpyxl
    wb = openpyxl.load_workbook(p)
    assert wb.sheetnames == ["테마요약", "종목상세", "뉴스", "테마흐름(20일)", "기준"]
    assert wb["종목상세"].max_row == 6
    # 다음 날 로봇 종목 3개 → 확산
    items2 = [mk(c, n, 20, ["로봇 수혜 " + n], ["로봇"]) for c, n in (("1", "가"), ("2", "나"), ("6", "바"))]
    res2 = theme.build(cfg, con, {"date": "2026-10-31", "items": items2})
    assert res2["themes"][0]["status"] == "확산" and res2["themes"][0]["streak"] == 2


def test_kiwoom_source_with_fake_server(tmp_path, monkeypatch):
    """키움 서버 대신 가짜 응답으로 토큰·연속조회·단위 판별·필터를 검증."""
    import json as _json
    from stock100.sources import kiwoom as kw

    class R:
        def __init__(self, data, headers=None, status=200):
            self._d, self.headers, self.status_code = data, headers or {}, status
            self.content = _json.dumps(data).encode()
            self.text = self.content.decode()

        def json(self):
            return self._d

    calls = []
    today = dt.date.today().strftime("%Y%m%d")

    def fake_post(self, url, headers=None, json=None, timeout=None):
        calls.append((url, (headers or {}).get("api-id"), (headers or {}).get("cont-yn")))
        if url.endswith("/oauth2/token"):
            return R({"token": "T", "expires_dt": "29991231235959", "return_code": 0})
        api = headers["api-id"]
        if api == "ka10032":   # 거래대금 상위 (백만원 단위) — 2페이지
            if headers["cont-yn"] == "N":
                return R({"trde_prica_upper": [
                    {"stk_cd": "053610", "stk_nm": "프로텍", "cur_prc": "+27400", "flu_rt": "+29.86",
                     "now_trde_qty": "2000000", "trde_prica": "54800"}], "return_code": 0},
                    {"cont-yn": "Y", "next-key": "k1"})
            return R({"trde_prica_upper": [
                {"stk_cd": "A005930", "stk_nm": "삼성전자", "cur_prc": "-70000", "flu_rt": "-1.20",
                 "now_trde_qty": "100000", "trde_prica": "7000"}], "return_code": 0})
        if api == "ka10027":
            return R({"pred_pre_flu_rt_upper": [
                {"stk_cd": "111111", "stk_nm": "작은종목", "cur_prc": "+1000", "flu_rt": "+15.00",
                 "now_trde_qty": "500000"}], "return_code": 0})
        if api == "ka10030":
            return R({"tdy_trde_qty_upper": [
                {"stk_cd": "222222", "stk_nm": "대량종목", "cur_prc": "+500", "flu_rt": "+1.00",
                 "trde_qty": "25000000"}], "return_code": 0})
        if api == "ka10099":
            return R({"list": [{"code": "053610", "name": "프로텍", "listCount": "0000000011000000"}],
                      "return_code": 0})
        if api == "ka10081":
            return R({"stk_dt_pole_chart_qry": [
                {"dt": today, "open_pric": "+100", "high_pric": "+110", "low_pric": "-95", "cur_prc": "+105",
                 "trde_qty": "1000"}], "return_code": 0})
        if api == "ka20001":   # 업종(지수) 현재가 — 코스닥은 등락률 칸, 코스피는 전일 대비만
            if json["inds_cd"] == "101":
                return R({"cur_prc": "-850.12", "flu_rt": "-1.25", "return_code": 0})
            return R({"cur_prc": "+2650.5", "pred_pre": "+15.5", "pred_pre_sig": "2", "return_code": 0})
        if api == "ka90001":   # 테마 전체 목록 — 2페이지
            assert json["qry_tp"] == "0"
            if headers["cont-yn"] == "N":
                return R({"thema_grp": [{"thema_grp_cd": "100", "thema_nm": "PCB(인쇄회로기판)", "stk_num": "2"}],
                          "return_code": 0}, {"cont-yn": "Y", "next-key": "t1"})
            return R({"thema_grp": [{"thema_grp_cd": "200", "thema_nm": "보안_인터넷", "stk_num": "1"}],
                      "return_code": 0})
        if api == "ka90002":
            mem = {"100": [("A356860", "티엘비"), ("222800", "심텍")], "200": [("042510", "라온시큐어")]}
            return R({"flu_rt": "+1.0", "thema_comp_stk": [{"stk_cd": c, "stk_nm": n} for c, n in
                                                           mem[json["thema_grp_cd"]]], "return_code": 0})
        raise AssertionError(api)

    monkeypatch.setattr(kw.requests.Session, "post", fake_post)
    monkeypatch.setattr(kw.time, "sleep", lambda s: None)
    monkeypatch.chdir(tmp_path)
    cfg = Config.load(None, {"data_dir": str(tmp_path), "markets": ["KOSDAQ"],
                             "keys": {"kiwoom_appkey": "AAAAAAAA", "kiwoom_secretkey": "S"}})
    src = kw.KiwoomSource(cfg)
    df = src.movers(dt.date.today(), cfg["filters"]).set_index("code")
    assert set(df.index) == {"053610", "222222"}             # 삼성전자(하락)·작은종목(대금 미달) 제외
    p = df.loc["053610"]
    assert p.value == 54800e6 and p.is_hot and p.is_upper and p.marcap == 27400 * 11_000_000
    assert df.loc["222222"].is_volume and not df.loc["222222"].is_hot
    assert ("https://api.kiwoom.com/api/dostk/rkinfo", "ka10032", "Y") in calls   # 연속조회
    o = src.ohlcv("053610", dt.date.today() - dt.timedelta(days=3), dt.date.today())
    assert o.iloc[-1].low == 95 and o.iloc[-1].close == 105
    n_token = sum(1 for c in calls if c[0].endswith("/oauth2/token"))
    kw.KiwoomSource(cfg).c.token()                            # 캐시된 토큰 재사용
    assert sum(1 for c in calls if c[0].endswith("/oauth2/token")) == n_token == 1
    assert src.index_quotes() == {"KOSPI": (2650.5, 0.59), "KOSDAQ": (850.12, -1.25)}
    assert src.theme_map() == {"PCB(인쇄회로기판)": [("356860", "티엘비"), ("222800", "심텍")],
                               "보안_인터넷": [("042510", "라온시큐어")]}


def _watch_env(tmp_path, monkeypatch, over=None):
    from stock100.db import connect
    monkeypatch.chdir(tmp_path)
    cfg = Config.load(None, {"data_dir": str(tmp_path), **(over or {})})
    return cfg, connect(tmp_path / "kb.sqlite")


def test_watch_history_universe(tmp_path, monkeypatch):
    """② 최근 10거래일 거래대금 100위 이내 + 15% 이상 (+extra_codes), 판다스 경고 없음"""
    import warnings
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"extra_codes": ["4090"]}})
    days = [dt.date(2026, 10, 27) + dt.timedelta(days=i) for i in range(12)]

    class Src:
        def trading_days(self, end, n):
            return [d for d in days if d <= end][-n:]

        def value_top(self, date, n=100):
            rows = [{"code": "A00000", "name": "에이", "change_pct": 16.0, "rank": 3},     # 15%↑ → 포함
                    {"code": "B00000", "name": "비", "change_pct": 14.9, "rank": 5},       # 15% 미만 → 제외
                    {"code": "C00000", "name": "씨", "change_pct": 30.0, "rank": 101}]     # 100위 밖 → 제외
            if date == days[0]:                                                          # 11거래일 전 → 기간 밖
                rows.append({"code": "D00000", "name": "디", "change_pct": 25.0, "rank": 1})
            return pd.DataFrame([{**r, "market": "", "close": 1, "value": 1e9} for r in rows])

    today = days[-1]
    watch.ensure_history(cfg, con, Src(), today, quiet=True)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        uni = watch.history_universe(cfg, con, Src(), today)
    assert list(uni.code) == ["A00000", "004090"]


def test_watch_expected_pick_filters(tmp_path, monkeypatch):
    """① 예상체결: 우선주·스팩·1만 주 미만·1천 원 미만 제외 후 상위 100, 저장/재사용"""
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch)
    assert watch.is_pref_or_spac("005935", "삼성전자우") and watch.is_pref_or_spac("18064K", "한진칼우")
    assert watch.is_pref_or_spac("123450", "하나스팩10호") and not watch.is_pref_or_spac("005930", "삼성전자")

    class Feed:
        def expected_top(self, n):
            rows = [{"code": f"{i:05d}0", "name": f"종목{i}", "price": 5000, "pct": 30 - i * 0.1, "qty": 20000}
                    for i in range(1, 130)]
            rows[0].update(code="000015", name="뭐뭐우")       # 우선주
            rows[1].update(name="엔에이치스팩")                  # 스팩
            rows[2].update(qty=999)                             # 거래량 미달 (1천 주 미만)
            rows[3].update(price=990)                           # 동전주
            df = pd.DataFrame(rows)
            df["rank"] = range(1, len(df) + 1)
            return df

    uni = watch.pick_expected(cfg, con, Feed(), dt.date(2026, 11, 10), "확정", quiet=True)
    assert len(uni) == 100 and uni.iloc[0].code == "000050" and list(uni["rank"])[:3] == [1, 2, 3]
    assert len(watch.load_universe(con, dt.date(2026, 11, 10), "expected")) == 100


def test_watch_signals_and_outcomes(tmp_path, monkeypatch):
    """주목(5억+1.5%p) / 순위 상승 매수(그룹 보유금 20%) / 30분·1시간·종가 성과 / 그룹 비교"""
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch)
    uni = pd.DataFrame({"code": ["A", "B"], "name": ["에이", "비"], "rank": [None, None], "reason": ["", ""]})
    path = [{"A": (10000, 5.0, 100e8), "B": (5000, 3.0, 90e8)},
            {"A": (10100, 6.0, 102e8), "B": (5200, 5.0, 96e8)},    # B 주목만 (순위 그대로)
            {"A": (10150, 6.5, 103e8), "B": (5400, 7.0, 104e8)}]   # B 2위→1위 매수
    path += [{"A": (10150, 6.5, 103e8 + i * 1e7), "B": (5400 + 54 * (i + 1), 7.0, 105e8 + i * 1e7)}
             for i in range(15)]                                   # 이후 B 1%씩 상승

    class Feed:
        def quotes(self, codes):
            t = path.pop(0)
            return pd.DataFrame([{"code": c, "name": "", "price": p, "pct": r, "value": v, "strength": 100}
                                 for c, (p, r, v) in t.items() if c in codes])

        def market_rank(self, n=300):
            return {}

    tf = watch.TickFeed(Feed())
    w = watch.Watcher(cfg, con, tf, uni, dt.date(2026, 11, 10), "history")
    t0 = dt.datetime(2026, 11, 10, 9, 5)      # 09:00 값은 기준으로 안 쓰므로 09:05 부터
    res = []
    for k in range(18):
        tf.begin(["A", "B"])
        res.append(w.tick(t0 + dt.timedelta(minutes=5 * k), final=(k == 17)))
    assert not res[0]["signals"]
    assert [(s["code"], s["kind"]) for s in res[1]["signals"]] == [("B", "주목")]
    buy = next(s for s in res[2]["signals"] if s["kind"] == "매수")
    assert (buy["rank_prev"], buy["rank_now"]) == (2, 1) and buy["qty"] == int(2_000_000 // 5400)
    o = dict(con.execute("SELECT * FROM watch_outcomes").fetchone())
    assert o["time"] == "09:15" and o["entry"] == 5400
    assert o["r30"] == 6.0 and o["r60"] == 12.0 and o["rclose"] == 15.0 and o["rmax"] == 15.0
    out, sig = watch.compare_rows(con)
    assert out["history"]["n"] == 1 and out["history"]["win"] == 1 and sig["history"] == 2   # 09:05, 09:10 주목
    p = watch.write_excel(cfg, con, dt.date(2026, 11, 10), {"history": uni}, tmp_path / "w.xlsx")
    import openpyxl
    assert openpyxl.load_workbook(p).sheetnames[:3] == ["성과비교", "하루2회시뮬레이션", "실시간_②거래대금이력"]


def test_watch_premarket_timing(tmp_path, monkeypatch):
    """08:50 시작 → 08:55 1차 선정 → 08:59 확정 → 09:00~15:30 5분 간격 → 종료"""
    from stock100 import watch
    from stock100.__main__ import App
    monkeypatch.chdir(tmp_path)
    cfg = Config.load(None, {"data_dir": str(tmp_path), "sources": {"prices": "demo"},
                             "watch": {"groups": {"expected": {"enabled": True}}}})   # 예상체결 방식도 켜서 시험
    app = App(cfg)
    feed = watch.DemoFeed()
    monkeypatch.setattr(watch, "_feed", lambda a, demo: feed)
    picks = []
    real = watch.pick_expected
    monkeypatch.setattr(watch, "pick_expected",
                        lambda c, con, f, d, tag, quiet=False: (picks.append((now[0].strftime("%H:%M"), tag)),
                                                                real(c, con, f, d, tag, quiet=True))[1])
    monkeypatch.setattr(watch, "ensure_history", lambda *a, **k: watch._demo_history(cfg, app.con, app.src, a[3]))
    now = [dt.datetime.combine(dt.date.today(), dt.time(8, 50))]

    def sleep(sec):
        now[0] += dt.timedelta(seconds=sec + 2)

    watch.run(app, clock=lambda: now[0], sleep=sleep)
    assert picks == [("08:55", "1차"), ("08:59", "확정")]
    times = [r[0] for r in app.con.execute("SELECT DISTINCT time FROM watch_ticks2 ORDER BY time")]
    assert times[0] == "09:00" and times[-1] == "15:30" and len(times) == 79
    grps = {r[0] for r in app.con.execute("SELECT DISTINCT grp FROM watch_ticks2")}
    assert {"live", "expected", "history"} <= grps          # (+ ④ 길목: 데모 ② 급등 이력 종목에 길목이 있으면)


def test_watch_midday_start_aligns_to_grid(tmp_path, monkeypatch):
    """12:09 에 켜도 첫 비교가 1분짜리가 되지 않게 12:10 에 기준값, 12:15 부터 5분 비교"""
    from stock100 import watch
    from stock100.__main__ import App
    monkeypatch.chdir(tmp_path)
    cfg = Config.load(None, {"data_dir": str(tmp_path), "sources": {"prices": "demo"},
                             "watch": {"groups": {"expected": {"enabled": False}}}})
    app = App(cfg)
    monkeypatch.setattr(watch, "_feed", lambda a, demo: watch.DemoFeed())
    monkeypatch.setattr(watch, "ensure_history", lambda *a, **k: watch._demo_history(cfg, app.con, app.src, a[3]))
    now = [dt.datetime.combine(dt.date.today(), dt.time(12, 9, 10))]

    def sleep(sec):
        now[0] += dt.timedelta(seconds=sec + 2)

    watch.run(app, clock=lambda: now[0], sleep=sleep)
    times = [r[0] for r in app.con.execute("SELECT DISTINCT time FROM watch_ticks2 ORDER BY time")]
    assert times[:3] == ["12:10", "12:15", "12:20"] and times[-1] == "15:30"


def test_update_keeps_config_and_data(tmp_path):
    """update: 바뀐 코드만 반영 + 백업, config.yaml/data 보존, CRLF 그대로, 같은 버전이면 아무것도 안 함"""
    import io
    import zipfile
    from stock100 import update

    root = tmp_path / "stock100"
    (root / "stock100").mkdir(parents=True)
    (root / "stock100" / "__init__.py").write_text("old")
    (root / "stock100" / "same.py").write_text("same")
    (root / "config.yaml").write_text("keys: secret")
    (root / "data").mkdir()
    (root / "data" / "kb.sqlite").write_bytes(b"db")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("dw-main/", "")
        z.writestr("dw-main/index.html", "other project")                 # 저장소의 다른 파일 → 무시
        z.writestr("dw-main/stock100/stock100/__init__.py", "new")
        z.writestr("dw-main/stock100/stock100/same.py", "same")
        z.writestr("dw-main/stock100/scripts/run_watch.bat", b"@echo off\r\nrem x\r\n")
        z.writestr("dw-main/stock100/config.yaml", "keys: SHOULD NOT OVERWRITE")  # 보호
        z.writestr("dw-main/stock100/data/kb.sqlite", b"SHOULD NOT")             # 보호
    zb = buf.getvalue()

    rc = update.run(root=root, pip=False, _download=lambda r, b: zb, _sha=lambda r, b: "a" * 40)
    assert rc == 0
    assert (root / "stock100" / "__init__.py").read_text() == "new"
    assert (root / "scripts" / "run_watch.bat").read_bytes() == b"@echo off\r\nrem x\r\n"
    assert (root / "config.yaml").read_text() == "keys: secret"
    assert (root / "data" / "kb.sqlite").read_bytes() == b"db"
    assert not (root / "index.html").exists()
    backups = list((root / "backup").glob("*/stock100/__init__.py"))
    assert len(backups) == 1 and backups[0].read_text() == "old"
    assert (root / ".version").read_text() == "a" * 40
    assert update.plan(zb, root) == []                                    # 두 번째 실행: 바뀐 것 없음


def test_watch_day2_fixes(tmp_path, monkeypatch):
    """11-12 실사용에서 찾은 문제: 장전 기준값(대금 0) 비교 제외, 같은 금액 매수, ETF 제외, 실제 종가, 익절·손절 규칙"""
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch)
    assert watch.is_etf("KODEX 반도체레버리지") and watch.is_etf("TIGER 2차전지") and not watch.is_etf("한진칼우")

    uni = pd.DataFrame({"code": ["A", "B", "C"], "name": ["에이", "비", "씨"], "rank": None, "reason": ""})
    path = [{"A": (10000, 0.0, 0.0), "B": (5000, 0.0, 0.0), "C": (3000, 0.0, 0.0)},          # 09:00 장 시작 전
            {"A": (11000, 10.0, 50e8), "B": (5200, 4.0, 40e8), "C": (3000, 0.0, 1e8)},       # 09:05 갭 → 신호 없어야
            {"A": (11100, 11.0, 52e8), "B": (5400, 8.0, 53e8), "C": (3000, 0.0, 1e8)},       # 09:10 B: +13억 +4%p, 2위→1위
            {"A": (11100, 11.0, 53e8), "B": (5600, 12.0, 54e8), "C": (3000, 0.0, 1e8)},      # 09:15 B +3.7%
            {"A": (11100, 11.0, 54e8), "B": (5100, 2.0, 55e8), "C": (3000, 0.0, 1e8)}]       # 09:20

    class Feed:
        def quotes(self, codes):
            t = path.pop(0)
            return pd.DataFrame([{"code": c, "name": "", "price": p, "pct": r, "value": v, "strength": 100}
                                 for c, (p, r, v) in t.items()])

        def market_rank(self, n=300):
            return {}

    tf = watch.TickFeed(Feed())
    w = watch.Watcher(cfg, con, tf, uni, dt.date(2026, 11, 12), "history")
    t0 = dt.datetime(2026, 11, 12, 9, 0)
    res = []
    for k in range(5):
        tf.begin(["A", "B", "C"])
        res.append(w.tick(t0 + dt.timedelta(minutes=5 * k)))
    assert res[1]["signals"] == []                         # 09:05: 시초가 갭은 5분 변화가 아님
    buy = next(s for s in res[2]["signals"] if s["kind"] == "매수")
    assert buy["code"] == "B" and buy["qty"] == int(10_000_000 * 0.2 // 5400)    # 시작 보유금 기준 같은 금액
    sim = watch.simulate_exit(con, cfg, dt.date(2026, 11, 12))
    ret, why, at = sim[("2026-11-12", "history", "09:10", "B")]
    assert (ret, why, at) == (3.7, "익절", "09:15")

    class Src:
        def ohlcv(self, code, s, e):
            return pd.DataFrame({"close": [5940.0]}, index=pd.DatetimeIndex(["2026-11-12"]))

    con.execute("UPDATE watch_outcomes SET rclose=-1.0")
    assert watch.fill_close(con, Src(), dt.date(2026, 11, 12)) == 1
    assert con.execute("SELECT rclose FROM watch_outcomes").fetchone()[0] == 10.0   # 5400→5940 실제 종가로 덮어씀


def test_watch_live_top100(tmp_path, monkeypatch):
    """① 거래대금상위: 5분마다 시장 거래대금 순위 조회, 101~200위에서 올라온 종목도 비교, 신호는 100위 안만,
    ETF 제외, 산 종목은 순위 밖으로 밀려도 시세를 따로 받아 성과 기록"""
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 3, "fetch_n": 6,
                                                                                   "exclude_etf": True}}}})

    def board(rows):      # (code, name, price, pct, value억) — 리스트 순서 = 거래대금 순위
        return pd.DataFrame([{"code": c, "name": n, "price": p, "pct": r, "value": v * 1e8, "rank": i + 1}
                             for i, (c, n, p, r, v) in enumerate(rows)])

    boards = [
        board([("E", "KODEX 레버리지", 1, 0, 900), ("A", "에이", 1000, 1.0, 500), ("B", "비", 2000, 2.0, 300),
               ("C", "씨", 3000, 1.0, 200), ("D", "디", 4000, 0.5, 100)]),
        # D: 5위 → 3위 (+150억, +3.0%p) → 지금 3위 안 + 순위 상승 → 매수 / C: 4위(밖) → 신호 없음
        board([("E", "KODEX 레버리지", 1, 0, 950), ("A", "에이", 1010, 2.0, 520), ("D", "디", 4120, 3.5, 250),
               ("B", "비", 2000, 2.0, 310), ("C", "씨", 3100, 4.0, 240)]),
        # D 가 순위에서 사라짐 → 따로 받은 시세로 성과 기록
        board([("E", "KODEX 레버리지", 1, 0, 990), ("A", "에이", 1020, 2.5, 540), ("B", "비", 2000, 2.0, 320)]),
    ]

    class Feed:
        def live_top(self, n):
            return boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame([{"code": c, "name": "디", "price": 4300, "pct": 8.0, "value": 300e8, "strength": 100}
                                 for c in codes if c == "D"], columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

    tf = watch.TickFeed(Feed(), live_n=6)
    uni = pd.DataFrame(columns=watch.UNI_COLS)
    w = watch.Watcher(cfg, con, tf, uni, dt.date(2026, 11, 17), "live")
    t0 = dt.datetime(2026, 11, 17, 9, 30)
    tf.begin([])
    r0 = w.tick(t0)
    assert "E" not in set(r0["rows"]["code"])                                   # ETF 제외
    assert list(w.uni["code"]) == ["A", "B"]                                     # 시장 순위 3위 안 (ETF 1위)
    tf.begin(w.bought_codes())
    r1 = w.tick(t0 + dt.timedelta(minutes=5))
    kinds = {(s["code"], s["kind"]) for s in r1["signals"]}
    assert ("D", "매수") in kinds and not any(c == "C" for c, _ in kinds)
    buy = next(s for s in r1["signals"] if s["kind"] == "매수")
    assert (buy["rank_prev"], buy["rank_now"]) == (5, 3)
    tf.begin(w.bought_codes())
    w.tick(t0 + dt.timedelta(minutes=10))
    row = con.execute("SELECT price FROM watch_ticks2 WHERE grp='live' AND code='D' AND time='09:40'").fetchone()
    assert row and row[0] == 4300                                                # 밀려나도 시세 기록
    assert con.execute("SELECT COUNT(*) FROM watch_universe WHERE grp='live'").fetchone()[0] == 2


def test_watch_live_rule_rank_up_and_5min_return(tmp_path, monkeypatch):
    """① 기본 규칙: ETF 포함 100개 전부, 매수 = 5분 동안 거래대금 순위 상승 + 5분 전 가격 대비 +1.5% 이상
    (5억 조건 없음, 전일대비 등락률 변화가 아니라 5분 상승률)"""
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 4, "fetch_n": 6}}}})

    def board(rows):
        return pd.DataFrame([{"code": c, "name": n, "price": p, "pct": r, "value": v * 1e8, "rank": i + 1}
                             for i, (c, n, p, r, v) in enumerate(rows)])

    boards = [
        board([("E", "KODEX 레버리지", 10000, 1.0, 900), ("A", "에이", 10000, 20.0, 500),
               ("B", "비", 10000, 1.0, 300), ("C", "씨", 10000, 1.0, 200), ("D", "디", 10000, 1.0, 100)]),
        board([("E", "KODEX 레버리지", 10200, 3.0, 905),   # ETF: 순위 그대로 → 주목만
               ("B", "비", 10160, 2.6, 302),                 # +1.6%, 3위→2위, 대금 +2억(5억 안 돼도) → 매수
               ("A", "에이", 10140, 21.7, 501),             # 등락률 +1.7%p 지만 5분 상승률 +1.4% → 신호 없음
               ("D", "디", 10100, 2.0, 280),                 # 5위→4위, +1.0% → 상승률 미달
               ("C", "씨", 10300, 4.0, 210)]),               # +3%, 4위→5위(100위 밖) → 신호 없음
    ]

    class Feed:
        def live_top(self, n):
            return boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame(columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

    tf = watch.TickFeed(Feed(), live_n=6)
    w = watch.Watcher(cfg, con, tf, pd.DataFrame(columns=watch.UNI_COLS), dt.date(2026, 11, 17), "live")
    t0 = dt.datetime(2026, 11, 17, 10, 0)
    tf.begin([])
    r0 = w.tick(t0)
    assert "E" in set(r0["rows"]["code"]) and r0["n_watch"] == 4                   # ETF 포함
    tf.begin([])
    r1 = w.tick(t0 + dt.timedelta(minutes=5))
    kinds = {(s["code"], s["kind"]) for s in r1["signals"]}
    assert kinds == {("B", "주목"), ("B", "매수")}        # ETF(E)는 +2% 올라도 신호 제외 (순위에는 포함)
    b = next(s for s in r1["signals"] if s["kind"] == "매수")
    assert b["d_ret"] == 1.6 and (b["rank_prev"], b["rank_now"]) == (3, 2)
    assert con.execute("SELECT d_ret FROM watch_ticks2 WHERE code='A' AND time='10:05'").fetchone()[0] == 1.4


def test_watch_tags_and_etf_signal_exclusion(tmp_path, monkeypatch):
    """11-18 분석 반영: ETF·ETN 은 순위엔 포함·신호 제외, 테마동반(같은 테마 2종목 이상 15분 내 신호), 급락반등(-10% 이하)"""
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 6, "fetch_n": 8}}}})

    def board(rows):
        return pd.DataFrame([{"code": c, "name": n, "price": p, "pct": r, "value": v * 1e8, "rank": i + 1}
                             for i, (c, n, p, r, v) in enumerate(rows)])

    base = [("E", "KODEX 200선물인버스2X", 10000, -6.0, 900), ("L", "에이엘로봇", 10000, -17.5, 800),
            ("R", "레인보우로보틱스", 10000, 11.0, 300), ("T", "로보티즈", 10000, 7.0, 290),
            ("S", "삼현", 10000, 4.0, 280), ("X", "기타", 10000, 1.0, 270)]
    nxt = [("E", "KODEX 200선물인버스2X", 10200, -4.0, 1000), ("L", "에이엘로봇", 10300, -15.0, 950),
           ("T", "로보티즈", 10200, 9.0, 340), ("R", "레인보우로보틱스", 10200, 13.0, 330),
           ("S", "삼현", 10200, 6.0, 300), ("X", "기타", 10000, 1.0, 271)]
    boards = [board(base), board(nxt)]

    class Feed:
        def live_top(self, n):
            return boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame(columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

        def stock_themes(self, code):
            return {"R": ["로봇", "휴머노이드"], "T": ["로봇"], "S": ["로봇", "원전"], "L": ["로봇"],
                    "X": ["건설"]}.get(code, [])

    tf = watch.TickFeed(Feed(), live_n=8, con=con, cfg=cfg)
    w = watch.Watcher(cfg, con, tf, pd.DataFrame(columns=watch.UNI_COLS), dt.date(2026, 11, 18), "live")
    t0 = dt.datetime(2026, 11, 18, 9, 15)
    tf.begin([])
    w.tick(t0)
    tf.begin([])
    r = w.tick(t0 + dt.timedelta(minutes=5))
    by = {}
    for s in r["signals"]:
        by.setdefault(s["code"], s)
    assert "E" not in by                                            # ETF 는 신호 제외
    assert int(r["rows"].set_index("code").at["E", "mk_rank"]) == 1   # 순위에는 포함
    assert "급락반등" in by["L"]["tags"] and "테마동반(로봇" in by["L"]["tags"]
    assert "테마동반(로봇" in by["R"]["tags"] and "급락반등" not in by["R"]["tags"]
    assert "X" not in by
    o = dict(con.execute("SELECT tags FROM watch_outcomes WHERE code='T'").fetchone())
    assert "테마동반" in o["tags"]
    assert con.execute("SELECT COUNT(*) FROM stock_themes").fetchone()[0] >= 4    # 테마 캐시
    p = watch.write_excel(cfg, con, dt.date(2026, 11, 18), {"live": w.uni}, tmp_path / "w.xlsx")
    import openpyxl
    rows = list(openpyxl.load_workbook(p)["태그별성과"].iter_rows(min_row=2, max_row=7, values_only=True))
    rows = list(openpyxl.load_workbook(p)["태그별성과"].iter_rows(min_row=2, max_row=24, values_only=True))
    assert [x[2] for x in rows] == ["테마동반", "급락반등", "상대강도", "약한상승", "주도주눌림", "최근급등재상승",
                                    "최근급등재상승(~10시)", "최근급등재상승(10~12시)", "최근급등재상승(12시~)",
                                    "이력없음·상승중", "하락중반등", "전일급등", "전일급등 아님", "시장강세", "시장보통",
                                    "시장약세", "시장꺾임", "지수꺾임", "꺾임 없음", "[지수] 코스닥 플러스",
                                    "[지수] 코스닥 마이너스", "[지수] 코스피+ 코스닥−", "태그 없음"]
    assert rows[0][3] == 1   # 매수는 로보티즈 1건


def test_evaluate_path_and_exit_methods(tmp_path, monkeypatch):
    """신호 후 최고·최저·먼저 온 것·구간별 최고/최저, 매도 방법(고정/고점-3%/고점-5%/절반+추적/종가) — 1분봉 기준"""
    import pandas as pd
    from stock100 import evaluate, watch
    cfg, con = _watch_env(tmp_path, monkeypatch)
    con.execute("INSERT INTO watch_outcomes (date, grp, time, code, name, entry, qty, rmax, tags) "
                "VALUES ('2026-11-19','live','09:15','A','에이',10000,10,0,'테마동반(로봇: 비)')")
    con.execute("INSERT INTO watch_outcomes (date, grp, time, code, name, entry, qty, rmax, tags) "
                "VALUES ('2026-11-19','live','09:30','B','비',5000,10,0,'')")
    for t, h, l, c in (("09:15", 10000, 9000, 9900),                  # 신호가 난 분 → 제외
                       ("09:16", 10100, 9950, 10050), ("09:17", 10400, 10050, 10350),
                       ("09:18", 10900, 10350, 10800), ("09:19", 11000, 10600, 10650),
                       ("09:20", 10700, 10300, 10350), ("09:21", 10400, 9500, 9600)):
        con.execute("INSERT INTO minute_bars VALUES ('2026-11-19','A',?,?,?,?,?,0)", (t, c, h, l, c))
    for t, p in (("09:35", 4900), ("09:40", 4800)):                 # B 는 1분봉 없음 → 5분 시세
        con.execute("INSERT INTO watch_ticks2 (date, time, grp, code, name, price) VALUES ('2026-11-19',?,'live','B','비',?)",
                    (t, p))
    con.commit()
    rs = {r["code"]: r for r in evaluate.evaluate(con, cfg, dt.date(2026, 11, 19))}
    a = rs["A"]
    assert (a["source"], a["up"], a["up_time"], a["up_min"]) == ("1분봉", 10.0, "09:19", 4)
    assert (a["down"], a["down_time"], a["first"]) == (-5.0, "09:21", "상승 먼저")
    assert a["up10"] == 10.0 and a["dn10"] == -5.0
    st = a["strat"]
    assert st["fixed"][:2] == (3.0, "익절")
    assert st["trail3"][:2] == (6.7, "추적 매도")          # 고점 11,000 의 -3% = 10,670
    assert st["trail5"][:2] == (4.5, "추적 매도")          # 고점 11,000 의 -5% = 10,450
    assert st["half"][0] == 3.75                           # (+3% + 4.5%) / 2
    assert rs["B"]["source"] == "5분 시세" and rs["B"]["down"] == -4.0 and rs["B"]["first"] == "하락 먼저"
    sm = evaluate.summarize(list(rs.values()), cfg)
    assert sm["n"] == 2 and sm["first_up"] == 50.0 and sm["best"]

    class Src:
        def minute_bars(self, code, date):
            return pd.DataFrame([{"time": "09:31", "open": 5000, "high": 5300, "low": 4990, "close": 5250, "volume": 1}])

    assert watch.fetch_minute_bars(con, Src(), dt.date(2026, 11, 19), quiet=True) == 2
    rb = {r["code"]: r for r in evaluate.evaluate(con, cfg, dt.date(2026, 11, 19))}["B"]
    assert rb["source"] == "1분봉" and rb["up"] == 6.0 and rb["strat"]["fixed"][:2] == (3.0, "익절")
    con.execute("INSERT INTO watch_ticks2 (date, time, grp, code, name, price) VALUES ('2026-11-19','09:30','live','B','비',5000)")
    p = watch.report(cfg, con, Src(), dt.date(2026, 11, 19), quiet=True)
    import openpyxl
    wb = openpyxl.load_workbook(p)
    hdr = [c.value for c in wb["신호성과"][1]]
    assert "최고 상승(%)" in hdr and "최대 하락(%)" in hdr and "먼저 온 것" in hdr and "고점-5%(%)" in hdr
    assert [c.value for c in wb["태그별성과"][1]][:4] == ["그룹", "기간", "구분", "매수 신호"]


def test_watch_skips_session_start_baseline_and_affiliates(tmp_path, monkeypatch):
    """11-20 반영: ① 09:00 값(대금이 조금 있어도)은 기준으로 안 씀 → 09:05 시초가 갭 신호 없음, 09:10 부터 비교
    ② 테마동반은 계열사(앞 3글자 같음)를 1개로 세고 기본 3종목 이상"""
    import pandas as pd
    from stock100 import watch
    assert watch.is_affiliate("한국화장품", "한국화장품제조") and watch.is_affiliate("에코프로", "에코프로비엠")
    assert not watch.is_affiliate("한국전력", "한국가스공사") and not watch.is_affiliate("삼성전자", "삼성SDI")
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 6, "fetch_n": 8}}}})

    def board(rows):
        return pd.DataFrame([{"code": c, "name": n, "price": p, "pct": r, "value": v * 1e8, "rank": i + 1}
                             for i, (c, n, p, r, v) in enumerate(rows)])

    boards = [
        # 09:00: 전일 종가 그대로(등락 0) 인데 대금이 조금 잡혀 있음
        board([("H", "한국화장품", 6460, 0.0, 3), ("M", "한국화장품제조", 12700, 0.0, 2),
               ("A", "에이", 10000, 0.0, 1), ("B", "비", 10000, 0.0, 1)]),
        # 09:05: 갭상승 — 비교하면 +9.9% 지만 신호가 나면 안 됨
        board([("H", "한국화장품", 7100, 9.91, 96), ("M", "한국화장품제조", 13000, 2.36, 25),
               ("A", "에이", 10000, 0.0, 20), ("B", "비", 10000, 0.0, 10)]),
        # 09:10: H·M 둘 다 +2% 이상, 순위 상승 → 매수. 같은 '화장품' 테마지만 계열사라 테마동반 아님
        board([("M", "한국화장품제조", 13320, 4.88, 80), ("H", "한국화장품", 7250, 12.2, 161),
               ("A", "에이", 10000, 0.0, 21), ("B", "비", 10000, 0.0, 11)]),
    ]

    class Feed:
        def live_top(self, n):
            return boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame(columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

        def stock_themes(self, code):
            return ["화장품"] if code in ("H", "M") else []

    tf = watch.TickFeed(Feed(), live_n=8, con=con, cfg=cfg)
    w = watch.Watcher(cfg, con, tf, pd.DataFrame(columns=watch.UNI_COLS), dt.date(2026, 11, 20), "live")
    t0 = dt.datetime(2026, 11, 20, 9, 0)
    res = []
    for k in range(3):
        tf.begin([])
        res.append(w.tick(t0 + dt.timedelta(minutes=5 * k)))
    assert res[1]["signals"] == []                                          # 09:05 갭 신호 없음
    d05 = con.execute("SELECT d_ret FROM watch_ticks2 WHERE code='H' AND time='09:05'").fetchone()[0]
    assert d05 is None                                                      # 09:00 과 비교하지 않음
    kinds = {(s["code"], s["kind"]) for s in res[2]["signals"]}
    assert ("M", "매수") in kinds
    assert all("테마동반" not in (s["tags"] or "") for s in res[2]["signals"])   # 계열사끼리는 테마동반 아님


def test_watch_relative_strength_new_listing_and_confirm_exit(tmp_path, monkeypatch):
    """11-20 분석 반영: 상대강도 표시(신호 때 +4~15%), 상장 첫날 종목 신호 제외, '10분 -1% 확인 후 고점-3%' 매도 방법"""
    import pandas as pd
    from stock100 import evaluate, watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 6, "fetch_n": 8}}}})

    def board(rows):
        return pd.DataFrame([{"code": c, "name": n, "price": p, "pct": r, "value": v * 1e8, "rank": i + 1}
                             for i, (c, n, p, r, v) in enumerate(rows)])

    boards = [board([("F1", "가", 10000, 0.0, 950), ("N", "하나에어로다이내믹스", 9500, 66.7, 900),
                     ("F2", "나", 10000, 0.0, 800), ("P", "새상장", 10000, 10.0, 500),
                     ("F3", "다", 10000, 0.0, 400), ("R", "한진칼", 10000, 6.0, 300)]),
              # N 2→1위 +5.6%, P 4→3위 +3%, R 6→5위 +2% — 모두 순위 상승 + 5분 +1.5% 이상
              board([("N", "하나에어로다이내믹스", 10030, 75.96, 1100), ("F1", "가", 10000, 0.0, 960),
                     ("P", "새상장", 10300, 13.3, 820), ("F2", "나", 10000, 0.0, 810),
                     ("R", "한진칼", 10200, 8.1, 600), ("F3", "다", 10000, 0.0, 410)])]

    class Feed:
        def live_top(self, n):
            return boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame(columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

        def new_listings(self, date):
            return {"P"}                       # 상장일이 오늘 (±30% 안이어도 제외)

    tf = watch.TickFeed(Feed(), live_n=8, con=con, cfg=cfg)
    w = watch.Watcher(cfg, con, tf, pd.DataFrame(columns=watch.UNI_COLS), dt.date(2026, 11, 20), "live")
    t0 = dt.datetime(2026, 11, 20, 10, 30)
    for k in range(2):
        tf.begin([])
        r = w.tick(t0 + dt.timedelta(minutes=5 * k))
    codes = {s["code"] for s in r["signals"]}
    assert "N" not in codes and "P" not in codes                 # 상장 첫날 제외 (±30% 초과 / 상장일 오늘)
    by = {s["code"]: s for s in r["signals"] if s["kind"] == "매수"}
    assert "상대강도" in by["R"]["tags"]                         # +8.1% → 상대강도

    x = evaluate.exit_cfg(cfg)
    drop = [("10:36", 10010, 9880, 9900), ("10:37", 10500, 9900, 10400)]      # 6분 뒤 -1.2% → -1% 손절
    assert evaluate.run_strategies(10000, drop, x, True, signal_time="10:35")["confirm"][:2] == (-1.0, "10분 확인 손절")
    hold = [("10:36", 10100, 9950, 10050), ("10:44", 10600, 10000, 10550),     # 10분 안엔 -0.5% 까지만
            ("10:50", 11000, 10500, 10900), ("10:55", 10900, 10600, 10650)]   # 고점 11,000 -3% = 10,670
    assert evaluate.run_strategies(10000, hold, x, True, signal_time="10:35")["confirm"][:2] == (6.7, "추적 매도")
    late = [("10:36", 10100, 10000, 10050), ("10:50", 10100, 9880, 9900)]     # 15분 뒤 -1.2% → 확인 구간 지남
    assert evaluate.run_strategies(10000, late, x, True, signal_time="10:35")["confirm"][1] != "10분 확인 손절"
    assert ("confirm", "10분 -1% 확인 후 고점-3%") in evaluate.strategies(cfg)
    # -3% 손절 + 종가 보유: 닿으면 -3% 손절, 안 닿으면 실제 종가 (12-02 / 12-03 같은 날)
    assert evaluate.run_strategies(10000, drop + [("10:40", 9900, 9600, 9650)], x, True, rclose=-8.0,
                                   signal_time="10:35")["stopclose"][:2] == (-3.0, "손절")
    assert evaluate.run_strategies(10000, hold, x, True, rclose=12.5, signal_time="10:35")["stopclose"][:2] == (12.5, "종가")
    assert ("stopclose", "-3% 손절 + 종가 보유") in evaluate.strategies(cfg)


def test_watch_weak_rise_and_leader_pullback_tags(tmp_path, monkeypatch):
    """6일치 분석 반영: 약한상승(신호 때 0~4%) / 주도주눌림(최근 급등 이력 종목이 신호 때 전일 대비 하락 중)"""
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 6, "fetch_n": 8}}}})

    def board(rows):
        return pd.DataFrame([{"code": c, "name": n, "price": p, "pct": r, "value": v * 1e8, "rank": i + 1}
                             for i, (c, n, p, r, v) in enumerate(rows)])

    boards = [board([("F1", "가", 10000, 0.0, 900), ("W", "약한종목", 10000, 0.5, 800), ("F2", "나", 10000, 0.0, 700),
                     ("L", "한진칼우", 10000, -5.0, 600), ("F3", "다", 10000, 0.0, 500), ("D", "하락대형주", 10000, -4.0, 400)]),
              board([("W", "약한종목", 10200, 2.5, 950), ("F1", "가", 10000, 0.0, 910), ("L", "한진칼우", 10200, -3.1, 760),
                     ("F2", "나", 10000, 0.0, 710), ("D", "하락대형주", 10200, -2.1, 520), ("F3", "다", 10000, 0.0, 510)])]

    class Feed:
        def live_top(self, n):
            return boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame(columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

    tf = watch.TickFeed(Feed(), live_n=8, con=con, cfg=cfg)
    tf.leaders = {"L", "W"}                             # 최근 급등 이력(②) 종목
    w = watch.Watcher(cfg, con, tf, pd.DataFrame(columns=watch.UNI_COLS), dt.date(2026, 11, 25), "live")
    t0 = dt.datetime(2026, 11, 25, 9, 30)
    for k in range(2):
        tf.begin([])
        r = w.tick(t0 + dt.timedelta(minutes=5 * k))
    by = {s["code"]: s for s in r["signals"] if s["kind"] == "매수"}
    assert "약한상승" in by["W"]["tags"]                  # +2.5%
    assert "주도주눌림" in by["L"]["tags"]                # 최근 급등 이력 + -3.1%
    assert "주도주눌림" not in (by["D"]["tags"] or "")     # 하락 중이지만 급등 이력 없음
    assert "약한상승" not in (by["L"]["tags"] or "")
    assert "최근급등재상승" in by["W"]["tags"] and "최근급등재상승" not in (by["L"]["tags"] or "")   # 이력 + 상승 중
    assert "최근급등재상승" not in (by["D"]["tags"] or "")


def test_watch_prev_surge_breadth_and_falling_tags(tmp_path, monkeypatch):
    """11-26·27 분석 반영: 전일급등(전 거래일 100위 안 +15%↑) / 시장강세·약세(상위 100 중 상승 비율) /
    하락중반등(신호 때 하락 중) — 신호 때 붙고, 지난 기록에는 retag 로 다시 계산해 붙는다"""
    import openpyxl
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 10, "fetch_n": 12}},
                                                            "tags": {"market_min_stocks": 5}}})
    con.executemany("INSERT INTO value_rank_daily VALUES (?,?,?,?,?,?,?)",
                    [("2026-11-26", "A", "아리바이오랩", 5, 1e11, 23.3, 10000),    # 전일 +23% → 전일급등
                     ("2026-11-26", "B", "비", 8, 1e11, 9.0, 10000),              # +9% → 아님
                     ("2026-11-26", "C", "씨", 140, 1e10, 29.9, 10000)])          # 100위 밖 → 아님
    con.commit()

    def board(rows):
        return pd.DataFrame([{"code": c, "name": n, "price": p, "pct": r, "value": v * 1e8, "rank": i + 1}
                             for i, (c, n, p, r, v) in enumerate(rows)])

    fill = [(f"F{i}", f"보합{i}", 10000, 1.0, 500 - i * 10) for i in range(6)]       # 오르는 종목들
    b0 = fill + [("K", "KODEX 인버스", 10000, -1.0, 650), ("A", "아리바이오랩", 10000, 5.0, 300),
                 ("B", "비", 10000, 2.0, 200), ("D", "동양고속", 10000, -6.0, 100)]          # 8·9·10위
    b1 = [("A", "아리바이오랩", 10200, 7.1, 1000), ("B", "비", 10200, 4.0, 900),             # 1·2·3위로
          ("D", "동양고속", 10200, -4.1, 820), ("K", "KODEX 인버스", 10000, -1.0, 651)] + fill
    boards = [board(b0), board(b1)]

    class Feed:
        def live_top(self, n):
            return boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame(columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

    tf = watch.TickFeed(Feed(), live_n=12, con=con, cfg=cfg)
    tf.prev_surge = watch.prev_surge_map(con, cfg, dt.date(2026, 11, 26))
    assert tf.prev_surge == {"A": 23.3}
    w = watch.Watcher(cfg, con, tf, pd.DataFrame(columns=watch.UNI_COLS), dt.date(2026, 11, 27), "live")
    t0 = dt.datetime(2026, 11, 27, 9, 30)
    for k in range(2):
        tf.begin([])
        r = w.tick(t0 + dt.timedelta(minutes=5 * k))
    assert tf.breadth() == 88.9                 # ETF 제외 9종목 중 8종목 상승
    by = {s["code"]: s for s in r["signals"] if s["kind"] == "매수"}
    assert "전일급등(+23%)" in by["A"]["tags"] and "시장강세(상승 89%)" in by["A"]["tags"]
    assert "전일급등" not in (by["B"]["tags"] or "")
    assert "하락중반등" in by["D"]["tags"] and "하락중반등" not in by["A"]["tags"]
    o = con.execute("SELECT tags, breadth FROM watch_outcomes WHERE code='A'").fetchone()
    assert o["breadth"] == 88.9 and "전일급등" in o["tags"]

    # 이 기능이 생기기 전 기록처럼 표시를 지우고 다시 계산 → 같은 결과, 두 번 돌려도 그대로
    before = {x["code"]: x["tags"] for x in con.execute("SELECT code, tags FROM watch_outcomes")}
    con.execute("UPDATE watch_outcomes SET tags='테마동반(로봇: 가·나)', breadth=NULL WHERE code='A'")
    con.execute("UPDATE watch_signals2 SET breadth=NULL, tags='' WHERE code='D'")
    con.commit()
    assert watch.retag(con, cfg) >= 2
    o = con.execute("SELECT tags, breadth FROM watch_outcomes WHERE code='A'").fetchone()
    assert o["tags"] == "테마동반(로봇: 가·나),전일급등(+23%),시장강세(상승 89%)" and o["breadth"] == 88.9
    assert all("하락중반등" in x["tags"] for x in con.execute("SELECT tags FROM watch_signals2 WHERE code='D'"))
    assert watch.retag(con, cfg) == 0
    assert con.execute("SELECT tags FROM watch_outcomes WHERE code='D'").fetchone()["tags"] == before["D"]

    p = watch.write_excel(cfg, con, dt.date(2026, 11, 27), {"live": w.uni}, tmp_path / "w.xlsx")
    wb = openpyxl.load_workbook(p)
    head = [c.value for c in wb["신호성과"][1]]
    assert head[7] == "시장 상승비율(%)"
    cats = {x[2]: x[3] for x in wb["태그별성과"].iter_rows(min_row=2, values_only=True) if x and x[1] == "오늘"}
    assert cats["전일급등"] == 1 and cats["전일급등 아님"] == 2 and cats["하락중반등"] == 1
    assert cats["시장강세"] == 3 and cats["시장보통"] == 0

    assert watch.market_breadth(board(b1[:3]), 10, 5) is None      # 종목이 너무 적으면 계산 안 함
    assert watch.extra_tags({}, -0.5, None, 35.0) == ["하락중반등", "시장약세(상승 35%)"]


def test_theme_map_fallback_and_retag_theme(tmp_path, monkeypatch):
    """11-27: 종목별 테마 조회가 빈 목록(티엘비·심텍·라온시큐어…) → 테마동반을 놓침.
    전체 테마 구성 종목으로 다시 계산 / 빈 캐시는 키워드로 대신 / 같은 동료 수면 더 구체적인 테마"""
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch)
    # 전체 목록이 없을 때: 캐시된 빈 목록이면 종목명 키워드로 대신 (예전엔 7일 동안 빈 목록)
    con.execute("INSERT INTO stock_themes VALUES ('000001', '[]', ?)", (dt.date.today().isoformat(),))
    assert "로봇" in watch.ThemeBook(con, None, cfg).get("000001", "에이엘로봇")

    class Feed:
        def theme_map(self):
            return {"PCB(인쇄회로기판)": [("356860", "티엘비"), ("007810", "코리아써키트"), ("222800", "심텍")],
                    "스마트폰_삼성전자관련주": [("356860", "티엘비"), ("007810", "코리아써키트"), ("222800", "심텍"),
                                          ("000010", "가"), ("000020", "나")],
                    "보안_인터넷": [("042510", "라온시큐어"), ("053800", "안랩"), ("263860", "지니언스")]}

    assert watch.ensure_theme_map(con, Feed(), quiet=True) == 11
    assert watch.ensure_theme_map(con, Feed(), quiet=True) == 0          # 7일 안에는 다시 받지 않음
    book = watch.ThemeBook(con, None, cfg)
    assert book.get("356860") == ["PCB(인쇄회로기판)", "스마트폰_삼성전자관련주"] and book.size("PCB(인쇄회로기판)") == 3

    d = "2026-11-27"
    for t, code, name, kind, pct in (("09:10", "042510", "라온시큐어", "매수", 10.08), ("09:10", "053800", "안랩", "매수", 5.65),
                                     ("09:10", "263860", "지니언스", "매수", 4.58),
                                     ("09:25", "356860", "티엘비", "매수", -4.95), ("09:25", "007810", "코리아써키트", "주목", -1.62),
                                     ("09:25", "222800", "심텍", "주목", -2.63),
                                     ("09:45", "007810", "코리아써키트", "매수", 0.13)):
        con.execute("INSERT INTO watch_signals2 (date, time, grp, code, name, kind, price, pct, tags) "
                    "VALUES (?,?,?,?,?,?,?,?,?)", (d, t, "live", code, name, kind, 10000, pct, "상대강도" if pct > 4 else ""))
        if kind == "매수":
            con.execute("INSERT INTO watch_outcomes (date, grp, time, code, name, entry, qty, rmax, tags) "
                        "VALUES (?,?,?,?,?,10000,10,0,?)", (d, "live", t, code, name, "상대강도" if pct > 4 else ""))
    con.commit()
    watch.retag(con, cfg)
    tag = {r["code"] + r["time"]: r["tags"] for r in con.execute("SELECT code, time, tags FROM watch_outcomes")}
    assert tag["04251009:10"].startswith("테마동반(보안_인터넷: 안랩·지니언스),상대강도")
    assert tag["35686009:25"].startswith("테마동반(PCB(인쇄회로기판): 코리아써키트·심텍)")   # 더 구체적인 테마
    assert "하락중반등" in tag["35686009:25"]
    assert "테마동반" not in tag["00781009:45"]          # 20분 전(09:25) 티엘비·심텍은 15분 밖
    assert watch.retag(con, cfg) == 0                     # 다시 돌려도 그대로


def test_recent_surge_rerise_retag_and_strong_market_85(tmp_path, monkeypatch):
    """11-30·12-01 분석 반영: 최근 급등 이력 종목이 상승 중 신호 = 최근급등재상승 (지난 기록에도, 시간대별 구분),
    시장강세 기준 85%"""
    import openpyxl
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch)
    d = "2026-11-30"
    con.executemany("INSERT INTO watch_universe VALUES (?,?,?,?,?,?,?)", [
        (d, "history", "A", "지니언스", None, "2026-11-25 거래대금 17위, +21.5%", "08:50"),
        (d, "history", "B", "매드업", None, "2026-11-17 거래대금 74위, +16.4%", "08:50"),
        (d, "history", "C", "미래에셋벤처투자", None, "2026-11-26 거래대금 24위, +22.9%", "08:50"),
        (d, "history", "X", "직접종목", None, "직접 추가(extra_codes)", "08:50")])
    sigs = [(d, "09:10", "A", "지니언스", 5.49, "상대강도", 80.0),          # 이력 + 상승 → 최근급등재상승(~10시)
            (d, "12:45", "B", "매드업", 6.87, "상대강도,주도주눌림", 91.0),   # 잘못 붙은 주도주눌림 → 고쳐짐(12시~)
            (d, "09:30", "C", "미래에셋벤처투자", -2.68, "", 89.0),          # 이력 + 하락 → 주도주눌림
            (d, "09:40", "X", "직접종목", 3.0, "약한상승", 89.0),            # 직접 추가는 이력으로 안 봄
            (d, "09:15", "E", "삼성생명", 8.7, "상대강도", 88.0),            # 이력 없음
            ("2026-11-10", "10:00", "Z", "옛종목", -1.0, "주도주눌림", None)]  # 그날 ② 기록 없음 → 그대로
    for dd, t, c, n, pct, tags, br in sigs:
        con.execute("INSERT INTO watch_signals2 (date, time, grp, code, name, kind, price, pct, tags, breadth) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)", (dd, t, "live", c, n, "매수", 10000, pct, tags, br))
        con.execute("INSERT INTO watch_outcomes (date, grp, time, code, name, entry, qty, rmax, tags, breadth) "
                    "VALUES (?,?,?,?,?,10000,10,0,?,?)", (dd, "live", t, c, n, tags, br))
    con.commit()
    watch.retag(con, cfg)
    tag = {r["code"]: r["tags"] for r in con.execute("SELECT code, tags FROM watch_outcomes")}
    assert tag["A"] == "상대강도,최근급등재상승"                    # 80% → 85% 기준에선 시장강세 아님
    assert tag["B"] == "상대강도,최근급등재상승,시장강세(상승 91%)"
    assert tag["C"].startswith("주도주눌림,하락중반등") and "최근급등재상승" not in tag["C"]
    assert "최근급등재상승" not in tag["X"] and "최근급등재상승" not in tag["E"]
    assert tag["Z"] == "주도주눌림,하락중반등"
    assert watch.retag(con, cfg) == 0
    p = watch.write_excel(cfg, con, dt.date(2026, 11, 30), {"live": pd.DataFrame(columns=watch.UNI_COLS)},
                          tmp_path / "w.xlsx")
    cats = {x[2]: x[3] for x in openpyxl.load_workbook(p)["태그별성과"].iter_rows(min_row=2, values_only=True)
            if x and x[0] == "①거래대금상위" and x[1] == "오늘"}
    assert cats["최근급등재상승"] == 2 and cats["최근급등재상승(~10시)"] == 1 and cats["최근급등재상승(12시~)"] == 1
    assert cats["최근급등재상승(10~12시)"] == 0 and cats["이력없음·상승중"] == 2 and cats["주도주눌림"] == 1
    assert cats["시장강세"] == 4 and cats["시장보통"] == 1


def test_price_levels_resistance_support_and_excel(tmp_path, monkeypatch):
    """가격대 분석: 신호 전 정보만으로 위 저항·아래 지지·손익비·위치(신고가/저항앞/지지근처), 일봉 받기, 엑셀 구분"""
    import openpyxl
    import pandas as pd
    from stock100 import levels, watch
    cfg, con = _watch_env(tmp_path, monkeypatch)
    days = list(pd.bdate_range(end="2026-11-30", periods=40))
    flat = [(10000, 10100, 9900, 10000, 100_000)] * 37
    a_bars = flat + [(10000, 12500, 9950, 12000, 1_000_000),       # 급등일 +20%
                     (12000, 12200, 11300, 11500, 400_000), (11500, 11800, 11200, 11400, 300_000)]   # 쉬는 이틀
    c_bars = flat[:5] + [(10000, 14000, 9950, 10000, 100_000)] + flat[6:37] + a_bars[37:]    # 예전 고점 14,000
    data = {"A": dict(zip(days, a_bars)) | {pd.Timestamp("2026-12-01"): (11450, 13000, 11300, 12800, 900_000)},
            "B": dict(zip(days, flat + flat[:3])) | {pd.Timestamp("2026-12-01"): (10050, 10900, 10000, 10800, 500_000)},
            "C": dict(zip(days, c_bars)) | {pd.Timestamp("2026-12-01"): (11500, 13500, 11400, 13000, 800_000)}}

    class Src:
        calls = []

        def ohlcv(self, code, start, end):
            self.calls.append(code)
            rows = [(d, *v) for d, v in data[code].items() if pd.Timestamp(start) <= d <= pd.Timestamp(end)]
            return pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"]).set_index("date")

    for code, name, px in (("A", "에이", 11600), ("B", "비", 10500), ("C", "씨", 12700)):
        con.execute("INSERT INTO watch_outcomes (date, grp, time, code, name, entry, qty, rmax, tags) "
                    "VALUES ('2026-12-01','live','09:10',?,?,?,10,0,'')", (code, name, px))
    for t, h, lo in (("09:00", 11650, 11420), ("09:05", 11600, 11450), ("09:15", 13000, 11600)):   # 09:15 는 신호 뒤
        con.execute("INSERT INTO minute_bars VALUES ('2026-12-01','A',?,?,?,?,?,0)", (t, lo, h, lo, h))
    con.commit()
    src = Src()
    assert levels.fetch_daily(con, src, cfg, quiet=True) == 3
    assert levels.fetch_daily(con, src, cfg, quiet=True) == 0 and len(src.calls) == 3      # 이미 받은 일봉은 다시 안 받음
    assert levels.fill(con, cfg) == 3
    a = dict(con.execute("SELECT * FROM watch_outcomes WHERE code='A'").fetchone())
    assert a["lv_res"] == "전일 고가 11,800" and a["lv_up"] == 1.72                  # 신호 뒤 13,000 고점은 안 씀
    assert a["lv_sup"] == "전일 종가 11,400" and a["lv_dn"] == 1.72        # 당일 시가·신호 전 고점·저점은 위치 계산에서 뺌
    assert a["lv_pos"] == "저항앞,지지근처" and a["lv_rr"] == 1.0
    assert a["lv_dayhi"] == 0.43                                           # 당일 신호 전 고점 11,650 까지 (참고 칸)
    c = dict(con.execute("SELECT * FROM watch_outcomes WHERE code='C'").fetchone())
    assert "급등일고가돌파" in c["lv_pos"] and "신고가" not in c["lv_pos"]       # 급등일 고가 12,500 위, 예전 고점 14,000 아래
    assert c["lv_res"].endswith("14,000") and c["lv_up"] == 10.24
    b = dict(con.execute("SELECT * FROM watch_outcomes WHERE code='B'").fetchone())
    assert b["lv_pos"] == "신고가" and b["lv_res"] == "상한가 13,000" and b["lv_up"] == 23.81
    assert b["lv_sup"].startswith("20일 고점") and b["lv_dn"] == 3.81 and b["lv_rr"] == 6.25
    assert any(abs(v - 10000) < 300 for v in levels.profile_levels(
        [dict(zip(("open", "high", "low", "close", "volume"), v)) for v in a_bars]))   # 오래 머문 1만원대 = 매물대

    p = watch.write_excel(cfg, con, dt.date(2026, 12, 1), {"live": pd.DataFrame(columns=watch.UNI_COLS)},
                          tmp_path / "w.xlsx")
    wb = openpyxl.load_workbook(p)
    head = [c.value for c in wb["신호성과"][1]]
    assert head[8:11] == ["상승비율 고점(%)", "코스닥(%)", "코스닥 고점대비(%p)"]
    assert head[11:18] == ["위치", "위 저항까지(%)", "위 저항", "아래 지지까지(%)", "아래 지지", "손익비", "당일 고점까지(%)"]
    cats = {x[2]: x[3] for x in wb["태그별성과"].iter_rows(min_row=2, values_only=True)
            if x and x[0] == "①거래대금상위" and x[1] == "오늘"}
    assert cats["[가격대] 신고가"] == 1 and cats["[가격대] 급등일고가돌파"] == 1 and cats["[가격대] 저항앞"] == 1
    assert cats["[위 여유] 10%↑"] == 1 and cats["[위 여유] 3%↓"] == 1     # 신고가(B)는 위 여유 구분에서 뺌 → 10%↑ 는 C
    assert cats["[조합] 위 10%↑ & 지지 3%↓"] == 1


def test_market_flow_record_and_turn_tags(tmp_path, monkeypatch):
    """12-02 같은 날: 아침 상승비율 92% → 78% / 코스닥 고점 대비 -1%p 이상 → 시장꺾임·지수꺾임 (신호 때와 지난 기록),
    5분마다 상승비율·지수 기록, 지난 날은 저장된 스냅샷으로 상승비율을 채움, 엑셀 '시장흐름'"""
    import openpyxl
    import pandas as pd
    from stock100 import watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 10, "fetch_n": 12}},
                                                            "tags": {"market_min_stocks": 5}}})

    def board(n_up):
        return pd.DataFrame([{"code": f"S{i}", "name": f"종목{i}", "price": 10000, "pct": 1.0 if i < n_up else -1.0,
                              "value": (100 - i) * 1e8, "rank": i + 1} for i in range(10)])

    class Feed:
        boards = [board(9), board(6)]
        idx = [{"KOSPI": (2600.0, 0.8), "KOSDAQ": (850.0, 1.5)}, {"KOSPI": (2590.0, 0.4), "KOSDAQ": (845.0, 0.3)}]

        def live_top(self, n):
            return self.boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame(columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

        def index_quotes(self):
            return self.idx.pop(0)

    tf = watch.TickFeed(Feed(), live_n=12, con=con, cfg=cfg)
    for t in ("09:30", "10:30"):
        tf.begin([], now=dt.datetime(2026, 12, 2, int(t[:2]), int(t[3:])))
    rows = [tuple(r) for r in con.execute("SELECT * FROM market_tick ORDER BY time")]
    assert rows == [("2026-12-02", "09:30", 90.0, 2600.0, 0.8, 850.0, 1.5), ("2026-12-02", "10:30", 60.0, 2590.0, 0.4, 845.0, 0.3)]
    st = watch.market_state(watch.market_series(con, "2026-12-02"), "10:30")
    assert st == {"br": 60.0, "br_peak": 90.0, "br_low": 60.0, "kq": 0.3, "kq_peak": 1.5, "kp": 0.4}
    assert watch.turn_tags({}, st) == ["시장꺾임(90→60)", "지수꺾임(코스닥 -1.2%p)"]
    assert watch.turn_tags({}, watch.market_state(watch.market_series(con, "2026-12-02"), "09:30")) == []
    # 장 시작(09:00) 값은 갱신 전이라 '그날 고점'에 넣지 않음
    con.execute("INSERT INTO market_tick VALUES ('2026-12-02','09:00',36.0,2500.0,0.0,860.0,2.0)")
    assert watch.market_state(watch.market_series(con, "2026-12-02"), "10:30")["kq_peak"] == 1.5

    # 지난 기록: market_tick 이 없는 날은 저장된 ① 스냅샷으로 상승비율을 채우고 시장꺾임을 붙임 (지수는 없음)
    d = "2026-11-28"
    for t, n_up in (("09:30", 10), ("10:30", 7)):
        for i in range(10):
            con.execute("INSERT INTO watch_ticks2 (date, time, grp, code, name, price, pct, value, mk_rank) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", (d, t, "live", f"S{i}", f"종목{i}", 10000, 1.0 if i < n_up else -1.0,
                                                       1e9, i + 1))
    for dd, t in ((d, "10:30"), ("2026-12-02", "10:30"), ("2026-12-02", "09:30")):
        con.execute("INSERT INTO watch_outcomes (date, grp, time, code, name, entry, qty, rmax, tags) "
                    "VALUES (?,?,?,?,?,10000,10,0,'상대강도')", (dd, "live", t, "S1", "종목1"))
    con.commit()
    watch.retag(con, cfg)
    tag = {(r["date"], r["time"]): r["tags"] for r in con.execute("SELECT date, time, tags FROM watch_outcomes")}
    assert tag[(d, "10:30")] == "상대강도,시장꺾임(100→70)"
    assert tag[("2026-12-02", "10:30")] == "상대강도,시장꺾임(90→60),지수꺾임(코스닥 -1.2%p)"
    assert tag[("2026-12-02", "09:30")] == "상대강도,시장강세(상승 90%)"
    assert watch.retag(con, cfg) == 0
    p = watch.write_excel(cfg, con, dt.date(2026, 12, 2), {"live": pd.DataFrame(columns=watch.UNI_COLS)}, tmp_path / "w.xlsx")
    wb = openpyxl.load_workbook(p)
    flow = list(wb["시장흐름"].iter_rows(min_row=2, values_only=True))
    assert flow[1][:4] == ("10:30", 60.0, 90.0, -30.0) and flow[1][8] == "시장꺾임(90→60),지수꺾임(코스닥 -1.2%p)"
    cats = {x[2]: x[3] for x in wb["태그별성과"].iter_rows(min_row=2, values_only=True)
            if x and x[0] == "①거래대금상위" and x[1] == "누적"}
    assert cats["시장꺾임"] == 2 and cats["지수꺾임"] == 1 and cats["꺾임 없음"] == 1
    assert cats["[지수] 코스닥 플러스"] == 2 and cats["[지수] 코스닥 마이너스"] == 0     # 11-28 은 지수 기록 없음
    assert "하루2회시뮬레이션" in wb.sheetnames


def test_upper_limit_signal_excluded(tmp_path, monkeypatch):
    """12-04 신성델타테크 +29.97%: 상한가 종목은 살 수 없으니 매수 신호에서 빼고(주목은 남김), 지난 기록은 성과에서 뺀다"""
    import pandas as pd
    from stock100 import evaluate, watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"live": {"top_n": 6, "fetch_n": 8}}}})

    def board(rows):
        return pd.DataFrame([{"code": c, "name": n, "price": p, "pct": r, "value": v * 1e8, "rank": i + 1}
                             for i, (c, n, p, r, v) in enumerate(rows)])

    fill = [(f"F{i}", f"가{i}", 10000, 0.0, 900 - i * 100) for i in range(4)]
    boards = [board(fill + [("U", "상한가종목", 12500, 25.0, 300), ("N", "보통종목", 10000, 3.0, 200)]),
              board([("U", "상한가종목", 12990, 29.9, 1000), ("N", "보통종목", 10200, 5.0, 950)] + fill)]

    class Feed:
        def live_top(self, n):
            return boards.pop(0)

        def quotes(self, codes):
            return pd.DataFrame(columns=["code", "name", "price", "pct", "value", "strength"])

        def market_rank(self, n=300):
            return {}

    tf = watch.TickFeed(Feed(), live_n=8, con=con, cfg=cfg)
    w = watch.Watcher(cfg, con, tf, pd.DataFrame(columns=watch.UNI_COLS), dt.date(2026, 12, 4), "live")
    for k in range(2):
        tf.begin([])
        r = w.tick(dt.datetime(2026, 12, 4, 10, 15 + 5 * k))
    kinds = {(s["code"], s["kind"]) for s in r["signals"]}
    assert ("U", "주목") in kinds and ("U", "매수") not in kinds and ("N", "매수") in kinds

    # 예전 기록에 남은 상한가 매수 → '상한가' 표시가 붙고 성과 계산에서 빠짐
    con.execute("INSERT INTO watch_signals2 (date, time, grp, code, name, kind, price, pct) "
                "VALUES ('2026-12-03','10:15','live','Z','신성델타테크','매수',42500,29.97)")
    con.execute("INSERT INTO watch_outcomes (date, grp, time, code, name, entry, qty, rmax, tags) "
                "VALUES ('2026-12-03','live','10:15','Z','신성델타테크',42500,10,0,'')")
    con.commit()
    watch.retag(con, cfg)
    assert con.execute("SELECT tags FROM watch_outcomes WHERE code='Z'").fetchone()[0] == "상한가"
    assert all(o["code"] != "Z" for o in evaluate.evaluate(con, cfg))


def test_two_trades_a_day_simulation(tmp_path, monkeypatch):
    """하루 2번: 규칙을 통과한 신호 중 시간순 먼저 2종목 (같은 시각이면 5분 대금 큰 쪽, 같은 종목 하루 한 번)"""
    from stock100 import sim
    cfg, con = _watch_env(tmp_path, monkeypatch)

    def row(d, t, code, br, sc, cf, fx, tags="", pos="중간", grp="live"):
        return {"date": d, "grp": grp, "time": t, "code": code, "name": code, "breadth": br, "tags": tags, "lv_pos": pos,
                "strat": {"stopclose": (sc, "", ""), "confirm": (cf, "", ""), "fixed": (fx, "", "")}}

    d1, d2 = "2026-12-03", "2026-12-04"
    rows = [row(d1, "09:10", "A", 90, 5, 2, 3), row(d1, "09:10", "B", 90, -3, -1, -3, tags="전일급등(+20%)"),
            row(d1, "09:10", "A", 90, 5, 2, 3, grp="history"),                       # 같은 종목 → 한 번만
            row(d1, "09:15", "C", 70, 8, 6, 3), row(d1, "09:20", "D", 88, -3, -1, -3, pos="신고가"),
            row(d1, "09:30", "E", 90, 4, 1, 3), row(d2, "10:00", "F", 50, -3, -1, -3)]
    dval = {(d1, "live", "09:10", "B"): 90e8, (d1, "live", "09:10", "A"): 30e8}
    res = sim.simulate(rows, cfg, dval)
    by = {(s["rule"][0], s["exit"]): s for s in res["summary"]}
    pk = {(dd["rule"][0], dd["date"]): [r["code"] for r in dd["picks"]] for dd in res["daily"]}
    assert pk[("A", d1)] == ["B", "A"] and pk[("A", d2)] == ["F"]                 # 09:10 동시 → 대금 큰 B 먼저
    assert pk[("B", d1)] == ["B", "A"] and pk[("B", d2)] == []                    # 시장강세(85%↑)만
    assert pk[("C", d1)] == ["A", "E"]                                            # 전일급등 B·신고가 D 제외, C 는 70%
    a, c = by[("A", "-3% 손절 + 종가 보유")], by[("C", "-3% 손절 + 종가 보유")]
    assert (a["trades"], a["sum"], a["days"], a["all_days"], a["worst"]) == (3, -1.0, 2, 2, -3.0)
    assert (c["trades"], c["sum"], c["won"], c["win"]) == (2, 9.0, 180_000, 100.0)   # 1회 200만원 × 9%
    assert (a["first"], a["second"]) == (1.0, -3.0)                               # 앞 절반 날 / 뒤 절반 날

    # E = B 먼저 + D2: 두 규칙 신호를 합쳐 시간순 2개, 같은 시각이면 B 먼저 (그날 B 가 올지는 미리 모름)
    e1, e2 = "2026-12-07", "2026-12-10"
    rows2 = [row(e1, "09:10", "S1", 90, 5, 2, 3), row(e1, "09:10", "L1", 90, 1, 1, 1, grp="alley"),
             row(e1, "09:10", "S2", 88, 4, 1, 3), row(e1, "10:30", "L2", 70, 2, 1, 1, grp="alley"),
             row(e2, "09:12", "L3", 60, -3, -1, -3, tags="시장하락중(약세 38%)", grp="alley"),     # 보류 → 빼기
             row(e2, "09:15", "L4", 70, 10, 2, 3, grp="alley"), row(e2, "09:30", "S3", 90, -3, -1, -3),
             row(e2, "09:30", "S4", 70, 2, 1, 1), row(e2, "09:40", "L5", 70, 1, 1, 1, grp="alley")]
    res2 = sim.simulate(rows2, cfg)
    pk2 = {(dd["rule"][0], dd["date"]): [r["code"] for r in dd["picks"]] for dd in res2["daily"]}
    assert pk2[("E", e1)] == ["S1", "S2"]          # 09:10 B 둘 + D2 하나 → 같은 시각이면 B 먼저
    assert pk2[("E", e2)] == ["L4", "S3"]          # D2 가 먼저 오면 D2, 그다음 B (S4 는 시장강세 아님)
    e = {s["exit"]: s for s in res2["summary"] if s["rule"].startswith("E")}
    assert (e["-3% 손절 + 종가 보유"]["trades"], e["-3% 손절 + 종가 보유"]["sum"]) == (4, 16.0)
    assert "길목 손절·목표" not in e                 # B 신호에는 길목 손절·목표가 없음


def test_alley_watch_levels_events_and_results(tmp_path, monkeypatch):
    """④ 길목: 단골 종목 고르기 → 일봉으로 길목(여러 번 받친 저가·매물대·급등일) → 도착·매수 후보·이탈,
    09:10~14:30 만, 다시 켜도 이어짐, '길목 손절·목표' 매도, 시뮬레이션 규칙 D, 엑셀 '길목' 시트"""
    import openpyxl
    import pandas as pd
    from stock100 import alley, evaluate, levels, sim, watch
    from stock100.util import iso
    cfg, con = _watch_env(tmp_path, monkeypatch)
    today = dt.date(2026, 12, 7)
    # 단골: 11월 말~12월 초 매수 신호 3일 이상인 A, B, C / 2일뿐인 D 는 제외 / ② 급등 이력 E 는 포함
    for code, name, days_ in (("A", "에이", 4), ("B", "비", 3), ("C", "씨", 3), ("D", "디", 2)):
        for i in range(days_):
            con.execute("INSERT INTO watch_signals2 (date, time, grp, code, name, kind, price) VALUES (?,?,?,?,?,?,?)",
                        (f"2026-12-0{i + 1}", "09:30", "live", code, name, "매수", 10000))
    con.commit()
    reg = alley.regulars(con, cfg, today, dt.date(2026, 11, 20), {"E": "이"})
    assert [s["code"] for s in reg] == ["A", "B", "C", "E"] and reg[-1]["why"] == "② 최근 급등 이력"

    # 길목: 1만원에서 저가가 4번 받침 (종가는 위) → '저점 4번 지지 10,000'
    days = list(pd.bdate_range(end="2026-12-04", periods=40))
    bars = []
    for i, d in enumerate(days):
        low = 10000 if i in (5, 15, 25, 35) else 10400 + (i % 3) * 50
        bars.append((d, low + 300, low + 900, low, low + 500, 100_000))

    class Src:
        def ohlcv(self, code, start, end):
            rows = [b for b in bars if pd.Timestamp(start) <= b[0] <= pd.Timestamp(end)]
            return pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"]).set_index("date")

    assert levels.fetch_codes(con, Src(), cfg, ["A"], dt.date(2026, 12, 6)) == 1
    hist = levels.history(con, "A", today, 60)
    lv = levels.alley_levels(hist, cfg)
    assert {"price": 10000, "kind": "저점 4번 지지", "touches": 4} in lv
    assert [x["price"] for x in lv] == sorted((x["price"] for x in lv), reverse=True)   # 위(가까운 길목)부터

    # 장중: A = 10,600 → 10,080 도착 → 10,020 저점 → 10,120 반등 + 대금 증가 = 매수 후보
    #       B = 21,000 → 20,100 도착 → 19,600 (-2%) 이탈 / C = 14:35 에 반등해도 매수 안 함
    lv_by = {"A": [{"price": 10000, "kind": "저점 4번 지지", "touches": 4}],
             "B": [{"price": 20000, "kind": "매물대", "touches": 1}],
             "C": [{"price": 5000, "kind": "저점 3번 지지", "touches": 3}]}
    res_by = {"A": [9800.0, 10500.0, 11200.0], "B": [], "C": []}
    ticks = {"09:15": {"A": (10600, 1e9), "B": (21000, 1e9), "C": (5300, 1e9)},
             "09:20": {"A": (10080, 1.5e9), "B": (20100, 1.5e9), "C": (5300, 1.1e9)},
             "09:25": {"A": (10020, 1.7e9), "B": (19600, 1.7e9), "C": (5300, 1.2e9)},
             "09:30": {"A": (10120, 2.2e9), "B": (20100, 2.2e9), "C": (5300, 1.3e9)},
             "14:30": {"A": (10200, 3e9), "B": (20100, 3e9), "C": (5040, 1.4e9)},
             "14:35": {"A": (10200, 3.1e9), "B": (20100, 3.1e9), "C": (5100, 2.0e9)}}

    class Feed:
        cur = {}

        def quotes(self, codes):
            return pd.DataFrame([{"code": c, "name": c, "price": p, "pct": 1.0, "value": v, "strength": None}
                                 for c, (p, v) in self.cur.items() if c in codes])

    feed = Feed()
    stocks = [{"code": c, "name": n, "days": 3, "why": "최근 매수 신호 3일"} for c, n in (("A", "에이"), ("B", "비"), ("C", "씨"))]
    aw = alley.AlleyWatcher(cfg, con, feed, stocks, lv_by, res_by, today)
    events = []
    for hm, cur in ticks.items():
        if hm == "09:30":      # 중간에 껐다 켜도 도착·저점 상태를 이어받음
            aw = alley.AlleyWatcher(cfg, con, feed, stocks, lv_by, res_by, today)
        feed.cur = cur
        r = aw.tick(dt.datetime.combine(today, dt.time(int(hm[:2]), int(hm[3:]))))
        events += [(hm, s["code"], s["kind"]) for s in r["signals"]]
    assert events == [("09:20", "A", "주목"), ("09:20", "B", "주목"), ("09:25", "B", "이탈"), ("09:30", "A", "매수"),
                      ("14:30", "C", "주목")]                         # C 는 14:35 반등이지만 14:30 이후라 매수 없음
    o = dict(con.execute("SELECT * FROM watch_outcomes WHERE grp='alley'").fetchone())
    assert (o["code"], o["entry"], o["alley_level"], o["alley_stop"], o["alley_target"]) == ("A", 10120, 10000, 9800.0, 10500.0)
    assert o["tags"] == "길목 10,000(저점 4번 지지)"

    # 매도: 목표가(가장 가까운 위 저항 10,500) 에 먼저 닿으면 목표 도달
    for t, h, lo, c in (("09:31", 10300, 10050, 10250), ("10:40", 11250, 10900, 11100)):
        con.execute("INSERT INTO minute_bars VALUES (?,?,?,?,?,?,?,0)", (iso(today), "A", t, c, h, lo, c))
    con.commit()
    ev = [r for r in evaluate.evaluate(con, cfg) if r["grp"] == "alley"][0]
    assert ev["strat"]["alley"][:2] == (3.75, "목표 도달")
    # 시뮬레이션: 규칙 D 는 길목 매수 후보만, A~C 에는 섞이지 않음
    res = sim.simulate(evaluate.evaluate(con, cfg), cfg)
    d_rows = [s for s in res["summary"] if s["rule"].startswith("D")]
    assert any(s["exit"] == "길목 손절·목표" and s["trades"] == 1 and s["sum"] == 3.75 for s in d_rows)
    assert all(s["trades"] == 0 for s in res["summary"] if s["rule"].startswith("A"))
    con.executemany("INSERT INTO alley_levels VALUES (?,?,?,?,?,?,?)",
                    [(iso(today), c, n, lvs[0]["price"], lvs[0]["kind"], lvs[0]["touches"], "최근 매수 신호 3일")
                     for (c, n), lvs in zip((("A", "에이"), ("B", "비"), ("C", "씨")), lv_by.values())])
    con.commit()
    p = watch.write_excel(cfg, con, today, {"alley": aw.uni}, tmp_path / "w.xlsx")
    rows = {r[0]: r for r in openpyxl.load_workbook(p)["길목"].iter_rows(min_row=2, values_only=True) if r and r[1]}
    assert rows["에이"][3] == 10000 and "09:20 도착 → 09:30 매수 후보" == rows["에이"][8]
    assert rows["비"][8] == "09:20 도착 → 09:25 이탈"


def test_alley_manual_levels_and_market_gate(tmp_path, monkeypatch):
    """직접 지정 골목(손절·목표 포함, 신호 없어도 단골) + 시장꺾임 뒤 회복 전에는 🟠 보류, 상승비율이 최저보다 10%p 오르면 🟢 매수.
    보류도 성과 기록 → 시뮬레이션 D(전부) 와 D2(시장 회복 뒤만) 비교 (12-07: 하락 중 한진칼 / 회복 뒤 에이엘로봇)"""
    import openpyxl
    import pandas as pd
    from stock100 import alley, sim, watch, evaluate
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"alley": {"manual": {
        263860: [{"price": 45300, "stop": 44000, "target": 50200}, 50500], "100790": "18000"}}}}})
    man = alley.manual_levels(cfg)
    assert man["263860"] == [{"price": 50500, "kind": "직접 지정", "touches": None, "stop": None, "target": None},
                             {"price": 45300, "kind": "직접 지정", "touches": None, "stop": 44000.0, "target": 50200.0}]
    assert man["100790"][0]["price"] == 18000
    con.execute("INSERT INTO watch_signals2 (date, time, grp, code, name, kind, price) "
                "VALUES ('2026-12-03','09:30','live','263860','지니언스','매수',47000)")
    con.commit()
    today = dt.date(2026, 12, 8)
    reg = alley.regulars(con, cfg, today, dt.date(2026, 11, 20))
    assert [(s["code"], s["why"]) for s in reg] == [("263860", "직접 지정 · 신호 1일"), ("100790", "직접 지정")]

    class Src:                         # 일봉이 없어도 직접 지정 골목으로 감시
        def ohlcv(self, code, start, end):
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

    class Feed:
        cur = {}

        def quotes(self, codes):
            return pd.DataFrame([{"code": c, "name": c, "price": p, "pct": 0.0, "value": v, "strength": None}
                                 for c, (p, v) in self.cur.items() if c in codes])

    feed = Feed()
    aw = alley.build(cfg, con, Src(), feed, today, dt.date(2026, 11, 20), quiet=True)
    assert set(aw.codes) == {"263860", "100790"} and aw.levels["263860"][1]["kind"] == "직접 지정"
    # 시장: 09:05 88% → 09:30 64% (꺾임, 회복 전) → 10:00 44% (최저) → 10:30 56% (+12%p 회복)
    for t, br in (("09:05", 88), ("09:15", 85), ("09:20", 80), ("09:25", 70), ("09:30", 64), ("09:35", 60),
                  ("10:00", 44), ("10:30", 56), ("11:00", 70)):
        con.execute("INSERT INTO market_tick (date, time, breadth) VALUES (?,?,?)", (watch.iso(today), t, br))
    con.commit()
    ticks = [("09:15", 46200, 1.0e9), ("09:20", 45500, 1.2e9), ("09:25", 45400, 1.35e9), ("09:30", 45700, 1.6e9),
             ("09:35", 45500, 1.7e9), ("10:00", 45350, 1.8e9), ("10:30", 45700, 2.2e9), ("11:00", 46000, 2.5e9)]
    events = []
    for hm, px, val in ticks:
        feed.cur = {"263860": (px, val), "100790": (19000, val)}
        r = aw.tick(dt.datetime.combine(today, dt.time(int(hm[:2]), int(hm[3:]))))
        events += [(hm, s["kind"], s["tags"]) for s in r["signals"]]
    assert events == [("09:20", "주목", "길목 45,300(직접 지정)"),
                      ("09:30", "보류", "길목 45,300(직접 지정),시장하락중(64·최저 64)"),
                      ("10:30", "매수", "길목 45,300(직접 지정),시장회복(44→56)")]
    rows = {r["time"]: dict(r) for r in con.execute("SELECT * FROM watch_outcomes WHERE grp='alley'")}
    assert (rows["10:30"]["alley_stop"], rows["10:30"]["alley_target"]) == (44000.0, 50200.0)   # 직접 지정 손절·목표
    watch.retag(con, cfg)                                          # 저장된 시장 흐름으로 다시 계산해도 같은 표시
    tags = {r["time"]: r["tags"] for r in con.execute("SELECT time, tags FROM watch_outcomes WHERE grp='alley'")}
    assert "시장하락중(64·최저 64)" in tags["09:30"] and "시장회복(44→56)" in tags["10:30"]
    assert watch.retag(con, cfg) == 0                         # 다시 돌려도 그대로 (쉼표 조각이 쌓이지 않음)
    ev = evaluate.evaluate(con, cfg)
    res = sim.simulate(ev, cfg)
    pk = {dd["rule"].split()[0]: [r["time"] for r in dd["picks"]] for dd in res["daily"]}
    assert pk["D"] == ["09:30"] and pk["D2"] == ["10:30"]            # D = 먼저 온 보류 포함 / D2 = 회복 뒤만
    p = watch.write_excel(cfg, con, today, {"alley": aw.uni}, tmp_path / "w.xlsx")
    st = {r[1]: r[8] for r in openpyxl.load_workbook(p)["길목"].iter_rows(min_row=2, values_only=True) if r and r[1]}
    assert st["263860"].endswith("09:20 도착 → 09:30 매수 보류(시장 하락 중) → 10:30 매수 후보")
    hist = {r[1]: r[4] for r in openpyxl.load_workbook(p)["길목매수기록"].iter_rows(min_row=2, values_only=True) if r and r[1]}
    assert hist == {"10:30": "매수 후보", "09:30": "매수 보류(꺾임 뒤)"}


def test_alley_weak_market_hold(tmp_path, monkeypatch):
    """시장약세(상승비율 40% 이하)면 꺾임이 없어도 🟠 보류, 40% 를 넘으면 🟢 매수 (12-11: 장 시작부터 28~41% 라
    '꺾임'이 없어 통과한 길목 매수 7건 -2.28%). 설정으로 끌 수 있고, 태그별성과에서 보류 이유를 나눠 봄"""
    import openpyxl
    import pandas as pd
    from stock100 import alley, evaluate, sim, watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"alley": {"manual": {
        "263860": [{"price": 45300, "stop": 44000, "target": 50200}]}}}}})
    st = lambda br, low=None, peak=None: {"br": br, "br_low": low if low is not None else br,
                                          "br_peak": peak if peak is not None else br}
    assert alley.gate_from_state(cfg, st(31)) == (False, "시장하락중(약세 31%)")
    assert alley.gate_from_state(cfg, st(40)) == (False, "시장하락중(약세 40%)")
    assert alley.gate_from_state(cfg, st(41)) == (True, "")
    assert alley.gate_from_state(cfg, st(35, low=20, peak=60)) == (False, "시장하락중(약세 35%)")   # 회복해도 약세면 보류
    assert alley.gate_from_state(cfg, st(64, low=64, peak=88)) == (False, "시장하락중(64·최저 64)")   # 기존 꺾임 보류 그대로
    off = Config.load(None, {"data_dir": str(tmp_path), "watch": {"groups": {"alley": {"hold_on_weak_market": False}}}})
    assert alley.gate_from_state(off, st(31)) == (True, "")

    class Src:
        def ohlcv(self, code, start, end):
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

    class Feed:
        cur = {}

        def quotes(self, codes):
            return pd.DataFrame([{"code": c, "name": c, "price": p, "pct": 0.0, "value": v, "strength": None}
                                 for c, (p, v) in self.cur.items() if c in codes])

    today = dt.date(2026, 12, 11)
    for t, br in (("09:05", 30), ("09:15", 32), ("09:20", 33), ("09:25", 34), ("09:30", 35), ("09:35", 38), ("10:00", 45)):
        con.execute("INSERT INTO market_tick (date, time, breadth) VALUES (?,?,?)", (watch.iso(today), t, br))
    con.commit()
    feed = Feed()
    aw = alley.build(cfg, con, Src(), feed, today, dt.date(2026, 11, 20), quiet=True)
    events = []
    for hm, px, val in (("09:15", 46200, 1.0e9), ("09:20", 45500, 1.2e9), ("09:25", 45400, 1.35e9),
                        ("09:30", 45700, 1.6e9), ("09:35", 45800, 1.9e9), ("10:00", 46000, 2.3e9),
                        ("10:30", 46300, 2.5e9)):
        feed.cur = {"263860": (px, val)}
        events += [(hm, s["kind"], s["tags"]) for s in aw.tick(dt.datetime.combine(today, dt.time(int(hm[:2]), int(hm[3:]))))["signals"]]
    assert events == [("09:20", "주목", "길목 45,300(직접 지정)"),
                      ("09:30", "보류", "길목 45,300(직접 지정),시장하락중(약세 35%)"),
                      ("10:00", "매수", "길목 45,300(직접 지정)")]
    watch.retag(con, cfg)
    tags = {r["time"]: r["tags"] for r in con.execute("SELECT time, tags FROM watch_outcomes WHERE grp='alley'")}
    assert "시장하락중(약세 35%)" in tags["09:30"] and "시장하락중" not in tags["10:00"]
    assert watch.retag(con, cfg) == 0
    res = sim.simulate(evaluate.evaluate(con, cfg), cfg)
    pk = {dd["rule"].split()[0]: [r["time"] for r in dd["picks"]] for dd in res["daily"]}
    assert pk["D"] == ["09:30"] and pk["D2"] == ["10:00"]            # D = 먼저 온 보류 (같은 종목 하루 한 번)
    p = watch.write_excel(cfg, con, today, {"alley": aw.uni}, tmp_path / "w.xlsx")
    cats = {x[2]: x[3] for x in openpyxl.load_workbook(p)["태그별성과"].iter_rows(min_row=2, values_only=True)
            if x and x[0] == "④길목" and x[1] == "누적"}
    assert cats["[길목] 시장 하락 중(보류)"] == 1 and cats["[길목] 보류: 시장약세"] == 1
    assert cats["[길목] 보류: 꺾임 뒤 회복 전"] == 0 and cats["[길목] 시장 회복 뒤"] == 1
    hist = [r for r in openpyxl.load_workbook(p)["길목매수기록"].iter_rows(min_row=2, values_only=True) if r and r[1]]
    assert [(r[1], r[4]) for r in hist] == [("10:00", "매수 후보"), ("09:30", "매수 보류(시장약세)")]   # 최근 것부터
    assert hist[0][5:12] == (46000, 45300, "직접 지정", round((46000 / 45300 - 1) * 100, 2), 44000, 50200, 45)


def test_alley_exhaustion_then_inflow_tag(tmp_path, monkeypatch):
    """⚡ 매도소진→재유입: 길목에 닿기 전 5분 대금이 말랐다가(그날 평균의 절반 이하) 매수 때 2.5배↑·5억↑ 터짐.
    지니언스 12-07 09:35 (47억→138억), 12-09 13:50 (17억→107억) 은 표시, 꾸준한 대금·작은 반등은 표시 안 함"""
    import pandas as pd
    from stock100 import alley, evaluate, sim, watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"alley": {"manual": {"263860": [10000]}}}}})
    E = 1e8
    d1207 = [("09:05", 284), ("09:10", 207), ("09:15", 249), ("09:20", 169), ("09:25", 114), ("09:30", 47), ("09:35", 138)]
    assert alley.exhaustion_tag([(t, v * E) for t, v in d1207], cfg) == "매도소진→재유입(47억→138억)"
    d1209 = [("09:05", 326), ("09:10", 369), ("09:15", 201), ("09:20", 85), ("10:00", 46), ("11:00", 9), ("12:30", 8),
             ("12:45", 6), ("13:00", 7), ("13:20", 17), ("13:25", 25), ("13:30", 44), ("13:35", 33), ("13:40", 27),
             ("13:45", 33), ("13:50", 107)]
    assert alley.exhaustion_tag([(t, v * E) for t, v in d1209], cfg) == "매도소진→재유입(17억→107억)"
    steady = [("09:05", 50), ("09:10", 52), ("09:15", 48), ("09:20", 51), ("09:25", 49), ("09:30", 55)]
    assert alley.exhaustion_tag([(t, v * E) for t, v in steady], cfg) is None
    small = d1207[:-1] + [("09:35", 90)]                              # 47억 → 90억 = 1.9배 → 아님
    assert alley.exhaustion_tag([(t, v * E) for t, v in small], cfg) is None

    # 장중: 길목 10,000 에 내려오며 대금 30→25→20→4→2억 (마름) → 09:45 반등하며 20억 → 매수 후보 + ⚡
    today = dt.date(2026, 12, 10)

    class Feed:
        cur = {}

        def quotes(self, codes):
            return pd.DataFrame([{"code": c, "name": "지니언스", "price": p, "pct": 0.0, "value": v, "strength": None}
                                 for c, (p, v) in self.cur.items() if c in codes])

    class Src:
        def ohlcv(self, code, start, end):
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

    feed = Feed()
    aw = alley.build(cfg, con, Src(), feed, today, dt.date(2026, 11, 20), quiet=True)
    got = []
    for hm, px, val in (("09:15", 10600, 50e8), ("09:20", 10300, 80e8), ("09:25", 10200, 105e8), ("09:30", 10150, 125e8),
                        ("09:35", 10080, 129e8), ("09:40", 10020, 131e8), ("09:45", 10120, 151e8), ("10:00", 10400, 160e8)):
        feed.cur = {"263860": (px, val)}
        got += [(hm, s["kind"], s["tags"]) for s in aw.tick(dt.datetime.combine(today, dt.time(int(hm[:2]), int(hm[3:]))))["signals"]]
    assert got == [("09:35", "주목", "길목 10,000(직접 지정)"),
                   ("09:45", "매수", "길목 10,000(직접 지정),매도소진→재유입(2.0억→20억)")]
    watch.retag(con, cfg)                                       # 저장된 5분 대금으로 다시 계산해도 같음
    tags = con.execute("SELECT tags FROM watch_outcomes WHERE grp='alley'").fetchone()[0]
    assert tags.endswith("매도소진→재유입(2.0억→20억)")
    assert watch.retag(con, cfg) == 0
    res = sim.simulate(evaluate.evaluate(con, cfg), cfg)
    d3 = [dd for dd in res["daily"] if dd["rule"].startswith("D3")]
    assert [r["time"] for r in d3[0]["picks"]] == ["09:45"]


def test_alley_shakeout_then_recover_tag(tmp_path, monkeypatch):
    """🔁 털고회복: 매수 직전 20분 안 1분봉 저가가 길목 -0.2~-3% 를 찍고 5분 안에 종가로 회복, 그 사이 1분 거래량이
    그 전 30분 중간값의 2배↑ (호가창 '매수잔량 한방에 털리고 재상승'). 신호 시각 봉은 보지 않음 (미래 정보 없음)"""
    import openpyxl
    import pandas as pd
    from stock100 import alley, evaluate, sim, watch
    from stock100.util import iso
    cfg, con = _watch_env(tmp_path, monkeypatch, {"watch": {"groups": {"alley": {"manual": {"263860": [10000]}}}}})

    def day(sweep_low=9930, sweep_vol=4000, rec_close=10010, last_close=10100, sweep_t="09:41", rec_vol=2500):
        bars = [(f"09:{m:02d}", 10150, 10200, 1000) for m in range(0, 45)]
        i = int(sweep_t[3:])
        bars[i] = (sweep_t, sweep_low, 9980, sweep_vol)
        bars[i + 1] = (bars[i + 1][0], min(10000, sweep_low + 60), rec_close, rec_vol)
        for k in range(i + 2, 45):
            bars[k] = (bars[k][0], 10040, last_close, 1200)
        return bars

    tag = lambda bars, hm="09:45": alley.shakeout_tag(bars, 10000, hm, cfg)
    assert tag(day()) == "털고회복(09:41 -0.7%·거래량 4.0배)"
    assert tag(day(sweep_low=9990)) is None                      # -0.1%: 길목에 닿기만 함 → 털기 아님
    assert tag(day(sweep_low=9650)) is None                      # -3.5%: 너무 깊음 → 진짜 이탈
    assert tag(day(sweep_vol=1500, rec_vol=1800)) is None        # 거래량 1.8배 → 털린 물량이 없음
    assert tag(day(rec_close=9990, last_close=9995)) is None     # 길목 위로 못 돌아옴
    late = day(rec_close=9990)                                   # 09:42 회복 실패 → 09:47 에야 길목 위 (5분 넘음)
    late[43:45] = [("09:43", 9970, 9990, 1200), ("09:44", 9970, 9990, 1200)]
    late += [("09:45", 9980, 9995, 900), ("09:46", 9980, 9995, 900), ("09:47", 9990, 10020, 900)]
    assert tag(late, "09:50") is None
    assert tag(day(last_close=9990)) is None                     # 신호 직전 다시 길목 아래
    assert tag(day(sweep_t="09:43"), "09:43") is None            # 신호 시각 이후 봉은 안 봄
    assert tag(day(), "10:10") is None                           # 20분보다 전에 털림

    # 장중: 길목 10,000 에 내려와(09:35 도착) 09:45 반등 매수 → 그 순간 1분봉을 받아 🔁 표시
    today = dt.date(2026, 12, 14)
    bars = day()

    class Feed:
        cur = {}

        def quotes(self, codes):
            return pd.DataFrame([{"code": c, "name": "지니언스", "price": p, "pct": 0.0, "value": v, "strength": None}
                                 for c, (p, v) in self.cur.items() if c in codes])

    class Src:
        calls = 0

        def ohlcv(self, code, start, end):
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

        def minute_bars(self, code, date):
            Src.calls += 1
            return pd.DataFrame([{"time": t, "open": c, "high": c, "low": lo, "close": c, "volume": v}
                                 for t, lo, c, v in bars])

    feed = Feed()
    aw = alley.build(cfg, con, Src(), feed, today, dt.date(2026, 11, 20), quiet=True)
    got = []
    for i, (hm, px) in enumerate((("09:15", 10600), ("09:20", 10300), ("09:25", 10200), ("09:30", 10150),
                                  ("09:35", 10080), ("09:40", 10020), ("09:45", 10120), ("10:00", 10400))):
        feed.cur = {"263860": (px, (i + 1) * 10e8)}
        got += [(hm, s["kind"], s["tags"]) for s in aw.tick(dt.datetime.combine(today, dt.time(int(hm[:2]), int(hm[3:]))))["signals"]]
    assert got == [("09:35", "주목", "길목 10,000(직접 지정)"),
                   ("09:45", "매수", "길목 10,000(직접 지정),털고회복(09:41 -0.7%·거래량 4.0배)")]
    assert Src.calls == 1                                        # 매수·보류 때만 1분봉을 받음

    # 저녁: 받아 둔 1분봉으로 다시 계산 (장중에 못 붙였어도 붙음), 1분봉이 없는 날은 있던 표시를 그대로 둠
    con.execute("UPDATE watch_outcomes SET tags='길목 10,000(직접 지정)' WHERE grp='alley'")
    con.executemany("INSERT INTO minute_bars VALUES (?,?,?,?,?,?,?,?)",
                    [(iso(today), "263860", t, c, c, lo, c, v) for t, lo, c, v in bars])
    con.commit()
    watch.retag(con, cfg)
    tags = con.execute("SELECT tags FROM watch_outcomes WHERE grp='alley'").fetchone()[0]
    assert tags.endswith("털고회복(09:41 -0.7%·거래량 4.0배)")
    assert watch.retag(con, cfg) == 0
    con.execute("DELETE FROM minute_bars")
    con.commit()
    assert watch.retag(con, cfg) == 0
    p = watch.write_excel(cfg, con, today, {"alley": aw.uni}, tmp_path / "w.xlsx")
    cats = {x[2]: x[3] for x in openpyxl.load_workbook(p)["태그별성과"].iter_rows(min_row=2, values_only=True)
            if x and x[0] == "④길목" and x[1] == "누적"}
    assert cats["[길목] 털고 회복"] == 1 and cats["[길목] 털기 없음"] == 0
    res = sim.simulate(evaluate.evaluate(con, cfg), cfg)            # D4 = D2 + 털고회복
    d4 = [dd for dd in res["daily"] if dd["rule"].startswith("D4")]
    assert [r["time"] for r in d4[0]["picks"]] == ["09:45"]
    assert any(s["rule"].startswith("D4") and s["exit"] == "길목 손절·목표" and s["trades"] == 1 for s in res["summary"])
    ws = openpyxl.load_workbook(p)["길목매수기록"]                   # 어느 날 어느 종목이 털고회복이었나
    assert [c.value for c in ws[2]][:5] == ["2026-12-14", "09:45", "263860", "263860", "매수 후보"]   # 이름 없는 직접 지정 → 코드
    assert ws.cell(2, 13).value == "털고회복(09:41 -0.7%·거래량 4.0배)" and ws.cell(2, 13).fill.fgColor.rgb.endswith("C6EFCE")


def test_tag_split_keeps_number_and_paren_commas(tmp_path, monkeypatch):
    """표시 문자열: '7,854' 숫자 쉼표·괄호 안 쉼표에서 나누지 않음, 예전 '시장하락중(76, 최저 78)' 조각은 정리 (12-10 엑셀에서 발견)"""
    from stock100 import watch
    from stock100.util import split_tags
    assert split_tags("길목 187,696(매물대),테마동반(AI: 가·나),시장꺾임(88→69),지수꺾임(코스닥 -2.1%p)") == [
        "길목 187,696(매물대)", "테마동반(AI: 가·나)", "시장꺾임(88→69)", "지수꺾임(코스닥 -2.1%p)"]
    assert split_tags("길목 7,854(매물대), 최저 78),최근급등재상승, 최저 78),시장하락중(76, 최저 78)") == [
        "길목 7,854(매물대)", "최근급등재상승", "시장하락중(76"]
    cfg, con = _watch_env(tmp_path, monkeypatch)
    con.execute("INSERT INTO watch_outcomes (date, grp, time, code, name, entry, qty, rmax, tags) VALUES "
                "('2026-12-10','alley','09:45','A','하나에어로',8000,10,0,'길목 7,854(매물대), 최저 78),최근급등재상승, 최저 78)')")
    con.commit()
    watch.retag(con, cfg)
    assert con.execute("SELECT tags FROM watch_outcomes").fetchone()[0] == "길목 7,854(매물대),최근급등재상승"
    assert watch.retag(con, cfg) == 0


def test_auto_trade_e_picker_and_dry_trader(tmp_path, monkeypatch, capsys):
    """규칙 E 실시간 선택(★E 1/2) + 연습 자동매매: 매수 → 체결가 -3% 손절 / 15:20 종가 매도(15:30 가격) → 기록·엑셀,
    다시 켜도 이어짐, 안전장치(15:00 이후·1주 가격·이미 가진 종목·누적 손실 한도)"""
    import openpyxl
    import pandas as pd
    from stock100 import trade, watch
    cfg, con = _watch_env(tmp_path, monkeypatch, {"trade": {"enabled": True, "mode": "dry"}})
    d = dt.date(2026, 12, 21)
    P = {"A": 10000, "B": 20000, "C": 5000, "D": 8000, "E": 3000}

    class Feed:
        def quotes(self, codes):
            return pd.DataFrame([{"code": c, "name": "", "price": P[c], "pct": 1.0, "value": 1e9, "strength": 100}
                                 for c in codes])

    def sig(grp, code, kind="매수", br=None, tags="", dv=1e9, time="09:10"):
        return {"grp": grp, "time": time, "code": code, "name": f"종목{code}", "kind": kind, "price": P[code],
                "d_value": dv, "tags": tags, "breadth": br}

    # ---- ★E 선택: 같은 시각이면 B(①② + 시장강세 85%↑) 먼저, ① 시장보통·④ 보류(시장하락중)·주목은 제외, 하루 2개
    pk = trade.EPicker(cfg, con, d)
    got = pk.pick([{"signals": [sig("live", "C", br=60), sig("alley", "D", kind="보류",
                                                            tags="길목 8,000(지지),시장하락중(약세 31%)"),
                                sig("alley", "B", dv=5e8), sig("live", "A", br=90), sig("live", "A", kind="주목", br=90)]}])
    assert [(p["seq"], p["code"], p["rule"]) for p in got] == [(1, "A", "B"), (2, "B", "D2")]
    assert pk.pick([{"signals": [sig("alley", "E", time="09:15")]}]) == []              # 이미 2개 → 3번째는 안 고름
    assert "★ E 1/2 [B] 종목A(A) 10,000원 → 자동매수(연습)" in pk.line(got[0], "연습")
    assert "자동매매 꺼짐" in pk.line(got[1])
    assert [p["code"] for p in trade.EPicker(cfg, con, d).got] == ["A", "B"]              # 다시 켜도 이어짐
    pk2 = trade.EPicker(cfg, con, dt.date(2026, 12, 22))                              # D2 끼리는 5분 대금 큰 쪽 먼저
    got2 = pk2.pick([{"signals": [sig("alley", "D", dv=1e8), sig("alley", "E", dv=9e8),
                                  sig("alley", "C", tags="시장하락중(64·최저 64)")]}])
    assert [p["code"] for p in got2] == ["E", "D"]

    # ---- 연습 매매: 건당 50만원 → A 50주, B 25주
    feed, msgs = Feed(), []
    at = lambda h, m, s=0: dt.datetime.combine(d, dt.time(h, m, s))
    tr = trade.Trader(cfg, con, d, trade.make_broker(cfg, None, feed), feed, out=msgs.append)
    assert "연습" in tr.banner() and "500,000원" in tr.banner() and "-3%" in tr.banner()
    tr.buy(got, at(9, 10, 20))
    rows = {r["code"]: r for r in tr.rows()}
    assert rows["A"]["status"] == "매수주문" and (rows["A"]["qty"], rows["B"]["qty"]) == (50, 25)
    tr.poll(at(9, 10, 30))
    a = tr.rows("AND code='A'")[0]
    assert (a["status"], a["buy_price"], a["stop_price"]) == ("보유", 10000, 9700)
    P["A"] = 9750
    tr.poll(at(9, 30))
    assert tr.rows("AND code='A'")[0]["status"] == "보유"                              # -2.5% 는 아직
    P["A"] = 9650
    tr.poll(at(9, 40))
    tr.poll(at(9, 40, 10))
    a = tr.rows("AND code='A'")[0]
    assert (a["status"], a["sell_reason"], a["sell_price"], a["pnl"], a["pnl_pct"]) == ("완료", "손절", 9650, -17500, -3.5)

    # 다시 켬 → 들고 있는 B 를 이어서 지켜봄. 15:20 종가 매도 주문 → 15:30 가격으로 체결
    tr = trade.Trader(cfg, con, d, trade.make_broker(cfg, None, feed), feed, out=msgs.append)
    assert any("이어서 지켜볼 종목 1개: 종목B(보유)" in m for m in msgs)
    P["B"] = 21000
    tr.poll(at(15, 20, 5))
    b = tr.rows("AND code='B'")[0]
    assert (b["status"], b["sell_reason"]) == ("매도주문", "종가")
    P["B"] = 21400
    tr.poll(at(15, 25))
    assert tr.rows("AND code='B'")[0]["status"] == "매도주문"                          # 동시호가 체결 기다림
    tr.poll(at(15, 30, 20))
    b = tr.rows("AND code='B'")[0]
    assert (b["status"], b["sell_price"], b["pnl"], b["pnl_pct"]) == ("완료", 21400, 35000, 7.0)
    assert not tr.active() and tr.loss_total() == 17500
    tr.finish(lambda: at(15, 31), lambda s: None)
    assert "오늘 2건 · 손익 +17,500원" in msgs[-1]

    # ---- 엑셀 '자동매매' 시트 (하루2회시뮬레이션 다음)
    p = watch.write_excel(cfg, con, d, {}, tmp_path / "w.xlsx")
    wb = openpyxl.load_workbook(p)
    assert wb.sheetnames[:3] == ["성과비교", "하루2회시뮬레이션", "자동매매"]
    vals = [[c.value for c in row] for row in wb["자동매매"].iter_rows(min_row=2)]
    ra = next(v for v in vals if v[3] == "종목A")
    assert (ra[1], ra[2], ra[8], ra[9], ra[15], ra[16], ra[20]) == ("연습", "B", 10000, 0, "손절", -17500, "완료")
    assert any(str(v[0]).startswith("연습 누적: 끝난 매매 2건 · 이익 1건 (50%) · 손익 +17,500원") for v in vals if v[0])

    # ---- 안전장치
    d4 = dt.date(2026, 12, 23)
    at4 = lambda h, m: dt.datetime.combine(d4, dt.time(h, m))
    mk = lambda code, price, t="09:30": {"time": t, "seq": 1, "code": code, "name": code, "rule": "D2", "grp": "alley",
                                         "price": price}
    br4 = trade.make_broker(cfg, None, feed)
    br4.hold["E"] = {"qty": 10, "avg": 3000}                                          # 직접 사 둔 종목
    tr4 = trade.Trader(cfg, con, d4, br4, feed, out=msgs.append)
    tr4.buy([mk("E", 3000)], at4(9, 30))
    tr4.buy([mk("X", 600000)], at4(9, 31))
    tr4.buy([mk("C", 5000, "15:05")], at4(15, 5))
    note = {r["code"]: (r["status"], r["note"]) for r in tr4.rows()}
    assert note["E"][0] == note["X"][0] == note["C"][0] == "건너뜀"
    assert "이미 있는 종목" in note["E"][1] and "1주 600,000원" in note["X"][1] and "15:00 이후" in note["C"][1]
    con.execute("INSERT INTO auto_trades (date, mode, code, name, status, pnl) VALUES "
                "('2026-12-01', 'dry', 'Z', '손실', '완료', -120000)")
    tr4.buy([mk("D", 8000)], at4(9, 35))
    assert "누적 손실 -102,500원" in tr4.rows("AND code='D'")[0]["note"]
    assert not tr4.active()

    # ---- 점검 명령 (python -m stock100 trade)
    import types
    trade.check(types.SimpleNamespace(cfg=cfg, con=con, src=None))
    out = capsys.readouterr().out
    assert "켜짐 · 모드 dry = 연습" in out and "연습: 기록" in out


def test_auto_trade_kiwoom_orders_with_fake_server(tmp_path, monkeypatch):
    """키움 주문·잔고·체결 형식 (kt10000/kt10001 시장가, kt00018, ka10076) + 모의투자 흐름:
    체결가 = 주문번호별 체결 평균 / 매도 주문이 걸려 있으면 두 번 안 팖 / 외부 매도(자동감시주문) 감지 /
    손절 주문이 안 들어갔으면 다시 주문 / 매수 주문 오류 → 그날 매수 중단 → 5분 안에 체결 없으면 실패"""
    import json as _json
    import pandas as pd
    import pytest
    from stock100 import trade
    from stock100.sources import kiwoom as kw
    cfg, con = _watch_env(tmp_path, monkeypatch, {"trade": {"enabled": True, "mode": "mock"},
                                                  "keys": {"kiwoom_mock_appkey": "MA", "kiwoom_mock_secretkey": "MS"}})

    class R:
        def __init__(self, data):
            self._d, self.headers, self.status_code = data, {}, 200
            self.content = _json.dumps(data).encode()
            self.text = self.content.decode()

        def json(self):
            return self._d

    acct, fills, sent, fail = {}, [], [], {}

    def fake_post(self, url, headers=None, json=None, timeout=None):
        if url.endswith("/oauth2/token"):
            assert url.startswith(kw.MOCK) and json["appkey"] == "MA"                # 모의투자 서버 · 모의투자 키
            return R({"token": "T", "expires_dt": "29991231235959", "return_code": 0})
        api = headers["api-id"]
        if api in ("kt10000", "kt10001"):
            assert url == kw.MOCK + "/api/dostk/ordr"
            sent.append((api, dict(json)))
            if fail.get(api):
                return R({"return_code": 20, "return_msg": fail[api]})
            no, code, q = len(sent), json["stk_cd"], int(json["ord_qty"])
            if api == "kt10000":
                acct[code] = [q, q, 99999.0]
                fills.extend([{"ord_no": str(no), "stk_cd": code, "cntr_pric": "+10030", "cntr_qty": str(q - 1)},
                              {"ord_no": str(no), "stk_cd": code, "cntr_pric": "+10100", "cntr_qty": "1"},
                              {"ord_no": "77", "stk_cd": code, "cntr_pric": "+50000", "cntr_qty": "9"}])  # 다른 주문
            else:
                acct[code][1] -= q                                                      # 매도 주문 → 매매가능수량 잠김
            return R({"ord_no": f"{no:07d}", "dmst_stex_tp": "KRX", "return_code": 0, "return_msg": "정상"})
        if api == "kt00018":
            assert url == kw.MOCK + "/api/dostk/acnt" and json == {"qry_tp": "1", "dmst_stex_tp": "KRX"}
            if fail.get(api):
                return R({"return_code": 1, "return_msg": fail[api]})
            return R({"tot_evlt_amt": "0", "acnt_evlt_remn_indv_tot": [
                {"stk_cd": "A" + c, "stk_nm": f"종목{c}", "rmnd_qty": f"{q:015d}", "trde_able_qty": f"{s:015d}",
                 "pur_pric": f"{a:015.0f}"} for c, (q, s, a) in acct.items()], "return_code": 0})
        if api == "ka10076":
            assert json["qry_tp"] == "1"
            return R({"cntr": [f for f in fills if f["stk_cd"] == json["stk_cd"]], "return_code": 0})
        raise AssertionError(api)

    monkeypatch.setattr(kw.requests.Session, "post", fake_post)
    monkeypatch.setattr(kw.time, "sleep", lambda s: None)

    class Feed:
        px = {"111111": 10000, "222222": 10000, "333333": 10000, "444444": 10000}

        def quotes(self, codes):
            return pd.DataFrame([{"code": c, "price": self.px[c]} for c in codes])

    feed, msgs = Feed(), []
    br = trade.make_broker(cfg, None, feed)
    assert isinstance(br, trade.KiwoomBroker) and br.label == "모의투자" and br.c.base == kw.MOCK
    d = dt.date(2026, 12, 21)
    at = lambda h, m, s=0: dt.datetime.combine(d, dt.time(h, m, s))
    mk = lambda code, t="09:10": {"time": t, "seq": 1, "code": code, "name": f"종목{code}", "rule": "B", "grp": "live",
                                  "price": 10000}
    tr = trade.Trader(cfg, con, d, br, feed, out=msgs.append)
    assert "키움 모의투자 서버로 주문" in tr.banner()
    tr.buy([mk("111111")], at(9, 10, 15))
    assert sent[0] == ("kt10000", {"dmst_stex_tp": "KRX", "stk_cd": "111111", "ord_qty": "50", "ord_uv": "",
                                   "trde_tp": "3", "cond_uv": ""})
    tr.poll(at(9, 10, 25))
    r = tr.rows()[0]
    bp = round((49 * 10030 + 10100) / 50, 2)                     # 주문번호(0000001 ↔ 1) 체결 평균, 잔고 평균가보다 우선
    assert (r["status"], r["buy_ord"], r["buy_price"], r["stop_price"]) == ("보유", "0000001", bp, round(bp * 0.97, 2))

    # 영웅문 자동감시주문이 매도 주문을 걸어 둠(매매가능수량 0) → 손절가 아래여도 프로그램은 다시 안 팖
    acct["111111"][1] = 0
    feed.px["111111"] = 9000
    tr.poll(at(9, 30))
    assert [s for s in sent if s[0] == "kt10001"] == []
    del acct["111111"]                                            # 그 주문이 체결돼 잔고에서 사라짐
    tr.poll(at(9, 30, 10))
    r = tr.rows()[0]
    assert (r["status"], r["sell_price"]) == ("완료", 9000) and r["sell_reason"].startswith("외부 매도")
    assert "추정" in r["note"] and r["pnl"] == round((9000 - bp) * 50)

    # 프로그램 손절: 주문이 안 들어간 채(매매가능수량 다시 50) 3분 지나면 다시 주문, 체결되면 그 주문번호 체결가로 마감
    tr.buy([mk("222222", "10:00")], at(10, 0, 5))
    tr.poll(at(10, 0, 15))
    stop = tr.rows("AND code='222222'")[0]["stop_price"]
    feed.px["222222"] = 9700
    tr.poll(at(10, 20))
    assert sent[-1][0] == "kt10001" and sent[-1][1]["ord_qty"] == "50" and sent[-1][1]["trde_tp"] == "3" and 9700 <= stop
    n_sell = len(sent)
    acct["222222"][1] = 50                                        # 주문이 거부·취소돼 잠금이 풀림
    tr.poll(at(10, 21))
    assert len(sent) == n_sell                                    # 3분 전에는 기다림
    tr.poll(at(10, 23, 30))
    assert len(sent) == n_sell + 1 and sent[-1][0] == "kt10001"
    sell_no = str(len(sent))
    del acct["222222"]
    fills.append({"ord_no": sell_no, "stk_cd": "222222", "cntr_pric": "9680", "cntr_qty": "50"})
    tr.poll(at(10, 23, 40))
    r = tr.rows("AND code='222222'")[0]
    assert (r["status"], r["sell_reason"], r["sell_price"]) == ("완료", "손절", 9680)

    # 매수 주문 오류 → 그날 자동매수 중단 (다음 신호는 주문 안 함) → 5분 안에 잔고에 안 생기면 실패
    d2 = dt.date(2026, 12, 22)
    at2 = lambda h, m, s=0: dt.datetime.combine(d2, dt.time(h, m, s))
    tr2 = trade.Trader(cfg, con, d2, br, feed, out=msgs.append)
    fail["kt10000"] = "주문가능금액을 초과합니다"
    n_buy = sum(s[0] == "kt10000" for s in sent)
    tr2.buy([mk("333333")], at2(9, 10))
    tr2.buy([mk("444444", "09:15")], at2(9, 15))
    assert sum(s[0] == "kt10000" for s in sent) == n_buy + 1
    r3, r4 = tr2.rows()
    assert r3["status"] == "매수주문" and "주문가능금액" in r3["note"] and tr2.halted
    assert r4["status"] == "건너뜀" and "중단" in r4["note"]
    tr2.poll(at2(9, 14))
    assert tr2.rows("AND code='333333'")[0]["status"] == "매수주문"
    tr2.poll(at2(9, 15, 1))
    assert tr2.rows("AND code='333333'")[0]["status"] == "실패" and not tr2.active()

    # 빈 계좌를 '조회할 내역이 없습니다' 오류로 주면 = 보유 없음 / 다른 오류는 그대로 오류
    fail["kt00018"] = "조회할 내역이 없습니다"
    assert br.holdings() == {}
    fail["kt00018"] = "토큰이 유효하지 않습니다"
    with pytest.raises(kw.KiwoomError):
        br.holdings()

    # 키 확인: 모의투자 키 없음 / 실계좌인데 kiwoom.mock: true / 잘못 적은 mode
    c2 = Config.load(None, {"data_dir": str(tmp_path), "trade": {"mode": "mock"}})
    with pytest.raises(RuntimeError, match="모의투자 주문용 키"):
        trade.make_broker(c2, None, feed)
    c3 = Config.load(None, {"data_dir": str(tmp_path), "trade": {"mode": "real"}, "kiwoom": {"mock": True}})
    with pytest.raises(RuntimeError, match="실전 키로만"):
        trade.make_broker(c3, None, feed)
    with pytest.raises(ValueError, match="dry / mock / real"):
        trade.make_broker(Config.load(None, {"data_dir": str(tmp_path), "trade": {"mode": "rael"}}), None, feed)


def test_watch_run_with_dry_auto_trade(tmp_path, monkeypatch):
    """watch 하루 실행 + 연습 자동매매: ★E 2개 → 매수 → 5분 감시 사이 10초마다 확인 → 장 마감 때 모두 정리,
    5분 간격은 그대로"""
    import openpyxl
    from stock100 import watch
    from stock100.__main__ import App
    from stock100.util import iso
    monkeypatch.chdir(tmp_path)
    cfg = Config.load(None, {"data_dir": str(tmp_path), "sources": {"prices": "demo"},
                             "watch": {"tags": {"market_strong_pct": 0.0},          # 데모에서도 B 가 나오게
                                       "groups": {"expected": {"enabled": False}}},
                             "trade": {"enabled": True, "mode": "dry"}})
    app = App(cfg)
    feed = watch.DemoFeed()
    monkeypatch.setattr(watch, "_feed", lambda a, demo: feed)
    monkeypatch.setattr(watch, "ensure_history", lambda *a, **k: watch._demo_history(cfg, app.con, app.src, a[3]))
    today = dt.date.today()
    now = [dt.datetime.combine(today, dt.time(8, 59))]
    slept = []

    def sleep(sec):
        slept.append(sec)
        now[0] += dt.timedelta(seconds=sec + 2)

    watch.run(app, clock=lambda: now[0], sleep=sleep)
    picks = [dict(r) for r in app.con.execute("SELECT * FROM e_picks WHERE date=? ORDER BY seq", (iso(today),))]
    trades = [dict(r) for r in app.con.execute("SELECT * FROM auto_trades WHERE date=?", (iso(today),))]
    assert [p["seq"] for p in picks] == [1, 2] and {p["code"] for p in picks} == {t["code"] for t in trades}
    assert all(t["status"] == "완료" and t["sell_reason"] in ("손절", "종가") and t["pnl"] is not None for t in trades)
    assert any(s == 10 for s in slept)                            # 산 뒤에는 10초마다 확인
    times = [r[0] for r in app.con.execute("SELECT DISTINCT time FROM watch_ticks2 ORDER BY time")]
    assert times[0] == "09:00" and times[-1] == "15:30" and len(times) == 79
    p = cfg.sub("watch") / f"{iso(today)}_실시간감시.xlsx"
    assert "자동매매" in openpyxl.load_workbook(p).sheetnames
