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
  coverage: "coverage.json",
  fno: "fno.json",
  confirm: "confirm.json",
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

// Pages re-read their data whenever the version changes (after a refresh), without a reload.
let version = 0;
const listeners = new Set<() => void>();
export const dataVersion = {
  get: () => version,
  subscribe: (f: () => void) => { listeners.add(f); return () => { listeners.delete(f); }; },
};

export function clearCache() {
  cache.clear();
  version += 1;
  listeners.forEach((f) => f());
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
  // futures strategies only: "is" = tuning years, "oos" = validation years
  kind?: "futures"; tune_end?: string; enough?: boolean; ci?: [number, number] | null; outdated?: boolean;
};

export type Holding = { key: string; name: string; max_days: number; stop: number;
  target: number | null; trail: string | null };

export type Signal = {
  ticker: string; date: string; strategy: string; strategy_name: string; number: number;
  category: "trend" | "mean_reversion"; entry_trigger: number; stop: number;
  target1: number | null; target2: number | null; exit_rule: string; rationale: string;
  entry_type: "stop" | "open" | "close"; features: Record<string, unknown>;
  name: string | null; sector: string | null; close: number; sizing: Sizing | null;
  direction?: "long" | "short"; market?: "cash" | "futures"; lot?: number | null; holding?: Holding[]; oi_tag?: OiTag | null;
  oi_known?: boolean | null; oi_chg_pct?: number | null; deliv_x?: number | null;
  backtest: BtSummary | null; hit_rate: HitRate; ml_prob?: number | null;
};

export type Row = {
  s: string; n: string; sec: string; n50: boolean; n100: boolean; c: number; d1: number;
  m1: number; d200: number; d50: number; e20: number; up: boolean; r2: number; r14: number;
  atr: number; vr: number; to: number; hi52: number; rs3: number | null; rs6: number | null;
  std?: 1 | -1 | null; stl?: number | null; stn?: number | null; // Supertrend: colour, line, days
};

export type Sector = {
  sec: string; n: number; pct: number; rs6: number | null; m1: number | null;
  d1: number | null; score: number | null; rank?: number; of: number;
};

export type Chart = { bars: [string, number, number, number, number, number][]; visible: number; st?: [number | null, number][] };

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

export type SignalsFile = { date: string; signals: Signal[];
  fno?: { date: string | null; ban_date: string | null; deliv_date?: string | null } | null };

export type OiTag = "long_buildup" | "short_buildup" | "short_covering" | "long_unwinding" | "neutral";
export type FnoRow = { symbol: string; name: string | null; sector: string | null; close: number;
  chg_pct: number | null; oi_chg_pct: number | null; oi_5d_pct: number | null; tag: OiTag | null;
  tag_days: number; vol_x: number | null; deliv_pct: number | null; deliv_x: number | null;
  turnover_cr: number | null; banned: boolean; picked: string[] };
export type SqueezeRow = FnoRow & { width_rank_pct: number | null; tight_days: number;
  sessions_left: number; place: "inside" | "above" | "below"; upper: number; lower: number;
  to_upper_pct: number | null; to_lower_pct: number | null };
export type FnoFile = { date: string; stocks: FnoRow[]; squeeze: SqueezeRow[];
  tags: { price_pct: number; oi_pct: number } };
export type FilterVerdict = "helped" | "hurt" | "unclear" | "few";
type Tested = { trades: number; enough: boolean; expectancy_r?: number | null; win_rate?: number | null; ci?: [number, number] | null };
type ByPeriod<T> = { tuning: T; validation: T; both: T };
export type ConfirmStrategy = {
  number: number; name: string; category: string; outdated: boolean; base: ByPeriod<Tested>;
  filters: Record<string, ByPeriod<Tested> & { verdict: FilterVerdict; kept_pct: number | null;
    diff: ByPeriod<number | null> & { ci: [number, number] | null } }>;
  tags: Record<OiTag, ByPeriod<{ trades: number; expectancy_r: number | null }>>;
};
export type ConfirmFile = { start: string; tune_end: string; validation_end: string; comparisons: number;
  judged: number; chance: number; strategies: Record<string, ConfirmStrategy>;
  filters: { key: string; name: string; rule: string; verdicts: Record<FilterVerdict, number> }[] };
export type HoldTest = { tuning_r: number | null; validation_r: number | null; trades: number; enough: boolean };

// ------------------------------------------------------------------ futures test reports
export type FnoSide = "all" | "long" | "short";
export type FnoStats = {
  trades: number; enough: boolean; win_rate?: number; expectancy_r?: number;
  profit_factor?: number | null; avg_hold_days?: number; ci?: [number, number] | null;
  avg_win_r?: number; avg_loss_r?: number; largest_loss_r?: number; gross_r?: number;
  today_r?: number; target_rate?: number; mfe_r?: number; mae_r?: number; best_move_r?: number;
  worst_move_r?: number; exits?: Record<string, number>;
};
type FnoAccount = { taken: number; not_taken: number; cagr_pct: number | null;
  max_drawdown_pct: number | null; equity_curve?: [string, number][] };
