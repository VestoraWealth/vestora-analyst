"""Print NSE's raw promoter-pledge records for a few stocks (support tool).

Usage: python -m vestora.debug_pledge TECHM HDFCBANK ADANIENT
"""
import json
import sys
from urllib.parse import quote

from .fundamentals import nse_session
from .universe import BROWSER_HEADERS


def main(symbols):
    s = nse_session()
    for sym in symbols:
        url = f"https://www.nseindia.com/api/corporate-pledgedata?index=equities&symbol={quote(sym)}"
        r = s.get(url, headers=dict(BROWSER_HEADERS, Accept="application/json",
                                    Referer="https://www.nseindia.com/companies-listing/corporate-filings-pledged-data"),
                  timeout=20)
        print(f"===== {sym}: HTTP {r.status_code}")
        try:
            data = r.json()
        except Exception:
            print(r.text[:500])
            continue
        if isinstance(data, dict):
            print("top-level keys:", list(data.keys()))
            recs = data.get("data")
            for k, v in data.items():
                if k != "data":
                    print(f"  {k}: {json.dumps(v)[:300]}")
        else:
            recs = data
        if isinstance(recs, list):
            print("records:", len(recs))
            for rec in recs[:2]:
                print(json.dumps(rec, indent=1)[:2500])


if __name__ == "__main__":
    main(sys.argv[1:] or ["TECHM", "HDFCBANK", "ADANIENT"])
