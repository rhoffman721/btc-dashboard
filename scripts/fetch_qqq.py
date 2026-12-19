#!/usr/bin/env python3
"""Fetch QQQ daily bars and cash dividends and write qqq.json.

The chart uses dividend-adjusted closes so the line is a total-return series.
Nasdaq's chart endpoint has no CORS headers, so this runs in GitHub Actions
rather than the browser.

Nasdaq is the primary source. api.nasdaq.com has been hanging until the read
timeout from GitHub-hosted runners, so each request is retried and CBOE (with
CNBC as a second fallback) supplies closes when Nasdaq is unavailable. Recent
cash dividends can be read from StockAnalysis if Nasdaq's dividend history is
down; otherwise the previous qqq.json adjustment is carried forward and new
sessions are appended.
"""
import datetime
import json
import re
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
NASDAQ_HDRS = {
    "User-Agent": UA,
    "Accept": "application/json",
    "Origin": "https://www.nasdaq.com",
    "Referer": "https://www.nasdaq.com",
}
CBOE_HDRS = {
    "User-Agent": UA,
    "Accept": "application/json",
    "Origin": "https://www.cboe.com",
    "Referer": "https://www.cboe.com/",
}
CNBC_HDRS = {"User-Agent": UA, "Accept": "application/json"}
HTML_HDRS = {"User-Agent": UA, "Accept": "text/html"}
FROM = "2020-01-01"
FROM_DATE = datetime.date(2020, 1, 1)
ANCHOR = datetime.date(2020, 1, 2)
OUT = "qqq.json"
ET = ZoneInfo("America/New_York")


def get(url, headers=None, timeout=25, attempts=3, parse_json=True):
    """GET with retries. Nasdaq regularly stalls until the socket timeout."""
    last = None
    hdrs = headers or NASDAQ_HDRS
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
            return json.loads(body) if parse_json else body.decode("utf-8", "replace")
        except Exception as e:
            last = e
            wait = min(16, 2 ** i)
            print(f"GET failed ({i + 1}/{attempts}) {url}: {e}", file=sys.stderr)
            if i + 1 < attempts:
                print(f"retrying in {wait}s", file=sys.stderr)
                time.sleep(wait)
    raise last


def utc_date(s):
    """Parse M/D/YYYY, Mon D, YYYY, or YYYY-MM-DD as midnight UTC."""
    s = (s or "").strip()
    if "/" in s:
        m, d, y = s.split("/")
        y, m, d = int(y), int(m), int(d)
        return datetime.datetime(y, m, d, tzinfo=datetime.timezone.utc)
    if "," in s:
        dt = datetime.datetime.strptime(s, "%b %d, %Y")
        return dt.replace(tzinfo=datetime.timezone.utc)
    y, m, d = (int(p) for p in s.split("-"))
    return datetime.datetime(y, m, d, tzinfo=datetime.timezone.utc)


