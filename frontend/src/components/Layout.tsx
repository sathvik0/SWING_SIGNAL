import { NavLink, Outlet } from "react-router-dom";
import { STATIC } from "../api";

const NAV = [
  ["/", "Dashboard"], ["/signals", "Signals"], ["/strategies", "Strategies"],
  ["/model", "Model"], ["/lab", "Backtest lab"], ["/settings", "Settings"],
] as const;

export default function Layout() {
  return (
    <div className="mx-auto min-h-screen max-w-7xl px-3 pb-24 sm:px-5">
      <header className="sticky top-0 z-20 -mx-3 mb-4 border-b border-slate-200 bg-slate-50/90 px-3 py-2 backdrop-blur sm:-mx-5 sm:px-5 dark:border-slate-800 dark:bg-slate-950/90">
        <div className="flex items-center gap-3">
          <NavLink to="/" className="font-semibold whitespace-nowrap">📈 Swing Scanner <span className="muted text-xs font-normal">NSE</span></NavLink>
          <nav className="flex gap-1 overflow-x-auto text-sm [scrollbar-width:none]">
            {NAV.map(([to, label]) => (
              <NavLink key={to} to={to} end={to === "/"}
                className={({ isActive }) => `rounded-md px-2.5 py-1 whitespace-nowrap ${isActive ? "bg-indigo-600 text-white" : "hover:bg-slate-200 dark:hover:bg-slate-800"}`}>
                {label}
              </NavLink>
            ))}
          </nav>
        </div>
      </header>
      {STATIC && (
        <div className="mb-3 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-900 dark:bg-amber-950/50 dark:text-amber-200">
          Daily snapshot, rebuilt after the NSE close. Scans, the backtest lab and saved settings need the full app (docker compose); here your capital and risk are kept in this browser.
        </div>
      )}
      <Outlet />
      <footer className="fixed inset-x-0 bottom-0 z-20 border-t border-slate-200 bg-white/95 px-3 py-2 text-center text-xs text-slate-600 backdrop-blur dark:border-slate-800 dark:bg-slate-900/95 dark:text-slate-300">
        <b>Educational only, not investment advice.</b> Past performance does not guarantee future results.
      </footer>
    </div>
  );
}
