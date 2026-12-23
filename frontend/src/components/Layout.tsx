import { NavLink, Outlet } from "react-router-dom";
import LastRefreshed from "./LastRefreshed";
import RefreshButton from "./RefreshButton";

const NAV = [
  ["/", "Dashboard"], ["/signals", "Signals"], ["/day", "Day trading"], ["/strategies", "Strategies"],
  ["/model", "Model"], ["/lab", "Backtest lab"], ["/settings", "Settings"],
] as const;

export default function Layout() {
  return (
    <div className="mx-auto min-h-screen max-w-7xl px-3 pb-24 sm:px-5">
      <header className="sticky top-0 z-20 -mx-3 mb-4 border-b border-slate-200 bg-slate-50/90 px-3 py-2 backdrop-blur sm:-mx-5 sm:px-5 dark:border-slate-800 dark:bg-slate-950/90">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
          <NavLink to="/" className="font-semibold whitespace-nowrap">📈 Swing Scanner <span className="muted text-xs font-normal">NSE</span></NavLink>
          <nav className="order-last -mx-1 flex w-full gap-1 overflow-x-auto px-1 text-sm [scrollbar-width:none] sm:order-none sm:mx-0 sm:w-auto sm:flex-1 sm:px-0">
            {NAV.map(([to, label]) => (
              <NavLink key={to} to={to} end={to === "/"}
                className={({ isActive }) => `rounded-md px-2.5 py-1 whitespace-nowrap ${isActive ? "bg-indigo-600 text-white" : "hover:bg-slate-200 dark:hover:bg-slate-800"}`}>
                {label}
              </NavLink>
            ))}
          </nav>
          <RefreshButton />
        </div>
      </header>
      <LastRefreshed />
      <Outlet />
      <footer className="fixed inset-x-0 bottom-0 z-20 border-t border-slate-200 bg-white/95 px-3 py-2 text-center text-xs text-slate-600 backdrop-blur dark:border-slate-800 dark:bg-slate-900/95 dark:text-slate-300">
        <b>Educational only, not investment advice.</b> Past performance does not guarantee future results.
      </footer>
    </div>
  );
}
