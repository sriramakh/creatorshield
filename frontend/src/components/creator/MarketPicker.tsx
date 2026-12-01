"use client";

import type { MarketId, Platform } from "@/lib/api";
import { useWorkspace } from "@/lib/workspace";
import { Callout, ChipGroup, Skeleton } from "../ui";

/** Audience markets from /api/config; at least one stays selected. */
export function MarketPicker({
  value,
  onChange,
  label = "Audience markets",
  describedBy,
  platform,
}: {
  value: MarketId[];
  onChange: (value: MarketId[]) => void;
  label?: string;
  describedBy?: string;
  /** The target platform, to warn about selected markets it does not reach. */
  platform?: Platform;
}) {
  const { markets, platforms } = useWorkspace();
  const unavailable = platforms.find((p) => p.id === platform)?.unavailable_in ?? {};
  const notes = value.map((m) => unavailable[m]).filter((n): n is string => Boolean(n));
  if (!markets.length) return <Skeleton className="h-7 w-64" />;
  return (
    <div className="space-y-1.5" aria-describedby={describedBy}>
      <ChipGroup
        label={label}
        value={value}
        onChange={(next) => next.length > 0 && onChange(next)}
        options={markets.map((m) => ({ value: m.id, label: `${m.label} · ${m.regulator}` }))}
      />
      <p className="text-[12px] text-ink-3">
        Each market adds that regulator’s advisory rules and its view of which disclosure labels are clear. At least one is
        required.
      </p>
      {notes.map((n) => (
        <Callout key={n} tone="warning" className="text-[13px]">
          {n}
        </Callout>
      ))}
    </div>
  );
}
