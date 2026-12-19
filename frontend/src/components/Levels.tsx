import type { Signal } from "../api";
import { ENTRY_LABEL, inr, num, sizeFor, useSettings } from "../lib";

/** Entry / stop / targets and position size for the user's capital and risk %. */
export default function Levels({ s }: { s: Signal }) {
  const { settings } = useSettings();
  const z = sizeFor(s.entry_trigger, s.stop, settings, s.target1, s.target2);
  const riskPct = ((s.entry_trigger - s.stop) / s.entry_trigger) * 100;
  return (
    <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-4">
      <div><div className="muted text-xs">Entry ({ENTRY_LABEL[s.entry_type]})</div><b>{inr(s.entry_trigger)}</b></div>
      <div><div className="muted text-xs">Stop ({riskPct.toFixed(1)}% risk)</div><b className="neg">{inr(s.stop)}</b></div>
      <div><div className="muted text-xs">Target 1{z.rr_target1 != null ? ` (${num(z.rr_target1)}R)` : ""}</div><b className="pos">{inr(s.target1)}</b></div>
      <div><div className="muted text-xs">Target 2{z.rr_target2 != null ? ` (${num(z.rr_target2)}R)` : ""}</div><b className="pos">{inr(s.target2)}</b></div>
      <div><div className="muted text-xs">Qty{z.capped ? " (capped at max position)" : ""}</div><b>{z.qty.toLocaleString("en-IN")}</b></div>
      <div><div className="muted text-xs">Capital needed</div>{inr(z.capital_required, 0)}</div>
      <div><div className="muted text-xs">Risk</div>{inr(z.risk_amount, 0)} ({z.risk_pct.toFixed(2)}%)</div>
      <div><div className="muted text-xs">Exit plan</div><span className="text-xs">{s.exit_rule}</span></div>
    </div>
  );
}
