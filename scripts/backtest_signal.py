#!/usr/bin/env python3
"""Backtest the dashboard buy-signal rule on FRED history and BTC daily closes.

Signal logic is imported from scripts/macro_signal.py. A month is used only
after its documented FRED publication date. BTC bottoms are the lowest daily
close in history.json (blockchain.com) inside each documented window.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fetch_macro import load_series
from macro_signal import (
    evaluate,
    m2_available_on,
    month_known_on,
    monthly_points,
    resample_month_end,
    walcl_available_on,
)

START = dt.date(2015, 1, 1)
OUT = "backtest.json"


def load_btc(path="history.json"):
    rows = json.load(open(path))
    out = []
    for ts, px in rows:
        day = dt.datetime.fromtimestamp(ts / 1000, dt.timezone.utc).date()
        if px and px > 0:
            out.append((day, float(px)))
    return out


def lowest_close(btc, start, end):
    window = [(d, p) for d, p in btc if start <= d <= end]
    if not window:
        return None
    day, px = min(window, key=lambda r: r[1])
    return {"date": day.isoformat(), "close": px, "source": "history.json blockchain.com daily USD closes"}


def weeks_between(later, earlier):
    return round((later - earlier).days / 7, 1)


def timing(signal_day, bottom_day):
    if signal_day is None or bottom_day is None:
        return None
    delta = (signal_day - bottom_day).days
    if abs(delta) <= 7:
        when = "during"
    elif delta < 0:
        when = "before"
    else:
        when = "after"
    return {"leadLagWeeks": weeks_between(signal_day, bottom_day), "relativeToBottom": when}


def panel_for(kind, fed, walcl, m2):
    if kind == "WALCL":
        liq = walcl
        def avail(month, obs):
            return walcl_available_on(obs)
    else:
        liq = m2
        def avail(month, obs):
            return m2_available_on(month)
    return liq, avail


def walk(kind, fed, liq, avail, start=START):
    """Advance month by month on the date both inputs for that month were public."""
    events = []
    months = sorted({m for m, _, _ in fed} & {m for m, _, _ in liq})
    liq_obs = {m: obs for m, _, obs in liq}
    prev_state = "neutral"
    for month in months:
        if month < start:
            # Still need history, but do not record pre-2015 states.
            pass
        known = month_known_on(month, liq_obs[month], kind)
        fed_known = [p for p in fed if month_known_on(p[0], liq_obs.get(p[0], p[2]), kind) <= known and p[0] <= month]
        liq_known = [p for p in liq if month_known_on(p[0], p[2], kind) <= known and p[0] <= month]
        # Restrict to months whose own inputs are public by this known date.
        fed_known = [p for p in fed if p[0] <= month and month_known_on(p[0], liq_obs[p[0]], kind) <= known]
        liq_known = [p for p in liq if p[0] <= month and month_known_on(p[0], p[2], kind) <= known]
        state = evaluate(fed_known, liq_known)
        if month < start:
            prev_state = state["state"]
            continue
        events.append({
            "month": month.isoformat()[:7],
            "knownOn": known.isoformat(),
            "state": state["state"],
            "prevState": prev_state,
            "rate": state.get("rate"),
            "pivotMonth": state.get("pivotMonth"),
            "expansionMonths": state.get("expansionMonths"),
            "reason": state.get("reason"),
        })
        prev_state = state["state"]
    return events


def episodes(events):
    """Watch or buy-signal runs that later return to a lower state."""
    out = []
    cur = None
    rank = {"neutral": 0, "watch": 1, "buy-signal": 2}
    for ev in events:
        active = ev["state"] != "neutral"
        if active and cur is None:
            cur = {
                "startMonth": ev["month"],
                "startKnownOn": ev["knownOn"],
                "maxState": ev["state"],
                "endMonth": None,
                "endKnownOn": None,
            }
        elif active and cur is not None:
            if rank[ev["state"]] > rank[cur["maxState"]]:
                cur["maxState"] = ev["state"]
        elif not active and cur is not None:
            cur["endMonth"] = ev["month"]
            cur["endKnownOn"] = ev["knownOn"]
            cur["reversed"] = True
            out.append(cur)
            cur = None
    if cur is not None:
        cur["reversed"] = False
        out.append(cur)
    return out


def first_state(events, state, start, end):
    for ev in events:
        day = dt.date.fromisoformat(ev["knownOn"])
        if start <= day <= end and ev["state"] == state and ev["prevState"] != state:
            return ev
        # Also accept the first month already in that state inside the window
        # if the transition happened on the window start boundary.
    for ev in events:
        day = dt.date.fromisoformat(ev["knownOn"])
        if start <= day <= end and ev["state"] == state:
            return ev
    return None


def window_whipsaws(eps, start, end):
    hits = []
    for ep in eps:
        start_day = dt.date.fromisoformat(ep["startKnownOn"])
        end_day = dt.date.fromisoformat(ep["endKnownOn"]) if ep.get("endKnownOn") else None
        if end_day and start <= start_day <= end and ep.get("reversed"):
            hits.append(ep)
        elif start <= start_day <= end and ep.get("reversed"):
            hits.append(ep)
    return hits


def summarize_window(name, events, eps, btc, cut_start, window_end, bottom_start, bottom_end, bottom_note):
    bottom = lowest_close(btc, bottom_start, bottom_end)
    # Signal search runs from the first cut through the window end, and also
    # notes any buy-signal whose known date falls in that span.
    buy = first_state(events, "buy-signal", cut_start, window_end)
    watch = first_state(events, "watch", cut_start, window_end)
    signal_day = dt.date.fromisoformat(buy["knownOn"]) if buy else None
    bottom_day = dt.date.fromisoformat(bottom["date"]) if bottom else None
    rel = timing(signal_day, bottom_day)
    whips = window_whipsaws(eps, cut_start, window_end)
    return {
        "window": name,
        "cutStart": cut_start.isoformat(),
        "windowEnd": window_end.isoformat(),
        "bottomDefinition": bottom_note,
        "bottom": bottom,
        "firstWatch": watch,
        "firstBuySignal": buy,
        "signalDate": buy["knownOn"] if buy else None,
        "signalMonth": buy["month"] if buy else None,
        "leadLagWeeks": None if not rel else rel["leadLagWeeks"],
        "relativeToBottom": None if not rel else rel["relativeToBottom"],
        "fired": bool(buy),
        "whipsawCount": len(whips),
        "whipsaws": whips,
    }


def main():
    csv_dir = None
    if len(sys.argv) == 3 and sys.argv[1] == "--csv-dir":
        csv_dir = sys.argv[2]
    raw, source = load_series(csv_dir)
    fed = monthly_points(raw["FEDFUNDS"])
    walcl = resample_month_end(raw["WALCL"])
    m2 = monthly_points(raw["M2SL"])
    btc = load_btc()

    results = {}
    for kind in ("WALCL", "M2SL"):
        liq, avail = panel_for(kind, fed, walcl, m2)
        events = walk(kind, fed, liq, avail)
        eps = episodes(events)
        reversed_eps = [e for e in eps if e.get("reversed")]
        w2020 = summarize_window(
            "2020 cycle",
            events,
            eps,
            btc,
            dt.date(2020, 3, 1),
            dt.date(2020, 12, 31),
            dt.date(2020, 1, 1),
            dt.date(2020, 12, 31),
            "Lowest blockchain.com daily close in calendar 2020. In history.json that close is 2020-03-13.",
        )
        w2024 = summarize_window(
            "2024 cycle",
            events,
            eps,
            btc,
            dt.date(2024, 9, 18),
            dt.date(2025, 12, 31),
            dt.date(2024, 9, 18),
            dt.date(2025, 12, 31),
            "Lowest blockchain.com daily close from the 2024-09-18 first cut through 2025-12-31. The lower 2024-09-07 close is outside this post-cut window.",
        )
        results[kind] = {
            "liquidity": kind,
            "events": events,
            "episodes": eps,
            "whipsawCount2015Present": len(reversed_eps),
            "windows": [w2020, w2024],
        }

    doc = {
        "generatedUtc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "btcSource": "history.json, blockchain.com daily USD closes",
        "lagHandling": (
            "Current FRED vintage, withheld until the documented publication date. "
            "FEDFUNDS month M is usable on the first US business day of month M+1. "
            "WALCL month-end is usable on the Thursday after that Wednesday print. "
            "M2SL month M is usable on the 16th of month M+1 before the February 2021 observation, "
            "and on the fourth Tuesday of month M+1 afterward. "
            "The signal date is the first date both inputs for that month were public. "
            "ALFRED first-print vintages are not reconstructed, so later revisions can differ from what was first published."
        ),
        "rule": "scripts/macro_signal.py evaluate(); dashboard badge uses the same function via macro.json",
        "results": results,
    }
    with open(OUT, "w") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")

    print(f"source: {source}")
    print(f"wrote {OUT}")
    for kind, block in results.items():
        print(f"\n== {kind} ==")
        print(f"whipsaws 2015-present: {block['whipsawCount2015Present']}")
        for w in block["windows"]:
            print(
                f"{w['window']}: signal={w['signalDate']} bottom={w['bottom']['date'] if w['bottom'] else None} "
                f"leadLagWeeks={w['leadLagWeeks']} when={w['relativeToBottom']} whipsaws={w['whipsawCount']} fired={w['fired']}"
            )
        print("reversed episodes:")
        for ep in block["episodes"]:
            if ep.get("reversed"):
                print(f"  {ep['startKnownOn']} {ep['maxState']} -> {ep['endKnownOn']} (months {ep['startMonth']} to {ep['endMonth']})")


if __name__ == "__main__":
    main()
