import { expect, test } from "@playwright/test";
import { API, ensureOnboarded } from "./helpers";

const INDIA_NOTE = /TikTok is not available in India/;

test.beforeAll(async ({ request }) => {
  await ensureOnboarded(request);
  // The India note depends on India being selected: start from the default market.
  await request.put(`${API}/api/settings`, { data: { default_markets: ["IN"] } });
});

test("TikTok is a review target, with a note when India is selected", async ({ page }) => {
  await page.goto("/analyses/new");
  await expect(page.getByRole("heading", { name: "New review" })).toBeVisible();
  const tiktok = page.getByRole("radio", { name: /TikTok/ });
  await expect(tiktok).toBeVisible();
  await tiktok.click();

  const markets = page.getByRole("group", { name: "Audience markets" });
  const india = markets.getByRole("button", { name: /India/ });
  if ((await india.getAttribute("aria-pressed")) !== "true") await india.click();
  await expect(page.getByText(INDIA_NOTE)).toBeVisible();

  // Another platform, or no India, and the note goes away.
  await page.getByRole("radio", { name: /Instagram Reels/ }).click();
  await expect(page.getByText(INDIA_NOTE)).toHaveCount(0);
  await tiktok.click();
  await markets.getByRole("button", { name: /United States/ }).click();
  await india.click();
  await expect(india).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByText(INDIA_NOTE)).toHaveCount(0);
});

test("caption check flags an industry TikTok bans from branded content", async ({ page }) => {
  await page.goto("/check");
  await page.getByLabel("Platform").selectOption("tiktok");
  await page.getByLabel("Caption", { exact: true }).fill("Ad: my morning detox tea from SlimCo, code SLIM20 for 20% off");

  const verdict = page.getByRole("region", { name: "Verdict" });
  await expect(verdict.getByRole("heading", { name: "Fix before posting" })).toBeVisible();
  await expect(page.getByRole("article", { name: /TikTok does not allow branded content for weight-loss products/ })).toBeVisible();

  // The same caption for Instagram has no TikTok-only finding.
  await page.getByLabel("Platform").selectOption("instagram_reels");
  await expect(page.getByRole("article", { name: /TikTok does not allow branded content/ })).toHaveCount(0);
});
