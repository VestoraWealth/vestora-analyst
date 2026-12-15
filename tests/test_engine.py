"""Checks for the VESTORA ANALYST calculations. Run: python -m pytest tests"""
import sys
import types
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vestora import fundamentals as fu  # noqa: E402
from vestora import notify  # noqa: E402
from vestora.demo import synthetic_fundamentals, synthetic_prices  # noqa: E402
from vestora.market import analyse, build_watchlist, classify_regime, swing_score  # noqa: E402
from vestora.universe import _parse_csv, fallback_constituents  # noqa: E402

CFG = yaml.safe_load((ROOT / "config.yaml").read_text())


# ---------------------------------------------------------------- universe
def test_fallback_list_is_current_nifty50():
    cons = fallback_constituents()
    syms = {c["symbol"] for c in cons}
    assert len(cons) == 50 and len(syms) == 50
    assert "BSE" in syms and "WIPRO" not in syms  # Sep 2026 rebalance
    assert {"INDIGO", "MAXHEALTH", "ETERNAL", "JIOFIN", "TMPV"} <= syms


def test_parse_nse_csv():
    csv = ("Company Name,Industry,Symbol,Series,ISIN Code\n"
           "Reliance Industries Ltd.,\"Oil, Gas & Consumable Fuels\",RELIANCE,EQ,INE002A01018\n"
           "BSE Ltd.,Financial Services,BSE,EQ,INE118H01025\n")
    rows = _parse_csv(csv)
    assert rows[0] == {"symbol": "RELIANCE", "name": "Reliance Industries Ltd.", "sector": "Oil Gas & Consumable Fuels"}
    assert rows[1]["sector"] == "Financial Services"


# ---------------------------------------------------------------- breadth
def _toy(n_days=320):
    """6 stocks, 2 sectors. A,B,C trend up; D,E,F trend down. Nifty up."""
    idx = pd.bdate_range("2025-01-01", periods=n_days)
    t = np.arange(n_days)
    up = 100 * np.exp(0.002 * t)
    down = 100 * np.exp(-0.002 * t)
    close = pd.DataFrame({"A": up, "B": up * 1.1, "C": up * 0.9, "D": down, "E": down * 1.2, "F": down * 0.8}, index=idx)
    nifty = pd.Series(up * 200, index=idx)
    cons = [{"symbol": s, "name": s, "sector": "Up Sector" if s in "ABC" else "Down Sector"} for s in "ABCDEF"]
    return close, nifty, cons


def test_breadth_counts_exactly():
    close, nifty, cons = _toy()
    r = analyse(close, nifty, cons, CFG)
    m = r["market"]
    assert (m["above50"], m["valid50"], m["b50"]) == (3, 6, 50.0)
    assert (m["above200"], m["valid200"], m["b200"]) == (3, 6, 50.0)
    secs = {s["name"]: s for s in r["sectors"]}
    assert secs["Up Sector"]["b50"] == 100.0 and secs["Up Sector"]["above"] == 3
    assert secs["Down Sector"]["b50"] == 0.0
    assert r["sectors"][0]["name"] == "Up Sector"  # ranked first


def test_breadth_matches_manual_rolling_mean():
    close, nifty = synthetic_prices(fallback_constituents(), end="2026-11-05")
    r = analyse(close, nifty, fallback_constituents(), CFG)
    sma = close.rolling(50).mean().iloc[-1]
    manual = int((close.iloc[-1] > sma).sum())
    assert r["market"]["above50"] == manual
    assert r["market"]["b50"] == round(manual / 50 * 100, 1)
    assert len(r["history"]["dates"]) == CFG["dashboard"]["history_sessions"]


def test_leaders_only_from_uptrending_stocks():
    close, nifty, cons = _toy()
    r = analyse(close, nifty, cons, CFG)
    leaders = {s["symbol"] for s in r["stocks"] if s["leader"]}
    assert leaders <= {"A", "B", "C"}
    assert not leaders & {"D", "E", "F"}


# ---------------------------------------------------------------- swing model
@pytest.mark.parametrize("b50,d5,nifty_above,thrust,expected", [
    (70, 4, True, False, "BEST"),
    (70, -8, True, False, "FADING"),
    (55, 3, True, False, "GOOD"),
    (90, 2, True, False, "OVERHEATED"),
    (35, -2, False, False, "AVOID"),
    (20, -1, False, False, "OVERSOLD"),
    (24, 12, False, False, "EARLY_REVERSAL"),
    (62, 30, True, True, "THRUST"),
    (45, 2, True, False, "NEUTRAL"),
])
def test_regime_rules(b50, d5, nifty_above, thrust, expected):
    assert classify_regime(b50, d5, nifty_above, thrust, CFG) == expected


