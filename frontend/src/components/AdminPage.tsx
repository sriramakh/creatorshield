"use client";

import { ChartColumn } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, errorMessage, type AdminAccount, type AdminActivity } from "@/lib/api";
import { shortDate, useAccount } from "@/lib/account";
import { AdminNewsletter } from "./AdminNewsletter";
import { AdminPartners } from "./AdminPartners";
import { PageContainer } from "./shell/AppShell";
import { Badge, Button, ButtonLink, Callout, Checkbox, DataTable, ErrorNotice, Field, Input, PageHeader, Section, useToast, type Column } from "./ui";

const STATUS_TONE: Record<string, "success" | "medium" | "critical" | "neutral"> = {
  active: "success",
  past_due: "medium",
  halted: "critical",
  cancelled: "neutral",
  completed: "neutral",
  suspended: "critical",
};

function who(a: AdminAccount): string {
  return a.users.map((u) => u.email).join(", ") || a.name || "—";
}

/** Administrators only: every account, its plan and usage, payments and the emails sent. */
export function AdminPage() {
  const { me, loaded } = useAccount();
  const toast = useToast();
  const [accounts, setAccounts] = useState<AdminAccount[] | null>(null);
  const [activity, setActivity] = useState<AdminActivity | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [form, setForm] = useState({ email: "", limit: "100", days: "30", invite: true });
  const [creating, setCreating] = useState(false);

  const load = useCallback(() => {
    Promise.all([api.adminAccounts(), api.adminActivity()])
      .then(([a, b]) => {
        setAccounts(a);
        setActivity(b);
        setError(null);
      })
      .catch((e: unknown) => setError(errorMessage(e)));
  }, []);
  useEffect(() => {
    if (me?.is_admin) load();
  }, [me?.is_admin, load]);

  async function change(a: AdminAccount, body: Parameters<typeof api.adminUpdateAccount>[1], done: string) {
    setBusyId(a.id);
    try {
      await api.adminUpdateAccount(a.id, body);
      toast({ title: done, tone: "success" });
      load();
    } catch (e) {
      toast({ title: errorMessage(e), tone: "error" });
    } finally {
      setBusyId(null);
    }
  }

  async function sendLink(a: AdminAccount) {
    try {
      const r = await api.adminSendLink(a.id);
      toast({ title: `Sign-in link sent to ${r.sent === 1 ? who(a) : `${r.sent} people`}`, tone: "success" });
      load();
    } catch (e) {
      toast({ title: errorMessage(e), tone: "error" });
    }
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    setCreating(true);
    try {
      await api.adminCreateAccount({
        email: form.email.trim(),
        review_limit: form.limit ? Number(form.limit) : null,
        days: form.days ? Number(form.days) : null,
        send_invite: form.invite,
      });
      toast({ title: `Account created for ${form.email.trim()}`, tone: "success" });
      setForm({ ...form, email: "" });
      load();
    } catch (err) {
      toast({ title: errorMessage(err), tone: "error" });
    } finally {
      setCreating(false);
    }
  }

  if (loaded && !me?.is_admin) {
    return (
      <PageContainer>
        <PageHeader title="Accounts" />
        <Callout tone="danger">Only administrators can open this page.</Callout>
      </PageContainer>
    );
  }

  const columns: Column<AdminAccount>[] = [
    {
      key: "who",
      header: "Account",
      primary: true,
      sortValue: (a) => who(a),
      cell: (a) => (
        <div className="min-w-0">
          <div className="truncate font-medium text-ink">{who(a)}</div>
          <div className="text-[12px] text-ink-3">
            {a.plan_label} · since {shortDate(a.created_at)}
          </div>
        </div>
      ),
    },
    {
      key: "status",
      header: "Status",
      sortValue: (a) => a.status,
      cell: (a) => <Badge tone={STATUS_TONE[a.status] ?? "neutral"}>{a.status.replace("_", " ")}</Badge>,
    },
    {
      key: "usage",
      header: "This cycle",
      sortValue: (a) => a.usage.used,
      cell: (a) => (a.usage.limit === null ? `${a.usage.used} reviews` : `${a.usage.used} / ${a.usage.limit}`),
    },
    { key: "until", header: "Access until", sortValue: (a) => a.paid_until ?? "9999", cell: (a) => (a.paid_until ? shortDate(a.paid_until) : "No end") },
    { key: "login", header: "Last sign-in", sortValue: (a) => a.last_login_at ?? "", cell: (a) => (a.last_login_at ? shortDate(a.last_login_at) : "—") },
    {
      key: "actions",
      header: <span className="sr-only">Actions</span>,
      align: "right",
      cell: (a) =>
        a.plan === "pilot" ? null : (
          <div className="flex justify-end gap-1">
            <Button size="sm" variant="ghost" onClick={() => void sendLink(a)}>
              Send sign-in link
            </Button>
            <Button size="sm" variant="ghost" loading={busyId === a.id} onClick={() => void change(a, { extend_days: 30 }, "Extended by 30 days")}>
              +30 days
            </Button>
            {a.status === "suspended" ? (
              <Button size="sm" variant="secondary" onClick={() => void change(a, { status: "active" }, "Reactivated")}>
                Reactivate
              </Button>
            ) : (
              <Button size="sm" variant="ghost" onClick={() => void change(a, { status: "suspended" }, "Suspended and signed out")}>
                Suspend
              </Button>
            )}
          </div>
        ),
    },
  ];

  return (
    <PageContainer>
      <PageHeader
        title="Accounts"
        description="Every workspace, its plan and usage. Payments create and renew accounts automatically."
        actions={
          <ButtonLink href="/admin/usage" size="sm" variant="secondary" leadingIcon={<ChartColumn />}>
            Usage and costs
          </ButtonLink>
        }
      />
      {error && <ErrorNotice title="Accounts didn't load" message={error} onRetry={load} />}
      <div className="space-y-6">
        <DataTable
          caption="Accounts"
          columns={columns}
          rows={accounts}
          rowKey={(a) => a.id}
          loading={!accounts && !error}
          empty="No accounts yet."
          card={(a) => (
            <div className="space-y-1 text-sm">
              <div className="font-medium">{who(a)}</div>
              <div className="text-ink-2">
                {a.plan_label} · {a.status} · {a.usage.limit === null ? `${a.usage.used} reviews` : `${a.usage.used}/${a.usage.limit}`}
              </div>
            </div>
          )}
        />

        <Section title="Add an account" description="A complimentary or invoiced account, without a Razorpay payment.">
          <form onSubmit={create} className="grid gap-3 sm:grid-cols-[2fr_1fr_1fr_auto] sm:items-end">
            <Field label="Email">
              {(p) => <Input {...p} type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} />}
            </Field>
            <Field label="Reviews a month" hint="Empty: no limit">
              {(p) => <Input {...p} inputMode="numeric" value={form.limit} onChange={(e) => setForm({ ...form, limit: e.target.value.replace(/\D/g, "") })} />}
            </Field>
            <Field label="Days of access" hint="Empty: no end">
              {(p) => <Input {...p} inputMode="numeric" value={form.days} onChange={(e) => setForm({ ...form, days: e.target.value.replace(/\D/g, "") })} />}
            </Field>
            <Button type="submit" variant="primary" loading={creating}>
              Create
            </Button>
            <Checkbox
              className="sm:col-span-4"
              label="Email them a sign-in link"
              checked={form.invite}
              onChange={(e) => setForm({ ...form, invite: e.target.checked })}
            />
          </form>
        </Section>

        <div className="pt-2">
          <h2 className="mb-3 text-lg font-semibold text-ink">Caegis Club partners</h2>
          <AdminPartners />
        </div>

        <div className="pt-2">
          <h2 className="mb-3 text-lg font-semibold text-ink">Newsletter</h2>
          <AdminNewsletter />
        </div>

        <Section title="Recent payments" description="Razorpay webhook deliveries and what each one did.">
          {activity && activity.billing_events.length === 0 && <p className="text-sm text-ink-3">No webhook deliveries yet.</p>}
          <ul className="divide-y divide-line text-sm">
            {activity?.billing_events.map((e) => (
              <li key={e.id} className="flex flex-wrap gap-x-3 gap-y-0.5 py-2">
                <span className="text-ink-3">{shortDate(e.received_at)}</span>
                <span className="font-medium">{e.event}</span>
                <span className="text-ink-2">{e.outcome || (e.processed ? "processed" : "not processed")}</span>
              </li>
            ))}
          </ul>
        </Section>

        <Section title="Emails" description="Sign-in links, welcome emails and alerts (contents are not stored).">
          {activity && activity.emails.length === 0 && <p className="text-sm text-ink-3">No emails yet.</p>}
          <ul className="divide-y divide-line text-sm">
            {activity?.emails.map((m, i) => (
              <li key={`${m.at}-${i}`} className="flex flex-wrap gap-x-3 gap-y-0.5 py-2">
                <span className="text-ink-3">{shortDate(m.at)}</span>
                <span className="font-medium">{m.kind}</span>
                <span className="text-ink-2">{m.to}</span>
                <Badge tone={m.status === "sent" ? "success" : m.status === "failed" ? "critical" : "neutral"}>{m.status}</Badge>
              </li>
            ))}
          </ul>
        </Section>
      </div>
    </PageContainer>
  );
}
