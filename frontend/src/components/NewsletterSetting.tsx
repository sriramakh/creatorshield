"use client";

import { useEffect, useState } from "react";
import { ApiError, api, errorMessage, type NewsletterLink } from "@/lib/api";
import { Section, Skeleton, Switch, useToast } from "./ui";

/** Settings → Email: the signed-in person's own weekly-newsletter switch. Hidden for shared sign-ins. */
export function NewsletterSetting() {
  const toast = useToast();
  const [link, setLink] = useState<NewsletterLink | null>(null);
  const [hidden, setHidden] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api
      .myNewsletter()
      .then(setLink)
      .catch((e: unknown) => {
        // 400: a shared pilot sign-in, which has no personal email.
        if (e instanceof ApiError && e.status === 400) setHidden(true);
        else toast({ tone: "error", title: "Couldn't load your email settings", description: errorMessage(e) });
      });
  }, [toast]);

  async function change(subscribed: boolean) {
    setBusy(true);
    try {
      setLink(await api.setMyNewsletter(subscribed));
      toast({ tone: "success", title: subscribed ? "You'll get the Caegis weekly" : "Unsubscribed from the Caegis weekly" });
    } catch (e) {
      toast({ tone: "error", title: "Not saved", description: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  }

  if (hidden) return null;
  return (
    <Section title="Email" description="Emails about your account, sign-in and payments always come. This one is up to you.">
      {!link ? (
        <Skeleton className="h-12 w-full" />
      ) : (
        <div className="flex items-start justify-between gap-4">
          <div>
            <div className="text-[13px] font-medium text-ink">The Caegis weekly</div>
            <p className="mt-0.5 text-[12px] text-ink-3">
              Each week’s new articles on ad rules for creators, for your audience markets. Sent to {link.email}.
            </p>
          </div>
          <Switch label="The Caegis weekly newsletter" checked={link.subscribed} onCheckedChange={(v) => void change(v)} disabled={busy} />
        </div>
      )}
    </Section>
  );
}