def test_swing_score_bounds_and_order():
    good = swing_score(70, 10, 65, True, True, CFG)
    bad = swing_score(20, -10, 15, False, False, CFG)
    assert 0 <= bad < good <= 100
    assert swing_score(95, 0, 90, True, True, CFG) < swing_score(80, 0, 90, True, True, CFG) + 15


# ---------------------------------------------------------------- fundamentals
def _raw(**over):
    raw = {
        "revenue": [1500.0, 1300.0, 1100.0, 950.0],
        "net_income": [200.0, 160.0, 130.0, 100.0],
        "gross_profit": [600.0, 500.0, 420.0, 360.0],
        "total_assets": [2000.0, 1900.0, 1800.0, 1700.0],
        "current_assets": [800.0, 700.0, 650.0, 600.0],
        "current_liabilities": [400.0, 400.0, 400.0, 400.0],
        "long_term_debt": [100.0, 150.0, 160.0, 170.0],
        "total_debt": [300.0, 350.0, 380.0, 400.0],
        "equity": [1000.0, 900.0, 820.0, 760.0],
        "shares": [100.0, 100.0, 100.0, 100.0],
        "ocf": [260.0, 200.0, 150.0, 120.0],
        "market_cap": 3.0e12, "de_info": None, "peg_info": 1.2, "pe": None, "price": None, "shares_out": None,
    }
    raw.update(over)
    return raw


def test_piotroski_perfect_and_bank_style():
    full = fu.piotroski(_raw())
    assert full["available"] == 9 and full["score"] == 9
    bank = fu.piotroski(_raw(gross_profit=[], current_assets=[], current_liabilities=[]))
    assert bank["available"] == 7 and bank["score"] == 7
    worse = fu.piotroski(_raw(ocf=[150.0, 200.0, 150.0, 120.0], shares=[110.0, 100.0, 100.0, 100.0]))
    assert worse["tests"]["Cash flow above net profit"] is False
    assert worse["tests"]["No new shares issued"] is False
    assert worse["score"] == 7


def test_cagr():
    assert fu.cagr(1331.0, 1000.0, 3) == pytest.approx(0.10)
    assert fu.cagr(100.0, -5.0, 3) is None


def test_evaluate_all_pass():
    f = fu.evaluate(_raw(), "Automobile and Auto Components", CFG, pledge=0.0)
    st = {c["key"]: c["status"] for c in f["checks"]}
    assert st == {"debt": "pass", "sales": "pass", "pledge": "pass", "profit": "pass",
                  "pgrowth": "pass", "piotroski": "pass", "mcap": "pass"}
    assert f["verdict"] == "STRONG" and f["passed"] == 7


def test_evaluate_thresholds_and_special_cases():
    # D/E 0.6 fails; sales CAGR (1100/1000)^(1/3)-1 = 3.2% fails; pledge unknown -> check
    f = fu.evaluate(_raw(total_debt=[600.0], revenue=[1100.0, 1050.0, 1020.0, 1000.0]), "Metals & Mining", CFG, pledge=None)
    st = {c["key"]: c["status"] for c in f["checks"]}
    assert st["debt"] == "fail" and st["sales"] == "fail" and st["pledge"] == "check"
    # lenders: debt check not applied
    g = fu.evaluate(_raw(), "Financial Services", CFG, pledge=0.0)
    assert {c["key"]: c["status"] for c in g["checks"]}["debt"] == "na"
    # loss-making
    h = fu.evaluate(_raw(net_income=[-50.0, 20.0, 10.0, 5.0], peg_info=None), "Healthcare", CFG, pledge=0.0)
    hs = {c["key"]: c["status"] for c in h["checks"]}
    assert hs["profit"] == "fail" and hs["pgrowth"] == "fail"
    # profit CAGR (110/100)^(1/3)-1 = 3.2% fails; market cap below 10,000 Cr fails
    k = fu.evaluate(_raw(net_income=[110.0, 105.0, 102.0, 100.0], market_cap=9.0e10), "IT", CFG, pledge=0.0)
    ks = {c["key"]: c["status"] for c in k["checks"]}
    assert ks["pgrowth"] == "fail" and ks["mcap"] == "fail"
    # turnaround from a loss 3 years ago can't be measured -> flagged to check
    t = fu.evaluate(_raw(net_income=[200.0, 150.0, 80.0, -20.0]), "IT", CFG, pledge=0.0)
    assert {c["key"]: c["status"] for c in t["checks"]}["pgrowth"] == "check"


