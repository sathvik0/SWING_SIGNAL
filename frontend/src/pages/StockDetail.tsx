import { useMemo } from "react";
import { Link, useParams } from "react-router-dom";
import type { Intraday, StockDetail as SD } from "../api";
import CandleChart, { type Level } from "../components/CandleChart";
import { IdeaCard } from "../components/Ideas";
import { OiLine } from "../components/Confirm";
import { FuturesDetail, SideTag } from "../components/Futures";
import Levels from "../components/Levels";
import Stat from "../components/Stat";
import { useRefresh } from "../refresh";
import { today, usable } from "../status";
import { clock, day, CATEGORY_LABEL, Loading, crore, num, pct, signed, tone, useData } from "../lib";

/** Today's day-trading setups on this stock, kept apart from the swing levels. */
function DayIdeas({ symbol }: { symbol: string }) {
  const { data } = useData<Intraday>("intraday");
  const { now } = useRefresh();
  const live = data?.live;
  const rows = live?.ideas.filter((x) => x.symbol === symbol) ?? [];
  if (!data || !live || !rows.length) return null;
  const shown = rows.filter((x) => x.state !== "expired" && x.state !== "late");
  return (
    <section>
      <h2 className="font-semibold">Day trading, {live.date === today(now) ? "today" : day(live.date)}</h2>
      <p className="muted mb-2 text-xs">In and out the same day. Prices to {clock(live.as_of)}. These levels have nothing to do with the swing levels below.</p>
      {shown.length ? <div className="grid items-start gap-2 lg:grid-cols-2">{shown.map((x) => <IdeaCard key={x.setup} x={x} data={data} stale={!usable(live, now)} />)}</div>
        : <div className="card !p-3 text-sm">Every setup on this stock was missed or never triggered.</div>}
    </section>
  );
}

export default function StockDetail() {
  const { symbol = "" } = useParams();
  const { data: d, error } = useData<SD>(`stocks/${symbol}`, [symbol]);
  const ordered = useMemo(() => [...(d?.signals ?? [])].sort((a, b) => (b.backtest?.expectancy_r ?? -9) - (a.backtest?.expectancy_r ?? -9)), [d]);
  const first = ordered[0];
  const levels = useMemo<Level[]>(() => first ? [
    { price: first.entry_trigger, label: "Entry", color: "#6366f1" },
    { price: first.stop, label: "Stop", color: "#f43f5e" },
    ...(first.target1 ? [{ price: first.target1, label: "T1", color: "#10b981" }] : []),
    ...(first.target2 ? [{ price: first.target2, label: "T2", color: "#059669" }] : []),
  ] : [], [first]);
  if (!d) return error === "Not found in this snapshot"
    ? <div className="space-y-4"><h1 className="text-xl font-semibold">{symbol}</h1><DayIdeas symbol={symbol} /><div className="card muted text-sm">No swing strategy picked this stock, so there is no swing page for it.</div></div>
    : <Loading error={error} />;
  const r = d.row;
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">{d.symbol} <span className="muted text-sm font-normal">{r?.n}</span></h1>
        <div className="muted text-xs">{r?.sec}{r?.n50 ? " · Nifty 50" : ""}</div>
      </div>
      {r && (
        <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
          <Stat label="Close" value={num(r.c)} sub={<span className={tone(r.d1)}>{pct(r.d1, 2, true)}</span>} />
          <Stat label="vs 200 DMA" value={pct(r.d200, 1, true)} cls={tone(r.d200)} />
          <Stat label="RSI(14)" value={num(r.r14, 0)} sub={`RSI(2) ${num(r.r2, 0)}`} />
          <Stat label="RS rank 3M/6M" value={`${r.rs3 ?? "–"}/${r.rs6 ?? "–"}`} />
          <Stat label="ATR%" value={pct(r.atr, 2)} sub={`vol ${num(r.vr)}×`} />
          <Stat label="Turnover" value={crore(r.to)} sub={`${pct(r.hi52, 1)} from 52w high`} />
        </div>
      )}
      <DayIdeas symbol={d.symbol} />
      <div className="card">
        <h2 className="mb-2 font-semibold">Swing chart (daily)</h2>
        <CandleChart chart={d.chart} levels={levels} height={380} />
        {first && <div className="muted mt-1 text-xs">Dashed lines: levels of {first.strategy_name}, the firing strategy with the best backtest expectancy.</div>}
      </div>
      <section>
        <h2 className="font-semibold">Swing: picked by {d.signals.length} strateg{d.signals.length === 1 ? "y" : "ies"}</h2>
        <p className="muted mb-2 text-xs">For the next session, held for days to weeks.</p>
        <div className="space-y-2">
          {ordered.map((s) => (
            <div key={s.strategy} className="card space-y-2">
              <div className="flex flex-wrap justify-between gap-2"><b>{s.number}. {s.strategy_name}</b>{s.market === "futures" ? <SideTag s={s} /> : <span className="muted text-xs">{CATEGORY_LABEL[s.category]}</span>}</div>
              {s.market === "futures" ? <><div className="text-sm">Signal from {day(s.date)}: entry about {num(s.entry_trigger)}, stop {num(s.stop)}, target {num(s.target1)}.</div><FuturesDetail s={s} /></> : <><OiLine s={s} /><p className="text-sm">{s.rationale}</p>
              <Levels s={s} />
              <div className="muted text-xs">Hit rate: {s.hit_rate.hidden ? s.hit_rate.reason : `${s.hit_rate.rate}% ${s.hit_rate.outcome} (n=${s.hit_rate.sample})`}
                {s.backtest && ` · strategy expectancy ${signed(s.backtest.expectancy_r)}R, PF ${num(s.backtest.profit_factor)}`}</div></>}
            </div>
          ))}
          {!d.signals.length && <div className="card muted text-sm">No strategy fires on this stock today.</div>}
        </div>
      </section>
      <section className="card">
        <h2 className="mb-1 font-semibold">Past signals on {d.symbol} (backtest)</h2>
        {d.past_summary.trades ? <p className="muted mb-2 text-xs">{d.past_summary.trades} trades, win rate {d.past_summary.win_rate}%, average {signed(d.past_summary.avg_r)}R. Latest 60 shown.</p> : <p className="muted text-xs">None.</p>}
        {d.past_trades.length > 0 && (
          <div className="max-h-96 overflow-auto">
            <table className="tbl">
              <thead><tr><th>Signal</th><th>Strategy</th><th className="num">Entry</th><th className="num">Exit</th><th className="num">Return</th><th className="num">R</th><th>Exit</th><th>Closed</th></tr></thead>
              <tbody>{d.past_trades.map((t, i) => (
                <tr key={i}><td>{t.signal_date}</td><td>{t.name}{t.direction === "short" && " (short)"}{t.direction === "long" && " (futures)"}</td><td className="num">{num(t.entry)}</td><td className="num">{num(t.exit)}</td>
                  <td className={`num ${tone(t.ret_pct)}`}>{pct(t.ret_pct, 2, true)}</td><td className={`num ${tone(t.r)}`}>{signed(t.r)}</td>
                  <td className="muted">{t.exit_reason.replace(/_/g, " ")}</td><td className="muted">{t.exit_date}</td></tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </section>
      <Link to="/signals" className="muted text-sm hover:underline">← All signals</Link>
    </div>
  );
}
