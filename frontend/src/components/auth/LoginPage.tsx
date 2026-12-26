"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useState, useSyncExternalStore, type FormEvent } from "react";
import { api, errorMessage, type AuthOptions } from "@/lib/api";
import { BRAND } from "@/lib/brand";
import { externalBrowserUrl, useInAppBrowser } from "@/lib/inAppBrowser";
import { BrandMark } from "../shell/BrandMark";
import { Button, Callout, Field, Input } from "../ui";

const ERRORS: Record<string, string> = {
  no_account:
    "There's no Caegis account for that Google account. Use the email you paid with, or subscribe first.",
  account_disabled: "This account is suspended. Email hello@caegis.club for help.",
  google_failed: "Google sign-in didn't complete. Please try again.",
  google_cancelled: "Google sign-in was cancelled.",
  google_mismatch: "That email is linked to a different Google account.",
  google_unavailable: "Google sign-in isn't available right now. Use an emailed link instead.",
};

/** Only same-site paths, so a crafted link cannot send people elsewhere after signing in. */
export function safeNext(value: string | null): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || value.startsWith("/\\") || value.startsWith("/login")) {
    return "/dashboard";
  }
  return value;
}

export function GoogleIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden className="size-4">
      <path fill="#4285F4" d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.5a5.6 5.6 0 0 1-2.4 3.6v3h3.9c2.3-2.1 3.5-5.2 3.5-8.8z" />
      <path fill="#34A853" d="M12 24c3.2 0 6-1.1 7.9-2.9l-3.9-3c-1.1.7-2.4 1.2-4 1.2-3.1 0-5.7-2.1-6.6-4.9H1.4v3.1A12 12 0 0 0 12 24z" />
      <path fill="#FBBC05" d="M5.4 14.4a7.2 7.2 0 0 1 0-4.7V6.6h-4a12 12 0 0 0 0 10.9l4-3.1z" />
      <path fill="#EA4335" d="M12 4.8c1.7 0 3.3.6 4.5 1.8l3.4-3.4A12 12 0 0 0 1.4 6.6l4 3.1C6.3 6.9 8.9 4.8 12 4.8z" />
    </svg>
  );
}

/** Shown in place of "Continue with Google" inside another app's browser, where Google sign-in is refused. */
export function OpenInBrowser({ refCode, className = "" }: { refCode?: string; className?: string }) {
  return (
    <div className={className}>
      <button
        type="button"
        onClick={() => {
          window.location.href = externalBrowserUrl(refCode);
        }}
        className="flex h-11 w-full items-center justify-center gap-2.5 rounded-[6px] border border-line-strong bg-surface text-[15px] font-medium text-ink hover:bg-surface-2"
      >
        <GoogleIcon /> Open in browser to use Google
      </button>
      <p className="mt-2 text-[13px] text-ink-3">Nothing happened? Tap the menu (••• or ⋮) at the top of the screen, then “Open in browser”.</p>
    </div>
  );
}