def test_pledge_payload_parsing():
    assert fu.parse_pledge_payload({"data": []}) is None  # NSE also answers empty when it blocks us
    assert fu.parse_pledge_payload({"data": [{"comName": "X", "percPromoterSharesPledged": "12.5", "totPromoterHolding": "60"}]}) == 12.5
    assert fu.parse_pledge_payload({"data": [{"comName": "X", "promoterEncumbered_pct": "0.00"}]}) == 0.0
    # shares pledged by all holders through depositories are not promoter pledging
    assert fu.parse_pledge_payload({"data": [{"comName": "X", "percSharesPledgedDepository": "1.73"}]}) is None
    assert fu.parse_pledge_payload({"data": [{"comName": "X", "promoterHolding": "55"}]}) is None
    assert fu.parse_pledge_payload(None) is None


def test_extract_raw_from_yahoo_shaped_frames():
    cols = pd.to_datetime(["2023-03-31", "2026-03-31", "2024-03-31", "2025-03-31"])  # unsorted on purpose
    inc = pd.DataFrame([[100, 160, 120, 140], [10, 20, 12, 16]], index=["Total Revenue", "Net Income"], columns=cols)
    bs = pd.DataFrame([[500, 650, 550, 600], [300, 390, 330, 360]], index=["Total Assets", "Stockholders Equity"], columns=cols)
    raw = fu.extract_raw({"marketCap": 5e11, "debtToEquity": 12.0}, inc, bs, None)
    assert raw["revenue"] == [160, 140, 120, 100]  # newest first
    assert raw["long_term_debt"] == [0.0] * 4      # no debt rows -> zero debt
    f = fu.evaluate(raw, "IT", CFG, pledge=0.0)
    assert {c["key"]: c["display"] for c in f["checks"]}["sales"] == "17.0%"  # (160/100)^(1/3) - 1 = 16.96%


# ---------------------------------------------------------------- watchlist & alerts
def test_watchlist_hold_rule_prevents_flip_flop():
    stocks = [
        {"symbol": "X", "sector": "S", "leader": True, "hold_ok": True, "score": 80},
        {"symbol": "Y", "sector": "S", "leader": False, "hold_ok": True, "score": 60},   # was listed, still holds
        {"symbol": "Z", "sector": "S", "leader": False, "hold_ok": False, "score": 50},  # was listed, broke 50 DMA
    ]
    sectors = [{"name": "S", "short": "S", "good": True, "hold": True, "status": "Leading", "b50": 70, "above": 2, "n": 3, "members": ["X", "Y", "Z"]}]
    wl, _ = build_watchlist(stocks, sectors, previous=["Y", "Z"])
    assert wl == ["X", "Y"]


def _result():
    cons = fallback_constituents()
    close, nifty = synthetic_prices(cons, end="2026-11-05")
    return analyse(close, nifty, cons, CFG), cons


def test_events_and_messages():
    res, cons = _result()
    assert notify.detect_events({}, res, cons, CFG) == [{"type": "welcome"}]
    prev = {"asof": "2026-11-04", "regime": "AVOID", "watchlist": ["ZZZ"] + res["watchlist"][1:],
            "constituents": [c["symbol"] for c in cons if c["symbol"] != "BSE"] + ["WIPRO"]}
    ev = notify.detect_events(prev, res, cons, CFG)
    types_ = [e["type"] for e in ev]
    assert "mode_change" in types_
    assert {"type": "new_stock", "symbol": res["watchlist"][0]} in ev
    assert {"type": "exits", "symbols": ["ZZZ"]} in ev
    assert {"type": "index_change", "added": ["BSE"], "removed": ["WIPRO"]} in ev
    fund = {s: synthetic_fundamentals(s, "IT", CFG) for s in res["watchlist"]}
    msgs = notify.compose(ev, res, fund, CFG, "https://example.github.io/vestora-analyst/")
    assert all(len(m["text"]) <= CFG["alerts"]["max_message_chars"] for m in msgs)
    new_msg = next(m for m in msgs if m["type"] == "new_stock")
    assert "Fundamentals:" in new_msg["text"] and "Piotroski" in new_msg["text"]
    assert msgs[-1]["type"] == "summary" and "Dashboard:" in msgs[-1]["text"]


