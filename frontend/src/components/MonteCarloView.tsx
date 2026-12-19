import { Area, ComposedChart, Line, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { MonteCarlo } from "../api";
import { pct, tone } from "../lib";
import Stat from "./Stat";

export default function MonteCarloView({ mc }: { mc: MonteCarlo }) {
  const y = mc.one_year;
  const rs = mc.reshuffle;
  const fan = y?.fan.map((f) => ({
    m: f.month, outer: [f.p5, f.p95] as [number, number], inner: [f.p25, f.p75] as [number, number], p50: f.p50,
  }));
  const clustered = rs.pct_runs_worse_dd < 5;
  return (
    <div className="card space-y-3">
      <div>
        <h3 className="font-semibold">Monte Carlo: range of outcomes</h3>
        <p className="muted text-xs">
          {mc.trades_taken.toLocaleString("en-IN")} trades the portfolio took, at {mc.risk_pct}% risk per trade
          (max {mc.max_position_pct}% per position). {mc.note}
        </p>
      </div>
      {y && fan && (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Stat label="Typical year (median)" value={pct(y.return_pct.p50, 1, true)} cls={tone(y.return_pct.p50)}
              sub={`middle half ${pct(y.return_pct.p25, 0, true)} to ${pct(y.return_pct.p75, 0, true)}`} />
            <Stat label="Bad year (1 in 20)" value={pct(y.return_pct.p5, 1, true)} cls={tone(y.return_pct.p5)}
              sub={`good year (1 in 20) ${pct(y.return_pct.p95, 0, true)}`} />
            <Stat label="Chance of a losing year" value={pct(y.prob_losing_year_pct, 0)}
              sub={`return > 15%: ${pct(y.prob_return_above_15_pct, 0)}`} />
            <Stat label="Drawdown within a year" value={pct(y.max_dd_pct.p50, 1)}
              sub={`1 in 20: ${pct(y.max_dd_pct.p5, 0)} · worse than −20%: ${pct(y.prob_dd_worse_than_20_pct, 0)}`} />
          </div>
          <div>
            <div className="muted mb-1 text-xs">{y.runs.toLocaleString("en-IN")} simulated years (12 months drawn from {y.months_sampled_from} real months, each month's trades kept together). Shaded: 5–95% and 25–75% of paths; line: median.</div>
            <ResponsiveContainer width="100%" height={220}>
              <ComposedChart data={fan} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
                <XAxis dataKey="m" tick={{ fontSize: 10 }} tickFormatter={(m) => `M${m}`} />
                <YAxis tick={{ fontSize: 10 }} width={44} tickFormatter={(v) => `${v}%`} />
                <ReferenceLine y={0} stroke="#94a3b8" strokeDasharray="3 3" />
                <Tooltip formatter={(v: number | number[], n: string) => [Array.isArray(v) ? `${v[0]}% to ${v[1]}%` : `${v}%`,
                  n === "outer" ? "5–95%" : n === "inner" ? "25–75%" : "median"]} labelFormatter={(m) => `Month ${m}`} labelStyle={{ color: "#0f172a" }} />
                <Area dataKey="outer" stroke="none" fill="#6366f1" fillOpacity={0.15} isAnimationActive={false} />
                <Area dataKey="inner" stroke="none" fill="#6366f1" fillOpacity={0.3} isAnimationActive={false} />
                <Line dataKey="p50" stroke="#4f46e5" strokeWidth={2} dot={false} isAnimationActive={false} />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
        </>
      )}
      <div className="text-sm">
        <b>Reshuffled history</b> <span className="muted text-xs">({rs.runs.toLocaleString("en-IN")} random orders of the same trades)</span>
        <div className="overflow-x-auto">
          <table className="tbl mt-1">
            <thead><tr><th></th><th className="num">Actual</th><th className="num">Median</th><th className="num">1 in 20</th></tr></thead>
            <tbody>
              <tr><td>Max drawdown</td><td className="num">{pct(rs.actual_max_dd_pct)}</td><td className="num">{pct(rs.max_dd_pct.p50)}</td><td className="num">{pct(rs.max_dd_pct.p5)}</td></tr>
              <tr><td>Longest losing streak</td><td className="num">{rs.actual_losing_streak}</td><td className="num">{rs.losing_streak.p50}</td><td className="num">{rs.losing_streak.p95}</td></tr>
            </tbody>
          </table>
        </div>
        <p className="muted mt-1 text-xs">
          {clustered
            ? `The real drawdown was worse than ${(100 - rs.pct_runs_worse_dd).toFixed(0)}% of random orders: losing trades came in clusters (market sell-offs hit many positions at once). Plan for the actual drawdown, not the shuffled one.`
            : `${pct(rs.pct_runs_worse_dd, 0)} of random orders had a deeper drawdown than the real one, so the historical drawdown was not unusually lucky or unlucky.`}
        </p>
      </div>
    </div>
  );
}
