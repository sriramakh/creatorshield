# Accounts, sign-in, billing and usage

One deployment serves many customers. Each customer is a **workspace** (an individual creator or an
agency); everything they create (reviews, findings, briefs, rights records, catalogue fingerprints,
connected accounts, settings, insights, usage) belongs to that workspace.

## Isolation between workspaces (`app/tenancy.py`)

Isolation is enforced by PostgreSQL row-level security, not only by queries:

- Every tenant table has `workspace_id`, filled in by the database from the transaction's workspace.
- The app's connections `SET ROLE creatorshield_app` (no superuser, no BYPASSRLS), so the policies apply.
- Each request's session states its workspace (`set_config('app.workspace_id', …, true)`); a session
  that states none sees no customer data and cannot insert any.
- The worker runs each job in its review's workspace (`workspace_of_analysis`), so findings, catalogue
  matches ("same footage under another client"), rights checks and paid lookups stay inside it.
- System work that must cross workspaces opts in explicitly (`system_session()`): retention, the
  Razorpay webhook, the admin page, sign-in.

`tests/test_accounts.py` checks that one workspace cannot read, change or create another's rows, through
the API and directly in the database, and that a repost is only matched inside its own workspace.

Data from before workspaces existed belongs to the pilot workspace
(`00000000-0000-4000-8000-000000000001`), created by migration `c7d9e1f3a5b7`.

## Sign-in (`app/auth.py`, `app/api/auth_routes.py`, `/login`)

| Method | Who | Needs |
| --- | --- | --- |
| Continue with Google | anyone with an account; `ADMIN_EMAILS` are created on first sign-in | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`; add `https://app.caegis.club/api/auth/google/callback` to the OAuth client's redirect URIs |
| Emailed sign-in link | anyone with an account | `EMAIL_PROVIDER=resend`, `RESEND_API_KEY` |
| Username and password | the pilot workspace | `PILOT_USERNAME`, `PILOT_PASSWORD_HASH` (also accepted as HTTP Basic for scripts) |

All three end in a session cookie (`__Host-cs_session`: HttpOnly, Secure, SameSite=Lax, 30 days sliding).
**Sign-up (free trial).** With `TRIAL_REVIEWS` > 0 (default 3), anyone can sign up: "Continue with
Google" creates the account at once; an emailed link for an unknown address is a sign-up link (kept in
Redis, single use) and the account is created only when it is opened. A trial workspace has plan
`trial` and `TRIAL_REVIEWS` reviews over its whole life (they never reset); at the limit, uploads get a
402 that points to the pricing page and the customer and owner are emailed once. The owner gets "New
free trial" for each sign-up. Paying with the same email upgrades the same workspace in place
(monthly cycle from the payment; owner told "New subscriber (from free trial)"). With
`TRIAL_REVIEWS=0` an unknown address instead gets a "no account yet, here's how to subscribe" email
(the page answers the same either way). An address in `ADMIN_EMAILS` always gets an admin account. On someone's first sign-in (any method but the pilot password)
they get a welcome email, unless a welcome was already sent to them (payers get one with their
sign-in link).

Only a SHA-256 of cookies and sign-in links is stored. Sign-in links are single use, carried in the URL
fragment and spent only when the person clicks Continue (email scanners that open links cannot use them).
Google sign-in uses PKCE, a nonce and a browser-binding cookie, and checks the ID token's issuer, audience,
expiry and `email_verified`. Writes need a same-origin `Origin`/`Referer`.

Behind Caddy, `forward_auth` sends signed-out page visits to `/login?next=…`. These paths skip it:
`/login*`, `/_next/*`, static files, `/api/auth/*`, `/api/billing/razorpay/webhook`, `/u/*`.

## Payments (`app/billing/razorpay.py`)

Razorpay Dashboard > Settings > Webhooks: URL `https://app.caegis.club/api/billing/razorpay/webhook`,
secret = `RAZORPAY_WEBHOOK_SECRET`, events: `subscription.activated`, `subscription.charged`,
`subscription.pending`, `subscription.halted`, `subscription.cancelled`, `subscription.completed`,
`subscription.resumed`, `payment.captured`, `refund.processed`.

