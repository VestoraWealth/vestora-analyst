"""VESTORA ANALYST — Nifty 500 market-breadth analyser (index set in config.yaml).

Usage
  python run.py                 normal run (downloads data, sends WhatsApp alerts)
  python run.py --dry-run       everything except sending WhatsApp (prints messages)
  python run.py --test-alerts   send one test message (WhatsApp + email) and stop
  python run.py --demo          simulated data, no internet needed, nothing sent
  python run.py --force         treat today as a new session even if already processed
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from vestora import dashboard, notify
from vestora.market import analyse, build_watchlist, trim_incomplete
from vestora.universe import fallback_constituents, load_constituents

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state" / "state.json"
DOCS = ROOT / "docs"
IST = timezone(timedelta(hours=5, minutes=30))
FUND_VERSION = 2  # bump to force every stock's fundamentals to be checked again

log = logging.getLogger("vestora")


def load_config(path: Path = ROOT / "config.yaml") -> dict:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_state(path: Path = STATE_FILE) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict, path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")


def dashboard_url() -> str:
    url = os.environ.get("DASHBOARD_URL", "").strip()
    if url:
        return url
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/"
    return ""


def run_once(close, nifty, constituents, state, cfg, fund_fn, *, today: date,
             dry_run: bool, force: bool = False, url: str = "", sources: dict | None = None,
             industry_of: dict | None = None):
    """One analyser pass. Returns (new_state, dashboard_data, messages)."""
    universe = (cfg.get("universe") or {}).get("index", "nifty50")
    if state and state.get("universe", "nifty50") != universe:
        log.warning("Index changed (%s -> %s): starting the watchlist and alerts fresh.",
                    state.get("universe", "nifty50"), universe)
        state = {"fundamentals": state.get("fundamentals") or {}, "alerts_log": state.get("alerts_log") or []}
    res = analyse(close, nifty, constituents, cfg, industry_of=industry_of)
    prev_asof = state.get("asof")
    if prev_asof and res["asof"] < prev_asof and not force:
        # data source is behind what we already processed: refresh the dashboard, keep memory as it is
        log.warning("Latest complete data (%s) is older than the last processed session (%s).", res["asof"], prev_asof)
        res["watchlist"], res["by_sector"] = build_watchlist(res["stocks"], res["sectors"], state.get("watchlist"),
                                                             cfg["leaders"])
        data = dict(res)
        cache = state.get("fundamentals") or {}
        data["fundamentals"] = {s: cache[s] for s in res["watchlist"] if s in cache}
        data["first_seen"] = state.get("first_seen") or {}
        data["alerts"] = (state.get("alerts_log") or [])[-40:][::-1]
        data["generated_at"] = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
        data["sources"] = sources or {}
        data["dashboard_url"] = url
        data["settings"] = {"breadth": cfg["breadth"], "sectors": cfg["sectors"], "leaders": cfg["leaders"],
                            "fundamentals": {k: v for k, v in cfg["fundamentals"].items() if k != "pledge_overrides"}}
        return state, data, []
    new_session = force or res["asof"] != prev_asof
    # re-apply watchlist with the previous list so holdings don't flip-flop
    prev_list = state.get("watchlist") if res["asof"] != state.get("asof") else state.get("prev_watchlist")
    res["watchlist"], res["by_sector"] = build_watchlist(res["stocks"], res["sectors"], prev_list, cfg["leaders"])

    # ---- fundamentals for every watchlist stock (cached) ----
    fc = cfg["fundamentals"]
    cache = dict(state.get("fundamentals") or {})
    sector_of = {s["symbol"]: s["sector"] for s in res["stocks"]}
    for sym in res["watchlist"]:
        hit = cache.get(sym)
        fresh = False
        if hit and hit.get("checked") and hit.get("v") == FUND_VERSION:
            try:
                age = (today - date.fromisoformat(hit["checked"])).days
                fresh = age < int(fc.get("cache_days", 7))
            except ValueError:
                pass
        if fresh:
            continue
        log.info("Fundamentals: checking %s", sym)
        try:
            f = fund_fn(sym, sector_of[sym])
            f["checked"] = today.isoformat()
            f["v"] = FUND_VERSION
            cache[sym] = f
        except Exception as exc:
            log.warning("Fundamentals failed for %s: %s", sym, exc)
    # keep cache small: watchlist + anything checked in the last 30 days
    keep = {}
    for k, v in cache.items():
        try:
            recent = (today - date.fromisoformat(v.get("checked", "2000-01-01"))).days <= 30
        except ValueError:
            recent = False
        if k in res["watchlist"] or recent:
            keep[k] = v
    cache = keep

    # ---- alerts ----
    messages, delivery = [], []
    if new_session:
        events = notify.detect_events(state, res, constituents, cfg)
        messages = notify.compose(events, res, cache, cfg, url, new_session=True)
        m0 = res["market"]
        subject = f"VESTORA ANALYST · {datetime.strptime(res['asof'], '%Y-%m-%d').strftime('%d %b')} · {m0['regime_label']}"
        if any(m["type"] == "new_stock" for m in messages):
            subject += " · new stock"
        delivery = notify.deliver([m["text"] for m in messages], cfg, dry_run=dry_run, subject=subject)
    else:
        log.info("No new trading session since %s — no alerts sent.", state.get("asof"))

    alerts_log = list(state.get("alerts_log") or [])
    for i, msg in enumerate(messages):
        sent = delivery[i]["ok"] if i < len(delivery) else False
        alerts_log.append({"date": res["asof"], "type": msg["type"], "title": msg["title"],
                           "text": msg["text"], "sent": sent})
    alerts_log = alerts_log[-80:]

    new_state = {
        "universe": universe,
        "asof": res["asof"],
        "regime": res["market"]["regime"],
        "watchlist": res["watchlist"],
        "prev_watchlist": prev_list if res["asof"] == state.get("asof") else state.get("watchlist"),
        "constituents": [c["symbol"] for c in constituents],
        "fundamentals": cache,
        "alerts_log": alerts_log,
        "first_seen": {**(state.get("first_seen") or {}),
                       **{s: (state.get("first_seen") or {}).get(s, res["asof"]) for s in res["watchlist"]}},
    }
    # forget first_seen for stocks no longer listed
    new_state["first_seen"] = {k: v for k, v in new_state["first_seen"].items() if k in res["watchlist"]}

    data = dict(res)
    data["fundamentals"] = {s: cache[s] for s in res["watchlist"] if s in cache}
    data["first_seen"] = new_state["first_seen"]
    data["alerts"] = alerts_log[-40:][::-1]
    data["generated_at"] = datetime.now(IST).strftime("%d %b %Y, %I:%M %p IST")
    data["sources"] = sources or {}
    data["dashboard_url"] = url
    data["settings"] = {
        "breadth": cfg["breadth"], "sectors": cfg["sectors"], "leaders": cfg["leaders"],
        "fundamentals": {k: v for k, v in cfg["fundamentals"].items() if k != "pledge_overrides"},
    }
    return new_state, data, messages


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="VESTORA ANALYST")
    ap.add_argument("--demo", action="store_true", help="use simulated data (no internet)")
    ap.add_argument("--dry-run", action="store_true", help="don't send WhatsApp messages")
    ap.add_argument("--force", action="store_true", help="process even if no new session")
    ap.add_argument("--test-alerts", "--test-whatsapp", dest="test_alerts", action="store_true",
                    help="send a test message by WhatsApp and email, then exit")
    ap.add_argument("--replay", type=int, default=0, help="(demo) replay the last N sessions to build alert history")
    ap.add_argument("--out", default=str(DOCS), help="output folder for the dashboard")
    ap.add_argument("--state", default=str(STATE_FILE), help="state file")
    ap.add_argument("--fragment", default="", help=argparse.SUPPRESS)
    ap.add_argument("--noon", action="store_true",
                    help="midday report: live prices, emailed, memory and alerts untouched")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    cfg = load_config()
    state_path = Path(args.state)
    state = load_state(state_path)
    today = datetime.now(IST).date()
    url = dashboard_url()

    if args.test_alerts:
        res = notify.deliver([f"*VESTORA ANALYST* ✅ Test message — your alerts are working.\n{url}".strip()],
                             cfg, subject="VESTORA ANALYST · test message")
        return 0 if res and res[0]["ok"] else 1

    now = datetime.now(IST)
    noon_flag = ROOT / "state" / "noon_report.json"
    if args.noon and not args.force:
        nc = cfg.get("noon_report") or {}
        days = nc.get("days", [0, 1, 2, 3])  # Monday=0 ... Thursday=3
        start, end = nc.get("window", ["11:30", "14:00"])
        hhmm = now.strftime("%H:%M")
        try:
            already = json.loads(noon_flag.read_text()).get("sent") == today.isoformat()
        except Exception:
            already = False
        if now.weekday() not in days or not (start <= hhmm <= end) or already:
            log.info("Noon report skipped (day %s, time %s, already sent today: %s)", now.strftime("%a"), hhmm, already)
            return 0

    if args.demo:
        from vestora.demo import synthetic_fundamentals, synthetic_prices
        constituents = fallback_constituents()
        cfg["universe"] = {"index": "nifty50", "name": "Nifty 50", "benchmark_name": "Nifty 50"}
        close, nifty = synthetic_prices(constituents, end=today.isoformat())
        fund_fn = lambda s, sec: synthetic_fundamentals(s, sec, cfg)  # noqa: E731
        sources = {"prices": "SIMULATED DATA (demo mode)", "constituents": "built-in list", "demo": True}
        from vestora import industries as ind
        industry_of = ind.build_map(constituents, {})
        dry = True
    else:
        import requests
        from vestora.fundamentals import fetch_fundamentals, nse_session
        from vestora.market import fetch_prices
        sess = requests.Session()
        uc = cfg.setdefault("universe", {})
        index = uc.get("index", "nifty50")
        constituents, csrc = load_constituents(sess, index, ROOT / "state" / f"constituents_{index}.csv")
        if len(constituents) <= 60 and index != "nifty50":
            uc.update(index="nifty50", name="Nifty 50")  # the bigger list couldn't be loaded today
        close, nifty, bench_used = fetch_prices([c["symbol"] for c in constituents],
                                                benchmark=uc.get("benchmark", "^NSEI"))
        if bench_used != uc.get("benchmark", "^NSEI"):
            uc["benchmark_name"] = "Nifty 50"
        close, nifty, notes = trim_incomplete(close, nifty, None if args.noon else datetime.now(IST))
        for n in notes:
            log.warning("Price data: %s", n)
        from vestora import industries as ind
        ind_path = ROOT / "state" / "industries.json"
        try:
            ind_cache = json.loads(ind_path.read_text(encoding="utf-8"))
        except Exception:
            ind_cache = {}
        icfg = cfg.get("industries") or {}
        if icfg.get("enabled", True):
            try:
                ind_cache = ind.refresh_cache([c["symbol"] for c in constituents], ind_cache, today,
                                              max_new=int(icfg.get("max_lookups_per_run", 600)))
                ind_path.write_text(json.dumps(ind_cache, indent=0, sort_keys=True), encoding="utf-8")
            except Exception as exc:
                log.warning("Industry lookup skipped: %s", exc)
            industry_of = ind.build_map(constituents, ind_cache, icfg.get("overrides") or {})
        else:
            industry_of = None
        nse = nse_session()
        fund_fn = lambda s, sec: fetch_fundamentals(s, sec, cfg, nse)  # noqa: E731
        sources = {"prices": "Yahoo Finance (daily, adjusted)", "constituents": csrc, "benchmark": bench_used,
                   "fundamentals": "Yahoo Finance annual reports; promoter pledge from NSE", "demo": False}
        dry = args.dry_run

    if args.noon:
        res = analyse(close, nifty, constituents, cfg, industry_of=industry_of)
        if res["asof"] != today.isoformat() and not (args.force or args.demo):
            log.info("Noon report skipped: no prices for today (%s), market closed?", res["asof"])
            return 0
        when = now.strftime("%a %d %b %Y, %I:%M %p IST")
        data = dict(res)
        data["generated_at"] = now.strftime("%d %b %Y, %I:%M %p IST")
        data["snapshot"] = now.strftime("%I:%M %p IST").lstrip("0")
        data["sources"] = sources
        data["dashboard_url"] = url
        data["settings"] = {"breadth": cfg["breadth"], "sectors": cfg["sectors"], "leaders": cfg["leaders"]}
        dashboard.render(data, Path(args.out))
        subject, text = notify.noon_report_text(res, url, when)
        nc = cfg.get("noon_report") or {}
        sent = False
        if args.dry_run or args.demo:
            log.info("[dry run] noon report:\n%s", text)
        else:
            if nc.get("email", True):
                ok, detail = notify.send_email(subject, [text])
                log.info("Noon report email: %s (%s)", "sent" if ok else "FAILED", detail)
                sent |= ok
            if nc.get("whatsapp", False) and os.environ.get("WHATSAPP_PHONE"):
                cfg_wa = dict(cfg, alerts=dict(cfg["alerts"], email=False))
                sent |= bool(notify.deliver([text], cfg_wa)[0]["ok"])
        if sent:
            noon_flag.write_text(json.dumps({"sent": today.isoformat(), "at": data["generated_at"]}))
        m = res["market"]
        log.info("Noon report done. %s | above 50 DMA %s/%s (%.0f%%) | mode %s | sent %s",
                 when, m["above50"], m["valid50"], m["b50"], m["regime_label"], sent)
        return 0

    if args.replay and args.demo:
        state = {}
        for back in range(args.replay, 0, -1):
            state, _, _ = run_once(close.iloc[:-back], nifty.iloc[:-back], constituents, state, cfg, fund_fn,
                                   today=today, dry_run=True, url=url, sources=sources, industry_of=industry_of)

    new_state, data, messages = run_once(close, nifty, constituents, state, cfg, fund_fn, today=today,
                                         dry_run=dry, force=args.force, url=url, sources=sources,
                                         industry_of=industry_of)
    out = dashboard.render(data, Path(args.out), Path(args.fragment) if args.fragment else None)
    save_state(new_state, state_path)
    m = data["market"]
    log.info("Done. %s | above 50 DMA %s/%s (%.0f%%) | mode %s | watchlist %s | %d message(s) | dashboard %s",
             data["asof"], m["above50"], m["valid50"], m["b50"], m["regime_label"],
             ",".join(data["watchlist"]) or "-", len(messages), out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
