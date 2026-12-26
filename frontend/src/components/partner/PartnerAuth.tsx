"use client";

import { useSearchParams } from "next/navigation";
import { useEffect, useState, useSyncExternalStore, type FormEvent, type ReactNode } from "react";
import { errorMessage, partnerApi, type PartnerSignup } from "@/lib/partner";
import { useInAppBrowser } from "@/lib/inAppBrowser";
import { GoogleIcon, OpenInBrowser } from "../auth/LoginPage";
import { CaegisMark } from "./CaegisMark";
import { Button, Callout, Checkbox, Field, Input, Select, Textarea } from "../ui";

const SITE = "https://caegis.club";

const ERRORS: Record<string, string> = {
  no_partner: "There's no partner account for that Google account yet. Join below, it's free.",
  partner_suspended: "This partner account is suspended. Email hello@caegis.club for help.",
  google_failed: "Google sign-in didn't complete. Please try again.",
  google_cancelled: "Google sign-in was cancelled.",
  google_mismatch: "That email is linked to a different Google account.",
  google_unavailable: "Google sign-in isn't available right now. Use your email instead.",
  missing_fields: "Fill in your business and country first, then continue with Google.",
};

export function PartnerFrame({ title, intro, children, footer }: { title: string; intro?: ReactNode; children: ReactNode; footer?: ReactNode }) {
  return (
    <main className="flex min-h-dvh items-center justify-center bg-canvas px-4 py-12">
      <div className="w-full max-w-[460px]">
        <div className="mb-3 flex justify-center">
          <CaegisMark />
        </div>
        <p className="mb-8 text-center text-[12px] font-medium tracking-[0.14em] text-ink-3 uppercase">Caegis Club · Partners</p>
        <div className="rounded-[12px] border border-line bg-surface p-6 shadow-[var(--shadow-pop)]">
          <h1 className="text-xl font-semibold text-ink">{title}</h1>
          {intro && <div className="mt-1 text-sm text-ink-2">{intro}</div>}
          {children}
        </div>
        {footer && <div className="mt-6 text-center text-[13px] text-ink-3">{footer}</div>}
      </div>
    </main>
  );
}

function Divider() {
  return (
    <div className="my-5 flex items-center gap-3 text-[12px] text-ink-3">
      <span className="h-px flex-1 bg-line" /> or <span className="h-px flex-1 bg-line" />
    </div>
  );
}

function useOptions() {
  const [options, setOptions] = useState<{ google: boolean; email: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    partnerApi
      .options()
      .then(setOptions)
      .catch((e: unknown) => setError(errorMessage(e)));
    // Already signed in as a partner? Go to the dashboard.
    partnerApi
      .me()
      .then(() => window.location.replace("/partner"))
      .catch(() => {});
  }, []);
  // Inside Instagram, Facebook and so on, Google refuses to sign anyone in: those pages use email.
  const inApp = useInAppBrowser();
  const google = Boolean(options?.google) && !inApp;
  return { options, error, google, openOut: Boolean(options?.google) && inApp };
}

const COUNTRIES: [string, string][] = [
  ["IN", "India"],
  ["US", "United States"],
  ["GB", "United Kingdom"],
  ["OTHER", "Somewhere else"],
];

