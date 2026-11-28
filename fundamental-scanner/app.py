"""
Fundamental Scanner - Streamlit app.

Type a stock name, get its market-cap category, key fundamentals and a
score out of 100 based on your 14-point checklist.
Run locally with:  streamlit run app.py
"""
import html
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

import scanner as sc

# ---- Branding: change these two lines to rename the app ------------------
APP_NAME = "Fundamental Scanner"
APP_TAGLINE = "Type a stock name - get its market cap, your 14-point fundamental checklist and a score out of 100."

EXAMPLES = ["Reliance", "HDFC Bank", "Infosys", "Titan"]
RESULT_ICON = {sc.PASS: "✅ Pass", sc.CLOSE: "🟡 Close", sc.FAIL: "❌ Fail",
               sc.NODATA: "⚪ No data", sc.NA: "➖ N/A"}

st.set_page_config(page_title=APP_NAME, page_icon="📊", layout="centered")

st.markdown(
    "<style>"
    ".fs-card{border:1px solid rgba(128,128,128,.28);border-radius:14px;padding:14px 16px;margin:4px 0 10px 0}"
    ".fs-name{font-size:1.4rem;font-weight:700;line-height:1.25}"
    ".fs-muted{opacity:.72;font-size:.9rem}"
    ".fs-badge{display:inline-block;padding:4px 12px;border-radius:999px;font-weight:700;font-size:.95rem;color:#fff}"
    ".fs-label{font-size:.875rem;opacity:.8;margin-bottom:4px}"
    ".fs-ring-wrap{position:relative;width:156px;height:156px;margin:4px auto 0 auto}"
    ".fs-ring{position:absolute;inset:0;border-radius:50%;"
    "-webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 15px),#000 calc(100% - 14px));"
    "mask:radial-gradient(farthest-side,transparent calc(100% - 15px),#000 calc(100% - 14px))}"
    ".fs-ring-text{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center}"
    ".fs-ring-num{font-size:2.6rem;font-weight:800;line-height:1}"
    ".fs-ring-sub{font-size:.8rem;opacity:.7}"
    ".fs-rating{text-align:center;font-weight:800;font-size:1.15rem;margin-top:6px}"
    ".fs-bar-row{margin:9px 0}"
    ".fs-bar-top{display:flex;justify-content:space-between;font-size:.92rem;margin-bottom:3px}"
    ".fs-bar{height:10px;border-radius:6px;background:rgba(128,128,128,.18);overflow:hidden}"
    ".fs-bar>div{height:100%;border-radius:6px}"
    ".fs-list{margin:0;padding-left:1.1rem}"
    ".fs-list li{margin:3px 0}"
    "</style>",
    unsafe_allow_html=True,
)


# ---- Cached data access -----------------------------------------------------
@st.cache_data(ttl=24 * 3600, show_spinner=False)
def cached_search(query):
    return sc.search_stocks(query)


@st.cache_data(ttl=3600, show_spinner=False)
def cached_fetch(symbol):
    return sc.fetch_company(symbol)


@st.cache_data(ttl=3600, show_spinner=False)
def cached_peers(symbols, suffix):
    return sc.fetch_peer_pe(list(symbols), suffix)


# ---- Small render helpers ---------------------------------------------------
def esc(x):
    return html.escape(str(x if x is not None else ""))


def score_ring(score, color, label):
    pct = 0 if score is None else max(0.0, min(100.0, score))
    num = "-" if score is None else f"{score:.0f}"
    return (
        '<div class="fs-ring-wrap">'
        f'<div class="fs-ring" style="background:conic-gradient({color} {pct}%, rgba(128,128,128,.18) 0)"></div>'
        f'<div class="fs-ring-text"><div class="fs-ring-num">{num}</div><div class="fs-ring-sub">out of 100</div></div>'
        "</div>"
        f'<div class="fs-rating" style="color:{color}">{esc(label)}</div>'
    )


def group_bars(groups):
    parts = []
    for name, d in groups.items():
        s = d["score"]
        _, color = sc.rating_for(s)
        right = "no data" if s is None else f"{s:.0f}/100"
        parts.append(
            '<div class="fs-bar-row">'
            f'<div class="fs-bar-top"><span>{esc(name)}</span><span><b>{right}</b></span></div>'
            f'<div class="fs-bar"><div style="width:{0 if s is None else s}%;background:{color}"></div></div>'
            "</div>"
        )
    return "".join(parts)


