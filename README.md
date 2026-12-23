# Swing Scanner & Backtester (NSE India)

Scans the Nifty 500 every trading day for swing setups across 16 strategies, gives exact
entry / stop / target levels and position sizes, backtests every strategy on ~10 years of
data, shows how often similar past signals worked, and ranks the day's best candidates.

**Educational use only, not investment advice. Past performance does not guarantee
future results.**

- Website (read-only daily snapshot): https://sathvik0.github.io/swing_signal/
- Design and decisions: [docs/PLAN.md](docs/PLAN.md)

## Quick start (full app)

```bash
docker compose up --build        # then open http://localhost:8000
```

The first start downloads 10 years of Nifty 500 prices and backtests every strategy
(about 15 minutes; follow it with `docker compose logs -f`). After that the scan runs by
itself every weekday at 16:30 IST, or press **Run scan** on the dashboard. Data lives in
`./data` on your machine. For AI commentary, put `ANTHROPIC_API_KEY=...` in `.env`.

Without Docker:

```bash
pip install -e ".[dev,llm,ml]"            # Python 3.11+ (ml = LightGBM, optional)
python -m backend.data.cli refresh-universes
python -m backend.pipeline                # update prices, backtest, scan, picks
uvicorn backend.api.app:app --reload      # API on :8000
cd frontend && npm ci && npm run dev      # UI on :5173 (proxies /api to :8000)
```

## Daily usage

1. After 16:30 IST the scan has run (or press **Run scan**).
2. **Dashboard**: market regime (Nifty vs its 200-day average), breadth, sector strength,
   signal counts per strategy, and the **Top picks** with their score breakdown.
3. **Signals**: every setup with entry, stop, targets, R:R, quantity for *your* capital
   and risk %, historical hit rate and the strategy's backtest expectancy. Filter by
   strategy, category, sector or hit rate; tap a row for the reasoning.
4. **Stock page**: candlestick chart with 20 EMA / 50 SMA / 200 SMA and the levels
   drawn, every strategy the stock qualifies for today, and its past backtest trades.
5. **Strategies / Backtest lab**: full reports; re-run any strategy with other
   parameters, dates or costs.
6. **Settings**: capital, risk per trade (default 1%), max position (default 20%),
   filters, universe (Nifty 50/100/200/500 or your watchlist).

Entries are for the **next session**: a *buy-stop* only fills if the price trades through
the trigger; *next open* means buy at the open; the gap-down reclaim enters *at today's
close*. Mean-reversion T1 is today's estimate of where the rule-based exit would trigger.

## Day trading section

The **Day trading** page covers intraday setups on the Nifty 100 (liquid enough to get in
and out the same day). Every trade enters between 09:30 and 14:30 and is closed by 15:15.

**Two updates a day:**
- **After the close (16:35 IST): watchlist for the next session.** It's built from the
  daily close and lists stocks in a clear trend (close vs 20 and 50 DMA) that have a setup
  lined up. Each comes with its levels: previous high, low and close, and the central pivot
  range (CPR). It also shows the Nifty's daily trend and each sector's strength rank.
- **Morning (09:35 IST): the shortlist.** After the 15-minute opening range, it reads
  today's 5-minute bars: the Nifty's opening gap and its move at 09:30, the average 09:30
  move of each sector, and every stock's opening range. A ranked shortlist follows, each
  stock with its trigger, stop, 2R target, quantity, and status (waiting, open, target hit,
  stopped out). Status is worked out by replaying today's bars with the backtest's own fill
  rules.

| Setup | Rule |
|---|---|
| Opening-range breakout | Yesterday was an NR7 or inside day. Break of the 09:15–09:30 range in the trend direction; stop at the other side of the range. |
| Previous-day high/low breakout | Uptrend: buy the break of yesterday's high. Downtrend: short the break of yesterday's low. Stop 0.4× daily ATR. |
| Gap and go | Opens at least 1% beyond yesterday's close in the trend direction, and the first 15 minutes close that way. Break of the opening range. |
| Narrow-CPR trend day | Yesterday's CPR is under 0.25% of price. Opening-range break on the side the stock opened. |

**How the shortlist is filtered.** A trade is *aligned* when the Nifty 50 and the stock's
sector are both moving the trade's way at 09:30. The backtest scores every setup both
aligned and not aligned, and separately for each entry window: 09:30–10:30, 10:30–12:00,
12:00–13:30 and 13:30–14:30. A waiting stock makes the shortlist only if its setup averaged
at least +0.03R after costs over 30 or more backtest trades, in its alignment state and in
the **window you're in now**. If the setup alone has fewer than 30 trades in that window,
all setups pooled are used instead. The ranking weighs alignment, whether the sector's
daily trend agrees (strong for longs, weak for shorts), that edge, and how many setups
agree on the stock.

