# Swing Scanner & Backtester (NSE) — Build Plan

Status: **All steps built** (data, 16 strategies, backtests with walk-forward and regime/year breakdowns, Monte Carlo, hit rates, top picks, optional AI commentary, web app, Docker, daily GitHub Pages refresh, phase 2 LightGBM model). See the README for usage.

Educational use only. Not investment advice.

---

## 1. Folder structure

```
techgig_h2/
├── pyproject.toml            # backend package + extras: dev, llm, ml
├── config.yaml               # every tunable: filters, strategy params, exits, costs, schedule
├── .env.example              # ANTHROPIC_API_KEY, DATABASE_URL, LOG_LEVEL, FEATURE_ML
├── docker-compose.yml        # api + web (+ optional postgres profile)
├── data/
│   ├── universes/            # nifty50.csv, nifty200.csv, nifty500.csv, watchlist.csv
│   │                         #   columns: symbol, name, industry (sector comes from here)
│   └── swing.db              # SQLite (gitignored)
├── backend/
│   ├── core/                 # config loader (pydantic), logging, db engine/session, ORM models
│   ├── data/
│   │   ├── providers/
│   │   │   ├── base.py       # DataProvider ABC: fetch_daily(symbol, start, end) -> DataFrame
│   │   │   ├── yfinance.py   # ".NS" suffix, retries, rate limiter, auto-adjusted prices
│   │   │   └── csv_local.py  # offline/fixture provider (tests, CI, demos)
│   │   ├── universe.py       # load universe CSVs, sector mapping
│   │   ├── store.py          # OHLCV read/write, incremental upsert, gap detection
│   │   └── updater.py        # 10y first load, daily incremental, split re-sync, delisting marks
│   ├── indicators/           # pure functions on pandas Series: ema, sma, rsi, atr, macd,
│   │                         #   bollinger (+%b, bandwidth), ibs, vol_avg, rel_strength,
│   │                         #   rolling high/low, nr7, inside_bar, swing_low
│   ├── strategies/
│   │   ├── base.py           # Strategy ABC, Signal + ExitPlan dataclasses
│   │   ├── registry.py       # auto-discovers every module in this folder
│   │   ├── filters.py        # global filters: min price, min turnover, market filter
│   │   ├── exits.py          # shared exit plans: trend (2R/3R/20EMA trail), MR (rule+time+disaster)
│   │   ├── s01_trend_pullback.py … s16_darvas_box.py   # one file per strategy
│   ├── sizing.py             # qty, capital needed, risk ₹, risk %, R:R, 20% cap
│   ├── backtest/
│   │   ├── engine.py         # event-driven daily loop, per-trade state machine
│   │   ├── fills.py          # trigger/gap fill rules, stop gap-through, same-bar conflicts
│   │   ├── portfolio.py      # max concurrent positions, sizing, equity curve
│   │   ├── metrics.py        # all report stats
│   │   ├── walkforward.py    # 70/30 IS vs OOS + degradation flag
│   │   ├── breakdown.py      # by regime, by year, with/without stops
│   │   └── cache.py          # result cache keyed by hash(strategy, params, range, data version)
│   ├── probability/hit_rate.py   # Phase 1 similar-signal hit rate
│   ├── ml/                   # Phase 2 LightGBM (behind FEATURE_ML, built only after your OK)
│   ├── llm/                  # Claude commentary: prompt, JSON schema, daily cache, no-op if no key
│   ├── jobs/                 # scan job, APScheduler 16:30 Asia/Kolkata Mon–Fri
│   └── api/                  # FastAPI app + routers: market, strategies, signals, stocks,
│                             #   backtest, settings, watchlist, jobs
├── frontend/                 # Vite + React + TypeScript + Tailwind
│   └── src/
│       ├── api/              # typed client
│       ├── components/       # CandleChart (lightweight-charts), EquityCurve (Recharts),
│       │                     #   StatsGrid, SignalTable, Disclaimer, AICommentary
│       └── pages/            # Dashboard, Strategies, Signals, StockDetail, BacktestLab,
│                             #   Watchlist, Settings
├── tests/
│   ├── fixtures/             # synthetic series builders with known signals
│   ├── test_indicators.py
│   ├── strategies/test_sXX_*.py
│   ├── test_backtest_fills.py, test_metrics.py, test_walkforward.py
│   └── test_lookahead.py     # see §5
└── docs/PLAN.md, README.md
```

