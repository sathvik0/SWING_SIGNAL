// How fresh the two data sets are, judged against NSE hours in IST.
import type { IntraLive } from "./api";

const IST = 5.5 * 3600_000;
export type Tone = "good" | "warn" | "bad" | "idle";
export type Status = { tone: Tone; label: string };

/** IST wall clock held in a Date's UTC fields. */
const ist = (now: number) => new Date(now + IST);
const minutes = (now: number) => ist(now).getUTCHours() * 60 + ist(now).getUTCMinutes();
const isWeekday = (now: number) => { const d = ist(now).getUTCDay(); return d >= 1 && d <= 5; };
export const today = (now = Date.now()) => ist(now).toISOString().slice(0, 10);
/** 09:15-15:30 on a weekday. Holidays are not known here. */
export const marketHours = (now = Date.now()) => isWeekday(now) && minutes(now) >= 555 && minutes(now) < 930;

/** The latest weekday 4 PM IST that has passed: daily prices are final from then. */
function lastClose(now: number): number {
  for (let d = 0; ; d++) {
    const w = ist(now - d * 86400_000);
    const t = Date.UTC(w.getUTCFullYear(), w.getUTCMonth(), w.getUTCDate(), 16) - IST;
    if (t <= now && isWeekday(t)) return t;
  }
}

/** Where the session after a signal's close is: still to come, running, or over. */
export function sessionPhase(signalDate: string, now = Date.now()): "ahead" | "running" | "over" {
  const next = new Date(signalDate + "T00:00:00Z");
  do next.setUTCDate(next.getUTCDate() + 1); while (next.getUTCDay() % 6 === 0);
  const d = next.toISOString().slice(0, 10), t = today(now);
  if (t < d || (t === d && minutes(now) < 555)) return "ahead";
  return t === d && minutes(now) < 930 ? "running" : "over";
}

export function swingStatus(built: Date | null, now = Date.now()): Status {
  if (!built) return { tone: "idle", label: "Loading" };
  return built.getTime() >= lastClose(now) ? { tone: "good", label: "Up to date" } : { tone: "bad", label: "Out of date" };
}

/** Minutes since the last intraday price; null if there is no data for today. */
export function dataAge(live: IntraLive | null | undefined, now = Date.now()): number | null {
  if (!live || live.date !== today(now)) return null;
  return Math.max(0, Math.round((now - Date.parse(live.data_to + ":00+05:30")) / 60000));
}

export function dayStatus(live: IntraLive | null | undefined, now = Date.now()): Status {
  const age = dataAge(live, now);
  if (!marketHours(now)) return { tone: "idle", label: "Market closed" };
  if (minutes(now) < 585 && age === null) return { tone: "idle", label: "Starts at 9:45 AM" };
  if (age === null) return { tone: "bad", label: "Not updated today" };
  if (age <= 15) return { tone: "good", label: "Live" };
  return { tone: age <= 45 ? "warn" : "bad", label: age < 60 ? `${age} min old` : `${Math.floor(age / 60)} h ${age % 60} min old` };
}

/** Can today's intraday levels still be acted on? */
export const usable = (live: IntraLive | null | undefined, now = Date.now()) => {
  const a = dataAge(live, now);
  return marketHours(now) && a !== null && a <= 20;
};
