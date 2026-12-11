import type { Language, MarketId, Platform, Sponsorship } from "./api";

/** Spoken languages a review can run in; keep in step with backend/app/languages.py. */
export const LANGUAGE_OPTIONS: { value: Language; label: string; native: string }[] = [
  { value: "en", label: "English", native: "English" },
  { value: "hi", label: "Hindi", native: "हिन्दी" },
  { value: "ta", label: "Tamil", native: "தமிழ்" },
  { value: "te", label: "Telugu", native: "తెలుగు" },
  { value: "ml", label: "Malayalam", native: "മലയാളം" },
  { value: "kn", label: "Kannada", native: "ಕನ್ನಡ" },
  { value: "es", label: "Spanish", native: "Español" },
];

/** Hand-off from the caption check page ("Start a full review with this caption"). */
export const REVIEW_DRAFT_KEY = "cs-review-draft";
export interface ReviewDraft {
  platform: Platform;
  markets: MarketId[];
  caption: string;
  hashtags: string;
  sponsorship: Sponsorship;
  brief_id: string;
}

export function parseHashtags(raw: string) {
  return raw
    .split(/[\s,]+/)
    .map((t) => t.replace(/^#/, "").trim())
    .filter(Boolean);
}
