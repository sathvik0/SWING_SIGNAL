# Swing Scanner & Backtester (NSE India)

Scans the Nifty 500 every trading day for swing setups across 23 strategies, gives exact
entry / stop / target levels and position sizes, backtests every strategy on ~10 years of
data, shows how often similar past signals worked, and ranks the day's best candidates.

**Educational use only, not investment advice. Past performance does not guarantee
future results.**

- Website (read-only daily snapshot): https://sathvik0.github.io/swing_signal/
- Design and decisions: [docs/PLAN.md](docs/PLAN.md)

## On a Windows PC: refresh.bat

1. Install Python 3.11 or newer from https://www.python.org/downloads/ and tick
   **Add python.exe to PATH**.
2. On GitHub choose **Code → Download ZIP** and unzip it (or `git clone` the repository).
3. Double-click **`refresh.bat`**.

It installs what it needs, updates prices and futures data, runs the scan and opens the site
at http://localhost:8000. The first run downloads 10 years of prices and tests every strategy,
which can take 30 minutes or more; after that a refresh takes a few minutes (longer about once
a week, when the strategies are tested again). While the window is open, day trading updates
every 5 minutes in market hours and the Refresh buttons on the page need no GitHub token.
Close the window to stop.

- `refresh.bat --history` also loads the full 10-year futures history (over an hour, once).
  It is only needed to re-run the futures backtests; their results come with the download.
- To get a newer version, download the ZIP again and unzip it over the old folder. Your data
  is kept in `data\`.
- This updates your PC only, not the website. On Mac or Linux:
  `pip install -e ".[ml,llm]" && python scripts/local_app.py`.

## Quick start with Docker (full app)

```bash
docker compose up --build        # then open http://localhost:8000
```

The first start downloads 10 years of Nifty 500 prices and backtests every strategy
(about 15 minutes; follow it with `docker compose logs -f`). After that the scan runs by
itself every weekday at 16:30 IST, and day trading updates every 5 minutes in market hours.
The **Refresh** buttons at the top of every page do the same on demand. Data lives in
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

The bar at the top of every page shows, separately for **Swing** and **Day trading**: a
status, when it was last refreshed, how recent its prices are, and a **Refresh** button.

| Page | What it's for |
|---|---|
| **Today** | Is the market good for buying, up to 5 swing ideas, up to 3 day-trading ideas. Start here. |
| **Swing** | The 10 best ideas, then every signal with filters. |
| **Day trading** | The best right now, then all 11 setups by type (breakout, trend/VWAP, reversal). |
| **Strategies** | All 23 swing strategies and 11 day-trading setups with their test results. |
| **More** | Settings (capital and risk), market details, data coverage, the ML model, the backtest lab. |

Every idea is a card: buy or sell short, Entry, SL, Target, quantity, and what to do in one
sentence. **Details** has the rule, the backtest and the warnings. Results are shown as money
per ₹1,000 risked (0.12R = +₹120).

Swing entries are for the **next session**: "only if it rises above" is a buy-stop, "at the
open" means the next open. Mean-reversion Target 1 is today's estimate of where the
rule-based exit would trigger. Swing and day-trading levels for the same stock are unrelated.

## Day trading section

Eleven intraday setups on the Nifty 100. Entries from 09:45 to 13:30, out by 15:15.

**Paper trade it. The backtest does not show a dependable edge.** Free 5-minute data covers
only about 60 days. For 28 Sep – 22 Dec 2026, after 0.1% costs, trades that went with the
Nifty and the stock's sector:

| Type | Setup | Trades | Won | Average per trade | Verdict |
|---|---|---|---|---|---|
| Breakout | Opening-range breakout (after an NR7 or inside day) | 104 | 53% | +0.195R | Best so far, not proven |
| Breakout | Previous-day high/low breakout | 193 | 48% | +0.032R | No clear edge |
| Breakout | First-hour breakout | 556 | 48% | +0.046R | No clear edge |
| Breakout | Gap and go | 24 | 29% | −0.189R | Too few trades |
| Trend / VWAP | Narrow-CPR trend day | 95 | 50% | +0.083R | No clear edge |
| Trend / VWAP | VWAP pullback | 198 | 33% | −0.217R | Lost money |
| Trend / VWAP | 5-minute Supertrend flip | 408 | 47% | −0.001R | Lost money |
| Reversal | VWAP stretch reversal | 18 | 28% | −0.194R | Too few trades |
| Reversal | Failed opening breakout | 379 | 34% | −0.233R | Lost money |
| Reversal | Liquidity sweep (yesterday's high/low) | 192 | 42% | −0.115R | Lost money |
| Reversal | Gap fill | 0 | – | – | Too few trades |

Together: 2,167 trades, −0.047R. Against the market it was worse. Even the opening-range
breakout made only +0.001R on the average *day*, and most of its gain came in the first half.

The full rules are on the page and in `backend/intraday_setups.py`. They were fixed before
the results were seen; don't tune them on these 60 days.

**Verdicts** (`verdict` in `backend/intraday.py`). "Best so far" needs at least 30 trades on
15 days, an average of +0.03R, a positive average day, and a profit in both halves.

**Best right now** lists at most 3 ideas. The setup's verdict must be "best so far", the Nifty
and the sector must both be moving the trade's way, and it must still be possible to enter.
Often nothing passes.

**What the labels mean:** *Wait* (not at the entry yet), *Can enter now*, *In progress*
(triggered, too late to join), *Target hit*, *SL hit*, *Closed 3:15 PM*, *Missed* (moved more
than 0.25R past the entry, or jumped over it) and *Never triggered*.

**Delays.** Yahoo prices can be a few minutes late. Check the live price with your broker.

By hand: `python -m backend.intraday [plan|morning|auto]`.

## Alerts on your phone

Alerts cover day-trading ideas that pass every check: a new idea, entry reached, target hit,
SL hit, and the 15:15 exit.

- **On this device:** tick **Alerts on this device** under the bar at the top. They only work
  while the site is open and being refreshed.
- **Telegram:**
  1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token it gives you.
  2. Send your new bot any message. Then open
     `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy the number after `"chat":{"id":`.
  3. Full app: put `TELEGRAM_BOT_TOKEN=...` and `TELEGRAM_CHAT_ID=...` in `.env` and restart.
     Website: add both as repository secrets (Settings → Secrets and variables → Actions).

