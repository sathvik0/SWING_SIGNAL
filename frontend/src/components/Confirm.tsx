import { useState } from "react";
import { Link } from "react-router-dom";
import type { ConfirmFile, ConfirmStrategy, FilterVerdict, OiTag, Signal } from "../api";
import { Loading, num, pct, per1000, rupees, tone, useData } from "../lib";
import { OI_TAG, OiTagChip } from "./Futures";

const FV: Record<FilterVerdict, { label: string; cls: string }> = {
  helped: { label: "Helped so far, not proven", cls: "tag-sky" },
  hurt: { label: "Made it worse", cls: "tag-rose" },
  unclear: { label: "No clear difference", cls: "tag-amber" },
  few: { label: "Too few trades to judge", cls: "tag-grey" },
};
const years = (d: ConfirmFile) => [`${d.start.slice(0, 4)}–${d.tune_end.slice(0, 4)}`, `${Number(d.tune_end.slice(0, 4)) + 1}–${d.validation_end.slice(0, 4)}`];
const money = (r: number | null | undefined) => (r == null ? "–" : rupees(r * 1000));

/** The day's futures and delivery figures, on a share signal. */
export function OiLine({ s }: { s: Signal }) {
  if (s.market === "futures" || s.oi_known == null) return null;
  if (!s.oi_known) return <p className="muted text-xs">Open interest and delivery for this day are not out yet. NSE publishes them late in the evening.</p>;
  return (
    <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs">
      <OiTagChip tag={s.oi_tag} />
      <span className="muted">OI {pct(s.oi_chg_pct, 1, true)}, delivery {s.deliv_x == null ? "not known" : `${num(s.deliv_x, 1)}x normal`}</span>
    </p>
  );
}

/** On a strategy's page: the same signals with each filter. */
export function ConfirmCard({ strategy }: { strategy: string }) {
  const { data } = useData<ConfirmFile>("confirm");
  const s = data?.strategies[strategy];
  if (!data || !s) return null;
  const [early, late] = years(data);
  const row = (name: string, x: ConfirmStrategy["base"], v?: FilterVerdict) => (
    <tr key={name}><td className="!whitespace-normal">{name}{v && <div><span className={FV[v].cls}>{FV[v].label}</span></div>}</td>
      {(["tuning", "validation"] as const).map((p) => <td key={p} className="num"><b className={tone(x[p].expectancy_r)}>{money(x[p].expectancy_r)}</b><div className="muted text-[11px]">{x[p].trades.toLocaleString("en-IN")} trades</div></td>)}</tr>
  );
  return (
    <div className="card space-y-2">
      <h2 className="font-semibold">With open interest and delivery filters</h2>
      <p className="muted text-xs">Average result per ₹1,000 risked, after costs, on F&amp;O stocks only and NSE's own prices, so these differ from the results above. Everything after {data.validation_end.slice(0, 4)} is locked for the final test.{s.outdated && " The rules have changed since this test."}</p>
      <table className="tbl max-sm:[&_td]:!px-2 max-sm:[&_th]:!px-2">
        <thead><tr><th>Filter</th><th className="num">{early}</th><th className="num">{late}</th></tr></thead>
        <tbody>{row("None", s.base)}{data.filters.map((f) => row(f.name, s.filters[f.key], s.filters[f.key].verdict))}</tbody>
      </table>
      <details className="text-xs"><summary className="muted cursor-pointer">By open interest tag</summary>
        <table className="tbl mt-1"><thead><tr><th>Tag</th><th className="num">{early}</th><th className="num">{late}</th></tr></thead>
          <tbody>{(Object.keys(OI_TAG) as OiTag[]).map((k) => <tr key={k}><td>{OI_TAG[k].label}</td>{(["tuning", "validation"] as const).map((p) => <td key={p} className="num">{money(s.tags[k][p].expectancy_r)} <span className="muted">({s.tags[k][p].trades.toLocaleString("en-IN")})</span></td>)}</tr>)}</tbody></table>
      </details>
      <Link to="/strategies?tab=filters" className="text-xs underline">All strategies and filters</Link>
    </div>
  );
}

/** Strategies page, third tab: every share strategy against one filter at a time. */
export function ConfirmList() {
  const { data, error } = useData<ConfirmFile>("confirm");
  const [key, setKey] = useState("long_buildup");
  if (!data) return <Loading error={error} />;
  const f = data.filters.find((x) => x.key === key) ?? data.filters[0];
  const [early, late] = years(data), v = f.verdicts;
  const list = Object.entries(data.strategies).sort(([, a], [, b]) => (b.filters[f.key].diff.both ?? -9) - (a.filters[f.key].diff.both ?? -9));
  return (
    <section className="space-y-3">
      <p className="text-sm">Do open interest and delivery make the share strategies better? Each one was run with and without the filter, on the same F&amp;O stocks and dates.</p>
      <div className="flex flex-wrap gap-1">{data.filters.map((x) => <button key={x.key} className={`chip ${x.key === f.key ? "chip-on" : ""}`} onClick={() => setKey(x.key)}>{x.name}</button>)}</div>
      <div className="card !p-3 text-sm">
        <p><b>{f.name}:</b> {f.rule}.</p>
        <p className="mt-1">Of {list.length} strategies it helped <b>{v.helped}</b>, made <b>{v.hurt}</b> worse, and made no clear difference to <b>{v.unclear}</b>. {v.few > 0 && <>For <b>{v.few}</b> there were too few trades to judge.</>}</p>
      </div>
      <div className="grid items-start gap-2 md:grid-cols-2 xl:grid-cols-3">{list.map(([k, s]) => {
        const x = s.filters[f.key];
        return (
          <Link key={k} to={`/strategies/${k}`} className="card block !p-3 hover:border-indigo-400">
            <div className="flex items-start justify-between gap-2"><b className="text-sm"><span className="muted">{s.number}.</span> {s.name}</b><span className={`${FV[x.verdict].cls} shrink-0`}>{FV[x.verdict].label}</span></div>
            <table className="mt-2 w-full text-sm tabular-nums"><thead className="muted text-[11px]"><tr><th className="text-left font-normal">Per ₹1,000 risked</th><th className="text-right font-normal">{early}</th><th className="text-right font-normal">{late}</th></tr></thead>
              <tbody>{([["Without", s.base], ["With filter", x]] as const).map(([n, y]) => <tr key={n}><td>{n}</td>{(["tuning", "validation"] as const).map((p) => <td key={p} className={`text-right font-semibold ${tone(y[p].expectancy_r)}`}>{money(y[p].expectancy_r)}</td>)}</tr>)}</tbody></table>
            <p className="muted mt-1 text-xs">Keeps {pct(x.kept_pct, 0)} of the trades ({x.both.trades.toLocaleString("en-IN")}).{x.diff.ci && <> Difference {per1000(x.diff.both)}, likely between {money(x.diff.ci[0])} and {money(x.diff.ci[1])}.</>}</p>
          </Link>
        );
      })}</div>
      <p className="muted text-xs">"Helped" needs a better result in both periods, at least 100 trades in each, and a likely range above zero. {data.judged} comparisons had enough trades, so about {num(data.chance, 0)} could look helpful by luck alone. A filter that helps can still leave a strategy losing money. Everything after {data.validation_end.slice(0, 4)} is locked for one final test.</p>
    </section>
  );
}
