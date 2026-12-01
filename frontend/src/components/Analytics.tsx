"use client";

import { useEffect } from "react";
import { useSystemConfig } from "@/lib/useSystemConfig";

declare global {
  interface Window {
    umami?: { track: (name: string, data?: Record<string, string>) => void };
  }
}

const UTM_KEYS = ["utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"];

/** Campaign tags in the current URL. Nothing is stored in the browser. */
function campaign(): Record<string, string> {
  const out: Record<string, string> = {};
  const query = new URLSearchParams(window.location.search);
  for (const key of UTM_KEYS) {
    const value = query.get(key);
    if (value) out[key] = value.slice(0, 100);
  }
  return out;
}

/** A visit that came from outside the app: the person has just passed the app's sign-in. */
function enteredFromOutside(): boolean {
  if (!document.referrer) return true;
  try {
    return new URL(document.referrer).origin !== window.location.origin;
  } catch {
    return true;
  }
}

/**
 * Self-hosted, cookieless usage analytics (Umami), when the server configures it (/api/config `analytics`).
 * Umami counts page views, including client-side navigation; this adds one `app_sign_in` event per visit that
 * enters the app from outside. The app signs people in with the browser's own login prompt, which pages cannot
 * observe, so entering the app is the sign-in signal.
 */
export function Analytics() {
  const { config } = useSystemConfig();
  const analytics = config?.analytics;

  useEffect(() => {
    if (!analytics?.website_id || document.querySelector("script[data-caegis-analytics]")) return;
    const script = document.createElement("script");
    script.defer = true;
    script.src = analytics.src;
    script.dataset.websiteId = analytics.website_id;
    if (analytics.domains) script.dataset.domains = analytics.domains;
    script.dataset.caegisAnalytics = "";
    script.addEventListener("load", () => {
      if (enteredFromOutside()) window.umami?.track("app_sign_in", { page: window.location.pathname, ...campaign() });
    });
    document.head.appendChild(script);
  }, [analytics?.website_id, analytics?.src, analytics?.domains]);

  return null;
}
