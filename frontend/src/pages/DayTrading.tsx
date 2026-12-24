import { useState } from "react";
import { Link } from "react-router-dom";
import type { Idea, IntraStats, Intraday } from "../api";
import { IdeaCard } from "../components/Ideas";
import { Loading, VERDICT, clock, day, num, pct, per1000, tone, useData } from "../lib";
import { useRefresh } from "../refresh";
import { dayStatus, marketHours, today, usable } from "../status";

const VIEWS = {
  take: { label: "Can still take", states: ["enter", "wait"] },
  live: { label: "In progress", states: ["active"] },
  done: { label: "Finished", states: ["target", "stopped", "closed"] },
  missed: { label: "Missed", states: ["late", "expired"] },
} as const;
type View = keyof typeof VIEWS;

export default function DayTrading() {
  const { data, error } = useData<Intraday>("intraday");
  const { now } = useRefresh();
  const [seg, setSeg] = useState("breakout");
  if (!data) return <Loading error={error} />;
  const live = data.live, bt = data.backtest;
  const isToday = live?.date === today(now);
  const stale = !usable(live, now);
  const best = live && isToday ? live.best.map((k) => live.ideas.find((x) => `${x.symbol}|${x.setup}` === k)!).filter(Boolean) : [];
  const keys = Object.keys(data.setups).filter((k) => data.setups[k].segment === seg);
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-xl font-semibold">Day trading</h1>
        <p className="mt-1 text-sm">Enter from 9:45 AM to 1:30 PM, out by 3:15 PM. Nifty 100 stocks.</p>
      </div>
      {bt && (
        <div className="card !p-3 text-sm"><b>Practise on paper first.</b> Over the last {bt.days} trading days, all {Object.keys(data.setups).length} setups together averaged <b className={tone(bt.total.all.avg_r)}>{per1000(bt.total.all.avg_r)}</b> after costs.
          Trading with the market and sector did better (<span className={tone(bt.total.aligned.avg_r)}>{per1000(bt.total.aligned.avg_r)}</span>) but still did not make money overall.</div>
      )}
      {live?.plan_stale && isToday && <div className="card !p-3 text-sm neg">The daily prices are from {day(data.based_on)}, but the last session was {day(live.prev_session)}. Nothing is recommended until they catch up. Refresh again later.</div>}
      {live && isToday && marketHours(now) && stale && <div className="card !p-3 text-sm neg">These prices are old ({dayStatus(live, now).label}). Tap Refresh next to Day trading before using any level.</div>}

      <section>
        <h2 className="mb-2 font-semibold">Best right now</h2>
        {best.length > 0 && marketHours(now) ? <div className="grid items-start gap-2 lg:grid-cols-2">{best.map((x) => <IdeaCard key={x.symbol} x={x} data={data} stale={stale} />)}</div>
          : <div className="card !p-3 text-sm">{!marketHours(now) ? "The market is closed." : !isToday ? "Not updated today yet. From 9:45 AM, tap Refresh next to Day trading." : live!.phase === "manage" || live!.phase === "closed" ? "No new entries after 1:30 PM." : "Nothing passes every check: the setup must have held up in testing, with the Nifty and the sector moving the same way."}</div>}
      </section>

      <section className="space-y-3">
        <h2 className="font-semibold">Strategies by type</h2>
        <div className="flex gap-1 overflow-x-auto">
          {Object.entries(data.segments).map(([k, s]) => <button key={k} className={`chip ${seg === k ? "chip-on" : ""}`} onClick={() => setSeg(k)}>{s.name} ({Object.values(data.setups).filter((x) => x.segment === k).length})</button>)}
        </div>
        <p className="muted text-sm">{data.segments[seg].plain}</p>
        {keys.map((k) => <Setup key={k} k={k} data={data} ideas={live ? live.ideas.filter((x) => x.setup === k) : []} when={live ? (isToday ? "today" : day(live.date)) : null} stale={stale} />)}
      </section>

      {live && <details className="card !p-3 text-sm">
        <summary className="cursor-pointer font-semibold">Sectors at {clock(live.as_of)}, {day(live.date)}</summary>
        <ul className="mt-2 grid gap-x-6 gap-y-1 sm:grid-cols-2">{live.sectors.map((x) => <li key={x.sector} className="flex justify-between gap-2"><span className="truncate">{x.sector}</span><b className={`tabular-nums ${tone(x.move_pct)}`}>{pct(x.move_pct, 2, true)}</b></li>)}</ul>
      </details>}
      <Watchlist data={data} />
    </div>
  );
}

