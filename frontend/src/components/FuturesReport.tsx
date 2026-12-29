import { useState } from "react";
import type { FnoReport, FnoSide, FnoStats } from "../api";
import EquityChart from "./EquityChart";
import { inr, num, pct, per1000, tone } from "../lib";

const SIDE: Record<FnoSide, string> = { all: "Both", long: "Buys", short: "Shorts" };
const money = (r: number | null | undefined) => (r == null ? "–" : `${r < 0 ? "−" : "+"}\u2060₹${Math.abs(Math.round(r * 1000))}`);
const range = (c: [number, number] | null | undefined) => (c ? `${money(c[0])} to ${money(c[1])}` : "–");
const year = (d: string) => d.slice(0, 4);

function Few({ s }: { s: FnoStats }) {
  return s.enough ? null : <span className="tag-grey ml-1">insufficient evidence</span>;
}

function Groups({ title, rows }: { title: string; rows: [string, FnoStats][] }) {
  return (
    <div className="card"><h3 className="mb-2 font-semibold">{title}</h3><div className="overflow-x-auto"><table className="tbl [&_td]:!px-1.5 [&_td]:!whitespace-normal [&_th]:!px-1.5">
      <thead><tr><th></th><th className="num">Trades</th><th className="num">Won</th><th className="num">Per ₹1,000</th></tr></thead>
      <tbody>{rows.map(([k, s]) => <tr key={k}><td>{k}</td><td className="num">{s.trades}</td><td className="num">{pct(s.win_rate, 0)}</td><td className={`num ${tone(s.expectancy_r)}`}>{money(s.expectancy_r)}</td></tr>)}</tbody>
    </table></div></div>
  );
}

