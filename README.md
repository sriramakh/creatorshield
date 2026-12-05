# CreatorShield AI — v0.2

Pre-publication review for **YouTube Shorts**, **YouTube videos** and **Instagram Reels**,
for independent creators and for agencies.
Upload a video (up to 30 minutes / 5 GB by default) with its caption and hashtags; CreatorShield transcribes
speech, samples key frames, reads on-screen text, runs rule-based checks and an
AI review against a **versioned knowledge base of verified official policy pages**,
and returns one **publish-readiness verdict**, a timestamped report with evidence and
citations, and suggested fixes.

| For creators and agencies | What it does |
|---|---|
| **Caption check** | Checks a caption and hashtags as you type: disclosure, claims, community-guideline wording. Rule-based, instant, nothing stored |
| **Audience markets** | Applies the advertising regulator's guidance for the audience you choose: India (ASCI, Department of Consumer Affairs), United States (FTC), United Kingdom (ASA, CAP, CMA). A label that is clear in one market can fall short in another ("Sponsored" is fine for the FTC and ASCI, not for the ASA) |
| **Suggested caption** | Proposes the smallest edit that opens the caption with a label every selected market treats as clear |
| **Brand briefs** | Checks the content against what the sponsor asked for: lines that must be said, wording and competitors to avoid, required hashtags, mentions and disclosure |
| **Readiness verdict** | "No issues found by these checks", "Review before posting" or "Fix before posting", with a checklist of what was and was not looked at |
| **Overview** | Outcomes over time (ready rate, where issues come from). Keeps outcomes only, never content |
| **Rights and provenance** | Catalogue matching, rights ledger, optional song and web lookups, evidence pack |

See [docs/creator-api.md](docs/creator-api.md) for the API behind these.

> CreatorShield gives automated, heuristic guidance. It is not legal advice and
> **cannot guarantee** that a platform will not remove, restrict, demonetize or
> strike content, or suspend an account. The risk indicator is not a probability.

## Quick start (macOS, native — recommended on a 16 GB Mac)

Prerequisites (already present on the dev Mac mini): Homebrew `postgresql@17`,
`redis`, `ffmpeg`, `tesseract` + `tesseract-lang`, `chromaprint` (audio fingerprints),
Node ≥ 20, `uv`.

```bash
# one-time
createuser -s creatorshield 2>/dev/null; psql -d postgres -c "ALTER ROLE creatorshield PASSWORD 'creatorshield_dev'"
createdb -O creatorshield creatorshield; createdb -O creatorshield creatorshield_test
(cd backend && uv sync)                 # Python 3.13 venv
(cd frontend && npm install)
cp .env.example backend/.env            # then add your API key (see below)

# every time
scripts/dev.sh                          # Postgres, Redis, migrations, API, worker, frontend
open http://localhost:3000
scripts/stop.sh                         # stop app processes (--all also stops Postgres/Redis)
```

Logs: `var/logs/{api,worker,frontend}.log`. API docs: http://localhost:8000/docs

### AI provider configuration

Edit `backend/.env` (git-ignored, mode 600) and restart (`scripts/stop.sh && scripts/dev.sh`):

| Setting | Values |
|---|---|
| `AI_PROVIDER` | `openai` (currently configured), `anthropic`, or `mock` |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | key; review model (default `gpt-6.2-sol`); `OPENAI_FALLBACK_MODEL` (default `gpt-5`) is used for a review if OpenAI rejects the main model |
| `CHAT_MODEL` | model for Ask Caegis, the chat about a review (default `gpt-6-luna`; needs `AI_PROVIDER=openai`). `CHAT_MONTHLY_QUESTIONS` / `CHAT_TRIAL_QUESTIONS` cap questions per account. See [docs/CHAT.md](docs/CHAT.md) |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` | key; model (default `claude-opus-5-5`), `ANTHROPIC_EFFORT` |

Without a key, analyses still complete with **rule-based checks only** and the UI
says so. `mock` returns a single placeholder AI finding, labelled **MOCK** everywhere
(dashboard, findings, report) — it never pretends to be a real analysis.

### Connected accounts (analyse posts by link)

**New analysis → From your account** analyses posts you have already published
(or uploaded privately) — **only from accounts you connect, only through official APIs**:

| | What is analysed | Notes |
|---|---|---|
| **Instagram** (professional accounts) | Full video, via the official `media_url` | Instagram withholds the file for Reels with licensed audio (incl. its audio library) or copyright flags → caption + thumbnail review, clearly labelled. Attach your own file on that report (or while importing) for a full review cross-checked against the post. Reels longer than `IMPORT_MAX_SECONDS` (30 min): the first 30 min are analysed |
| **YouTube** | Title, description, tags, hashtags; captions if `YOUTUBE_CAPTIONS_SCOPE=true` | YouTube's API policies forbid downloading video/audio → **metadata-only** unless you attach the original file. The file is then reviewed in full and cross-checked against the title, description, duration and captions. The YouTube copy is not downloaded |

No scraping, no `yt-dlp`, no anonymous links: ownership is verified server-side and
disconnecting revokes access (YouTube) and deletes everything imported through that account.

Setup (your developer accounts; credentials go in `backend/.env`):
1. **Instagram** — developers.facebook.com → create app → add *Instagram* (API setup with
   Instagram login) → add redirect URI `http://localhost:8000/api/connections/instagram/callback`
   → add your account as tester → set `INSTAGRAM_APP_ID` / `INSTAGRAM_APP_SECRET`.
   If Meta rejects an `http://localhost` redirect, use an HTTPS tunnel and set
   `API_PUBLIC_URL` / `INSTAGRAM_REDIRECT_URI` accordingly. Production use requires Meta App Review.
