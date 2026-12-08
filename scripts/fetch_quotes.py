#!/usr/bin/env python3
"""Fetch STRC and SATA quotes and write quotes.json.

Nasdaq's public quote API is primary (no key). CNBC's public quote cache is the
fallback when Nasdaq errors or returns empty data, the same way the IBIT call
falls back to Nasdaq when CBOE is blocked. Runs in GitHub Actions because Nasdaq
sends no CORS headers for browsers.
"""
import json, urllib.request, datetime, sys, re
SYMS = ["STRC", "SATA"]
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
NASDAQ_HDRS = {"User-Agent": UA, "Accept": "application/json",
               "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com"}
# CBOE's CDN answers 403 (Cloudflare) unless the request looks like their own page.
CBOE_HDRS = {"User-Agent": UA, "Accept": "application/json",
             "Origin": "https://www.cboe.com", "Referer": "https://www.cboe.com/"}
def num(s):
    return float(str(s).replace("$", "").replace(",", "").replace("%", "").replace("+", "")) if s not in (None, "", "N/A", "--") else None
def quote(sym, assetclass="stocks"):
    """Nasdaq quote. Try assetclass, then the other of stocks/etf. Skip a null data/primaryData."""
    classes = [assetclass] + [c for c in ("stocks", "etf") if c != assetclass]
    last = None
    for ac in classes:
        try:
            req = urllib.request.Request(f"https://api.nasdaq.com/api/quote/{sym}/info?assetclass={ac}", headers=NASDAQ_HDRS)
            body = json.load(urllib.request.urlopen(req, timeout=20))
            d = body.get("data") if isinstance(body, dict) else None
            p = d.get("primaryData") if isinstance(d, dict) else None
            if d is None or p is None:
                msg = None
                try:
                    msg = body["status"]["bCodeMessage"][0]["errorMessage"]
                except (TypeError, KeyError, IndexError):
                    msg = None
                raise RuntimeError(msg or f"{sym}: no data for assetclass={ac}")
            return {"symbol": d["symbol"], "name": d["companyName"], "exchange": d.get("exchange"),
                    "price": num(p["lastSalePrice"]), "change": num(p["netChange"]) if p.get("deltaIndicator") != "down" else -abs(num(p["netChange"])),
                    "changePct": num(p["percentageChange"]) if p.get("deltaIndicator") != "down" else -abs(num(p["percentageChange"])),
                    "asOf": p.get("lastTradeTimestamp"), "realTime": p.get("isRealTime"), "status": d.get("marketStatus")}
        except Exception as e:
            last = e
    raise last if last is not None else RuntimeError(f"{sym}: no quote")
def quote_cnbc(sym):
    """Public CNBC quote cache. No key. Used only when Nasdaq fails."""
    req = urllib.request.Request(
        "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
        f"?symbols={sym}&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json",
        headers={"User-Agent": UA, "Accept": "application/json"})
    body = json.load(urllib.request.urlopen(req, timeout=20))
    rows = ((body.get("FormattedQuoteResult") or {}).get("FormattedQuote")) or []
    if isinstance(rows, dict):
        rows = [rows]
    q = next((r for r in rows if str((r or {}).get("symbol") or "").upper() == sym.upper()), None)
    price = num((q or {}).get("last"))
    if not q or not price:
        raise RuntimeError(f"{sym}: CNBC no last")
    change, changePct = num(q.get("change")), num(q.get("change_pct"))
    if str(q.get("changetype") or "").upper() == "DOWN":
        change = -abs(change) if change is not None else None
        changePct = -abs(changePct) if changePct is not None else None
    status = {"REG_MKT": "Open", "POST_MKT": "After Hours", "PRE_MKT": "Pre-Market",
              "CLOSE": "Closed"}.get(q.get("curmktstatus"), q.get("curmktstatus"))
    return {"symbol": q.get("symbol") or sym, "name": q.get("name") or sym, "exchange": q.get("exchange"),
            "price": price, "change": change, "changePct": changePct,
            "asOf": q.get("last_timedate") or q.get("last_time"),
            "realTime": str(q.get("realTime")).lower() == "true", "status": status, "source": "CNBC"}
def stock_quote(sym, assetclass="stocks"):
    """Nasdaq quote. CNBC if Nasdaq errors or returns an empty quote."""
    try:
        return dict(quote(sym, assetclass), source="Nasdaq")
    except Exception as e:
        print(f"{sym} (Nasdaq): {e}", file=sys.stderr)
        return quote_cnbc(sym)

OPT_KEY, OPT_SYM = "IBIT_C50_2028-06", "IBIT280616C00050000"
def fill_ibit(price, source, change=None, changePct=None, asOf=None):
    """If the Nasdaq IBIT quote is missing, fill it from whichever option source succeeded."""
    if "IBIT" in out["quotes"] or not price:
        return
    venue = "CBOE" if source == "CBOE" else "Nasdaq"
    out["quotes"]["IBIT"] = {"symbol": "IBIT", "name": "iShares Bitcoin Trust ETF", "price": price,
        "change": change, "changePct": changePct, "asOf": asOf,
        "status": f"15-min delayed ({venue})", "source": source}