def test_callmebot_request(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200
        text = "Message queued. You will receive it in a few seconds."

    fake = types.SimpleNamespace(get=lambda url, params, timeout: (sent.update(url=url, **params), Resp())[1])
    monkeypatch.setitem(sys.modules, "requests", fake)
    monkeypatch.setenv("WHATSAPP_PHONE", "+919048595992")
    monkeypatch.setenv("CALLMEBOT_APIKEY", "123456")
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)
    out = notify.deliver(["*VESTORA ANALYST* test"], dict(CFG, alerts=dict(CFG["alerts"], provider="callmebot")))
    assert out[0]["ok"] is True
    assert sent["url"] == "https://api.callmebot.com/whatsapp.php"
    assert sent["phone"] == "+919048595992" and sent["apikey"] == "123456"


# ---------------------------------------------------------------- download & full run
def test_fetch_prices_with_yahoo_shaped_download(monkeypatch):
    cons = fallback_constituents()
    close, nifty = synthetic_prices(cons, end="2026-11-05", days=300)
    data = pd.concat([close, nifty.rename("NIFTY")], axis=1)
    data.columns = [f"{c['symbol']}.NS" for c in cons] + ["^NSEI"]
    data.index = data.index.tz_localize("Asia/Kolkata")
    calls = []

    def download(tickers, **kw):
        req = [tickers] if isinstance(tickers, str) else list(tickers)
        calls.append(req)
        sub = data[[t for t in req if t in data.columns]].copy()
        if len(req) > 1 and "TCS.NS" in sub:      # one ticker fails in the batch...
            sub["TCS.NS"] = np.nan
        return pd.concat({"Close": sub, "Open": sub}, axis=1)  # ...and works on its own retry

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=download))
    from vestora import market
    monkeypatch.setattr(market.time, "sleep", lambda s: None)
    got_close, got_bench, used = market.fetch_prices([c["symbol"] for c in cons], benchmark="^CRSLDX", chunk=20)
    assert got_close.shape[1] == 50 and "TCS" in got_close.columns
    assert got_close["TCS"].iloc[-1] == pytest.approx(close["TCS"].iloc[-1])
    assert used == "^NSEI"  # Nifty 500 ticker missing -> falls back to Nifty 50
    assert got_bench.iloc[-1] == pytest.approx(nifty.iloc[-1])
    assert got_close.index.tz is None
    assert sum(len(c) > 1 for c in calls) == 3  # 50 tickers in chunks of 20


def test_watchlist_caps_per_sector_and_total():
    from vestora.market import build_watchlist
    stocks = [{"symbol": f"S{i}", "sector": "A" if i < 8 else "B", "leader": True, "hold_ok": True,
               "score": 100 - i} for i in range(12)]
    sectors = [{"name": n, "short": n, "good": True, "hold": True, "status": "Leading", "b50": 80,
                "above": 1, "n": 1, "members": [s["symbol"] for s in stocks if s["sector"] == n]} for n in "AB"]
    wl, _ = build_watchlist(stocks, sectors, None, {"max_watchlist": 7, "max_per_sector": 5, "max_holds": 1})
    assert wl == ["S0", "S1", "S2", "S3", "S4", "S8", "S9"]
    wl2, _ = build_watchlist(stocks, sectors, ["S5", "S6"], {"max_watchlist": 7, "max_per_sector": 5, "max_holds": 1})
    assert "S5" in wl2 and "S6" not in wl2 and len(wl2) == 8


def test_universe_change_starts_fresh():
    import run
    cons = fallback_constituents()
    close, nifty = synthetic_prices(cons, end="2026-11-05")
    fund_fn = lambda s, sec: synthetic_fundamentals(s, sec, CFG)  # noqa: E731
    old = {"universe": "nifty50", "asof": "2026-11-04", "regime": "AVOID", "watchlist": ["TCS"],
           "constituents": ["TCS"], "alerts_log": [{"date": "2026-11-04", "type": "summary", "title": "x",
                                                     "text": "x", "sent": False}]}
    cfg = dict(CFG, universe={"index": "nifty500", "name": "Nifty 500", "benchmark_name": "Nifty 500"})
    st, data, msgs = run.run_once(close, nifty, cons, old, cfg, fund_fn, today=date(2026, 11, 5), dry_run=True)
    assert [m["type"] for m in msgs] == ["welcome"]  # no flood of "index changed" / "new stock" alerts
    assert st["universe"] == "nifty500" and len(st["alerts_log"]) == 2
    assert "Nifty 500 above 50 DMA" in msgs[0]["text"]


