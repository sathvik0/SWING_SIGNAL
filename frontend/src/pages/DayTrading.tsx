import { Fragment, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { fmtIST, parseBuilt, type IntraPick, type IntraStats, type IntraWatch, type Intraday, type Summary } from "../api";
import Stat from "../components/Stat";
import { Loading, inr, num, pct, signed, sizeFor, tone, useData, useSettings } from "../lib";

const STATUS_CLS: Record<string, string> = {
  waiting: "bg-sky-100 text-sky-800 dark:bg-sky-950 dark:text-sky-200",
  open: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  "open, past T1": "bg-lime-100 text-lime-800 dark:bg-lime-950 dark:text-lime-200",
  "T2 hit": "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-200",
  "T1 hit, rest at cost": "bg-lime-100 text-lime-800 dark:bg-lime-950 dark:text-lime-200",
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
          session). Built {fmtIST(parseBuilt(data.built))}. Intraday trades only: enter 09:30–14:30, everything out by 15:15.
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
          <li><b>Time of day:</b> the shortlist uses each setup's backtest record for the current entry window (09:30–10:30, 10:30–12:00, 12:00–13:30). No new entries after 13:30: entries after that lost money in the backtest.</li>
          <li><b>Shortlist</b> keeps only waiting setups whose backtest in this window and alignment state averaged at least +0.03R after costs over 30+ trades; ranked by alignment, whether the sector's daily trend agrees (strong sector for longs, weak for shorts), backtest edge and how many setups agree.</li>
          <li>Prices from Yahoo can be delayed by a few minutes; check the live price with your broker before entering.</li>
        </ul>
      </section>
    </div>
  );
}

