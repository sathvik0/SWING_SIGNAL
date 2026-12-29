import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import type { Idea, IdeaState, Intraday, Pick } from "../api";
import { sessionPhase } from "../status";
import { OiLine } from "./Confirm";
import { VERDICT, clock, inr, num, pct, per1000, rupees, sizeFor, useSettings } from "../lib";

export const STATE: Record<IdeaState, { label: string; cls: string }> = {
  enter: { label: "Can enter now", cls: "tag-green" }, wait: { label: "Wait", cls: "tag-sky" },
  active: { label: "In progress", cls: "tag-amber" }, target: { label: "Target hit", cls: "tag-green" },
  stopped: { label: "SL hit", cls: "tag-rose" }, closed: { label: "Closed 3:15 PM", cls: "tag-grey" },
  late: { label: "Missed", cls: "tag-grey" }, expired: { label: "Never triggered", cls: "tag-grey" },
};

export function Cell({ label, children, cls = "" }: { label: string; children: ReactNode; cls?: string }) {
  return <div className="min-w-0"><div className="muted text-[11px]">{label}</div><div className={`font-semibold tabular-nums ${cls}`}>{children}</div></div>;
}

/** What to do, in one sentence. */
function action(x: Idea): string {
  const long = x.side === "long", verb = long ? "Buy" : "Sell short", past = long ? "Bought" : "Sold short";
  switch (x.state) {
    case "wait": return `${verb} only if it ${long ? "rises above" : "falls below"} ${inr(x.entry)} (${pct(Math.abs(x.away_pct), 2)} away).`;
    case "enter": return `${verb} near ${inr(x.entry)}. Skip it if the price has moved past ${inr(x.entry + (long ? 1 : -1) * 0.25 * Math.abs(x.entry - x.stop))}.`;
    case "late": return `${x.why ? x.why[0].toUpperCase() + x.why.slice(1) : "The price has moved on"}. Don't chase it.`;
    case "expired": return "The entry was not reached by 1:30 PM.";
    default: return `${past} at ${inr(x.fill)} at ${clock(x.entry_time)}${x.exit !== null ? `, out at ${inr(x.exit)} at ${clock(x.exit_time)}` : `, now ${inr(x.last)}. Too late to join`}.`;
  }
}

/** One day-trading idea. `stale`: prices are too old to act on. */
export function IdeaCard({ x, data, stale }: { x: Idea; data: Intraday; stale: boolean }) {
  const [open, setOpen] = useState(false);
  const { settings } = useSettings();
  const long = x.side === "long", risk = Math.abs(x.entry - x.stop);
  const z = sizeFor(x.entry, x.entry - risk, settings);
  const pnl = x.pnl_pct !== null && x.fill !== null ? (x.pnl_pct / 100) * x.fill * z.qty : null;
  const actionable = x.state === "enter" || x.state === "wait";
  const st = stale && actionable ? { label: "Refresh first", cls: "tag-rose" } : STATE[x.state];
  const s = data.setups[x.setup];
  return (
    <div className="card !p-3">
      <div className="flex items-center gap-2">
        <Link to={`/stock/${x.symbol}`} className="font-semibold hover:underline">{x.symbol}</Link>
        <span className={long ? "tag-green" : "tag-rose"}>{long ? "Buy" : "Sell short"}</span>
        <span className="flex-1" />
        {pnl !== null && <b className={`tabular-nums ${pnl >= 0 ? "pos" : "neg"}`}>{rupees(pnl)}</b>}
        <span className={st.cls}>{st.label}</span>
      </div>
      <p className="mt-1 text-sm">{action(x)}</p>
      <div className="mt-2 grid grid-cols-4 gap-2 text-sm">
        <Cell label="Entry">{num(x.entry)}</Cell><Cell label="SL" cls="neg">{num(x.stop)}</Cell>
        <Cell label="Target" cls="pos">{num(x.target)}</Cell><Cell label="Quantity">{z.qty.toLocaleString("en-IN")}</Cell>
      </div>
      <div className="mt-2 flex items-start justify-between gap-2 text-xs">
        <span className="muted">{s.name}, {x.aligned ? "with" : "against"} the market and sector</span>
        <button className="shrink-0 underline" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Less" : "Details"}</button>
      </div>
      {open && (
        <div className="mt-2 space-y-1.5 border-t border-slate-100 pt-2 text-xs dark:border-slate-800">
          <div>If it goes wrong you lose about <b className="neg">{inr(z.qty * risk, 0)}</b>; at the target you make about <b className="pos">{inr(z.qty * risk * x.reward_r, 0)}</b>. Needs {inr(z.capital_required, 0)}. Costs are extra.</div>
          <div>Target 1 (halfway mark): {num(x.target1)}{x.t1_time && `, reached at ${clock(x.t1_time)}`}. The tested rule holds everything to the target. Close by 3:15 PM either way.</div>
          <div><b>Rule:</b> {s.rule}</div>
          <div><b>Last {data.backtest?.days ?? 60} days, same conditions:</b> {x.trades ? <>{per1000(x.edge_r)}, won {pct(x.win_rate, 0)} of {x.trades} trades. </> : "no trades. "}<span className={VERDICT[x.verdict].cls}>{VERDICT[x.verdict].label}</span></div>
          {x.also.length > 0 && <div><b>Also points this way:</b> {x.also.map((k) => data.setups[k].name).join(", ")}</div>}
          <div className="muted">Nifty {pct(x.nifty_move, 2, true)}, {x.sector} {pct(x.sector_move, 2, true)} {x.fill !== null ? "just before entry" : "now"}. Last price {inr(x.last)}.</div>
        </div>
      )}
    </div>
  );
}

