import type { Period, Report } from "../api";
import EquityChart from "./EquityChart";
import MonteCarloView from "./MonteCarloView";
import Stat from "./Stat";
import { num, pct, signed, tone } from "../lib";

const COLS: [keyof Period, string, (v: never) => string][] = [
  ["trades", "Trades", (v: number) => (v ?? 0).toLocaleString("en-IN")],
  ["win_rate", "Win %", (v: number) => pct(v)],
  ["expectancy_r", "Exp. R", (v: number) => signed(v)],
  ["expectancy_pct", "Exp. %", (v: number) => signed(v, 2, "%")],
  ["profit_factor", "PF", (v: number) => num(v)],
  ["avg_hold_days", "Hold d", (v: number) => num(v, 1)],
];

function Table({ rows }: { rows: [string, Period][] }) {
  return (
    <div className="overflow-x-auto">
      <table className="tbl">
        <thead><tr><th></th>{COLS.map(([, l]) => <th key={l} className="num">{l}</th>)}</tr></thead>
        <tbody>{rows.map(([name, p]) => (
          <tr key={name}><td className="font-medium">{name}</td>
            {COLS.map(([k, l, f]) => <td key={l} className={`num ${k === "expectancy_r" ? tone(p[k] as number) : ""}`}>{p.trades ? f(p[k] as never) : "–"}</td>)}</tr>
        ))}</tbody>
      </table>
    </div>
  );
}

export default function ReportView({ r }: { r: Report }) {
  const f = r.full;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
        <Stat label="Trades" value={f.trades.toLocaleString("en-IN")} sub={`${num(f.trades_per_year, 1)}/year`} />
        <Stat label="Win rate" value={pct(f.win_rate)} sub={`T1 hit ${pct(f.t1_hit_rate)}`} />
        <Stat label="Expectancy" value={`${signed(f.expectancy_r)}R`} cls={tone(f.expectancy_r)} sub={`${signed(f.expectancy_pct, 2, "%")} per trade`} />
        <Stat label="Profit factor" value={num(f.profit_factor)} />
        <Stat label="Avg win / loss" value={<span><span className="pos">{pct(f.avg_win_pct, 2)}</span> / <span className="neg">{pct(f.avg_loss_pct, 2)}</span></span>} sub={`largest loss ${pct(f.largest_loss_pct, 1)}`} />
        <Stat label="Avg hold" value={`${num(f.avg_hold_days, 1)} d`} sub={`avg R ${signed(f.avg_r)}`} />
      </div>
      <div className="card">
        <div className="mb-1 flex flex-wrap justify-between gap-2 text-sm">
          <b>Portfolio equity (realised)</b>
          <span className="muted text-xs">CAGR {pct(f.cagr_pct)} · max DD {pct(f.max_drawdown_pct)} · {f.taken} trades taken, {f.skipped} skipped (position limit)</span>
        </div>
        <EquityChart data={f.equity_curve ?? []} height={220} />
        <p className="muted mt-1 text-xs">₹10 lakh start, risk-based sizing, max {""}concurrent positions from config. Per-trade stats above weigh every signal equally; the portfolio can only take some of them.</p>
      </div>
      <div className="card">
        <h3 className="mb-1 font-semibold">Walk-forward: in-sample vs out-of-sample</h3>
        <p className="muted mb-2 text-xs">First 70% of the period vs the last 30%. Nothing is fitted on the in-sample part, so this checks stability.</p>
        <Table rows={[[`In-sample ${r.in_sample.start} → ${r.in_sample.end}`, r.in_sample], [`Out-of-sample ${r.out_of_sample.start} → ${r.out_of_sample.end}`, r.out_of_sample]]} />
        {r.oos_flag && <div className="mt-2 text-sm text-amber-600 dark:text-amber-400">⚠ {r.oos_flag}</div>}
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        {r.by_regime && <div className="card"><h3 className="mb-2 font-semibold">By market regime (Nifty vs 200 DMA)</h3>
          <Table rows={Object.entries(r.by_regime).map(([k, v]) => [k === "bull" ? "Nifty above 200 DMA" : k === "bear" ? "Nifty below 200 DMA" : k, v])} /></div>}
        {r.without_stops && <div className="card"><h3 className="mb-2 font-semibold">With vs without the disaster stop</h3>
          <Table rows={[["With stop", f], ["Without stop", r.without_stops]]} />
          <p className="muted mt-1 text-xs">Without the stop: CAGR {pct(r.without_stops.cagr_pct)}, max DD {pct(r.without_stops.max_drawdown_pct)}.</p></div>}
      </div>
      {r.monte_carlo && <MonteCarloView mc={r.monte_carlo} />}
      {r.by_year && <div className="card"><h3 className="mb-2 font-semibold">By year</h3><Table rows={Object.entries(r.by_year)} /></div>}
      {r.exit_reasons && <div className="card text-xs"><b className="text-sm">Exits</b>{" "}
        {Object.entries(r.exit_reasons).map(([k, v]) => <span key={k} className="chip mr-1">{k.replace(/_/g, " ")}: {v}</span>)}</div>}
      <p className="muted text-xs">{r.universe}, {r.symbols} stocks, {r.start} → {r.end}. Costs {r.costs.round_trip_cost_pct}% round trip + {r.costs.slippage_bps} bps slippage per fill. Signals use data up to the close of day T; entries from T+1. {r.survivorship_note} Generated {r.generated_at}.</p>
    </div>
  );
}