export function LoginPage() {
  const params = useSearchParams();
  const next = safeNext(params.get("next"));
  const errorCode = params.get("error");
  const [options, setOptions] = useState<AuthOptions | null>(null);
  const [optionsError, setOptionsError] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState<"email" | "password" | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [showPilot, setShowPilot] = useState(false);
  // ?ref= arrives when someone moves here from another app's browser (see OpenInBrowser).
  const [refCode, setRefCode] = useState(() => (params.get("ref") ?? "").toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 20));
  const [showRef, setShowRef] = useState(refCode !== "");
  // Inside Instagram, Facebook and so on, Google refuses to sign anyone in: email goes first there.
  const inApp = useInAppBrowser();
  const google = Boolean(options?.google) && !inApp;

  useEffect(() => {
    api
      .authOptions()
      .then(setOptions)
      .catch((e: unknown) => setOptionsError(errorMessage(e)));
    // Already signed in? Go straight on.
    api
      .me()
      .then((me) => {
        if (me.method !== "local") window.location.replace(next);
      })
      .catch(() => {});
  }, [next]);

  async function sendLink(e: FormEvent) {
    e.preventDefault();
    setFormError(null);
    setBusy("email");
    try {
      await api.emailLink(email.trim(), next, refCode);
      setSentTo(email.trim());
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setBusy(null);
    }
  }

  async function pilotLogin(e: FormEvent) {
    e.preventDefault();
    setFormError(null);
    setBusy("password");
    try {
      await api.passwordLogin(username, password);
      window.location.replace(next);
    } catch (err) {
      setFormError(errorMessage(err));
      setBusy(null);
    }
  }

  return (
    <main className="flex min-h-dvh items-center justify-center bg-canvas px-4 py-12">
      <div className="w-full max-w-[400px]">
        <div className="mb-8 flex justify-center">
          <BrandMark />
        </div>
        <div className="rounded-[12px] border border-line bg-surface p-6 shadow-[var(--shadow-pop)]">
          <h1 className="text-xl font-semibold text-ink">{options?.signup ? "Creator sign-in or sign-up" : `Creator sign-in`}</h1>
          <p className="mt-1 text-sm text-ink-2">
            {options?.signup
              ? `New here? ${inApp ? "Enter your email" : "Continue with Google or your email"} to start a free trial. Subscribers: use the email you paid with.`
              : "Use the email address you subscribed with."}
          </p>

          {errorCode && ERRORS[errorCode] && (
            <Callout tone="danger" className="mt-4">
              {ERRORS[errorCode]}
            </Callout>
          )}
          {optionsError && (
            <Callout tone="danger" className="mt-4">
              {optionsError}
            </Callout>
          )}

          {google && (
            <a
              href={api.googleStartUrl(next, refCode)}
              className="mt-5 flex h-11 w-full items-center justify-center gap-2.5 rounded-[6px] border border-line-strong bg-surface text-[15px] font-medium text-ink hover:bg-surface-2"
            >
              <GoogleIcon /> Continue with Google
            </a>
          )}

          {options?.email && (
            <>
              {google && (
                <div className="my-5 flex items-center gap-3 text-[12px] text-ink-3">
                  <span className="h-px flex-1 bg-line" /> or <span className="h-px flex-1 bg-line" />
                </div>
              )}
              {sentTo ? (
                <Callout tone="success" className="mt-4" title="Check your email">
                  {options.signup
                    ? `We've emailed ${sentTo} a link to sign in, or to create your free trial account if you're new. It works once, for 30 minutes.`
                    : `We've emailed ${sentTo}. If it has a ${BRAND.name} account, the email has your sign-in link (it works once, for 30 minutes). If not, it explains how to get one.`}
                </Callout>
              ) : (
                <form onSubmit={sendLink} className={google ? "space-y-3" : "mt-5 space-y-3"}>
                  <Field label="Email">
                    {(p) => (
                      <Input
                        {...p}
                        type="email"
                        autoComplete="email"
                        required
                        value={email}
                        onChange={(e) => setEmail(e.target.value)}
                        placeholder="you@example.com"
                      />
                    )}
                  </Field>
                  <Button type="submit" variant={google ? "secondary" : "primary"} size="lg" className="w-full" loading={busy === "email"}>
                    {options.signup ? "Continue with email" : "Email me a sign-in link"}
                  </Button>
                </form>
              )}
            </>
          )}

          {options?.google && inApp && !sentTo && <OpenInBrowser refCode={refCode} className="mt-5 border-t border-line pt-5" />}

          {options?.signup && !sentTo && (
            <div className="mt-4">
              {showRef ? (
                <Field label="Partner code" hint="From the person who recommended Caegis. Enter it before you continue.">
                  {(p) => (
                    <Input
                      {...p}
                      value={refCode}
                      maxLength={20}
                      autoComplete="off"
                      onChange={(e) => setRefCode(e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ""))}
                      placeholder="e.g. MAYA4821"
                    />
                  )}
                </Field>
              ) : (
                <button type="button" onClick={() => setShowRef(true)} className="text-sm text-ink-3 hover:text-ink hover:underline">
                  Have a partner code?
                </button>
              )}
            </div>
          )}

          {formError && (
            <Callout tone="danger" className="mt-4">
              {formError}
            </Callout>
          )}

          {options?.password && (
            <div className="mt-6 border-t border-line pt-4">
              {showPilot || (!options.google && !options.email) ? (
                <form onSubmit={pilotLogin} className="space-y-3">
                  <p className="text-sm font-medium text-ink">Agency pilot sign-in</p>
                  <Field label="Username">
                    {(p) => <Input {...p} autoComplete="username" required value={username} onChange={(e) => setUsername(e.target.value)} />}
                  </Field>
                  <Field label="Password">
                    {(p) => (
                      <Input
                        {...p}
                        type="password"
                        autoComplete="current-password"
                        required
                        value={password}
                        onChange={(e) => setPassword(e.target.value)}
                      />
                    )}
                  </Field>
                  <Button type="submit" variant="primary" className="w-full" loading={busy === "password"}>
                    Sign in
                  </Button>
                </form>
              ) : (
                <button type="button" onClick={() => setShowPilot(true)} className="text-sm text-ink-3 hover:text-ink hover:underline">
                  Agency pilot? Sign in with your username and password
                </button>
              )}
            </div>
          )}
        </div>
        <p className="mt-6 text-center text-[13px] text-ink-3">
          {options?.signup ? "Want a full plan?" : "No account yet?"}{" "}
          <a href="https://caegis.club/pricing" className="font-medium text-accent hover:underline">
            See plans
          </a>
          {" · "}
          <a href="/partner/login" className="font-medium text-accent hover:underline">
            Partner sign-in
          </a>
        </p>
      </div>
    </main>
  );
}

