import { expect, test, type Page } from "@playwright/test";
import type { Analysis } from "../src/lib/api";
import { ensureOnboarded } from "./helpers";

// The review page served a mocked API response whose extraction coverage failed. No upload,
// no extraction and no AI provider are involved: the backend tests cover how coverage is
// produced (tests/test_coverage.py); this checks that the page tells the creator about it.

const ID = "6f1c0c0e-0000-4000-8000-0000000000c1";
const SPEECH_GAP =
  "Speech was not checked: speech recognition failed (RuntimeError). Spoken claims, disclosures and wording were not reviewed.";
const now = new Date();
const iso = (d: Date) => d.toISOString();

function review(coverage: Analysis["coverage"], verdict: "ready" | "review"): Analysis {
  const complete = coverage?.complete ?? true;
  return {
    id: ID,
    created_at: iso(now),
    updated_at: iso(now),
    expires_at: iso(new Date(now.getTime() + 3 * 86_400_000)),
    status: "completed",
    stage: "completed",
    progress: 100,
    platform: "youtube_shorts",
    language: "en",
    caption: "Evening walk",
    hashtags: [],
    duration_seconds: 4,
    risk_level: "low",
    risk_score: 0,
    mock_mode: false,
    finding_count: 0,
    source: "upload",
    analysis_mode: "full_video",
    source_title: null,
    client_label: null,
    markets: ["IN"],
    readiness_verdict: verdict,
    sponsorship: { relationship: "none", sponsors: [] },
    brief: null,
    brief_check: null,
    readiness: {
      verdict,
      headline: verdict === "ready" ? "No issues found by these checks" : "Review before posting",
      blockers: 0,
      warnings: complete ? 0 : 1,
      checklist: [
        { key: "disclosure", label: "Sponsorship disclosure", status: "pass", detail: "No sponsorship declared", finding_ids: [] },
        { key: "community", label: "Community guidelines", status: "pass", detail: "No community-guideline wording flags", finding_ids: [] },
        {
          key: "coverage",
          label: "Video content read",
          status: complete ? "pass" : "warn",
          detail: complete ? "No speech detected; 2 frames sampled; No on-screen text detected" : SPEECH_GAP,
          finding_ids: [],
        },
        { key: "ai_review", label: "AI review of frames and context", status: "pass", detail: "Completed", finding_ids: [] },
      ],
    },
    coverage,
    caption_fix: null,
    market_disclosure: null,
    source_url: null,
    source_media_id: null,
    connection_id: null,
    owner_supplied_media: false,
    error_message: null,
    file_ext: ".mp4",
    content_type: "video/mp4",
    size_bytes: 20_000,
    // No video or frame requests to fake.
    media_deleted: true,
    media_info: {
      duration_seconds: 4,
      width: 540,
      height: 960,
      fps: 25,
      video_codec: "h264",
      has_audio: true,
      audio_codec: "aac",
    },
    extraction: {
      warnings: complete ? [] : [SPEECH_GAP],
      audio: null,
      transcript: { provider: "none", model: null, language: null, language_probability: null, segments: [] },
      frames: [],
      ocr: [],
    } as unknown as Analysis["extraction"],
    provenance: null,
    ai_provider: "fake",
    ai_model: "fake-model",
    ai_status: "completed",
    ai_status_detail: null,
    policy_kb_version: "2026.11.28",
    summary: "Nothing to report.",
    context_assessment: "General content.",
    limitations: complete
      ? []
      : [
          `This review is incomplete. ${SPEECH_GAP} The verdict cannot be better than 'Review before posting'.`,
        ],
    findings: [],
  };
}

async function serve(page: Page, body: Analysis) {
  // Only this review's endpoints are faked; everything else goes to the real local API.
  await page.route(`**/api/analyses/${ID}`, (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(body) }),
  );
  await page.route(`**/api/analyses/${ID}/**`, (route) => route.fulfill({ status: 404, body: "" }));
}

test.beforeAll(async ({ request }) => {
  await ensureOnboarded(request);
});

test("a review whose speech was not read shows the incomplete-review banner", async ({ page }) => {
  await serve(
    page,
    review(
      {
        transcript: { status: "failed", detail: SPEECH_GAP },
        frames: { status: "ok", detail: "2 frames sampled" },
        ocr: { status: "ok", detail: "No on-screen text detected" },
        complete: false,
      },
      "review",
    ),
  );
  await page.goto(`/analyses/${ID}`);

  const banner = page.getByText("Incomplete review: some of the video could not be read").locator("..");
  await expect(banner).toBeVisible();
  await expect(banner).toContainText(SPEECH_GAP);
  await expect(banner).toContainText("the verdict is at best “Review before posting”");
  // Steps that did complete are not listed as gaps.
  await expect(banner).not.toContainText("2 frames sampled");
  await expect(page.getByRole("heading", { name: "Review before posting", exact: true })).toBeVisible();
  await expect(page.getByText("Video content read")).toBeVisible();
});

test("a disabled step is listed in the banner too", async ({ page }) => {
  const off =
    "Speech was not checked: speech recognition is turned off. Spoken claims, disclosures and wording were not reviewed.";
  await serve(
    page,
    review(
      {
        transcript: { status: "disabled", detail: off },
        frames: { status: "ok", detail: "2 frames sampled" },
        ocr: { status: "ok", detail: "No on-screen text detected" },
        complete: false,
      },
      "review",
    ),
  );
  await page.goto(`/analyses/${ID}`);
  const banner = page.getByText("Incomplete review: some of the video could not be read").locator("..");
  await expect(banner).toContainText(off);
});

test("a complete review shows no incomplete-review banner", async ({ page }) => {
  await serve(
    page,
    review(
      {
        transcript: { status: "ok", detail: "No speech detected" },
        frames: { status: "ok", detail: "2 frames sampled" },
        ocr: { status: "ok", detail: "No on-screen text detected" },
        complete: true,
      },
      "ready",
    ),
  );
  await page.goto(`/analyses/${ID}`);
  await expect(page.getByRole("heading", { name: "No issues found by these checks", exact: true })).toBeVisible();
  await expect(page.getByText("Incomplete review: some of the video could not be read")).toHaveCount(0);
});
