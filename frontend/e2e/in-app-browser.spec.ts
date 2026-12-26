import { expect, test, type Page } from "@playwright/test";
import { isInAppBrowser } from "../src/lib/inAppBrowser";

// Google refuses to sign people in inside other apps' browsers. The API is mocked, so only the frontend is needed.
const ANDROID = "Mozilla/5.0 (Linux; Android 14; SM-A155F Build/UP1A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/131.0.0.0 Mobile Safari/537.36 Instagram 360.0.0.30.109 Android";
const IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/22B83 [FBAN/FBIOS;FBAV/490.0.0;FBDV/iPhone15,2]";
const CHROME = "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36";
const SAFARI = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1";
const DESKTOP = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

async function mock(page: Page) {
  await page.route(/\/api\//, (route) => {
    const url = route.request().url();
    const cors = { "access-control-allow-origin": new URL(page.url()).origin, "access-control-allow-credentials": "true" };
    if (/options$/.test(url)) return route.fulfill({ json: { google: true, email: true, password: false, signup: true }, headers: cors });
    return route.fulfill({ status: 401, json: { detail: "Sign in" }, headers: cors });
  });
}

test("knows other apps' browsers from real ones", () => {
  for (const ua of [ANDROID, IPHONE]) expect(isInAppBrowser(ua)).toBe(true);
  for (const ua of [CHROME, SAFARI, DESKTOP]) expect(isInAppBrowser(ua)).toBe(false);
});

for (const [name, userAgent, prefix] of [["Instagram on Android", ANDROID, "intent://"], ["Facebook on iPhone", IPHONE, "x-safari-"]] as const) {
  test.describe(name, () => {
    test.use({ userAgent, viewport: { width: 390, height: 844 } });
    for (const path of ["/login", "/partner/login", "/partner/join"]) {
      test(`${path} leads with email`, async ({ page }) => {
        await mock(page);
        await page.goto(path);
        await expect(page.getByRole("button", { name: "Open in browser to use Google" })).toBeVisible();
        await expect(page.getByText("Continue with Google", { exact: true })).toHaveCount(0);
        await expect(page.getByLabel("Email")).toBeVisible();
      });
    }
    test("the link out keeps the partner code", async ({ page, context, baseURL }) => {
      await mock(page);
      await context.addCookies([{ name: "cg_ref", value: "MAYA4821", url: baseURL! }]);
      await page.goto("/login?next=/reviews&error=google_failed");
      await expect(page.getByRole("button", { name: "Open in browser to use Google" })).toBeVisible();
      const { externalBrowserUrl } = await import("../src/lib/inAppBrowser");
      const url = await page.evaluate(`(${externalBrowserUrl.toString().replace(/referralCookie\(\)|\(0, ?[\w$.]*referralCookie\)\(\)/g, '((/cg_ref=([A-Z0-9]+)/.exec(document.cookie)||[])[1]||"")')})()`);
      expect(url).toContain(prefix);
      expect(url).toContain("ref=MAYA4821");
      expect(url).not.toContain("error=");
    });
  });
}

test.describe("ordinary phone browser", () => {
  test.use({ userAgent: CHROME, viewport: { width: 390, height: 844 } });
  test("keeps the Google button and picks up a partner code from the address", async ({ page }) => {
    await mock(page);
    await page.goto("/login?ref=maya4821");
    const google = page.getByRole("link", { name: "Continue with Google" });
    await expect(google).toHaveAttribute("href", /ref=MAYA4821/);
    await expect(page.getByLabel("Partner code")).toHaveValue("MAYA4821");
    await expect(page.getByText("Open in browser")).toHaveCount(0);
  });
});
