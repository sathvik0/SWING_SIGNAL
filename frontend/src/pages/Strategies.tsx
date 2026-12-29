import { Link, useSearchParams } from "react-router-dom";
import type { Intraday, StrategyCard } from "../api";
import { ConfirmList } from "../components/Confirm";
import EquityChart from "../components/EquityChart";
import { futVerdict, testYears } from "../components/Futures";
import { CATEGORY_LABEL, Loading, VERDICT, num, pct, per1000, tone, useData } from "../lib";

export default function Strategies() {
  const { data, error } = useData<{ strategies: StrategyCard[] }>("strategies");
  const { data: d } = useData<Intraday>("intraday");
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "swing", setTab = (t: string) => setParams({ tab: t });
  if (!data) return <Loading error={error} />;
  const futures = data.strategies.filter((s) => s.market === "futures");
  const ranked = data.strategies.filter((s) => s.market !== "futures").sort((a, b) => (a.rank ?? 99) - (b.rank ?? 99));
  return (
    <div className="space-y-3">
      <h1 className="text-xl font-semibold">Strategies</h1>
      <div className="flex flex-wrap gap-1">
        <button className={`chip ${tab === "swing" ? "chip-on" : ""}`} onClick={() => setTab("swing")}>Swing ({data.strategies.length})</button>
        <button className={`chip ${tab === "day" ? "chip-on" : ""}`} onClick={() => setTab("day")}>Day trading ({d ? Object.keys(d.setups).length : "…"})</button>
        <button className={`chip ${tab === "filters" ? "chip-on" : ""}`} onClick={() => setTab("filters")}>OI and delivery filters</button>
      </div>
      {tab === "filters" && <ConfirmList />}
      {tab === "day" && (d ? <DayList d={d} /> : <Loading />)}
      {tab === "swing" && <>
      {futures.length > 0 && <FuturesList list={futures} />}
      <h2 className="pt-2 font-semibold">Shares, buy only</h2>
      <p className="muted text-sm">Best first, by average result per trade after costs (not by how often they win). About 10 years on today's Nifty 500 stocks, which makes the past look better than it was.</p>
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
                  <p className="mt-2 text-sm"><b className={tone(b.expectancy_r)}>{per1000(b.expectancy_r)}</b></p>
                  <div className="mt-1 grid grid-cols-3 gap-1 text-center text-xs">
                    <div><div className="muted">Won</div><b>{pct(b.win_rate, 0)}</b></div>
                    <div><div className="muted">Per year</div><b className={tone(b.cagr_pct)}>{pct(b.cagr_pct, 1, true)}</b></div>
                    <div><div className="muted">Worst fall</div><b className="neg">{pct(b.max_drawdown_pct, 0)}</b></div>
                  </div>
                  <EquityChart data={s.equity_curve} height={70} compact />
                  <div className="muted flex justify-between text-[11px]"><span>{b.trades.toLocaleString("en-IN")} trades, profit factor {num(b.profit_factor)}</span></div>
                  {s.monte_carlo && <div className="muted text-[11px]">Simulated year: typically {pct(s.monte_carlo.ret_p50, 0, true)}, bad year {pct(s.monte_carlo.ret_p5, 0, true)}, {pct(s.monte_carlo.prob_losing_year_pct, 0)} chance of a loss</div>}
                  <div className={`mt-1 text-xs ${b.oos_flag ? "text-amber-700 dark:text-amber-400" : "muted"}`}>Latest 3 years: {per1000(b.oos_expectancy_r)}{b.oos_flag ? ", much weaker than before" : ""}</div>
                </>
              ) : <div className="muted mt-2 text-xs">Not backtested yet.</div>}
            </Link>
          );
        })}
      </div></>}
    </div>
  );
}

function FuturesList({ list }: { list: StrategyCard[] }) {
  return (
    <section className="space-y-2">
      <h2 className="font-semibold">Futures, buy and sell short</h2>
      <p className="muted text-sm">F&amp;O stocks, tested on real futures prices with a ₹50 lakh account. The latest years are kept back for one final test. Not ranked against the share strategies below, which were tested differently.</p>
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {list.map((s) => {
          const b = s.backtest, v = futVerdict(b);
          return (
            <Link key={s.key} to={`/strategies/${s.key}`} className="card block hover:border-indigo-400">
              <div className="flex items-start justify-between gap-2"><div className="font-semibold"><span className="muted">{s.number}.</span> {s.name}</div>{b && <span className={`shrink-0 ${v.cls}`}>{v.label}</span>}</div>
              <div className="muted text-xs">{s.signals_today} signal{s.signals_today === 1 ? "" : "s"} today</div>
              <p className="muted mt-1 text-xs">{s.description}</p>
              {b ? <>
                <div className="mt-2 text-sm">{testYears(b)[0]}: <b className={tone(b.is_expectancy_r)}>{per1000(b.is_expectancy_r)}</b></div>
                <div className="text-sm">{testYears(b)[1]}: <b className={tone(b.oos_expectancy_r)}>{per1000(b.oos_expectancy_r)}</b></div>
                <EquityChart data={s.equity_curve} height={70} compact />
                <div className="muted text-[11px]">Held up to 10 days: {b.trades.toLocaleString("en-IN")} trades, won {pct(b.win_rate, 0)}, worst fall {pct(b.max_drawdown_pct, 0)}</div>
              </> : <div className="muted mt-2 text-xs">Not tested yet: the full futures history has to be loaded first.</div>}
            </Link>
          );
        })}
      </div>
    </section>
  );
}

function DayList({ d }: { d: Intraday }) {
  return (
    <div className="space-y-4">
      <p className="muted text-sm">Tested on the last {d.backtest?.days ?? "–"} trading days only, so nothing here is proven. Results are for trades that go with the market and the stock's sector.</p>
      {Object.entries(d.segments).map(([k, seg]) => (
        <section key={k}>
          <h2 className="font-semibold">{seg.name}</h2>
          <p className="muted mb-2 text-xs">{seg.plain}</p>
          <div className="grid gap-2 md:grid-cols-2">
            {Object.entries(d.setups).filter(([, s]) => s.segment === k).map(([key, s]) => {
              const b = d.backtest?.setups[key].aligned, v = VERDICT[b?.verdict ?? "few"];
              return (
                <div key={key} className="card !p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2"><b>{s.name}</b><span className={v.cls}>{v.label}</span></div>
                  <p className="mt-1 text-sm">{s.rule}</p>
                  {b && b.trades > 0 && <p className="mt-1 text-xs"><span className={tone(b.avg_r)}>{per1000(b.avg_r)}</span>, won {pct(b.win_rate, 0)} of {b.trades} trades</p>}
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
