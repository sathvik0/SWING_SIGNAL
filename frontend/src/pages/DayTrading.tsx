import { Fragment, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import type { IntraPick, IntraStats, IntraWatch, Intraday, Summary } from "../api";
import Stat from "../components/Stat";
import { Loading, inr, num, pct, signed, sizeFor, tone, useData, useSettings } from "../lib";

const STATUS_CLS: Record<string, string> = {
  waiting: "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-200",
  open: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  "target hit": "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200",
  "stopped out": "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-200",
};

export default function DayTrading() {
  const { data, error } = useData<Intraday>("intraday");
  const { data: s } = useData<Summary>("summary");
  if (!data) return <Loading error={error ?? undefined} />;
  const m = data.morning;
  const mk = data.market;
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Day trading</h1>
        <p className="muted text-xs">
          Nifty 100 intraday setups. Updated at 09:35 IST (after the opening range) and after the close (plan for the next
          session). Built {data.built}. Intraday trades only: enter 09:30–14:30, everything out by 15:15.
        </p>
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Nifty trend (daily)" value={mk.bias[0].toUpperCase() + mk.bias.slice(1)}
          cls={mk.bias === "bullish" ? "pos" : mk.bias === "bearish" ? "neg" : ""}
          sub={`${pct(mk.vs_sma20, 1, true)} vs 20 DMA · ${pct(mk.vs_sma200, 1, true)} vs 200 DMA`} />
        <Stat label={`Nifty close ${mk.date}`} value={num(mk.close)}
          sub={<><span className={tone(mk.chg_pct)}>{pct(mk.chg_pct, 2, true)}</span> · 5d <span className={tone(mk.chg_5d_pct)}>{pct(mk.chg_5d_pct, 1, true)}</span></>} />
        {m ? <>
          <Stat label={`Nifty at 09:30 (${m.date})`} value={pct(m.nifty.move_930_pct, 2, true)} cls={tone(m.nifty.move_930_pct)}
            sub={`gap ${pct(m.nifty.gap_pct, 2, true)} · range ${num(m.nifty.or_low, 0)}–${num(m.nifty.or_high, 0)}`} />
          <Stat label={`Nifty now (${m.as_of})`} value={pct(m.nifty.move_now_pct, 2, true)} cls={tone(m.nifty.move_now_pct)}
            sub={m.nifty.direction === "up" ? "Opened up: favour longs" : "Opened down: favour shorts"} />
        </> : <div className="card col-span-2 !p-3 text-sm">
          <div className="font-medium">Morning update not in yet</div>
          <div className="muted text-xs">The 09:35 IST run adds the opening range, Nifty and sector moves, and the live shortlist. Below is the plan for the {data.plan_for}.</div>
        </div>}
      </div>

      {m && <Morning data={data} />}
      <Sectors data={data} sectorsDaily={s?.sectors} />
      <Watchlist data={data} />
      <Backtest data={data} />

      <section className="card space-y-2 text-sm">
        <h2 className="font-semibold">How it works</h2>
        <ul className="list-disc space-y-1 pl-5 text-xs">
          {Object.entries(data.setups).map(([k, v]) => <li key={k}><b>{v.name}</b>: {v.rule}</li>)}
          <li><b>Direction</b> follows the stock's daily trend (close vs 20 and 50 DMA). Flat stocks are skipped.</li>
          <li><b>Aligned</b> means the Nifty 50 and the stock's sector were both moving the trade's way at 09:30.</li>
          <li><b>Shortlist</b> keeps only setups whose backtest in that alignment state averaged at least +0.03R after costs over 30+ trades; ranked by alignment, whether the sector's daily trend agrees (strong sector for longs, weak for shorts), backtest edge and how many setups agree.</li>
          <li>Prices from Yahoo can be delayed by a few minutes; check the live price with your broker before entering.</li>
        </ul>
      </section>
    </div>
  );
}

