import { useState } from "react";
import { Link } from "react-router-dom";
import type { BtSummary, HoldTest, OiTag, Signal } from "../api";
import { sessionPhase } from "../status";
import { VERDICT, day, inr, num, pct, per1000, sizeSignal, tone, useSettings } from "../lib";
import { Cell } from "./Ideas";

export function SideTag({ s }: { s: Pick<Signal, "direction" | "market" | "date"> }) {
  const fut = s.market === "futures" ? " futures" : "";
  return (
    <span className="inline-flex flex-wrap gap-1">
      {s.direction === "short" ? <span className="tag-rose">Sell short{fut}</span> : <span className="tag-green">Buy{fut}</span>}
      {sessionPhase(s.date) !== "ahead" && <span className="tag-grey">Entry passed</span>}
    </span>
  );
}

export const OI_TAG: Record<OiTag, { label: string; cls: string; plain: string }> = {
  long_buildup: { label: "Long buildup", cls: "tag-green", plain: "Price up and OI up: new positions were opened while the price rose." },
  short_buildup: { label: "Short buildup", cls: "tag-rose", plain: "Price down and OI up: new positions were opened while the price fell." },
  short_covering: { label: "Short covering", cls: "tag-sky", plain: "Price up and OI down: positions were closed while the price rose." },
  long_unwinding: { label: "Long unwinding", cls: "tag-amber", plain: "Price down and OI down: positions were closed while the price fell." },
  neutral: { label: "Neutral", cls: "tag-grey", plain: "The price or OI hardly moved." },
};
export const OiTagChip = ({ tag }: { tag?: OiTag | null }) => (tag ? <span className={OI_TAG[tag].cls} title={OI_TAG[tag].plain}>{OI_TAG[tag].label}</span> : null);

/** Judged on the years that were not used to pick anything, then on the whole range. */
export function futVerdict(b: BtSummary | null | undefined) {
  if (!b || !b.enough) return VERDICT.few;
  if ((b.oos_expectancy_r ?? 0) <= 0) return VERDICT.losing;
  return (b.ci?.[0] ?? -1) > 0 ? VERDICT.promising : VERDICT.mixed;
}

/** The two test periods as labels, e.g. 2017–2022 and 2023–2024. */
export function testYears(b: BtSummary): [string, string] {
  const y = (d?: string) => Number((d ?? "").slice(0, 4));
  return [`${y(b.start)}–${y(b.tune_end)}`, `${y(b.tune_end) + 1}–${y(b.end)}`];
}

const n1 = (v: unknown) => (typeof v === "number" ? num(v, 1) : null);

/** Levels, lots and evidence for one futures signal. */
export function FuturesDetail({ s }: { s: Signal }) {
  const { settings } = useSettings();
  const z = sizeSignal(s, settings), f = s.features, b = s.backtest;
  const oneLot = Math.abs(s.entry_trigger - s.stop) * (s.lot ?? 0);
  return (
    <div className="space-y-2 text-xs">
      <div>{!s.lot ? "Lot size not known." : z.lots
        ? <>{z.lots} lot{z.lots === 1 ? "" : "s"} of {s.lot.toLocaleString("en-IN")} shares. A stop-out loses about <b className="neg">{inr(z.risk_amount, 0)}</b> plus costs. Contract value {inr(z.capital_required, 0)}; your broker asks for part of that as margin.</>
        : <b className="neg">One lot ({s.lot.toLocaleString("en-IN")} shares) risks {inr(oneLot, 0)}, more than your limit of {inr((settings.capital * settings.risk_pct) / 100, 0)}. Too big for your settings.</b>}</div>
      <div className="overflow-x-auto"><table className="tbl [&_td]:!px-1.5 [&_td]:text-xs [&_th]:!px-1.5">
        <thead><tr><th>If you hold for</th><th className="num">SL</th><th className="num">Target</th><th className="num">Days</th></tr></thead>
        <tbody>{s.holding?.map((h) => <tr key={h.key}><td>{h.name}</td><td className="num">{num(h.stop, 1)}</td><td className="num">{h.target == null ? "none" : num(h.target, 1)}</td><td className="num">{h.max_days}</td></tr>)}</tbody>
      </table></div>
      <div>Levels use the share price at the close. The future trades at a slightly different price, so measure them from your own entry. The positional rows have no target: the stop follows the price instead.</div>
      <div><b>Why:</b> {s.rationale}</div>
      <div><b>Delivery:</b> {n1(f.deliv_pct) ? `${n1(f.deliv_pct)}% of shares traded, ${n1(f.deliv_x) ?? "–"}x normal` : "not published yet"}</div>
      <div><b>Similar past signals:</b> {s.hit_rate.hidden ? s.hit_rate.reason : `${s.hit_rate.rate}% ${s.hit_rate.outcome} (${s.hit_rate.sample} cases)`}</div>
      {b && <div><b>Tested, {s.direction === "short" ? "short" : "buy"} signals:</b> {per1000(b.is_expectancy_r)} in {testYears(b)[0]}, then {per1000(b.oos_expectancy_r)} in {testYears(b)[1]}. <Link className="underline" to={`/strategies/${s.strategy}`}>Full test</Link></div>}
    </div>
  );
}

