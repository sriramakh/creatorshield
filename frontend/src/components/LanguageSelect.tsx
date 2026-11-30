"use client";

import { Select } from "@/components/ui";
import type { Language } from "@/lib/api";
import { LANGUAGE_OPTIONS } from "@/lib/reviewForm";

/** Spoken-language picker: each language in its own script, with the English name for search. */
export function LanguageSelect({
  value,
  onChange,
  label,
  id,
}: {
  value: Language;
  onChange: (v: Language) => void;
  label: string;
  id?: string;
}) {
  return (
    <Select id={id} aria-label={label} value={value} onChange={(e) => onChange(e.target.value as Language)} className="max-w-[260px]">
      {LANGUAGE_OPTIONS.map((o) => (
        <option key={o.value} value={o.value}>
          {o.native === o.label ? o.label : `${o.native} · ${o.label}`}
        </option>
      ))}
    </Select>
  );
}