For timely alerts, run the full app (`docker compose up`) on a computer or small server that
is on from 09:15 to 15:30 IST; it checks every 5 minutes. The website only sends alerts when
a refresh runs.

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
|   |   |   | 19 | `liquidity_sweep` | trend |
|   |   |   | 20 | `squeeze_oi` | futures, long and short |
|   |   |   | 21 | `oi_breakout` | futures, long and short |
|   |   |   | 22 | `delivery_spike` | futures, long only |
|   |   |   | 23 | `squeeze_delivery` | futures, long only |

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

**19. Liquidity sweep**: above the 200 DMA, price dips below a 20-day low that is at least 5
days old (setting off the stops there) and closes back above it, in the upper half of the
day's range. Buy-stop above that day's high, stop just below the dip. Over 2016–2026: 1,471
trades, 40% won, +0.09R per trade, third best of 19 by expectancy. Its edge has faded:
+0.18R in the first 70% of the period, −0.03R in the last 30%.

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

## F&O and delivery data

Futures prices and open interest, delivery %, the F&O ban list, corporate actions and board
meetings come from NSE's own daily files. The futures strategies below use it.

```bash
python -m backend.data.fno_cli update                  # everything missing, newest day first
python -m backend.data.fno_cli update --budget-min 30  # stop after 30 minutes, resume next time
python -m backend.data.fno_cli status                  # what is loaded, where the gaps are
python -m backend.data.fno_cli import my-folder        # NSE files downloaded by hand
```

The first full load is about 10,000 small files at 3 a second: a little over an hour, and
about 480 MB in the database.
**More → Data coverage** shows progress and every gap by date and source.

- **Timing.** NSE publishes futures data around 19:30 IST and delivery data around 23:55, so
  a run at 00:30 IST (Tue–Sat) picks up the finished day.
- **Universe.** "F&O stocks" can be chosen in Settings and is today's list. For any past day,
  `FnoStore.members(day)` gives the stocks in F&O that day, including ones since delisted.
- **Open interest** is in shares, over all live expiries. The daily change leaves out
  contracts that expired the day before on both sides, so expiry and rollover don't look like
  falling OI. It is blank after a missing day and on demerger days.
