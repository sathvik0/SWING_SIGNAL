// Data access. Two modes:
//  * live (default): the FastAPI backend under /api
//  * static (VITE_STATIC=1): the daily snapshot exported as JSON files next to the site
export const STATIC = import.meta.env.VITE_STATIC === "1";

const STATIC_FILES: Record<string, string> = {
  summary: "summary.json",
  strategies: "strategies.json",
  signals: "signals.json",
  picks: "picks.json",
  stocks: "stocks.json",
  ml: "ml.json",
  intraday: "intraday.json",
};

function url(path: string): string {
  if (!STATIC) return `/api/${path}`;
  const base = import.meta.env.BASE_URL + "data/";
  if (STATIC_FILES[path]) return base + STATIC_FILES[path];
  if (path.startsWith("backtests/")) return base + path + ".json";
  if (path.startsWith("stocks/")) return base + "stock/" + path.slice(7) + ".json";
  throw new Error("Not available in the static snapshot");
}

const cache = new Map<string, Promise<unknown>>();

export async function get<T>(path: string, fresh = false): Promise<T> {
  const u = url(path);
  if (!fresh && cache.has(u)) return cache.get(u) as Promise<T>;
  // GitHub Pages lets browsers keep files for 10 minutes; "no-cache" makes the browser
  // check with the server every time (a quick 304 if nothing changed), so a reload after a
  // refresh always gets the new data.
  const p = fetch(u, { cache: STATIC ? "no-cache" : "default" }).then(async (r) => {
    if (!r.ok) {
      cache.delete(u);
      const msg = await r.text().catch(() => "");
      throw new Error(r.status === 404 ? "Not found in this snapshot" : `${r.status} ${msg}`);
    }
    return r.json();
  });
  cache.set(u, p);
  return p as Promise<T>;
}

