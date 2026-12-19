import { Link } from "react-router-dom";
import type { StrategyCard } from "../api";
import EquityChart from "../components/EquityChart";
import { CATEGORY_LABEL, Loading, num, pct, signed, tone, useData } from "../lib";

export default function Strategies() {
  const { data, error } = useData<{ strategies: StrategyCard[] }>("strategies");
  if (!data) return <Loading error={error} />;
  const ranked = [...data.strategies].sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99));
  return (
    <div className="space-y-3">
      <h1 className="text-xl font-semibold">Strategies</h1>
      <p className="muted text-xs">Ranked by backtest expectancy (average R per trade after costs), then profit factor: never by win rate.
        Nifty 500, about 10 years, 0.2% round-trip costs plus slippage. Survivorship bias: today's index members are used for the past, which flatters results.</p>
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {ranked.map((s) => {
          const b = s.backtest;
          return (
            <Link key={s.key} to={`/strategies/${s.key}`} className="card block hover:border-indigo-400">
              <div className="flex items-start justify-between gap-2">
                <div>
                  <div className="font-semibold"><span className="muted">{s.number}.</span> {s.name}</div>
                  <div className="muted text-xs">{CATEGORY_LABEL[s.category]} · {s.signals_today} signal{s.signals_today === 1 ? "" : "s"} today</div>
                </div>
                {s.rank && <span className="chip">#{s.rank}</span>}
              </div>
              <p className="muted mt-1 line-clamp-2 text-xs">{s.description}</p>
              {b ? (
                <>
                  <div className="mt-2 grid grid-cols-4 gap-1 text-center text-xs">
                    <div><div className="muted">Win</div><b>{pct(b.win_rate, 0)}</b></div>
                    <div><div className="muted">Exp.</div><b className={tone(b.expectancy_r)}>{signed(b.expectancy_r)}R</b></div>
                    <div><div className="muted">PF</div><b>{num(b.profit_factor)}</b></div>
                    <div><div className="muted">Max DD</div><b className="neg">{pct(b.max_drawdown_pct, 0)}</b></div>
                  </div>
                  <EquityChart data={s.equity_curve} height={70} compact />
                  <div className="muted flex justify-between text-[11px]"><span>{b.trades.toLocaleString("en-IN")} trades · CAGR {pct(b.cagr_pct, 1)}</span>
                    <span className={tone(b.oos_expectancy_r)}>OOS {signed(b.oos_expectancy_r)}R</span></div>
                  {s.monte_carlo && <div className="muted text-[11px]">Monte Carlo year: median <span className={tone(s.monte_carlo.ret_p50)}>{pct(s.monte_carlo.ret_p50, 0, true)}</span>, 1 in 20 <span className={tone(s.monte_carlo.ret_p5)}>{pct(s.monte_carlo.ret_p5, 0, true)}</span> · losing year {pct(s.monte_carlo.prob_losing_year_pct, 0)}</div>}
                  {b.oos_flag && <div className="mt-1 text-[11px] text-amber-600 dark:text-amber-400">⚠ {b.oos_flag}</div>}
                </>
              ) : <div className="muted mt-2 text-xs">Not backtested yet.</div>}
            </Link>
          );
        })}
      </div>
    </div>
  );
}
