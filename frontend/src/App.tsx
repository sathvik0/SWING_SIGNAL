import { HashRouter, Route, Routes } from "react-router-dom";
import DayTrading from "./pages/DayTrading";
import Layout from "./components/Layout";
import { SettingsProvider } from "./lib";
import BacktestLab from "./pages/BacktestLab";
import Dashboard from "./pages/Dashboard";
import Model from "./pages/Model";
import Settings from "./pages/Settings";
import Signals from "./pages/Signals";
import StockDetail from "./pages/StockDetail";
import Strategies from "./pages/Strategies";
import StrategyDetail from "./pages/StrategyDetail";

export default function App() {
  return (
    <SettingsProvider>
      <HashRouter>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<Dashboard />} />
            <Route path="signals" element={<Signals />} />
            <Route path="day" element={<DayTrading />} />
            <Route path="strategies" element={<Strategies />} />
            <Route path="strategies/:key" element={<StrategyDetail />} />
            <Route path="stock/:symbol" element={<StockDetail />} />
            <Route path="model" element={<Model />} />
            <Route path="lab" element={<BacktestLab />} />
            <Route path="settings" element={<Settings />} />
          </Route>
        </Routes>
      </HashRouter>
    </SettingsProvider>
  );
}