2. **YouTube** — Google Cloud → enable *YouTube Data API v3* → OAuth consent screen (Testing,
   add yourself as test user) → OAuth client "Web application" with redirect URI
   `http://localhost:8000/api/connections/youtube/callback` → set `GOOGLE_CLIENT_ID` /
   `GOOGLE_CLIENT_SECRET`. Production use requires Google verification of the YouTube scopes.
3. Restart (`scripts/stop.sh && scripts/dev.sh`) and connect on **Connected accounts**.

`TOKEN_ENCRYPTION_KEY` (generated by `scripts/dev.sh`) encrypts OAuth tokens at rest —
keep it; changing it invalidates stored connections.

### Provenance & rights (copyright review)

CreatorShield cannot query Content ID or Meta Rights Manager — nobody outside the
platforms can. Instead it looks for **where content may have come from** and checks it
against **what you have recorded a right to**:

| Check | Cost | What it catches |
|---|---|---|
| On-screen cues | free | Other accounts' `@handles`, broadcaster / studio / label names (Star Sports, Netflix, T-Series…), copyright notices; the AI review also looks for logos, scoreboards, letterboxed film, face-cams |
| **Catalogue** | free | Reposts of a client's earlier posts, and the **same footage under two different clients** (mirrored copies too). Index past posts on the **Catalogue** page — only a fingerprint is kept |
| **Rights ledger** | free | Your own channels, creator permissions, music / footage licences and paid brand agreements. Active, correctly typed records can cover specific provenance matches. AI/rule licensing concerns remain counted with a supporting-record note; missing opening disclosure for a recorded brand prompts review |
| YouTube look-alikes | free (100 of the daily quota units per search) | Re-uploads with similar titles and thumbnails. On request; needs `YOUTUBE_SEARCH_API_KEY` or a connected channel |
| Song identification | paid, **off** by default | Names commercial tracks in detected music (≈ $0.005 per 12 s clip, ≤ 2 clips). `MUSIC_ID_PROVIDER=audd` + `AUDD_API_TOKEN` |
| Web image search | paid, **off** by default | Stock, film/TV stills, news images and thumbnails matching key frames (≈ $0.0035 per frame, ≤ 4). `WEB_DETECTION_PROVIDER=google` + `GOOGLE_VISION_API_KEY` |

Paid lookups run only when a signal calls for them (music detected / third-party cues)
or when you click, reuse cached answers, and stop at `PAID_LOOKUPS_MONTHLY_BUDGET_USD`
(default $5). `mock` providers exist for demos and are labelled MOCK everywhere.

Each completed review offers an **evidence pack** (zip): report, manifest with the
file's SHA-256 and every match, the ledger records it relies on with their proof files,
and a dispute-note draft. Everything here is a lead or your own record — **not** a
copyright clearance, and not legal advice.

### Sample videos

`samples/` contains three synthetic videos generated by `samples/generate_samples.py`
(Pillow slides + macOS text-to-speech + a sine-wave "music" bed). They contain no
third-party footage, music or likeness:

| File | Purpose |
|---|---|
| `sample_promo_en.mp4` | English promo: cure/guarantee claims, discount code, no disclosure, music tail |
| `sample_tips_en.mp4` | English stretching tips — low-risk control |
| `sample_promo_hi.mp4` | Hindi skin-cream promo with discount code |

## Windows

`scripts/dev.sh` is for macOS. On Windows use PowerShell:

