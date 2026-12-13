"use client";

import { useEffect, useState, useSyncExternalStore } from "react";
import { api, errorMessage, type NewsletterLink } from "@/lib/api";
import { CaegisMark } from "./partner/CaegisMark";
import { Button, Callout } from "./ui";

// The token from the email's link (?t=…), read once; the address bar then drops it.
let captured: string | null | undefined;
function linkToken(): string | null {
  if (captured === undefined) {
    captured = new URLSearchParams(window.location.search).get("t");
    if (captured) history.replaceState(null, "", window.location.pathname);
  }
  return captured;
}
const noSubscribe = () => () => {};

/**
 * The page behind "Unsubscribe" in the weekly newsletter. Works without signing in: the link's token
 * says who it is. It asks for one click rather than unsubscribing on load, so that link scanners in
 * mail systems, which open links automatically, don't unsubscribe people. (Mail apps' own one-click
 * unsubscribe goes straight to the API.)
 */
export function NewsletterUnsubscribe() {
  const token = useSyncExternalStore(noSubscribe, linkToken, () => undefined);
  const [link, setLink] = useState<NewsletterLink | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [changed, setChanged] = useState(false);

  useEffect(() => {
    if (!token) return;
    api
      .newsletterLink(token)
      .then(setLink)
      .catch((e: unknown) => setError(errorMessage(e)));
  }, [token]);

  async function change(subscribe: boolean) {
    if (!token) return;
    setBusy(true);
    setError(null);
    try {
      setLink(await (subscribe ? api.newsletterResubscribe(token) : api.newsletterUnsubscribe(token)));
      setChanged(true);
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  let body: React.ReactNode = null;
  if (token === null) {
    body = <p className="mt-2 text-sm text-ink-2">This page needs the unsubscribe link from a Caegis weekly email. You can also turn the newsletter off in Settings once you sign in.</p>;
  } else if (link && link.subscribed) {
    body = (
      <>
        <p className="mt-2 text-sm text-ink-2">
          {changed ? "You're subscribed again. " : ""}
          Stop sending the weekly newsletter to <span className="font-medium text-ink">{link.email}</span>? Sign-in links and emails about your account and payments still come.
        </p>
        <Button variant="primary" size="lg" className="mt-5 w-full" onClick={() => void change(false)} loading={busy}>
          Unsubscribe
        </Button>
      </>
    );
  } else if (link) {
    body = (
      <>
        <p className="mt-2 text-sm text-ink-2">
          {changed ? "Done. " : ""}
          <span className="font-medium text-ink">{link.email}</span> won’t get the Caegis weekly any more. Emails about your account and payments still come.
        </p>
        <Button variant="secondary" className="mt-5 w-full" onClick={() => void change(true)} loading={busy}>
          Subscribe again
        </Button>
      </>
    );
  }

  return (
    <main className="flex min-h-dvh items-center justify-center bg-canvas px-4 py-12">
      <div className="w-full max-w-[460px]">
        <div className="mb-8 flex justify-center">
          <CaegisMark href="https://caegis.club" />
        </div>
        <div className="rounded-[12px] border border-line bg-surface p-6 shadow-[var(--shadow-pop)]">
          <h1 className="text-xl font-semibold text-ink">The Caegis weekly</h1>
          {body}
          {error && (
            <Callout tone="danger" className="mt-4">
              {error}
            </Callout>
          )}
        </div>
        <p className="mt-6 text-center text-[13px] text-ink-3">
          Questions? Email{" "}
          <a className="text-accent hover:underline" href="mailto:hello@caegis.club">
            hello@caegis.club
          </a>
        </p>
      </div>
    </main>
  );
}
