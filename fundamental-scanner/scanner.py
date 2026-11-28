"""
scanner.py - the engine behind the Fundamental Scanner.

Fetches company data from Yahoo Finance (through the yfinance library),
checks it against your 14-point fundamental checklist, classifies the
market cap and scores the stock out of 100.

Nothing here depends on Streamlit, so it also works from a notebook:

    from scanner import search_stocks, fetch_company, analyse
    raw = fetch_company("TCS.NS")
    result = analyse(raw)
    print(result["overall"], result["profile"]["cap"]["category"])
"""
from __future__ import annotations

import math
import re
import statistics
from datetime import datetime, timezone

import pandas as pd

# ==========================================================================
# YOUR CHECKLIST - change a number here and the whole app follows
# ==========================================================================
THRESHOLDS = {
    "q_sales_yoy": 15,        # quarterly sales growth YoY above 15%
    "q_profit_yoy": 20,       # quarterly net profit growth YoY above 20%
    "sales_cagr": 15,         # annual sales growth (3Y CAGR) above 15%
    "profit_cagr": 15,        # annual profit growth (3Y CAGR) above 15%
    "roe": 15,                # ROE above 15%
    "roce": 18,               # ROCE above 18%
    "roa_fin": 1.0,           # banks/NBFCs/insurers: ROA above 1% (used instead of ROCE)
    "de": 0.5,                # debt-to-equity below 0.5
    "interest_cover": 4,      # interest coverage above 4x
    "margin_drop_pts": 1.5,   # margin is "stable" if it fell by less than this many % points
    "pledge": 0,              # promoter pledge preferably 0%
    "inst_change_pts": 0.5,   # FII+DII up by at least this many % points = "increasing"
    "peg": 1.5,               # PEG (P/E / profit growth) at or below this = reasonable vs growth
    "peer_pe_premium": 1.2,   # P/E up to 1.2x the peer median = reasonable vs peers
}

# SEBI / AMFI market-cap cut-offs in Rs crore. AMFI ranks every listed
# company by 6-month average full market cap: Large = rank 1-100,
# Mid = 101-250, Small = 251 onwards. These cut-offs are from the list
# published July 2026 (Jan-Jun 2026 averages, in force from 1 Aug 2026).
# Update them when AMFI publishes its next list (early January 2027).
LARGE_CAP_CUTOFF_CR = 106_000
MID_CAP_CUTOFF_CR = 33_664
AMFI_LIST_NAME = "AMFI list, Jul 2026"
MICRO_CAP_CUTOFF_CR = 5_000   # not a SEBI category - a common market convention

# Overall score bands: (minimum score, label, colour)
RATING_BANDS = [
    (80, "Excellent", "#15803d"),
    (65, "Good", "#4d7c0f"),
    (50, "Average", "#b45309"),
    (35, "Weak", "#c2410c"),
    (0, "Poor", "#b91c1c"),
]

GROUPS = ["Growth", "Quality", "Balance Sheet", "Ownership", "Valuation"]

PASS, CLOSE, FAIL, NODATA, NA = "Pass", "Close", "Fail", "No data", "N/A"

# Yahoo statement row names (first match wins)
REVENUE = ["Total Revenue", "Operating Revenue"]
NET_INCOME = ["Net Income", "Net Income Common Stockholders",
              "Net Income From Continuing Operation Net Minority Interest"]
EBIT = ["EBIT", "Operating Income"]
OP_INCOME = ["Operating Income", "EBIT"]
INTEREST = ["Interest Expense", "Interest Expense Non Operating"]
GROSS_PROFIT = ["Gross Profit"]
EPS = ["Diluted EPS", "Basic EPS"]
TOTAL_ASSETS = ["Total Assets"]
CURRENT_ASSETS = ["Current Assets"]
CURRENT_LIAB = ["Current Liabilities"]
TOTAL_DEBT = ["Total Debt"]
LT_DEBT = ["Long Term Debt", "Long Term Debt And Capital Lease Obligation"]
EQUITY = ["Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"]
SHARES = ["Ordinary Shares Number", "Share Issued"]
CFO = ["Operating Cash Flow", "Cash Flow From Continuing Operating Activities"]
FCF = ["Free Cash Flow"]
CAPEX = ["Capital Expenditure"]

EXCHANGE_LABELS = {"NSI": "NSE", "BSE": "BSE", "NMS": "NASDAQ", "NGM": "NASDAQ", "NCM": "NASDAQ",
                   "NYQ": "NYSE", "ASE": "NYSE American", "PCX": "NYSE Arca"}
EXCHANGE_PRIORITY = {"NSI": 0, "BSE": 1}
FIN_INDUSTRY_WORDS = ("bank", "credit services", "insurance", "mortgage", "financial conglomerate")


# ==========================================================================
# SMALL HELPERS
# ==========================================================================

def _num(x):
    """Float or None (for None, NaN, inf, text)."""
    try:
        if x is None or isinstance(x, bool):
            return None
        v = float(x)
        return None if math.isnan(v) or math.isinf(v) else v
    except (TypeError, ValueError):
        return None


def curve_score(value, points):
    """Piecewise-linear score (0-10) of value on a curve of (value, score) points."""
    if value is None:
        return None
    if value <= points[0][0]:
        return float(points[0][1])
    if value >= points[-1][0]:
        return float(points[-1][1])
    for (x0, s0), (x1, s1) in zip(points, points[1:]):
        if x0 <= value <= x1:
            return s0 + (s1 - s0) * (value - x0) / (x1 - x0)
    return None


def higher_is_better(value, t):
    """At the threshold = 8/10, 60% above it = 10/10, zero = 2/10."""
    return curve_score(value, [(-0.5 * t, 0), (0, 2), (0.66 * t, 5), (t, 8), (1.6 * t, 10)])