`script1.py` (the 2019 file already in the repo) is not part of this; I leave it where it is unless you say otherwise.

## 2. Data layer

- **DB tables:** `symbols` (symbol, name, industry, universes, active, last_seen), `prices` (symbol, date, o/h/l/c adjusted, raw close, volume; PK symbol+date), `index_prices` (^NSEI), `signals` (each daily scan output, JSON features), `backtest_runs` + `backtest_trades`, `llm_cache`, `settings`, `watchlist`.
  SQLAlchemy 2.0 throughout, so a `DATABASE_URL` switch moves it to Postgres. Schema changes go through Alembic.
- **Adjusted prices:** fetch with `auto_adjust=True` and keep the raw close as well. On each update, compare the new adjustment factor with the stored one; if it changed (a split or bonus), re-download that symbol's full history.
- **Missing days / delisted:** no forward-fill of prices. Holidays simply have no bar. A symbol with no data for 15 trading days is marked inactive and kept for history. Failed downloads are logged and retried with backoff; a run summary lists the failures.
- **Rate limiting:** a token bucket (about 2 requests/s by default) plus batched `yf.download` calls.
- **Universe + sector:** NSE's index constituent CSVs (`ind_nifty500list.csv` and the others) include an *Industry* column, which gives the sector mapping without extra calls. A refresh script downloads them.

## 3. Strategy framework

```python
class Strategy(ABC):
    name: str; category: Literal["trend", "mean_reversion"]; description: str
    params: dict                      # defaults, overridden by config.yaml
    def scan(self, df: pd.DataFrame, ctx: ScanContext) -> Signal | None
    def exit_plan(self) -> ExitPlan   # defaults by category; a strategy may override
```

`df` holds data up to and including the signal day only. `ctx` carries the Nifty series, regime and RS ranks, all truncated to the same date. Adding a strategy means adding one file. The registry picks it up, and the API and UI list it automatically.

### Execution conventions to confirm

| Topic | Proposed default |
|---|---|
| Trend entry | Buy-stop at `entry_trigger`, valid **1 day** (T+1). Fill at trigger, or at the open if T+1 gaps above it. Not triggered → cancelled. |
| MR entry | Market-on-open on T+1 (these setups buy weakness, so a buy-stop would defeat them). #15 is the exception: it enters at the close on the gap day, because the signal *is* the intraday reclaim. |
| Stop vs target on the same bar | Assume the **stop was hit first** (conservative). |
| Rule-based exits (close > 5 DMA, etc.) | Evaluated at close T, executed at the T+1 open. |
| "Tighter of swing low or 1.5×ATR" | The higher of the two stop levels. Swing low = lowest low of the last 10 bars (configurable). |
| 20 EMA trail (2nd half) | Exit at the next open after a close below the 20 EMA. |
| #13 "liquid large caps" | Nifty 100 members, or 20-day turnover ≥ ₹50 Cr (configurable). |
| #16 Darvas Box | Added on request. Top = highest high of the last 60 bars, held 3 days; bottom = lowest low after it, held 3 days. Top within 3% of the 52-week high, close > 200 DMA, depth 3–15%. Buy-stop 0.1% above the top, re-issued daily while the box is intact; stop 0.1% below the bottom (Darvas's own stop; `tighter_atr` mode applies the 1.5×ATR rule instead). 50% off at 2R, rest trails each new box bottom or exits at 3R. |
| #5 RSI(2) | Listed as trend but has its own exit (close > 5 DMA). It overrides the trend exit plan, with the disaster stop kept. |