def test_run_once_is_idempotent_within_a_session(tmp_path):
    import run
    cons = fallback_constituents()
    close, nifty = synthetic_prices(cons, end="2026-11-05")
    fund_fn = lambda s, sec: synthetic_fundamentals(s, sec, CFG)  # noqa: E731
    today = date(2026, 11, 5)
    st1, _, _ = run.run_once(close.iloc[:-1], nifty.iloc[:-1], cons, {}, CFG, fund_fn, today=today, dry_run=True)
    st2, data, msgs = run.run_once(close, nifty, cons, st1, CFG, fund_fn, today=today, dry_run=True)
    assert msgs and msgs[-1]["type"] == "summary"
    assert set(data["fundamentals"]) == set(data["watchlist"])
    st3, data3, msgs3 = run.run_once(close, nifty, cons, st2, CFG, fund_fn, today=today, dry_run=True)
    assert msgs3 == [] and data3["watchlist"] == data["watchlist"] and st3["alerts_log"] == st2["alerts_log"]
    from vestora import dashboard
    out = dashboard.render(data, tmp_path)
    html = out.read_text()
    assert html.startswith("<!doctype html>") and "__VESTORA_DATA__" not in html and "__LOGO_DATA_URI__" not in html


def test_textmebot_request(monkeypatch):
    sent = {}

    class Resp:
        status_code = 200
        text = "Success! Message sent"

    fake = types.SimpleNamespace(get=lambda url, params, timeout: (sent.update(url=url, **params), Resp())[1])
    monkeypatch.setitem(sys.modules, "requests", fake)
    monkeypatch.setenv("WHATSAPP_PHONE", "+919048595992")
    monkeypatch.setenv("TEXTMEBOT_APIKEY", "abc123")
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)
    cfg = dict(CFG, alerts=dict(CFG["alerts"], provider="textmebot"))
    out = notify.deliver(["*VESTORA ANALYST* test"], cfg)
    assert out[0]["ok"] is True
    assert sent["url"] == "https://api.textmebot.com/send.php"
    assert sent["recipient"] == "+919048595992" and sent["apikey"] == "abc123"


def test_email_alert(monkeypatch):
    import smtplib
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, context=None, timeout=None):
            sent["host"], sent["port"] = host, port
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def login(self, user, pw):
            sent["login"] = (user, pw)
        def send_message(self, msg):
            sent["msg"] = msg

    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.delenv("WHATSAPP_PHONE", raising=False)
    monkeypatch.setenv("EMAIL_ADDRESS", "me@gmail.com")
    monkeypatch.setenv("EMAIL_APP_PASSWORD", "abcd efgh ijkl mnop")
    out = notify.deliver(["*VESTORA ANALYST* one", "two"], CFG, subject="VESTORA ANALYST · test")
    assert all(r["ok"] for r in out)
    assert sent["host"] == "smtp.gmail.com" and sent["port"] == 465
    assert sent["login"] == ("me@gmail.com", "abcdefghijklmnop")  # spaces removed
    msg = sent["msg"]
    assert msg["To"] == "me@gmail.com" and msg["Subject"] == "VESTORA ANALYST · test"
    html = msg.get_body(("html",)).get_content()
    assert "<b>VESTORA ANALYST</b> one" in html and "two" in html


def test_whatsapp_failure_still_delivered_by_email(monkeypatch):
    import smtplib

    class OkSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, *a): pass
        def send_message(self, m): pass

    class Resp:
        status_code = 411
        text = "Error: Phone number is disconnected from the API"

    monkeypatch.setattr(smtplib, "SMTP_SSL", OkSMTP)
    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=lambda *a, **k: Resp()))
    monkeypatch.setattr(notify.time, "sleep", lambda s: None)
    monkeypatch.setenv("WHATSAPP_PHONE", "+919048595992")
    monkeypatch.setenv("TEXTMEBOT_APIKEY", "x")
    monkeypatch.setenv("EMAIL_ADDRESS", "me@gmail.com")
    monkeypatch.setenv("EMAIL_APP_PASSWORD", "pw")
    out = notify.deliver(["a", "b"], CFG)
    assert [r["ok"] for r in out] == [True, True]
    assert "whatsapp: failed" in out[0]["detail"] and "email: sent" in out[0]["detail"]


