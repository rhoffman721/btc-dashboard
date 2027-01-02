#!/usr/bin/env python3
"""Fetch FRED macro series and write macro.json.

Uses the FRED API when FRED_API_KEY is set. Otherwise downloads the keyless
CSV graph endpoint. Weekly WALCL, WTREGEN, and daily RRPONTSYD are resampled
to the last observation in each calendar month.

The buy-signal badge is computed here with scripts/macro_signal.py so the
page only displays the published state.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from macro_signal import (
    evaluate,
    monthly_points,
    resample_month_end,
)

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
OUT = "macro.json"
START = dt.date(2014, 1, 1)
SERIES = ("FEDFUNDS", "WALCL", "M2SL", "WTREGEN", "RRPONTSYD")


def get(url, timeout=60, attempts=4):
    last = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            wait = min(8, 2 ** i)
            print(f"GET failed ({i + 1}/{attempts}) {url}: {e}", file=sys.stderr)
            if i + 1 < attempts:
                time.sleep(wait)
    raise last


def parse_csv(text, series):
    rows = []
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header:
        raise RuntimeError(f"{series}: empty CSV")
    for rec in reader:
        if len(rec) < 2:
            continue
        day_s, val_s = rec[0].strip(), rec[1].strip()
        if not day_s or val_s in ("", "."):
            continue
        try:
            day = dt.date.fromisoformat(day_s)
            val = float(val_s)
        except ValueError:
            continue
        if day >= START:
            rows.append((day, val))
    if len(rows) < 12:
        raise RuntimeError(f"{series}: only {len(rows)} observations from {START}")
    return rows


def fetch_api(series, key):
    q = urllib.parse.urlencode({
        "series_id": series,
        "api_key": key,
        "file_type": "json",
        "observation_start": START.isoformat(),
    })
    payload = json.loads(get("https://api.stlouisfed.org/fred/series/observations?" + q))
    obs = payload.get("observations")
    if not isinstance(obs, list):
        raise RuntimeError(f"{series}: FRED API returned no observations")
    rows = []
    for item in obs:
        val = item.get("value")
        if val in (None, "", "."):
            continue
        day = dt.date.fromisoformat(item["date"])
        if day >= START:
            rows.append((day, float(val)))
    if len(rows) < 12:
        raise RuntimeError(f"{series}: API returned {len(rows)} observations")
    return rows


def fetch_csv(series):
    urls = [
        f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}",
        f"https://fred.stlouisfed.org/data/{series}.csv",
    ]
    errors = []
    for url in urls:
        try:
            return parse_csv(get(url), series)
        except Exception as e:
            errors.append(f"{url}: {e}")
    raise RuntimeError(f"{series} CSV download failed: " + "; ".join(errors))


def load_csv_dir(directory, series):
    path = os.path.join(directory, f"{series}.csv")
    with open(path) as f:
        return parse_csv(f.read(), series)


def load_series(csv_dir=None):
    key = (os.environ.get("FRED_API_KEY") or "").strip()
    source = None
    data = {}
    if csv_dir:
        for series in SERIES:
            data[series] = load_csv_dir(csv_dir, series)
        return data, f"local CSV directory {csv_dir}"
    if key:
        try:
            for series in SERIES:
                data[series] = fetch_api(series, key)
            return data, "FRED API (api.stlouisfed.org) with FRED_API_KEY"
        except Exception as e:
            print(f"FRED API failed, falling back to keyless CSV: {e}", file=sys.stderr)
    for series in SERIES:
        data[series] = fetch_csv(series)
    source = "FRED keyless CSV (fred.stlouisfed.org/graph/fredgraph.csv)"
    return data, source


def month_rows(points):
    return [[m.isoformat()[:7], round(v, 6)] for m, v, *_ in points]


def last_change(points):
    if len(points) < 2:
        return None
    return points[-1][1] - points[-2][1]


def build_doc(raw, source):
    fed = monthly_points(raw["FEDFUNDS"])
    walcl = resample_month_end(raw["WALCL"])
    m2 = monthly_points(raw["M2SL"])
    tga = resample_month_end(raw["WTREGEN"])
    rrp = resample_month_end(raw["RRPONTSYD"])

    # Net liquidity on months where WALCL, TGA, and RRP all have a month-end print.
    # RRPONTSYD is billions; WALCL and WTREGEN are millions.
    tga_m = {m: v for m, v, _ in tga}
    rrp_m = {m: v for m, v, _ in rrp}
    net = []
    for m, v, obs in walcl:
        if m in tga_m and m in rrp_m:
            net.append((m, v - tga_m[m] - rrp_m[m] * 1000.0, obs))

    # Badge uses months where FEDFUNDS and WALCL are both present.
    walcl_months = {m for m, _, _ in walcl}
    fed_for_signal = [p for p in fed if p[0] in walcl_months]
    walcl_for_signal = [p for p in walcl if p[0] in {m for m, _, _ in fed_for_signal}]
    signal = evaluate(fed_for_signal, walcl_for_signal)

    # Align displayed latest month to the signal as-of month.
    asof = signal.get("asOf")
    def upto(points):
        if not asof:
            return points
        return [p for p in points if p[0].isoformat()[:7] <= asof]

    fed_d = upto(fed)
    walcl_d = upto(walcl)
    m2_d = upto(m2)
    net_d = upto(net)

    def pack(points, series, name, unit, note):
        if not points:
            return None
        latest = points[-1]
        prev = points[-2] if len(points) > 1 else None
        changes = []
        for i in range(max(1, len(points) - 3), len(points)):
            prev_v = points[i - 1][1]
            changes.append({
                "month": points[i][0].isoformat()[:7],
                "change": round(points[i][1] - prev_v, 6),
                "changePct": round((points[i][1] / prev_v - 1) * 100, 4) if prev_v else None,
            })
        return {
            "series": series,
            "name": name,
            "unit": unit,
            "note": note,
            "month": latest[0].isoformat()[:7],
            "observationDate": latest[2].isoformat(),
            "latest": round(latest[1], 6),
            "previous": round(prev[1], 6) if prev else None,
            "change": round(latest[1] - prev[1], 6) if prev else None,
            "changes": changes,
            "rows": month_rows(points[-84:]),
        }

    doc = {
        "fetchedUtc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "asOf": asof,
        "proxyLabel": "US liquidity proxy based on the Fed balance sheet (WALCL). Not the Michael Howell / CrossBorder Global Liquidity Index.",
        "formula": {
            "signalLiquidity": "Monthly WALCL = last weekly WALCL observation in the calendar month, millions of USD.",
            "netLiquidity": "WALCL - WTREGEN - RRPONTSYD*1000, all resampled to month-end. WALCL and WTREGEN are millions of USD; RRPONTSYD is billions, so it is multiplied by 1000. Displayed only; the badge uses WALCL.",
            "m2": "M2SL, billions of USD, seasonally adjusted. Displayed only; the badge uses WALCL.",
        },
        "signalRule": {
            "pivot": "First month the effective fed funds rate declines after a confirmed cycle peak. A cycle peak is a local high that is later followed by a decline of at least 0.10 percentage point before a new high.",
            "conditionA": "Latest fed funds is falling versus the prior month, or sits at a 36-month cycle low, and the easing regime from the latest pivot is still open.",
            "conditionB": "WALCL monthly proxy rose for the two latest consecutive months after the pivot month.",
            "states": {
                "buy-signal": "condition A and condition B",
                "watch": "condition A, and fewer than two post-pivot expansion months",
                "neutral": "condition A is false",
            },
        },
        "fedFunds": pack(fed_d, "FEDFUNDS", "Effective federal funds rate", "percent", "FRED FEDFUNDS, monthly average."),
        "liquidity": pack(
            walcl_d,
            "WALCL",
            "Fed total assets",
            "millions of USD",
            "Month-end WALCL. Core of the US liquidity proxy. Not the Howell/CrossBorder Global Liquidity Index.",
        ),
        "m2": pack(m2_d, "M2SL", "US M2", "billions of USD", "Seasonally adjusted M2. Shown for context."),
        "netLiquidity": pack(
            net_d,
            "NETLIQ",
            "Net liquidity proxy",
            "millions of USD",
            "WALCL - WTREGEN - RRPONTSYD*1000. Shown for context.",
        ),
        "signal": signal,
    }
    if not doc["fedFunds"] or not doc["liquidity"]:
        raise SystemExit("macro series missing after alignment")
    return doc


def main():
    csv_dir = None
    if len(sys.argv) == 3 and sys.argv[1] == "--csv-dir":
        csv_dir = sys.argv[2]
    raw, source = load_series(csv_dir)
    doc = build_doc(raw, source)
    try:
        prev = json.load(open(OUT))
    except (OSError, ValueError):
        prev = None
    comparable = dict(doc)
    comparable.pop("fetchedUtc", None)
    if prev:
        old = dict(prev)
        old.pop("fetchedUtc", None)
        if old == comparable:
            print(f"unchanged ({doc['asOf']} {doc['signal']['state']})")
            return
    with open(OUT, "w") as f:
        json.dump(doc, f, separators=(",", ":"))
        f.write("\n")
    sig = doc["signal"]
    print(f"wrote {OUT} as of {doc['asOf']} state={sig['state']} rate={sig.get('rate')} walcl={sig.get('liquidity')}")
    print(sig.get("reason"))


if __name__ == "__main__":
    main()
