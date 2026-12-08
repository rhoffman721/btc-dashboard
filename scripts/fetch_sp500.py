#!/usr/bin/env python3
"""Fetch S&P 500 (^GSPC / SPX) daily closes and write sp500.json.

CBOE publishes the index history with no API key. Nasdaq's chart API does not
carry SPX, and Yahoo's chart endpoint rate-limits GitHub Actions. The file is
a price index (not dividend-adjusted), which is what ^GSPC is.
"""
import datetime, json, urllib.request
from zoneinfo import ZoneInfo

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
HDRS = {"User-Agent": UA, "Accept": "application/json", "Referer": "https://www.cboe.com/"}
HIST = "https://cdn.cboe.com/api/global/delayed_quotes/charts/historical/_SPX.json"
QUOTE = "https://cdn.cboe.com/api/global/delayed_quotes/quotes/_SPX.json"
FROM = datetime.date(2020, 1, 1)
OUT = "sp500.json"
ET = ZoneInfo("America/New_York")


def get(url):
    req = urllib.request.Request(url, headers=HDRS)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def utc_ms(day):
    return int(datetime.datetime(day.year, day.month, day.day, tzinfo=datetime.timezone.utc).timestamp() * 1000)


def day_of(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).date()


def parse_utc(s):
    """CBOE quote timestamps are UTC wall clock, 'YYYY-MM-DD HH:MM:SS'."""
    s = (s or "").strip().replace("T", " ")
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
    return None


def main():
    hist = get(HIST)
    bars = hist.get("data") if isinstance(hist, dict) else None
    if not isinstance(bars, list):
        raise SystemExit("CBOE SPX history has no data list")
    by_day = {}
    for b in bars:
        try:
            day = datetime.date.fromisoformat(b["date"])
            close = float(b["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if day >= FROM and close > 0:
            by_day[day] = close
    if not by_day:
        raise SystemExit("CBOE SPX history had no closes from 2020")

    # The historical file lags the session in progress. Append the latest index
    # level so the line reaches today, the same way QQQ keeps the forming bar.
    try:
        q = get(QUOTE)
        data = q.get("data") if isinstance(q, dict) else None
        px = float((data or {}).get("current_price") or 0)
        stamp = parse_utc((q or {}).get("timestamp"))
        if px > 0 and stamp is not None:
            day = stamp.astimezone(ET).date()
            last = max(by_day)
            if day.weekday() < 5 and day > last and 500 < px < 50000 and abs(px / by_day[last] - 1) < 0.2:
                by_day[day] = px
                print(f"appended {day} level {px} (historical file ended {last})")
    except Exception as e:
        print(f"live SPX quote skipped: {e}")

    rows = [[utc_ms(day), round(by_day[day], 4)] for day in sorted(by_day)]
    anchor = datetime.date(2020, 1, 2)
    if anchor not in by_day or not (3000 < by_day[anchor] < 3600):
        raise SystemExit(f"unexpected 2020-01-02 SPX close: {by_day.get(anchor)}")
    if len(rows) < 1400:
        raise SystemExit(f"unexpected SPX history length: {len(rows)}")
    last_close = rows[-1][1]
    if not (1500 < last_close < 20000):
        raise SystemExit(f"unexpected latest SPX close: {last_close}")

    try:
        prev = json.load(open(OUT))
    except (OSError, ValueError):
        prev = None
    if prev and prev.get("rows") == rows:
        print(f"unchanged ({len(rows)} closes through {day_of(rows[-1][0])})")
        return
    doc = {
        "symbol": "^GSPC",
        "name": "S&P 500",
        "source": "CBOE public delayed index history for _SPX (cdn.cboe.com, no API key). ^GSPC daily closes.",
        "priceBasis": "close is the S&P 500 price index (not dividend-adjusted). The newest point is the session close, or the latest index level when today's close is not in the historical file yet.",
        "columns": ["t", "close"],
        "anchor": "2020-01-02",
        "fetchedUtc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows": rows,
    }
    with open(OUT, "w") as f:
        json.dump(doc, f, separators=(",", ":"))
        f.write("\n")
    print(f"wrote {len(rows)} closes {day_of(rows[0][0])} -> {day_of(rows[-1][0])}")
    print(f"anchor {anchor} close {by_day[anchor]}")
    print(f"latest close {last_close}")
    print(f"price return {(last_close / by_day[anchor] - 1) * 100:.2f}%")


if __name__ == "__main__":
    main()
