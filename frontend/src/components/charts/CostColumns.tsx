"use client";

import { useId, useState, type KeyboardEvent } from "react";
import type { UsageDay } from "@/lib/api";
import { niceTicks, useWidth } from "./useWidth";

const H = 200;
const PAD = { top: 8, right: 4, bottom: 24, left: 52 };
const RADIUS = 4;
/** niceTicks works in whole numbers, so ticks are found in hundredths of a cent. */
const UNIT = 10_000;

/** Costs are fractions of a cent to a few dollars, so small values keep more decimals. */
export function fmtCost(value: number): string {
  if (value === 0) return "$0.00";
  return `$${value.toFixed(value >= 1 ? 2 : value >= 0.01 ? 3 : 4)}`;
}

function fmtDay(date: string, long = false) {
  return new Date(`${date}T00:00:00Z`).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    ...(long ? { weekday: "short" } : {}),
    timeZone: "UTC",
  });
}

const plural = (n: number, one: string) => `${n} ${one}${n === 1 ? "" : "s"}`;

/** Rect with only the top corners rounded (data end), square at the baseline. */
function topRounded(x: number, y: number, w: number, h: number) {
  const r = Math.min(RADIUS, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}

/** Cost per day, one series. Hover or arrow keys show a day; the table view lists every value. */
export function CostColumns({ days, label }: { days: UsageDay[]; label: string }) {
  const [wrapRef, width] = useWidth<HTMLDivElement>();
  const [active, setActive] = useState<number | null>(null);
  const titleId = useId();
  const n = days.length;
  const ticks = niceTicks(Math.max(...days.map((d) => d.cost_usd), 0.01) * UNIT).map((t) => t / UNIT);
  const top = ticks[ticks.length - 1];
  const decimals = top >= 4 ? 0 : top >= 0.04 ? 2 : 3;
  const plotH = H - PAD.top - PAD.bottom;
  const band = Math.max(width - PAD.left - PAD.right, 10) / Math.max(n, 1);
  const barW = Math.max(2, Math.min(24, band * 0.68));
  const y = (v: number) => PAD.top + plotH - (v / top) * plotH;
  const labelIdx = n <= 1 ? [0] : [0, Math.floor((n - 1) / 2), n - 1];

  function onKey(e: KeyboardEvent) {
    const cur = active ?? n - 1;
    const next = { ArrowRight: Math.min(n - 1, cur + 1), ArrowLeft: Math.max(0, cur - 1), Home: 0, End: n - 1 }[e.key];
    if (next === undefined || !n) return;
    e.preventDefault();
    setActive(next);
  }

  const a = active != null ? days[active] : undefined;
  const detail = (d: UsageDay) => `${plural(d.reviews, "review")}, ${plural(d.questions, "question")}`;

  return (
    <figure className="min-w-0 space-y-3">
      <figcaption className="sr-only" id={titleId}>
        {label}. Use the left and right arrow keys to read each day.
      </figcaption>
      <div
        ref={wrapRef}
        tabIndex={0}
        role="group"
        aria-labelledby={titleId}
        onKeyDown={onKey}
        onFocus={() => setActive((v) => v ?? n - 1)}
        onBlur={() => setActive(null)}
        onPointerLeave={() => setActive(null)}
        className="relative w-full min-w-0 overflow-hidden rounded-[6px] focus-visible:outline-offset-4"
      >
        <svg width={width} height={H} role="presentation" className="block overflow-visible">
          {ticks.map((t) => (
            <g key={t}>
              <line x1={PAD.left} x2={width - PAD.right} y1={y(t)} y2={y(t)} stroke="var(--line)" strokeWidth={1} shapeRendering="crispEdges" />
              <text x={PAD.left - 8} y={y(t)} dy="0.32em" textAnchor="end" className="fill-ink-3 text-[11px] tabular-nums">
                ${t.toFixed(decimals)}
              </text>
            </g>
          ))}
          {days.map((d, i) => {
            const h = y(0) - y(d.cost_usd);
            return (
              <g key={d.date} opacity={active == null || active === i ? 1 : 0.45}>
                {d.cost_usd > 0 && (
                  <path d={topRounded(PAD.left + band * i + (band - barW) / 2, y(0) - Math.max(h, 2), barW, Math.max(h, 2))} fill="var(--accent)" />
                )}
                {/* Hit target: the whole band, taller than the mark. */}
                <rect x={PAD.left + band * i} y={PAD.top} width={band} height={plotH} fill="transparent" onPointerEnter={() => setActive(i)} />
              </g>
            );
          })}
          <line x1={PAD.left} x2={width - PAD.right} y1={y(0)} y2={y(0)} stroke="var(--line-strong)" strokeWidth={1} shapeRendering="crispEdges" />
          {labelIdx.map((i) =>
            days[i] ? (
              <text
                key={i}
                x={PAD.left + band * i + band / 2}
                y={H - 6}
                textAnchor={n === 1 ? "middle" : i === 0 ? "start" : i === n - 1 ? "end" : "middle"}
                className="fill-ink-3 text-[11px]"
              >
                {fmtDay(days[i].date)}
              </text>
            ) : null,
          )}
        </svg>
        {a && active != null && (
          <div
            className="pointer-events-none absolute top-0 z-10 w-max min-w-40 -translate-x-1/2 rounded-[8px] border border-line bg-surface px-3 py-2 text-[12px] shadow-[var(--shadow-pop)]"
            style={{ left: Math.min(Math.max(PAD.left + band * (active + 0.5), 100), width - 100) }}
          >
            <div className="font-medium text-ink-2">{fmtDay(a.date, true)}</div>
            <div className="tabular mt-1 text-[15px] font-semibold text-ink">{fmtCost(a.cost_usd)}</div>
            <div className="text-ink-3">{detail(a)}</div>
          </div>
        )}
        <p className="sr-only" aria-live="polite">
          {a ? `${fmtDay(a.date, true)}: ${fmtCost(a.cost_usd)}, ${detail(a)}` : ""}
        </p>
      </div>
      <details className="text-[13px]">
        <summary className="cursor-pointer rounded-[4px] text-accent select-none hover:underline">Show as a table</summary>
        <div className="scroll-thin mt-2 max-h-64 overflow-auto rounded-[8px] border border-line">
          <table className="w-full text-[13px]">
            <caption className="sr-only">{label}</caption>
            <thead className="sticky top-0 bg-surface-2 text-left text-[12px] text-ink-3">
              <tr>
                {["Day", "Cost", "Reviews", "Questions", "Sign-ups"].map((h, i) => (
                  <th key={h} className={`px-3 py-1.5 font-medium ${i ? "text-right" : ""}`}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[...days].reverse().map((d) => (
                <tr key={d.date} className="border-t border-line">
                  <td className="px-3 py-1.5 text-ink-2">{fmtDay(d.date, true)}</td>
                  {[fmtCost(d.cost_usd), d.reviews, d.questions, d.signups].map((v, i) => (
                    <td key={i} className="tabular px-3 py-1.5 text-right">
                      {v}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
