"use client";

import { CircleDollarSign, Film, HardDrive, MessageCircle, UserPlus, Users } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, type AccountUsage, type UsageActivity } from "@/lib/api";
import { useAccount } from "@/lib/account";
import { cn } from "@/lib/cn";
import { fmtBytes, fmtDate, fmtLength, STAGE_LABEL } from "@/lib/format";
import { usePolledResource } from "@/lib/usePolledResource";
import { useWorkspace } from "@/lib/workspace";
import { CostColumns, fmtCost } from "./charts/CostColumns";
import { PageContainer } from "./shell/AppShell";
import { Badge, Callout, DataTable, ErrorNotice, PageHeader, Section, SegmentedControl, Select, Skeleton, StatTile, VerdictBadge, type Column } from "./ui";

const REFRESH_MS = 10_000;
type Range = "1" | "7" | "30" | "90";
const PERIOD: Record<Range, string> = { "1": "today", "7": "in the last 7 days", "30": "in the last 30 days", "90": "in the last 90 days" };

const plural = (n: number, one: string) => `${n.toLocaleString()} ${one}${n === 1 ? "" : "s"}`;

function allowance(a: AccountUsage): string {
  const u = a.allowance;
  if (u.limit === null) return "No limit";
  return `${u.used} of ${u.limit}${u.trial ? " free" : ""}`;
}

const COLUMNS: Column<AccountUsage>[] = [
  {
    key: "who",
    header: "Account",
    primary: true,
    sortValue: (a) => a.who,
    cell: (a) => (
      <div className="min-w-0">
        <div className="truncate font-medium text-ink">{a.who}</div>
        <div className="text-[12px] text-ink-3">
          {a.plan_label} · joined {fmtDate(a.created_at)}
        </div>
      </div>
    ),
  },
  { key: "seen", header: "Last active", sortValue: (a) => a.last_seen_at ?? "", className: "whitespace-nowrap", cell: (a) => (a.last_seen_at ? fmtDate(a.last_seen_at) : "—") },
  { key: "reviews", header: "Reviews", align: "right", className: "tabular", sortValue: (a) => a.reviews, cell: (a) => a.reviews },
  { key: "questions", header: "Questions", align: "right", className: "tabular", sortValue: (a) => a.questions, cell: (a) => a.questions },
  { key: "plan", header: "Plan used", align: "right", className: "tabular whitespace-nowrap", sortValue: (a) => a.allowance.used, cell: allowance },
  {
    key: "cost",
    header: "Cost to you",
    align: "right",
    className: "tabular whitespace-nowrap",
    sortValue: (a) => a.cost_usd,
    cell: (a) => (
      <>
        <div className="font-medium text-ink">{fmtCost(a.cost_usd)}</div>
        {a.cost_per_review_usd !== null && <div className="text-[12px] text-ink-3">{fmtCost(a.cost_per_review_usd)} a review</div>}
      </>
    ),
  },
  {
    key: "storage",
    header: "Storage now",
    align: "right",
    className: "tabular whitespace-nowrap",
    sortValue: (a) => a.storage_bytes,
    cell: (a) => (
      <>
        <div className="font-medium text-ink">{fmtBytes(a.storage_bytes)}</div>
        {a.next_delete_at && <div className="text-[12px] text-ink-3">next deletion {fmtDate(a.next_delete_at)}</div>}
      </>
    ),
  },
];

function describe(e: UsageActivity): string {
  if (e.type === "signup") return "Signed up";
  return e.type === "questions" ? `Asked ${plural(e.count, "question")} about a video` : "Reviewed a video";
}

function Outcome({ e }: { e: UsageActivity }) {
  if (e.type !== "review") return null;
  if (e.status === null) return <Badge>Deleted</Badge>;
  if (e.status === "completed") return <VerdictBadge verdict={e.verdict} />;
  if (e.status === "failed") return <Badge tone="critical">Failed</Badge>;
  return <Badge tone="accent">{STAGE_LABEL[e.stage ?? ""] ?? "In progress"}</Badge>;
}

const ICON = { signup: UserPlus, review: Film, questions: MessageCircle };

/** Administrators only: what every account does, what it costs and stores. Refreshes by itself. */
export function AdminUsage() {
  const { me, loaded } = useAccount();
  if (loaded && !me?.is_admin) {
    return (
      <PageContainer>
        <PageHeader title="Usage and costs" />
        <Callout tone="danger">Only administrators can open this page.</Callout>
      </PageContainer>
    );
  }
  return me?.is_admin ? <UsageReport /> : null;
}

