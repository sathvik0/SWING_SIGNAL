import { useEffect, useState } from "react";
import { STATIC, ago, fmtIST, get, parseBuilt, type Intraday, type Summary } from "../api";

/** "Last refreshed …" line shown on every page: newest of the swing scan and the
 *  day-trading update, in IST, with how long ago. */
export default function LastRefreshed() {
  const [swing, setSwing] = useState<Date | null>(null);
  const [day, setDay] = useState<{ built: Date | null; live: string | null; asOf: string } | null>(null);
  const [, tick] = useState(0);
  useEffect(() => {
    get<Summary>("summary").then((s) => setSwing(parseBuilt(s.built))).catch(() => {});
    get<Intraday>("intraday").then((d) => setDay({ built: parseBuilt(d.built), live: d.morning ? `${d.morning.date.slice(8)}/${d.morning.date.slice(5, 7)} ${d.morning.as_of}` : null, asOf: d.market.date })).catch(() => {});
    const t = setInterval(() => tick((x) => x + 1), 30_000);
    return () => clearInterval(t);
  }, []);
  const latest = [swing, day?.built].filter(Boolean).sort((a, b) => b!.getTime() - a!.getTime())[0] ?? null;
  const stale = latest ? Date.now() - latest.getTime() > 26 * 3600_000 : false;
  return (
    <div className={`mb-3 rounded-lg px-3 py-2 text-xs ${stale ? "bg-rose-50 text-rose-900 dark:bg-rose-950/50 dark:text-rose-200" : "bg-amber-50 text-amber-900 dark:bg-amber-950/50 dark:text-amber-200"}`}>
      <div><b>Last refreshed: {fmtIST(latest)}</b> {latest && <span>({ago(latest)})</span>}</div>
      <div className="opacity-80">
        Swing scan {fmtIST(swing)}{day && <> · day trading {day.live ? <>live data to {day.live}</> : <>plan from the {day.asOf} close</>}</>}.
        {STATIC && <> Auto-refresh weekdays 09:35 and 16:35 IST, or tap Refresh.</>}
      </div>
    </div>
  );
}
