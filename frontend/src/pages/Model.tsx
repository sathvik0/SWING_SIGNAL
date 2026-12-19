import { Bar, BarChart, CartesianGrid, Line, ComposedChart, ResponsiveContainer, Scatter, Tooltip, XAxis, YAxis } from "recharts";
import type { MlReport } from "../api";
import Stat from "../components/Stat";
import { Loading, num, pct, signed, tone, useData } from "../lib";

export default function Model() {
  const { data, error } = useData<{ enabled: boolean; report: MlReport | null }>("ml");
  if (!data) return <Loading error={error} />;
  const r = data.report;
  if (!data.enabled || !r)
    return (
      <div className="card text-sm">
        <h1 className="mb-1 text-xl font-semibold">Probability model (phase 2)</h1>
        {data.enabled ? "The model has not been trained yet (needs pip install \".[ml]\")." : "Switched off in config.yaml (ml.enabled: false)."}
      </div>
    );
  const cal = r.calibration.map((c) => ({ ...c, predicted: c.predicted * 100, observed: c.observed * 100 }));
  const diag = [{ predicted: 0, diag: 0 }, { predicted: 100, diag: 100 }];
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Probability model (phase 2)</h1>
        <p className="muted text-xs">LightGBM on signal features, trained walk-forward by year and calibrated with isotonic regression. It predicts the same outcome as the hit rate: Target 1 before the stop for trend strategies, a profitable close for mean reversion. Scored on {r.n.toLocaleString("en-IN")} out-of-sample signals, {r.start} → {r.end}.</p>
      </div>
      <div className={`card text-sm ${r.useful ? "border-emerald-400" : "border-amber-400"}`}>
        <b>{r.useful ? "Verdict: the model adds information." : "Verdict: the model does not beat the simple baseline, so its probabilities are not shown on signals."}</b>{" "}
        {r.useful
          ? "Its out-of-sample Brier score is better than using each strategy's own past win rate, so signals show its calibrated probability."
          : `The baseline is each strategy's own past win rate. The model's Brier score is ${r.brier} vs ${r.brier_base} for the baseline (lower is better), and within a strategy it ranks signals no better than chance (AUC ${num(r.within_strategy_auc)}, 0.5 = coin flip). In plain words: once you know which strategy fired, RSI, ATR, volume, trend distance, relative strength and stop size do not tell good setups from bad ones in this data. The strategy's backtest edge is what matters.`}
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Brier score (model)" value={num(r.brier, 4)} sub={`baseline ${num(r.brier_base, 4)}`} />
        <Stat label="Brier skill vs baseline" value={pct(r.skill_pct, 1, true)} cls={tone(r.skill_pct)} sub="> 0 means better" />
        <Stat label="AUC (all signals)" value={num(r.auc, 3)} sub={`baseline ${num(r.auc_base, 3)}`} />
        <Stat label="AUC within a strategy" value={num(r.within_strategy_auc, 3)} sub="0.5 = coin flip" />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="card">
          <h3 className="font-semibold">Calibration</h3>
          <p className="muted mb-1 text-xs">Predicted probability vs how often it actually happened (dots), by 10% bucket with at least 30 signals. On the dashed line = perfectly calibrated.</p>
          <ResponsiveContainer width="100%" height={240}>
            <ComposedChart margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" />
              <XAxis type="number" dataKey="predicted" domain={[0, 100]} tick={{ fontSize: 10 }} tickFormatter={(v) => `${v}%`} />
              <YAxis type="number" domain={[0, 100]} tick={{ fontSize: 10 }} width={40} tickFormatter={(v) => `${v}%`} />
              <Tooltip formatter={(v: number, n: string) => [`${v.toFixed(1)}%`, n]} labelFormatter={() => ""} />
              <Line data={diag} dataKey="diag" stroke="#94a3b8" strokeDasharray="4 4" dot={false} isAnimationActive={false} name="perfect" />
              <Scatter data={cal} dataKey="observed" fill="#4f46e5" name="observed" />
            </ComposedChart>
          </ResponsiveContainer>
        </div>
        <div className="card">
          <h3 className="font-semibold">Did higher probabilities trade better?</h3>
          <p className="muted mb-1 text-xs">Out-of-sample signals split into fifths by predicted probability. Hit rate rises mostly because the model learned which strategies win often; average R (what you earn) does not rise with it.</p>
          <ResponsiveContainer width="100%" height={200}>
            <BarChart data={r.quintiles} margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
              <XAxis dataKey="quintile" tick={{ fontSize: 10 }} tickFormatter={(q) => `Q${q}`} />
              <YAxis tick={{ fontSize: 10 }} width={44} />
              <Tooltip formatter={(v: number) => v.toFixed(3)} labelFormatter={(q) => `Quintile ${q}`} />
              <Bar dataKey="avg_r" name="Avg R" fill="#6366f1" isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
          <table className="tbl mt-1 text-xs"><thead><tr><th>Fifth</th><th className="num">Avg prob.</th><th className="num">Hit rate</th><th className="num">Avg R</th><th className="num">Signals</th></tr></thead>
            <tbody>{r.quintiles.map((q) => <tr key={q.quintile}><td>Q{q.quintile}</td><td className="num">{pct(q.avg_prob * 100, 0)}</td><td className="num">{pct(q.hit_rate, 1)}</td><td className={`num ${tone(q.avg_r)}`}>{signed(q.avg_r, 3)}</td><td className="num">{q.n.toLocaleString("en-IN")}</td></tr>)}</tbody></table>
        </div>
      </div>
      <div className="card">
        <h3 className="mb-1 font-semibold">By strategy (out of sample)</h3>
        <div className="overflow-x-auto"><table className="tbl text-xs">
          <thead><tr><th>Strategy</th><th className="num">Signals</th><th className="num">Brier</th><th className="num">Baseline</th><th className="num">Skill</th><th className="num">AUC</th><th className="num">Avg R all</th><th className="num">Avg R top 20%</th></tr></thead>
          <tbody>{r.per_strategy.map((s) => <tr key={s.strategy}><td>{s.strategy.replace(/_/g, " ")}</td><td className="num">{s.n.toLocaleString("en-IN")}</td><td className="num">{num(s.brier, 4)}</td><td className="num">{num(s.brier_base, 4)}</td>
            <td className={`num ${tone(s.skill_pct)}`}>{pct(s.skill_pct, 1, true)}</td><td className="num">{num(s.auc, 3)}</td><td className={`num ${tone(s.avg_r_all)}`}>{signed(s.avg_r_all, 3)}</td><td className={`num ${tone(s.avg_r_top20)}`}>{signed(s.avg_r_top20, 3)}</td></tr>)}</tbody>
        </table></div>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <div className="card">
          <h3 className="mb-1 font-semibold">Walk-forward folds</h3>
          <div className="overflow-x-auto"><table className="tbl text-xs"><thead><tr><th>Test year</th><th className="num">Train</th><th className="num">Test</th><th className="num">Brier</th><th className="num">Baseline</th><th className="num">AUC</th></tr></thead>
            <tbody>{r.folds.map((f) => <tr key={f.year}><td>{f.year}</td><td className="num">{f.train.toLocaleString("en-IN")}</td><td className="num">{f.test.toLocaleString("en-IN")}</td>
              <td className={`num ${f.brier < f.brier_base ? "pos" : "neg"}`}>{num(f.brier, 4)}</td><td className="num">{num(f.brier_base, 4)}</td><td className="num">{num(f.auc, 3)}</td></tr>)}</tbody></table></div>
          <p className="muted mt-1 text-xs">Each year is predicted by a model trained only on trades that had closed before that year started.</p>
        </div>
        <div className="card">
          <h3 className="mb-1 font-semibold">What the model relies on</h3>
          <div className="space-y-1 text-xs">{r.importance.map((f) => (
            <div key={f.feature} className="flex items-center gap-2"><span className="w-32 shrink-0 sm:w-40">{f.label}</span>
              <div className="min-w-0 flex-1"><div className="h-2 rounded bg-indigo-500" style={{ width: `${Math.max(2, f.pct)}%` }} /></div>
              <span className="muted w-10 shrink-0 text-right">{f.pct}%</span></div>))}</div>
          <p className="muted mt-1 text-xs">Share of the model's total split gain (production model on all data).</p>
        </div>
      </div>
      <details className="card text-xs"><summary className="cursor-pointer font-semibold">Method</summary><pre className="mt-2 whitespace-pre-wrap">{r.method}</pre></details>
    </div>
  );
}