- A paid subscription (or a one-time payment matching `RAZORPAY_ONE_TIME`) finds the payer's account by
  email, or creates a workspace and user, and opens it until the end of the paid period plus
  `BILLING_GRACE_DAYS`. The payer gets a welcome email with a sign-in link; the owner list
  (`OWNER_NOTIFY_EMAILS`) gets "New subscriber".
- Renewals extend access (owner told). Failed renewals mark the account past due (both told).
  Halted / cancelled subscriptions keep access to the end of the paid period, then new reviews pause.
- Each delivery is verified (HMAC-SHA256 of the raw body), stored in `billing_events` and applied once.
- A payment from an email that belongs to the pilot workspace never changes the pilot; the owner is told.

## Usage (`app/billing/usage.py`)

A review counts when it is created (upload or import); re-runs, owner files and the caption check do
not. Cycles are months from the first payment. At 80% and 100% of the limit the customer and the owner
are emailed once per cycle; at the limit, or when access has ended, new reviews get HTTP 402 with the
reason, before the upload is stored. The app shows the meter in the sidebar and a notice at 80%.

## Administration

`/admin` (users with `is_admin`, or emails in `ADMIN_EMAILS`): every account with plan, status, usage,
access end and last sign-in; suspend (signs them out), reactivate, extend by 30 days; create a
complimentary or invoiced account (optionally emailing a sign-in link); recent webhook deliveries and
emails (metadata only).

`/admin/usage` ("Usage and costs", `GET /api/admin/usage`): for today or the last 7, 30 or 90 days, each
account's reviews, questions and AI cost, the storage it holds now, cost per day and an activity list. It
refreshes every 10 seconds. Costs come from `ai_usage` and `paid_lookups`; storage is measured on disk. It
never returns customers' content (captions, transcripts, findings or chat messages).

## Weekly newsletter (`app/newsletter.py`, `app/api/newsletter_routes.py`)

Every person with an account gets the Caegis weekly until they unsubscribe. Nothing is sent until an
administrator switches it on in `/admin`, where they can also add a note and a subject to the next issue,
skip a week, preview it and send themselves a test.

- **Switch on for the first customer:** while it is off, the administrator can ask for it to switch itself
  on when the first customer signs up (`newsletter_state.auto_after`). The maintenance loop then turns it
  on for the first owner of an account created after that moment who is not an administrator, an
  owner-notification address or a +tag / Gmail-dot variant of one, and not on a pilot plan. The owners get
  an email naming the customer and the first issue's time. A send time that has already passed that week is
  skipped, so the first issue is the next one ahead.

- **Content:** the articles published on caegis.club in the seven days up to the send date, read from the
  site's `/blog/feed.json` (built by caegis-site `build.py`). Readers get the articles for their workspace's
  audience markets (India: `/in/blog`; US or UK: `/blog`; none set: both), at most eight, with a link to the
  rest. Someone with no article for their markets that week is skipped unless the issue has a note.
- **Schedule:** `NEWSLETTER_WEEKDAY` / `NEWSLETTER_HOUR` / `NEWSLETTER_TIMEZONE` (default Monday 9:00 India
  time). The maintenance loop starts the issue within 15 minutes of that time and sends `NEWSLETTER_BATCH`
  emails per pass. A delivery row is written before each email, so nobody gets an issue twice. An issue
  that hasn't started within a day of its send time is skipped, not sent late. A week with no new
  articles and no note is skipped. The owner is emailed a count when an issue finishes.
- **Unsubscribing:** every issue has an unsubscribe link (`/newsletter/unsubscribe?t=…`, no sign-in; the
  random token in `users.newsletter_token` says who it is) and the `List-Unsubscribe` and
  `List-Unsubscribe-Post` headers, so Gmail and Apple Mail show their own one-click button (RFC 8058).
  That one-click request comes from the mail provider, so `POST /api/newsletter/unsubscribe` accepts
  any origin. People can also switch it off and on in Settings → Email. Sign-in, account and payment
  emails are not affected.
- **Host Caddy:** `/newsletter/*` and `/api/newsletter/*` are exempt from `forward_auth`.