function Morning({ data }: { data: Intraday }) {
  const m = data.morning!;
  const { settings } = useSettings();
  const [open, setOpen] = useState<string | null>(null);
  const [showOthers, setShowOthers] = useState(false);
  const rows = showOthers ? [...m.shortlist, ...m.others] : m.shortlist;
  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 className="font-semibold">Shortlist for {m.date} <span className="muted text-xs font-normal">as of {m.as_of}</span></h2>
          <p className="muted text-xs">
            {m.shortlist.length} of {m.candidates} candidates passed the backtest filter. Status replays today's 5-minute bars
            with the backtest's fill rules. Quantities use {inr(settings.capital, 0)} and {settings.risk_pct}% risk; costs {m.cost_pct}% round trip.
          </p>
        </div>
        {m.others.length > 0 && <button className="btn-ghost text-xs" onClick={() => setShowOthers(!showOthers)}>
          {showOthers ? "Shortlist only" : `Show ${m.others.length} weaker candidates`}</button>}
      </div>
      {rows.length === 0 ? <div className="card muted text-sm">No setup passed the filters today.</div> : (
        <div className="card overflow-x-auto !p-0">
          <table className="tbl">
            <thead><tr><th>Stock</th><th>Side</th><th>Setup</th><th>Trigger</th><th>Stop</th><th>Target</th><th>Qty</th><th>Status</th><th>Last</th><th>Fit</th><th>60-day edge</th></tr></thead>
            <tbody>
              {rows.map((x) => {
                const key = x.symbol + x.setup;
                // sizing is symmetric: risk per share is the distance to the stop either way
                const z = sizeFor(x.trigger, x.trigger - Math.abs(x.trigger - x.stop), settings);
                return (
                  <Fragment key={key}>
                    <tr className={`cursor-pointer ${x.edge_ok ? "" : "opacity-60"}`} onClick={() => setOpen(open === key ? null : key)}>
                      <td><Link to={`/stock/${x.symbol}`} className="font-medium text-indigo-600 dark:text-indigo-400" onClick={(e) => e.stopPropagation()}>{x.symbol}</Link><div className="muted text-[11px]">{x.sector}</div></td>
                      <td className={x.side === "long" ? "pos font-medium" : "neg font-medium"}>{x.side === "long" ? "Buy" : "Sell"}</td>
                      <td>{x.setup_name}{x.setups.length > 1 && <div className="muted text-[11px]">+{x.setups.length - 1} agree</div>}</td>
                      <td className="tabular-nums">{num(x.trigger)}</td>
                      <td className="tabular-nums">{num(x.stop)}</td>
                      <td className="tabular-nums">{num(x.target)}</td>
                      <td className="tabular-nums">{z.qty}</td>
                      <td><span className={`rounded px-1.5 py-0.5 text-[11px] ${STATUS_CLS[x.status] ?? "bg-slate-100 dark:bg-slate-800"}`}>{x.status}</span></td>
                      <td className="tabular-nums">{num(x.last)}</td>
                      <td className="text-xs">{x.aligned ? "✓ Nifty + sector" : "against market"}{x.sector_supports ? " · sector trend agrees" : ""}</td>
                      <td className={`tabular-nums ${tone(x.backtest?.avg_r)}`}>{x.backtest?.trades ? `${signed(x.backtest.avg_r, 2, "R")} (${x.backtest.trades})` : "–"}</td>
                    </tr>
                    {open === key && <tr><td colSpan={11} className="!whitespace-normal"><PickDetail x={x} data={data} qty={z.qty} risk={z.risk_amount} /></td></tr>}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function PickDetail({ x, data, qty, risk }: { x: IntraPick; data: Intraday; qty: number; risk: number }) {
  const buy = x.side === "long";
  return (
    <div className="space-y-1 py-1 text-xs">
      <div><b>Plan:</b> {buy ? "Buy" : "Sell short"} {qty} if price {buy ? "rises above" : "falls below"} ₹{num(x.trigger)}. Stop ₹{num(x.stop)} ({num(x.risk_pct)}% away, risk {inr(risk, 0)}); target ₹{num(x.target)} (2R). Exit whatever is left at 15:15. No new entry after 14:30.</div>
      <div><b>Today:</b> gap {pct(x.gap_pct, 2, true)}, opening range ₹{num(x.or_low)}–₹{num(x.or_high)}, sector {x.sector_move_pct == null ? "–" : pct(x.sector_move_pct, 2, true)} at 09:30.
        {x.fill != null && <> Filled at ₹{num(x.fill)}{x.exit != null && <>, exited at ₹{num(x.exit)}</>}.</>}</div>
      <div><b>Setups agreeing:</b> {x.setups.map((k) => data.setups[k]?.name ?? k).join(", ")}</div>
      {x.backtest && x.backtest.trades > 0 && <div><b>Backtest (last 60 days, {x.aligned ? "aligned" : "not aligned"}):</b> {x.backtest.trades} trades, win {pct(x.backtest.win_rate)}, avg {signed(x.backtest.avg_r, 2, "R")}, PF {num(x.backtest.profit_factor)}. Small sample.</div>}
    </div>
  );
}

function Sectors({ data, sectorsDaily }: { data: Intraday; sectorsDaily?: Summary["sectors"] }) {
  const m = data.morning;
  const daily = new Map((sectorsDaily ?? []).map((x) => [x.sec, x]));
  const names = m ? m.sectors.map((x) => x.sector) : (sectorsDaily ?? []).map((x) => x.sec);
  if (!names.length) return null;
  const move = new Map((m?.sectors ?? []).map((x) => [x.sector, x]));
  return (
    <section className="card">
      <h2 className="mb-1 font-semibold">Sectors</h2>
      <p className="muted mb-2 text-xs">{m ? `Average 09:30 move of each sector's Nifty 100 stocks vs yesterday's close, ` : ""}and daily strength rank (breadth, relative strength, momentum; from the swing scan).</p>
      <div className="overflow-x-auto">
        <table className="tbl">
          <thead><tr><th>Sector</th>{m && <th>09:30 move</th>}<th>Daily rank</th><th>Above 200 DMA</th><th>1M</th></tr></thead>
          <tbody>{names.map((n) => {
            const d = daily.get(n); const mv = move.get(n);
            return (
              <tr key={n}>
                <td>{n}</td>
                {m && <td className={`tabular-nums ${tone(mv?.move_930_pct)}`}>{mv ? pct(mv.move_930_pct, 2, true) : "–"} <span className="muted text-[11px]">{mv ? `(${mv.n})` : ""}</span></td>}
                <td className="tabular-nums">{d ? `${d.rank} / ${d.of}` : "–"}</td>
                <td className="tabular-nums">{d ? `${d.pct}%` : "–"}</td>
                <td className={`tabular-nums ${tone(d?.m1)}`}>{d ? pct(d.m1, 1, true) : "–"}</td>
              </tr>
            );
          })}</tbody>
        </table>
      </div>
    </section>
  );
}

function Watchlist({ data }: { data: Intraday }) {
  const [side, setSide] = useState<0 | 1 | -1>(0);
  const rows = useMemo(() => data.watchlist.filter((w) => !side || w.side === side), [data, side]);
  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h2 className="font-semibold">Watchlist for the {data.plan_for}</h2>
          <p className="muted text-xs">From the daily close: stocks in a clear trend with a setup lined up. Gap-and-go is decided at the open. Levels: previous high/low/close and the central pivot range (CPR).</p>
        </div>
        <div className="flex gap-1">
          {([[0, "All"], [1, "Long bias"], [-1, "Short bias"]] as const).map(([v, l]) => (
            <button key={v} className={`chip ${side === v ? "chip-on" : ""}`} onClick={() => setSide(v)}>{l}</button>))}
        </div>
      </div>
      <div className="card overflow-x-auto !p-0">
        <table className="tbl">
          <thead><tr><th>Stock</th><th>Bias</th><th>Setups</th><th>Prev high</th><th>Prev low</th><th>Prev close</th><th>CPR</th><th>Sector</th><th>ATR%</th></tr></thead>
          <tbody>{rows.map((w) => <WatchRow key={w.symbol} w={w} data={data} />)}</tbody>
        </table>
      </div>
    </section>
  );
}

function WatchRow({ w, data }: { w: IntraWatch; data: Intraday }) {
  const L = w.levels;
  return (
    <tr>
      <td><Link to={`/stock/${w.symbol}`} className="font-medium text-indigo-600 dark:text-indigo-400">{w.symbol}</Link></td>
      <td className={w.side === 1 ? "pos" : "neg"}>{w.side === 1 ? "Long" : "Short"}</td>
      <td className="text-xs">{w.setups.filter((k) => k !== "gap_go").map((k) => data.setups[k]?.name ?? k).join(", ")}{w.nr7 ? " · NR7" : w.inside ? " · inside day" : ""}</td>
      <td className="tabular-nums">{num(L.pdh)}</td>
      <td className="tabular-nums">{num(L.pdl)}</td>
      <td className="tabular-nums">{num(L.pdc)}</td>
      <td className="tabular-nums text-xs">{num(L.bc)}–{num(L.tc)} <span className="muted">({num(L.width_pct)}%)</span></td>
      <td className="text-xs">{w.sector}{w.sector_rank != null && <span className={w.sector_supports ? "pos" : "muted"}> #{w.sector_rank}</span>}</td>
      <td className="tabular-nums">{num(w.atr_pct, 1)}</td>
    </tr>
  );
}

function Backtest({ data }: { data: Intraday }) {
  const b = data.backtest;
  if (!b) return <div className="card muted text-sm">Intraday backtest not available (5-minute data could not be downloaded).</div>;
  const cell = (x?: IntraStats) => x && x.trades ? (
    <span className={tone(x.avg_r)}>{signed(x.avg_r, 2, "R")} <span className="muted text-[11px]">{x.trades} · {pct(x.win_rate, 0)} · PF {num(x.profit_factor)}</span></span>
  ) : <span className="muted">–</span>;
  return (
    <section className="card">
      <h2 className="mb-1 font-semibold">Backtest: last {b.days} sessions ({b.start} to {b.end})</h2>
      <p className="muted mb-2 text-xs">
        Nifty 100, 5-minute bars, after {b.cost_pct}% costs per trade. Each cell: average R per trade, then trades · win rate · profit factor.
        Free intraday data only goes back about 60 days, so this is one market phase and a small sample: a sanity check, not proof.
      </p>
      <div className="overflow-x-auto">
        <table className="tbl">
          <thead><tr><th>Setup</th><th>All trades</th><th>Aligned (Nifty + sector)</th><th>Not aligned</th><th>Long</th><th>Short</th></tr></thead>
          <tbody>
            {Object.entries(b.setups).map(([k, v]) => (
              <tr key={k}><td>{data.setups[k]?.name ?? k}</td><td>{cell(v.all)}</td><td>{cell(v.aligned)}</td><td>{cell(v.not_aligned)}</td><td>{cell(v.long)}</td><td>{cell(v.short)}</td></tr>
            ))}
            <tr className="font-medium"><td>All setups</td><td>{cell(b.all.all)}</td><td>{cell(b.all.aligned)}</td><td>{cell(b.all.not_aligned)}</td><td /><td /></tr>
          </tbody>
        </table>
      </div>
    </section>
  );
}
