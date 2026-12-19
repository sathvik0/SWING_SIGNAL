# 17. Claude_Strategy: leader pullback

Educational only, not investment advice. Past performance does not guarantee future results.

## Rules

| | |
|---|---|
| Market | Nifty 50 above its 200 DMA |
| Trend | Close ≥ 15% above the 200 DMA, and 50 DMA above 200 DMA |
| Leadership | 6-month relative strength vs Nifty in the top 40% of the Nifty 500 (RS rank ≥ 60) |
| Volatility | ATR(14) ≥ 3% of price |
| Trigger | RSI(2) today + RSI(2) yesterday < 20 (sharp 2–3 day dip) |
| Entry | Next day's open |
| Exit | First close above the 5 DMA (filled next open); time stop 10 days; disaster stop 3× ATR |

All thresholds are in `config.yaml` under `strategies.claude_strategy`.

## How it was designed

1. **What the 16 existing backtests showed** (179,518 trades, 2016–2026):
   - Trend and breakout strategies had the biggest full-period results, but most lost
     their edge after 2023 (out-of-sample flag on 9 of 16 strategies).
   - Mean reversion held up better, and across *every* mean-reversion strategy, in both
     halves of the data, results improved the further the stock was above its 200 DMA,
     the more volatile it was (ATR%), and, more weakly, the higher its relative strength.
     Quiet stocks (ATR < 2%) close to their 200 DMA lost money.
   - The ML model (phase 2) confirmed that indicator values add little *within* a
     strategy, so the design uses a few broad, economically sensible filters rather
     than many fine-tuned ones.
2. **The idea**: dips in stocks that are already leaders get bought back quickly; dips in
   laggards often keep going. Buy only the leaders' dips, only in a healthy market, and
   leave on the first bounce.
3. **Parameter choice on 2016-12 → 2023-12 only** (the in-sample 70%): a grid of 54
   variants (distance from 200 DMA 10/15/20%, ATR 2.5/3/3.5%, RS rank 0/60/80, cumulative
   RSI 20/35). All 54 were profitable in-sample (profit factor 1.50–2.02, max drawdown
   −8% to −20%), so the edge does not depend on one setting. The chosen variant is from the
   middle of the stable region, not the top row.
4. **One test on 2023-12 → 2026-12** (out-of-sample 30%), not used for any choice.

## Results (Nifty 500, costs 0.2% + slippage, ₹10 lakh, 1% risk, max 10 positions)

| | Full period | In-sample 2016–23 | Out-of-sample 2023–26 |
|---|---|---|---|
| Trades | 3,294 | 2,138 | 1,156 |
| Win rate | 69.0% | 70.5% | 66.1% |
| Avg return per trade | +1.04% | +1.19% | +0.76% |
| Profit factor | **1.70** | 1.86 | 1.46 |
| Portfolio CAGR | 8.3% | 12.2% | −0.5% |
| Max drawdown | **−13.3%** | −11.0% | −13.2% |

Compared with strategies 1–16 over the full period it has the **highest profit factor**
(next best 1.41), the **best return per unit of drawdown** (CAGR ÷ max DD 0.62; Darvas
0.38, 52-week-high momentum 0.33), the second-highest win rate and the second-lowest
drawdown. Monte Carlo: median year +9%, 1-in-20 bad year −6%, chance of a losing year
16% (the lowest of all 17). Its raw CAGR (8.3%) is fourth, behind Darvas (10.3%) and
52-week-high momentum (9.5%), which carry drawdowns twice as deep.

## What did not hold up, honestly

- **Out of sample the edge shrank** (profit factor 1.86 → 1.46), as it did for every
  strategy. Per trade it is still the second-best of all 17 strategies out of sample.
- **The out-of-sample portfolio was flat (−0.5% a year)** even though the trades averaged
  +0.76%. Cause: on sell-off days the strategy fires on many stocks at once (up to 45 in
  one day), the 10 portfolio slots fill with those correlated dips, and the trades the
  portfolio actually took averaged only +0.08%. This is a portfolio-construction issue
  shared by every mean-reversion strategy (Bollinger %b shows the same gap). Limiting new
  entries per day or ranking same-day signals differently could help; it has not been
  tested, and testing it on the out-of-sample years would no longer be a fair test.
- 2025 (mid/small-cap correction) was flat for the strategy.
- Results without the disaster stop were better (profit factor 2.06), as is common for
  mean reversion; the stop is kept because it caps the damage of a single collapse.
- Survivorship bias (today's Nifty 500 used for the past) flatters all results.