```powershell
# one-time: PostgreSQL 17 and Redis running; ffmpeg, tesseract (with the eng and hin
# language data), fpcalc and Node 20+ on PATH; then
cd backend;  uv sync                     # or: python -m venv .venv; .venv\Scripts\pip install -e .
cd ..\frontend; npm install
# create the role and databases once (psql): creatorshield / creatorshield_dev,
# databases creatorshield and creatorshield_test

# every time
scripts\dev.ps1                          # migrations, API, worker, frontend -> http://localhost:3000
scripts\stop.ps1
```

If the tools are not on PATH, pass a script that adds them: `scripts\dev.ps1 -ToolsEnv C:\path\env.ps1`.
The backend test suite passes on Windows with `PYTHONUTF8=1`.

## Tests

```bash
cd backend && .venv/bin/pytest -q                       # 500 tests (uses creatorshield_test DB, mock AI, fake platform APIs)
cd backend && .venv/bin/ruff check app tests && .venv/bin/mypy app
cd frontend && npm run lint && npm run typecheck && npm run build
cd frontend && npx playwright test e2e/upload-to-report.spec.ts   # needs scripts/dev.sh running; uses the configured AI provider (paid if live)
scripts/e2e-connections.sh                              # browser E2E of connect/import against a fake Instagram/YouTube server (free)
cd frontend && npx playwright test e2e/rights-ledger.spec.ts      # needs scripts/dev.sh running (free)
```

See [TEST_RESULTS.md](TEST_RESULTS.md) for the latest results, including live AI runs.

## Docker Compose

`docker compose up --build` runs Postgres, Redis, API, worker and frontend in
containers (reads `backend/.env`). Ports are published on 127.0.0.1 only (development
has no login); the worker starts once the API has migrated the database and is healthy. The compose file is syntax-validated but has
**not yet been built/run** on this machine — see TEST_RESULTS.md.

## Data handling

- Uploads are validated by extension *and* `ffprobe` (container, video stream, duration ≤ `MAX_DURATION_SECONDS`, default 30 min; size ≤ `MAX_UPLOAD_MB`, default 5 GB).
- Files above 1080p or 8 Mbps are re-encoded once to an H.264 1080p **working copy** before analysis (measured: 1 min of 4K HEVC in 12 s on an M-series Mac, 304 MB → 22 MB). The original's SHA-256 is recorded for evidence packs and identical-file matching, then the original is deleted. The copy drops container metadata such as GPS location.
- Longer videos get more frames in the AI review (`FRAMES_PER_MINUTE`, 16–64 frames) and media timeouts that scale with length. Shorts over 3 minutes are flagged as publishing as a regular YouTube video.
- No accounts, IP addresses or original filenames are stored.
- A caption check (`POST /api/quick-check`) stores nothing.
- The Overview page is built from one row per completed review holding its outcome only
  (date, platform, markets, verdict, risk indicator, finding counts and the client label):
  no caption, transcript, media or finding text. Rows are kept `USAGE_STATS_RETENTION_DAYS`
  (default 365; 0 keeps none) and are removed when you delete the review.
- Brand briefs stay until you delete them. A review keeps its own copy of the brief it used
  and that copy is deleted with the review.
- Everything for an analysis (video, frames, transcript, report) is deleted after
  `RETENTION_HOURS` (default 72), on demand from the UI/API (`DELETE /api/analyses/{id}`),
  or immediately after processing with `DELETE_MEDIA_AFTER_ANALYSIS=true`. Expiry is
  enforced by a scheduled maintenance pass (API and worker, every
  `MAINTENANCE_INTERVAL_SECONDS`, default 15 min), not only when something is uploaded.
  Deleting an analysis while it is processing also removes anything the job writes
  afterwards; stored files without a database row are swept after `ORPHAN_GRACE_SECONDS`.
- Paid-lookup records keep only the service, date and estimated cost (for the monthly
  budget) once their analysis is deleted or expires; the stored response and the link
  are removed, and records are dropped after the month and the cache period end.
- Analyses left `processing`/`queued` by a crashed worker or lost queue are marked
  failed (retryable with Rerun) after `JOB_TIMEOUT_SECONDS` + `STUCK_JOB_GRACE_SECONDS`.
- Uploads over the size limit are refused with 413 while they arrive, before they are
  written to disk.
- Logs mask API keys, OAuth tokens, Basic/Bearer credentials, `key=`/`access_token=`
  parameters and connection-string passwords, including in tracebacks.
- `python -m app.cli purge-expired | delete-all | check-kb` for manual maintenance.
- No social platform is scraped. Platform APIs are called only for accounts you connect, via official OAuth.
- Catalogue fingerprints (frame hashes + audio fingerprint, no media) are kept for
  `CATALOGUE_RETENTION_DAYS` (default 365; YouTube imports ≤ 30 days) so later videos can be
  matched; deleting an analysis or disconnecting an account deletes its fingerprint.
