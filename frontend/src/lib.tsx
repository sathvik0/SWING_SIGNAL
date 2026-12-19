import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { STATIC, get, send, type Sizing } from "./api";

// ------------------------------------------------------------------ formatting
export const inr = (v: number | null | undefined, d = 2) =>
  v == null ? "–" : "₹" + v.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
export const num = (v: number | null | undefined, d = 2) =>
  v == null || Number.isNaN(v) ? "–" : v.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
export const pct = (v: number | null | undefined, d = 1, sign = false) =>
  v == null ? "–" : (sign && v > 0 ? "+" : "") + v.toFixed(d) + "%";
export const signed = (v: number | null | undefined, d = 2, suffix = "") =>
  v == null ? "–" : (v > 0 ? "+" : "") + v.toFixed(d) + suffix;
export const tone = (v: number | null | undefined) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
export const crore = (v: number | null | undefined) => (v == null ? "–" : "₹" + v.toLocaleString("en-IN", { maximumFractionDigits: 0 }) + " Cr");

export const ENTRY_LABEL: Record<string, string> = {
  stop: "buy-stop next day", open: "next open", close: "at today's close",
};
export const CATEGORY_LABEL: Record<string, string> = { trend: "Trend", mean_reversion: "Mean reversion" };

// ------------------------------------------------------------------ settings
export type UserSettings = {
  capital: number; risk_pct: number; max_position_pct: number; min_price: number;
  min_avg_turnover_cr: number; market_filter: boolean; universe: string;
};
const DEFAULTS: UserSettings = {
  capital: 1_000_000, risk_pct: 1, max_position_pct: 20, min_price: 50,
  min_avg_turnover_cr: 5, market_filter: false, universe: "nifty500",
};
const KEY = "swing-settings";

type Ctx = { settings: UserSettings; save: (s: UserSettings) => Promise<void> };
const SettingsCtx = createContext<Ctx>({ settings: DEFAULTS, save: async () => {} });

export function SettingsProvider({ children }: { children: ReactNode }) {
  const [settings, setSettings] = useState<UserSettings>(() => {
    try { return { ...DEFAULTS, ...JSON.parse(localStorage.getItem(KEY) || "{}") }; } catch { return DEFAULTS; }
  });
  useEffect(() => {
    if (!STATIC) get<UserSettings>("settings", true).then(setSettings).catch(() => {});
  }, []);
  const save = async (s: UserSettings) => {
    if (!STATIC) s = await send<UserSettings>("PUT", "settings", s);
    localStorage.setItem(KEY, JSON.stringify(s));
    setSettings(s);
  };
  return <SettingsCtx.Provider value={{ settings, save }}>{children}</SettingsCtx.Provider>;
}
export const useSettings = () => useContext(SettingsCtx);

/** Same formula as backend/sizing.py, recomputed for the user's own capital and risk %. */
export function sizeFor(entry: number, stop: number, s: UserSettings, t1?: number | null, t2?: number | null): Sizing {
  const rps = entry - stop;
  if (!(rps > 0)) return { qty: 0, capital_required: 0, risk_amount: 0, risk_pct: 0, rr_target1: null, rr_target2: null, capped: false };
  const qtyRisk = Math.floor((s.capital * s.risk_pct) / 100 / rps);
  const qtyCap = Math.floor((s.capital * s.max_position_pct) / 100 / entry);
  const qty = Math.max(0, Math.min(qtyRisk, qtyCap));
  const rr = (t?: number | null) => (t == null ? null : Math.round(((t - entry) / rps) * 100) / 100);
  return {
    qty, capital_required: qty * entry, risk_amount: qty * rps, risk_pct: (qty * rps * 100) / s.capital,
    rr_target1: rr(t1), rr_target2: rr(t2), capped: qtyCap < qtyRisk,
  };
}

// ------------------------------------------------------------------ data hook
export function useData<T>(path: string | null, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!path) return;
    let live = true;
    setError(null);
    get<T>(path).then((d) => live && setData(d)).catch((e) => live && setError(String(e.message || e)));
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, ...deps]);
  return { data, error };
}

// ------------------------------------------------------------------ sorting
export function useSort<T>(rows: T[], initial: keyof T | ((r: T) => unknown), desc = true) {
  const [key, setKey] = useState<keyof T | ((r: T) => unknown)>(() => initial);
  const [down, setDown] = useState(desc);
  const val = (r: T) => (typeof key === "function" ? (key as (r: T) => unknown)(r) : r[key as keyof T]);
  const sorted = [...rows].sort((a, b) => {
    const x = val(a), y = val(b);
    if (x == null && y == null) return 0;
    if (x == null) return 1;
    if (y == null) return -1;
    const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
    return down ? -c : c;
  });
  const by = (k: keyof T | ((r: T) => unknown)) => {
    if (k === key) setDown(!down); else { setKey(() => k); setDown(true); }
  };
  const mark = (k: keyof T | ((r: T) => unknown)) => (k === key ? (down ? " ▾" : " ▴") : "");
  return { sorted, by, mark };
}

export function Loading({ error }: { error?: string | null }) {
  return <div className="card muted text-sm">{error ? `Couldn't load: ${error}` : "Loading…"}</div>;
}