function PhaseBanner({ m, bt }: { m: NonNullable<Intraday["morning"]>; bt: Intraday["backtest"] }) {
  const w = m.window && bt?.by_window?.all;
  const edge = (al: "aligned" | "not_aligned") => (w ? bt!.by_window!.all[al][m.window!] : undefined);
  const cls = { opening: "bg-slate-100 dark:bg-slate-800", entries: "bg-emerald-50 text-emerald-900 dark:bg-emerald-950/50 dark:text-emerald-200",
    manage: "bg-amber-50 text-amber-900 dark:bg-amber-950/50 dark:text-amber-200", closed: "bg-slate-100 dark:bg-slate-800" }[m.phase];
  return (
    <div className={`rounded-lg px-3 py-2 text-sm ${cls}`}>
      {m.phase === "entries" && <>
        <b>New entries open: {m.minutes_to_cutoff} min left</b> (until {m.no_new_entries_after}). Now in the {m.window} window, where trades
        with the Nifty and sector averaged <b>{signed(edge("aligned")?.avg_r, 2, "R")}</b> and trades against them {signed(edge("not_aligned")?.avg_r, 2, "R")} in the backtest.
        The shortlist uses each setup's record in this window.
      </>}
      {m.phase === "manage" && <>
        <b>No new entries after {m.no_new_entries_after}.</b> In the backtest, trades entered after {m.no_new_entries_after} lost money (rarely reached the target before the close).
        Manage open trades below; everything is closed at 15:15 ({m.minutes_to_exit} min left).
      </>}
      {m.phase === "closed" && <><b>Session over.</b> Today's trades and how they ended are below.</>}
      {m.phase === "opening" && <><b>Opening range forming</b> (09:15–09:30). Refresh after 09:30.</>}
    </div>
  );
}

function Morning({ data }: { data: Intraday }) {
  const m = data.morning!;
  const { settings } = useSettings();
  const [open, setOpen] = useState<string | null>(null);
  const [showOthers, setShowOthers] = useState(false);
  const rows = showOthers ? [...m.shortlist, ...m.others] : m.shortlist;
  const live = m.phase === "entries";
  const qtyFor = (x: IntraPick) => sizeFor(x.trigger, x.trigger - Math.abs(x.trigger - x.stop), settings);
  const done = m.triggered ?? [];
  const totalR = done.filter((x) => !x.after_cutoff && x.pnl_r != null).reduce((a, x) => a + (x.pnl_r ?? 0), 0);
  return (
    <section className="space-y-3">
      <div>
        <h2 className="font-semibold">Live for {m.date} <span className="muted text-xs font-normal">data to {m.as_of}</span></h2>
        <p className="muted text-xs">Status replays today's 5-minute bars with the backtest's fill rules. Quantities use {inr(settings.capital, 0)} and {settings.risk_pct}% risk; costs {m.cost_pct}% round trip.</p>
      </div>
      <PhaseBanner m={m} bt={data.backtest} />
      {m.plan_stale && <div className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-900 dark:bg-rose-950/50 dark:text-rose-200">
        <b>Daily data is behind:</b> the watchlist (trends, NR7/inside days) is from the {data.based_on} close, but the last session was {m.prev_session}. The daily price download probably failed; tap Refresh, and treat today's list with caution.
      </div>}

      {live && <div className="space-y-2">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <h3 className="text-sm font-semibold">Waiting for a trigger: best for this time of day ({m.shortlist.length})</h3>
          {m.others.length > 0 && <button className="btn-ghost text-xs" onClick={() => setShowOthers(!showOthers)}>
            {showOthers ? "Shortlist only" : `Show ${m.others.length} weaker`}</button>}
        </div>
        {rows.length === 0 ? <div className="card muted text-sm">Nothing waiting passes the filter in this window. Setups that already triggered are below.</div> : (
          <div className="card overflow-x-auto !p-0">
            <table className="tbl">
              <thead><tr><th>Stock</th><th>Side</th><th>Setup</th><th>Entry</th><th>SL</th><th>T1 (1R)</th><th>T2 (2R)</th><th>Qty</th><th>Last</th><th>To entry</th><th>Fit</th><th>Edge now</th></tr></thead>
              <tbody>{rows.map((x) => {
                const z = qtyFor(x);
                return (
                  <Fragment key={x.symbol}>
                    <tr className={`cursor-pointer ${x.edge_ok ? "" : "opacity-60"}`} onClick={() => setOpen(open === x.symbol ? null : x.symbol)}>
                      <td><Link to={`/stock/${x.symbol}`} className="font-medium text-indigo-600 dark:text-indigo-400" onClick={(e) => e.stopPropagation()}>{x.symbol}</Link><div className="muted text-[11px]">{x.sector}</div></td>
                      <td className={x.side === "long" ? "pos font-medium" : "neg font-medium"}>{x.side === "long" ? "Buy" : "Sell"}</td>
                      <td>{x.setup_name}{x.setups.length > 1 && <div className="muted text-[11px]">+{x.setups.length - 1} agree</div>}</td>
                      <td className="tabular-nums font-medium">{num(x.trigger)}</td><td className="tabular-nums neg">{num(x.stop)}</td>
                      <td className="tabular-nums">{num(x.target1)}</td><td className="tabular-nums pos">{num(x.target)}</td>
                      <td className="tabular-nums">{z.qty}</td><td className="tabular-nums">{num(x.last)}</td>
                      <td className="tabular-nums">{pct(x.to_trigger_pct, 2)}</td>
                      <td className="text-xs">{x.aligned ? "✓ Nifty + sector" : "against market"}{x.sector_supports ? " · sector trend agrees" : ""}</td>
                      <td className={`tabular-nums ${tone(x.backtest?.avg_r)}`}>{x.backtest?.trades ? `${signed(x.backtest.avg_r, 2, "R")} (${x.backtest.trades})` : "–"}</td>
                    </tr>
                    {open === x.symbol && <tr><td colSpan={11} className="!whitespace-normal"><PickDetail x={x} data={data} qty={z.qty} risk={z.risk_amount} /></td></tr>}
                  </Fragment>
                );
              })}</tbody>
            </table>
          </div>
        )}
      </div>}

      <div className="space-y-2">
        <h3 className="text-sm font-semibold">Triggered today ({done.length}){done.length > 0 && <span className={`ml-2 font-normal ${tone(totalR)}`}>total {signed(totalR, 2, "R")} before {m.no_new_entries_after}</span>}</h3>
        {done.length === 0 ? <div className="card muted text-sm">No setup has triggered yet.</div> : (
          <div className="card overflow-x-auto !p-0">
            <table className="tbl">
              <thead><tr><th>Stock</th><th>Side</th><th>Setup</th><th>Entered</th><th>Entry</th><th>SL</th><th>T1 (1R)</th><th>T2 (2R)</th><th>Last / exit</th><th>Status</th><th>P&L</th></tr></thead>
              <tbody>{done.map((x) => (
                <tr key={x.symbol} className={x.after_cutoff ? "opacity-60" : ""}>
                  <td><Link to={`/stock/${x.symbol}`} className="font-medium text-indigo-600 dark:text-indigo-400">{x.symbol}</Link><div className="muted text-[11px]">{x.sector}</div></td>
                  <td className={x.side === "long" ? "pos font-medium" : "neg font-medium"}>{x.side === "long" ? "Buy" : "Sell"}</td>
                  <td>{x.setup_name}</td>
                  <td className="tabular-nums">{x.entry_time}{x.after_cutoff && <div className="text-[11px] text-amber-700 dark:text-amber-300">after cutoff: skip</div>}</td>
                  <td className="tabular-nums font-medium">{num(x.fill)}</td><td className="tabular-nums neg">{num(x.stop)}</td>
                  <td className="tabular-nums">{num(x.target1)}{x.t1_time && <div className="muted text-[11px]">reached {x.t1_time}</div>}</td>
                  <td className="tabular-nums pos">{num(x.target)}</td>
                  <td className="tabular-nums">{num(x.exit ?? x.last)}</td>
                  <td><span className={`rounded px-1.5 py-0.5 text-[11px] ${STATUS_CLS[x.status] ?? "bg-slate-100 dark:bg-slate-800"}`}>{x.status}</span></td>
                  <td className={`tabular-nums font-medium ${tone(x.pnl_r)}`}>{signed(x.pnl_r, 2, "R")}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}

function PickDetail({ x, data, qty, risk }: { x: IntraPick; data: Intraday; qty: number; risk: number }) {
  const buy = x.side === "long";
  return (
    <div className="space-y-1 py-1 text-xs">
      <div><b>Plan:</b> {buy ? "Buy" : "Sell short"} {qty} if price {buy ? "rises above" : "falls below"} ₹{num(x.trigger)} ({pct(x.to_trigger_pct, 2)} away). Stop-loss ₹{num(x.stop)} ({num(x.risk_pct)}% away, risk {inr(risk, 0)}). T1 ₹{num(x.target1)} (1R), T2 ₹{num(x.target)} (2R): the exit. Exit whatever is left at 15:15.</div>
      <div className="muted">T1 is a reference level. In the 60-day backtest, booking half at T1 raised the win rate (47% → 54%) but lowered the average result (+0.01R → −0.01R per aligned trade), so the rule holds everything to T2.</div>
      <div><b>Today:</b> gap {pct(x.gap_pct, 2, true)}, opening range ₹{num(x.or_low)}–₹{num(x.or_high)}, sector {x.sector_move_pct == null ? "–" : pct(x.sector_move_pct, 2, true)} at 09:30.</div>
      <div><b>Setups agreeing:</b> {x.setups.map((k) => data.setups[k]?.name ?? k).join(", ")}</div>
      {x.backtest && x.backtest.trades > 0 && <div><b>Backtest, entries in {x.window} ({x.aligned ? "aligned" : "not aligned"}, {x.edge_basis === "setup" ? "this setup" : "all setups pooled: too few for this setup alone"}):</b> {x.backtest.trades} trades, win {pct(x.backtest.win_rate)}, avg {signed(x.backtest.avg_r, 2, "R")}, PF {num(x.backtest.profit_factor)}. Small sample.</div>}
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
          <p className="muted text-xs">From the daily close: stocks in a clear trend with a setup lined up. Previous-day breakouts have their Entry / SL / T1 / T2 now; opening-range setups get theirs at 09:30 (in the live section above, after the 09:35 refresh). Use them only if the Nifty and the sector move the same way after the open.</p>
        </div>
        <div className="flex gap-1">
          {([[0, "All"], [1, "Long bias"], [-1, "Short bias"]] as const).map(([v, l]) => (
            <button key={v} className={`chip ${side === v ? "chip-on" : ""}`} onClick={() => setSide(v)}>{l}</button>))}
        </div>
      </div>
      <div className="card overflow-x-auto !p-0">
        <table className="tbl">
          <thead><tr><th>Stock</th><th>Bias</th><th>Setups</th><th>Entry</th><th>SL</th><th>T1 (1R)</th><th>T2 (2R)</th><th>Prev high</th><th>Prev low</th><th>Prev close</th><th>CPR</th><th>Sector</th><th>ATR%</th></tr></thead>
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
      {w.preopen ? <>
        <td className="tabular-nums font-medium">{num(w.preopen.entry)}<div className="muted text-[11px]">prev-day {w.side === 1 ? "high" : "low"} break</div></td>
        <td className="tabular-nums neg">{num(w.preopen.stop)}</td>
        <td className="tabular-nums">{num(w.preopen.target1)}</td>
        <td className="tabular-nums pos">{num(w.preopen.target2)}</td>
      </> : <td colSpan={4} className="!whitespace-normal text-[11px] muted">Set at 09:30: entry = break of the 09:15–09:30 {w.side === 1 ? "high" : "low"}, SL = the other side, T1 = 1R, T2 = 2R</td>}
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
      {b.by_window && b.windows && <>
        <h3 className="mt-4 mb-1 text-sm font-semibold">By time of entry</h3>
        <p className="muted mb-2 text-xs">The live shortlist uses the row for the current window (a setup needs 30+ trades there, otherwise all setups pooled). Top line per window: with the Nifty and sector; second line: against.</p>
        <div className="overflow-x-auto">
          <table className="tbl">
            <thead><tr><th>Entry window</th><th>All setups</th>{Object.keys(b.setups).map((k) => <th key={k}>{data.setups[k]?.name ?? k}</th>)}</tr></thead>
            <tbody>{b.windows.map((w) => (["aligned", "not_aligned"] as const).map((al) => (
              <tr key={w + al}>
                <td>{al === "aligned" ? <b>{w}</b> : ""} <span className="muted text-[11px]">{al === "aligned" ? "with" : "against"}</span></td>
                <td>{cell(b.by_window!.all[al][w])}</td>
                {Object.keys(b.setups).map((k) => <td key={k}>{cell(b.by_window![k]?.[al]?.[w])}</td>)}
              </tr>
            )))}</tbody>
          </table>
        </div>
      </>}
    </section>
  );
}