def option_quote():
    """IBIT Jun 16 2028 $50 call from CBOE's delayed chain, else Nasdaq's option chain."""
    try:
        req = urllib.request.Request("https://cdn.cboe.com/api/global/delayed_quotes/options/IBIT.json",
                                     headers=CBOE_HDRS)
        d = json.load(urllib.request.urlopen(req, timeout=30))
        u = d["data"]
        fill_ibit(u.get("current_price"), "CBOE", u.get("price_change"), u.get("price_change_percent"),
                  (u.get("last_trade_time") or "") + " ET")
        o = next(x for x in u["options"] if x["option"] == OPT_SYM)
        return {"symbol": OPT_SYM, "name": "IBIT Jun 16 '28 $50 Call", "underlying": "IBIT",
                "underlyingPrice": u.get("current_price"), "strike": 50.0, "expiry": "2028-06-16", "type": "call",
                "last": o.get("last_trade_price"), "lastTradeTime": o.get("last_trade_time"),
                "bid": o.get("bid"), "ask": o.get("ask"), "change": o.get("change"), "changePct": o.get("percent_change"),
                "volume": o.get("volume"), "openInterest": o.get("open_interest"), "iv": o.get("iv"),
                "asOfUtc": d.get("timestamp"), "delayed": "15-min delayed (CBOE)", "source": "CBOE"}
    except Exception as e:
        print(f"{OPT_KEY} (CBOE): {e}", file=sys.stderr)
        return option_quote_nasdaq()
def option_quote_nasdaq():
    """Exact IBIT Jun 16 2028 $50 call. Nasdaq now lists IBIT as an ETF; assetclass=stocks 404s."""
    last = None
    for ac in ("etf", "stocks"):
        try:
            return option_quote_nasdaq_class(ac)
        except Exception as e:
            print(f"{OPT_KEY} (Nasdaq {ac}): {e}", file=sys.stderr)
            last = e
    raise last if last is not None else RuntimeError(f"{OPT_SYM} not in Nasdaq option chain")
def option_quote_nasdaq_class(assetclass):
    """Exact contract (OCC ...280616C00050000), not the 2027 $50 call."""
    req = urllib.request.Request(
        f"https://api.nasdaq.com/api/quote/IBIT/option-chain?assetclass={assetclass}&fromdate=2028-06-16&todate=2028-06-16&money=all",
        headers=NASDAQ_HDRS)
    body = json.load(urllib.request.urlopen(req, timeout=30))
    data = body.get("data") if isinstance(body, dict) else None
    rows = ((data or {}).get("table") or {}).get("rows") or []
    row = next((r for r in rows if "280616c00050000" in str((r or {}).get("drillDownURL") or "").lower()), None)
    if row is None:
        raise RuntimeError(f"{OPT_SYM} not in Nasdaq option chain")
    last, bid, ask = num(row.get("c_Last")), num(row.get("c_Bid")), num(row.get("c_Ask"))
    change = num(row.get("c_Change"))
    prev = (last - change) if last not in (None, 0) and change is not None else None
    changePct = round(change / prev * 100, 4) if prev else None
    if last is None and bid is None and ask is None:
        raise RuntimeError(f"{OPT_SYM}: no last/bid/ask")
    m = re.search(r"\$([0-9.,]+)", str((data or {}).get("lastTrade") or ""))
    underlying = num(m.group(1)) if m else None
    fill_ibit(underlying, "Nasdaq")
    return {"symbol": OPT_SYM, "name": "IBIT Jun 16 '28 $50 Call", "underlying": "IBIT",
            "underlyingPrice": underlying, "strike": 50.0, "expiry": "2028-06-16", "type": "call",
            "last": last, "lastTradeTime": None, "bid": bid, "ask": ask, "change": change,
            "changePct": changePct, "volume": num(row.get("c_Volume")), "openInterest": num(row.get("c_Openinterest")),
            "iv": None, "asOfUtc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "delayed": "15-min delayed (Nasdaq)", "source": "Nasdaq"}
out = {"fetchedUtc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "source": "Nasdaq", "quotes": {}}
for s in SYMS:
    try:
        out["quotes"][s] = stock_quote(s)
    except Exception as e:
        print(f"{s}: {e}", file=sys.stderr)
try:  # IBIT is an ETF on Nasdaq now; stocks returns "Symbol not exists." CNBC if both classes fail.
    out["quotes"]["IBIT"] = stock_quote("IBIT", "etf")
except Exception as e:
    print(f"IBIT: {e}", file=sys.stderr)
try:
    out["quotes"][OPT_KEY] = option_quote()
except Exception as e:  # fail soft: stocks still get written
    print(f"{OPT_KEY}: {e}", file=sys.stderr)
if not out["quotes"]:
    sys.exit("no quotes fetched")
json.dump(out, open("quotes.json", "w"), indent=1)
print(json.dumps(out, indent=1))
