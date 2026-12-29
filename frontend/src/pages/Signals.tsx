import { Fragment, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { OiTag, Pick, Signal, SignalsFile, StrategyCard } from "../api";
import { OiLine } from "../components/Confirm";
import { FuturesDetail, OI_TAG, OiTagChip, SideTag } from "../components/Futures";
import FuturesView, { type FuturesTab } from "../components/FuturesView";
import { Cell, SwingCard } from "../components/Ideas";
import Levels from "../components/Levels";
import SupertrendView from "../components/SupertrendView";
import { CATEGORY_LABEL, ENTRY_LABEL, Loading, day, inr, num, signed, sizeSignal, useData, useSettings, useSort } from "../lib";

export default function Signals() {
  const { data, error } = useData<SignalsFile>("signals");
  const { data: st } = useData<{ strategies: StrategyCard[] }>("strategies");
  const { settings } = useSettings();
  const [params, setParams] = useSearchParams();
  const strategy = params.get("strategy") || "";
  const [cat, setCat] = useState("");
  const [dir, setDir] = useState("");
  const [sector, setSector] = useState("");
  const [q, setQ] = useState("");
  const [minHit, setMinHit] = useState(0);
  const [tag, setTag] = useState(""), [deliv, setDeliv] = useState(0), [uni, setUni] = useState("");
  const [open, setOpen] = useState<string | null>(null);
  const { data: picks } = useData<{ picks: Pick[] }>("picks");
  const tab = params.get("futures") as FuturesTab | null;
  const [other, setOther] = useState<"best" | "all">("best");
  const view = params.has("supertrend") ? "supertrend" : tab ? "futures" : strategy ? "all" : other;
  const setView = (v: "best" | "all") => { setOther(v); setParams({}); };
  const [limit, setLimit] = useState(25);

  const rows = useMemo(() => (data?.signals ?? []).filter((s) =>
    (!strategy || s.strategy === strategy) && (!dir || (s.direction ?? "long") === dir) && (!cat || s.category === cat) && (!sector || s.sector === sector) &&
    (!q || s.ticker.includes(q.toUpperCase()) || (s.name ?? "").toLowerCase().includes(q.toLowerCase())) &&
    (!tag || s.oi_tag === tag) && (!deliv || (s.deliv_x ?? 0) > deliv) && (!uni || (uni === "fno") === (s.market === "futures" || s.oi_known != null)) &&
    (!minHit || (!s.hit_rate.hidden && (s.hit_rate.rate ?? 0) >= minHit))), [data, strategy, dir, cat, sector, q, minHit, tag, deliv, uni]);
  const sectors = useMemo(() => [...new Set((data?.signals ?? []).map((s) => s.sector).filter(Boolean))].sort() as string[], [data]);
  const rr = (s: Signal) => sizeSignal(s, settings).rr_target1;
  const { sorted, by, mark } = useSort<Signal>(rows, (s) => s.backtest?.expectancy_r ?? -9);
  if (!data) return <Loading error={error} />;
  const counts: Record<string, number> = {};
  const fut = data.signals.filter((s) => s.market === "futures");
  const picksOf: Record<string, number> = {};
  const same = (s: Signal) => `${s.ticker} ${s.direction ?? "long"} ${s.date}`;
  data.signals.forEach((s) => (picksOf[same(s)] = (picksOf[same(s)] ?? 0) + 1));
  const Multi = ({ s }: { s: Signal }) => picksOf[same(s)] > 1 ? <span className="tag-sky ml-1 whitespace-nowrap">{picksOf[same(s)]} strategies</span> : null;
  data.signals.forEach((s) => (counts[s.strategy] = (counts[s.strategy] ?? 0) + 1));

  return (
    <div className="space-y-3">
      <div>
        <h1 className="text-xl font-semibold">Swing ideas</h1>
        <p className="mt-1 text-sm">From the {day(data.date)} close, for the next session. Hold for days to weeks.</p>
        <p className="muted text-xs">Quantities use {inr(settings.capital, 0)} capital and {settings.risk_pct}% risk per trade.</p>
      </div>
      <div className="flex flex-wrap gap-1">
        <button className={`chip ${view === "best" ? "chip-on" : ""}`} onClick={() => setView("best")}>Best {picks?.picks.length ?? 10}</button>
        <button className={`chip ${view === "futures" ? "chip-on" : ""}`} onClick={() => setParams({ futures: "signals" })}>Futures ({fut.length})</button>
        <button className={`chip ${view === "supertrend" ? "chip-on" : ""}`} onClick={() => setParams({ supertrend: "1" })}>Supertrend</button>
        <button className={`chip ${view === "all" ? "chip-on" : ""}`} onClick={() => setView("all")}>All {data.signals.length} signals</button>
      </div>
      {view === "supertrend" ? <SupertrendView signals={data.signals.filter((s) => s.strategy === "supertrend")} card={st?.strategies.find((x) => x.key === "supertrend")} /> : view === "futures" ? <FuturesView file={data} list={st?.strategies.filter((x) => x.market === "futures") ?? []} tab={tab ?? "signals"} setTab={(t) => setParams({ futures: t })} /> : view === "best" ? (!picks ? <Loading /> : <div className="grid items-start gap-2 lg:grid-cols-2">{picks.picks.map((x) => <SwingCard key={x.symbol} p={x} />)}</div>) : <>
      <div className="-mx-3 flex gap-1 overflow-x-auto px-3 pb-1 sm:flex-wrap">
        <button className={`chip ${!strategy ? "chip-on" : ""}`} onClick={() => setView("all")}>All ({data.signals.length})</button>
        {st?.strategies.map((x) => (
          <button key={x.key} className={`chip ${strategy === x.key ? "chip-on" : ""}`} disabled={!counts[x.key]}
            onClick={() => setParams({ strategy: x.key })}>{x.number}. {x.name} ({counts[x.key] ?? 0})</button>
        ))}
      </div>
      <div className="flex flex-wrap gap-2">
        <input className="input w-36" placeholder="Search symbol" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="input" value={dir} onChange={(e) => setDir(e.target.value)}>
          <option value="">Buys and shorts</option><option value="long">Buys only</option><option value="short">Shorts only</option>
        </select>
        <select className="input" value={cat} onChange={(e) => setCat(e.target.value)}>
          <option value="">All categories</option><option value="trend">Trend</option><option value="mean_reversion">Mean reversion</option>
        </select>
        <select className="input max-w-48" value={sector} onChange={(e) => setSector(e.target.value)}>
          <option value="">All sectors</option>{sectors.map((x) => <option key={x}>{x}</option>)}
        </select>
        <select className="input" value={minHit} onChange={(e) => setMinHit(Number(e.target.value))}>
          <option value={0}>Any hit rate</option>{[30, 40, 50, 60, 70].map((v) => <option key={v} value={v}>Hit rate ≥ {v}%</option>)}
        </select>
        <select className="input" aria-label="Stocks" value={uni} onChange={(e) => setUni(e.target.value)}>
          <option value="">All stocks</option><option value="fno">F&amp;O stocks only</option><option value="other">Not in F&amp;O</option>
        </select>
        <select className="input" aria-label="Open interest tag" value={tag} onChange={(e) => setTag(e.target.value)}>
          <option value="">Any OI tag</option>{(Object.keys(OI_TAG) as OiTag[]).map((k) => <option key={k} value={k}>{OI_TAG[k].label}</option>)}
        </select>
        <select className="input" aria-label="Delivery" value={deliv} onChange={(e) => setDeliv(Number(e.target.value))}>
          <option value={0}>Any delivery</option><option value={1}>Delivery above normal</option><option value={1.5}>Delivery over 1.5x</option><option value={2}>Delivery over 2x</option>
        </select>
        <span className="muted self-center text-xs">{sorted.length} shown</span>
      </div>
      {(tag || deliv > 0) && <p className="text-xs">Only F&amp;O stocks have these figures. <Link className="underline" to="/strategies?tab=filters">Did filtering this way help in testing?</Link></p>}
      <div className="space-y-2 sm:hidden">
        {sorted.slice(0, limit).map((s) => {
          const id = s.ticker + s.strategy, z = sizeSignal(s, settings);
          return (
            <div key={id} className="card !p-3">
              <div className="flex items-baseline gap-2"><Link to={`/stock/${s.ticker}`} className="font-semibold hover:underline">{s.ticker}</Link>{s.market === "futures" && <SideTag s={s} />}<Multi s={s} /><span className="muted truncate text-xs">{s.strategy_name}</span></div>
              <div className="mt-1 grid grid-cols-4 gap-2 text-sm"><Cell label="Entry">{num(s.entry_trigger, 1)}</Cell><Cell label="SL" cls="neg">{num(s.stop, 1)}</Cell><Cell label="Target 1" cls="pos">{num(s.target1, 1)}</Cell><Cell label={z.lots == null ? "Quantity" : "Lots"}>{z.lots == null ? z.qty : z.lots || "Too big"}</Cell></div>
              <div className="mt-2"><OiLine s={s} /></div>
              <button className="mt-1 text-xs underline" aria-expanded={open === id} onClick={() => setOpen(open === id ? null : id)}>{open === id ? "Less" : "Details"}</button>
              {open === id && <div className="mt-2 space-y-2 text-sm">{s.market === "futures" ? <FuturesDetail s={s} /> : <><p>{s.rationale}</p><Levels s={s} /></>}</div>}
            </div>
          );
        })}
      </div>
      <div className="card hidden overflow-x-auto !p-0 sm:block">
        <table className="tbl">
          <thead><tr>
            <th onClick={() => by("ticker")}>Symbol{mark("ticker")}</th>
            <th onClick={() => by("strategy_name")}>Strategy{mark("strategy_name")}</th>
            <th className="num" onClick={() => by("close")}>Price{mark("close")}</th>
            <th className="num" onClick={() => by("entry_trigger")}>Entry{mark("entry_trigger")}</th>
            <th className="num">Stop</th><th className="num">T1</th><th className="num">T2</th>
            <th className="num" onClick={() => by(rr)}>R:R{mark(rr)}</th>
            <th className="num">Qty</th>
            <th className="num" onClick={() => by((s: Signal) => s.deliv_x ?? -1)}>Delivery</th>
            <th className="num" onClick={() => by((s: Signal) => (s.hit_rate.hidden ? null : s.hit_rate.rate))}>Hit rate</th>
            <th className="num" onClick={() => by((s: Signal) => s.backtest?.expectancy_r ?? -9)}>Exp. R</th>
            <th onClick={() => by("sector")}>Sector{mark("sector")}</th>
          </tr></thead>
          <tbody>
            {sorted.slice(0, limit).map((s) => {
              const id = s.ticker + s.strategy;
              const z = sizeSignal(s, settings);
              return (
                <Fragment key={id}>
                  <tr className="cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800/50" onClick={() => setOpen(open === id ? null : id)}>
                    <td><Link to={`/stock/${s.ticker}`} onClick={(e) => e.stopPropagation()} className="font-medium hover:underline">{s.ticker}</Link><Multi s={s} />{s.oi_tag && <div><OiTagChip tag={s.oi_tag} /></div>}</td>
                    <td><span className="muted">{s.number}.</span> {s.strategy_name} {s.market === "futures" ? <SideTag s={s} /> : <span className="muted text-xs">{CATEGORY_LABEL[s.category]}</span>}</td>
                    <td className="num">{num(s.close)}</td>
                    <td className="num">{num(s.entry_trigger)} <span className="muted text-[10px]">{ENTRY_LABEL[s.entry_type]}</span></td>
                    <td className="num neg">{num(s.stop)}</td><td className="num pos">{num(s.target1)}</td><td className="num pos">{num(s.target2)}</td>
                    <td className="num">{num(z.rr_target1)}</td>
                    <td className="num">{z.lots == null ? <>{z.qty}{z.capped ? "*" : ""}</> : z.lots ? `${z.lots} lot${z.lots === 1 ? "" : "s"}` : "Too big"}</td>
                    <td className="num">{s.deliv_x == null ? "–" : `${num(s.deliv_x, 1)}x`}</td>
                    <td className="num">{s.hit_rate.hidden ? <span className="muted">n&lt;50</span> : `${s.hit_rate.rate}%`}</td>
                    <td className="num">{signed(s.backtest?.expectancy_r)}</td>
                    <td className="max-w-40 truncate">{s.sector}</td>
                  </tr>
                  {open === id && (
                    <tr><td colSpan={13} className="!whitespace-normal bg-slate-50 dark:bg-slate-900/60">
                      <div className="sticky left-0 max-w-[min(100vw-40px,960px)] space-y-2 py-2">
                        {s.market === "futures" ? <FuturesDetail s={s} /> : <><div className="text-sm">{s.rationale}</div>
                        <OiLine s={s} />
                        <Levels s={s} />
                        <div className="muted text-xs">Hit rate: {s.hit_rate.hidden ? s.hit_rate.reason : `${s.hit_rate.rate}% ${s.hit_rate.outcome} across ${s.hit_rate.sample} similar past signals (${s.hit_rate.matched_on.join(", ")})`}</div>
                        {s.ml_prob != null && <div className="muted text-xs">Model probability (phase 2, calibrated): {s.ml_prob}% · <a className="underline" href="#/model">how good is the model?</a></div>}
                        {s.backtest && <div className="muted text-xs">Strategy backtest {s.backtest.start}–{s.backtest.end}: {s.backtest.trades} trades, win {s.backtest.win_rate}%, PF {num(s.backtest.profit_factor)}, out-of-sample {signed(s.backtest.oos_expectancy_r)}R{s.backtest.oos_flag ? ` ⚠ ${s.backtest.oos_flag}` : ""}</div>}</>}
                      </div>
                    </td></tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
      {sorted.length > limit && <button className="btn-ghost" onClick={() => setLimit(limit + 50)}>Show more ({sorted.length - limit} left)</button>}
      <p className="muted text-xs">* quantity capped at {settings.max_position_pct}% of capital. Mean-reversion T1 is today's estimate of the rule-based exit level; the stop is the 3× ATR disaster stop.</p></>}
    </div>
  );
}
