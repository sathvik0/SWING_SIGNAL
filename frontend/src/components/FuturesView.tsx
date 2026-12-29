import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { FnoFile, FnoRow, OiTag, Signal, SignalsFile, SqueezeRow, StrategyCard } from "../api";
import { Loading, day, num, pct, tone, useData, useSort } from "../lib";
import { FuturesCard, OI_TAG, OiTagChip, futVerdict } from "./Futures";
import { Cell } from "./Ideas";

export type FuturesTab = "signals" | "squeeze" | "oi";
const HOLDS: [string, string][] = [["swing", "Up to 10 days"], ["short", "Up to 5 days"], ["positional_ema", "Up to 30 days, 20-day average trail"], ["positional_atr", "Up to 30 days, ATR trail"]];

/** Futures part of the Swing page: signals, squeezes still waiting, and the OI table. */
export default function FuturesView({ file, list, tab, setTab }: { file: SignalsFile; list: StrategyCard[]; tab: FuturesTab; setTab: (t: FuturesTab) => void }) {
  const { data: w, error } = useData<FnoFile>("fno");
  const signals = file.signals.filter((s) => s.market === "futures");
  const date = file.fno?.date ?? null;
  const tabs: [FuturesTab, string][] = [["signals", `Signals (${signals.length})`], ["squeeze", `Squeeze watchlist${w ? ` (${w.squeeze.length})` : ""}`], ["oi", "OI buildup"]];
  if (!date) return <p className="text-sm">No futures files are loaded yet.</p>;
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1">{tabs.map(([k, label]) => <button key={k} className={`chip ${tab === k ? "chip-on" : ""}`} onClick={() => setTab(k)}>{label}</button>)}</div>
      <p className="text-sm">From NSE's futures files of <b>{day(date)}</b>. They come out in the evening, so the next list is ready after midnight.</p>
      {file.fno?.deliv_date === null && <p className="text-sm">Delivery figures for that day are not out yet, so strategies 22 and 23 have not been checked.</p>}
      {tab === "signals" ? <SignalList signals={signals} all={file.signals} list={list} />
        : !w ? <Loading error={error} /> : tab === "squeeze" ? <Squeeze rows={w.squeeze} card={list.find((x) => x.key === "squeeze_oi")} /> : <OiTable w={w} />}
    </div>
  );
}