/** Test results of a futures strategy: holding periods x direction x time period. */
export default function FuturesReport({ r }: { r: FnoReport }) {
  const [side, setSide] = useState<FnoSide>("all");
  const [hold, setHold] = useState(r.default_hold);
  const both = r.profiles[r.default_hold].sides.short.both.trades > 0;
  const p = r.profiles[hold], d = p.sides[side], t = d.tuning, v = d.validation;
  const T = `${year(r.start)}–${year(r.tune_end)}`, V = `${Number(year(r.tune_end)) + 1}–${year(r.validation_end)}`;
  const regime: Record<string, string> = { bull: "Nifty above 200-day average", bear: "Nifty below 200-day average", unknown: "Not known yet" };
  const lines: [string, (s: FnoStats, k: "tuning" | "validation") => string, ((s: FnoStats) => string)?][] = [
    ["Trades", (s) => s.trades.toLocaleString("en-IN")],
    ["Won", (s) => pct(s.win_rate, 1)],
    ["Average result per ₹1,000 risked", (s) => money(s.expectancy_r), (s) => tone(s.expectancy_r)],
    ["Likely range (95%)", (s) => range(s.ci)],
    ["Before costs", (s) => money(s.gross_r)],
    ["With today's charges throughout", (s) => money(s.today_r)],
    ["Average win", (s) => money(s.avg_win_r)], ["Average loss", (s) => money(s.avg_loss_r)],
    ["Profit factor", (s) => num(s.profit_factor)],
    ["Largest loss", (s) => money(s.largest_loss_r)],
    ["Average move for / against, while held", (s) => `${money(s.mfe_r)} / ${money(s.mae_r)}`],
    ["Largest move for / against", (s) => `${money(s.best_move_r)} / ${money(s.worst_move_r)}`],
    ["Average trading days held", (s) => num(s.avg_hold_days, 1)],
    ["Account: per year", (_, k) => pct(d.portfolio[k].cagr_pct, 1, true)],
    ["Account: worst fall", (_, k) => pct(d.portfolio[k].max_drawdown_pct, 1)],
  ];
  return (
    <div className="space-y-4">
      {r.outdated && <div className="card text-sm text-amber-700 dark:text-amber-400">The rules or settings changed after this test. It runs again once the full futures history is loaded.</div>}
      <div className="card space-y-2">
        <h2 className="font-semibold">Test results by holding period</h2>
        <p className="muted text-xs">Average result per ₹1,000 risked, after all costs. The rules were set in advance; {T} may be used to adjust them and {V} checks the result on other years. Everything after {year(r.validation_end)} is locked for one final test.</p>
        {both ? <div className="flex flex-wrap gap-1">{(Object.keys(SIDE) as FnoSide[]).map((k) => <button key={k} className={`chip ${side === k ? "chip-on" : ""}`} onClick={() => setSide(k)}>{SIDE[k]}</button>)}</div> : <p className="text-sm">Buys only.</p>}
        <div className="overflow-x-auto"><table className="tbl [&_td]:!px-1.5 [&_th]:!px-1.5">
          <thead><tr><th>Holding period</th><th className="num">{T}</th><th className="num">{V}</th><th className="num">Trades</th></tr></thead>
          <tbody>{Object.entries(r.profiles).map(([k, x]) => {
            const s = x.sides[side];
            return <tr key={k} className={`cursor-pointer ${k === hold ? "bg-slate-50 dark:bg-slate-800/50" : ""}`} onClick={() => setHold(k)}>
              <td><button className={k === hold ? "font-semibold" : "underline"}>{x.name}</button></td>
              <td className={`num ${tone(s.tuning.expectancy_r)}`}>{money(s.tuning.expectancy_r)}</td>
              <td className={`num ${tone(s.validation.expectancy_r)}`}>{money(s.validation.expectancy_r)}</td>
              <td className="num">{s.both.trades}{!s.validation.enough && "*"}</td></tr>;
          })}</tbody></table></div>
        <p className="muted text-xs">Tap a row for its details below. * Fewer than {r.min_trades} trades in {V}: insufficient evidence.</p>
      </div>
      <div className="card">
        <h3 className="font-semibold">{p.name}{both && `, ${SIDE[side].toLowerCase()}`}</h3>
        <p className="muted mb-2 text-xs">Up to {p.max_days} trading days. {p.target_r ? `Target ${p.target_r}x the risk.` : p.trail === "ema20" ? "No target; the stop follows the 20-day average." : `No target; the stop follows ${r.settings.trail_atr}x ATR behind the best close.`} First stop {r.settings.stop_atr}x ATR.</p>
        <div className="overflow-x-auto"><table className="tbl [&_td]:!px-1.5 [&_td]:!whitespace-normal [&_th]:!px-1.5 max-sm:[&_td]:text-xs">
          <thead><tr><th></th><th className="num">{T}</th><th className="num">{V}</th></tr></thead>
          <tbody>{lines.map(([label, f, c]) => <tr key={label}><td className="!whitespace-normal">{label}</td>
            <td className={`num ${t.trades && c ? c(t) : ""}`}>{t.trades ? f(t, "tuning") : "–"}</td><td className={`num ${v.trades && c ? c(v) : ""}`}>{v.trades ? f(v, "validation") : "–"}</td></tr>)}</tbody>
        </table></div>
        {!(t.enough && v.enough) && <div className="mt-1 text-xs">{!t.enough && <div>{T}<Few s={t} /></div>}{!v.enough && <div>{V}<Few s={v} /></div>}</div>}
      </div>
      <div className="card">
        <div className="mb-1 flex flex-wrap justify-between gap-2 text-sm"><b>{inr(r.capital, 0)} account</b><span className="muted text-xs">{d.portfolio.both.taken} trades taken, {d.portfolio.both.not_taken} passed over because the account was full</span></div>
        <EquityChart data={d.portfolio.both.equity_curve ?? []} height={200} />
        <p className="muted mt-1 text-xs">Risking {r.settings.risk_pct}% per trade, at most {r.settings.max_open_positions} open trades and {r.settings.max_exposure_x}x the account in contracts. Open trades are valued every day.</p>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        {d.by_year && <Groups title="By year" rows={Object.entries(d.by_year)} />}
        {d.by_regime && <Groups title="By market" rows={Object.entries(d.by_regime).map(([k, s]) => [regime[k] ?? k, s])} />}
        <div className="card"><h3 className="mb-1 font-semibold">What the share did next</h3>
          <p className="muted mb-2 text-xs">Average move in the signal's direction from the next open, for every signal, before costs, with no stop or target.</p>
          <div className="overflow-x-auto"><table className="tbl"><thead><tr><th>After</th><th className="num">{T}</th><th className="num">{V}</th></tr></thead>
            <tbody>{["5", "10", "20", "30"].map((n) => { const a = r.forward[side].tuning[n], b = r.forward[side].validation[n];
              return <tr key={n}><td>{n} days</td><td className={`num ${tone(a.avg_pct)}`}>{pct(a.avg_pct, 2, true)}</td><td className={`num ${tone(b.avg_pct)}`}>{pct(b.avg_pct, 2, true)}</td></tr>; })}</tbody></table></div></div>
        <div className="card text-xs"><h3 className="mb-2 text-base font-semibold">Exits and skipped signals</h3>
          <p className="mb-1">How trades ended:</p><div className="mb-3 flex flex-wrap gap-1">{Object.entries(d.both.exits ?? {}).map(([k, n]) => <span key={k} className="chip">{k}: {n}</span>)}</div>
          <p className="mb-1">Signals not traded{both && " (buys and shorts)"}:</p><div className="flex flex-wrap gap-1">{Object.entries(p.skipped).map(([k, n]) => <span key={k} className="chip">{k}: {n}</span>)}</div></div>
      </div>
      <p className="muted text-xs">Tested on real NSE futures prices with each day's lot sizes, monthly rollover, {r.settings.slippage_bps / 100}% slippage per order and the charges in force at the time; brokerage is assumed to be ₹20 per order. Stocks count only on days they were in F&amp;O, including ones that later left. The likely range comes from reshuffling whole months of trades. Settings tried so far: {r.settings_tried ?? 1}. {per1000(d.both.expectancy_r)} over all tested years. Tested {r.generated_at.slice(0, 10)}.</p>
    </div>
  );
}
