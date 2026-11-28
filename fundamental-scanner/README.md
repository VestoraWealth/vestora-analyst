# Fundamental Scanner

Type a stock name and the app:

- finds the stock on NSE/BSE (US stocks work too)
- tells you whether it's **Large, Mid, Small or Micro cap** (SEBI/AMFI cut-offs)
- checks it against **your 14-point checklist** and gives a **score out of 100**
- lists strengths and red flags, other key ratios, a Piotroski F-score, a 4-year revenue/profit trend and a 1-year price chart

Data comes free from Yahoo Finance through the `yfinance` library. You don't need an API key.

## Files

| File | What it does |
|---|---|
| `app.py` | The screen you see: the search box, score, checklist and charts |
| `scanner.py` | The engine: fetches the data, runs your checklist, sets the cap category |
| `requirements.txt` | The Python packages to install |

## Put it online for free (about 10 minutes, no coding)

**1. Upload the files to GitHub**
1. Sign in to github.com (your VestoraWealth account).
2. Tap **+** → **New repository**. Name it `fundamental-scanner`, choose **Public**, then tap **Create repository**.
3. On the new repo page, tap **uploading an existing file**. Add `app.py`, `scanner.py` and `requirements.txt`, then tap **Commit changes**.

**2. Deploy on Streamlit Community Cloud**
1. Go to **share.streamlit.io** and tap **Continue with GitHub**.
2. Tap **Create app** → **Deploy a public app from GitHub**.
3. Repository: `VestoraWealth/fundamental-scanner` · Branch: `main` · Main file path: `app.py`.
4. Optional: choose an app URL such as `vestora-scanner` (it becomes `vestora-scanner.streamlit.app`).
5. Tap **Deploy**. The first build takes a few minutes.

On your phone, open the link, then use **Share → Add to Home Screen** to get an app icon.

> If nobody opens the app for 12 hours, Streamlit puts it to sleep. When you open it again, tap **"Yes, get this app back up"** and it'll be ready in under a minute.

## Change your rules

Open `scanner.py` on GitHub, tap the pencil icon and edit the `THRESHOLDS` block at the top. For example, set `"roce": 18` to `20`. Tap **Commit changes** and the app updates itself.

```python
THRESHOLDS = {
    "q_sales_yoy": 15,        # quarterly sales growth YoY above 15%
    "q_profit_yoy": 20,       # quarterly net profit growth YoY above 20%
    "sales_cagr": 15,         # annual sales growth (3Y CAGR) above 15%
    "profit_cagr": 15,        # annual profit growth (3Y CAGR) above 15%
    "roe": 15,                # ROE above 15%
    "roce": 18,               # ROCE above 18%
    "de": 0.5,                # debt-to-equity below 0.5
    "interest_cover": 4,      # interest coverage above 4x
    ...
}
```

**Twice a year:** AMFI publishes new market-cap cut-offs in January and July. When it does, update `LARGE_CAP_CUTOFF_CR` and `MID_CAP_CUTOFF_CR` in `scanner.py`. The values in the file now come from the July 2026 list: ₹1,06,000 Cr and ₹33,664 Cr.

## How the score works

- Each of the 14 rules is scored out of 10. **Meeting your threshold earns 8/10.** Going well beyond it earns up to 10, and falling short gets partial credit. 🟡 *Close* means the stock is within about 20% of your line.
- The overall score is the average of all the checks that have data, times 10. Ratings: 80+ Excellent · 65–79 Good · 50–64 Average · 35–49 Weak · below 35 Poor.
- **Banks, NBFCs and insurers:** ROA (above 1%) replaces ROCE. Debt-to-equity, interest coverage and operating cash flow are marked N/A, because those ratios don't work for lenders.
- **Margin trend:** compares the latest year with the average of the earlier years. A fall of under 1.5 points counts as stable.
- **EPS acceleration:** compares the latest YoY EPS growth with the previous period's YoY growth. It uses quarterly figures when Yahoo has 6 or more quarters, otherwise annual ones.
- **Valuation:** PEG (P/E ÷ 3Y profit CAGR) must be 1.5 or lower. If you add peer symbols, the P/E must also be no more than 1.2× the peers' median P/E.

## What Yahoo Finance doesn't have

- **Promoter pledge** and the **FII/DII quarterly trend** aren't in Yahoo's data. Type them into the "Add what Yahoo doesn't have" box; the app links to the stock's Screener page, where you can find both numbers. Until you add them, those two checks are left out of the score instead of counting as zero.
- "Promoter holding" uses Yahoo's insider-holding figure, which is close to the promoter holding for most Indian companies.
- Yahoo's numbers can be delayed or occasionally missing. If Yahoo is busy, the app asks you to wait a minute and try again.

## Run it on a computer instead

```
pip install -r requirements.txt
streamlit run app.py
```

---
For education and research only; not investment advice.
