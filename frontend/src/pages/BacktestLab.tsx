import { useEffect, useState } from "react";
import { STATIC, get, send, type FnoReport, type Job, type Report, type StrategyCard } from "../api";
import FuturesReport from "../components/FuturesReport";
import ReportView from "../components/ReportView";
import { Loading, useData } from "../lib";

export default function BacktestLab() {
  const { data } = useData<{ strategies: StrategyCard[] }>("strategies");
  const [key, setKey] = useState("");
  const [params, setParams] = useState("{}");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [cost, setCost] = useState("");
  const [maxPos, setMaxPos] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const strat = data?.strategies.find((s) => s.key === key);
  useEffect(() => { if (strat) setParams(JSON.stringify(strat.params, null, 2)); }, [strat]);
  useEffect(() => { if (data && !key) setKey(data.strategies[0].key); }, [data, key]);

  const run = async () => {
    setErr(null);
    let p: Record<string, unknown>;
    try { p = JSON.parse(params); } catch { setErr("Parameters must be valid JSON"); return; }
    try {
      const j = await send<Job>("POST", "backtest", {
        strategy: key, params: p, start: start || null, end: end || null,
        round_trip_cost_pct: cost ? Number(cost) : null, max_concurrent_positions: maxPos ? Number(maxPos) : null,
      });
      setJob(j);
      const t = setInterval(async () => {
        const x = await get<Job>(`jobs/${j.id}`, true).catch(() => null);
        if (x && x.status !== "running") { clearInterval(t); setJob(x); if (x.error) setErr(x.error); }
      }, 3000);
    } catch (e) { setErr(String((e as Error).message)); }
  };
  if (!data) return <Loading />;
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Backtest lab</h1>
      {STATIC && <div className="card text-sm">Running custom backtests needs the backend: start the app with <code>docker compose up</code>. The cached reports for the default parameters are on each strategy's page.</div>}
      <div className="card grid gap-3 md:grid-cols-2">
        <div className="space-y-2">
          <label className="block text-sm">Strategy
            <select className="input mt-1 w-full" value={key} onChange={(e) => setKey(e.target.value)}>
              {data.strategies.map((s) => <option key={s.key} value={s.key}>{s.number}. {s.name}</option>)}
            </select></label>
          {strat?.market === "futures" ? <p className="text-sm">Dates, costs and position limits are fixed in config.yaml so that tries can be compared. Each new set of parameters is counted, and the final test years stay locked.</p> : <div className="grid grid-cols-2 gap-2">
            <label className="text-sm">From<input type="date" className="input mt-1 w-full" value={start} onChange={(e) => setStart(e.target.value)} /></label>
            <label className="text-sm">To<input type="date" className="input mt-1 w-full" value={end} onChange={(e) => setEnd(e.target.value)} /></label>
            <label className="text-sm">Round-trip cost %<input className="input mt-1 w-full" placeholder="0.2" value={cost} onChange={(e) => setCost(e.target.value)} /></label>
            <label className="text-sm">Max positions<input className="input mt-1 w-full" placeholder="10" value={maxPos} onChange={(e) => setMaxPos(e.target.value)} /></label>
          </div>}
          <button className="btn" disabled={STATIC || job?.status === "running"} onClick={run}>{job?.status === "running" ? "Running… (30–90 s)" : "Run backtest"}</button>
          {err && <div className="neg text-sm">{err}</div>}
        </div>
        <label className="text-sm">Parameters (JSON)
          <textarea className="input mt-1 h-56 w-full font-mono text-xs" value={params} onChange={(e) => setParams(e.target.value)} /></label>
      </div>
      {job?.status === "done" && job.result ? "profiles" in (job.result as object) ? <FuturesReport r={job.result as FnoReport} /> : <ReportView r={job.result as Report} /> : null}
    </div>
  );
}
