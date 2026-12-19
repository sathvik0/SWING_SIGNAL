import type { ReactNode } from "react";
export default function Stat({ label, value, sub, cls = "" }: { label: string; value: ReactNode; sub?: ReactNode; cls?: string }) {
  return (
    <div className="card !p-3">
      <div className="muted text-xs">{label}</div>
      <div className={`text-lg font-semibold tabular-nums ${cls}`}>{value}</div>
      {sub != null && <div className="muted text-xs">{sub}</div>}
    </div>
  );
}
