"use client";

import { useEffect, useRef, useState } from "react";

export interface ChartSeries {
  id: string;
  label: string;
  color: string;
  /** y null = no measurement at x: drawn as a gap, never as zero. */
  points: { x: number; y: number | null }[];
  format: (value: number) => string;
}

interface Props {
  series: ChartSeries[];
  ariaLabel: string;
  yMin?: number;
  yMax?: number;
  yTicks?: number;
  formatY?: (value: number) => string;
  formatX: (value: number) => string;
  height?: number;
}

const DEFAULT_WIDTH = 640;
const PAD = { top: 12, right: 12, bottom: 26, left: 64 };

/** Splits a series into runs of consecutive measured points. */
export function segments(points: { x: number; y: number | null }[]): { x: number; y: number }[][] {
  const runs: { x: number; y: number }[][] = [];
  let run: { x: number; y: number }[] = [];
  for (const point of points) {
    if (point.y === null) {
      if (run.length) runs.push(run);
      run = [];
    } else {
      run.push({ x: point.x, y: point.y });
    }
  }
  if (run.length) runs.push(run);
  return runs;
}

/** A dependency-free SVG line chart, drawn at its container's width so text stays legible on phones. */
export function LineChart({ series, ariaLabel, yMin, yMax, yTicks = 4, formatY = String, formatX, height = 220 }: Props) {
  const container = useRef<HTMLElement>(null);
  const [WIDTH, setWidth] = useState(DEFAULT_WIDTH);
  useEffect(() => {
    const element = container.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry && entry.contentRect.width > 0) setWidth(Math.round(entry.contentRect.width));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const xs = series.flatMap((s) => s.points.map((p) => p.x));
  const ys = series.flatMap((s) => s.points.flatMap((p) => (p.y === null ? [] : [p.y])));
  const plotW = WIDTH - PAD.left - PAD.right;
  const plotH = height - PAD.top - PAD.bottom;

  const x0 = Math.min(...xs);
  const x1 = Math.max(...xs);
  let lo = yMin ?? Math.min(...ys);
  let hi = yMax ?? Math.max(...ys);
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) {
    lo = 0;
    hi = 1;
  }
  if (hi === lo) {
    const pad = Math.abs(hi) * 0.1 || 1;
    lo -= pad;
    hi += pad;
  }

  const sx = (x: number) => PAD.left + (x1 === x0 ? plotW / 2 : ((x - x0) / (x1 - x0)) * plotW);
  const sy = (y: number) => PAD.top + plotH - ((y - lo) / (hi - lo)) * plotH;
  const ticks = Array.from({ length: yTicks + 1 }, (_, i) => lo + ((hi - lo) * i) / yTicks);
  const latest = series.map((s) => [...s.points].reverse().find((p) => p.y !== null)?.y ?? null);

  return (
    <figure className="chart" style={{ margin: 0 }} ref={container}>
      <svg viewBox={`0 0 ${WIDTH} ${height}`} role="img" aria-label={ariaLabel}>
        {ticks.map((tick) => (
          <g key={tick}>
            <line className="chart-grid" x1={PAD.left} x2={WIDTH - PAD.right} y1={sy(tick)} y2={sy(tick)} />
            <text className="chart-axis-label" x={PAD.left - 8} y={sy(tick) + 4} textAnchor="end">
              {formatY(tick)}
            </text>
          </g>
        ))}
        {xs.length > 0 && (
          <>
            <text className="chart-axis-label" x={PAD.left} y={height - 6}>{formatX(x0)}</text>
            {x1 !== x0 && (
              <text className="chart-axis-label" x={WIDTH - PAD.right} y={height - 6} textAnchor="end">
                {formatX(x1)}
              </text>
            )}
          </>
        )}
        {series.map((s) =>
          segments(s.points).map((run, i) =>
            run.length === 1 ? (
              <circle key={`${s.id}-${i}`} cx={sx(run[0]!.x)} cy={sy(run[0]!.y)} r={3} fill={s.color} />
            ) : (
              <polyline key={`${s.id}-${i}`} fill="none" stroke={s.color} strokeWidth={2}
                strokeLinejoin="round" strokeLinecap="round" vectorEffect="non-scaling-stroke"
                points={run.map((p) => `${sx(p.x).toFixed(1)},${sy(p.y).toFixed(1)}`).join(" ")} />
            ),
          ),
        )}
      </svg>
      <figcaption className="chart-legend">
        {series.map((s, i) => (
          <span key={s.id} className="legend-item">
            <span className="legend-swatch" style={{ background: s.color }} aria-hidden="true" />
            {s.label}
            <span className="legend-value">{latest[i] === null || latest[i] === undefined ? "—" : s.format(latest[i])}</span>
          </span>
        ))}
      </figcaption>
    </figure>
  );
}
