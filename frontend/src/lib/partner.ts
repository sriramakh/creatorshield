/** Caegis Club partner portal API (backend/app/api/partner_routes.py). */
import { API_URL, ApiError, errorMessage } from "./api";

export { errorMessage };

export interface Money {
  currency: string;
  minor: number;
}

export type ReferralStatus = "trial" | "signed_up" | "paying" | "cancelling" | "payment_due" | "ended" | "suspended" | "closed";

export interface PartnerReferral {
  id: string;
  email: string;
  signed_up: string;
  source: "link" | "code" | "checkout" | "signin" | "admin";
  status: ReferralStatus;
  plan: string;
  agency: boolean;
  first_paid_at: string | null;
  earned: Money[];
}

export interface PartnerStatementRow {
  id: string;
  month: string;
  currency: string;
  paying_accounts: number;
  tier_bps: number;
  earned_minor: number;
  carried_in_minor: number;
  total_minor: number;
  status: "carried" | "rolled" | "due" | "paid";
  due_on: string | null;
  paid_at: string | null;
  paid_reference: string;
}

export interface PayoutDetails {
  name: string;
  method: string;
  details: string;
  tax_id: string;
}

export interface PartnerDashboard {
  partner: { name: string; email: string; company: string; country: string; code: string; created_at: string; code_editable: boolean };
  link: string;
  stats: { clicks_30d: number; clicks_total: number; signups: number; trials: number; paying: number; paying_this_month: number };
  tier: { name: string; rate_bps: number; next: { name: string; at: number; rate_bps: number; remaining: number } | null };
  this_month: Money[];
  carried: Money[];
  referrals: PartnerReferral[];
  statements: PartnerStatementRow[];
  payout: PayoutDetails & { complete: boolean };
  terms: {
    tiers: { name: string; at: number; rate_bps: number }[];
    tail_bps: number;
    agency_bps: number;
    first_months: number;
    cookie_days: number;
    payout_delay_days: number;
    min_payout: Money[];
  };
}

export interface PartnerSignup {
  email: string;
  name: string;
  company: string;
  country: string;
  audience: string;
  terms: boolean;
}

export interface AdminPartner {
  id: string;
  name: string;
  email: string;
  company: string;
  country: string;
  code: string;
  status: "active" | "suspended";
  audience: string;
  created_at: string;
  last_login_at: string | null;
  clicks: number;
  signups: number;
  paid_accounts: number;
  payout_complete: boolean;
}

export interface AdminStatement {
  id: string;
  partner: { id: string; name: string; email: string; code: string } | null;
  month: string;
  month_label: string;
  currency: string;
  paying_accounts: number;
  tier_bps: number;
  earned_minor: number;
  total_minor: number;
  status: "due" | "paid";
  due_on: string | null;
  paid_at: string | null;
  paid_reference: string;
  payout: PayoutDetails | null;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, { cache: "no-store", credentials: "include", ...init });
  } catch {
    throw new ApiError("Cannot reach Caegis right now. Check your connection and try again.", 0);
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) detail = "Please check the highlighted fields.";
    } catch {
      /* non-JSON body */
    }
    throw new ApiError(detail, res.status);
  }
  return (await res.json()) as T;
}

const send = (body: unknown, method = "POST"): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const enc = encodeURIComponent;

export const partnerApi = {
  options: () => call<{ google: boolean; email: boolean }>("/api/partners/options"),
  signup: (body: PartnerSignup) => call<{ sent: boolean }>("/api/partners/signup", send(body)),
  login: (email: string) => call<{ sent: boolean }>("/api/partners/login", send({ email })),
  verify: (token: string) => call<{ ok: boolean }>("/api/partners/verify", send({ token })),
  logout: () => call<{ ok: boolean }>("/api/partners/logout", { method: "POST" }),
  me: () => call<PartnerDashboard>("/api/partners/me"),
  savePayout: (body: PayoutDetails) => call<PayoutDetails>("/api/partners/me/payout", send(body, "PUT")),
  changeCode: (code: string) => call<{ code: string }>("/api/partners/me/code", send({ code }, "PUT")),
  googleStartUrl: (mode: "login" | "signup", fields?: Omit<PartnerSignup, "email" | "terms">) => {
    const params = new URLSearchParams({ mode, ...(fields ?? {}) });
    return `${API_URL}/api/partners/google/start?${params.toString()}`;
  },
  // Administrators
  adminPartners: () => call<{ partners: AdminPartner[]; statements: AdminStatement[] }>("/api/admin/partners"),
  adminSetStatus: (id: string, status: "active" | "suspended") =>
    call<{ status: string }>(`/api/admin/partners/${enc(id)}`, send({ status }, "PATCH")),
  adminMarkPaid: (id: string, reference: string) =>
    call<AdminStatement>(`/api/admin/partner-statements/${enc(id)}/paid`, send({ reference })),
  adminCredit: (account_email: string, code: string) =>
    call<{ ok: boolean }>("/api/admin/partners/credit", send({ account_email, code })),
  adminManualPayment: (body: { account_email: string; currency: string; amount: number; paid_on: string; reference: string }) =>
    call<{ ok: boolean }>("/api/admin/partners/manual-payment", send(body)),
};

const SYMBOLS: Record<string, string> = { INR: "₹", USD: "$", GBP: "£", EUR: "€" };

export function formatMoney(minor: number, currency: string): string {
  const value = (Math.abs(minor) / 100).toLocaleString(currency === "INR" ? "en-IN" : "en-GB", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const symbol = SYMBOLS[currency];
  return `${minor < 0 ? "-" : ""}${symbol ? symbol + value : `${value} ${currency}`}`;
}

export function formatMoneyList(items: Money[], empty = "—"): string {
  return items.length ? items.map((m) => formatMoney(m.minor, m.currency)).join(" + ") : empty;
}

export const pct = (bps: number) => `${bps / 100}%`;

export function monthName(iso: string): string {
  const [y, m] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, 1)).toLocaleDateString("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
}

export function dayName(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso.length === 10 ? `${iso}T12:00:00Z` : iso);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}