- **Splits and bonuses** adjust prices, volume and OI only when the price move confirms them.
  NSE's notices sometimes omit one (Shriram Finance, Jan 2025); those are found from the price
  and open interest together, and listed on the coverage page.
- **Lot sizes** are printed in the files from July 2024. Before that they are worked out from
  traded value and open interest, and left blank if more than one size would fit.
- **Weekend sessions** (Diwali, Budget day, drills) are found by asking NSE about every
  weekend day once.
- **Holidays.** NSE sometimes puts the previous day's file up again under a holiday's name.
  Every file's own date is checked, so a day is never counted twice. The cash price file has no
  date inside, so it is compared with that day's futures prices (NSE's file for 2 Jan 2018
  holds 2019 prices; the older price file is used instead).

Settings are under `fno:` in `config.yaml`. `backtest_capital` (₹50 lakh) is for futures
backtests only; everything else uses `sizing.capital`.

## Website and automatic refresh

`.github/workflows/refresh-site.yml` runs the pipeline on GitHub Actions and publishes the
read-only site to GitHub Pages. It is scheduled for 09:35 and 16:35 IST on weekdays and 00:30
IST Tuesday to Saturday (F&O and delivery files), but
**GitHub often starts scheduled runs hours late** (7 and 9 hours on 21 and 22 Dec 2026). Use
the Refresh buttons when you need current data.

| Button | Workflow scope | What it updates | Time |
|---|---|---|---|
| **Swing → Refresh** | `all` | Daily prices, swing scan, top picks and day trading | 5–10 minutes |
| **Day trading → Refresh** | `day` | 5-minute prices and day trading; the last swing scan is kept | about 3–4 minutes |

A third scope, `fno`, is a full refresh that also downloads the whole F&O history (up to 2.5
hours, needed once: Actions → Refresh site → Run workflow → scope `fno`). Without it the
history still fills in over a few nights.

A `day` run reuses the swing snapshot from the Actions cache; with no cache it does a full
run. New data appears on the open page by itself.

While a refresh runs, the bar at the top shows the time so far and the current step, however
it was started (this device, another one, the schedule, or a merge). It also says when the
latest refresh failed. Without a token this updates about every 90 seconds.

**One-tap refresh, once per device:**
1. Create a [fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new).
   Under **Repository access**, choose only this repository; under **Permissions**, set
   **Actions** to **Read and write**, and nothing else.
2. Tap Refresh on the site and paste it. It's stored only in that browser (localStorage),
   never in the site or the repo. Remove it there, or revoke it on GitHub, at any time.

With a token you can also tick **Keep day trading fresh** (a refresh about every 10 minutes
in market hours while the page is open). Without one, the panel links to the job on GitHub.
In the full app, the buttons run on the backend directly and need no token.

One-time setup: the workflow must be on `master` (GitHub only runs schedules from the
default branch), and Settings → Pages → Source must be **GitHub Actions**. For AI
commentary on the website, add a repository secret `ANTHROPIC_API_KEY`. GitHub pauses
schedules in public repos after 60 days without commits; re-enable them on the Actions tab.

Build the static site locally: `python -m backend.pipeline && scripts/build_static_site.sh`
(output in `site/`).

## Futures strategies (long and short)

**20. Squeeze + open interest** looks for F&O stocks leaving a quiet spell: Bollinger band
width in the lowest 10% of 126 days within the 5 sessions before, then a close outside the
band on 2x volume with futures open interest up 3%. Above the upper band is a buy, below the
lower band a short. Strategy 6 (Bollinger squeeze) is unchanged, for comparison.

**21. Open interest breakout** takes a close beyond the high or low of the 20 days before, on a
day the price moved at least 0.5% and open interest rose at least 1%.

**22. Delivery spike** (buys only) needs delivery % at least 2x its 20-day average, volume above
average and a close in the top 25% of the day's range.

**23. Squeeze + delivery** (buys only) is strategy 20's buy with delivery % at least 2x normal.

**Swing → Futures** also has two lists that are not signals:

- **Squeeze watchlist:** stocks that are quiet enough for strategy 20 but have not triggered.
- **OI buildup:** every F&O stock with its tag for the day. Long buildup is price up and OI up,
  short buildup price down and OI up, short covering price up and OI down, long unwinding both
  down. A price move under 0.5% or an OI change under 1% is neutral (`fno.tags`).

