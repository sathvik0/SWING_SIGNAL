import { useCallback, useEffect, useRef, useState } from "react";
import { STATIC, ago, clearCache, fmtIST, get, parseBuilt, send, type Intraday, type Job, type Summary } from "../api";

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
const RUN_KEY = "gh-refresh-run"; // {id, started} of a run this browser started
const WORKFLOW = "refresh-site.yml";

/** Next scheduled site refresh: weekdays 09:35 and 16:35 IST. */
function nextAuto(now = new Date()): Date {
  const IST = 5.5 * 3600_000;
  const local = new Date(now.getTime() + IST); // IST wall clock in UTC fields
  for (let d = 0; d < 8; d++) {
    for (const [h, m] of [[9, 35], [16, 35]]) {
      const c = new Date(Date.UTC(local.getUTCFullYear(), local.getUTCMonth(), local.getUTCDate() + d, h, m) - IST);
      const wd = new Date(c.getTime() + IST).getUTCDay();
      if (wd >= 1 && wd <= 5 && c > now) return c;
    }
  }
  return now;
}

/** Newest build times straight from the server, past every cache. */
async function freshBuilt(): Promise<string> {
  const base = STATIC ? import.meta.env.BASE_URL + "data/" : "/api/";
  const t = `?t=${Date.now()}`;
  const [s, d] = await Promise.all([
    fetch(base + (STATIC ? "summary.json" : "summary") + t, { cache: "no-store" }).then((r) => r.json()).catch(() => ({})),
    fetch(base + (STATIC ? "intraday.json" : "intraday") + t, { cache: "no-store" }).then((r) => r.json()).catch(() => ({})),
  ]);
  return `${s.built ?? ""}|${d.built ?? ""}`;
}

type RunState = { id?: number; started: number; status: string; step?: string; conclusion?: string | null; url?: string; scope?: "day" | "all" };

async function gh<T>(token: string, path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(`https://api.github.com/${path}`, {
    ...init,
    headers: { Accept: "application/vnd.github+json", Authorization: `Bearer ${token}`, "X-GitHub-Api-Version": "2022-11-28", ...(init?.headers ?? {}) },
  });
  if (r.status === 401) throw new Error("GitHub rejected the token (expired or wrong). Remove it and add a new one.");
  if (r.status === 403 || r.status === 404) throw new Error("The token can't run this repo's workflows. It needs access to this repository with Actions: Read and write.");
  if (!r.ok) throw new Error(`GitHub error ${r.status}`);
  return (r.status === 204 ? null : await r.json()) as T;
}