type FnoPeriod = "tuning" | "validation" | "both";
export type FnoReport = {
  kind: "futures"; strategy: string; capital: number; start: string; tune_end: string;
  validation_end: string; min_trades: number; default_hold: string; generated_at: string;
  outdated?: boolean; settings_tried?: number;
  settings: { risk_pct: number; max_open_positions: number; max_exposure_x: number;
    stop_atr: number; trail_atr: number; slippage_bps: number };
  profiles: Record<string, { name: string; max_days: number; target_r: number | null;
    trail: string | null; skipped: Record<string, number>;
    sides: Record<FnoSide, Record<FnoPeriod, FnoStats> & { by_year?: Record<string, FnoStats>;
      by_regime?: Record<string, FnoStats>; portfolio: Record<FnoPeriod, FnoAccount> }> }>;
  forward: Record<FnoSide, Record<FnoPeriod, Record<string, { avg_pct: number | null;
    up_pct: number | null }>>>;
};

export type StrategyCard = {
  number: number; key: string; name: string; category: string; description: string;
  rules: string[]; params: Record<string, unknown>; signals_today: number; rank: number | null;
  market?: "cash" | "futures"; sides?: Record<"long" | "short", BtSummary | null> | null;
  holds?: Record<string, Record<"long" | "short", HoldTest>> | null;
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
    exit_reason: string; win: boolean; direction?: "long" | "short" }[];
  past_summary: { trades: number; win_rate?: number; avg_r?: number;
    by_strategy?: Record<string, number> };
};

export type Job = {
  id: string; kind: string; status: "running" | "done" | "error"; started: string;
  finished?: string; result: unknown; error: string | null; strategy?: string;
};

// ------------------------------------------------------------------ day trading
export type Verdict = "promising" | "mixed" | "losing" | "few";
export type IntraStats = {
  trades: number; days: number; verdict: Verdict; win_rate?: number; avg_r?: number; day_avg_r?: number;
  profit_factor?: number | null; target_rate?: number; worst_r?: number;
  first_half_r?: number | null; second_half_r?: number | null;
};
export type IntraGroup = Record<"all" | "aligned" | "not_aligned" | "long" | "short", IntraStats> & {
  windows: Record<string, IntraStats>;
};
export type IdeaState = "enter" | "wait" | "active" | "target" | "stopped" | "closed" | "late" | "expired";
export type Idea = {
  symbol: string; name: string | null; sector: string; setup: string; segment: string;
  side: "long" | "short"; type: "stop" | "signal"; entry: number; stop: number; target1: number;
  target: number; risk_pct: number; reward_r: number; last: number; away_pct: number;
  state: IdeaState; why: string | null; signal_time: string | null; fill: number | null;
  entry_time: string | null; exit_time: string | null; exit: number | null; t1_time: string | null;
  pnl_pct: number | null; nifty_move: number | null; sector_move: number | null; aligned: boolean;
  verdict: Verdict; edge_r: number | null; win_rate: number | null; trades: number; days: number;
  also: string[]; passes: boolean;
};
export type IntraLive = {
  date: string; as_of: string; data_to: string; phase: "opening" | "entries" | "manage" | "closed";
  nifty: { last: number; move_pct: number }; sectors: { sector: string; move_pct: number }[];
  best: string[]; ideas: Idea[]; prev_session: string; plan_stale: boolean;
};
export type IntraWatch = {
  symbol: string; name: string | null; sector: string; sector_rank: number | null;
  sector_of: number | null; sector_supports: boolean | null; side: "long" | "short"; setups: string[];
  preopen: { setup: string; entry: number; stop: number; target1: number; target: number } | null;
};
export type Intraday = {
  built: string; mode: "plan" | "morning"; based_on: string;
  market: { date: string; close: number; chg_pct: number; bias: "bullish" | "bearish" | "mixed" };
  watchlist: IntraWatch[]; live: IntraLive | null;
  backtest: { days: number; start: string; end: string; split: string; cost_pct: number;
    windows: string[]; total: IntraGroup; setups: Record<string, IntraGroup> } | null;
  segments: Record<string, { name: string; plain: string }>;
  setups: Record<string, { name: string; segment: string; rule: string }>;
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

export type CoverageSource = {
  key: string; label: string; provider: string; ok: number; gaps: number; waiting: number; not_loaded: number;
  pct: number | null; first: string | null; last: string | null;
};
export type Coverage = {
  built: string; from: string; to: string; sources: CoverageSource[];
  grid: Record<string, Record<string, { ok: number; gap: number; todo: number }>>;
  gaps: { date: string; source: string; status: string; detail: string | null }[]; gaps_total: number; manual_files: number;
  fno: { date: string | null; count: number; ever: number; since: string | null; joined: string[]; left: string[] };
  stocks: { symbol: string; no_price: number; no_delivery: number; days: number }[];
  actions: { confirmed: number; detected: { symbol: string; ex_date: string; factor: number }[]; unconfirmed: { symbol: string; ex_date: string; purpose: string }[] };
};