function UsageReport() {
  const { platformLabel } = useWorkspace();
  const [range, setRange] = useState<Range>("30");
  const [account, setAccount] = useState("");
  const { data, error, reload } = usePolledResource((signal) => api.adminUsage(Number(range), account, signal), {
    intervalMs: REFRESH_MS,
    shouldPoll: () => true,
  });
  const first = useRef(true);
  useEffect(() => {
    if (first.current) first.current = false;
    else reload(); // the period or account changed: don't wait for the next refresh
  }, [range, account, reload]);

  const stale = data !== null && data.days !== Number(range);
  const t = data?.totals;
  const disk = data?.disk;
  const period = PERIOD[range];

  return (
    <PageContainer className="space-y-6">
      <PageHeader
        title="Usage and costs"
        description={
          <>
            What each account does, what it costs you and what it stores.{" "}
            <span className="text-ink-3">
              {data && !error ? `Live: updated ${new Date(data.generated_at).toLocaleTimeString()}, refreshes every ${REFRESH_MS / 1000} seconds.` : "Loading…"}
            </span>
          </>
        }
        actions={
          <SegmentedControl
            label="Period"
            size="sm"
            value={range}
            onChange={setRange}
            options={[
              { value: "1", label: "Today" },
              { value: "7", label: "7 days" },
              { value: "30", label: "30 days" },
              { value: "90", label: "90 days" },
            ]}
          />
        }
      />
      {error && <ErrorNotice title={data ? "Not updating" : "Usage didn't load"} message={error.message} onRetry={reload} />}

      <div className={cn("space-y-6 transition-opacity duration-[180ms]", stale && "opacity-60")}>
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {t ? (
            <>
              <StatTile label="Cost to you" value={fmtCost(t.cost_usd)} icon={<CircleDollarSign />} hint={t.cost_per_review_usd !== null ? `${fmtCost(t.cost_per_review_usd)} a review on average` : period} />
              <StatTile label="Reviews" value={t.reviews.toLocaleString()} icon={<Film />} hint={`and ${plural(t.questions, "question")} to Ask Caegis`} />
              <StatTile label="New accounts" value={t.signups.toLocaleString()} icon={<Users />} hint={`${t.accounts.toLocaleString()} in total`} />
              <StatTile
                label="Storage now"
                value={fmtBytes(t.storage_bytes)}
                icon={<HardDrive />}
                hint={`${plural(t.videos, "video")}${disk ? ` · server disk ${Math.round((100 * disk.used_bytes) / disk.total_bytes)}% full` : ""}`}
              />
            </>
          ) : (
            [0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-[108px] rounded-[10px]" />)
          )}
        </div>
        {data && (
          <p className="-mt-3 text-[12px] text-ink-3">
            Cost is the AI bill, from the tokens each review and answer used at list prices. Transcription, on-screen text and storage run on your own
            server, so they add nothing per review. Videos are deleted {data.retention_hours} hours after upload.
            {t && t.unpriced_calls > 0 && ` ${plural(t.unpriced_calls, "AI call")} had no known price and ${t.unpriced_calls === 1 ? "is" : "are"} not included.`}
          </p>
        )}

        <Section title="Cost per day" description={`AI cost in US dollars, ${period}.`}>
          {data ? <CostColumns days={data.by_day} label={`Cost per day ${period}`} /> : <Skeleton className="h-56 w-full" />}
        </Section>

        <Section title="Accounts" description={`Reviews, questions and cost ${period}. Plan used and storage are as of now.`}>
          <DataTable
            caption="Usage by account"
            columns={COLUMNS}
            rows={data?.accounts ?? null}
            rowKey={(a) => a.id}
            loading={!data && !error}
            empty={<p className="text-sm text-ink-3">No accounts yet.</p>}
            card={(a) => (
              <div className="space-y-1 text-sm">
                <div className="truncate font-medium text-ink">{a.who}</div>
                <div className="text-ink-2">
                  {plural(a.reviews, "review")} · {plural(a.questions, "question")} · {fmtCost(a.cost_usd)} · {fmtBytes(a.storage_bytes)}
                </div>
                <div className="text-[12px] text-ink-3">
                  {a.plan_label}, {allowance(a)}
                  {a.last_seen_at && ` · last active ${fmtDate(a.last_seen_at)}`}
                </div>
              </div>
            )}
          />
        </Section>

        <Section
          title="Activity"
          description="Newest first. Shows what happened and its cost, never the customer's content."
          actions={
            <Select aria-label="Show activity for" value={account} onChange={(e) => setAccount(e.target.value)} className="w-56">
              <option value="">All accounts</option>
              {data?.accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.who}
                </option>
              ))}
            </Select>
          }
        >
          {!data ? (
            <Skeleton className="h-40 w-full" />
          ) : data.activity.length === 0 ? (
            <p className="text-sm text-ink-3">Nothing {period}.</p>
          ) : (
            <ul className="divide-y divide-line text-sm">
              {data.activity.map((e) => {
                const Icon = ICON[e.type];
                return (
                  <li key={`${e.type}-${e.account_id}-${e.at}`} className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
                    <Icon className="size-4 shrink-0 text-ink-3" strokeWidth={1.75} aria-hidden />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-ink">
                        {describe(e)}
                        <Outcome e={e} />
                      </div>
                      <div className="mt-0.5 text-[12px] break-words text-ink-3">
                        {[fmtDate(e.at), e.who, e.platform && platformLabel(e.platform), e.duration_seconds && fmtLength(e.duration_seconds)].filter(Boolean).join(" · ")}
                      </div>
                    </div>
                    <span className="tabular w-16 shrink-0 text-right text-ink-2">{e.cost_usd !== null ? fmtCost(e.cost_usd) : ""}</span>
                  </li>
                );
              })}
            </ul>
          )}
        </Section>
      </div>
    </PageContainer>
  );
}
