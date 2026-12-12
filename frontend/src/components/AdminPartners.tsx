"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { shortDate } from "@/lib/account";
import { errorMessage, formatMoney, partnerApi, pct, type AdminPartner, type AdminStatement } from "@/lib/partner";
import { Badge, Button, DataTable, ErrorNotice, Field, Input, Section, Select, useToast, type Column } from "./ui";

const METHOD: Record<string, string> = { bank_transfer: "Bank transfer", upi: "UPI", wise: "Wise", paypal: "PayPal", other: "Other" };

/** Administrators: Caegis Club partners, payouts to make, and manual credits for agency deals. */
export function AdminPartners() {
  const toast = useToast();
  const [partners, setPartners] = useState<AdminPartner[] | null>(null);
  const [statements, setStatements] = useState<AdminStatement[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refs, setRefs] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [credit, setCredit] = useState({ email: "", code: "" });
  const [manual, setManual] = useState({ email: "", currency: "INR", amount: "", date: new Date().toISOString().slice(0, 10), reference: "" });

  const load = useCallback(() => {
    partnerApi
      .adminPartners()
      .then((d) => {
        setPartners(d.partners);
        setStatements(d.statements);
        setError(null);
      })
      .catch((e: unknown) => setError(errorMessage(e)));
  }, []);
  useEffect(load, [load]);

  async function run(key: string, action: () => Promise<unknown>, done: string) {
    setBusy(key);
    try {
      await action();
      toast({ title: done, tone: "success" });
      load();
      return true;
    } catch (e) {
      toast({ title: errorMessage(e), tone: "error" });
      return false;
    } finally {
      setBusy(null);
    }
  }

  async function submitCredit(e: FormEvent) {
    e.preventDefault();
    if (await run("credit", () => partnerApi.adminCredit(credit.email.trim(), credit.code.trim()), "Account credited to the partner")) {
      setCredit({ email: "", code: "" });
    }
  }

  async function submitManual(e: FormEvent) {
    e.preventDefault();
    const ok = await run(
      "manual",
      () =>
        partnerApi.adminManualPayment({
          account_email: manual.email.trim(),
          currency: manual.currency,
          amount: Number(manual.amount),
          paid_on: manual.date,
          reference: manual.reference.trim(),
        }),
      "Payment recorded for commission",
    );
    if (ok) setManual({ ...manual, email: "", amount: "", reference: "" });
  }

  const due = statements?.filter((s) => s.status === "due") ?? null;
  const paid = statements?.filter((s) => s.status === "paid") ?? [];

  const partnerColumns: Column<AdminPartner>[] = [
    {
      key: "who",
      header: "Partner",
      primary: true,
      sortValue: (p) => p.name,
      cell: (p) => (
        <div className="min-w-0">
          <div className="truncate font-medium text-ink">
            {p.name || p.email} <span className="font-mono text-[12px] text-ink-3">{p.code}</span>
          </div>
          <div className="truncate text-[12px] text-ink-3">
            {p.email} · {p.company || "—"} · {p.country || "other"} · joined {shortDate(p.created_at)}
          </div>
        </div>
      ),
    },
    { key: "clicks", header: "Visits", align: "right", sortValue: (p) => p.clicks, cell: (p) => p.clicks.toLocaleString() },
    { key: "signups", header: "Sign-ups", align: "right", sortValue: (p) => p.signups, cell: (p) => p.signups },
    { key: "paid", header: "Paid accounts", align: "right", sortValue: (p) => p.paid_accounts, cell: (p) => p.paid_accounts },
    {
      key: "status",
      header: "Status",
      sortValue: (p) => p.status,
      cell: (p) => (
        <div className="flex flex-wrap gap-1">
          <Badge tone={p.status === "active" ? "success" : "critical"}>{p.status}</Badge>
          {!p.payout_complete && <Badge tone="neutral">no payout details</Badge>}
        </div>
      ),
    },
    {
      key: "actions",
      header: <span className="sr-only">Actions</span>,
      align: "right",
      cell: (p) =>
        p.status === "active" ? (
          <Button size="sm" variant="ghost" loading={busy === p.id} onClick={() => void run(p.id, () => partnerApi.adminSetStatus(p.id, "suspended"), "Partner suspended")}>
            Suspend
          </Button>
        ) : (
          <Button size="sm" variant="secondary" loading={busy === p.id} onClick={() => void run(p.id, () => partnerApi.adminSetStatus(p.id, "active"), "Partner reactivated")}>
            Reactivate
          </Button>
        ),
    },
  ];

  return (
    <div className="space-y-6">
      {error && <ErrorNotice title="Partners didn't load" message={error} onRetry={load} />}

      <Section
        title="Partner payouts to make"
        description="Statements close automatically when a month ends. Pay each one by its due date, then mark it paid: the partner gets an email."
      >
        {due && due.length === 0 && <p className="text-sm text-ink-3">Nothing to pay right now.</p>}
        <ul className="divide-y divide-line">
          {due?.map((s) => (
            <li key={s.id} className="grid gap-3 py-3 md:grid-cols-[1.4fr_1.6fr_auto] md:items-start">
              <div className="text-sm">
                <div className="font-medium text-ink">
                  {formatMoney(s.total_minor, s.currency)} · {s.partner?.name || s.partner?.email}
                </div>
                <div className="text-[12px] text-ink-3">
                  {s.month_label} · {s.paying_accounts} paying · {pct(s.tier_bps)} · due {shortDate(s.due_on)}
                </div>
              </div>
              <div className="text-[13px] text-ink-2">
                {s.payout?.details ? (
                  <>
                    <div className="font-medium text-ink">
                      {s.payout.name} · {METHOD[s.payout.method] ?? s.payout.method}
                    </div>
                    <div className="break-words whitespace-pre-line">{s.payout.details}</div>
                    {s.payout.tax_id && <div className="text-ink-3">Tax ID: {s.payout.tax_id}</div>}
                  </>
                ) : (
                  <Badge tone="medium">No payout details yet</Badge>
                )}
              </div>
              <form
                className="flex gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  void run(s.id, () => partnerApi.adminMarkPaid(s.id, refs[s.id] ?? ""), "Marked paid; partner notified");
                }}
              >
                <Input
                  aria-label="Transfer reference"
                  placeholder="Reference (UTR…)"
                  value={refs[s.id] ?? ""}
                  onChange={(e) => setRefs({ ...refs, [s.id]: e.target.value })}
                  className="w-40"
                />
                <Button type="submit" size="md" variant="primary" loading={busy === s.id}>
                  Mark paid
                </Button>
              </form>
            </li>
          ))}
        </ul>
        {paid.length > 0 && (
          <details className="mt-3 text-sm">
            <summary className="cursor-pointer text-ink-2">Paid ({paid.length})</summary>
            <ul className="mt-2 divide-y divide-line">
              {paid.map((s) => (
                <li key={s.id} className="flex flex-wrap gap-x-3 py-2">
                  <span className="text-ink-3">{shortDate(s.paid_at)}</span>
                  <span className="font-medium">{formatMoney(s.total_minor, s.currency)}</span>
                  <span className="text-ink-2">
                    {s.partner?.name || s.partner?.email} · {s.month_label}
                  </span>
                  {s.paid_reference && <span className="text-ink-3">{s.paid_reference}</span>}
                </li>
              ))}
            </ul>
          </details>
        )}
      </Section>

      <DataTable
        caption="Caegis Club partners"
        columns={partnerColumns}
        rows={partners}
        rowKey={(p) => p.id}
        loading={!partners && !error}
        empty="No partners yet. They sign up at app.caegis.club/partner/join."
        card={(p) => (
          <div className="space-y-1 text-sm">
            <div className="font-medium">
              {p.name || p.email} · {p.code}
            </div>
            <div className="text-ink-2">
              {p.signups} sign-ups · {p.paid_accounts} paid · {p.status}
            </div>
          </div>
        )}
      />

      <div className="grid gap-6 lg:grid-cols-2">
        <Section title="Credit an account to a partner" description="For deals a partner introduced without their link, such as an agency. Earlier payments are counted too.">
          <form onSubmit={submitCredit} className="grid gap-3 sm:grid-cols-[2fr_1fr_auto] sm:items-end">
            <Field label="Account email">
              {(p) => <Input {...p} type="email" required value={credit.email} onChange={(e) => setCredit({ ...credit, email: e.target.value })} />}
            </Field>
            <Field label="Partner code">
              {(p) => <Input {...p} required value={credit.code} onChange={(e) => setCredit({ ...credit, code: e.target.value.toUpperCase() })} />}
            </Field>
            <Button type="submit" variant="secondary" loading={busy === "credit"}>
              Credit
            </Button>
          </form>
        </Section>

        <Section title="Record an invoice payment" description="Agency invoices paid outside Razorpay or Paddle. Enter what we kept, after tax and fees.">
          <form onSubmit={submitManual} className="grid gap-3 sm:grid-cols-2 sm:items-end">
            <Field label="Account email" className="sm:col-span-2">
              {(p) => <Input {...p} type="email" required value={manual.email} onChange={(e) => setManual({ ...manual, email: e.target.value })} />}
            </Field>
            <Field label="Amount (net)">
              {(p) => (
                <div className="flex gap-2">
                  <Select aria-label="Currency" value={manual.currency} onChange={(e) => setManual({ ...manual, currency: e.target.value })} className="w-24">
                    <option>INR</option>
                    <option>USD</option>
                    <option>GBP</option>
                  </Select>
                  <Input {...p} inputMode="decimal" required value={manual.amount} onChange={(e) => setManual({ ...manual, amount: e.target.value.replace(/[^\d.]/g, "") })} />
                </div>
              )}
            </Field>
            <Field label="Paid on">
              {(p) => <Input {...p} type="date" required value={manual.date} onChange={(e) => setManual({ ...manual, date: e.target.value })} />}
            </Field>
            <Field label="Invoice number">
              {(p) => <Input {...p} required maxLength={80} value={manual.reference} onChange={(e) => setManual({ ...manual, reference: e.target.value })} />}
            </Field>
            <Button type="submit" variant="secondary" loading={busy === "manual"}>
              Record payment
            </Button>
          </form>
        </Section>
      </div>
    </div>
  );
}