def utc_ms(day):
    if isinstance(day, datetime.datetime):
        day = day.date()
    if isinstance(day, str):
        day = datetime.date.fromisoformat(day)
    return int(datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def day_of(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).date()


def parse_utc(s):
    s = (s or "").strip().replace("T", " ")
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    return None


def nasdaq_chart_rows(today):
    chart = get(
        f"https://api.nasdaq.com/api/quote/QQQ/chart?assetclass=etf&fromdate={FROM}&todate={today}",
        headers=NASDAQ_HDRS,
        timeout=20,
        attempts=2,
    )
    bars = ((chart or {}).get("data") or {}).get("chart")
    if not isinstance(bars, list):
        raise RuntimeError("Nasdaq QQQ chart has no bars")
    rows = []
    for b in bars:
        z = b.get("z") or {}
        ts = b.get("x")
        close = z.get("close")
        if ts is None or close in (None, ""):
            continue
        close = float(str(close).replace(",", "").replace("$", ""))
        if not (ts > 0 and close > 0):
            continue
        rows.append([int(ts), close])
    return normalize_closes(rows)


def nasdaq_dividends(today):
    divj = get(
        f"https://api.nasdaq.com/api/quote/QQQ/dividends?assetclass=etf&fromdate={FROM}&todate={today}&limit=500",
        headers=NASDAQ_HDRS,
        timeout=20,
        attempts=2,
    )
    rows = (((divj or {}).get("data") or {}).get("dividends") or {}).get("rows")
    if not isinstance(rows, list):
        raise RuntimeError("Nasdaq QQQ dividends has no rows")
    divs = []
    for r in rows:
        if (r.get("type") or "").lower() != "cash":
            continue
        amt = float(str(r["amount"]).replace("$", "").replace(",", ""))
        if amt > 0:
            divs.append((int(utc_date(r["exOrEffDate"]).timestamp() * 1000), amt))
    if not divs:
        raise RuntimeError("Nasdaq QQQ dividends were empty")
    return divs


def cboe_closes():
    hist = get(
        "https://cdn.cboe.com/api/global/delayed_quotes/charts/historical/QQQ.json",
        headers=CBOE_HDRS,
        timeout=30,
        attempts=3,
    )
    bars = hist.get("data") if isinstance(hist, dict) else None
    if not isinstance(bars, list):
        raise RuntimeError("CBOE QQQ history has no data list")
    by_day = {}
    prev_bar = None
    for b in bars:
        try:
            day = datetime.date.fromisoformat(b["date"])
            close = float(b["close"])
            ohlcv = (b.get("open"), b.get("high"), b.get("low"), close, b.get("volume"))
        except (KeyError, TypeError, ValueError):
            continue
        # CBOE sometimes repeats the prior session on a market holiday
        # (QQQ 2025-05-26 copied 2025-05-23 OHLC).
        if prev_bar is not None and ohlcv[:4] == prev_bar[:4]:
            print(f"skipping duplicate CBOE bar {day}")
            continue
        prev_bar = ohlcv
        if day >= FROM_DATE and day.weekday() < 5 and close > 0:
            by_day[day] = close
    if not by_day:
        raise RuntimeError("CBOE QQQ history had no closes from 2020")

    # The historical file lags the latest session, same as the SPX file.
    try:
        q = get(
            "https://cdn.cboe.com/api/global/delayed_quotes/quotes/QQQ.json",
            headers=CBOE_HDRS,
            timeout=20,
            attempts=3,
        )
        data = q.get("data") if isinstance(q, dict) else None
        close = float((data or {}).get("close") or 0)
        stamp = parse_utc((data or {}).get("last_trade_time")) or parse_utc((q or {}).get("timestamp"))
        if close > 0 and stamp is not None:
            day = stamp.astimezone(ET).date()
            last = max(by_day)
            if day.weekday() < 5 and day > last and 50 < close < 5000 and abs(close / by_day[last] - 1) < 0.2:
                by_day[day] = close
                print(f"appended {day} CBOE close {close} (historical file ended {last})")
    except Exception as e:
        print(f"live CBOE QQQ quote skipped: {e}", file=sys.stderr)

    return normalize_closes([[utc_ms(day), by_day[day]] for day in sorted(by_day)])


def cnbc_closes():
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
    payload = get(
        "https://ts-api.cnbc.com/harmony/app/bars/QQQ/1D/"
        f"20200101000000/{today}235959/unadjusted/EST5EDT.json",
        headers=CNBC_HDRS,
        timeout=30,
        attempts=3,
    )
    bars = (((payload or {}).get("barData") or {}).get("priceBars")) or []
    rows = []
    for b in bars:
        try:
            stamp = str(b.get("tradeTime") or "")
            day = datetime.datetime.strptime(stamp[:8], "%Y%m%d").date()
            close = float(b["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if day >= FROM_DATE and close > 0:
            rows.append([utc_ms(day), close])
    return normalize_closes(rows)


def stockanalysis_dividends():
    html = get(
        "https://stockanalysis.com/etf/qqq/dividend/",
        headers=HTML_HDRS,
        timeout=25,
        attempts=3,
        parse_json=False,
    )
    divs = []
    for row in re.findall(r"<tr[\s\S]*?</tr>", html):
        cells = [re.sub("<[^>]+>", "", c).strip() for c in re.findall(r"<t[dh][^>]*>[\s\S]*?</t[dh]>", row)]
        cells = [c for c in cells if c]
        if len(cells) < 2 or cells[0].lower().startswith("ex-"):
            continue
        try:
            ex = utc_date(cells[0])
            amt = float(cells[1].replace("$", "").replace(",", ""))
        except (TypeError, ValueError):
            continue
        if amt > 0 and ex.date() >= FROM_DATE:
            divs.append((int(ex.timestamp() * 1000), amt))
    if not divs:
        raise RuntimeError("StockAnalysis QQQ dividend table was empty")
    return divs


def normalize_closes(rows):
    dedup = {}
    for ts, close in rows:
        if ts and close and close > 0:
            dedup[int(ts)] = float(close)
    out = sorted(dedup.items())
    if len(out) < 1000 or out[0][0] > utc_ms(datetime.date(2020, 1, 3)):
        raise RuntimeError(f"unexpected QQQ history: n={len(out)} first={out[:1]}")
    return out


def apply_dividends(rows, divs):
    adj = [c for _, c in rows]
    for ex_ts, amt in sorted(divs, reverse=True):
        i = next((k for k, (ts, _) in enumerate(rows) if ts >= ex_ts), None)
        if i is None or i == 0:
            continue
        prev = rows[i - 1][1]
        if prev <= amt:
            continue
        ratio = (prev - amt) / prev
        for j in range(i):
            adj[j] *= ratio
    return [[ts, round(a, 6), round(c, 4)] for (ts, c), a in zip(rows, adj)]


def load_prev():
    try:
        prev = json.load(open(OUT))
    except (OSError, ValueError):
        return None
    if not isinstance(prev, dict) or not isinstance(prev.get("rows"), list):
        return None
    return prev


def carry_forward(rows, prev):
    """Keep the previous total-return factors and append any new sessions."""
    old = {}
    for rec in prev.get("rows") or []:
        if not rec or len(rec) < 3:
            continue
        old[int(rec[0])] = (float(rec[1]), float(rec[2]))
    if not old:
        raise RuntimeError("previous qqq.json has no rows to carry forward")
    last_old = max(old)
    out = []
    for ts, close in rows:
        if ts in old:
            adj, old_close = old[ts]
            if old_close > 0 and abs(old_close - close) > 0.02:
                adj = adj * (close / old_close)
            out.append([ts, round(adj, 6), round(close, 4)])
        elif ts > last_old:
            out.append([ts, round(close, 6), round(close, 4)])
        else:
            print(f"skipping fallback session {day_of(ts)} that is absent from qqq.json", file=sys.stderr)
    have = {r[0] for r in out}
    for ts, (adj, close) in old.items():
        if ts not in have:
            print(f"keeping stored session {day_of(ts)} missing from the fallback source", file=sys.stderr)
            out.append([ts, round(adj, 6), round(close, 4)])
    out.sort()
    if not out or out[-1][0] < last_old:
        raise RuntimeError("fallback history ends before the previous qqq.json")
    return out


def apply_new_dividends(out_rows, prev, divs):
    """If a cash dividend went ex after the previous file, rescale older bars."""
    last_prev = max(int(r[0]) for r in prev["rows"])
    fresh = [(ex_ts, amt) for ex_ts, amt in divs if ex_ts > last_prev]
    if not fresh:
        return out_rows
    rows = [[ts, close] for ts, _, close in out_rows]
    adj = [a for _, a, _ in out_rows]
    for ex_ts, amt in sorted(fresh, reverse=True):
        i = next((k for k, (ts, _) in enumerate(rows) if ts >= ex_ts), None)
        if i is None or i == 0:
            continue
        prev_close = rows[i - 1][1]
        if prev_close <= amt:
            continue
        ratio = (prev_close - amt) / prev_close
        for j in range(i):
            adj[j] *= ratio
        print(f"applied fallback dividend {amt} ex {day_of(ex_ts)}")
    return [[ts, round(a, 6), round(c, 4)] for (ts, _, c), a in zip(out_rows, adj)]


def validate(out_rows):
    if abs(out_rows[-1][1] - out_rows[-1][2]) > 0.02:
        raise SystemExit("adjusted close diverges from the latest close; dividend alignment looks wrong")
    if day_of(out_rows[0][0]) != ANCHOR:
        raise SystemExit(f"unexpected QQQ anchor date {day_of(out_rows[0][0])}")
    if not (150 < out_rows[0][2] < 280):
        raise SystemExit(f"unexpected 2020-01-02 QQQ close: {out_rows[0][2]}")


def fallback_rows(prev):
    errors = []
    rows = None
    source = None
    for name, loader in (("CBOE", cboe_closes), ("CNBC", cnbc_closes)):
        try:
            rows = loader()
            source = name
            print(f"using {name} QQQ closes ({len(rows)} bars through {day_of(rows[-1][0])})")
            break
        except Exception as e:
            errors.append(f"{name}: {e}")
            print(f"{name} QQQ closes failed: {e}", file=sys.stderr)
    if rows is None:
        raise SystemExit("QQQ close fallbacks failed: " + "; ".join(errors))

    try:
        divs = stockanalysis_dividends()
        oldest = min(day_of(ts) for ts, _ in divs)
        if oldest <= datetime.date(2020, 3, 31) and prev is None:
            print("using StockAnalysis dividends for a full rebuild")
            return apply_dividends(rows, divs), f"{source} closes with StockAnalysis dividends"
        if prev is None:
            raise RuntimeError(f"StockAnalysis dividends start at {oldest}; need qqq.json to carry earlier factors")
    except Exception as e:
        print(f"StockAnalysis dividends unavailable: {e}", file=sys.stderr)
        divs = []

    if prev is None:
        raise SystemExit("Nasdaq is unavailable and there is no previous qqq.json to carry forward")
    carried = carry_forward(rows, prev)
    if divs:
        carried = apply_new_dividends(carried, prev, divs)
        return carried, f"{source} closes with carried-forward adjustments"
    print("carrying forward previous QQQ adjustments and appending new closes")
    return carried, f"{source} closes with carried-forward adjustments"


def main():
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    prev = load_prev()
    source = "Nasdaq public chart and dividend history (api.nasdaq.com, no API key)"
    try:
        rows = nasdaq_chart_rows(today)
        divs = nasdaq_dividends(today)
        out_rows = apply_dividends(rows, divs)
        print(f"using Nasdaq QQQ chart and dividends ({len(out_rows)} bars)")
    except Exception as e:
        print(f"Nasdaq QQQ history failed: {e}", file=sys.stderr)
        out_rows, source_detail = fallback_rows(prev)
        source = (
            f"{source_detail}. Nasdaq public API is primary; CBOE/CNBC closes and "
            "carried-forward dividend adjustments are the fallback when api.nasdaq.com times out."
        )

    validate(out_rows)
    if prev and prev.get("rows") == out_rows:
        print(f"unchanged ({len(out_rows)} bars through {day_of(out_rows[-1][0])})")
        return
    doc = {
        "symbol": "QQQ",
        "name": "Invesco QQQ Trust",
        "source": source,
        "priceBasis": "adjClose is the traded close adjusted backward for cash dividends (total return, no split in this window). close is the session close.",
        "columns": ["t", "adjClose", "close"],
        "anchor": "2020-01-02",
        "fetchedUtc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows": out_rows,
    }
    with open(OUT, "w") as f:
        json.dump(doc, f, separators=(",", ":"))
        f.write("\n")
    print(f"wrote {len(out_rows)} bars {day_of(out_rows[0][0])} -> {day_of(out_rows[-1][0])}")
    print(f"anchor close {out_rows[0][2]} adj {out_rows[0][1]}")
    print(f"latest close {out_rows[-1][2]} adj {out_rows[-1][1]}")
    print(f"price return {(out_rows[-1][2]/out_rows[0][2]-1)*100:.2f}%  total return {(out_rows[-1][1]/out_rows[0][1]-1)*100:.2f}%")


if __name__ == "__main__":
    main()