### Supertrend list

**Swing → Supertrend** shows the daily Supertrend (10, 3) of every stock: green or red, the
line, and how many days it has been that colour. The line is also on every stock chart. Buy
signals come only from strategy 18, on the day a stock turns green above its 200-day average.
Both use the settings under `strategies.supertrend` in `config.yaml`.

### Open interest and delivery on the share strategies

Every share signal on an F&O stock shows that day's OI tag and delivery against its 20-day
average. **Swing → All signals** can filter by both. NSE publishes the figures late in the
evening, so after an afternoon refresh they still read "not out yet".

`python -m backend.backtest.confirm` runs all 19 share strategies with and without four fixed
filters, on the same F&O stocks and dates, using NSE's own prices (about 3 minutes; needs the
futures history). Results are in `data/fno_backtest/confirm.json` and on **Strategies → OI and
delivery filters**. Signals after 2024 are locked for the final test.

| Filter | Helped | Made worse | No clear difference | Too few trades |
|---|---|---|---|---|
| Long buildup | 1 | 2 | 7 | 9 |
| Not short buildup | 6 | 0 | 12 | 1 |
| Higher delivery | 1 | 1 | 15 | 2 |
| Long buildup + higher delivery | 0 | 2 | 4 | 13 |

"Helped" means better in 2017–2022 and in 2023–2024, at least 100 trades in each, and a 95%
range above zero for the two together. The gains from "not short buildup" are small (0.007R to
0.035R per trade), and the strategies it helps often pick the same stocks on the same days, so
they are not six separate proofs. 51 comparisons had enough trades: about one could look
helpful by luck.

```bash
python -m backend.data.fno_cli update          # the data, once
python -m backend.backtest.fno_report          # test every futures strategy, about 70 s
python -m backend.pipeline                     # daily run: signals, reports, website data
```

Signals are on **Swing → Futures**, results on **Strategies** (20 to 23).

- **Test set-up.** Real futures prices, the stocks that were in F&O on each day, entry at the
  next open, stop 1.5x ATR(14), four exits: 5 days, 10 days (both with a 2R target), and 30
  days trailing the 20 EMA or 3x ATR. If stop and target fall on one bar, the stop counts; a
  gap past the stop fills at the open. Contracts roll 2 sessions before expiry.
- **Costs.** `backend/backtest/charges.yaml` holds dated STT, stamp duty, exchange, SEBI and
  GST rates. Slippage is 0.05% per order. Brokerage of ₹20 per order is an assumption.
- **Account.** `fno.futures` in `config.yaml`: ₹50 lakh for these tests only, 1% risk, 10 open
  trades, 3x exposure. If one lot risks more than 1%, the trade is skipped and counted.
- **Periods.** 2017–2022 for tuning, 2023–2024 for validation. **2025 onwards is locked** for
  one final test: the report refuses to load it. Every setting tried is recorded in
  `data/fno_backtest/settings_log.json`.
- **Results so far: nothing proven.** Average per trade after costs, 10-day exit:

  | | 2017–2022 | 2023–2024 |
  |---|---|---|
  | 20. Squeeze + open interest | +0.075R (917 trades) | −0.105R (373) |
  | 21. Open interest breakout | −0.002R (8,565) | −0.032R (3,249) |
  | 22. Delivery spike | +0.162R (134) | +0.342R (19, insufficient evidence) |
  | 23. Squeeze + delivery | +0.234R (6, insufficient evidence) | no trades |

- The reports in `data/fno_backtest/` are committed, because GitHub may not have the full
  history. After changing a rule, a charge or a setting, run the report again and commit it;
  a test fails if they don't match.

## Project layout

```
backend/
  data/        providers (yfinance; Kite/Upstox pluggable), SQLite store, updater, cleaning,
               NSE daily files (nse_archive, fno_store, fno_updater), coverage
  indicators/  EMA, SMA, RSI, ATR, MACD, Bollinger, IBS, Supertrend, volume, RS (TradingView conventions)
  strategies/  one file per strategy + framework, filters, runner
  backtest/    engine (fills/exits), metrics, portfolio, reports, walk-forward, Monte Carlo;
               futures (lots, rollover, charges.yaml) and fno_report for the futures strategies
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