## 4. Position sizing

`qty = floor((capital × risk%) / (entry − stop))`, then capped so that `qty × entry ≤ 20% × capital`. The output shows qty, capital required, risk ₹, actual risk %, and R:R to T1/T2. It also flags when the cap shrank the position.

## 5. Backtest engine

- **No lookahead, enforced two ways:**
  1. The engine calls `scan(df.iloc[:t+1])` through a truncating view, so a strategy cannot see future rows.
  2. `test_lookahead.py` runs every strategy on a series, then randomises all bars after T and checks that every signal and trade up to T is identical. The same test also compares a full-series vectorised scan with a bar-by-bar scan.
- **Two report levels:**
  - **Trade-level:** every signal is taken. This gives the clean strategy stats: win rate, avg R, expectancy, PF, holding days.
  - **Portfolio-level:** capital, risk %, max concurrent positions. When more signals arrive than open slots, they are prioritised by RS rank (configurable). This gives the equity curve, CAGR and max drawdown.
- **Costs:** 0.2% round trip plus slippage bps on each fill, both configurable.
- **Walk-forward:** IS = first 70% of the date range, OOS = last 30%. A strategy is flagged when OOS expectancy falls more than 50% below IS, or OOS PF drops below 1.0 while IS PF is above 1.2 (thresholds in config).
- **Breakdowns:** by regime (Nifty above or below its 200 DMA), by calendar year, and with/without stops for mean-reversion strategies.
- **Ranking:** by expectancy (in R), then profit factor. Win rate is shown but never used for ranking.
- **Cache:** keyed by params plus a data version (the max date and row count). It recomputes weekly or on demand.

## 6. Signal probability (Phase 1)

Each historical signal from the trade-level backtest stores its features: RSI, ATR%, volume ratio, % distance from the 200 DMA, and regime. Each feature is bucketed into terciles fitted on that strategy's own history.

For a new signal, the matching sample is past signals from the same strategy, in the same buckets and the same regime, **dated before the signal**. The shown figure is the % that hit T1 before the stop, together with n. If n < 50, the least informative feature is dropped and the match is retried. Which features were matched is shown. If n is still below 50, the hit rate is hidden.

## 7. LLM commentary

- Input is the JSON of computed signals, backtest stats and hit rates. Output is structured JSON: a summary per signal, risk flags, and a ranked top-10 list with reasons. The model computes no numbers. Any number in its output must also appear in the input, and the response is validated against that.
- **Earnings within 7 days and recent news** come from yfinance's calendar and news (best effort; NSE coverage is patchy). They are passed in as data. When missing, the flag reads "earnings date unknown" rather than being guessed. Sector weakness is computed from sector RS in code, not by the LLM.
- Optional: without `ANTHROPIC_API_KEY` the panel shows "AI commentary disabled". Responses are cached per day per input hash. The output is labelled **AI commentary** throughout the UI.

## 8. UI

The pages are those listed in the brief. Mobile-first layout: tables collapse to cards under `md`, and the chart is full-width. The disclaimer sits in a sticky footer on every page. Settings are stored in the DB and seeded from config.yaml.

## 9. Engineering

pytest (+ hypothesis for indicator invariants), ruff, mypy on the backend. Frontend uses vitest for the sizing and formatting utils. Logging is structured, with a log file per job run. docker-compose runs `api` (uvicorn) and `web` (nginx serving the built SPA, proxying `/api`), with SQLite on a named volume.

## 10. Known limitations to state up front

1. **Survivorship bias.** The universe is *today's* Nifty 500, and there is no free source for historical constituents. Backtests will look better than reality, most of all for breakout and momentum strategies. The reports carry a banner saying so.
2. **yfinance quality.** It is unofficial, occasionally misses NSE bars or has bad adjustments, and gets rate-limited. The DataProvider interface lets you swap to Kite or Upstox later.
3. **Look-alike intraday logic on daily bars.** #15 (gap reclaim) and the gap/trigger fill rules are approximations from OHLC data.