function Setup({ k, data, ideas, when, stale }: { k: string; data: Intraday; ideas: Idea[]; when: string | null; stale: boolean }) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState<View>("take");
  const [all, setAll] = useState(false);
  const s = data.setups[k], b = data.backtest?.setups[k], v = b?.aligned.verdict ?? "few";
  const by = (w: View) => ideas.filter((x) => (VIEWS[w].states as readonly string[]).includes(x.state));
  const rows = by(view), n = by("take").length;
  return (
    <div className="card !p-3">
      <button className="flex w-full items-start gap-2 text-left" aria-expanded={open} onClick={() => setOpen(!open)}>
        <div className="min-w-0 flex-1">
          <div className="font-semibold">{s.name}</div>
          <div className="mt-1 flex flex-wrap items-center gap-2 text-xs"><span className={VERDICT[v].cls}>{VERDICT[v].label}</span>
            {when && <span className="muted">{ideas.length} {when}, {n} can still be taken</span>}</div>
        </div>
        <span className="muted">{open ? "▴" : "▾"}</span>
      </button>
      {open && (
        <div className="mt-3 space-y-3 border-t border-slate-100 pt-3 dark:border-slate-800">
          <p className="text-sm">{s.rule}</p>
          {b && <div className="overflow-x-auto"><table className="tbl">
            <thead><tr><th>Last {data.backtest!.days} days</th><th className="num">Trades</th><th className="num">Won</th><th className="num">Per ₹1,000</th></tr></thead>
            <tbody><Result name="With the market" s={b.aligned} /><Result name="Against it" s={b.not_aligned} /></tbody>
          </table></div>}
          {b && b.aligned.trades > 0 && <p className="muted text-xs">With the market, first half of the period {per1000(b.aligned.first_half_r)}, second half {per1000(b.aligned.second_half_r)}, average day {per1000(b.aligned.day_avg_r)}.</p>}
          {ideas.length > 0 && <>
            <div className="flex gap-1 overflow-x-auto">{(Object.keys(VIEWS) as View[]).map((w) => <button key={w} className={`chip ${view === w ? "chip-on" : ""}`} onClick={() => { setView(w); setAll(false); }}>{VIEWS[w].label} ({by(w).length})</button>)}</div>
            <div className="grid items-start gap-2 lg:grid-cols-2">{(all ? rows : rows.slice(0, 6)).map((x) => <IdeaCard key={x.symbol} x={x} data={data} stale={stale} />)}</div>
            {rows.length === 0 && <p className="muted text-sm">None.</p>}
            {!all && rows.length > 6 && <button className="btn-ghost" onClick={() => setAll(true)}>Show all {rows.length}</button>}
          </>}
        </div>
      )}
    </div>
  );
}

function Result({ name, s }: { name: string; s: IntraStats }) {
  return <tr><td>{name}</td><td className="num">{s.trades}</td><td className="num">{s.trades ? pct(s.win_rate, 0) : "–"}</td>
    <td className={`num ${tone(s.avg_r)}`}>{s.avg_r == null ? "–" : per1000(s.avg_r).replace(" per ₹1,000 risked", "")}</td></tr>;
}

function Watchlist({ data }: { data: Intraday }) {
  const rows = data.watchlist.filter((w) => w.preopen);
  return (
    <details className="card !p-3 text-sm">
      <summary className="cursor-pointer font-semibold">Levels known before the open ({rows.length} stocks)</summary>
      <p className="muted mt-2 text-xs">Previous-day breakouts for the session after {day(data.based_on)}. Every other setup gets its levels from 9:45 AM. If a level breaks before 9:45, skip it.</p>
      <div className="mt-2 overflow-x-auto"><table className="tbl">
        <thead><tr><th>Stock</th><th></th><th className="num">Entry</th><th className="num">SL</th><th className="num">Target 1</th><th className="num">Target</th></tr></thead>
        <tbody>{rows.map((w) => (
          <tr key={w.symbol}><td><Link className="font-medium hover:underline" to={`/stock/${w.symbol}`}>{w.symbol}</Link></td>
            <td className={w.side === "long" ? "pos" : "neg"}>{w.side === "long" ? "Buy" : "Short"}</td><td className="num">{num(w.preopen!.entry)}</td>
            <td className="num neg">{num(w.preopen!.stop)}</td><td className="num">{num(w.preopen!.target1)}</td><td className="num pos">{num(w.preopen!.target)}</td></tr>
        ))}</tbody>
      </table></div>
    </details>
  );
}