/** One swing idea for the next session. */
export function SwingCard({ p }: { p: Pick }) {
  const [open, setOpen] = useState(false);
  const { settings } = useSettings();
  const b = p.best, z = sizeFor(b.entry_trigger, b.stop, settings, b.target1, b.target2);
  const bt = b.backtest;
  const phase = sessionPhase(b.date);
  const how = phase === "over" ? "That session is over. Refresh Swing for new levels."
    : b.entry_type === "open" && phase === "running" ? `The plan was to buy at today's open, which has passed. Skip it unless the price is still near ${inr(b.entry_trigger)}.`
    : b.entry_type === "stop" ? `Buy only if it rises above ${inr(b.entry_trigger)} ${phase === "running" ? "today" : "in the next session"}.`
    : b.entry_type === "open" ? "Buy at the open of the next session." : `Buy near ${inr(b.entry_trigger)}.`;
  return (
    <div className="card !p-3">
      <div className="flex items-center gap-2">
        <Link to={`/stock/${p.symbol}`} className="font-semibold hover:underline">{p.symbol}</Link>
        <span className="tag-green">Buy</span><span className="flex-1" />
        <span className="muted truncate text-xs">{p.sector}</span>
      </div>
      <p className="mt-1 text-sm">{how}</p>
      <div className="mt-2 grid grid-cols-5 gap-2 text-sm">
        <Cell label="Entry">{num(b.entry_trigger, 1)}</Cell><Cell label="SL" cls="neg">{num(b.stop, 1)}</Cell>
        <Cell label="Target 1" cls="pos">{num(b.target1, 1)}</Cell><Cell label="Target 2" cls="pos">{num(b.target2, 1)}</Cell>
        <Cell label="Quantity">{z.qty.toLocaleString("en-IN")}</Cell>
      </div>
      <div className="mt-2"><OiLine s={b} /></div>
      <div className="mt-2 flex items-start justify-between gap-2 text-xs">
        <span className="muted">{b.strategy_name}{p.strategies.length > 1 && ` + ${p.strategies.length - 1} more agree`}{p.sector_rank && p.sector_of ? ` · sector #${p.sector_rank} of ${p.sector_of}` : ""}</span>
        <button className="shrink-0 underline" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Less" : "Details"}</button>
      </div>
      {open && (
        <div className="mt-2 space-y-1.5 border-t border-slate-100 pt-2 text-xs dark:border-slate-800">
          <div>If it goes wrong you lose about <b className="neg">{inr(z.risk_amount, 0)}</b>. Needs {inr(z.capital_required, 0)}{z.capped && ` (capped at ${settings.max_position_pct}% of your capital)`}.</div>
          <div><b>When to sell:</b> {b.exit_rule}</div>
          <div><b>Why:</b> {b.rationale}</div>
          {bt && <div><b>10-year backtest:</b> {per1000(bt.expectancy_r)}, won {pct(bt.win_rate, 0)} of {bt.trades.toLocaleString("en-IN")} trades. Latest 3 years: {per1000(bt.oos_expectancy_r)}.</div>}
          {!b.hit_rate.hidden && <div><b>Similar past signals:</b> {b.hit_rate.rate}% {b.hit_rate.outcome} ({b.hit_rate.sample} cases).</div>}
          <div><b>Results date:</b> {p.events.earnings_date ? `${p.events.earnings_date} (in ${p.events.earnings_in_days} days)` : "not known, check before buying"}</div>
          {p.flags.length > 0 && <div><b>Watch out:</b> {p.flags.join("; ")}</div>}
          <div className="muted">Score {p.score} of 100 · holds for days to weeks</div>
        </div>
      )}
    </div>
  );
}
