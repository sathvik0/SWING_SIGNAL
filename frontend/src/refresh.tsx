import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { STATIC, clearCache, get, parseBuilt, send, type Intraday, type Job, type Summary } from "./api";
import { notifyChanges } from "./notify";
import { dataAge, marketHours } from "./status";

/** GitHub repo behind a github.io site: https://<owner>.github.io/<repo>/ */
function repoFromLocation(): { owner: string; repo: string } | null {
  const env = import.meta.env.VITE_REPO as string | undefined; // optional override "owner/repo"
  if (env && env.includes("/")) {
    const [owner, repo] = env.split("/");
    return { owner, repo };
  }
  const host = window.location.hostname;
  if (!host.endsWith(".github.io")) return null;
  const repo = window.location.pathname.split("/").filter(Boolean)[0];
  return repo ? { owner: host.split(".")[0], repo } : null;
}

const TOKEN_KEY = "gh-refresh-token";
const RUN_KEY = "gh-refresh-run";
const AUTO_KEY = "auto-refresh-day";
const WORKFLOW = "refresh-site.yml";
const DISMISSED_KEY = "gh-refresh-dismissed";
const AUTO_EVERY_MIN = 10;

export type Scope = "day" | "all";
/** A refresh in progress, on GitHub (website) or on the backend (full app). */
export type Run = { scope: Scope; started: number; id?: number; job?: string; step?: string; url?: string; publishing?: number; failed?: string; mine: boolean };

/** Workflow step names in plain words. */
const STEPS: Record<string, string> = {
  Tests: "Running the checks", "Day-trading update only": "Updating day trading",
  "F&O and delivery files": "Downloading F&O and delivery data", "Daily pipeline": "Downloading prices and scanning", "Build site": "Building the site",
};

async function gh<T>(token: string, path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(`https://api.github.com/${path}`, {
    ...init,
    headers: { Accept: "application/vnd.github+json", ...(token ? { Authorization: `Bearer ${token}` } : {}), "X-GitHub-Api-Version": "2022-11-28", ...(init?.headers ?? {}) },
  });
  if (!token && !r.ok) throw new Error(`GitHub status unavailable (${r.status})`);
  if (r.status === 401) throw new Error("GitHub rejected the token (expired or wrong). Remove it below and add a new one.");
  if (r.status === 403 || r.status === 404) throw new Error("The token can't run this repo's workflows. It needs access to this repository with Actions: Read and write.");
  if (!r.ok) throw new Error(`GitHub error ${r.status}`);
  return (r.status === 204 ? null : await r.json()) as T;
}

/** The two data files straight from the server, past the page's own cache. */
async function latest(bust: boolean): Promise<{ s: Summary | null; d: Intraday | null }> {
  const base = STATIC ? import.meta.env.BASE_URL + "data/" : "/api/";
  const one = (name: string) => fetch(base + name + (STATIC ? ".json" : "") + (bust ? `?t=${Date.now()}` : ""), { cache: bust ? "no-store" : "no-cache" })
    .then((r) => (r.ok ? r.json() : null)).catch(() => null);
  const [s, d] = await Promise.all([one("summary"), one("intraday")]);
  return { s, d };
}

type GhRun = { id: number; status: string; conclusion: string | null; html_url: string; created_at: string; display_title: string };
type GhJob = { name: string; status: string; conclusion: string | null; steps?: { name: string; status: string }[] };
const failure = (c: string | null) => `The refresh ${c === "cancelled" ? "was cancelled" : "failed"} on GitHub. The data below is from the last good one.`;

type Ctx = {
  summary: Summary | null; intraday: Intraday | null; now: number;
  run: Run | null; error: string | null; message: string | null;
  repo: { owner: string; repo: string } | null; hasToken: boolean; auto: boolean;
  start: (scope: Scope, force?: boolean) => Promise<void>; dismiss: () => void;
  check: () => Promise<void>; saveToken: (t: string) => void; setAuto: (on: boolean) => void;
};
const RefreshCtx = createContext<Ctx | null>(null);
export const useRefresh = () => useContext(RefreshCtx)!;