**Refreshing during the day.** Each refresh re-reads the 5-minute bars, and the page
follows the clock:
- **Before 13:30:** new entries are allowed. A banner shows the minutes left and the
  current window's edge. The shortlist holds setups still waiting for their trigger, with
  the distance to the trigger.
- **13:30–15:15:** no new entries. Trades entered after 13:30 lost money in the backtest
  (−0.42R aligned, −0.19R not; small sample), because they rarely reach the target before
  the close. The page lists only trades that already triggered, each with its entry time,
  fill and profit so far in R.
- **After 15:15:** today's results.

When two setups trigger on the same bar, the one with the better edge for that window is
shown. Anything that triggered after 13:30 is marked "after cutoff: skip".

**Levels on every trade: Entry / SL / T1 / T2.**
- **Entry:** the trigger (buy-stop above, sell-stop below).
- **SL:** the stop.
- **T1:** 1R, a reference level.
- **T2:** 2R, the exit.

The evening watchlist already has numbers for previous-day breakouts (entry at yesterday's
high or low). Opening-range setups get theirs at 09:30. Once a trade triggers, the page
shows the fill, when T1 was reached, and the profit so far in R.

Booking half at T1 and moving the stop to cost is supported (`t1_pct`), but it's off by
default. On the same 60 days of data, aligned trades went from +0.013R (everything held to
T2) to −0.007R with the half booked at T1, though the win rate rose from 47% to 54%.

**Backtest.** Nifty 100, 5-minute bars, 0.1% round-trip costs (`backtest.intraday_cost_pct`).
If the entry bar also touches the stop, the trade counts as stopped. A target touched on the
entry bar isn't counted. Free Yahoo intraday data only goes back about 60 days, so the
backtest covers one market phase and is a sanity check, not proof. It re-runs weekly. In
the first run (25 Sep – 22 Dec 2026, 2,225 trades), aligned trades averaged +0.02R and
non-aligned −0.08R. Opening-range breakout and narrow-CPR aligned made about +0.07R each.
Gap-and-go lost money either way.

**Delays.** Yahoo intraday prices can be a few minutes late, and GitHub can start the
09:35 run several minutes late. Check the live price with your broker before entering.

Run it by hand with `python -m backend.intraday [plan|morning|auto]`. The daily pipeline
also runs it at the end (`--intraday auto|plan|morning|off`; `auto` means the morning
update during market hours, the plan otherwise).

## How the top picks are chosen (no AI involved)

Every stock with at least one signal gets a 0–100 score from a fixed formula
(`backend/picks.py`):

| Component | Max | What it measures |
|---|---|---|
| Backtest edge | 25 | expectancy (full period and out-of-sample) and profit factor of the best strategy firing |
| Strategies agreeing | 15 | number of strategies with a positive backtest edge firing on the stock today |
| Hit rate | 10 | historical hit rate of similar past signals vs the strategy's base rate |
| Sector strength | 15 | share of the sector above its 200 DMA and the sector's median RS rank |
| Relative strength | 10 | the stock's 3- and 6-month RS rank vs the Nifty 500 |
| Trend alignment | 10 | close > 50 DMA > 200 DMA, near the 52-week high |
| Volume | 5 | volume vs 50-day average (breakout setups) |
| Risk/reward | 5 | stop distance 1.5–8%, R:R to T1 |
| Liquidity | 5 | 20-day average turnover |
| Penalties | | market below 200 DMA (trend setups), > 10% above the 20 EMA, earnings within 7 days, strategy degraded out-of-sample |

The **entry / exit** shown for a pick are the levels of the firing strategy with the
best backtest edge. Stocks whose best strategy has no positive edge rank last.

**Does this need an LLM?** No. Picking, levels, sizing, hit rates and backtests are all
computed. The optional AI commentary (Claude) only *describes* the computed results:
summaries, risk flags (earnings, news, weak sector, small samples) and a shortlist with
reasons. It never computes numbers; any summary that quotes a number not present in the
computed data is withheld. It is labelled "AI commentary" and cached per day.

## Reading the statistics

- **Expectancy (R)**: average profit per trade in units of initial risk, after costs.
  +0.10R means that risking ₹1,000 per trade made ₹100 per trade on average. This is the
  main ranking metric, then **profit factor** (gross profit ÷ gross loss). Win rate alone
  says little: mean-reversion systems win often but small, breakouts lose often but
  their winners are bigger.
- **Historical hit rate**: of past signals from the same strategy with similar RSI,
  ATR%, volume ratio, distance from the 200 DMA and market regime, the share that reached
  Target 1 before the stop (trend strategies) or closed with a profit (mean reversion).
  If fewer than 50 match, features are dropped one at a time; below 50 it is hidden.
- **In-sample vs out-of-sample**: first 70% of the period vs the last 30%. Nothing is
  optimised on the first part, so a flag here means the edge was unstable over time.
