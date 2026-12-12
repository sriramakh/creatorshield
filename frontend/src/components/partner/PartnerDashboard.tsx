"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  dayName,
  errorMessage,
  formatMoney,
  formatMoneyList,
  monthName,
  partnerApi,
  pct,
  type PartnerDashboard as Data,
  type PartnerReferral,
  type PartnerStatementRow,
  type PayoutDetails,
  type ReferralStatus,
} from "@/lib/partner";
import { BrandMark } from "../shell/BrandMark";
import { Badge, Button, Callout, CopyButton, Field, Input, Progress, Section, Select, Skeleton, StatTile, Textarea } from "../ui";
import type { BadgeTone } from "../ui";

const STATUS: Record<ReferralStatus, [string, BadgeTone]> = {
  trial: ["Free trial", "info"],
  signed_up: ["Signed up", "neutral"],
  paying: ["Paying", "success"],
  cancelling: ["Cancelling", "medium"],
  payment_due: ["Payment due", "medium"],
  ended: ["Ended", "neutral"],
  suspended: ["Suspended", "critical"],
  closed: ["Closed", "neutral"],
};

const STATEMENT: Record<PartnerStatementRow["status"], [string, BadgeTone]> = {
  due: ["Scheduled", "info"],
  paid: ["Paid", "success"],
  carried: ["Below minimum", "neutral"],
  rolled: ["Carried forward", "neutral"],
};

const SOURCE: Record<PartnerReferral["source"], string> = {
  link: "Your link",
  code: "Your code",
  checkout: "Checkout",
  signin: "Your link",
  admin: "Added by Caegis",
};

const METHODS: [string, string][] = [
  ["bank_transfer", "Bank transfer"],
  ["upi", "UPI (India)"],
  ["wise", "Wise"],
  ["paypal", "PayPal"],
  ["other", "Other"],
];

export function PartnerDashboard() {
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    partnerApi
      .me()
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e: unknown) => {
        if (e instanceof Error && "status" in e && (e as { status: number }).status === 401) {
          window.location.replace("/partner/login");
          return;
        }
        setError(errorMessage(e));
      });
  }, []);
  useEffect(load, [load]);

  async function signOut() {
    await partnerApi.logout().catch(() => {});
    window.location.replace("/partner/login");
  }

  return (
    <div className="min-h-dvh bg-canvas">
      <header className="border-b border-line bg-surface">
        <div className="mx-auto flex h-14 max-w-[1100px] items-center justify-between gap-4 px-4">
          <div className="flex items-center gap-3">
            <BrandMark />
            <span className="hidden text-[12px] font-medium tracking-[0.14em] text-ink-3 uppercase sm:inline">Caegis Club</span>
          </div>
          <div className="flex items-center gap-3 text-sm">
            {data && <span className="hidden text-ink-2 md:inline">{data.partner.email}</span>}
            <Button size="sm" variant="ghost" onClick={() => void signOut()}>
              Sign out
            </Button>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-[1100px] space-y-6 px-4 py-8">
        {error && (
          <Callout tone="danger" action={<Button size="sm" onClick={load}>Try again</Button>}>
            {error}
          </Callout>
        )}
        {!data && !error && (
          <div className="space-y-4">
            <Skeleton className="h-28" />
            <Skeleton className="h-40" />
          </div>
        )}
        {data && <Body data={data} reload={load} />}
      </main>
    </div>
  );
}