export function PartnerJoinPage() {
  const params = useSearchParams();
  const errorCode = params.get("error");
  const { options, error: optionsError, google: showGoogle, openOut } = useOptions();
  const [form, setForm] = useState<PartnerSignup>({ email: "", name: "", company: "", country: "", audience: "", terms: false });
  const [busy, setBusy] = useState(false);
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  const set = (patch: Partial<PartnerSignup>) => setForm((f) => ({ ...f, ...patch }));
  const detailsReady = form.name.trim() && form.company.trim() && form.country && form.terms;

  async function submit(e: FormEvent) {
    e.preventDefault();
    setFormError(null);
    if (!detailsReady) {
      setFormError("Fill in your name, business and country, and accept the partner terms.");
      return;
    }
    setBusy(true);
    try {
      await partnerApi.signup({ ...form, email: form.email.trim() });
      setSentTo(form.email.trim());
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function google() {
    if (!detailsReady) {
      setFormError("Fill in your name, business and country, and accept the partner terms, then continue with Google.");
      return;
    }
    const { name, company, country, audience } = form;
    window.location.href = partnerApi.googleStartUrl("signup", { name, company, country, audience });
  }

  return (
    <PartnerFrame
      title="Become a Caegis Club partner"
      intro="Refer creators and earn up to 30% of what they pay. Joining is free, and your link works as soon as you confirm your email."
      footer={
        <>
          Already a partner?{" "}
          <a href="/partner/login" className="font-medium text-accent hover:underline">
            Sign in
          </a>
          {" · "}
          <a href={`${SITE}/partners`} className="font-medium text-accent hover:underline">
            Rates and rules
          </a>
        </>
      }
    >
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
      {sentTo ? (
        <Callout tone="success" className="mt-5" title="Check your email">
          We&apos;ve emailed {sentTo} a link to confirm your partner account. It works once, for 30 minutes.
        </Callout>
      ) : (
        <form onSubmit={submit} className="mt-5 space-y-3" noValidate>
          {openOut && <OpenInBrowser className="mb-5 border-b border-line pb-5" />}
          <Field label="Full name" required>
            {(p) => <Input {...p} autoComplete="name" required value={form.name} onChange={(e) => set({ name: e.target.value })} />}
          </Field>
          <Field label="Brand, channel or business" required>
            {(p) => <Input {...p} autoComplete="organization" required value={form.company} onChange={(e) => set({ company: e.target.value })} />}
          </Field>
          <Field label="Country" required>
            {(p) => (
              <Select {...p} required value={form.country} onChange={(e) => set({ country: e.target.value })}>
                <option value="">Select…</option>
                {COUNTRIES.map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="How will you tell creators about Caegis?" hint="Optional: a course, newsletter, your roster…">
            {(p) => <Textarea {...p} rows={2} maxLength={2000} value={form.audience} onChange={(e) => set({ audience: e.target.value })} />}
          </Field>
          <Checkbox
            checked={form.terms}
            onChange={(e) => set({ terms: e.target.checked })}
            label={
              <span>
                I agree to the{" "}
                <a href={`${SITE}/partners#rules`} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                  partner rules
                </a>
                , including labelling my promotions as paid, and to the{" "}
                <a href={`${SITE}/privacy`} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                  privacy policy
                </a>
                .
              </span>
            }
          />
          {showGoogle && (
            <button
              type="button"
              onClick={google}
              className="mt-2 flex h-11 w-full items-center justify-center gap-2.5 rounded-[6px] border border-line-strong bg-surface text-[15px] font-medium text-ink hover:bg-surface-2"
            >
              <GoogleIcon /> Continue with Google
            </button>
          )}
          {options?.email && (
            <>
              {showGoogle && <Divider />}
              <Field label="Email" required>
                {(p) => (
                  <Input
                    {...p}
                    type="email"
                    autoComplete="email"
                    value={form.email}
                    onChange={(e) => set({ email: e.target.value })}
                    placeholder="you@example.com"
                  />
                )}
              </Field>
              <Button type="submit" variant={showGoogle ? "secondary" : "primary"} size="lg" className="w-full" loading={busy}>
                Create my partner account
              </Button>
            </>
          )}
          {formError && (
            <Callout tone="danger" className="mt-2">
              {formError}
            </Callout>
          )}
        </form>
      )}
    </PartnerFrame>
  );
}

export function PartnerLoginPage() {
  const params = useSearchParams();
  const errorCode = params.get("error");
  const { options, error: optionsError, google: showGoogle, openOut } = useOptions();
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sentTo, setSentTo] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setFormError(null);
    setBusy(true);
    try {
      await partnerApi.login(email.trim());
      setSentTo(email.trim());
    } catch (err) {
      setFormError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <PartnerFrame
      title="Partner sign-in"
      intro="Your referral link, sign-ups, commission and payouts."
      footer={
        <>
          New here?{" "}
          <a href="/partner/join" className="font-medium text-accent hover:underline">
            Become a partner
          </a>
          {" · "}
          <a href="/login" className="font-medium text-accent hover:underline">
            Creator sign-in
          </a>
        </>
      }
    >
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
      {showGoogle && (
        <a
          href={partnerApi.googleStartUrl("login")}
          className="mt-5 flex h-11 w-full items-center justify-center gap-2.5 rounded-[6px] border border-line-strong bg-surface text-[15px] font-medium text-ink hover:bg-surface-2"
        >
          <GoogleIcon /> Continue with Google
        </a>
      )}
      {options?.email && (
        <>
          {showGoogle && <Divider />}
          {sentTo ? (
            <Callout tone="success" className="mt-4" title="Check your email">
              If {sentTo} has a partner account, we&apos;ve emailed a sign-in link (it works once, for 30 minutes). If not, the email explains how to join.
            </Callout>
          ) : (
            <form onSubmit={submit} className={showGoogle ? "space-y-3" : "mt-5 space-y-3"}>
              <Field label="Email">
                {(p) => <Input {...p} type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" />}
              </Field>
              <Button type="submit" variant={showGoogle ? "secondary" : "primary"} size="lg" className="w-full" loading={busy}>
                Email me a sign-in link
              </Button>
            </form>
          )}
        </>
      )}
      {openOut && !sentTo && <OpenInBrowser className="mt-5 border-t border-line pt-5" />}
      {formError && (
        <Callout tone="danger" className="mt-4">
          {formError}
        </Callout>
      )}
    </PartnerFrame>
  );
}

// The token is in the URL fragment (never sent to servers or logs) and only used on a click, so
// email scanners that open links cannot spend it.
let captured: string | null | undefined;
function linkToken(): string | null {
  if (captured === undefined) {
    captured = new URLSearchParams(window.location.hash.slice(1)).get("token");
    if (captured) history.replaceState(null, "", window.location.pathname);
  }
  return captured;
}
const noSubscribe = () => () => {};

export function PartnerVerifyPage() {
  const token = useSyncExternalStore(noSubscribe, linkToken, () => undefined);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm() {
    if (!token) return;
    setBusy(true);
    setError(null);
    try {
      await partnerApi.verify(token);
      window.location.replace("/partner");
    } catch (err) {
      setError(errorMessage(err));
      setBusy(false);
    }
  }

  return (
    <PartnerFrame title="Caegis Club">
      {token === undefined ? null : token === null ? (
        <p className="mt-2 text-sm text-ink-2">
          This page needs the link from your email.{" "}
          <a href="/partner/login" className="text-accent hover:underline">
            Request a new one
          </a>
          .
        </p>
      ) : (
        <>
          <p className="mt-2 text-sm text-ink-2">Continue to open your partner dashboard on this device.</p>
          <Button variant="primary" size="lg" className="mt-5 w-full" onClick={() => void confirm()} loading={busy}>
            Continue
          </Button>
        </>
      )}
      {error && (
        <Callout tone="danger" className="mt-4" action={<a className="text-sm font-medium text-accent hover:underline" href="/partner/login">New link</a>}>
          {error}
        </Callout>
      )}
    </PartnerFrame>
  );
}