export async function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (STATIC) throw new Error("This needs the backend (run the app with docker compose).");
  const r = await fetch(`/api/${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail ? String(data.detail) : `${r.status}`);
  return data as T;
}

export function clearCache() {
  cache.clear();
}

// ------------------------------------------------------------------ types
export type Sizing = {
  qty: number; capital_required: number; risk_amount: number; risk_pct: number;
  rr_target1: number | null; rr_target2: number | null; capped: boolean;
};

export type HitRate = {
  outcome: string; hidden: boolean; sample: number; rate: number | null;
  matched_on: string[]; avg_r?: number; reason?: string;
};

export type BtSummary = {
  trades: number; trades_per_year: number | null; win_rate: number; expectancy_r: number;
  expectancy_pct: number; profit_factor: number | null; max_drawdown_pct: number | null;
  cagr_pct: number | null; avg_hold_days: number; is_expectancy_r: number | null;
  oos_expectancy_r: number | null; oos_profit_factor: number | null; oos_flag: string | null;
  base_rate: number | null; start: string; end: string;
};

export type Signal = {
  ticker: string; date: string; strategy: string; strategy_name: string; number: number;
  category: "trend" | "mean_reversion"; entry_trigger: number; stop: number;
  target1: number | null; target2: number | null; exit_rule: string; rationale: string;
  entry_type: "stop" | "open" | "close"; features: Record<string, unknown>;
  name: string | null; sector: string | null; close: number; sizing: Sizing;
  backtest: BtSummary | null; hit_rate: HitRate; ml_prob?: number | null;
};

export type Row = {
  s: string; n: string; sec: string; n50: boolean; n100: boolean; c: number; d1: number;
  m1: number; d200: number; d50: number; e20: number; up: boolean; r2: number; r14: number;
  atr: number; vr: number; to: number; hi52: number; rs3: number | null; rs6: number | null;
};

export type Sector = {
  sec: string; n: number; pct: number; rs6: number | null; m1: number | null;
  d1: number | null; score: number | null; rank?: number; of: number;
};

export type Chart = { bars: [string, number, number, number, number, number][]; visible: number };

export type Summary = {
  built: string; as_of: string; universe: string;
  regime: { date: string; close: number; sma200: number; dist200: number; above: boolean;
    chg1d: number; chg1m: number };
  breadth_all: number; sectors: Sector[]; signal_counts: Record<string, number>;
  n_signals: number; coverage: { symbols: number; bars: number; first: string; last: string;
    missing: string[] };
  anomalies: { s: string; date: string; kind: string; value: number }[];
  sizing: { capital: number; risk_pct: number; max_position_pct: number };
  ai_available: boolean; nifty_chart: Chart; job?: Job | null;
};

export type StrategyCard = {
  number: number; key: string; name: string; category: string; description: string;
  rules: string[]; params: Record<string, unknown>; signals_today: number; rank: number | null;
  backtest: BtSummary | null; equity_curve: [string, number][];
  monte_carlo?: { ret_p5: number; ret_p50: number; ret_p95: number; dd_p5: number;
    prob_losing_year_pct: number } | null;
};

export type Pick = {
  rank: number; symbol: string; name: string | null; sector: string | null;
  sector_rank: number | null; sector_of: number | null; close: number;
  rs3: number | null; rs6: number | null; score: number;
  components: Record<string, number>; best: Signal; strategies: string[];
  positive_edge: number; risk_pct: number; flags: string[]; eligible: boolean;
  events: { earnings_date: string | null; earnings_in_days: number | null;
    news: { title: string; publisher: string | null; date: string | null }[] };
};

export type Commentary = {
  market_note: string; model: string; date: string; generated_at: string;
  picks: { symbol: string; summary: string; risk_flags: string[]; withheld?: boolean }[];
  shortlist: { symbol: string; reason: string }[];
};

export type Period = {
  trades: number; trades_per_year?: number | null; win_rate?: number; avg_win_pct?: number;
  avg_loss_pct?: number; largest_loss_pct?: number; largest_win_pct?: number; avg_r?: number;
  expectancy_pct?: number; expectancy_r?: number; profit_factor?: number | null;
  avg_hold_days?: number; t1_hit_rate?: number; cagr_pct?: number | null;
  max_drawdown_pct?: number | null; final_equity?: number; taken?: number; skipped?: number;
  equity_curve?: [string, number][]; start?: string; end?: string;
};

export type Report = {
  strategy: string; name: string; number: number; category: string;
  params: Record<string, unknown>; start: string; end: string; universe: string;
  symbols: number; costs: { round_trip_cost_pct: number; slippage_bps: number };
  full: Period; in_sample: Period; out_of_sample: Period; oos_flag: string | null;
  by_regime?: Record<string, Period>; by_year?: Record<string, Period>;
  exit_reasons?: Record<string, number>; without_stops?: Period;
  survivorship_note: string; generated_at: string; runtime_s: number;
  monte_carlo?: MonteCarlo | null;
};

export type Pcts = { p5: number; p25: number; p50: number; p75: number; p95: number };

export type MonteCarlo = {
  risk_pct: number; max_position_pct: number; max_concurrent: number; trades_taken: number;
  note: string;
  reshuffle: { runs: number; trades: number; actual_max_dd_pct: number; max_dd_pct: Pcts;
    worst_max_dd_pct: number; pct_runs_worse_dd: number; actual_losing_streak: number;
    losing_streak: Pcts };
  one_year: null | { runs: number; months_sampled_from: number; trades_per_year: number;
    return_pct: Pcts; max_dd_pct: Pcts; prob_losing_year_pct: number;
    prob_dd_worse_than_20_pct: number; prob_return_above_15_pct: number;
    fan: ({ month: number } & Pcts)[] };
};

export type MlReport = {
  version: number; trades: number; n: number; brier: number; brier_base: number;
  skill_pct: number | null; auc: number | null; auc_base: number | null;
  within_strategy_auc: number | null; useful: boolean; start: string; end: string;
  folds: { year: number; train: number; test: number; brier: number; brier_base: number;
    auc: number | null }[];
  calibration: { bin: string; predicted: number; observed: number; n: number }[];
  quintiles: { quintile: number; avg_prob: number; hit_rate: number; avg_r: number;
    n: number }[];
  per_strategy: { strategy: string; n: number; brier: number; brier_base: number;
    skill_pct: number | null; auc: number | null; avg_r_all: number; avg_r_top20: number }[];
  importance: { feature: string; label: string; pct: number }[];
  method: string;
};

export type StockDetail = {
  symbol: string; row: Row | null; chart: Chart; signals: Signal[];
  past_trades: { strategy: string; name: string; signal_date: string; entry_date: string;
    exit_date: string; entry: number; exit: number; ret_pct: number; r: number;
    exit_reason: string; win: boolean }[];
  past_summary: { trades: number; win_rate?: number; avg_r?: number;
    by_strategy?: Record<string, number> };
};

export type Job = {
  id: string; kind: string; status: "running" | "done" | "error"; started: string;
  finished?: string; result: unknown; error: string | null; strategy?: string;
};

// ------------------------------------------------------------------ day trading
export type IntraStats = {
  trades: number; win_rate?: number; avg_r?: number; avg_ret_pct?: number;
  profit_factor?: number | null; target_rate?: number; t1_rate?: number;
};
export type IntraLevels = {
  pdh: number; pdl: number; pdc: number; pivot: number; tc: number; bc: number;
  width_pct: number; r1: number; s1: number;
};
export type IntraWatch = {
  symbol: string; name: string | null; sector: string; sector_rank: number | null;
  sector_of: number | null; sector_supports: boolean | null; side: 1 | -1; trend: string;
  setups: string[]; nr7: boolean; inside: boolean; atr_pct: number; rs6: number | null;
  levels: IntraLevels;
  preopen: { setup: string; entry: number; stop: number; target1: number; target2: number; risk_pct: number } | null;
};
export type IntraPick = {
  symbol: string; name: string | null; sector: string; setup: string; setup_name: string;
  setups: string[]; side: "long" | "short"; trigger: number; stop: number; target: number;
  risk_pct: number; last: number; gap_pct: number; or_high: number; or_low: number;
  target1: number; t1_hit: boolean; t1_time: string | null; exit_time: string | null;
  aligned: boolean; sector_move_pct: number | null; sector_supports: boolean | null;
  status: string; fill: number | null; exit: number | null; backtest: IntraStats | null;
  edge_ok: boolean; score: number; to_trigger_pct: number; entry_time: string | null;
  pnl_r: number | null; window: string | null; after_cutoff: boolean; edge_basis: string;
};
export type IntraMorning = {
  date: string; as_of: string; prev_session: string;
  nifty: { open: number; gap_pct: number; move_930_pct: number; move_now_pct: number;
           or_high: number; or_low: number; direction: "up" | "down" };
  sectors: { sector: string; move_930_pct: number; n: number }[];
  shortlist: IntraPick[]; others: IntraPick[]; candidates: number; cost_pct: number;
  phase: "opening" | "entries" | "manage" | "closed"; window: string | null;
  minutes_to_cutoff: number; minutes_to_exit: number; no_new_entries_after: string;
  triggered: IntraPick[]; plan_stale?: boolean;
};
export type IntraBacktest = {
  days: number; start: string; end: string; cost_pct: number;
  setups: Record<string, Record<"all" | "aligned" | "not_aligned" | "long" | "short", IntraStats>>;
  all: Record<"all" | "aligned" | "not_aligned", IntraStats>;
  windows?: string[];
  by_window?: Record<string, Record<"aligned" | "not_aligned", Record<string, IntraStats>>>;
};
export type Intraday = {
  built: string; mode: "plan" | "morning"; plan_for: string; based_on: string;
  market: { date: string; close: number; chg_pct: number; chg_5d_pct: number; vs_sma20: number;
            vs_sma50: number; vs_sma200: number; bias: "bullish" | "bearish" | "mixed"; score: number };
  watchlist: IntraWatch[]; universe: string; morning: IntraMorning | null;
  backtest: IntraBacktest | null; setups: Record<string, { name: string; rule: string }>;
  params: Record<string, number>;
};

/** "2026-12-22 08:41 UTC" -> Date */
export function parseBuilt(s: string | null | undefined): Date | null {
  if (!s) return null;
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/);
  return m ? new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5])) : null;
}

/** "Tue 22 Dec, 2:41 PM IST" */
export function fmtIST(d: Date | null): string {
  if (!d) return "–";
  return d.toLocaleString("en-IN", { timeZone: "Asia/Kolkata", weekday: "short", day: "numeric", month: "short",
    hour: "numeric", minute: "2-digit", hour12: true }).replace(/\s?(am|pm)/i, (x) => " " + x.trim().toUpperCase()) + " IST";
}

export function ago(d: Date | null, now = Date.now()): string {
  if (!d) return "";
  const m = Math.max(0, Math.round((now - d.getTime()) / 60000));
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} h ${m % 60} min ago`;
  const days = Math.floor(h / 24);
  return `${days} day${days > 1 ? "s" : ""} ago`;
}