function Body({ data, reload }: { data: Data; reload: () => void }) {
  const { stats, tier } = data;
  const first = (data.partner.name || "").split(" ")[0];
  const progress = tier.next ? Math.min(100, Math.round((stats.paying_this_month / tier.next.at) * 100)) : 100;
  return (
    <>
      <div>
        <h1 className="text-2xl font-semibold text-ink">{first ? `Welcome, ${first}` : "Your partner dashboard"}</h1>
        <p className="mt-1 text-sm text-ink-2">
          Share your link or code. Every account that starts through it is credited to you, and you earn a share of what it pays.
        </p>
      </div>

      {!data.payout.complete && (
        <Callout tone="info" title="Add your payout details">
          We need them before your first payout. Scroll down to <a href="#payout" className="font-medium text-accent hover:underline">Payout details</a>.
        </Callout>
      )}

      <Section title="Your link and code">
        <div className="grid gap-4 md:grid-cols-[2fr_1fr]">
          <div>
            <div className="text-[12px] font-medium text-ink-3">Referral link</div>
            <div className="mt-1 flex items-center gap-2 rounded-[6px] border border-line bg-surface-2 px-3 py-2">
              <code className="min-w-0 flex-1 truncate font-mono text-sm text-ink">{data.link}</code>
              <CopyButton value={data.link} label="Copy link" />
            </div>
            <p className="mt-2 text-[13px] text-ink-3">
              Anyone who follows it is remembered for {data.terms.cookie_days} days. If they follow another partner&apos;s link later, that one counts.
            </p>
          </div>
          <CodeBox data={data} reload={reload} />
        </div>
      </Section>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile label="Link visits (30 days)" value={stats.clicks_30d.toLocaleString()} hint={`${stats.clicks_total.toLocaleString()} in total`} />
        <StatTile label="Sign-ups" value={stats.signups.toLocaleString()} hint={`${stats.trials} on a free trial`} />
        <StatTile label="Paying accounts" value={stats.paying.toLocaleString()} hint={`${stats.paying_this_month} count toward this month's tier`} />
        <StatTile label="This month so far" value={formatMoneyList(data.this_month, "—")} hint="Estimate. Final on your monthly statement." />
      </div>

      <Section
        title={`${tier.name}: ${pct(tier.rate_bps)}`}
        description={`Your rate for accounts in their first ${data.terms.first_months} months. After that, each account earns ${pct(data.terms.tail_bps)} for as long as it pays. Agency plans earn ${pct(data.terms.agency_bps)}.`}
      >
        {tier.next ? (
          <div className="space-y-2">
            <Progress value={progress} label={`${stats.paying_this_month} of ${tier.next.at} paying accounts`} />
            <p className="text-sm text-ink-2">
              {tier.next.remaining} more paying account{tier.next.remaining === 1 ? "" : "s"} this month to reach {tier.next.name} ({pct(tier.next.rate_bps)}).
            </p>
          </div>
        ) : (
          <p className="text-sm text-ink-2">You&apos;re on our top tier. Thank you.</p>
        )}
        <ul className="mt-4 grid gap-2 text-sm sm:grid-cols-3">
          {data.terms.tiers.map((t) => (
            <li key={t.name} className={`rounded-[8px] border px-3 py-2 ${t.name === tier.name ? "border-accent bg-surface-2" : "border-line"}`}>
              <div className="font-medium text-ink">
                {t.name} · {pct(t.rate_bps)}
              </div>
              <div className="text-[12px] text-ink-3">from {t.at} paying account{t.at === 1 ? "" : "s"}</div>
            </li>
          ))}
        </ul>
      </Section>

      <Section title="Accounts you referred" description="Emails are partly hidden to protect the creators' privacy.">
        {data.referrals.length === 0 ? (
          <p className="text-sm text-ink-3">No sign-ups yet. Share your link to get started.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead className="text-[12px] text-ink-3">
                <tr className="border-b border-line">
                  <th className="py-2 pr-3 font-medium">Account</th>
                  <th className="py-2 pr-3 font-medium">Signed up</th>
                  <th className="py-2 pr-3 font-medium">Via</th>
                  <th className="py-2 pr-3 font-medium">Status</th>
                  <th className="py-2 pr-3 font-medium">First payment</th>
                  <th className="py-2 text-right font-medium">You&apos;ve earned</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {data.referrals.map((r) => (
                  <tr key={r.id}>
                    <td className="py-2 pr-3">
                      <div className="font-medium text-ink">{r.email}</div>
                      <div className="text-[12px] text-ink-3">{r.agency ? "Agency plan" : r.plan}</div>
                    </td>
                    <td className="py-2 pr-3 text-ink-2">{dayName(r.signed_up)}</td>
                    <td className="py-2 pr-3 text-ink-2">{SOURCE[r.source]}</td>
                    <td className="py-2 pr-3">
                      <Badge tone={STATUS[r.status][1]}>{STATUS[r.status][0]}</Badge>
                    </td>
                    <td className="py-2 pr-3 text-ink-2">{dayName(r.first_paid_at)}</td>
                    <td className="py-2 text-right text-ink">{formatMoneyList(r.earned)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <Section
        title="Monthly statements"
        description={`Each month closes automatically. Payouts are made about ${data.terms.payout_delay_days} days after the month ends, once your balance reaches ${formatMoneyList(data.terms.min_payout, "the minimum").replaceAll(" + ", " / ")}.`}
      >
        {data.carried.length > 0 && (
          <p className="mb-3 text-sm text-ink-2">Carried forward (below the minimum so far): {formatMoneyList(data.carried)}</p>
        )}
        {data.statements.length === 0 ? (
          <p className="text-sm text-ink-3">Your first statement appears after the first month in which a referred account pays.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead className="text-[12px] text-ink-3">
                <tr className="border-b border-line">
                  <th className="py-2 pr-3 font-medium">Month</th>
                  <th className="py-2 pr-3 font-medium">Paying accounts</th>
                  <th className="py-2 pr-3 font-medium">Commission</th>
                  <th className="py-2 pr-3 font-medium">Payable</th>
                  <th className="py-2 font-medium">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {data.statements.map((s) => (
                  <tr key={s.id}>
                    <td className="py-2 pr-3 font-medium text-ink">{monthName(s.month)}</td>
                    <td className="py-2 pr-3 text-ink-2">
                      {s.paying_accounts}
                      {s.tier_bps ? ` · ${pct(s.tier_bps)}` : ""}
                    </td>
                    <td className="py-2 pr-3 text-ink-2">{formatMoney(s.earned_minor, s.currency)}</td>
                    <td className="py-2 pr-3 text-ink">
                      {formatMoney(s.total_minor, s.currency)}
                      {s.carried_in_minor ? <span className="block text-[12px] text-ink-3">incl. {formatMoney(s.carried_in_minor, s.currency)} carried</span> : null}
                    </td>
                    <td className="py-2">
                      <Badge tone={STATEMENT[s.status][1]}>{STATEMENT[s.status][0]}</Badge>
                      <span className="block text-[12px] text-ink-3">
                        {s.status === "due" && `By ${dayName(s.due_on)}`}
                        {s.status === "paid" && `${dayName(s.paid_at)}${s.paid_reference ? ` · ${s.paid_reference}` : ""}`}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>

      <PayoutForm initial={data.payout} country={data.partner.country} />

      <p className="pb-4 text-center text-[13px] text-ink-3">
        Remember to label your posts as paid partnerships (for example #ad).{" "}
        <a href="https://caegis.club/partners#rules" className="text-accent hover:underline">
          Partner rules
        </a>{" "}
        · Questions? <a href="mailto:hello@caegis.club" className="text-accent hover:underline">hello@caegis.club</a>
      </p>
    </>
  );
}

function CodeBox({ data, reload }: { data: Data; reload: () => void }) {
  const [editing, setEditing] = useState(false);
  const [code, setCode] = useState(data.partner.code);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await partnerApi.changeCode(code);
      setEditing(false);
      reload();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="text-[12px] font-medium text-ink-3">Code to type at sign-up</div>
      {editing ? (
        <form onSubmit={save} className="mt-1 flex gap-2">
          <Input value={code} onChange={(e) => setCode(e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ""))} maxLength={20} aria-label="New code" />
          <Button type="submit" size="md" variant="primary" loading={busy}>
            Save
          </Button>
        </form>
      ) : (
        <div className="mt-1 flex items-center gap-2 rounded-[6px] border border-line bg-surface-2 px-3 py-2">
          <code className="flex-1 font-mono text-sm font-semibold tracking-wide text-ink">{data.partner.code}</code>
          <CopyButton value={data.partner.code} label="Copy code" />
        </div>
      )}
      {error && <p className="mt-1 text-[13px] text-critical-fg">{error}</p>}
      {data.partner.code_editable && !editing && (
        <button type="button" className="mt-2 text-[13px] text-accent hover:underline" onClick={() => setEditing(true)}>
          Choose your own code
        </button>
      )}
    </div>
  );
}

function PayoutForm({ initial, country }: { initial: PayoutDetails & { complete: boolean }; country: string }) {
  const [form, setForm] = useState<PayoutDetails>({
    name: initial.name,
    method: initial.method || (country === "IN" ? "bank_transfer" : "wise"),
    details: initial.details,
    tax_id: initial.tax_id,
  });
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ tone: "success" | "danger"; text: string } | null>(null);

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      await partnerApi.savePayout(form);
      setMessage({ tone: "success", text: "Saved. We'll use these details for your next payout." });
    } catch (err) {
      setMessage({ tone: "danger", text: errorMessage(err) });
    } finally {
      setBusy(false);
    }
  }

  const detailsHint =
    form.method === "bank_transfer"
      ? country === "IN"
        ? "Account number, IFSC and bank name"
        : "Account number and sort code, or IBAN and SWIFT"
      : form.method === "upi"
        ? "Your UPI ID"
        : "The email or account to pay";

  return (
    <div id="payout">
      <Section title="Payout details" description="Stored encrypted and used only to pay you. Payouts are made by hand, so double-check them.">
        <form onSubmit={save} className="grid gap-3 md:grid-cols-2">
          <Field label="Name on the account" required>
            {(p) => <Input {...p} required maxLength={200} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />}
          </Field>
          <Field label="How should we pay you?" required>
            {(p) => (
              <Select {...p} value={form.method} onChange={(e) => setForm({ ...form, method: e.target.value })}>
                {METHODS.map(([v, l]) => (
                  <option key={v} value={v}>
                    {l}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Payment details" hint={detailsHint} required className="md:col-span-2">
            {(p) => <Textarea {...p} rows={2} required maxLength={1000} value={form.details} onChange={(e) => setForm({ ...form, details: e.target.value })} />}
          </Field>
          <Field label={country === "IN" ? "PAN" : "Tax ID (optional)"} hint={country === "IN" ? "Needed for TDS" : "If you have one for business income"}>
            {(p) => <Input {...p} maxLength={100} value={form.tax_id} onChange={(e) => setForm({ ...form, tax_id: e.target.value })} />}
          </Field>
          <div className="flex items-end">
            <Button type="submit" variant="primary" loading={busy}>
              Save payout details
            </Button>
          </div>
          {message && (
            <Callout tone={message.tone} className="md:col-span-2">
              {message.text}
            </Callout>
          )}
        </form>
      </Section>
    </div>
  );
}
