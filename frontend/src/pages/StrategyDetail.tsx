import { Link, useParams } from "react-router-dom";
import type { Report, StrategyCard } from "../api";
import ReportView from "../components/ReportView";
import { CATEGORY_LABEL, Loading, useData } from "../lib";

export default function StrategyDetail() {
  const { key = "" } = useParams();
  const { data: list } = useData<{ strategies: StrategyCard[] }>("strategies");
  const { data: r, error } = useData<Report>(`backtests/${key}`, [key]);
  const s = list?.strategies.find((x) => x.key === key);
  return (
    <div className="space-y-4">
      <Link to="/strategies" className="muted text-sm hover:underline">← Strategies</Link>
      {s && (
        <div className="card">
          <h1 className="text-xl font-semibold"><span className="muted">{s.number}.</span> {s.name}</h1>
          <div className="muted mb-2 text-xs">{CATEGORY_LABEL[s.category]} · <Link className="underline" to={`/signals?strategy=${s.key}`}>{s.signals_today} signals today</Link></div>
          <p className="mb-2 text-sm">{s.description}</p>
          <ul className="list-disc space-y-0.5 pl-5 text-sm">{s.rules.map((x) => <li key={x}>{x}</li>)}</ul>
          <details className="mt-2 text-xs"><summary className="muted cursor-pointer">Parameters</summary>
            <pre className="mt-1 overflow-x-auto">{JSON.stringify(s.params, null, 2)}</pre></details>
        </div>
      )}
      {r ? <ReportView r={r} /> : <Loading error={error} />}
    </div>
  );
}
