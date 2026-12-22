import { useEffect, useRef, useState } from "react";
import { STATIC, clearCache, get, send, type Intraday, type Job, type Summary } from "../api";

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

export default function RefreshButton() {
  const [open, setOpen] = useState(false);
  const [built, setBuilt] = useState<string | null>(null);
  const [builtDay, setBuiltDay] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    get<Summary>("summary", true).then((s) => setBuilt(s.built)).catch(() => {});
    get<Intraday>("intraday", true).then((d) => setBuiltDay(d.built + (d.morning ? ` (morning update ${d.morning.as_of})` : " (plan)"))).catch(() => {});
  }, [open]);
  useEffect(() => {
    const close = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  useEffect(() => {
    if (!job || job.status !== "running") return;
    const t = setInterval(async () => {
      const j = await get<Job>(`jobs/${job.id}`, true).catch(() => null);
      if (j && j.status !== "running") {
        setJob(j);
        if (j.status === "done") { clearCache(); window.location.reload(); }
        else setErr(j.error ?? "failed");
      }
    }, 3000);
    return () => clearInterval(t);
  }, [job]);

  const reload = () => { clearCache(); window.location.reload(); };
  const repo = STATIC ? repoFromLocation() : null;
  const runUrl = repo ? `https://github.com/${repo.owner}/${repo.repo}/actions/workflows/refresh-site.yml` : null;
  const start = async (path: string) => {
    setErr(null);
    try { setJob(await send<Job>("POST", path)); } catch (e) { setErr(String((e as Error).message)); }
  };
  const busy = job?.status === "running";

  return (
    <div className="relative ml-auto shrink-0 sm:order-last" ref={box}>
      <button className="btn !px-2.5 !py-1 text-xs" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className={busy ? "inline-block animate-spin" : ""}>⟳</span> Refresh
      </button>
      {open && (
        <div className="card absolute right-0 z-30 mt-2 w-72 space-y-2 !p-3 text-xs shadow-lg">
          <div className="muted">Swing scan built {built ?? "…"}<br />Day trading built {builtDay ?? "…"}</div>
          {STATIC ? (
            <>
              <p>The site rebuilds automatically on weekdays at <b>09:35</b> (day-trading update) and <b>16:35 IST</b> (after the close). To rebuild now:</p>
              <ol className="list-decimal space-y-1 pl-4">
                <li>{runUrl ? <a className="font-medium text-indigo-600 underline dark:text-indigo-400" href={runUrl} target="_blank" rel="noreferrer">Open the refresh job on GitHub</a> : "Open the repo's Actions tab → Refresh site"} and tap <b>Run workflow</b> → <b>Run workflow</b> (needs your GitHub login).</li>
                <li>Wait for the green ✓ (about 5–10 minutes), then tap Reload.</li>
              </ol>
              <button className="btn-ghost w-full justify-center" onClick={reload}>Reload latest data</button>
            </>
          ) : (
            <>
              <button className="btn w-full justify-center" disabled={busy} onClick={() => start("intraday/refresh")}>Day-trading update (fast)</button>
              <button className="btn-ghost w-full justify-center" disabled={busy} onClick={() => start("scan")}>Full refresh: prices, scan, day trading</button>
              {busy && <div className="muted">Running {job?.kind}… the page reloads when it's done.</div>}
              <button className="btn-ghost w-full justify-center" onClick={reload}>Reload</button>
            </>
          )}
          {err && <div className="neg">{err}</div>}
        </div>
      )}
    </div>
  );
}