- Rights-ledger proof files stay until you delete the record.
- OAuth tokens are encrypted at rest and never returned by the API; imported YouTube data is kept ≤ 30 days.

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — components, data flow, safety design
- [DECISIONS.md](DECISIONS.md) — key technical decisions and trade-offs
- [TASKS.md](TASKS.md) — milestone status and backlog
- [TEST_RESULTS.md](TEST_RESULTS.md) — what was tested and how

### Audience markets and disclosure labels

A review targets one or more audience markets (`IN`, `US`, `UK`; default `DEFAULT_MARKETS`,
overridable in Settings). Each market adds its regulator's rules to what the checks and the AI
review may cite, and its view of which labels are clear:

| Label in the caption | ASCI (India) | FTC (US) | ASA / CMA (UK) |
|---|---|---|---|
| Ad, Advert, Advertisement, Advertising | clear | clear | clear |
| Sponsored, Paid partnership | clear | clear | not treated as clear |
| Partnership with a named brand | clear | clear | not treated as clear |
| Collaboration, #collab, #partner, Employee, Affiliate | clear | not treated as clear | not treated as clear |
| Free gift | clear | clear | not treated as clear |
| Gifted by a named brand | not treated as clear | clear | not treated as clear |
| #sp, #spon, #gifted, #ambassador, "thanks to", "in association with" | not treated as clear | not treated as clear | not treated as clear |

These tables paraphrase each regulator's published guidance (cited through the market's rules
in the knowledge base) and live in `backend/app/analysis/market_disclosure.py`. They are review
aids. The tool does not decide which country's rules govern a post, market packs are advisory,
and whether a specific post is adequately disclosed remains a human judgement. A suggested
caption is a starting point to edit, not a clearance.

### TikTok

TikTok is a review target with 27 rules (`TT-*`) from its Community Guidelines, Branded Content
Policy, Intellectual Property Policy and Creator Rewards Program page. Besides the shared checks
(disclosure, claims, community guidelines, watermarks, licensing), TikTok reviews flag
commercial content that names an industry TikTok bans from branded content (high) or only
allows for TikTok-approved brands through TikTok One (low), and add an informational note when
a video would not earn Creator Rewards (under one minute, or sponsored). TikTok is blocked in
India, so a TikTok review that selects India says the post will not reach viewers there; the
form shows the same note. Account import is YouTube and Instagram only: upload the TikTok file.

### Sponsored-content review

Uploads and account imports accept declared commercial relationships and sponsor names.
These declarations are stored with the analysis and passed to the AI as untrusted user
assertions. Existing analyses without declarations remain supported.

Disclosure checks reject negated or uncertain wording, flag late/buried caption labels,
and check named sponsors separately. Accepted wording includes Ad, Advertisement,
Sponsored, Collaboration, Partnership, Employee, Free gift, Affiliate, Hindi labels and the word
for "advertisement" in Tamil, Telugu, Malayalam and Kannada (each with its "not" denial).

Review languages: English, Hindi, Tamil, Telugu, Malayalam and Kannada (`backend/app/languages.py`).
Speech is transcribed by Whisper in the chosen language and on-screen text is read with the
matching Tesseract pack plus English. Rule-based keyword checks for claims and community-guideline
wording are written for English and Hindi; in the other languages the AI review covers them.
Whisper `small` is weaker on Tamil, Telugu, Malayalam and Kannada than on Hindi; use `medium`
(`WHISPER_MODEL`) if those languages matter and the server has the memory.
The opening-caption check uses an 80-character review heuristic; it is not a legal
threshold or a measurement of the platform's actual caption truncation.

Detected wording does not establish adequate disclosure. On-screen label duration,
readability and prominence require human review; platform paid-promotion settings remain
unverified. The ASCI summary now includes the March 2025 technical-advice clarification.
India guidance is advisory; the tool does not determine applicable jurisdiction.

Run `alembic upgrade head` before starting the updated application. Rerun existing
analyses to apply the new disclosure checks; historical reports are not automatically rewritten.


The opening-line restriction is intentionally conservative: separately entered hashtags,
speech and sampled on-screen text do not clear the caption check. A declaration of no
commercial relationship does not override contradictory promotional signals; review is
still requested, without asserting that a sponsorship exists. Plain words in ordinary
prose are not labels; use explicit forms such as `Ad:`, `Collaboration with Brand`, or a
recognized hashtag. Negation is checked next to the label, not across the whole sentence.
The historical Covered badge is retained for existing reports; new AI/rule findings use
supporting-record notes and remain counted.
