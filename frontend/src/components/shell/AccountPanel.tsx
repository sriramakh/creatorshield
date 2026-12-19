"use client";

import Link from "next/link";
import { ChartColumn, LogOut, ShieldCheck } from "lucide-react";
import { PLAN_LABELS } from "@/lib/api";
import { shortDate, signOut, useAccount } from "@/lib/account";
import { cn } from "@/lib/cn";
import { Button, Callout } from "../ui";

const PRICING_URL = "https://caegis.club/in/pricing";
const ADMIN_LINK = "inline-flex items-center gap-1 rounded-[6px] px-1.5 py-1 font-medium text-ink-2 hover:bg-surface-3 hover:text-ink";

/** Who is signed in, their plan and this cycle's usage; sign out; admin link. */
export function AccountPanel({ className }: { className?: string }) {
  const { me } = useAccount();
  if (!me || me.method === "local") return null;
  const u = me.usage;
  const pct = u.limit ? Math.min(100, Math.round((u.used / u.limit) * 100)) : 0;
  const who = me.user?.email ?? (me.method === "password" || me.method === "basic" ? "Pilot login" : "Signed in");
  return (
    <div className={cn("space-y-2 rounded-[8px] border border-line bg-surface-2 p-2.5 text-[12px] text-ink-2", className)}>
      <div className="min-w-0">
        <div className="truncate font-medium text-ink" title={who}>
          {who}
        </div>
        <div className="truncate">{PLAN_LABELS[me.workspace.plan] ?? me.workspace.plan}</div>
      </div>
      {u.limit !== null && (
        <div>
          <div className="flex justify-between gap-2">
            <span>
              {u.used} / {u.limit} {u.trial ? "free reviews" : "reviews"}
            </span>
            {u.trial ? (
              <a className="font-medium text-accent hover:underline" href={PRICING_URL}>
                Subscribe
              </a>
            ) : (
              <span className="text-ink-3">resets {new Date(u.cycle_end).toLocaleDateString(undefined, { day: "numeric", month: "short" })}</span>
            )}
          </div>
          <div
            className="mt-1 h-1.5 overflow-hidden rounded-full bg-surface-3"
            role="meter"
            aria-label="Reviews used this cycle"
            aria-valuemin={0}
            aria-valuemax={u.limit}
            aria-valuenow={u.used}
          >
            <div
              className={cn("h-full rounded-full", pct >= 100 ? "bg-critical-fg" : pct >= 80 ? "bg-medium-fg" : "bg-accent")}
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>
      )}
      <div className="flex flex-wrap items-center gap-1">
        {me.is_admin && (
          <>
            <Link href="/admin" className={ADMIN_LINK}>
              <ShieldCheck className="size-3.5" aria-hidden /> Accounts
            </Link>
            <Link href="/admin/usage" className={ADMIN_LINK}>
              <ChartColumn className="size-3.5" aria-hidden /> Usage
            </Link>
          </>
        )}
        <Button size="sm" variant="ghost" leadingIcon={<LogOut />} onClick={() => void signOut()} className="ml-auto">
          Sign out
        </Button>
      </div>
    </div>
  );
}

/** Page-top notice when the plan has ended or this cycle's reviews are (nearly) used up. */
export function AccountNotice() {
  const { me } = useAccount();
  if (!me || me.method === "local") return null;
  const u = me.usage;
  if (!u.open) {
    return (
      <Callout
        tone="danger"
        className="mb-6"
        title={me.workspace.status === "suspended" ? "This account is suspended" : "Your plan has ended"}
        action={
          me.workspace.status === "suspended" ? undefined : (
            <a className="text-sm font-medium text-accent hover:underline" href={PRICING_URL}>
              Renew
            </a>
          )
        }
      >
        {me.workspace.status === "suspended"
          ? "New reviews are paused. Email hello@caegis.club for help."
          : "New reviews are paused until you renew. Your existing reviews stay available until they expire."}
      </Callout>
    );
  }
  if (u.limit === null) return null;
  if (u.trial) {
    const left = Math.max(0, u.limit - u.used);
    const subscribe = (
      <a className="text-sm font-medium text-accent hover:underline" href={PRICING_URL}>
        See plans
      </a>
    );
    return left === 0 ? (
      <Callout tone="danger" className="mb-6" title="You've used your free reviews" action={subscribe}>
        Subscribe with {me.user?.email ?? "this email"} to keep reviewing. Your account upgrades as soon as the payment goes through.
      </Callout>
    ) : (
      <Callout tone="info" className="mb-6" title={`Free trial: ${left} of ${u.limit} reviews left`} action={subscribe}>
        Upload a video before you post it to see what Caegis finds. When you want more, subscribe with the same email.
      </Callout>
    );
  }
  if (u.used < Math.ceil(u.limit * 0.8)) return null;
  const full = u.used >= u.limit;
  return (
    <Callout tone={full ? "danger" : "warning"} className="mb-6" title={full ? "You've used all your reviews for this cycle" : `${u.used} of ${u.limit} reviews used`}>
      {full
        ? `New reviews are paused until ${shortDate(u.cycle_end)}. Need more now? Email hello@caegis.club. The caption check keeps working.`
        : `Your allowance resets on ${shortDate(u.cycle_end)}.`}
    </Callout>
  );
}
