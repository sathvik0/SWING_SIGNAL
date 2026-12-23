import { useState, type ReactNode } from "react";
import { STATIC, ago, fmtIST } from "../api";
import { clock, day } from "../lib";
import { alertsOn, turnOff, turnOn } from "../notify";
import { builtAt, useRefresh, workflowUrl, type Scope } from "../refresh";
import { dayStatus, swingStatus, type Status } from "../status";

const DOT = { good: "bg-emerald-500", warn: "bg-amber-500", bad: "bg-rose-500", idle: "bg-slate-400" };

/** Top of every page: is each data set fresh, when was it refreshed, and a button to refresh it. */
export default function StatusBar() {
  const r = useRefresh();
  const [open, setOpen] = useState(false);
  const swingAt = builtAt(r.summary), dayAt = builtAt(r.intraday), live = r.intraday?.live;
  const busy = !!r.run && !r.run.failed;
  const canStart = !STATIC || (!!r.repo && r.hasToken);
  const go = (scope: Scope) => (canStart ? r.start(scope) : setOpen(true));
  return (
    <div className="card mb-4 !p-0 text-sm">
      <Line name="Swing" status={swingStatus(swingAt, r.now)} at={swingAt} now={r.now}
        detail={r.summary && `prices to ${day(r.summary.as_of)}`} active={busy && r.run!.scope === "all"} disabled={busy} onRefresh={() => go("all")} />
      <Line name="Day trading" status={dayStatus(live, r.now)} at={dayAt} now={r.now} border
        detail={live ? `prices to ${clock(live.as_of)}, ${day(live.date)}` : r.intraday && `plan from ${day(r.intraday.based_on)}`}
        active={busy} disabled={busy} onRefresh={() => go("day")} />
      <div className="border-t border-slate-100 px-3 py-1.5 text-xs dark:border-slate-800">
        {busy ? <Progress /> : r.run?.failed ? (
          <div className="flex items-center justify-between gap-2"><span className="neg">{r.run.failed} {r.run.url && <a className="underline" href={r.run.url} target="_blank" rel="noreferrer">See why</a>}</span>
            <button className="underline" onClick={r.dismiss}>OK</button></div>
        ) : (
          <button className="muted w-full text-left" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "Hide options ▴" : canStart ? "Refresh options and alerts ▾" : "Set up one-tap refresh and alerts ▾"}</button>
        )}
        {r.error && <div className="neg mt-1">{r.error}</div>}
        {open && !busy && <Options canStart={canStart} />}
      </div>
    </div>
  );
}

function Line({ name, status, at, now, detail, active, disabled, onRefresh, border }: {
  name: string; status: Status; at: Date | null; now: number; detail: ReactNode; active: boolean; disabled: boolean; onRefresh: () => void; border?: boolean;
}) {
  return (
    <div className={`flex items-center gap-2 px-3 py-2 ${border ? "border-t border-slate-100 dark:border-slate-800" : ""}`}>
      <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${DOT[status.tone]} ${active ? "animate-pulse" : ""}`} />
      <div className="min-w-0 flex-1">
        <div><b>{name}</b>: {active ? "Refreshing…" : status.label}</div>
        <div className="muted text-xs">Refreshed {fmtIST(at)}{at && ` (${ago(at, now)})`}{detail && <> · {detail}</>}</div>
      </div>
      <button className="btn shrink-0 !px-2.5 !py-1 text-xs" disabled={disabled} onClick={onRefresh} aria-label={`Refresh ${name}`}>Refresh</button>
    </div>
  );
}

function Progress() {
  const { run, now } = useRefresh();
  if (!run) return null;
  const s = Math.max(0, Math.floor((now - run.started) / 1000));
  return (
    <div>
      <b className="tabular-nums">{Math.floor(s / 60)}:{String(s % 60).padStart(2, "0")}</b> · {run.step}
      {!run.mine && <span className="muted"> · started automatically or on another device</span>}
      <span className="muted"> · usually {!STATIC ? "under a minute" : run.scope === "day" ? "about 3–4 minutes" : run.mine ? "5–10 minutes, 20 when backtests are due" : "5–20 minutes"}. New data appears by itself.</span>
      {run.url && <> <a className="underline" href={run.url} target="_blank" rel="noreferrer">See on GitHub</a></>}
    </div>
  );
}

function Options({ canStart }: { canStart: boolean }) {
  const r = useRefresh();
  const [draft, setDraft] = useState("");
  const [force, setForce] = useState(false);
  const [alerts, setAlerts] = useState(alertsOn());
  const [problem, setProblem] = useState<string | null>(null);
  const toggleAlerts = async () => {
    if (alerts) { turnOff(); setAlerts(false); return; }
    const p = await turnOn().catch((e) => String((e as Error).message));
    setProblem(p); setAlerts(alertsOn());
  };
  return (
    <div className="space-y-3 py-2">
      {!canStart && r.repo && (
        <div className="space-y-1.5">
          <div className="font-semibold">One-tap refresh: set up once on this device</div>
          <ol className="list-decimal space-y-1 pl-4">
            <li><a className="text-indigo-600 underline dark:text-indigo-400" href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noreferrer">Create a GitHub token</a>. Under Repository access choose <b>Only select repositories</b> → <b>{r.repo.repo}</b>. Under Permissions set <b>Actions</b> to <b>Read and write</b>, nothing else.</li>
            <li>Paste it here. It is kept in this browser only.</li>
          </ol>
          <div className="flex gap-1">
            <input className="input min-w-0 flex-1 !py-1 !text-xs" type="password" placeholder="github_pat_…" value={draft} onChange={(e) => setDraft(e.target.value)} />
            <button className="btn !py-1 text-xs" disabled={!draft.trim()} onClick={() => { r.saveToken(draft.trim()); setDraft(""); }}>Save</button>
          </div>
          <div className="muted">Without a token: <a className="underline" href={workflowUrl(r.repo)} target="_blank" rel="noreferrer">open the job on GitHub</a>, tap Run workflow, and the new data appears here when it's done.</div>
        </div>
      )}
      {!canStart && !r.repo && <div>Refresh works on the published site.</div>}
      {canStart && STATIC && (
        <label className="flex items-start gap-2"><input type="checkbox" className="mt-0.5" checked={r.auto} onChange={(e) => r.setAuto(e.target.checked)} />
          <span><b>Keep day trading fresh</b>: refresh about every 10 minutes in market hours while this page is open.</span></label>
      )}
      <div>
        <label className="flex items-start gap-2"><input type="checkbox" className="mt-0.5" checked={alerts} onChange={toggleAlerts} />
          <span><b>Alerts on this device</b> for new ideas, entry, target and SL. They only work while the site is open and being refreshed. For alerts any time, use Telegram (see the README).</span></label>
        {problem && <div className="neg mt-1">{problem}</div>}
      </div>
      {canStart && (
        <div className="space-y-1.5">
          <label className="flex items-center gap-2"><input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} /> Re-run every backtest too (about 10 minutes more)</label>
          <button className="btn-ghost !py-1 text-xs" onClick={() => r.start("all", force)}>Refresh everything</button>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <button className="underline" onClick={r.check}>Check for new data</button>
        {STATIC && r.hasToken && <button className="underline" onClick={() => r.saveToken("")}>Remove the token from this browser</button>}
        {r.message && <span className="muted">{r.message}</span>}
      </div>
      {STATIC && <div className="muted">GitHub also refreshes on weekdays by itself, but often hours late. Tap Refresh when you need current data.</div>}
    </div>
  );
}
