import { Link } from "react-router-dom";
import type { Intraday, Pick, Summary } from "../api";
import { IdeaCard, SwingCard } from "../components/Ideas";
import { Loading, clock, day, inr, pct, tone, useData, useSettings } from "../lib";
import { useRefresh } from "../refresh";
import { dayStatus, marketHours, today, usable } from "../status";

/** One plain verdict on the market for buyers. */
function market(s: Summary): { label: string; cls: string; why: string } {
  const up = s.regime.above, wide = s.breadth_all >= 50;
  const why = `The Nifty is ${up ? "above" : "below"} its 200-day average and ${s.breadth_all}% of stocks are above theirs.`;
  if (up && wide) return { label: "Good for buying", cls: "tag-green", why };
  if (up) return { label: "Mixed: be selective", cls: "tag-amber", why };
  return { label: "Weak: go easy on buying", cls: "tag-rose", why };
}

export default function Today() {
  const { data: s, error } = useData<Summary>("summary");
  const { data: p } = useData<{ date: string; picks: Pick[] }>("picks");
  const { data: d } = useData<Intraday>("intraday");
  const { now } = useRefresh();
  const { settings } = useSettings();
  if (!s) return <Loading error={error} />;
  const m = market(s);
  const live = d?.live && d.live.date === today(now) ? d.live : null;
  const fresh = usable(live, now);
  const best = live ? live.best.map((k) => live.ideas.find((x) => `${x.symbol}|${x.setup}` === k)!).filter(Boolean) : [];
  return (
    <div className="space-y-6">
      <section>
        <h1 className="mb-2 text-xl font-semibold">Today</h1>
        <div className="card !p-3">
          <div className="flex flex-wrap items-center gap-2"><b>Market</b><span className={m.cls}>{m.label}</span></div>
          <p className="mt-1 text-sm">{m.why}{live && <> At {clock(live.as_of)} the Nifty was <span className={tone(live.nifty.move_pct)}>{pct(live.nifty.move_pct, 2, true)}</span> for the day.</>}</p>
        </div>
      </section>

      <section>
        <div className="mb-2 flex items-baseline justify-between"><h2 className="font-semibold">Swing ideas <span className="muted text-xs font-normal">hold for days to weeks</span></h2>
          <Link to="/signals" className="text-xs underline">All signals</Link></div>
        {!p ? <Loading /> : p.picks.length === 0 ? <div className="card text-sm">No swing ideas from the {day(p.date)} close.</div> : (
          <><p className="muted mb-2 text-xs">From the {day(p.date)} close, for the session after it.</p>
            <div className="grid items-start gap-2 lg:grid-cols-2">{p.picks.slice(0, 5).map((x) => <SwingCard key={x.symbol} p={x} />)}</div></>
        )}
      </section>

      <section>
        <div className="mb-2 flex items-baseline justify-between"><h2 className="font-semibold">Day-trading ideas <span className="muted text-xs font-normal">in and out today</span></h2>
          <Link to="/day" className="text-xs underline">All setups</Link></div>
        {!d ? <Loading /> : best.length > 0 && marketHours(now) ? (
          <div className="space-y-2">
            {!fresh && <div className="card !p-3 text-sm neg">These prices are old ({dayStatus(live, now).label}). Tap Refresh next to Day trading before using them.</div>}
            <div className="grid items-start gap-2 lg:grid-cols-2">{best.map((x) => <IdeaCard key={x.symbol} x={x} data={d} stale={!fresh} />)}</div>
            <p className="muted text-xs">Practise these on paper: this is the best result of {Object.keys(d.setups).length} setups tested on {d.backtest?.days ?? 60} days, which is not proof.</p>
          </div>
        ) : (
          <div className="card !p-3 text-sm">{
            !marketHours(now) ? "The market is closed. Ideas appear from 9:45 AM on trading days, after a refresh."
              : !live ? "Not updated today yet. From 9:45 AM, tap Refresh next to Day trading."
              : live.plan_stale ? "Yesterday's daily prices are missing, so nothing is suggested. Refresh Swing first."
              : live.phase === "manage" || live.phase === "closed" ? "No new entries after 1:30 PM: late trades lost money in testing."
              : fresh ? "Nothing passes every check right now. Sitting out is a fine choice."
              : `Nothing passed at ${clock(live.as_of)}. Tap Refresh next to Day trading to look again.`}</div>
        )}
      </section>

      <details className="card !p-3 text-sm">
        <summary className="cursor-pointer font-semibold">What do these words mean?</summary>
        <ul className="mt-2 list-disc space-y-1 pl-5">
          <li><b>Entry</b>: the price to get in at. "Only if it rises above" means do nothing until it gets there.</li>
          <li><b>SL</b> (stop-loss): get out here if it goes wrong. Place it as soon as you enter.</li>
          <li><b>Target</b>: take profit here. For swing ideas, sell half at Target 1.</li>
          <li><b>Sell short</b>: sell first and buy back lower the same day.</li>
          <li><b>Quantity</b>: sized so hitting the SL costs at most {settings.risk_pct}% of {inr(settings.capital, 0)}. <Link className="underline" to="/settings">Change your capital</Link>.</li>
          <li><b>₹ per ₹1,000 risked</b>: the average result per trade in the backtest, after costs.</li>
        </ul>
      </details>
    </div>
  );
}
