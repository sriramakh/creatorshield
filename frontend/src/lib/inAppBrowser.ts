import { useSyncExternalStore } from "react";

/**
 * Browsers built into other apps (Instagram, Facebook, TikTok…). Google refuses to sign people in there
 * ("disallowed_useragent"), so the sign-in pages lead with email and offer to open the page in the phone's
 * own browser instead. YouTube and most mail apps use the real browser and are not matched.
 */
export function isInAppBrowser(ua: string): boolean {
  if (/Instagram|FBAN|FBAV|FB_IAB|FBIOS|Messenger|musical_ly|Bytedance|TikTok|Snapchat|Pinterest|LinkedInApp|Twitter|\bLine\//i.test(ua)) return true;
  if (/Android/.test(ua) && /;\s*wv\)/.test(ua)) return true; // any other Android WebView
  return /iPhone|iPad|iPod/.test(ua) && /AppleWebKit/.test(ua) && !/Safari\//.test(ua); // any other iOS web view
}

const noSubscribe = () => () => {};

/** False while rendering on the server, then the real answer. */
export function useInAppBrowser(): boolean {
  return useSyncExternalStore(noSubscribe, () => isInAppBrowser(navigator.userAgent), () => false);
}

/** The partner code left by a caegis.club link. The other browser has its own cookies, so it travels in the address. */
function referralCookie(): string {
  return /(?:^|;\s*)cg_ref=([A-Za-z0-9]{4,20})/.exec(document.cookie)?.[1] ?? "";
}

/** A link that opens this page in Chrome (Android) or Safari (iOS). */
export function externalBrowserUrl(ref = ""): string {
  const url = new URL(window.location.href);
  url.searchParams.delete("error");
  url.hash = "";
  const code = ref || referralCookie();
  if (code) url.searchParams.set("ref", code);
  const bare = url.href.replace(/^https?:\/\//, "");
  const scheme = url.protocol.replace(":", "");
  if (/Android/.test(navigator.userAgent)) {
    return `intent://${bare}#Intent;scheme=${scheme};package=com.android.chrome;S.browser_fallback_url=${encodeURIComponent(url.href)};end`;
  }
  return `x-safari-${scheme}://${bare}`;
}