/** Completes an emailed sign-in link: the token is in the URL fragment (never sent to servers or logs),
 * and is only used when the person clicks, so email scanners that open links cannot spend it. */
// Read once, then removed from the address bar (and from history) so it is not shared by accident.
let capturedToken: string | null | undefined;
function linkToken(): string | null {
  if (capturedToken === undefined) {
    capturedToken = new URLSearchParams(window.location.hash.slice(1)).get("token");
    if (capturedToken) history.replaceState(null, "", window.location.pathname + window.location.search);
  }
  return capturedToken;
}
const noSubscribe = () => () => {};

export function VerifyLinkPage() {
  const params = useSearchParams();
  const next = safeNext(params.get("next"));
  const token = useSyncExternalStore(noSubscribe, linkToken, () => undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm() {
    if (!token) return;
    setBusy(true);
    setError(null);
    try {
      await api.verifyEmailLink(token);
      window.location.replace(next);
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-dvh items-center justify-center bg-canvas px-4 py-12">
      <div className="w-full max-w-[400px]">
        <div className="mb-8 flex justify-center">
          <BrandMark />
        </div>
        <div className="rounded-[12px] border border-line bg-surface p-6 shadow-[var(--shadow-pop)]">
          <h1 className="text-xl font-semibold text-ink">Sign in to {BRAND.name}</h1>
          {token === undefined ? null : token === null ? (
            <p className="mt-2 text-sm text-ink-2">
              This page needs the link from your sign-in email. <a href="/login" className="text-accent hover:underline">Request a new one</a>.
            </p>
          ) : (
            <>
              <p className="mt-2 text-sm text-ink-2">Continue to finish signing in on this device.</p>
              <Button variant="primary" size="lg" className="mt-5 w-full" onClick={() => void confirm()} loading={busy}>
                Continue
              </Button>
            </>
          )}
          {error && (
            <Callout tone="danger" className="mt-4" action={<a className="text-sm font-medium text-accent hover:underline" href="/login">New link</a>}>
              {error}
            </Callout>
          )}
        </div>
      </div>
    </main>
  );
}
