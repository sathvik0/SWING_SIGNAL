import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { Row, Signal, StrategyCard } from "../api";
import { Loading, day, num, pct, per1000, tone, useData, useSort } from "../lib";

const NEW_DAYS = 5;
const gap = (r: Row) => (r.stl == null ? null : (r.c / r.stl - 1) * 100);

/** Swing page: every stock's daily Supertrend. Signals (strategy 18) are only the days it turns green. */
export default function SupertrendView({ signals, card }: { signals: Signal[]; card?: StrategyCard }) {
  const { data, error } = useData<{ date: string; rows: Row[] }>("stocks");
  const [side, setSide] = useState<"new" | "up" | "down">("up"), [q, setQ] = useState(""), [sector, setSector] = useState("");
  const [above, setAbove] = useState(false), [limit, setLimit] = useState(30);
  const all = useMemo(() => (data?.rows ?? []).filter((r) => r.std != null), [data]);
  const sectors = useMemo(() => [...new Set(all.map((r) => r.sec))].sort(), [all]);
  const is = { up: (r: Row) => r.std === 1, down: (r: Row) => r.std === -1, new: (r: Row) => r.std === 1 && r.stn != null && r.stn <= NEW_DAYS };
  const rows = all.filter((r) => is[side](r) && (!above || r.d200 > 0) && (!sector || r.sec === sector) && (!q || r.s.includes(q.toUpperCase()) || r.n.toLowerCase().includes(q.toLowerCase())));
  // newest turns first; a tap on a heading sorts by that column
  const { sorted, by, mark } = useSort<Row>(rows, (r) => (r.stn == null ? null : -r.stn));
  if (!data) return <Loading error={error} />;
  if (!all.length) return <p className="text-sm">Supertrend is added at the next Swing refresh.</p>;
  const b = card?.backtest;
  return (
    <div className="space-y-2">
      <p className="text-sm"><b>Supertrend (10, 3) on daily candles</b>, as of the {day(data.date)} close. Green means the price is above its Supertrend line, red means below.</p>
      <p className="text-sm">{signals.length ? <><b>Turned green that day, a buy signal:</b> {signals.map((s, i) => <span key={s.ticker}>{i > 0 && ", "}<Link className="underline" to={`/stock/${s.ticker}`}>{s.ticker}</Link></span>)}. <Link className="underline" to="/signals?strategy=supertrend">See entry, SL and target</Link>.</> : "No buy signal that day. A signal comes only on the day a stock turns green while above its 200-day average."}</p>
      {b && <p className="muted text-xs">Buying when it turns green (strategy 18) made {per1000(b.expectancy_r)} over 10 years, but {per1000(b.oos_expectancy_r)} in the latest 3 years. A green stock on this list is not a buy signal by itself.</p>}
      <div className="flex flex-wrap gap-1">
        {([["up", "Green"], ["new", `Green for ${NEW_DAYS} days or less`], ["down", "Red"]] as const).map(([k, l]) => <button key={k} className={`chip ${side === k ? "chip-on" : ""}`} onClick={() => setSide(k)}>{l} ({all.filter(is[k]).length})</button>)}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <input className="input w-36" placeholder="Search symbol" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="input max-w-48" aria-label="Sector" value={sector} onChange={(e) => setSector(e.target.value)}><option value="">All sectors</option>{sectors.map((x) => <option key={x}>{x}</option>)}</select>
        <label className="flex items-center gap-1 text-sm"><input type="checkbox" checked={above} onChange={(e) => setAbove(e.target.checked)} />Above 200-day average</label>
        <span className="muted text-xs">{sorted.length} shown</span>
      </div>
      <div className="card overflow-x-auto !p-0"><table className="tbl max-sm:[&_td]:!px-2 max-sm:[&_th]:!px-2">
        <thead><tr><th onClick={() => by("s")}>Symbol{mark("s")}</th><th className="num" onClick={() => by("stn")}>Days{mark("stn")}</th><th className="num" onClick={() => by("c")}>Close{mark("c")}</th><th className="num" onClick={() => by("stl")}>Line{mark("stl")}</th><th className="num" onClick={() => by(gap)}>Away</th><th className="num" onClick={() => by("d200")}>vs 200-day{mark("d200")}</th><th className="num" onClick={() => by("rs6")}>Strength{mark("rs6")}</th><th onClick={() => by("sec")}>Sector{mark("sec")}</th></tr></thead>
        <tbody>{sorted.slice(0, limit).map((r) => (
          <tr key={r.s}><td><Link to={`/stock/${r.s}`} className="font-medium hover:underline">{r.s}</Link><div><span className={r.std === 1 ? "tag-green" : "tag-rose"}>{r.std === 1 ? "Green" : "Red"}</span></div></td>
            <td className="num">{r.stn ?? "–"}</td><td className="num">{num(r.c, 1)}</td><td className="num">{num(r.stl, 1)}</td><td className="num">{pct(gap(r), 1, true)}</td>
            <td className={`num ${tone(r.d200)}`}>{pct(r.d200, 1, true)}</td><td className="num">{r.rs6 ?? "–"}</td><td className="max-w-40 truncate">{r.sec}</td></tr>))}
        </tbody></table></div>
      {sorted.length > limit && <button className="btn-ghost" onClick={() => setLimit(limit + 100)}>Show more ({sorted.length - limit} left)</button>}
      <p className="muted text-xs">Days: trading days in this colour, 1 = turned that day. Line: the Supertrend level, where the colour changes if the price closes beyond it. Strength: 6-month return against Nifty, ranked 0 to 100. Tap a heading to sort.</p>
    </div>
  );
}