/** `hold`: the holding period whose target and test results are shown. */
export function FuturesCard({ s, hold = "swing", test, also = [] }: { s: Signal; hold?: string; test?: HoldTest; also?: string[] }) {
  const [open, setOpen] = useState(false);
  const { settings } = useSettings();
  const z = sizeSignal(s, settings), f = s.features, plan = s.holding?.find((h) => h.key === hold);
  const v = !test || hold === "swing" ? futVerdict(s.backtest) : !test.enough ? VERDICT.few : (test.validation_r ?? 0) <= 0 ? VERDICT.losing : VERDICT.mixed;
  const phase = sessionPhase(s.date);
  return (
    <div className={`card !p-3 ${also.length ? "!border-indigo-400" : ""}`}>
      <div className="flex flex-wrap items-center gap-2">
        <Link to={`/stock/${s.ticker}`} className="font-semibold hover:underline">{s.ticker}</Link><SideTag s={s} /><OiTagChip tag={s.oi_tag} />
        <span className="flex-1" /><span className={v.cls}>{v.label}</span>
      </div>
      <p className="mt-1 text-sm">{phase === "ahead" ? `Planned for the next session's open, near ${inr(s.entry_trigger)}.`
        : `The planned entry was the open after ${day(s.date)}. That has passed, so don't use these levels.`}</p>
      <div className="mt-2 grid grid-cols-4 gap-2 text-sm">
        <Cell label="Entry (about)">{num(s.entry_trigger, 1)}</Cell><Cell label="SL" cls="neg">{num(s.stop, 1)}</Cell>
        <Cell label="Target" cls={plan?.target === null ? "" : "pos"}>{plan?.target === null ? "Trailing" : num(plan?.target ?? s.target1, 1)}</Cell><Cell label="Lots">{z.lots ? z.lots : "Too big"}</Cell>
      </div>
      <div className="mt-2 grid grid-cols-4 gap-2 text-sm">
        <Cell label="Day's move" cls="">{s.direction === "short" ? "Down" : "Up"}</Cell><Cell label="Open interest" cls={tone(f.oi_chg_pct as number)}>{pct(f.oi_chg_pct as number, 1, true)}</Cell>
        <Cell label="Volume">{n1(f.vol_x) ?? "–"}x</Cell><Cell label="Delivery">{n1(f.deliv_x) ? `${n1(f.deliv_x)}x` : "–"}</Cell>
      </div>
      {plan && <p className="muted mt-2 text-xs">{plan.trail ? `${plan.trail}. ` : ""}Out by trading day {plan.max_days}.{test && test.trades > 0 && <> In testing: {per1000(test.tuning_r)}, then {per1000(test.validation_r)} in the check years.</>}</p>}
      {also.length > 0 && <p className="mt-1 text-xs"><b>Also picked by {also.join(", ")}.</b> These rules overlap, so this is not independent proof.</p>}
      <div className="mt-2 flex items-start justify-between gap-2 text-xs">
        <span className="muted">{s.strategy_name} · {s.sector ?? "sector not known"}</span>
        <button className="shrink-0 underline" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? "Less" : "Details"}</button>
      </div>
      {open && <div className="mt-2 border-t border-slate-100 pt-2 dark:border-slate-800"><FuturesDetail s={s} /></div>}
    </div>
  );
}
