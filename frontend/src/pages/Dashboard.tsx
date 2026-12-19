import { useState } from "react";
import { Link } from "react-router-dom";
import { STATIC, clearCache, get, send, type Commentary, type Job, type Pick, type Summary } from "../api";
import CandleChart from "../components/CandleChart";
import Levels from "../components/Levels";
import Stat from "../components/Stat";
import { CATEGORY_LABEL, Loading, num, pct, signed, tone, useData } from "../lib";

const COMPONENT_LABEL: Record<string, string> = {
  edge: "Backtest edge", confluence: "Strategies agreeing", hit_rate: "Hit rate", sector: "Sector strength",
  rel_str: "Relative strength", trend: "Trend alignment", volume: "Volume", risk: "Risk/reward",
  liquidity: "Liquidity", penalties: "Penalties",
};
const COMPONENT_MAX: Record<string, number> = {
  edge: 25, confluence: 15, hit_rate: 10, sector: 15, rel_str: 10, trend: 10, volume: 5, risk: 5, liquidity: 5,
};

export default function Dashboard() {
  const [tick, setTick] = useState(0);
  const { data: s, error } = useData<Summary>("summary", [tick]);
  const { data: p } = useData<{ date: string; picks: Pick[]; commentary: Commentary | null; method: string }>("picks", [tick]);
  if (!s) return <Loading error={error} />;
  const reg = s.regime;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold">Market on {s.as_of}</h1>
          <div className="muted text-xs">Built {s.built} · {s.coverage.symbols} stocks ({s.universe})</div>
        </div>
        {!STATIC && <RunScan job={s.job ?? null} onDone={() => { clearCache(); setTick((t) => t + 1); }} />}
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Nifty 50" value={num(reg.close)} sub={<><span className={tone(reg.chg1d)}>{pct(reg.chg1d, 2, true)} today</span> · <span className={tone(reg.chg1m)}>{pct(reg.chg1m, 1, true)} 1M</span></>} />
        <Stat label="Regime" value={reg.above ? "Bullish" : "Bearish"} cls={reg.above ? "pos" : "neg"} sub={`${pct(reg.dist200, 1, true)} vs 200 DMA`} />
        <Stat label="Breadth" value={`${s.breadth_all}%`} sub="stocks above 200 DMA" />
        <Stat label="Signals today" value={s.n_signals} sub={`${Object.keys(s.signal_counts).length} strategies firing`} />
      </div>

      <section>
        <h2 className="mb-2 font-semibold">Top picks for the next session</h2>
        <p className="muted mb-3 text-xs">
          Ranked by a fixed formula, not by AI: backtest edge of the best strategy firing, how many strategies agree,
          historical hit rate, sector strength, relative strength, trend, volume, risk/reward and liquidity. The levels are
          those of the strategy with the best backtest edge. Tap a pick for the breakdown.
        </p>
        {!p ? <Loading /> : p.picks.length === 0 ? <div className="card muted text-sm">No signals today.</div> : (
          <div className="space-y-2">{p.picks.map((x) => <PickCard key={x.symbol} p={x} ai={p.commentary?.picks.find((c) => c.symbol === x.symbol)} />)}</div>
        )}
      </section>

      {p?.commentary ? <AiPanel c={p.commentary} /> : (
        <div className="ai text-sm"><b>AI commentary</b> <span className="muted">is off. It turns on when an Anthropic API key is configured; everything else works without it.</span></div>
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        <section className="card lg:col-span-2">
          <h2 className="mb-2 font-semibold">Nifty 50</h2>
          <CandleChart chart={s.nifty_chart} height={300} />
        </section>
        <section className="card">
          <h2 className="mb-2 font-semibold">Signals by strategy</h2>
          <SignalCounts counts={s.signal_counts} />
        </section>
      </div>

      <section className="card">
        <h2 className="mb-1 font-semibold">Sector strength</h2>
        <p className="muted mb-2 text-xs">Score = average of the share of members above their 200 DMA and the sector's median 6-month RS rank.</p>
        <div className="max-h-96 overflow-auto">
          <table className="tbl">
            <thead><tr><th>#</th><th>Sector</th><th className="num">Score</th><th className="num">Above 200 DMA</th><th className="num">Median RS</th><th className="num">1M</th><th className="num">Stocks</th></tr></thead>
            <tbody>{s.sectors.map((x) => (
              <tr key={x.sec}><td className="muted">{x.rank ?? ""}</td><td>{x.sec}</td><td className="num font-medium">{x.score}</td>
                <td className="num"><Bar v={x.pct} /></td><td className="num">{x.rs6 ?? "–"}</td>
                <td className={`num ${tone(x.m1)}`}>{pct(x.m1, 1, true)}</td><td className="num muted">{x.n}</td></tr>
            ))}</tbody>
          </table>
        </div>
      </section>

      <section className="card text-xs">
        <h2 className="mb-1 text-sm font-semibold">Data</h2>
        <p className="muted">{s.coverage.bars.toLocaleString("en-IN")} daily bars from {s.coverage.first} to {s.coverage.last}. Missing: {s.coverage.missing.join(", ") || "none"}.
          {" "}{s.anomalies.length} price anomalies (demergers, relistings, unadjusted bonuses) are excluded from signals and backtests.</p>
      </section>
    </div>
  );
}

function Bar({ v }: { v: number }) {
  return <span className="inline-flex items-center gap-1"><span className="inline-block h-1.5 w-14 rounded bg-slate-200 dark:bg-slate-700"><span className="block h-1.5 rounded bg-emerald-500" style={{ width: `${v}%` }} /></span>{v}%</span>;
}

function SignalCounts({ counts }: { counts: Record<string, number> }) {
  const { data } = useData<{ strategies: { key: string; number: number; name: string; category: string }[] }>("strategies");
  if (!data) return <Loading />;
  return (
    <ul className="space-y-1 text-sm">
      {data.strategies.map((st) => (
        <li key={st.key} className="flex justify-between gap-2">
          <Link to={`/signals?strategy=${st.key}`} className="truncate hover:underline"><span className="muted">{st.number}.</span> {st.name}</Link>
          <span className={counts[st.key] ? "font-semibold" : "muted"}>{counts[st.key] ?? 0}</span>
        </li>
      ))}
    </ul>
  );
}

function PickCard({ p, ai }: { p: Pick; ai?: Commentary["picks"][number] }) {
  const [open, setOpen] = useState(false);
  const b = p.best;
  const hr = b.hit_rate;
  return (
    <div className="card !p-3">
      <button className="flex w-full items-start gap-3 text-left" onClick={() => setOpen(!open)}>
        <div className="w-7 shrink-0 pt-0.5 text-center text-lg font-bold text-indigo-600">{p.rank}</div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-x-2">
            <Link to={`/stock/${p.symbol}`} onClick={(e) => e.stopPropagation()} className="font-semibold hover:underline">{p.symbol}</Link>
            <span className="muted truncate text-xs">{p.name}</span>
          </div>
          <div className="muted text-xs">{p.sector}{p.sector_rank ? ` (sector #${p.sector_rank} of ${p.sector_of})` : ""} · {b.strategy_name} · {CATEGORY_LABEL[b.category]}</div>
          <div className="mt-1 flex flex-wrap gap-1">
            {p.strategies.length > 1 && <span className="chip">{p.strategies.length} strategies</span>}
            {!hr.hidden && <span className="chip">hit rate {hr.rate}% (n={hr.sample})</span>}
            {b.backtest && <span className="chip">expectancy {signed(b.backtest.expectancy_r)}R</span>}
            {p.flags.map((f) => <span key={f} className="chip border-amber-400 text-amber-700 dark:text-amber-300">⚠ {f}</span>)}
          </div>
        </div>
        <div className="shrink-0 text-right"><div className="text-xl font-bold tabular-nums">{p.score}</div><div className="muted text-[10px]">score /100</div></div>
      </button>
      {open && (
        <div className="mt-3 space-y-3 border-t border-slate-100 pt-3 dark:border-slate-800">
          <Levels s={b} />
          <p className="text-sm">{b.rationale}</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <div className="mb-1 text-xs font-semibold">Score breakdown</div>
              {Object.entries(p.components).map(([k, v]) => (
                <div key={k} className="flex items-center gap-2 text-xs">
                  <span className="w-32 shrink-0">{COMPONENT_LABEL[k] ?? k}</span>
                  {COMPONENT_MAX[k] ? <span className="h-1.5 flex-1 rounded bg-slate-200 dark:bg-slate-700"><span className="block h-1.5 rounded bg-indigo-500" style={{ width: `${(v / COMPONENT_MAX[k]) * 100}%` }} /></span> : <span className="flex-1" />}
                  <span className={`w-14 text-right tabular-nums ${v < 0 ? "neg" : ""}`}>{v}{COMPONENT_MAX[k] ? `/${COMPONENT_MAX[k]}` : ""}</span>
                </div>
              ))}
            </div>
            <div className="space-y-1 text-xs">
              <div className="font-semibold">Evidence</div>
              <div>Strategies firing: {p.strategies.join(", ")}</div>
              {b.backtest && <div>Backtest ({b.backtest.trades} trades): win {b.backtest.win_rate}%, expectancy {signed(b.backtest.expectancy_r)}R, PF {num(b.backtest.profit_factor)}, out-of-sample {signed(b.backtest.oos_expectancy_r)}R</div>}
              <div>Historical hit rate: {hr.hidden ? `hidden (${hr.reason})` : `${hr.rate}% ${hr.outcome}, ${hr.sample} similar past signals (${hr.matched_on.join(", ")})`}</div>
              <div>RS rank: {p.rs3 ?? "–"} (3M) / {p.rs6 ?? "–"} (6M)</div>
              <div>Earnings: {p.events.earnings_date ? `${p.events.earnings_date} (in ${p.events.earnings_in_days} days)` : "unknown"}</div>
              {p.events.news.length > 0 && <div>News: {p.events.news.map((n) => n.title).join(" · ")}</div>}
            </div>
          </div>
          {ai && <div className="ai text-sm"><div className="mb-1 text-xs font-semibold text-violet-700 dark:text-violet-300">AI commentary</div>{ai.summary}
            {ai.risk_flags.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs">{ai.risk_flags.map((f) => <li key={f}>{f}</li>)}</ul>}</div>}
        </div>
      )}
    </div>
  );
}

function AiPanel({ c }: { c: Commentary }) {
  return (
    <section className="ai">
      <div className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="font-semibold text-violet-800 dark:text-violet-200">AI commentary: shortlist</h2>
        <span className="muted text-xs">Written by {c.model} from the computed data above. It never computes numbers; the stats are the source of truth.</span>
      </div>
      {c.market_note && <p className="mb-2 text-sm">{c.market_note}</p>}
      <ol className="list-decimal space-y-1 pl-5 text-sm">
        {c.shortlist.map((x) => <li key={x.symbol}><Link className="font-medium hover:underline" to={`/stock/${x.symbol}`}>{x.symbol}</Link>: {x.reason}</li>)}
      </ol>
    </section>
  );
}

function RunScan({ job, onDone }: { job: Job | null; onDone: () => void }) {
  const [state, setState] = useState<Job | null>(job);
  const [err, setErr] = useState<string | null>(null);
  const poll = (id: string) => {
    const t = setInterval(async () => {
      const j = await get<Job>(`jobs/${id}`, true).catch(() => null);
      if (!j) return;
      setState(j);
      if (j.status !== "running") { clearInterval(t); if (j.status === "done") onDone(); else setErr(j.error); }
    }, 3000);
  };
  const run = async () => {
    setErr(null);
    try { const j = await send<Job>("POST", "scan"); setState(j); poll(j.id); } catch (e) { setErr(String((e as Error).message)); }
  };
  const running = state?.status === "running";
  return (
    <div className="text-right">
      <button className="btn" disabled={running} onClick={run}>{running ? "Scanning… (data update, backtests if due, scan)" : "Run scan"}</button>
      {err && <div className="neg text-xs">{err}</div>}
    </div>
  );
}
