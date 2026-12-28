import { HashRouter, Route, Routes } from "react-router-dom";
import DayTrading from "./pages/DayTrading";
import Coverage from "./pages/Coverage";
import Layout from "./components/Layout";
import { SettingsProvider } from "./lib";
import BacktestLab from "./pages/BacktestLab";
import Market from "./pages/Market";
import Model from "./pages/Model";
import More from "./pages/More";
import Settings from "./pages/Settings";
import Signals from "./pages/Signals";
import StockDetail from "./pages/StockDetail";
import Strategies from "./pages/Strategies";
import StrategyDetail from "./pages/StrategyDetail";
import Today from "./pages/Today";
import { RefreshProvider } from "./refresh";

export default function App() {
  return (
    <SettingsProvider>
      <RefreshProvider><HashRouter>
        <Routes>
          <Route element={<Layout />}>
            <Route index element={<Today />} />
            <Route path="market" element={<Market />} />
            <Route path="more" element={<More />} />
            <Route path="signals" element={<Signals />} />
            <Route path="day" element={<DayTrading />} />
            <Route path="strategies" element={<Strategies />} />
            <Route path="strategies/:key" element={<StrategyDetail />} />
            <Route path="stock/:symbol" element={<StockDetail />} />
            <Route path="model" element={<Model />} />
            <Route path="coverage" element={<Coverage />} />
            <Route path="lab" element={<BacktestLab />} />
            <Route path="settings" element={<Settings />} />
          </Route>
        </Routes>
      </HashRouter></RefreshProvider>
    </SettingsProvider>
  );
}
