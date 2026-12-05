import { barSeries, type BarDatum } from "@/lib/charts";

export function BarChart({
  data,
  label,
  formatValue,
  secondaryLabel,
  secondaryFormatValue,
  height = 132,
}: {
  data: BarDatum[];
  label: string;
  formatValue: (value: number) => string;
  secondaryLabel?: string;
  secondaryFormatValue?: (value: number) => string;
  height?: number;
}) {
  const points = barSeries(data);
  const hasSecondary = data.some((datum) => datum.secondaryValue !== undefined);

  if (data.length === 0) {
    return <p className="chart__empty">No data for this window yet.</p>;
  }

  return (
    <figure className="chart" aria-label={label}>
      <div className="chart__plot" style={{ height }}>
        {points.map((point) => (
          <div
            className="chart__col"
            key={point.label}
            title={`${point.label}: ${formatValue(point.value)}${
              point.secondaryValue !== undefined
                ? ` · ${secondaryLabel ?? "secondary"} ${(secondaryFormatValue ?? formatValue)(point.secondaryValue)}`
                : ""
            }`}
          >
            <div className="chart__bars">
              <div
                className="chart__bar"
                style={{ height: `${point.primaryPercent}%` }}
                aria-hidden="true"
              />
              {hasSecondary ? (
                <div
                  className="chart__bar chart__bar--secondary"
                  style={{ height: `${point.secondaryPercent}%` }}
                  aria-hidden="true"
                />
              ) : null}
            </div>
            <span className="chart__label">{point.label}</span>
          </div>
        ))}
      </div>
      <figcaption className="chart__legend">
        <span>
          <i className="swatch swatch--primary" aria-hidden="true" />
          {label}
        </span>
        {hasSecondary ? (
          <span>
            <i className="swatch swatch--secondary" aria-hidden="true" />
            {secondaryLabel ?? "Secondary"}
          </span>
        ) : null}
      </figcaption>
    </figure>
  );
}
