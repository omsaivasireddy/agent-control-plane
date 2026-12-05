import type { DonutSlice } from "@/lib/charts";

const RADIUS = 44;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;

export function Donut({
  segments,
  centerLabel,
  centerValue,
  formatValue,
}: {
  segments: DonutSlice[];
  centerLabel: string;
  centerValue: string;
  formatValue: (value: number) => string;
}) {
  const hasData = segments.some((segment) => segment.value > 0);
  let offset = 0;

  return (
    <div className="donut">
      <div className="donut__graphic">
        <svg viewBox="0 0 120 120" role="img" aria-label={centerLabel}>
          <circle
            className="donut__track"
            cx="60"
            cy="60"
            r={RADIUS}
            fill="none"
            strokeWidth="13"
          />
          {hasData
            ? segments.map((segment) => {
                const length = (segment.percent / 100) * CIRCUMFERENCE;
                const dash = `${length} ${CIRCUMFERENCE - length}`;
                const element = (
                  <circle
                    key={segment.label}
                    cx="60"
                    cy="60"
                    r={RADIUS}
                    fill="none"
                    stroke={segment.color}
                    strokeWidth="13"
                    strokeDasharray={dash}
                    strokeDashoffset={-offset}
                    strokeLinecap="butt"
                    transform="rotate(-90 60 60)"
                  />
                );
                offset += length;
                return element;
              })
            : null}
          <text x="60" y="57" textAnchor="middle" className="donut__value">
            {centerValue}
          </text>
          <text x="60" y="73" textAnchor="middle" className="donut__label">
            {centerLabel}
          </text>
        </svg>
      </div>
      <ul className="donut__legend">
        {segments.map((segment) => (
          <li key={segment.label}>
            <i
              className="swatch"
              style={{ background: segment.color }}
              aria-hidden="true"
            />
            <span>{segment.label}</span>
            <strong>{formatValue(segment.value)}</strong>
            <span className="donut__pct">{segment.percent.toFixed(1)}%</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