function SignalList({ signals, all, list }: { signals: Signal[]; all: Signal[]; list: StrategyCard[] }) {
  const [dir, setDir] = useState(""), [tag, setTag] = useState(""), [strat, setStrat] = useState(""), [hold, setHold] = useState("swing");
  const good = list.filter((x) => futVerdict(x.backtest).label.startsWith("Best"));
  const others = (s: Signal) => all.filter((o) => o.ticker === s.ticker && o.strategy !== s.strategy && o.date === s.date && (o.direction ?? "long") === s.direction).map((o) => o.strategy_name);
  const rows = signals.filter((s) => (!dir || s.direction === dir) && (!tag || s.oi_tag === tag) && (!strat || s.strategy === strat))
    .map((s) => ({ s, also: others(s) })).sort((a, b) => b.also.length - a.also.length || a.s.number - b.s.number || a.s.ticker.localeCompare(b.s.ticker));
  return (
    <>
      <p className="text-sm">For paper trading only. Futures can lose more than you put in, and {good.length ? `only ${good.map((x) => x.name).join(", ")} has held up in testing so far` : "none of these strategies is proven"}. See <Link className="underline" to="/strategies">Strategies</Link> for the results.</p>
      <div className="flex flex-wrap gap-2">
        <select className="input" aria-label="Direction" value={dir} onChange={(e) => setDir(e.target.value)}><option value="">Buys and shorts</option><option value="long">Buys only</option><option value="short">Shorts only</option></select>
        <select className="input max-w-56" aria-label="Holding period" value={hold} onChange={(e) => setHold(e.target.value)}>{HOLDS.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>
        <select className="input" aria-label="Open interest tag" value={tag} onChange={(e) => setTag(e.target.value)}><option value="">Any OI tag</option>{(Object.keys(OI_TAG) as OiTag[]).map((k) => <option key={k} value={k}>{OI_TAG[k].label}</option>)}</select>
        <select className="input max-w-48" aria-label="Strategy" value={strat} onChange={(e) => setStrat(e.target.value)}><option value="">All strategies</option>{list.map((x) => <option key={x.key} value={x.key}>{x.number}. {x.name}</option>)}</select>
        <span className="muted self-center text-xs">{rows.length} shown</span>
      </div>
      {rows.length ? <div className="grid items-start gap-2 lg:grid-cols-2">{rows.map(({ s, also }) => <FuturesCard key={s.ticker + s.strategy} s={s} hold={hold} also={also} test={list.find((x) => x.key === s.strategy)?.holds?.[hold]?.[s.direction ?? "long"]} />)}</div>
        : <div className="card !p-3 text-sm">{signals.length ? "Nothing matches these filters." : "No futures signal that day. That is common: the rules are strict."}</div>}
    </>
  );
}

function useFilter<T extends FnoRow>(rows: T[]) {
  const [q, setQ] = useState(""), [sector, setSector] = useState("");
  const sectors = useMemo(() => [...new Set(rows.map((r) => r.sector).filter(Boolean))].sort() as string[], [rows]);
  const out = rows.filter((r) => (!sector || r.sector === sector) && (!q || r.symbol.includes(q.toUpperCase()) || (r.name ?? "").toLowerCase().includes(q.toLowerCase())));
  const ui = <>
    <input className="input w-36" placeholder="Search symbol" value={q} onChange={(e) => setQ(e.target.value)} />
    <select className="input max-w-48" aria-label="Sector" value={sector} onChange={(e) => setSector(e.target.value)}><option value="">All sectors</option>{sectors.map((x) => <option key={x}>{x}</option>)}</select>
  </>;
  return [out, ui] as const;
}

const PLACE = { inside: "Inside the bands", above: "Above the upper band", below: "Below the lower band" };

function Squeeze({ rows, card }: { rows: SqueezeRow[]; card?: StrategyCard }) {
  const [shown, ui] = useFilter(rows);
  const [order, setOrder] = useState<"tight" | "near">("tight"), [limit, setLimit] = useState(20);
  const near = (r: SqueezeRow) => Math.min(Math.abs(r.to_upper_pct ?? 99), Math.abs(r.to_lower_pct ?? 99));
  const sorted = [...shown].sort((a, b) => order === "near" ? near(a) - near(b) : (a.width_rank_pct ?? 99) - (b.width_rank_pct ?? 99) || near(a) - near(b));
  const v = card && futVerdict(card.backtest);
  return (
    <>
      <p className="text-sm">Quiet stocks that have <b>not triggered yet</b>. A signal needs a close outside a band, volume at least 2x normal and open interest up 3%, all on one day. Most never get there.{v && <> Strategy 20, which uses this: <span className={v.cls}>{v.label}</span></>}</p>
      <div className="flex flex-wrap gap-2">{ui}
        <select className="input" aria-label="Order" value={order} onChange={(e) => setOrder(e.target.value as "tight")}><option value="tight">Quietest first</option><option value="near">Closest to a band first</option></select>
        <span className="muted self-center text-xs">{sorted.length} shown</span></div>
      <div className="grid items-start gap-2 md:grid-cols-2 xl:grid-cols-3">{sorted.slice(0, limit).map((r) => (
        <div key={r.symbol} className="card !p-3">
          <div className="flex flex-wrap items-center gap-2"><Link to={`/stock/${r.symbol}`} className="font-semibold hover:underline">{r.symbol}</Link><OiTagChip tag={r.tag} />{r.banned && <span className="tag-rose">F&amp;O ban</span>}<span className="flex-1" /><span className="text-sm tabular-nums">{num(r.close, 1)}</span></div>
          <div className="mt-2 grid grid-cols-4 gap-2 text-sm">
            <Cell label="Upper band">{num(r.upper, 1)}</Cell><Cell label="Lower band">{num(r.lower, 1)}</Cell>
            <Cell label="Volume">{num(r.vol_x, 1)}x</Cell><Cell label="OI, 5 days" cls={tone(r.oi_5d_pct)}>{pct(r.oi_5d_pct, 1, true)}</Cell>
          </div>
          <p className="muted mt-1 text-xs">{PLACE[r.place]}{r.place === "inside" && <>, {pct(Math.abs(r.to_upper_pct ?? 0), 1)} to the upper and {pct(Math.abs(r.to_lower_pct ?? 0), 1)} to the lower</>}. Quiet for {r.tight_days} day{r.tight_days === 1 ? "" : "s"}{r.sessions_left < 5 && `; the setup ends in ${r.sessions_left} session${r.sessions_left === 1 ? "" : "s"} unless it goes quiet again`}.</p>
        </div>))}</div>
      {sorted.length > limit && <button className="btn-ghost" onClick={() => setLimit(limit + 40)}>Show more ({sorted.length - limit} left)</button>}
      <p className="muted text-xs">The bands move every day, so these levels are only a guide for the next session.</p>
    </>
  );
}

function OiTable({ w }: { w: FnoFile }) {
  const [shown, ui] = useFilter(w.stocks);
  const [tag, setTag] = useState<OiTag | "">(""), [limit, setLimit] = useState(30);
  const { sorted, by, mark } = useSort<FnoRow>(shown.filter((r) => !tag || r.tag === tag), "oi_chg_pct");
  const H = ({ k, children }: { k: keyof FnoRow; children: string }) => <th className="num" onClick={() => by(k)}>{children}{mark(k)}</th>;
  return (
    <>
      <p className="text-sm">Open interest (OI) is the number of futures contracts still open. The tag says what price and OI did together that day. It describes the day; it does not predict the next one.</p>
      <div className="flex flex-wrap gap-1">
        <button className={`chip ${!tag ? "chip-on" : ""}`} onClick={() => setTag("")}>All ({shown.length})</button>
        {(Object.keys(OI_TAG) as OiTag[]).map((k) => <button key={k} className={`chip ${tag === k ? "chip-on" : ""}`} onClick={() => setTag(k)}>{OI_TAG[k].label} ({shown.filter((r) => r.tag === k).length})</button>)}
      </div>
      <p className="muted text-xs">{tag ? OI_TAG[tag].plain : `Neutral means the price moved less than ${w.tags.price_pct}% or OI less than ${w.tags.oi_pct}%.`}</p>
      <div className="flex flex-wrap gap-2">{ui}</div>
      <div className="card overflow-x-auto !p-0"><table className="tbl max-sm:[&_td]:!px-2 max-sm:[&_th]:!px-2">
        <thead><tr><th onClick={() => by("symbol")}>Symbol{mark("symbol")}</th><H k="chg_pct">Price</H><H k="oi_chg_pct">OI</H><H k="oi_5d_pct">OI, 5 days</H><H k="vol_x">Volume</H><H k="deliv_pct">Delivery</H><H k="deliv_x">vs normal</H><H k="close">Close</H><H k="tag_days">Days tagged</H><th onClick={() => by("sector")}>Sector{mark("sector")}</th></tr></thead>
        <tbody>{sorted.slice(0, limit).map((r) => (
          <tr key={r.symbol}>
            <td><Link to={`/stock/${r.symbol}`} className="font-medium hover:underline">{r.symbol}</Link>{r.banned && <span className="tag-rose ml-1">Ban</span>}<div><OiTagChip tag={r.tag} /></div></td>
            <td className={`num ${tone(r.chg_pct)}`}>{pct(r.chg_pct, 1, true)}</td><td className="num">{pct(r.oi_chg_pct, 1, true)}</td><td className="num">{pct(r.oi_5d_pct, 1, true)}</td>
            <td className="num">{num(r.vol_x, 1)}x</td><td className="num">{pct(r.deliv_pct, 0)}</td><td className="num">{r.deliv_x == null ? "–" : `${num(r.deliv_x, 1)}x`}</td>
            <td className="num">{num(r.close, 1)}</td><td className="num">{r.tag_days}</td><td className="max-w-40 truncate">{r.sector ?? "–"}</td>
          </tr>))}</tbody>
      </table></div>
      {sorted.length > limit && <button className="btn-ghost" onClick={() => setLimit(limit + 100)}>Show more ({sorted.length - limit} left)</button>}
      <p className="muted text-xs">OI covers all expiries together, so moving to the next month doesn't look like a fall. Tap a heading to sort.</p>
    </>
  );
}