export default function RefreshButton() {
  const [open, setOpen] = useState(false);
  const [built, setBuilt] = useState<string | null>(null);
  const [builtDay, setBuiltDay] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [token, setToken] = useState<string>(() => localStorage.getItem(TOKEN_KEY) ?? "");
  const [draft, setDraft] = useState("");
  const [force, setForce] = useState(false);
  const [run, setRun] = useState<RunState | null>(() => {
    try { return JSON.parse(localStorage.getItem(RUN_KEY) || "null"); } catch { return null; }
  });
  const [now, setNow] = useState(Date.now());
  const box = useRef<HTMLDivElement>(null);
  const repo = STATIC ? repoFromLocation() : null;

  useEffect(() => {
    if (!open) return;
    get<Summary>("summary", true).then((s) => setBuilt(s.built)).catch(() => {});
    get<Intraday>("intraday", true).then((d) => setBuiltDay(fmtIST(parseBuilt(d.built)) + (d.morning ? ` (live data to ${d.morning.as_of})` : " (plan)"))).catch(() => {});
  }, [open]);
  useEffect(() => {
    const close = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);

  const [shown, setShown] = useState<string | null>(null); // build times this page shows
  const [check, setCheck] = useState<string | null>(null);
  useEffect(() => {
    Promise.all([get<Summary>("summary").catch(() => null), get<Intraday>("intraday").catch(() => null)])
      .then(([a, b]) => setShown(`${a?.built ?? ""}|${b?.built ?? ""}`));
  }, []);
  const reload = () => { clearCache(); window.location.reload(); };
  const checkAndReload = async () => {
    setCheck("Checking for new data…");
    const latest = await freshBuilt();
    if (shown !== null && latest === shown) {
      const newest = [parseBuilt(latest.split("|")[0]), parseBuilt(latest.split("|")[1])]
        .filter(Boolean).sort((a, b) => b!.getTime() - a!.getTime())[0] ?? null;
      setCheck(`You already have the latest data: refreshed ${fmtIST(newest)} (${ago(newest)}). Next automatic refresh ${fmtIST(nextAuto())}.`);
    } else {
      setCheck("New data found. Reloading…");
      reload();
    }
  };
  const saveRun = (r: RunState | null) => {
    setRun(r);
    if (r) localStorage.setItem(RUN_KEY, JSON.stringify(r)); else localStorage.removeItem(RUN_KEY);
  };

  // ---- full app (docker compose): run jobs on the backend
  useEffect(() => {
    if (!job || job.status !== "running") return;
    const t = setInterval(async () => {
      const j = await get<Job>(`jobs/${job.id}`, true).catch(() => null);
      if (j && j.status !== "running") {
        setJob(j);
        if (j.status === "done") reload();
        else setErr(j.error ?? "failed");
      }
    }, 3000);
    return () => clearInterval(t);
  }, [job]);
  const start = async (path: string) => {
    setErr(null);
    try { setJob(await send<Job>("POST", path)); } catch (e) { setErr((e as Error).message); }
  };

  // ---- website: start the GitHub Actions refresh and follow it
  const poll = useCallback(async () => {
    if (!run || !repo || !token || run.conclusion !== undefined) return;
    try {
      const base = `repos/${repo.owner}/${repo.repo}/actions`;
      let id = run.id;
      let r: { id: number; status: string; conclusion: string | null; html_url: string; created_at: string } | undefined;
      if (!id) {
        const list = await gh<{ workflow_runs: typeof r[] }>(token, `${base}/workflows/${WORKFLOW}/runs?event=workflow_dispatch&per_page=5`);
        r = list.workflow_runs.find((x) => x && Date.parse(x.created_at) >= run.started - 60_000);
        if (!r) return; // GitHub takes a few seconds to list a new run
        id = r.id;
      } else {
        r = await gh(token, `${base}/runs/${id}`);
      }
      if (!r) return;
      let step: string | undefined;
      if (r.status !== "completed") {
        const jobs = await gh<{ jobs: { name: string; status: string; steps?: { name: string; status: string }[] }[] }>(token, `${base}/runs/${id}/jobs`);
        const j = jobs.jobs.find((x) => x.status === "in_progress");
        step = j ? `${j.name === "deploy" ? "Publishing" : ""} ${j.steps?.find((s) => s.status === "in_progress")?.name ?? ""}`.trim() : undefined;
      }
      const next: RunState = { ...run, id, status: r.status, step, url: r.html_url, conclusion: r.status === "completed" ? r.conclusion : undefined };
      saveRun(next);
      if (next.conclusion === "success") setTimeout(() => { saveRun(null); reload(); }, 20_000); // let Pages publish
    } catch (e) { setErr((e as Error).message); }
  }, [run, repo, token]);
  useEffect(() => {
    if (!run || run.conclusion !== undefined) return;
    poll();
    const t = setInterval(poll, 10_000);
    const c = setInterval(() => setNow(Date.now()), 1000);
    return () => { clearInterval(t); clearInterval(c); };
  }, [run?.id, run?.started, run?.conclusion, poll]);

  /** Start the site refresh on GitHub. Both scopes refresh day trading; "all" also
   *  downloads prices and re-runs the swing scan and top picks. */
  const startRefresh = async (scope: "day" | "all") => {
    if (!repo || !token) return;
    setErr(null);
    try {
      const info = await gh<{ default_branch: string }>(token, `repos/${repo.owner}/${repo.repo}`);
      await gh(token, `repos/${repo.owner}/${repo.repo}/actions/workflows/${WORKFLOW}/dispatches`, {
        method: "POST",
        body: JSON.stringify({ ref: info.default_branch, inputs: { scope, backtest: scope === "all" && force ? "force" : "auto" } }),
      });
      saveRun({ started: Date.now(), status: "starting", scope });
    } catch (e) { setErr((e as Error).message); }
  };
  const saveToken = () => {
    const t = draft.trim();
    if (!t) return;
    localStorage.setItem(TOKEN_KEY, t);
    setToken(t); setDraft("");
  };
  const removeToken = () => { localStorage.removeItem(TOKEN_KEY); setToken(""); saveRun(null); };

  const running = (job?.status === "running") || (!!run && run.conclusion === undefined);
  const mins = run ? Math.floor((now - run.started) / 60000) : 0;
  const secs = run ? Math.floor(((now - run.started) / 1000) % 60) : 0;
  const runUrl = repo ? `https://github.com/${repo.owner}/${repo.repo}/actions/workflows/${WORKFLOW}` : null;
  const tokenUrl = "https://github.com/settings/personal-access-tokens/new";

  return (
    <div className="relative ml-auto shrink-0 sm:order-last" ref={box}>
      <button className="btn !px-2.5 !py-1 text-xs" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className={running ? "inline-block animate-spin" : ""}>⟳</span> {running ? "Refreshing…" : "Refresh"}
      </button>
      {open && (
        <div className="card absolute right-0 z-30 mt-2 w-80 max-w-[calc(100vw-1.5rem)] space-y-2 !p-3 text-xs shadow-lg">
          <div className="muted">Swing scan built {built ? fmtIST(parseBuilt(built)) : "…"}<br />Day trading built {builtDay ?? "…"}</div>
          {!STATIC ? (
            <>
              <button className="btn w-full justify-center" disabled={running} onClick={() => start("intraday/refresh")}>Refresh day trading now (fast)</button>
              <button className="btn-ghost w-full justify-center" disabled={running} onClick={() => start("scan")}>Refresh everything (prices, swing scan, day trading)</button>
              {running && <div className="muted">Running {job?.kind}… the page reloads when it's done.</div>}
            </>
          ) : !repo ? (
            <p>Refresh works on the GitHub Pages site (…github.io/&lt;repo&gt;).</p>
          ) : run ? (
            <div className="space-y-1.5">
              <div className="font-medium">
                {run.conclusion === undefined ? <>{run.scope === "day" ? "Refreshing day trading" : "Refreshing everything"}… {mins}:{String(secs).padStart(2, "0")}</> :
                  run.conclusion === "success" ? <span className="pos">Done. Loading the new data…</span> :
                  <span className="neg">The refresh {run.conclusion ?? "stopped"}.</span>}
              </div>
              {run.conclusion === undefined && <div className="muted">{run.status === "starting" ? "Starting on GitHub…" : run.status === "queued" ? "Queued on GitHub…" : run.step || "Running…"} {run.scope === "day" ? "Usually about 3 minutes." : `Usually 5–10 minutes (${force ? "15–20 with backtests" : "longer if the weekly backtests are due"}).`} You can close this; progress continues.</div>}
              {run.url && <a className="text-indigo-600 underline dark:text-indigo-400" href={run.url} target="_blank" rel="noreferrer">See it on GitHub</a>}
              {run.conclusion !== undefined && run.conclusion !== "success" && <button className="btn-ghost w-full justify-center" onClick={() => saveRun(null)}>OK</button>}
            </div>
          ) : token ? (
            <>
              <button className="btn w-full justify-center" onClick={() => startRefresh("day")}>Refresh day trading now</button>
              <div className="muted">Fresh 5-minute prices, live shortlist with Entry / SL / targets, triggered trades and P&amp;L. About 3 minutes.</div>
              <button className="btn-ghost w-full justify-center" onClick={() => startRefresh("all")}>Refresh everything</button>
              <div className="muted">Day trading plus the latest daily prices, swing scan and top picks. 5–10 minutes.</div>
              <label className="flex items-center gap-1.5"><input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} /> With "Refresh everything", also re-run all backtests (+10 minutes)</label>
              <button className="muted underline" onClick={removeToken}>Remove the GitHub token from this browser</button>
            </>
          ) : (
            <>
              <div className="font-medium">One-tap refresh: one-time setup on this device</div>
              <ol className="list-decimal space-y-1 pl-4">
                <li><a className="text-indigo-600 underline dark:text-indigo-400" href={tokenUrl} target="_blank" rel="noreferrer">Create a fine-grained GitHub token</a>: any name, expiry up to you; <b>Repository access</b> → Only select repositories → <b>{repo.repo}</b>; <b>Permissions</b> → Actions → <b>Read and write</b>. Nothing else.</li>
                <li>Paste it here. It stays in this browser only (not in the site or the repo).</li>
              </ol>
              <div className="flex gap-1">
                <input className="min-w-0 flex-1 rounded border border-slate-300 bg-transparent px-2 py-1 dark:border-slate-700" type="password" placeholder="github_pat_…" value={draft} onChange={(e) => setDraft(e.target.value)} />
                <button className="btn !py-1" onClick={saveToken} disabled={!draft.trim()}>Save</button>
              </div>
              <div className="muted">Without a token: {runUrl && <a className="underline" href={runUrl} target="_blank" rel="noreferrer">open the job on GitHub</a>} → Run workflow, then Reload when it's done.</div>
            </>
          )}
          <button className="btn-ghost w-full justify-center" onClick={checkAndReload}>Reload latest data</button>
          {check && <div className="rounded bg-slate-100 px-2 py-1.5 dark:bg-slate-800">{check}</div>}
          {err && <div className="neg">{err}</div>}
        </div>
      )}
    </div>
  );
}
