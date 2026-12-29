import { useEffect, useRef } from "react";
import { createChart, ColorType, LineStyle, type IChartApi, type Time } from "lightweight-charts";
import type { Chart } from "../api";

export type Level = { price: number; label: string; color: string };

function ema(v: number[], n: number) {
  const out: (number | null)[] = new Array(v.length).fill(null);
  if (v.length < n) return out;
  let e = v.slice(0, n).reduce((a, b) => a + b, 0) / n; // seeded with the SMA (TradingView)
  out[n - 1] = e;
  const k = 2 / (n + 1);
  for (let i = n; i < v.length; i++) { e = v[i] * k + e * (1 - k); out[i] = e; }
  return out;
}
function sma(v: number[], n: number) {
  const out: (number | null)[] = new Array(v.length).fill(null);
  let s = 0;
  for (let i = 0; i < v.length; i++) { s += v[i]; if (i >= n) s -= v[i - n]; if (i >= n - 1) out[i] = s / n; }
  return out;
}

export default function CandleChart({ chart, levels = [], height = 360 }: { chart: Chart; levels?: Level[]; height?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!ref.current || !chart?.bars?.length) return;
    const dark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    const c: IChartApi = createChart(ref.current, {
      height, autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: dark ? "#cbd5e1" : "#334155" },
      grid: { vertLines: { color: dark ? "#1e293b" : "#f1f5f9" }, horzLines: { color: dark ? "#1e293b" : "#f1f5f9" } },
      rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false },
    });
    const closes = chart.bars.map((b) => b[4]);
    const start = Math.max(0, chart.bars.length - chart.visible);
    const t = (i: number) => chart.bars[i][0] as Time;
    const candles = c.addCandlestickSeries({ upColor: "#10b981", downColor: "#f43f5e", borderVisible: false, wickUpColor: "#10b981", wickDownColor: "#f43f5e" });
    candles.setData(chart.bars.slice(start).map((b) => ({ time: b[0] as Time, open: b[1], high: b[2], low: b[3], close: b[4] })));
    const vol = c.addHistogramSeries({ priceScaleId: "vol", priceFormat: { type: "volume" }, color: dark ? "#334155" : "#cbd5e1" });
    c.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    vol.setData(chart.bars.slice(start).map((b) => ({ time: b[0] as Time, value: b[5] })));
    for (const [vals, color] of [[ema(closes, 20), "#f59e0b"], [sma(closes, 50), "#6366f1"], [sma(closes, 200), "#0ea5e9"]] as const) {
      const s = c.addLineSeries({ color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      s.setData(vals.map((v, i) => ({ v, i })).filter((p) => p.i >= start && p.v != null).map((p) => ({ time: t(p.i), value: p.v as number })));
    }
    // Supertrend: one line that changes colour, green under the price and red above it
    if (chart.st) {
      const s = c.addLineSeries({ lineWidth: 2, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      s.setData(chart.st.flatMap(([v, dir], i) => (v == null ? [] : [{ time: t(start + i), value: v, color: dir === 1 ? "#16a34a" : "#dc2626" }])));
    }
    for (const l of levels) {
      candles.createPriceLine({ price: l.price, color: l.color, lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title: l.label });
    }
    const n = chart.bars.length - start;
    if ((ref.current?.clientWidth ?? 1000) < 640 && n > 130) c.timeScale().setVisibleLogicalRange({ from: n - 130, to: n + 2 });
    else c.timeScale().fitContent();
    return () => c.remove();
  }, [chart, levels, height]);
  return (
    <div>
      <div ref={ref} style={{ height }} />
      <div className="muted mt-1 flex flex-wrap gap-x-3 text-xs"><span className="text-amber-500">━ 20 EMA</span><span className="text-indigo-500">━ 50 SMA</span><span className="text-sky-500">━ 200 SMA</span>{chart.st && <span><span className="text-green-600">━</span><span className="text-red-600">━</span> Supertrend</span>}</div>
    </div>
  );
}
