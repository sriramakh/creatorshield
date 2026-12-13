"use client";

import { useCallback, useEffect, useState } from "react";
import { api, errorMessage, type AdminNewsletter as Data, type NewsletterIssueRow } from "@/lib/api";
import { shortDate } from "@/lib/account";
import { Badge, Button, Callout, ErrorNotice, Field, Input, Section, Skeleton, Switch, Textarea, useToast } from "./ui";

const STATUS: Record<NewsletterIssueRow["status"], { label: string; tone: "success" | "medium" | "neutral" | "info" }> = {
  draft: { label: "scheduled", tone: "info" },
  sending: { label: "sending", tone: "medium" },
  sent: { label: "sent", tone: "success" },
  skipped: { label: "skipped", tone: "neutral" },
};

function when(iso: string, timezone: string): string {
  return new Intl.DateTimeFormat("en-GB", { weekday: "long", day: "numeric", month: "long", hour: "numeric", minute: "2-digit", timeZone: timezone }).format(
    new Date(iso),
  );
}

/** Administrators: the weekly newsletter's on/off switch, the coming issue, a test send and past issues. */
export function AdminNewsletter() {
  const toast = useToast();
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [draft, setDraft] = useState({ subject: "", note: "" });
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .adminNewsletter()
      .then((d) => {
        setData(d);
        setDraft({ subject: d.upcoming.subject, note: d.upcoming.note });
        setError(null);
      })
      .catch((e: unknown) => setError(errorMessage(e)));
  }, []);
  useEffect(load, [load]);

  async function run(key: string, action: () => Promise<unknown>, done: string) {
    setBusy(key);
    try {
      await action();
      toast({ tone: "success", title: done });
      load();
    } catch (e) {
      toast({ tone: "error", title: errorMessage(e) });
    } finally {
      setBusy(null);
    }
  }

  if (error) return <ErrorNotice title="The newsletter didn't load" message={error} onRetry={load} />;
  if (!data) return <Skeleton className="h-48 w-full" />;

  const up = data.upcoming;
  const tz = data.schedule.timezone;
  const editable = up.status === "draft" || up.status === "skipped";
  const dirty = draft.subject !== up.subject || draft.note !== up.note;
  const save = (skip: boolean) =>
    run(skip ? "skip" : up.status === "skipped" ? "unskip" : "save", () => api.adminNewsletterUpcoming({ ...draft, skip }), skip ? "This week's issue is skipped" : "Saved");

  return (
    <div className="space-y-6">
      <Section
        title="Weekly newsletter"
        description={`Every ${data.schedule.weekday} at ${data.schedule.hour}:00 (${tz}): the week's new caegis.club articles, to everyone with an account who hasn't unsubscribed.`}
        actions={
          <div className="flex items-center gap-2 text-[13px]">
            <span className="text-ink-2">{data.enabled ? "On" : "Off"}</span>
            <Switch
              label="Send the weekly newsletter"
              checked={data.enabled}
              disabled={busy === "switch"}
              onCheckedChange={(v) => void run("switch", () => api.adminNewsletterSwitch(v), v ? "The newsletter is on" : "The newsletter is off")}
            />
          </div>
        }
      >
        <div className="space-y-4">
          <dl className="grid gap-x-6 gap-y-2 text-[13px] sm:grid-cols-3">
            <div>
              <dt className="text-ink-3">Subscribed</dt>
              <dd className="mt-0.5 font-medium text-ink">{data.subscribed}</dd>
            </div>
            <div>
              <dt className="text-ink-3">Unsubscribed</dt>
              <dd className="mt-0.5 font-medium text-ink">{data.unsubscribed}</dd>
            </div>
            <div>
              <dt className="text-ink-3">{data.enabled ? "Next issue" : "Next issue, if switched on"}</dt>
              <dd className="mt-0.5 font-medium text-ink">{when(up.send_at, tz)}</dd>
            </div>
          </dl>
          {!data.enabled && (
            <>
              <div className="flex items-center justify-between gap-4 rounded-[8px] border border-line px-3 py-2.5 text-[13px]">
                <span>
                  <span className="font-medium text-ink">Switch on when the first customer signs up</span>
                  <span className="mt-0.5 block text-ink-3">
                    {data.auto_after
                      ? `Waiting: the first account created after ${when(data.auto_after, tz)}, other than your own or a pilot, turns it on. You get an email when it does.`
                      : "The newsletter stays off until you switch it on."}
                  </span>
                </span>
                <Switch
                  label="Switch on when the first customer signs up"
                  checked={data.auto_after !== null}
                  disabled={busy === "auto"}
                  onCheckedChange={(v) =>
                    void run("auto", () => api.adminNewsletterSwitch(false, v), v ? "It will switch on for the first customer" : "It stays off")
                  }
                />
              </div>
              <Callout tone="info">
                Off: nothing is sent. Send yourself a test first, then switch it on. {data.changed_by && `Last changed by ${data.changed_by}.`}
              </Callout>
            </>
          )}
          {data.enabled && data.changed_by.startsWith("automatic") && data.changed_at && (
            <Callout tone="info">Switched itself on {when(data.changed_at, tz)}, when the first customer signed up.</Callout>
          )}
          {!data.email_configured && <Callout tone="warning">Email sending isn’t configured on this server, so nothing can go out.</Callout>}
          {!data.postal_address && (
            <Callout tone="warning">
              No postal address in the footer. US law (CAN-SPAM) asks marketing email to carry one: set NEWSLETTER_POSTAL_ADDRESS in the app’s environment.
            </Callout>
          )}
        </div>
      </Section>

      <Section
        title={`Issue for ${when(up.send_at, tz)}`}
        description="Built from the articles published in the seven days before it goes out. Each reader gets the articles for their audience markets; anyone with none that week is skipped, unless you add a note."
        actions={<Badge tone={STATUS[up.status].tone}>{STATUS[up.status].label}</Badge>}
      >
        <div className="space-y-4">
          {up.detail && <Callout tone="warning">{up.detail}</Callout>}
          {up.status === "sending" && <Callout tone="info">Going out now: {up.sent} sent so far.</Callout>}
          <Field label="Subject" hint={`Empty: “${up.default_subject}”`}>
            {(p) => <Input {...p} value={draft.subject} maxLength={200} disabled={!editable} onChange={(e) => setDraft({ ...draft, subject: e.target.value })} />}
          </Field>
          <Field label="Note from you (optional)" hint="Shown above the articles. Separate paragraphs with a blank line.">
            {(p) => <Textarea {...p} rows={4} value={draft.note} maxLength={4000} disabled={!editable} onChange={(e) => setDraft({ ...draft, note: e.target.value })} />}
          </Field>
          <div className="flex flex-wrap gap-2">
            <Button variant="primary" disabled={!editable || !dirty} loading={busy === "save"} onClick={() => void save(up.status === "skipped")}>
              Save
            </Button>
            <Button
              variant="secondary"
              loading={busy === "test"}
              onClick={() => void run("test", async () => (await api.adminNewsletterTest()).sent_to, "Test sent to your inbox")}
            >
              Send me a test
            </Button>
            {up.status === "draft" && (
              <Button variant="ghost" loading={busy === "skip"} onClick={() => void save(true)}>
                Skip this week
              </Button>
            )}
            {up.status === "skipped" && (
              <Button variant="ghost" loading={busy === "unskip"} onClick={() => void save(false)}>
                Send this week after all
              </Button>
            )}
          </div>

          <div>
            <div className="mb-2 text-[13px] font-medium text-ink">Articles so far ({up.articles.length})</div>
            {up.articles.length === 0 ? (
              <p className="text-[13px] text-ink-3">No new articles yet this week.</p>
            ) : (
              <ul className="divide-y divide-line text-[13px]">
                {up.articles.map((a) => (
                  <li key={a.url} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-2">
                    <span className="text-ink-3">{a.published}</span>
                    <Badge tone="neutral">{a.market === "in" ? "India" : "US/UK"}</Badge>
                    <a className="font-medium text-ink hover:underline" href={a.url} target="_blank" rel="noreferrer">
                      {a.title}
                    </a>
                  </li>
                ))}
              </ul>
            )}
          </div>

          {up.preview_html && (
            <details className="rounded-[8px] border border-line">
              <summary className="cursor-pointer px-3 py-2 text-[13px] font-medium text-ink">Preview: {up.preview_subject}</summary>
              <iframe title="Newsletter preview" sandbox="" srcDoc={up.preview_html} className="h-[640px] w-full rounded-b-[8px] bg-white" />
            </details>
          )}
        </div>
      </Section>

      {data.issues.length > 0 && (
        <Section title="Past issues">
          <ul className="divide-y divide-line text-[13px]">
            {data.issues.map((i) => (
              <li key={i.week} className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-2">
                <span className="text-ink-3">{i.week}</span>
                <Badge tone={STATUS[i.status].tone}>{STATUS[i.status].label}</Badge>
                <span className="font-medium text-ink">{i.subject || "—"}</span>
                <span className="text-ink-2">
                  {i.status === "skipped" ? i.detail : `${i.sent} sent${i.failed ? `, ${i.failed} failed` : ""}${i.finished_at ? ` · ${shortDate(i.finished_at)}` : ""}`}
                </span>
              </li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  );
}
