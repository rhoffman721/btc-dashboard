# btc-dashboard

Static single-page Bitcoin dashboard, live at https://rhoffman721.github.io/btc-dashboard/.

![Bitcoin dashboard](preview.png)

- Live BTC price and 24h change (CoinGecko, falling back to Coinbase/Kraken).
- Power-law fair value = 1.0117e-17 × d^5.82, floor = fair value × 0.42 (standard power law as published by BGeometrics / bitcoinfairprice.com). `d` = days since 2009-01-03.
- Log-scale history chart from 2010 with a 200-day SMA and dashed projections to 2030.
- 60s auto-refresh.
- STRC, SATA, and IBIT refresh every 60 seconds in the browser from CNBC, and fall back to quotes.json. A GitHub Action keeps quotes.json current through the US cash session: the job waits until 9:30am ET if it starts early, refreshes about every 8 minutes until 4:05pm ET, and dispatches itself to continue. Outside the cash session it sleeps until the next open, or sleeps out the runner budget and then hands off, so overnight and weekend waits do not re-dispatch every couple of minutes. The UTC crons are only watchdogs. Timezone crons on this repo were landing hours after the close, so the session loop never started.
- The IBIT Jun 16 2028 $50 call comes from CBOE's 15-minute-delayed public chain via the same workflow, falling back to Nasdaq's ETF option chain when CBOE is blocked. Each publish rebases onto latest main so node and Bitaxe commits do not drop the update.
- QQQ daily closes live in qqq.json. Nasdaq's public chart and dividend history are primary; if api.nasdaq.com times out, closes come from CBOE (CNBC if needed) and dividend adjustments are carried forward from the previous file. The file is refreshed weekdays after the US close.
- S&P 500 (^GSPC) daily closes live in sp500.json, from CBOE's public SPX history, refreshed weekdays after the US close. Each chart scales that price index to BTC's close on the chart's first date with data.
- Macro cards read macro.json. A GitHub Action pulls FRED FEDFUNDS, WALCL, M2SL, WTREGEN, and RRPONTSYD on the 3rd and 27th of each month, and on workflow dispatch. It uses `FRED_API_KEY` when that repo secret is set, and the keyless `fredgraph.csv` download otherwise. WALCL is resampled to the last weekly print in each month and is the liquidity series used by the badge. The badge is a US proxy, not the Michael Howell / CrossBorder Global Liquidity Index. `scripts/backtest_signal.py` replays the same rule in `scripts/macro_signal.py` and writes backtest.json.

GitHub Pages: Deploy from branch `main`, folder `/ (root)`.