def bullet_list(items, empty_text):
    if not items:
        return f'<div class="fs-muted">{esc(empty_text)}</div>'
    return '<ul class="fs-list">' + "".join(f"<li>{esc(i)}</li>" for i in items) + "</ul>"


def ist_time(iso):
    try:
        return datetime.fromisoformat(iso).astimezone(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M %p IST")
    except (TypeError, ValueError):
        return "-"


def set_query(q):
    st.session_state["query"] = q


def show_error(e, symbol):
    if sc._is_rate_limit(e):
        st.error("Yahoo Finance is limiting requests right now. Wait a minute and tap Scan again.")
    else:
        st.error(f"Couldn't load data for {symbol}. Please try again in a moment.")
        with st.expander("Technical details"):
            st.code(f"{type(e).__name__}: {e}")


# ---- Search -----------------------------------------------------------------
st.title(f"📊 {APP_NAME}")
st.caption(APP_TAGLINE)

with st.form("search", border=False):
    c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
    typed = c1.text_input("Stock name or symbol", placeholder="e.g. Tata Steel, INFY, HDFC Bank")
    if c2.form_submit_button("Scan", type="primary", width="stretch") and typed.strip():
        set_query(typed.strip())

query = st.session_state.get("query")

if not query:
    st.write("Try one:")
    cols = st.columns(len(EXAMPLES))
    for col, ex in zip(cols, EXAMPLES):
        col.button(ex, on_click=set_query, args=(ex,), width="stretch")
    st.info(
        "Enter any NSE/BSE company (US stocks work too). The scanner pulls the latest numbers from "
        "Yahoo Finance, tells you whether it is Large, Mid, Small or Micro cap, and checks it against "
        "your 14 fundamental rules - growth, ROE/ROCE, debt, cash flow, margins, EPS, ownership "
        "and valuation - to give a score out of 100."
    )
    st.stop()

with st.spinner(f"Searching for “{query}”…"):
    matches = cached_search(query)

if not matches:
    st.warning(f"No listed company found for “{query}”. Try the full company name or the NSE symbol.")
    st.stop()

pick = 0
if len(matches) > 1:
    labels = [f"{m['name']} — {m['symbol']} ({m['exchange']})" for m in matches]
    pick = st.selectbox("Not the right company? Pick another match:", range(len(matches)),
                        format_func=lambda i: labels[i], key=f"pick_{query}")
symbol = matches[pick]["symbol"]

with st.spinner(f"Analysing {symbol}…"):
    try:
        raw = cached_fetch(symbol)
    except sc.NoDataError:
        st.warning(f"Yahoo Finance has no fundamentals for {symbol}. "
                   "Pick the other exchange above or try a different name.")
        st.stop()
    except Exception as e:  # noqa: BLE001
        show_error(e, symbol)
        st.stop()

# Page sections are laid out first, then filled once the inputs below are read.
header_box = st.container()
score_box = st.container()
check_box = st.container()
extra_box = st.expander("➕ Add what Yahoo doesn't have: promoter pledge, FII/DII trend, peers")

suffix = ".NS" if symbol.endswith(".NS") else (".BO" if symbol.endswith(".BO") else "")
base = symbol.split(".")[0]
with extra_box:
    if suffix:
        st.markdown(f"Find these on the stock's [Screener page](https://www.screener.in/company/{base}/consolidated/) "
                    "(Shareholding pattern section) or NSE's shareholding filings.")
    e1, e2 = st.columns(2)
    pledge = e1.number_input("Promoter pledge (% pledged)", min_value=0.0, max_value=100.0, value=None,
                             step=0.1, key=f"pledge_{symbol}", placeholder="e.g. 0")
    inst_change = e2.number_input("FII+DII change, last 4 quarters (% pts)", min_value=-100.0, max_value=100.0,
                                  value=None, step=0.1, key=f"inst_{symbol}", placeholder="e.g. +1.5",
                                  help="Latest FII % + DII % minus the same total four quarters ago. "
                                       "Example: 24.0 now vs 21.5 a year ago = +2.5")
    peers_text = st.text_input("Peer symbols, comma-separated (for P/E comparison)", key=f"peers_{symbol}",
                               placeholder="e.g. INFY, WIPRO, HCLTECH")

peers = []
peer_syms = tuple(dict.fromkeys(s.strip().upper() for s in peers_text.split(",") if s.strip()))[:6]
if peer_syms:
    with extra_box:
        try:
            with st.spinner("Fetching peer P/E…"):
                peers = cached_peers(peer_syms, suffix)
        except Exception as e:  # noqa: BLE001
            show_error(e, ", ".join(peer_syms))
        if peers:
            st.dataframe(pd.DataFrame([{"Peer": p["name"], "Symbol": p["symbol"],
                                        "P/E": "-" if p["pe"] is None else f"{p['pe']:.1f}"} for p in peers]),
                         hide_index=True)

r = sc.analyse(raw, {"pledge": pledge, "inst_change": inst_change, "peers": peers})
p = r["profile"]

# ---- Header -----------------------------------------------------------------
with header_box:
    st.markdown(
        '<div class="fs-card">'
        f'<div class="fs-name">{esc(p["name"])}</div>'
        f'<div class="fs-muted">{esc(p["symbol"])} · {esc(p["exchange"])} · {esc(p["sector"])} › '
        f'{esc(p["industry"])}</div>'
        "</div>",
        unsafe_allow_html=True,
    )
    m1, m2, m3 = st.columns(3)
    range_text = None
    if p["low_52w"] and p["high_52w"]:
        range_text = (f"52W range {sc.price_text(p['low_52w'], p['currency'])} – "
                      f"{sc.price_text(p['high_52w'], p['currency'])}")
    m1.metric("Price", p["price_text"],
              delta=None if p["from_high_pct"] is None else f"{p['from_high_pct']:.1f}% from 52W high",
              delta_color="off", help=range_text)
    m2.metric("Market cap", p["market_cap_text"])
    m3.markdown(
        '<div class="fs-label">Category</div>'
        f'<span class="fs-badge" style="background:{p["cap"]["color"]}">{esc(p["cap"]["category"])}</span>'
        f'<div class="fs-muted" style="margin-top:6px">{esc(p["cap"]["detail"])}</div>',
        unsafe_allow_html=True,
    )
    if p["is_financial"]:
        st.caption("🏦 Bank / NBFC / insurer: ROA replaces ROCE, and debt-to-equity, interest coverage and "
                   "operating cash flow are skipped because they don't suit lenders.")

# ---- Score ------------------------------------------------------------------
with score_box:
    st.subheader("Fundamental score")
    left, right = st.columns([1, 1.4])
    with left:
        st.markdown(score_ring(r["overall"], r["rating_color"], r["rating"]), unsafe_allow_html=True)
    with right:
        st.markdown(group_bars(r["groups"]), unsafe_allow_html=True)
    msg = f"**Passed {r['passed']} of {r['scored_count']}** checks with data"
    if r["needs_input"]:
        msg += f" · add {' and '.join(r['needs_input'])} in the box below the checklist to complete the score"
    st.caption(msg)

# ---- Checklist ----------------------------------------------------------------
with check_box:
    st.subheader("Your checklist")
    checks = r["checks"]
    df = pd.DataFrame({
        "Criterion": [c["name"] for c in checks],
        "Rule": [c["rule"] for c in checks],
        "Value": [c["value"] for c in checks],
        "Score": [c["score"] for c in checks],
        "Result": [RESULT_ICON.get(c["status"], c["status"]) for c in checks],
        "Note": [c["detail"] for c in checks],
    })
    st.dataframe(
        df, hide_index=True, height=(len(df) + 1) * 35 + 3,
        column_config={
            "Criterion": st.column_config.TextColumn(pinned=True),
            "Score": st.column_config.ProgressColumn("Score /10", min_value=0, max_value=10, format="%.1f"),
        },
    )

c_good, c_bad = st.columns(2)
with c_good:
    st.markdown("**✅ Strengths**")
    st.markdown(bullet_list(r["strengths"], "No checks passed."), unsafe_allow_html=True)
with c_bad:
    st.markdown("**⚠️ Red flags**")
    st.markdown(bullet_list(r["red_flags"], "No checks failed."), unsafe_allow_html=True)

# ---- Other fundamentals -----------------------------------------------------
if r["other"]:
    st.subheader("Other key numbers")
    st.caption("For reference - not part of the score.")
    st.dataframe(pd.DataFrame(r["other"]), hide_index=True)

pio = r["piotroski"]
pio_text = f"{pio['score']}/9" if pio["available"] == 9 else f"{pio['score']}/{pio['available']} checks"
with st.expander(f"Piotroski F-score: {pio_text} ({pio['verdict']})"):
    st.caption("A second opinion: nine yes/no checks on the last two annual reports. 7–9 is strong, "
               "0–3 is weak. It was designed for non-financial companies.")
    for t in pio["tests"]:
        icon = "✅" if t["passed"] is True else ("❌" if t["passed"] is False else "➖")
        st.markdown(f"{icon} {t['name']}" + ("" if t["passed"] is not None else " *(no data)*"))

# ---- Financial trend ----------------------------------------------------------
fin = r["financials"]
if fin is not None:
    st.subheader("Financial trend")
    st.caption(f"Annual figures in {r['financials_unit']}")
    chart_cols = [c for c in ("Revenue", "Net Profit") if c in fin and fin[c].notna().any()]
    if chart_cols:
        st.bar_chart(fin[chart_cols], stack=False, sort=False)
    is_inr = r["financials_unit"].startswith("₹")
    show = pd.DataFrame(index=fin.index)
    for col in ("Revenue", "Net Profit"):
        show[col] = [("-" if pd.isna(x) else (sc.indian_number(x) if is_inr else f"{x:,.0f}")) for x in fin[col]]
    show["Op. margin"] = ["-" if pd.isna(x) else f"{x:.1f}%" for x in fin["Operating Margin %"]]
    show["EPS"] = ["-" if pd.isna(x) else f"{x:.2f}" for x in fin["EPS"]]
    st.dataframe(show)

hist = r["history"]
if hist is not None and len(hist) > 5:
    st.subheader("Price – last 1 year")
    st.line_chart(hist.rename("Close"))

if p["summary"]:
    with st.expander("About the company"):
        st.write(p["summary"])

with st.expander("How the score works"):
    T = sc.THRESHOLDS
    st.markdown(
        "Each of your 14 rules gets a score out of 10. **Meeting your threshold = 8/10**, going well "
        "beyond it earns up to 10, and falling short gets partial credit (🟡 *Close* means within about "
        "20% of the line). The overall score is the average of every check that has data, times 10. "
        "Checks marked *No data* or *N/A* are left out rather than counted as zero.\n\n"
        "**Rating:** 80+ Excellent · 65–79 Good · 50–64 Average · 35–49 Weak · below 35 Poor.\n\n"
        f"**Margin trend:** latest year vs the average of the earlier years; a fall of less than "
        f"{T['margin_drop_pts']:g} points counts as stable.  \n"
        "**EPS acceleration:** latest YoY EPS growth vs the previous period's YoY growth (quarterly when "
        "Yahoo has 6+ quarters, otherwise annual).  \n"
        f"**Valuation:** PEG = P/E ÷ 3Y profit CAGR must be ≤ {T['peg']:g}; if you add peers, P/E must also be "
        f"≤ {T['peer_pe_premium']:g}× their median.  \n"
        "**Pledge and FII/DII trend** aren't in Yahoo's data, so you enter them.\n\n"
        f"**Market cap category** follows SEBI's ranking rule (top 100 Large, 101–250 Mid, rest Small) "
        f"using the {sc.AMFI_LIST_NAME} cut-offs: Large ≥ ₹{sc.indian_number(sc.LARGE_CAP_CUTOFF_CR)} Cr, "
        f"Mid ≥ ₹{sc.indian_number(sc.MID_CAP_CUTOFF_CR)} Cr. Micro cap (below "
        f"₹{sc.indian_number(sc.MICRO_CAP_CUTOFF_CR)} Cr) is a market convention, not a SEBI category. "
        "AMFI uses a 6-month average; this app uses today's market cap."
    )

st.divider()
st.caption(
    f"Data: Yahoo Finance via yfinance · Latest annual results: {r['latest_fy'] or '-'} · "
    f"Fetched {ist_time(r['fetched'])}. Figures can be delayed or incomplete - check the company's "
    "filings before acting. For education and research only; not investment advice."
)
