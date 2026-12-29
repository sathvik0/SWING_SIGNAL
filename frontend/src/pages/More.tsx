import { Link } from "react-router-dom";

const ITEMS = [
  ["/settings", "Settings", "Your capital and risk per trade. These set every quantity on the site."],
  ["/market", "Market and scores", "Nifty chart, sector strength and how the top swing picks are scored."],
  ["/signals?futures=oi", "Open interest and squeezes", "What futures traders did in each F&O stock, and quiet stocks that may be about to move."],
  ["/coverage", "Data coverage", "Which days of prices, futures open interest and delivery data are loaded, and any gaps."],
  ["/model", "Probability model", "The machine-learning test, and why its numbers stay hidden."],
  ["/lab", "Backtest lab", "Try a swing strategy with your own settings. Needs the full app."],
] as const;

export default function More() {
  return (
    <div className="space-y-2">
      <h1 className="mb-2 text-xl font-semibold">More</h1>
      {ITEMS.map(([to, name, what]) => (
        <Link key={to} to={to} className="card block !p-3 hover:border-indigo-400"><div className="font-semibold">{name}</div><div className="muted text-sm">{what}</div></Link>
      ))}
    </div>
  );
}
