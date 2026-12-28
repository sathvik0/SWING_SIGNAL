import { useState } from "react";
import { Link } from "react-router-dom";
import type { Coverage as Data, CoverageSource } from "../api";
import Stat from "../components/Stat";
import { Loading, day, useData } from "../lib";

const SHORT: Record<string, string> = {
  fo: "Futures & OI", delivery: "Delivery", bundle: "Cash prices", ban: "Ban list", "^NSEI": "Nifty 50", "^INDIAVIX": "India VIX",
};
const STATUS: Record<string, { label: string; cls: string }> = {
  missing: { label: "No file", cls: "tag-rose" }, error: { label: "Failed, will retry", cls: "tag-amber" },
  pending: { label: "Not published yet", cls: "tag-grey" },
};
const count = (n: number, one: string, many = one + "s") => `${n.toLocaleString("en-IN")} ${n === 1 ? one : many}`;
const longDay = (d: string | null) => (!d ? "–" : new Date(d + "T00:00:00Z").toLocaleDateString("en-IN", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" }));

export default function Coverage() {
  const { data: c, error } = useData<Data>("coverage");
  const [src, setSrc] = useState("");
  const [all, setAll] = useState(false);
  if (!c) return <Loading error={error} />;
  const nse = c.sources.filter((s) => s.provider === "NSE");
  const left = Math.max(...nse.map((s) => s.not_loaded));
  const lost = c.sources.reduce((n, s) => n + s.gaps - s.waiting, 0);
  const waiting = c.sources.reduce((n, s) => n + s.waiting, 0);
  const years = [...new Set(c.sources.flatMap((s) => Object.keys(c.grid[s.key] ?? {})))].sort().reverse();
  const gaps = c.gaps.filter((g) => !src || g.source === src);
  return (
    <div className="space-y-4">
      <div>
        <Link to="/more" className="text-sm text-indigo-600 dark:text-indigo-400">← More</Link>
        <h1 className="text-xl font-semibold">Data coverage</h1>
        <p className="muted text-sm">Which days of data the scanner has, and which are missing. Gaps are shown as gaps; nothing is filled in or estimated.</p>
      </div>

      <div className={`card text-sm ${left ? "border-sky-400" : lost ? "border-amber-400" : "border-emerald-400"}`}>
        {left > 0
          ? <><b>History is still downloading.</b> About {count(left, "older day")} to go. It works backwards from today, so recent days are already here.</>
          : lost === 0 ? <><b>Complete.</b> Every trading day since {longDay(c.from)} is loaded.</>
          : <><b>{count(lost, "gap")}</b> since {longDay(c.from)}, listed below. Nothing is calculated from the missing days.</>}
        {waiting > 0 && <> {count(waiting, "recent file")} {waiting === 1 ? "is" : "are"} not published yet.</>}
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="F&O stocks" value={c.fno.count} sub={c.fno.date ? `on ${day(c.fno.date)}` : "not loaded"} />
        <Stat label="Ever in F&O" value={c.fno.ever} sub="in the days loaded" />
        <Stat label="Futures data from" value={longDay(nse[0].first)} sub={`to ${day(nse[0].last)}`} />
        <Stat label="Added by hand" value={c.manual_files} sub="files" />
      </div>

      <section>
        <h2 className="mb-2 font-semibold">By source</h2>
        <div className="grid gap-2 md:grid-cols-2">{c.sources.map((s) => <SourceCard key={s.key} s={s} />)}</div>
      </section>

      <section className="card">
        <h2 className="font-semibold">By year</h2>
        <p className="muted mb-2 text-xs">Share of trading days loaded. “…” means still downloading.</p>
        <div className="overflow-x-auto">
          <table className="tbl">
            <thead><tr><th>Year</th>{c.sources.map((s) => <th key={s.key} className="!text-right">{SHORT[s.key] ?? s.key}</th>)}</tr></thead>
            <tbody>{years.map((y) => (
              <tr key={y}><td>{y}</td>{c.sources.map((s) => {
                const v = c.grid[s.key]?.[y];
                const known = v ? v.ok + v.gap : 0;
                return (
                  <td key={s.key} className="num" title={v ? `${v.ok} loaded, ${v.gap} gaps, ${v.todo} to download` : ""}>
                    {!v ? "–" : !known ? <span className="muted">…</span>
                      : <span className={v.gap ? (v.gap / known > 0.02 ? "neg" : "text-amber-600 dark:text-amber-400") : "pos"}>
                        {v.gap ? `${((100 * v.ok) / known).toFixed(1)}%` : "100%"}{v.todo > 0 && <span className="muted"> …</span>}</span>}
                  </td>);
              })}</tr>))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <h2 className="mb-2 font-semibold">Gaps by date ({c.gaps_total})</h2>
        <div className="mb-2 flex flex-wrap gap-1.5">
          {["", ...c.sources.filter((s) => s.gaps).map((s) => s.key)].map((k) => (
            <button key={k} className={`chip ${src === k ? "chip-on" : ""}`} onClick={() => setSrc(k)}>{k ? SHORT[k] ?? k : "All"}</button>))}
        </div>
        {gaps.length === 0 ? <div className="muted text-sm">No gaps.</div> : (
          <ul className="divide-y divide-slate-100 text-sm dark:divide-slate-800">
            {gaps.slice(0, all ? undefined : 15).map((g) => (
              <li key={g.date + g.source} className="flex flex-wrap items-center gap-x-2 gap-y-0.5 py-1.5">
                <span className="w-28 tabular-nums">{longDay(g.date)}</span><span>{SHORT[g.source] ?? g.source}</span>
                <span className={STATUS[g.status]?.cls}>{STATUS[g.status]?.label ?? g.status}</span>
                {g.detail && g.status === "error" && <span className="muted w-full text-xs break-words">{g.detail}</span>}
              </li>))}
          </ul>)}
        {gaps.length > 15 && <button className="btn-ghost mt-2" onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${gaps.length}`}</button>}
        {c.gaps_total > c.gaps.length && <p className="muted mt-2 text-xs">Only the latest {c.gaps.length} are listed.</p>}
      </section>

      <section className="card text-sm">
        <h2 className="mb-1 font-semibold">F&O list changes since {longDay(c.fno.since)}</h2>
        <p><b>Joined:</b> {c.fno.joined.join(", ") || "none"}</p>
        <p><b>Left:</b> {c.fno.left.join(", ") || "none"}</p>
        <p className="muted mt-1 text-xs">F&O backtests will use the list as it was on each past day, including companies that have since left or been delisted.</p>
      </section>

      <details className="card text-sm">
        <summary className="cursor-pointer font-semibold">Checks on splits and stock-level gaps</summary>
        <p className="mt-2">{count(c.actions.confirmed, "split or bonus", "splits and bonuses")} of F&O stocks confirmed by the price move that day, and used to adjust prices and open interest.</p>
        {c.actions.detected.length > 0 && <>
          <p className="mt-2">Missing from NSE’s notices, but clear from the price and open interest, so also adjusted for:</p>
          <ul className="muted ml-4 list-disc text-xs">{c.actions.detected.map((a) => <li key={a.symbol + a.ex_date}>{a.symbol}, {longDay(a.ex_date)}: {a.factor} new shares for each old one</li>)}</ul></>}
        {c.actions.unconfirmed.length > 0 && <>
          <p className="mt-2">Announced, but the price did not move that way on the day, so not applied (usually postponed):</p>
          <ul className="muted ml-4 list-disc text-xs">{c.actions.unconfirmed.slice(0, 20).map((a) => <li key={a.symbol + a.ex_date + a.purpose}>{a.symbol}, {longDay(a.ex_date)}: {a.purpose}</li>)}</ul></>}
        {c.stocks.length > 0 && <>
          <p className="mt-2">F&O stocks with days missing inside files that did load:</p>
          <ul className="muted ml-4 list-disc text-xs">{c.stocks.map((s) => <li key={s.symbol}>{s.symbol}: {count(s.no_price, "day")} without a cash price, {count(s.no_delivery, "day")} without delivery, of {s.days}</li>)}</ul></>}
      </details>

      <details className="card text-sm">
        <summary className="cursor-pointer font-semibold">Filling a gap by hand</summary>
        <p className="mt-2">Needs the full app on a computer. Download the day’s file from NSE’s website (All Reports), keep its original name, put it in a folder and run:</p>
        <pre className="my-2 overflow-x-auto rounded bg-slate-100 p-2 text-xs dark:bg-slate-800">python -m backend.data.fno_cli import my-folder</pre>
        <p className="muted text-xs">Names it knows: BhavCopy_NSE_FO_0_0_0_YYYYMMDD_F_0000.csv.zip or foDDMMMYYYYbhav.csv.zip (futures), sec_bhavdata_full_DDMMYYYY.csv or MTO_DDMMYYYY.DAT (delivery), PRDDMMYY.zip (cash prices and corporate actions), fo_secban_DDMMYYYY.csv (ban list).</p>
      </details>
    </div>
  );
}

function SourceCard({ s }: { s: CoverageSource }) {
  const total = s.ok + s.gaps + s.not_loaded;
  return (
    <div className="card !p-3">
      <div className="flex items-start justify-between gap-2">
        <div className="text-sm font-medium">{s.label}</div>
        <span className="muted text-xs whitespace-nowrap">{s.provider}</span>
      </div>
      <div className="my-2 flex h-1.5 overflow-hidden rounded bg-slate-200 dark:bg-slate-800">
        <div className="bg-emerald-500" style={{ width: `${(100 * s.ok) / (total || 1)}%` }} />
        <div className="bg-rose-500" style={{ width: `${(100 * s.gaps) / (total || 1)}%` }} />
      </div>
      <div className="muted text-xs">
        {s.ok ? <>{count(s.ok, "day")}, {longDay(s.first)} to {longDay(s.last)}</> : "Nothing loaded yet"}
        {s.gaps > 0 && <> · <span className="neg">{count(s.gaps, "gap")}</span></>}
        {s.not_loaded > 0 && <> · {count(s.not_loaded, "day")} to download</>}
      </div>
    </div>
  );
}