export function RefreshProvider({ children }: { children: ReactNode }) {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [intraday, setIntraday] = useState<Intraday | null>(null);
  const [now, setNow] = useState(Date.now());
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [token, setToken] = useState(() => localStorage.getItem(TOKEN_KEY) ?? "");
  const [auto, setAutoState] = useState(() => localStorage.getItem(AUTO_KEY) === "1");
  const [run, setRunState] = useState<Run | null>(() => {
    try { const r = JSON.parse(localStorage.getItem(RUN_KEY) || "null"); return r?.scope && Date.now() - r.started < 3600_000 ? r : null; } catch { return null; }
  });
  const repo = STATIC ? repoFromLocation() : null;
  const shown = useRef(""); // build times of the data on screen
  const built = useRef({ day: 0, all: 0 }); // the same, as numbers
  const setRun = useCallback((r: Run | null) => {
    setRunState(r);
    if (r) localStorage.setItem(RUN_KEY, JSON.stringify(r)); else localStorage.removeItem(RUN_KEY);
  }, []);

  /** Show the server's newest data if it differs. Returns whether anything changed. */
  const sync = useCallback(async (bust = false) => {
    const { s, d } = await latest(bust);
    if (!s && !d) return false;
    const key = `${s?.built}|${d?.built}`;
    if (key === shown.current) return false;
    const first = shown.current === "";
    shown.current = key;
    if (s) { setSummary(s); built.current.all = parseBuilt(s.built)?.getTime() ?? 0; }
    if (d) { setIntraday(d); built.current.day = parseBuilt(d.built)?.getTime() ?? 0; notifyChanges(d.live, first); }
    if (!first) clearCache(); // every page re-reads
    return !first;
  }, []);

  useEffect(() => {
    sync();
    const a = setInterval(() => sync(), 60_000);
    const b = setInterval(() => setNow(Date.now()), 15_000);
    return () => { clearInterval(a); clearInterval(b); };
  }, [sync]);

  const start = useCallback(async (scope: Scope, force = false) => {
    setError(null); setMessage(null);
    try {
      if (!STATIC) {
        const j = await send<Job>("POST", scope === "day" ? "intraday/refresh" : `scan${force ? "?backtest=force" : ""}`);
        setRun({ scope, started: Date.now(), job: j.id, step: "Working", mine: true });
        return;
      }
      if (!repo || !token) return;
      const base = `repos/${repo.owner}/${repo.repo}`;
      const info = await gh<{ default_branch: string }>(token, base);
      await gh(token, `${base}/actions/workflows/${WORKFLOW}/dispatches`, {
        method: "POST",
        body: JSON.stringify({ ref: info.default_branch, inputs: { scope, backtest: force ? "force" : "auto" } }),
      });
      setRun({ scope, started: Date.now(), step: "Starting on GitHub", mine: true });
    } catch (e) { setError((e as Error).message); }
  }, [repo?.owner, repo?.repo, token, setRun]);

  // ---- follow the running refresh until its data is on screen
  const poll = useCallback(async () => {
    if (!run || run.failed) return;
    try {
      if (run.job) {
        const j = await get<Job>(`jobs/${run.job}`, true);
        if (j.status === "done") { await sync(true); setRun(null); } else if (j.status === "error") setRun({ ...run, failed: j.error ?? "The refresh failed." });
        return;
      }
      if (!repo) return;
      await sync(!!run.publishing);
      if (built.current[run.scope] >= run.started - 60_000) return setRun(null); // its data is on screen
      if (run.publishing) { // finished on GitHub; the site can take a minute to serve it
        if (Date.now() - run.publishing > 10 * 60_000) setRun(null);
        return;
      }
      const base = `repos/${repo.owner}/${repo.repo}/actions`;
      let id = run.id, url = run.url;
      if (!id) {
        const list = await gh<{ workflow_runs: GhRun[] }>(token, `${base}/workflows/${WORKFLOW}/runs?event=workflow_dispatch&per_page=5`);
        const r = list.workflow_runs.find((x) => Date.parse(x.created_at) >= run.started - 60_000);
        if (!r) return; // GitHub takes a few seconds to list a new run
        id = r.id; url = r.html_url;
      }
      const { jobs } = await gh<{ jobs: GhJob[] }>(token, `${base}/runs/${id}/jobs`);
      const bad = jobs.find((x) => x.status === "completed" && x.conclusion !== "success" && x.conclusion !== "skipped");
      const j = jobs.find((x) => x.status === "in_progress");
      const next: Run = { ...run, id, url };
      if (bad) setRun({ ...next, failed: failure(bad.conclusion) });
      else if (jobs.some((x) => x.name === "deploy" && x.status === "completed")) setRun({ ...next, publishing: Date.now(), step: "Loading the new data" });
      else setRun({ ...next, step: !j ? "Waiting for GitHub" : j.name === "deploy" ? "Publishing the site" : STEPS[j.steps?.find((x) => x.status === "in_progress")?.name ?? ""] ?? "Preparing" });
    } catch (e) { if (run.mine) setError((e as Error).message); } // watching only: try again later
  }, [run, repo?.owner, repo?.repo, token, sync, setRun]);
  const pollRef = useRef(poll);
  pollRef.current = poll;
  const busy = !!run && !run.failed;
  useEffect(() => {
    if (!busy) return;
    pollRef.current();
    // without a token GitHub allows 60 requests an hour
    const a = setInterval(() => pollRef.current(), !STATIC ? 3000 : token ? 8000 : 90_000);
    const b = setInterval(() => setNow(Date.now()), 1000);
    return () => { clearInterval(a); clearInterval(b); };
  }, [busy, run?.started, token]);

  // ---- notice refreshes started elsewhere: another device, the schedule, a code change
  const idle = !run;
  useEffect(() => {
    if (!STATIC || !repo || !idle) return;
    const look = async () => {
      if (document.hidden) return;
      try {
        const { workflow_runs: all } = await gh<{ workflow_runs: GhRun[] }>(token, `repos/${repo.owner}/${repo.repo}/actions/workflows/${WORKFLOW}/runs?per_page=3`);
        const live = all.find((x) => x.status !== "completed");
        const r = live ?? all[0];
        if (!r) return;
        const scope: Scope = r.display_title.startsWith("Day trading") ? "day" : "all";
        const started = Date.parse(r.created_at);
        const found: Run = { scope, started, id: r.id, url: r.html_url, mine: false, step: r.status === "in_progress" ? "Working" : "Waiting for GitHub" };
        if (live) { if (built.current[scope] < started - 60_000) setRun(found); } // else its data is already here
        else if (r.conclusion !== "success" && started > built.current[scope] && localStorage.getItem(DISMISSED_KEY) !== String(r.id)) setRun({ ...found, failed: failure(r.conclusion) });
      } catch { /* only a status line: try again later */ }
    };
    const first = setTimeout(look, 1500);
    const a = setInterval(look, 120_000);
    return () => { clearTimeout(first); clearInterval(a); };
  }, [idle, token, repo?.owner, repo?.repo, setRun]);

  // ---- optional: keep day trading fresh while this page is open
  const lastAuto = useRef(0);
  useEffect(() => {
    if (!auto || !STATIC || !token || busy || !intraday || !marketHours(now)) return;
    const t = new Date(now + 5.5 * 3600_000).getUTCHours() * 60 + new Date(now + 5.5 * 3600_000).getUTCMinutes();
    const age = dataAge(intraday.live, now);
    if (t < 582 || now - lastAuto.current < AUTO_EVERY_MIN * 60_000 || (age !== null && age < AUTO_EVERY_MIN)) return;
    lastAuto.current = now;
    start("day");
  }, [auto, now, busy, intraday, token, start]);

  const check = async () => {
    setMessage("Checking…");
    setMessage((await sync(true)) ? "New data loaded." : "This is the newest published data.");
  };
  const saveToken = (t: string) => {
    if (t) localStorage.setItem(TOKEN_KEY, t); else { localStorage.removeItem(TOKEN_KEY); setRun(null); }
    setToken(t); setError(null);
  };
  const setAuto = (on: boolean) => { localStorage.setItem(AUTO_KEY, on ? "1" : "0"); setAutoState(on); };

  return (
    <RefreshCtx.Provider value={{ summary, intraday, now, run, error, message, repo, hasToken: !!token, auto, start, dismiss: () => { if (run?.id) localStorage.setItem(DISMISSED_KEY, String(run.id)); setRun(null); setError(null); }, check, saveToken, setAuto }}>
      {children}
    </RefreshCtx.Provider>
  );
}

export const builtAt = (x: { built: string } | null) => parseBuilt(x?.built);
export const workflowUrl = (r: { owner: string; repo: string }) => `https://github.com/${r.owner}/${r.repo}/actions/workflows/${WORKFLOW}`;