def lower_is_better(value, t):
    """Zero = 10/10, at the threshold = 8/10, 5x the threshold = 0/10."""
    return curve_score(value, [(0, 10), (t, 8), (1.6 * t, 5), (3 * t, 2), (5 * t, 0)])


def _clean(df):
    """Statement with dates as columns (newest first) and numeric values."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return None
    df = df.copy()
    try:
        df.columns = pd.to_datetime(df.columns)
    except (ValueError, TypeError):
        pass
    df = df[sorted(df.columns, reverse=True)]
    df = df.apply(pd.to_numeric, errors="coerce").dropna(axis=1, how="all")
    return None if df.empty else df


def _get(df, names, col=0):
    """Value of the first available row in `names` for the col-th newest period."""
    if df is None or df.shape[1] <= col:
        return None
    for n in names:
        if n in df.index:
            row = df.loc[n]
            if isinstance(row, pd.DataFrame):
                row = row.iloc[0]
            v = _num(row.iloc[col])
            if v is not None:
                return v
    return None


def _series(df, names):
    """Period -> value (newest first, gaps dropped) for the first available row."""
    if df is None:
        return None
    for n in names:
        if n in df.index:
            row = df.loc[n]
            if isinstance(row, pd.DataFrame):
                row = row.iloc[0]
            s = pd.to_numeric(row, errors="coerce").dropna()
            if len(s):
                return s.sort_index(ascending=False)
    return None


def _div(a, b):
    a, b = _num(a), _num(b)
    if a is None or b is None or b == 0:
        return None
    return a / b


def _period_label(ts):
    try:
        return pd.Timestamp(ts).strftime("%b %Y")
    except (ValueError, TypeError):
        return str(ts)


def indian_number(n, decimals=0):
    """1234567.8 -> '12,34,568' (Indian digit grouping)."""
    n = _num(n)
    if n is None:
        return "-"
    neg = n < 0
    s = f"{abs(n):.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + whole + ("." + frac if frac else "")


def _currency_symbol(currency):
    return {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}.get(currency, (currency or "") + " ")


def money(n, currency):
    """Big amounts: Rs crore for INR, millions/billions otherwise."""
    n = _num(n)
    if n is None:
        return "-"
    if currency == "INR":
        return f"₹{indian_number(n / 1e7)} Cr"
    sym = _currency_symbol(currency)
    if abs(n) >= 1e12:
        return f"{sym}{n / 1e12:,.2f}T"
    if abs(n) >= 1e9:
        return f"{sym}{n / 1e9:,.2f}B"
    return f"{sym}{n / 1e6:,.1f}M"


def price_text(p, currency):
    p = _num(p)
    if p is None:
        return "-"
    if currency == "INR":
        return f"₹{indian_number(p, 2)}"
    return f"{_currency_symbol(currency)}{p:,.2f}"


def _pct(v, signed=False):
    if v is None:
        return "-"
    return f"{v:+.1f}%" if signed else f"{v:.1f}%"


def _growth(cur, prev):
    """(% growth, note). Handles losses, where a % change means nothing."""
    cur, prev = _num(cur), _num(prev)
    if cur is None or prev is None:
        return None, None
    if prev > 0:
        return (cur / prev - 1) * 100, None
    if cur > 0:
        return None, "Turned profitable"
    return None, "Loss-making"


def _yoy_pairs(s):
    """For a quarterly series (newest first): [(label, current, same-quarter-last-year)]."""
    out = []
    if s is None:
        return out
    idx = list(s.index)
    for i, d in enumerate(idx):
        for j in range(i + 1, len(idx)):
            try:
                gap = (pd.Timestamp(d) - pd.Timestamp(idx[j])).days
            except (ValueError, TypeError):
                continue
            if 330 <= gap <= 400:
                out.append((_period_label(d), _num(s[d]), _num(s[idx[j]])))
                break
    return out


def _cagr(series, max_years=3):
    """(growth % a year, years used, note) between the newest year and up to max_years earlier."""
    if series is None or len(series) < 2:
        return None, 0, None
    years = min(max_years, len(series) - 1)
    end, start = _num(series.iloc[0]), _num(series.iloc[years])
    if end is None or start is None:
        return None, years, None
    if start > 0 and end > 0:
        return ((end / start) ** (1 / years) - 1) * 100, years, None
    if start > 0 >= end:
        return None, years, "Turned to loss"
    if start <= 0 < end:
        return None, years, "Turned profitable"
    return None, years, "Loss-making"


# ==========================================================================
# STEP 1 - FIND THE STOCK
# ==========================================================================

def search_stocks(query: str, max_results: int = 10) -> list[dict]:
    """Company name or symbol -> list of {symbol, name, exchange}, NSE first."""
    import yfinance as yf

    q = (query or "").strip()
    if not q:
        return []
    try:
        quotes = yf.Search(q, max_results=max_results, news_count=0).quotes or []
    except Exception:  # noqa: BLE001 - search is best effort, we fall back below
        quotes = []

    out, seen = [], set()
    for item in quotes:
        if item.get("quoteType") != "EQUITY":
            continue
        sym = item.get("symbol")
        if not sym or sym in seen:
            continue
        seen.add(sym)
        ex = item.get("exchange", "")
        out.append(dict(symbol=sym,
                        name=item.get("longname") or item.get("shortname") or sym,
                        exchange=EXCHANGE_LABELS.get(ex, item.get("exchDisp") or ex or "-"),
                        _rank=EXCHANGE_PRIORITY.get(ex, 2)))
    out.sort(key=lambda d: d["_rank"])  # stable: keeps Yahoo's relevance order within each exchange

    if not out:
        # Search found nothing: treat the text as a ticker and try NSE, then BSE.
        token = re.sub(r"\s+", "", q.upper())
        if re.fullmatch(r"[A-Z0-9&\-\.]{1,20}", token):
            if "." in token:
                out = [dict(symbol=token, name=token, exchange="-", _rank=0)]
            else:
                out = [dict(symbol=f"{token}.NS", name=token, exchange="NSE", _rank=0),
                       dict(symbol=f"{token}.BO", name=token, exchange="BSE", _rank=1)]
    for d in out:
        d.pop("_rank", None)
    return out


# ==========================================================================
# STEP 2 - FETCH THE DATA
# ==========================================================================

class NoDataError(Exception):
    """Yahoo returned nothing useful for this symbol."""


def _is_rate_limit(e):
    text = f"{type(e).__name__} {e}".lower()
    return "ratelimit" in text.replace(" ", "") or "too many requests" in text


def fetch_company(symbol: str) -> dict:
    """Download profile, ratios and annual/quarterly statements for one symbol."""
    import yfinance as yf

    t = yf.Ticker(symbol)
    try:
        info = t.info or {}
    except Exception as e:  # noqa: BLE001
        if _is_rate_limit(e):
            raise
        info = {}

    def grab(attr):
        try:
            return getattr(t, attr)
        except Exception as e:  # noqa: BLE001
            if _is_rate_limit(e):
                raise
            return None

    raw = dict(
        symbol=symbol,
        info=info,
        income=grab("income_stmt"),
        balance=grab("balance_sheet"),
        cashflow=grab("cashflow"),
        q_income=grab("quarterly_income_stmt"),
        history=None,
        fetched=datetime.now(timezone.utc).isoformat(),
    )
    try:
        hist = t.history(period="1y", auto_adjust=True)
        if hist is not None and not hist.empty:
            raw["history"] = hist["Close"]
    except Exception:  # noqa: BLE001
        pass

    has_price = any(_num(info.get(k)) for k in ("currentPrice", "regularMarketPrice", "marketCap"))
    if not has_price and _clean(raw["income"]) is None:
        raise NoDataError(f"No data found for {symbol}")
    return raw


def fetch_peer_pe(symbols, default_suffix=".NS") -> list[dict]:
    """P/E of each peer symbol (only the quick profile call, no statements)."""
    import yfinance as yf

    out = []
    for s in symbols:
        s = s.strip().upper()
        if not s:
            continue
        if "." not in s:
            s += default_suffix
        try:
            info = yf.Ticker(s).info or {}
        except Exception as e:  # noqa: BLE001
            if _is_rate_limit(e):
                raise
            info = {}
        pe = _num(info.get("trailingPE"))
        out.append(dict(symbol=s, name=info.get("shortName") or s,
                        pe=pe if pe and pe > 0 else None))
    return out


# ==========================================================================
# STEP 3 - ANALYSE
# ==========================================================================

def classify_cap(market_cap, currency) -> dict:
    mc = _num(market_cap)
    if mc is None or mc <= 0:
        return dict(category="Unknown", detail="Market cap not available", color="#6b7280")
    if currency == "INR":
        cr = mc / 1e7
        if cr >= LARGE_CAP_CUTOFF_CR:
            return dict(category="Large Cap", color="#1d4ed8",
                        detail=f"Top 100 by market cap (≥ ₹{indian_number(LARGE_CAP_CUTOFF_CR)} Cr, {AMFI_LIST_NAME})")
        if cr >= MID_CAP_CUTOFF_CR:
            return dict(category="Mid Cap", color="#7c3aed",
                        detail=f"Rank 101-250 (₹{indian_number(MID_CAP_CUTOFF_CR)} - "
                               f"{indian_number(LARGE_CAP_CUTOFF_CR)} Cr, {AMFI_LIST_NAME})")
        if cr >= MICRO_CAP_CUTOFF_CR:
            return dict(category="Small Cap", color="#0f766e",
                        detail=f"Rank 251+ (below ₹{indian_number(MID_CAP_CUTOFF_CR)} Cr, {AMFI_LIST_NAME})")
        return dict(category="Micro Cap", color="#b45309",
                    detail=f"Small cap under SEBI rules; below ₹{indian_number(MICRO_CAP_CUTOFF_CR)} Cr "
                           "is commonly called micro cap")
    if currency == "USD":
        for floor, name in ((200e9, "Mega Cap"), (10e9, "Large Cap"), (2e9, "Mid Cap"), (300e6, "Small Cap")):
            if mc >= floor:
                return dict(category=name, color="#1d4ed8", detail="US convention by market cap")
        return dict(category="Micro Cap", color="#b45309", detail="US convention: below $300M")
    return dict(category="Unclassified", color="#6b7280",
                detail="Cap categories are set up for Indian (₹) and US ($) listings")


def _is_financial(info) -> bool:
    sector = (info.get("sector") or "").lower()
    industry = (info.get("industry") or "").lower()
    return sector == "financial services" and any(w in industry for w in FIN_INDUSTRY_WORDS)


def compute_values(raw: dict, fin: bool) -> dict:
    """Every number the checklist and the info tables need."""
    info = raw.get("info") or {}
    inc, bal, cf = _clean(raw.get("income")), _clean(raw.get("balance")), _clean(raw.get("cashflow"))
    q_inc = _clean(raw.get("q_income"))
    v = {}

    def pct(key):
        x = _num(info.get(key))
        return None if x is None else x * 100

    price = _num(info.get("currentPrice")) or _num(info.get("regularMarketPrice")) or _num(info.get("previousClose"))
    revenue, net_income = _get(inc, REVENUE), _get(inc, NET_INCOME)
    equity, total_assets = _get(bal, EQUITY), _get(bal, TOTAL_ASSETS)
    v["price"] = price

    # ---- Quarterly YoY growth (statements first, Yahoo's summary figure as back-up)
    for key, rows, info_keys in (("q_sales", REVENUE, ("revenueGrowth",)),
                                 ("q_profit", NET_INCOME, ("earningsQuarterlyGrowth", "earningsGrowth"))):
        pairs = _yoy_pairs(_series(q_inc, rows))
        val, note, basis = None, None, None
        if pairs:
            label, cur, prev = pairs[0]
            val, note = _growth(cur, prev)
            basis = f"{label} vs a year earlier"
        if val is None and note is None:
            for k in info_keys:
                if pct(k) is not None:
                    val, basis = pct(k), "latest quarter vs a year earlier"
                    break
        v[key], v[key + "_note"], v[key + "_basis"] = val, note, basis

    # ---- 3-year CAGR
    v["sales_cagr"], v["sales_years"], v["sales_cagr_note"] = _cagr(_series(inc, REVENUE))
    v["profit_cagr"], v["profit_years"], v["profit_cagr_note"] = _cagr(_series(inc, NET_INCOME))

    # ---- Returns
    v["roe"] = pct("returnOnEquity")
    if v["roe"] is None and _div(net_income, equity) is not None and (equity or 0) > 0:
        v["roe"] = _div(net_income, equity) * 100
    ebit = _get(inc, EBIT)
    cl = _get(bal, CURRENT_LIAB)
    cap_employed = total_assets - cl if total_assets is not None and cl is not None else None
    v["roce"] = ebit / cap_employed * 100 if ebit is not None and cap_employed and cap_employed > 0 else None
    v["roa"] = pct("returnOnAssets")
    if v["roa"] is None and _div(net_income, total_assets) is not None:
        v["roa"] = _div(net_income, total_assets) * 100

    # ---- Margin trend (operating margin; net margin for lenders)
    rows = NET_INCOME if fin else OP_INCOME
    margins = []
    if inc is not None:
        for i, col in enumerate(inc.columns[:4]):
            m = _div(_get(inc, rows, i), _get(inc, REVENUE, i))
            if m is not None:
                margins.append((_period_label(col), m * 100))
    v["margins"] = list(reversed(margins))  # oldest first
    v["opm_ttm"] = pct("operatingMargins")
    v["npm"] = pct("profitMargins")

    # ---- Balance sheet
    de = _num(info.get("debtToEquity"))
    v["de"] = None if de is None else de / 100  # Yahoo gives it as a percentage
    if v["de"] is None and (equity or 0) > 0:
        debt = _get(bal, TOTAL_DEBT)
        v["de"] = (debt or 0.0) / equity if bal is not None else None
    v["current_ratio"] = _num(info.get("currentRatio")) or _div(_get(bal, CURRENT_ASSETS), cl)
    interest = _get(inc, INTEREST)
    interest = abs(interest) if interest is not None else None
    v["interest_note"] = None
    if ebit is not None and interest:
        v["interest_cover"] = ebit / interest
    else:
        v["interest_cover"] = None
        if ebit is not None and ebit > 0 and (interest == 0 or (interest is None and (v["de"] or 0) < 0.05)):
            v["interest_note"] = "No interest cost"
    ocf = _series(cf, CFO)
    v["ocf"] = [] if ocf is None else [_num(x) for x in ocf.iloc[:3]]  # newest first
    fcf = _get(cf, FCF)
    if fcf is None and _get(cf, CFO) is not None and _get(cf, CAPEX) is not None:
        fcf = _get(cf, CFO) + _get(cf, CAPEX)  # capex is reported as a negative number
    v["fcf"] = fcf

    # ---- EPS growth: is it positive and accelerating?
    v["eps_g0"] = v["eps_g1"] = v["eps_note"] = v["eps_basis"] = None
    q_pairs = _yoy_pairs(_series(q_inc, EPS))
    if len(q_pairs) >= 2 and all(p[2] and p[2] > 0 for p in q_pairs[:2]):
        v["eps_g0"], _ = _growth(q_pairs[0][1], q_pairs[0][2])
        v["eps_g1"], _ = _growth(q_pairs[1][1], q_pairs[1][2])
        v["eps_basis"] = f"quarterly EPS YoY: {q_pairs[0][0]} vs {q_pairs[1][0]}"
    else:
        eps_a, basis = _series(inc, EPS), "annual EPS"
        if eps_a is None or len(eps_a) < 2:
            eps_a, basis = _series(inc, NET_INCOME), "annual net profit (EPS not reported)"
        if eps_a is not None and len(eps_a) >= 2:
            v["eps_g0"], v["eps_note"] = _growth(eps_a.iloc[0], eps_a.iloc[1])
            if len(eps_a) >= 3:
                v["eps_g1"], _ = _growth(eps_a.iloc[1], eps_a.iloc[2])
            v["eps_basis"] = f"{basis}: {_period_label(eps_a.index[0])} vs {_period_label(eps_a.index[1])}"

    # ---- Valuation
    eps_ttm = _num(info.get("trailingEps"))
    v["eps_ttm"] = eps_ttm
    v["pe"] = _num(info.get("trailingPE"))
    if v["pe"] is None and price and eps_ttm and eps_ttm > 0:
        v["pe"] = price / eps_ttm
    v["loss_making"] = (eps_ttm is not None and eps_ttm < 0) or (
        v["pe"] is None and net_income is not None and net_income < 0)
    if v["loss_making"]:
        v["pe"] = None
    growth = v["profit_cagr"]
    v["peg"] = v["pe"] / growth if v["pe"] and growth and growth > 0 else None
    v["pb"] = _num(info.get("priceToBook"))
    v["ev_ebitda"] = _num(info.get("enterpriseToEbitda"))
    if v["ev_ebitda"] is not None and v["ev_ebitda"] <= 0:
        v["ev_ebitda"] = None
    v["book_value"] = _num(info.get("bookValue"))

    # ---- Ownership & dividend
    v["promoter"] = pct("heldPercentInsiders")
    v["institutions"] = pct("heldPercentInstitutions")
    rate = _num(info.get("dividendRate")) or _num(info.get("trailingAnnualDividendRate"))
    if rate is not None and price:
        v["div_yield"] = rate / price * 100
    elif _num(info.get("trailingAnnualDividendYield")) is not None:
        v["div_yield"] = _num(info["trailingAnnualDividendYield"]) * 100
    elif _num(info.get("dividendYield")) is not None:
        v["div_yield"] = _num(info["dividendYield"])  # yfinance 1.x gives this already in %
    else:
        v["div_yield"] = 0.0 if info else None
    v["beta"] = _num(info.get("beta"))
    return v


def _check(key, name, group, rule, value_text, score, status, detail=""):
    return dict(key=key, name=name, group=group, rule=rule, value=value_text,
                score=None if score is None else round(score, 1), status=status, detail=detail)


def _status_high(v, t):
    return PASS if v >= t else (CLOSE if v >= 0.8 * t else FAIL)


def _status_low(v, t):
    return PASS if v <= t else (CLOSE if v <= 1.4 * t else FAIL)


def evaluate_checklist(v: dict, fin: bool, extra: dict) -> list[dict]:
    """Your 14 criteria, in your order."""
    T = THRESHOLDS
    out = []

    def growth_check(key, name, group, val, note, t, basis=""):
        rule = f"Above {t:g}%"
        if val is not None:
            out.append(_check(key, name, group, rule, _pct(val, True), higher_is_better(val, t),
                              _status_high(val, t), basis))
        elif note == "Turned profitable":
            out.append(_check(key, name, group, rule, note, 6, CLOSE, basis))
        elif note in ("Turned to loss", "Loss-making"):
            out.append(_check(key, name, group, rule, note, 0, FAIL, basis))
        else:
            out.append(_check(key, name, group, rule, "-", None, NODATA, "Not in Yahoo data"))

    # 1-4 growth
    growth_check("q_sales", "Quarterly sales growth (YoY)", "Growth", v["q_sales"], v["q_sales_note"],
                 T["q_sales_yoy"], v["q_sales_basis"] or "")
    growth_check("q_profit", "Quarterly net profit growth (YoY)", "Growth", v["q_profit"], v["q_profit_note"],
                 T["q_profit_yoy"], v["q_profit_basis"] or "")
    growth_check("sales_cagr", f"Annual sales growth ({v['sales_years'] or 3}Y CAGR)", "Growth",
                 v["sales_cagr"], v["sales_cagr_note"], T["sales_cagr"])
    growth_check("profit_cagr", f"Annual profit growth ({v['profit_years'] or 3}Y CAGR)", "Growth",
                 v["profit_cagr"], v["profit_cagr_note"], T["profit_cagr"])

    # 5 ROE
    t = T["roe"]
    if v["roe"] is not None:
        out.append(_check("roe", "ROE", "Quality", f"Above {t:g}%", _pct(v["roe"]),
                          higher_is_better(v["roe"], t), _status_high(v["roe"], t)))
    else:
        out.append(_check("roe", "ROE", "Quality", f"Above {t:g}%", "-", None, NODATA))

    # 6 ROCE (ROA for lenders)
    if fin:
        t = T["roa_fin"]
        name, rule = "ROA (lenders - used instead of ROCE)", f"Above {t:g}%"
        val = v["roa"]
    else:
        t = T["roce"]
        name, rule, val = "ROCE", f"Above {t:g}%", v["roce"]
    if val is not None:
        out.append(_check("roce", name, "Quality", rule, _pct(val), higher_is_better(val, t), _status_high(val, t)))
    else:
        out.append(_check("roce", name, "Quality", rule, "-", None, NODATA))

    # 7 Debt to equity
    t = T["de"]
    if fin:
        out.append(_check("de", "Debt-to-equity", "Balance Sheet", f"Below {t:g}", "-", None, NA,
                          "Borrowing is a lender's raw material, so this doesn't apply"))
    elif v["de"] is not None:
        out.append(_check("de", "Debt-to-equity", "Balance Sheet", f"Below {t:g}", f"{v['de']:.2f}",
                          lower_is_better(v["de"], t), _status_low(v["de"], t)))
    else:
        out.append(_check("de", "Debt-to-equity", "Balance Sheet", f"Below {t:g}", "-", None, NODATA))

    # 8 Interest coverage
    t = T["interest_cover"]
    rule = f"Above {t:g}x"
    if fin:
        out.append(_check("interest", "Interest coverage", "Balance Sheet", rule, "-", None, NA,
                          "Not meaningful for lenders"))
    elif v["interest_cover"] is not None:
        ic = v["interest_cover"]
        out.append(_check("interest", "Interest coverage", "Balance Sheet", rule, f"{ic:.1f}x",
                          higher_is_better(ic, t), _status_high(ic, t)))
    elif v["interest_note"]:
        out.append(_check("interest", "Interest coverage", "Balance Sheet", rule, v["interest_note"], 10, PASS))
    else:
        out.append(_check("interest", "Interest coverage", "Balance Sheet", rule, "-", None, NODATA))

    # 9 Operating cash flow
    rule = "Positive"
    ocf = [x for x in v["ocf"] if x is not None]
    if fin:
        out.append(_check("ocf", "Operating cash flow", "Balance Sheet", rule, "-", None, NA,
                          "Lenders' cash flow swings with loan growth"))
    elif ocf:
        positives = sum(x > 0 for x in ocf)
        text = f"{'Positive' if ocf[0] > 0 else 'Negative'} (positive in {positives} of last {len(ocf)} yrs)"
        if ocf[0] > 0:
            out.append(_check("ocf", "Operating cash flow", "Balance Sheet", rule, text,
                              10 if positives == len(ocf) else 8, PASS))
        else:
            out.append(_check("ocf", "Operating cash flow", "Balance Sheet", rule, text,
                              3 if positives >= 2 else 0, FAIL))
    else:
        out.append(_check("ocf", "Operating cash flow", "Balance Sheet", rule, "-", None, NODATA))

    # 10 Margin stable or increasing
    name = "Net profit margin trend" if fin else "Operating profit margin trend"
    rule = "Stable or increasing"
    m = v["margins"]
    if len(m) >= 2:
        latest = m[-1][1]
        earlier = statistics.mean(x[1] for x in m[:-1])
        delta = latest - earlier
        drop = T["margin_drop_pts"]
        if delta >= 0:
            word, score, status = "Increasing", 10, PASS
        elif delta >= -drop:
            word, score, status = "Stable", 8, PASS
        elif delta >= -2 * drop:
            word, score, status = "Slightly lower", 5, CLOSE
        else:
            word, score, status = "Falling", 2, FAIL
        text = f"{word}: {m[0][1]:.1f}% → {latest:.1f}% ({delta:+.1f} pts vs earlier avg)"
        out.append(_check("margin", name, "Quality", rule, text, score, status,
                          " · ".join(f"{lbl} {val:.1f}%" for lbl, val in m)))
    else:
        out.append(_check("margin", name, "Quality", rule, "-", None, NODATA))

    # 11 Promoter pledge (Yahoo has no pledge data - entered by you)
    rule = "Preferably 0%"
    pledge = extra.get("pledge")
    if pledge is None:
        out.append(_check("pledge", "Promoter pledge", "Ownership", rule, "Add below", None, NODATA,
                          "Yahoo Finance doesn't publish pledge data"))
    else:
        if pledge <= T["pledge"]:
            score, status = 10, PASS
        elif pledge <= 5:
            score, status = 5, CLOSE
        elif pledge <= 20:
            score, status = 2, FAIL
        else:
            score, status = 0, FAIL
        out.append(_check("pledge", "Promoter pledge", "Ownership", rule, f"{pledge:.1f}% (entered)",
                          score, status))

    # 12 EPS growth positive and accelerating
    rule = "Positive and accelerating"
    g0, g1, note = v["eps_g0"], v["eps_g1"], v["eps_note"]
    basis = v["eps_basis"] or ""
    if g0 is not None:
        if g0 > 0 and g1 is not None and g0 > g1:
            text, score, status = f"{g0:+.1f}% vs {g1:+.1f}% before - accelerating", 10, PASS
        elif g0 > 0 and g1 is None:
            text, score, status = f"{g0:+.1f}% (earlier rate unknown)", 7, CLOSE
        elif g0 > 0:
            text, score, status = f"{g0:+.1f}% vs {g1:+.1f}% before - slowing", 5, CLOSE
        else:
            text, score, status = f"{g0:+.1f}% - falling", 1, FAIL
        out.append(_check("eps", "EPS growth", "Growth", rule, text, score, status, basis))
    elif note == "Turned profitable":
        out.append(_check("eps", "EPS growth", "Growth", rule, "Turned positive", 7, CLOSE, basis))
    elif note == "Loss-making":
        out.append(_check("eps", "EPS growth", "Growth", rule, "Loss / negative EPS", 0, FAIL, basis))
    else:
        out.append(_check("eps", "EPS growth", "Growth", rule, "-", None, NODATA))

    # 13 FII/DII holding trend (Yahoo has only today's level - change entered by you)
    rule = "Preferably increasing"
    change = extra.get("inst_change")
    now = f"Now {v['institutions']:.1f}%" if v["institutions"] is not None else "Level n/a"
    if change is None:
        out.append(_check("inst", "FII/DII holdings", "Ownership", rule, f"{now} · trend: add below", None,
                          NODATA, "Yahoo Finance shows today's holding only, not the quarterly trend"))
    else:
        t = T["inst_change_pts"]
        if change >= t:
            word, score, status = "Increasing", 10, PASS
        elif change > -t:
            word, score, status = "Flat", 6, CLOSE
        else:
            word, score, status = "Decreasing", 2, FAIL
        out.append(_check("inst", "FII/DII holdings", "Ownership", rule,
                          f"{word} ({change:+.1f} pts, entered) · {now}", score, status))

    # 14 Valuation vs growth (PEG) and vs peers (median P/E)
    rule = f"PEG ≤ {T['peg']:g}; P/E ≤ {T['peer_pe_premium']:g}x peer median"
    pe = v["pe"]
    peers = [p for p in (extra.get("peers") or []) if p.get("pe")]
    if v["loss_making"]:
        out.append(_check("valuation", "Valuation (vs growth & peers)", "Valuation", rule,
                          "Loss-making - no P/E", 0, FAIL))
    elif pe is None:
        out.append(_check("valuation", "Valuation (vs growth & peers)", "Valuation", rule, "-", None, NODATA))
    else:
        parts, ok, bits = [], [], [f"P/E {pe:.1f}"]
        t = T["peg"]
        if v["peg"] is not None:
            parts.append(curve_score(v["peg"], [(t / 3, 10), (t * 2 / 3, 9), (t, 7.5), (t * 4 / 3, 5),
                                                (t * 2, 2), (t * 8 / 3, 0)]))
            ok.append(v["peg"] <= t)
            bits.append(f"PEG {v['peg']:.2f}")
        elif (v["profit_cagr"] is not None and v["profit_cagr"] <= 0) or \
                v["profit_cagr_note"] in ("Turned to loss", "Loss-making"):
            parts.append(2.0)
            ok.append(False)
            bits.append("profit not growing")
        if peers:
            med = statistics.median(p["pe"] for p in peers)
            rel = pe / med
            p_ = T["peer_pe_premium"]
            parts.append(curve_score(rel, [(0.5, 10), (0.85, 9), (p_, 7.5), (p_ * 1.25, 5),
                                           (p_ * 1.75, 2), (p_ * 2.5, 0)]))
            ok.append(rel <= p_)
            bits.append(f"peer median {med:.1f} ({rel:.2f}x)")
        if not parts:
            out.append(_check("valuation", "Valuation (vs growth & peers)", "Valuation", rule,
                              " · ".join(bits), None, NODATA, "Add peers below to judge it"))
        else:
            score = sum(parts) / len(parts)
            status = PASS if all(ok) else (CLOSE if score >= 5 else FAIL)
            out.append(_check("valuation", "Valuation (vs growth & peers)", "Valuation", rule,
                              " · ".join(bits), score, status,
                              "" if peers else "Add peers below to also compare with competitors"))
    order = ["q_sales", "q_profit", "sales_cagr", "profit_cagr", "roe", "roce", "de", "interest",
             "ocf", "margin", "pledge", "eps", "inst", "valuation"]
    return sorted(out, key=lambda c: order.index(c["key"]))


def piotroski(inc, bal, cf) -> dict:
    """Piotroski F-score: 9 yes/no checks on the latest two annual reports."""
    tests = []

    def add(name, passed):
        tests.append(dict(name=name, passed=passed))

    ni0, ni1 = _get(inc, NET_INCOME, 0), _get(inc, NET_INCOME, 1)
    ta0, ta1 = _get(bal, TOTAL_ASSETS, 0), _get(bal, TOTAL_ASSETS, 1)
    cfo0 = _get(cf, CFO, 0)
    roa0, roa1 = _div(ni0, ta0), _div(ni1, ta1)

    add("Profitable (ROA > 0)", None if roa0 is None else roa0 > 0)
    add("Positive operating cash flow", None if cfo0 is None else cfo0 > 0)
    add("ROA improved vs last year", None if roa0 is None or roa1 is None else roa0 > roa1)
    add("Cash flow higher than profit (quality of earnings)",
        None if cfo0 is None or ni0 is None else cfo0 > ni0)

    def lev(col):
        d = _get(bal, LT_DEBT, col)
        if d is None:
            d = _get(bal, TOTAL_DEBT, col)
        if d is None and _get(bal, EQUITY, col) is not None:
            d = 0.0  # balance sheet present but no debt row: treat as debt-free
        return _div(d, _get(bal, TOTAL_ASSETS, col))

    l0, l1 = lev(0), lev(1)
    add("Long-term debt ratio fell (or zero)", None if l0 is None or l1 is None else (l0 < l1 or l0 == 0))
    cr0 = _div(_get(bal, CURRENT_ASSETS, 0), _get(bal, CURRENT_LIAB, 0))
    cr1 = _div(_get(bal, CURRENT_ASSETS, 1), _get(bal, CURRENT_LIAB, 1))
    add("Current ratio improved", None if cr0 is None or cr1 is None else cr0 > cr1)
    s0, s1 = _get(bal, SHARES, 0), _get(bal, SHARES, 1)
    add("No new shares issued", None if s0 is None or s1 is None else s0 <= s1 * 1.002)
    gm0 = _div(_get(inc, GROSS_PROFIT, 0), _get(inc, REVENUE, 0))
    gm1 = _div(_get(inc, GROSS_PROFIT, 1), _get(inc, REVENUE, 1))
    add("Gross margin improved", None if gm0 is None or gm1 is None else gm0 > gm1)
    at0, at1 = _div(_get(inc, REVENUE, 0), ta0), _div(_get(inc, REVENUE, 1), ta1)
    add("Asset turnover improved", None if at0 is None or at1 is None else at0 > at1)

    available = sum(t["passed"] is not None for t in tests)
    score = sum(t["passed"] is True for t in tests)
    if available < 6:
        verdict = "Not enough data"
    elif score >= 7:
        verdict = "Strong"
    elif score >= 4:
        verdict = "Average"
    else:
        verdict = "Weak"
    return dict(score=score, available=available, verdict=verdict, tests=tests)


def rating_for(score):
    if score is None:
        return "No score", "#6b7280"
    for floor, label, color in RATING_BANDS:
        if score >= floor:
            return label, color
    return RATING_BANDS[-1][1], RATING_BANDS[-1][2]


def _other_fundamentals(v, fin, currency):
    """Useful numbers shown for reference (not part of the score)."""
    f2 = lambda x: "-" if x is None else f"{x:.2f}"  # noqa: E731
    rows = [
        ("P/E (trailing)", "Loss-making" if v["loss_making"] else f2(v["pe"])),
        ("PEG (P/E ÷ 3Y profit CAGR)", f2(v["peg"])),
        ("Price to book", f2(v["pb"])),
        ("EV / EBITDA", "-" if fin else f2(v["ev_ebitda"])),
        ("Operating margin (TTM)", "-" if fin else _pct(v["opm_ttm"])),
        ("Net profit margin (TTM)", _pct(v["npm"])),
        ("ROA", _pct(v["roa"])),
        ("Current ratio", "-" if fin else f2(v["current_ratio"])),
        ("Free cash flow (latest year)", "-" if fin else money(v["fcf"], currency)),
        ("EPS (TTM)", f2(v["eps_ttm"])),
        ("Book value / share", f2(v["book_value"])),
        ("Dividend yield", _pct(v["div_yield"])),
        ("Promoter / insider holding", _pct(v["promoter"])),
        ("FII + DII (institutional) holding", _pct(v["institutions"])),
        ("Beta (volatility vs market)", f2(v["beta"])),
    ]
    return [dict(Metric=a, Value=b) for a, b in rows if b != "-"]


def _financials_table(inc, currency):
    """Last 4-5 years: revenue, net profit, operating margin, EPS (oldest first)."""
    if inc is None:
        return None
    rows = {}
    div = 1e7 if currency == "INR" else 1e6
    for i, col in enumerate(inc.columns[:5]):
        rev, ni = _get(inc, REVENUE, i), _get(inc, NET_INCOME, i)
        op, eps = _get(inc, OP_INCOME, i), _get(inc, EPS, i)
        rows[_period_label(col)] = {
            "Revenue": None if rev is None else rev / div,
            "Net Profit": None if ni is None else ni / div,
            "Operating Margin %": None if _div(op, rev) is None else _div(op, rev) * 100,
            "EPS": eps,
        }
    df = pd.DataFrame(rows).T.iloc[::-1]
    df = df.apply(pd.to_numeric, errors="coerce").dropna(how="all")
    return df if not df.empty else None


def analyse(raw: dict, extra: dict | None = None) -> dict:
    """Turn raw Yahoo data (plus anything you entered by hand) into everything the app shows.

    extra = {"pledge": % or None, "inst_change": % points or None,
             "peers": [{"symbol", "name", "pe"}, ...]}
    """
    extra = extra or {}
    info = raw.get("info") or {}
    inc, bal, cf = _clean(raw.get("income")), _clean(raw.get("balance")), _clean(raw.get("cashflow"))
    fin = _is_financial(info)
    currency = info.get("currency") or info.get("financialCurrency") or ""
    fin_currency = info.get("financialCurrency") or currency

    v = compute_values(raw, fin)
    checks = evaluate_checklist(v, fin, extra)

    scored = [c for c in checks if c["score"] is not None]
    overall = round(sum(c["score"] for c in scored) / len(scored) * 10, 1) if scored else None
    rating, rating_color = rating_for(overall)
    groups = {}
    for g in GROUPS:
        s = [c["score"] for c in checks if c["group"] == g and c["score"] is not None]
        groups[g] = dict(score=round(sum(s) / len(s) * 10, 1) if s else None, count=len(s))

    pio = piotroski(inc, bal, cf)

    strengths = [f"{c['name']}: {c['value']}" for c in checks if c["status"] == PASS]
    red_flags = [f"{c['name']}: {c['value']}" for c in checks if c["status"] == FAIL]
    if v["loss_making"] and not any(c["key"] == "valuation" and c["status"] == FAIL for c in checks):
        red_flags.insert(0, "Company is making a loss")
    if not fin and v["current_ratio"] is not None and v["current_ratio"] < 1:
        red_flags.append(f"Current ratio below 1 ({v['current_ratio']:.2f}) - short-term dues exceed assets")
    if pio["available"] >= 6 and pio["score"] >= 7:
        strengths.append(f"Strong Piotroski F-score ({pio['score']}/9)")
    if pio["available"] >= 6 and pio["score"] <= 3:
        red_flags.append(f"Weak Piotroski F-score ({pio['score']}/9)")

    price = v["price"]
    hi, lo = _num(info.get("fiftyTwoWeekHigh")), _num(info.get("fiftyTwoWeekLow"))
    symbol = raw.get("symbol") or info.get("symbol") or ""
    exchange = info.get("fullExchangeName") or info.get("exchange") or ""
    if symbol.endswith(".NS"):
        exchange = "NSE"
    elif symbol.endswith(".BO"):
        exchange = "BSE"

    profile = dict(
        name=info.get("longName") or info.get("shortName") or symbol,
        symbol=symbol,
        base_symbol=symbol.split(".")[0],
        exchange=exchange,
        sector=info.get("sector") or "-",
        industry=info.get("industry") or "-",
        currency=currency,
        price=price,
        price_text=price_text(price, currency),
        market_cap=_num(info.get("marketCap")),
        market_cap_text=money(info.get("marketCap"), currency),
        cap=classify_cap(info.get("marketCap"), currency),
        high_52w=hi, low_52w=lo,
        from_high_pct=None if not (price and hi) else (price / hi - 1) * 100,
        summary=info.get("longBusinessSummary") or "",
        is_financial=fin,
    )

    return dict(
        profile=profile,
        checks=checks,
        passed=sum(c["status"] == PASS for c in checks),
        scored_count=len(scored),
        needs_input=[c["name"] for c in checks if c["status"] == NODATA and c["key"] in ("pledge", "inst")],
        groups=groups,
        overall=overall,
        rating=rating,
        rating_color=rating_color,
        piotroski=pio,
        strengths=strengths,
        red_flags=red_flags,
        other=_other_fundamentals(v, fin, fin_currency),
        financials=_financials_table(inc, fin_currency),
        financials_unit="₹ Cr" if fin_currency == "INR" else f"{fin_currency} M",
        history=raw.get("history"),
        latest_fy=_period_label(inc.columns[0]) if inc is not None else None,
        fetched=raw.get("fetched"),
        values=v,
    )
