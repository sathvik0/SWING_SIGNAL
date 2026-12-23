// Alerts on this device for day-trading ideas that pass every check. They only work while the
// site is open in a tab; Telegram alerts (README) cover the rest.
import type { Idea, IntraLive } from "./api";

const ON_KEY = "device-alerts";
const SEEN_KEY = "device-alerts-seen";
export const alertsSupported = () => "Notification" in window && "serviceWorker" in navigator;
export const alertsOn = () => alertsSupported() && Notification.permission === "granted" && localStorage.getItem(ON_KEY) === "1";

const register = () => navigator.serviceWorker.register(import.meta.env.BASE_URL + "sw.js");

async function show(title: string, body: string, tag: string) {
  await register();
  const reg = await navigator.serviceWorker.ready;
  await reg.showNotification(title, { body, tag });
}

/** Returns a problem to show, or null when alerts are on. */
export async function turnOn(): Promise<string | null> {
  if (!alertsSupported()) return "This browser can't show alerts. On iPhone, add the site to the Home Screen first.";
  if ((await Notification.requestPermission()) !== "granted") return "Alerts are blocked for this site. Allow notifications in the browser's site settings.";
  localStorage.setItem(ON_KEY, "1");
  await show("Alerts are on", "You'll hear about new ideas, entries, targets and stop-losses while the site is open.", "setup");
  return null;
}
export const turnOff = () => localStorage.setItem(ON_KEY, "0");

type Stage = "waiting" | "entered" | "target" | "stopped" | "closed";
const stageOf = (x: Idea): Stage =>
  x.state === "target" || x.state === "stopped" || x.state === "closed" ? x.state : x.fill !== null && (x.state === "active" || x.state === "enter") ? "entered" : "waiting";

/** Same rules as backend/alerts.py: announce an idea once, then each change. */
export function notifyChanges(live: IntraLive | null, firstLoad: boolean) {
  if (!live) return;
  let old: { date?: string; seen?: Record<string, Stage> } = {};
  try { old = JSON.parse(localStorage.getItem(SEEN_KEY) || "{}"); } catch { /* start again */ }
  const seen = old.date === live.date ? { ...old.seen } : {};
  for (const x of live.ideas) {
    const key = `${x.symbol}|${x.setup}`, stage = stageOf(x), before = seen[key];
    if (before === undefined ? !live.best.includes(key) : stage === before || x.state === "late" || x.state === "expired") continue;
    seen[key] = stage;
    if (firstLoad || !alertsOn()) continue; // already on screen
    const verb = x.side === "long" ? "Buy" : "Sell short";
    const levels = `Entry ${x.entry} · SL ${x.stop} · Target ${x.target}`;
    const title = stage === "target" ? `Target hit: ${x.symbol}` : stage === "stopped" ? `SL hit: ${x.symbol}` : stage === "closed" ? `Time exit: ${x.symbol}`
      : stage === "entered" ? `Entry reached: ${verb} ${x.symbol}` : x.state === "enter" ? `${verb} ${x.symbol} now` : `New idea: ${verb} ${x.symbol}`;
    show(title, stage === "waiting" || stage === "entered" ? levels : `Exit ${x.exit}`, key).catch(() => {});
  }
  localStorage.setItem(SEEN_KEY, JSON.stringify({ date: live.date, seen }));
}
