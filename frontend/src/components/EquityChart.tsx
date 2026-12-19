import { Area, AreaChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

export default function EquityChart({ data, height = 160, compact = false }: { data: [string, number][]; height?: number; compact?: boolean }) {
  if (!data?.length) return <div className="muted text-xs">No equity curve.</div>;
  const rows = data.map(([d, v]) => ({ d, v }));
  const up = rows[rows.length - 1].v >= rows[0].v;
  const color = up ? "#10b981" : "#f43f5e";
  return (
    <ResponsiveContainer width="100%" height={height}>
      <AreaChart data={rows} margin={{ top: 4, right: 4, bottom: 0, left: compact ? 0 : 8 }}>
        <defs><linearGradient id={`g${up}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={color} stopOpacity={0.35} /><stop offset="100%" stopColor={color} stopOpacity={0} /></linearGradient></defs>
        {!compact && <XAxis dataKey="d" tick={{ fontSize: 10 }} minTickGap={40} />}
        {!compact && <YAxis tick={{ fontSize: 10 }} width={56} tickFormatter={(v) => (v / 1e5).toFixed(0) + "L"} domain={["auto", "auto"]} />}
        <Tooltip formatter={(v: number) => ["₹" + Math.round(v).toLocaleString("en-IN"), "Equity"]} labelStyle={{ color: "#0f172a" }} />
        <Area type="monotone" dataKey="v" stroke={color} fill={`url(#g${up})`} strokeWidth={1.5} dot={false} isAnimationActive={false} />
      </AreaChart>
    </ResponsiveContainer>
  );
}
