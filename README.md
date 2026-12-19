# Swing Scanner & Backtester (NSE India)

Daily swing-trading scanner + backtester for NSE stocks. **Educational use only, not
investment advice. Past performance does not guarantee future results.**

Build plan and design decisions: [docs/PLAN.md](docs/PLAN.md). Status: **step 2 of 9
(data layer + indicators)**. The full README (daily usage, adding a strategy, reading the
stats) comes in step 8.

## Setup (backend, so far)

```bash
pip install -e ".[dev]"            # Python 3.11+
cp .env.example .env               # optional; defaults work
python -m backend.data.cli refresh-universes    # NSE Nifty 50/100/200/500 lists + sectors
python -m backend.data.cli update --universe nifty500   # first run: 10y history, ~2 min
python -m backend.data.cli status
pytest                             # unit tests (offline)
pytest -m network                  # live Yahoo smoke test
```

Run `update` again any time; it only fetches recent days (plus a 10-day overlap used to
detect revised history). Other options: `--universe nifty50|nifty100|nifty200|watchlist`
or `--symbols RELIANCE,TCS`. Edit `data/universes/watchlist.csv` for a custom list.

## Data notes

- Prices are split/bonus-adjusted (as Yahoo serves them, matching charting platforms).
  Missing days are never forward-filled.
- Yahoo sometimes misses a split/bonus adjustment, e.g. MOTILALOFS's 3:1 bonus in
  Jan 2024 shows as a 75% "crash". When an overnight gap matches a standard split/bonus
  ratio *and* the day's close confirms it, the earlier history is back-adjusted
  automatically. Bars served on the wrong scale for one or two sessions (Yahoo's Muhurat
  trading bars) are dropped.
- Other moves larger than 50% (demergers like VEDL's in 2026, relistings, real crashes)
  are kept and stored in the `price_anomalies` table. From step 3 on, signals and trades
  that span them are excluded.
- A symbol with no new bar for 21 days is marked inactive (delisted or suspended). Its
  history is kept, and it is reactivated if data reappears.

## Strategies so far

Strategies live in `backend/strategies/`, one file each, and are discovered automatically.
Parameters are in `config.yaml` under `strategies:`.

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

All 16 have scanners and tests; backtests come in step 5. Each test compares the
strategy run day by day on truncated data with an independent vectorised version of its
rule, so a rule that peeks at future bars or drifts from its description fails.

```bash
python -m backend.strategies.runner                         # all strategies, Nifty 500
python -m backend.strategies.runner --strategy darvas_box --universe nifty50
```

Each setup comes with entry trigger, stop, targets and position size (capital and risk %
from `config.yaml` → `sizing`).

## Website and automatic refresh

The snapshot is published at https://sathvik0.github.io/techgig_h2/ and rebuilt by
`.github/workflows/refresh-site.yml`:

- every weekday at 16:35 IST (after the NSE close; GitHub may start it a few minutes late)
- on demand: GitHub → Actions → "Refresh site" → Run workflow
- whenever code or config changes on `master`

One-time setup: the workflow must be on `master` (GitHub only runs schedules from the
default branch), and Settings → Pages → Source must be **GitHub Actions**. GitHub pauses
schedules in public repos after 60 days with no commits; re-enable them on the Actions tab.

## Static snapshot (GitHub Pages)

`docs/index.html` is a read-only snapshot of the data layer (market regime, Nifty 500
indicator table, sector breadth, data quality). Rebuild it after an update:

```bash
python -m backend.data.cli update --universe nifty500
python scripts/build_site.py
```

Only completed sessions are stored: before 16:00 IST the day's bar is still forming, so
the updater stops at the previous trading day.