- **Portfolio equity, CAGR, max drawdown**: ₹10 lakh, 1% risk per trade, at most 10
  open positions; trades are taken in date order (ties: higher RS rank first). Per-trade
  statistics weigh every signal equally, so they can differ from the portfolio's.
- **Survivorship bias**: the universe is *today's* Nifty 500 applied to the past.
  Stocks that dropped out are missing, which flatters results, most of all for breakout
  and momentum strategies.

- **Monte Carlo** (strategy pages): the trades the portfolio took, at the sizes they
  actually got, replayed thousands of times. *Reshuffled history* reorders them: the end
  result is the same, but the drawdown and losing streaks change. If the real drawdown is
  worse than almost every reshuffle, losses came in clusters (sell-offs hit many positions
  at once), so plan for the real drawdown. *One-year bootstrap* builds 4,000 years from 12
  randomly drawn real months (each month's trades kept together) and shows the typical
  year, a 1-in-20 bad year, the chance of a losing year and the drawdown to expect.
- **Probability model** (Model page, phase 2): LightGBM trained walk-forward by year on
  signal features, calibrated with isotonic regression, scored with the Brier score
  against a baseline of each strategy's own past win rate. Per-signal probabilities are
  only shown if it beats that baseline out of sample. On the current data it does not
  (Brier skill −0.6%, AUC within a strategy 0.49): once you know which strategy fired,
  the features don't separate good setups from bad ones. Switch with `ml.enabled`.

Backtest rules: signals use data up to the close of day T; orders fill from T+1. A
buy-stop fills at the trigger, or at the open if it gaps above, else lapses; stops fill
at the stop or at the open if it gaps through; if a stop and a target fall in the same
bar the stop is assumed first; close-based exits fill at the next open. Costs: 0.2%
round trip plus 5 bps slippage per fill (`config.yaml` → `backtest`). Results are cached
and re-run weekly (or `python -m backend.backtest.report --force`).

## Strategies

| # | Key | Category | # | Key | Category |
|---|-----|----------|---|-----|----------|
| 1 | `trend_pullback` | trend | 9 | `cumulative_rsi` | mean reversion |
| 2 | `base_breakout` | trend | 10 | `double_sevens` | mean reversion |
| 3 | `vcp` | trend | 11 | `three_lower_lows` | mean reversion |
| 4 | `high_momentum` | trend | 12 | `bollinger_pctb` | mean reversion |
| 5 | `rsi2_trend` | trend | 13 | `ibs` | mean reversion |
| 6 | `bollinger_squeeze` | trend | 14 | `rsi2_volume` | mean reversion |
| 7 | `inside_bar_nr7` | trend | 15 | `gap_down_reclaim` | mean reversion |
| 8 | `macd_cross` | trend | 16 | `darvas_box` | trend |
|   |   |   | 17 | `claude_strategy` | mean reversion |
|   |   |   | 18 | `supertrend` | trend |

**17. Claude_Strategy** (leader pullback) was designed from the backtests of 1–16: buy a
sharp 2–3 day dip only in stocks already ≥ 15% above their 200 DMA, volatile (ATR ≥ 3%)
and in the top 40% for relative strength, in a healthy market; exit on the first close
above the 5 DMA. Highest profit factor and best return per unit of drawdown of all 17
over the full period; its edge also shrank after 2023. Research record:
[docs/CLAUDE_STRATEGY.md](docs/CLAUDE_STRATEGY.md).

**18. Supertrend flip**: Supertrend(10, 3) (TradingView's formula: ATR bands around the
bar midpoint that flip when the close crosses them) turns up while the stock is above its
200 DMA. Buy-stop above the signal day's high; the Supertrend line is the stop and trails
the trend; 50% is booked at 2R. The indicator is also available as
`indicators.supertrend()`.

Parameters for each are in `config.yaml` under `strategies:` (add `enabled: false` to
switch one off).

### Adding a strategy

Create one file, e.g. `backend/strategies/s17_my_setup.py`:

```python
from backend.strategies.base import Strategy
from backend.strategies.common import TREND_PARAMS, frame, trend_signal

class MySetup(Strategy):
    number = 17
    key = "my_setup"
    name = "My setup"
    category = "trend"                       # or "mean_reversion"
    description = "One sentence."
    rules = ["Rule 1", "Rule 2"]
    default_params = {**TREND_PARAMS, "lookback": 20}

    def scan(self, df, ctx):                 # df: bars up to the signal day only
        f = frame(df)                        # adds sma5/50/200, ema20, rsi2/14, atr14, vol_ratio
        x = f.iloc[-1]
        if not (x.close > x.sma50 > x.sma200):
            return None
        return trend_signal(self, f, ctx, entry=x.high * 1.001, rationale="Why it fired.")

    # optional, makes backtests fast: a vectorised superset of the days scan() can fire
    def candidates(self, f, sctx):
        return (f.close > f.sma50) & (f.sma50 > f.sma200)
```

It is discovered automatically: it appears in the scan, the backtests, the website and
the API. Mean-reversion strategies use `mean_reversion_signal(...)` and can define
`exit_signal(f)` for their close-based exit rule. Add a test in `tests/strategies/`;
`tests/test_backtest.py` already checks every strategy's `candidates()` never misses a
day `scan()` fires on.

## Website and automatic refresh

`.github/workflows/refresh-site.yml` runs the whole pipeline on GitHub Actions every
weekday at 09:35 IST (day-trading morning update; the weekly backtests are skipped to
keep it quick) and 16:35 IST (after the close), then publishes the React UI in read-only
mode with that snapshot to GitHub Pages.

**Last refreshed** (top of every page): when the data was last rebuilt, in IST, with how
long ago. It turns red if the data is more than a day old.

**Reload latest data** (in the Refresh panel) asks the server for the newest data,
bypassing the browser and CDN caches; GitHub Pages lets browsers keep files for 10
minutes. If there's newer data it reloads the page. If not, it says you already have the
latest and when the next automatic refresh is due.

**Refresh button** (top right of every page). Every refresh updates day trading:
- **Refresh day trading now** (the main button, about 3 minutes) fetches fresh 5-minute
  prices and rebuilds the live shortlist (Entry / SL / T1 / T2), the triggered trades and
  their P&L. The swing scan from the last full run is republished unchanged.
- **Refresh everything** (5–10 minutes) also downloads the latest daily prices and
  re-runs the swing scan and top picks.

On GitHub Actions these are the `day` and `all` scopes of the "Refresh site" workflow.
Scheduled runs are always `all`. The swing snapshot is kept in the Actions cache, so a
`day` run can republish it; with no cache yet, a `day` run falls back to a full run.
- **On the website,** it's one tap after a one-time setup on each device:
  1. Create a [fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new).
     Under **Repository access**, choose only this repository; under **Permissions**, set
     **Actions** to **Read and write**, and nothing else.
  2. Paste it into the Refresh panel. It's stored only in that browser (localStorage), never
     in the site or the repo. You can remove it from the panel at any time, or revoke it on
     GitHub.

  After that, **Refresh everything now** starts the "Refresh site" workflow through
  GitHub's API, shows its progress (queued, then the current step), and reloads the page
  once the new site is published, usually 5–10 minutes later. Ticking **Also re-run all
  backtests** adds about 10 minutes. Without a token, the panel links to the job on GitHub
  (tap **Run workflow** there), then **Reload latest data**.
- **In the full app (docker compose),** the button runs the refresh on the backend
  directly: either everything, or just the fast day-trading update.

One-time setup: the workflow must be on `master` (GitHub only runs schedules from the
default branch), and Settings → Pages → Source must be **GitHub Actions**. For AI
commentary on the website, add a repository secret `ANTHROPIC_API_KEY`. GitHub pauses
schedules in public repos after 60 days without commits; re-enable them on the Actions tab.

Build the static site locally: `python -m backend.pipeline && scripts/build_static_site.sh`
(output in `site/`).

## Project layout

```
backend/
  data/        providers (yfinance; Kite/Upstox pluggable), SQLite store, updater, cleaning
  indicators/  EMA, SMA, RSI, ATR, MACD, Bollinger, IBS, Supertrend, volume, RS (TradingView conventions)
  strategies/  one file per strategy + framework, filters, runner
  backtest/    engine (fills/exits), metrics, portfolio, reports, walk-forward, Monte Carlo
  stats/       historical hit rate
  ml/          phase 2 probability model (LightGBM + isotonic, walk-forward)
  llm/         optional AI commentary (Claude API)
  api/         FastAPI app + scheduler
  picks.py     top-picks scoring      pipeline.py  daily job      snapshot.py  market data
frontend/      React + Vite + TypeScript + Tailwind, lightweight-charts, Recharts
tests/         offline unit tests (pytest); `pytest -m network` adds a live Yahoo check
```

## Data notes

- Prices are split/bonus-adjusted (as Yahoo serves them). Missing days are never filled.
- Unadjusted bonuses in Yahoo's data (e.g. MOTILALOFS's 3:1 in Jan 2024) are detected
  and back-adjusted when the gap matches a standard ratio and the close confirms it;
  wrong-scale bars (Muhurat sessions) are dropped. Other moves over 50% (demergers,
  relistings) are recorded as anomalies, and signals and trades spanning them are skipped.
- Only completed sessions are stored (after 16:00 IST). Symbols with no new bar for 21
  days are marked inactive.
- Earnings dates and news come from yfinance on a best-effort basis; when missing they
  are shown as unknown.

