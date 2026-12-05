import { limitPercent } from "@/lib/charts";

export function ProgressBar({
  label,
  used,
  limit,
  formatValue,
}: {
  label: string;
  used: number;
  limit: number | null;
  formatValue: (value: number) => string;
}) {
  const percent = limitPercent(used, limit);
  const tone = percent === null ? "muted" : percent >= 90 ? "danger" : percent >= 70 ? "warn" : "good";

  return (
    <div className="progress">
      <div className="progress__head">
        <span>{label}</span>
        <span>
          {formatValue(used)}
          {limit === null ? " / unlimited" : ` / ${formatValue(limit)}`}
        </span>
      </div>
      <div className="progress__track">
        <div
          className={`progress__fill progress__fill--${tone}`}
          style={{ width: `${percent ?? 0}%` }}
        />
      </div>
      <div className="progress__foot">
        {percent === null
          ? "No limit set; spend is still metered."
          : `${percent.toFixed(0)}% of the current ceiling.`}
      </div>
    </div>
  );
}
