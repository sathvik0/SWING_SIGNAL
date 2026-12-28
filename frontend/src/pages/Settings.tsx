import { useEffect, useState } from "react";
import { STATIC, get, send } from "../api";
import { useSettings, type UserSettings } from "../lib";

export default function Settings() {
  const { settings, save } = useSettings();
  const [s, setS] = useState<UserSettings>(settings);
  const [msg, setMsg] = useState("");
  const [wl, setWl] = useState("");
  useEffect(() => setS(settings), [settings]);
  useEffect(() => { if (!STATIC) get<{ symbols: string[] }>("watchlist", true).then((w) => setWl(w.symbols.join(", "))).catch(() => {}); }, []);
  const field = (k: keyof UserSettings, label: string, help?: string) => (
    <label className="block text-sm">{label}
      <input type="number" step="any" className="input mt-1 w-full" value={s[k] as number}
        onChange={(e) => setS({ ...s, [k]: Number(e.target.value) })} />
      {help && <span className="muted text-xs">{help}</span>}
    </label>
  );
  const submit = async () => {
    try { await save(s); setMsg("Saved."); } catch (e) { setMsg(String((e as Error).message)); }
  };
  return (
    <div className="max-w-2xl space-y-4">
      <h1 className="text-xl font-semibold">Settings</h1>
      <div className="card space-y-3">
        <h2 className="font-semibold">Position sizing</h2>
        {field("capital", "Capital (₹)")}
        {field("risk_pct", "Risk per trade (%)", "Quantity = capital × risk% ÷ (entry − stop)")}
        {field("max_position_pct", "Max position (% of capital)")}
      </div>
      <div className="card space-y-3">
        <h2 className="font-semibold">Filters and universe {STATIC && <span className="muted text-xs font-normal">(apply on the next scan in the full app)</span>}</h2>
        {field("min_price", "Minimum price (₹)")}
        {field("min_avg_turnover_cr", "Minimum 20-day average turnover (₹ Cr)")}
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={s.market_filter} onChange={(e) => setS({ ...s, market_filter: e.target.checked })} />
          Market filter: only scan when Nifty 50 is above its 200 DMA (mean-reversion strategies always require it)</label>
        <label className="block text-sm">Universe
          <select className="input mt-1 w-full" value={s.universe} onChange={(e) => setS({ ...s, universe: e.target.value })}>
            {[["nifty50", "Nifty 50"], ["nifty100", "Nifty 100"], ["nifty200", "Nifty 200"], ["nifty500", "Nifty 500"], ["fno", "F&O stocks"], ["watchlist", "My watchlist"]].map(([u, label]) => <option key={u} value={u}>{label}</option>)}
          </select></label>
      </div>
      <div className="flex items-center gap-3"><button className="btn" onClick={submit}>Save</button><span className="muted text-sm">{msg}</span></div>
      {!STATIC && (
        <div className="card space-y-2">
          <h2 className="font-semibold">Watchlist</h2>
          <textarea className="input h-24 w-full" value={wl} onChange={(e) => setWl(e.target.value)} placeholder="RELIANCE, TCS, …" />
          <button className="btn-ghost" onClick={async () => {
            const w = await send<{ symbols: string[] }>("PUT", "watchlist", { symbols: wl.split(/[\s,]+/).filter(Boolean) });
            setWl(w.symbols.join(", ")); setMsg("Watchlist saved. Choose the watchlist universe and run a scan.");
          }}>Save watchlist</button>
        </div>
      )}
    </div>
  );
}