def test_trim_incomplete_rows():
    from datetime import datetime as _dt
    from vestora.market import trim_incomplete
    idx = pd.bdate_range("2026-12-01", periods=9)  # last = 2026-12-11 (Fri)
    close = pd.DataFrame(np.arange(9 * 10, dtype=float).reshape(9, 10) + 100, index=idx, columns=list("ABCDEFGHIJ"))
    nifty = pd.Series(np.arange(9, dtype=float) + 25000, index=idx)
    # stale copy: last row equals the previous one
    stale = close.copy(); stale.iloc[-1] = stale.iloc[-2]
    c, n, notes = trim_incomplete(stale, nifty)
    assert c.index[-1] == idx[-2] and n.index[-1] == idx[-2] and "stale" in notes[0]
    # mostly missing last row
    holes = close.copy(); holes.iloc[-1, :5] = np.nan
    c, _, notes = trim_incomplete(holes, nifty)
    assert c.index[-1] == idx[-2] and "priced" in notes[0]
    # run during market hours on the same day drops today's bar; after 3:45 PM keeps it
    c, _, notes = trim_incomplete(close, nifty, _dt(2026, 12, 11, 9, 22))
    assert c.index[-1] == idx[-2] and "market still open" in notes[0]
    c, _, notes = trim_incomplete(close, nifty, _dt(2026, 12, 11, 16, 5))
    assert c.index[-1] == idx[-1] and notes == []


def test_run_once_never_steps_back(tmp_path):
    import run
    cons = fallback_constituents()
    close, nifty = synthetic_prices(cons, end="2026-11-05")
    fund_fn = lambda s, sec: synthetic_fundamentals(s, sec, CFG)  # noqa: E731
    today = date(2026, 11, 5)
    st, _, _ = run.run_once(close, nifty, cons, {}, CFG, fund_fn, today=today, dry_run=True)
    st2, data, msgs = run.run_once(close.iloc[:-1], nifty.iloc[:-1], cons, st, CFG, fund_fn, today=today, dry_run=True)
    assert msgs == [] and st2 is st and data["asof"] < st["asof"]


def test_industry_classification():
    from vestora.industries import classify
    assert classify("SBIN", "Financial Services", {"yi": "Banks - Regional"}) == "PSU Banks"
    assert classify("HDFCBANK", "Financial Services", {"yi": "Banks - Regional"}) == "Private Banks"
    assert classify("DIVISLAB", "Healthcare", {"yi": "Drug Manufacturers - Specialty & Generic"}) == "Pharma - API & CRAMS"
    assert classify("SUNPHARMA", "Healthcare", {"yi": "Drug Manufacturers - Specialty & Generic"}) == "Pharma"
    assert classify("TCS", "Information Technology", {"yi": "Information Technology Services", "mcap": 1100000}) == "IT Services - Large Cap"
    assert classify("XYZIT", "Information Technology", {"yi": "Information Technology Services", "mcap": 5000}) == "IT Services - Small Cap"
    assert classify("NEWCO", "Chemicals", None) == "Chemicals"  # unknown -> NSE sector
    assert classify("MRF", "Automobile and Auto Components", {"yi": "Auto Parts"}, {"MRF": "Premium Tyres"}) == "Premium Tyres"


def test_industry_breadth_in_analysis():
    close, nifty, cons = _toy()
    ind = {"A": "Alpha", "B": "Alpha", "C": "Beta", "D": "Beta", "E": "Gamma", "F": "Gamma"}
    r = analyse(close, nifty, cons, CFG, industry_of=ind)
    got = {i["name"]: (i["above"], i["n"]) for i in r["industries"]}
    assert got == {"Alpha": (2, 2), "Beta": (1, 2), "Gamma": (0, 2)}
    assert r["industries"][0]["name"] == "Alpha" and {s["symbol"]: s["industry"] for s in r["stocks"]}["C"] == "Beta"


def test_noon_report_text():
    res, cons = _result()
    subject, text = notify.noon_report_text(res, "https://x.github.io/v/", "Wed 16 Dec 2026, 12:01 PM IST")
    assert subject.startswith("VESTORA ANALYST · Noon report · Wed 16 Dec 2026 · ")
    assert "live prices, not final" in text and "Strongest sectors" in text and "Full report: https://x.github.io/v/" in text
