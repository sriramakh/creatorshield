"""Application settings, loaded from environment variables / .env.

Secrets (API keys) are read here and nowhere else. They are never logged and
never returned by any API endpoint - `public_summary()` exposes only booleans.
"""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(BACKEND_DIR / ".env",),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    agency_id: str | None = None
    pilot_username: str | None = None
    pilot_password_hash: SecretStr | None = None
    # Refuse to start without PILOT_USERNAME / PILOT_PASSWORD_HASH even outside
    # production (e.g. the plain-HTTP test instance in deploy/compose.port.yml).
    require_login: bool = False
    # Reverse proxies (IPs or CIDRs) whose X-Forwarded-For is trusted for the
    # per-client login limit. Empty: the TCP peer address is the client.
    trusted_proxies: list[str] = []
    # Uncached login attempts (password hashes) per minute: per client, and in total.
    auth_attempts_per_client_per_minute: int = 10
    auth_attempts_global_per_minute: int = 120

    # ---- Accounts: sign-in, billing, email (docs/ACCOUNTS.md) --------------------------
    # Signed-in browsers stay signed in this long after their last visit.
    session_days: int = 30
    # Emailed sign-in links: on request, and the one in the welcome email after a payment.
    login_link_minutes: int = 30
    welcome_link_days: int = 7
    # Google accounts with these emails may sign in as administrators (the billing/accounts page).
    admin_emails: list[str] = []
    # New payments, cancellations and usage alerts are emailed here.
    owner_notify_emails: list[str] = []
    # Sign in with Google uses GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET (the same OAuth client as
    # YouTube connections) with this redirect URI (default:
    # {api_public_url}/api/auth/google/callback).
    google_login_redirect_uri: str | None = None
    google_userinfo_issuers: list[str] = ["https://accounts.google.com", "accounts.google.com"]
    # Transactional email. none = log only (development); resend = https://resend.com API.
    email_provider: Literal["none", "resend"] = "none"
    resend_api_key: SecretStr | None = None
    resend_api_url: str = "https://api.resend.com/emails"
    email_from: str = "Caegis <hello@caegis.club>"
    email_reply_to: str = "hello@caegis.club"
    # Weekly newsletter (app/newsletter.py): the week's caegis.club articles for every signed-up
    # user who has not unsubscribed. It sends only once an administrator switches it on in the
    # admin page. Sent on this weekday (0 = Monday) after this hour, in newsletter_timezone.
    newsletter_weekday: int = Field(default=0, ge=0, le=6)
    newsletter_hour: int = Field(default=9, ge=0, le=23)
    newsletter_timezone: str = "Asia/Kolkata"
    # The articles come from the website's feed (default: {site_url}/blog/feed.json).
    newsletter_feed_url: str | None = None
    # A postal address for the footer (US CAN-SPAM asks commercial email to carry one).
    newsletter_postal_address: str = ""
    # At most this many newsletters per maintenance pass (the rest go out on the next pass),
    # spaced to stay under the email provider's rate limit.
    newsletter_batch: int = 200
    newsletter_send_interval_seconds: float = 0.6
    # Razorpay: webhook signing secret (set in Dashboard > Webhooks) and what each plan buys.
    razorpay_webhook_secret: SecretStr | None = None
    razorpay_plans: dict[str, dict[str, str | int]] = {
        # Live Individual Creator plans (the buttons on caegis.club/in/pricing since 3 Dec 2026).
        "plan_U7I06snOVIN9th": {"plan": "creator_monthly", "review_limit": 100},
        "plan_U7I0bIkkimpiSD": {"plan": "creator_yearly", "review_limit": 100},
        # The first buttons (2 Dec 2026), kept for anyone who subscribed through them.
        "plan_U7GzeiBLmMybFL": {"plan": "creator_monthly", "review_limit": 100},
        "plan_U7H00Ww0Xqm3kH": {"plan": "creator_yearly", "review_limit": 100},
    }
    # One-time payments (Razorpay Payment Pages), keyed by amount in paise.
    razorpay_one_time: dict[str, dict[str, str | int]] = {
        "599900": {"plan": "creator_month_pass", "review_limit": 100, "days": 30},
    }
    # Paddle (US and UK card payments, merchant of record; app/billing/paddle.py). Razorpay above
    # is untouched and still serves India. Nothing is active until PADDLE_WEBHOOK_SECRET is set.
    paddle_webhook_secret: SecretStr | None = None
    paddle_api_key: SecretStr | None = None
    paddle_environment: Literal["production", "sandbox"] = "production"
    paddle_signature_tolerance_seconds: int = 300
    paddle_plans: dict[str, dict[str, str | int]] = {
        # Live Individual Creator prices (caegis.club/us/pricing and /uk/pricing).
        "pri_01m94qhw5960tsjgt7g5f84scw": {"plan": "creator_monthly", "review_limit": 100},  # USD $69/mo
        "pri_01m94qjd3qx6h3prajmarmc0ns": {"plan": "creator_monthly", "review_limit": 100},  # GBP £55/mo
    }
    pricing_url_paddle: str = "https://caegis.club/us/pricing"
    # Access continues this long past a subscription's paid period while Razorpay retries a payment.
    billing_grace_days: int = 3
    # Free reviews for someone who signs up (Google or emailed link) without paying; 0 = no sign-up,
    # accounts only come from a payment or the admin page.
    trial_reviews: int = 3
    # Where customers renew or change their plan.
    pricing_url: str = "https://caegis.club/in/pricing"
    # Caegis Club partner programme (app/partners.py). Rates are basis points (2000 = 20%).
    site_url: str = "https://caegis.club"
    # (paying referred accounts needed, rate): the highest tier reached applies for the month.
    partner_tiers: list[tuple[int, int]] = [(1, 2000), (100, 2500), (500, 3000)]
    partner_tail_bps: int = 1000  # after an account's first partner_first_months months
    partner_agency_bps: int = 1500  # agency plans, during their first partner_first_months months
    partner_first_months: int = 12
    partner_cookie_days: int = 90
    # Cookie domain for the referral cookie, so caegis.club/r/CODE is seen by app.caegis.club.
    # None: the parent of FRONTEND_URL's host (app.caegis.club -> caegis.club); "" = host only.
    partner_cookie_domain: str | None = None
    # An account made by a payment can still be credited at its first sign-ins for this long.
    partner_late_attribution_days: int = 30
    partner_payout_delay_days: int = 45
    # Minimum payout per currency, in the smallest unit (paise, cents, pence).
    partner_min_payout: dict[str, int] = {"INR": 200000, "USD": 2500, "GBP": 2000}
    # Indian prices include GST: commission is on the amount without it.
    partner_inr_tax_percent: float = 18.0
    # Used only when a payment does not report its processing fee.
    partner_fee_estimate_percent: dict[str, float] = {"INR": 2.36, "USD": 5.0, "GBP": 5.0}
    # Monthly creator price per currency: an agency account counts as this many accounts.
    partner_plan_prices: dict[str, int] = {"INR": 599900, "USD": 6900, "GBP": 5500}

    database_url: str = (
        "postgresql+psycopg://creatorshield:creatorshield_dev@localhost:5432/creatorshield"
    )
    redis_url: str = "redis://localhost:6379/0"
    # When false, jobs run inline in the API process (used by tests).
    use_job_queue: bool = True
    queue_name: str = "creatorshield"
    # A 30-minute 4K video can spend ~15 min on its working copy alone (software decode).
    job_timeout_seconds: int = 5400
    # Periodic maintenance (retention purge, stuck-job reset, orphaned-file sweep).
    # Runs in the API and the worker; a Postgres advisory lock keeps runs exclusive.
    # 0 disables the periodic loop (startup still runs it once in the worker).
    maintenance_interval_seconds: int = 900
    # Email the owner when the server's disk, memory or CPU reaches this share (app/capacity.py),
    # and remind them this often while it stays high.
    capacity_alert_percent: float = 80.0
    capacity_remind_hours: int = 72
    # A "processing" analysis is reset to failed after job_timeout + this grace; a
    # "queued" one after this grace once its queue entry has disappeared.
    stuck_job_grace_seconds: int = 600
    # Storage directories with no database row are removed once untouched this long.
    orphan_grace_seconds: int = 3600

    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    # Storage
    storage_backend: Literal["local"] = "local"
    storage_dir: Path = BACKEND_DIR / "var" / "storage"
    # Where multipart uploads are spooled while they arrive. Put it on the media
    # volume in containers so a large upload cannot fill the container's root disk.
    upload_tmp_dir: Path | None = None

    # Upload limits. 30 minutes covers 3-minute Shorts, 20-minute Reels and long cuts;
    # 5 GB fits 30 minutes of typical phone 4K. Both are configurable per deployment.
    max_upload_mb: int = 5120
    max_duration_seconds: float = 1800.0
    # Working copy: files above these are re-encoded once (H.264, short side <= 1080,
    # <= 30 fps, metadata stripped) before analysis, and the original is deleted.
    # Every later pass then reads a small file. 0 disables.
    working_copy_max_short_side: int = 1080
    working_copy_max_bitrate_kbps: int = 8000
    # Allow container rounding (e.g. 60.02s) without rejecting a clip at the limit.
    duration_tolerance_seconds: float = 0.5

    # Retention
    retention_hours: int = 72
    delete_media_after_analysis: bool = False
    # Review outcomes (date, platform, verdict, counts; never content) kept for the
    # insights page after the review itself has been deleted. 0 keeps none.
    usage_stats_retention_days: int = 365

    # Audience markets applied when a review does not choose any (IN, US, UK).
    default_markets: list[str] = ["IN"]

    # Speech to text
    stt_provider: Literal["faster_whisper", "openai", "none"] = "faster_whisper"
    whisper_model: str = "small"
    whisper_compute_type: str = "int8"

    # OCR
    ocr_enabled: bool = True
    tesseract_cmd: str = "tesseract"

    # Frame sampling. The frame budget grows with length (frames_per_minute) between
    # min_frames and max_frames; each frame is one image in the AI review.
    min_frames: int = 16
    max_frames: int = 64
    frames_per_minute: float = 4.0
    scene_threshold: float = 0.25
    uniform_frame_interval_seconds: float = 4.0
    frame_width: int = 768

    # AI inference
    ai_provider: Literal["anthropic", "openai", "mock"] = "anthropic"
    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "medium"
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-6.2-sol"
    # Used once, for that review, if OpenAI rejects a request to openai_model (unknown model or
    # an unsupported parameter), so a model change cannot stop reviews. Empty: no fallback.
    openai_fallback_model: str = "gpt-5"
    ai_max_output_tokens: int = 16000

    # Chat about a review ("Ask Caegis"). Answers come from chat_model with the review's transcript,
    # on-screen text, caption, brief, findings and cited rules as context. Off when the AI provider
    # is not OpenAI with a key (mock mode gives placeholder answers).
    chat_model: str = "gpt-6-luna"
    chat_monthly_questions: int = 300  # per paid account, per billing cycle
    chat_trial_questions: int = 10  # for the whole free trial
    chat_max_question_chars: int = 2000
    chat_max_output_tokens: int = 4000
    chat_timeout_seconds: float = 90.0
    ai_timeout_seconds: float = 300.0

    policy_kb_path: Path = Field(
        default=Path(__file__).resolve().parent / "policies" / "data" / "policy_kb.yaml"
    )

    # ---- Connected accounts (official platform APIs only) -------------------
    frontend_url: str = "http://localhost:3000"
    api_public_url: str = "http://localhost:8000"
    # Fernet key used to encrypt OAuth tokens at rest (scripts/dev.sh generates one).
    token_encryption_key: SecretStr | None = None
    oauth_state_ttl_seconds: int = 600

    # Instagram API with Instagram Login (professional accounts)
    instagram_app_id: str | None = None
    instagram_app_secret: SecretStr | None = None
    instagram_redirect_uri: str | None = (
        None  # default: {api_public_url}/api/connections/instagram/callback
    )
    instagram_oauth_url: str = "https://www.instagram.com/oauth/authorize"
    instagram_token_url: str = "https://api.instagram.com/oauth/access_token"  # noqa: S105
    instagram_graph_url: str = "https://graph.instagram.com"
    instagram_api_version: str = "v26.0"
    instagram_media_scan_pages: int = 10  # x25 posts searched when resolving a pasted URL

    # YouTube Data API v3 via Google OAuth
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_redirect_uri: str | None = (
        None  # default: {api_public_url}/api/connections/youtube/callback
    )
    google_auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_token_url: str = "https://oauth2.googleapis.com/token"  # noqa: S105
    google_revoke_url: str = "https://oauth2.googleapis.com/revoke"
    youtube_api_url: str = "https://www.googleapis.com/youtube/v3"
    # Captions need youtube.force-ssl ("manage your YouTube account"); off by default.
    youtube_captions_scope: bool = False
    # YouTube API policy: authorized data must be refreshed or deleted within 30 days.
    youtube_max_retention_hours: int = 720

    # Imported media
    import_max_seconds: float = 1800.0  # longer imported videos are trimmed to this
    import_media_hosts: list[str] = ["cdninstagram.com", "fbcdn.net"]

    # ---- Provenance & rights ---------------------------------------------------
    # Catalogue fingerprints (frame hashes + audio fingerprint, no media) are kept
    # after an analysis expires so later videos can be matched against them.
    catalogue_retention_days: int = 365
    catalogue_max_seconds: float = 3600.0  # longest file accepted for catalogue indexing
    catalogue_scan_limit: int = 2000  # newest fingerprints compared per video
    fpcalc_cmd: str = "fpcalc"
    rights_proof_max_mb: int = 10

    # YouTube look-alike search (official search.list, 100 quota units per call).
    # Uses YOUTUBE_SEARCH_API_KEY, or a connected channel's token when unset.
    youtube_search_api_key: SecretStr | None = None
    youtube_search_daily_unit_cap: int = 3000
    youtube_thumbnail_hosts: list[str] = ["i.ytimg.com"]

    # Usage analytics (self-hosted Umami, cookieless). Off unless a website ID is set. The script
    # is loaded first-party (the reverse proxy forwards /u/script.js and /u/api/send to Umami),
    # and only on the listed hostnames, so local and test instances never send events.
    analytics_website_id: str | None = Field(default=None, pattern=r"^[0-9a-fA-F-]{36}$")
    analytics_script_src: str = "/u/script.js"
    analytics_domains: str = ""

    @field_validator("analytics_website_id", mode="before")
    @classmethod
    def _blank_analytics_id_means_off(cls, value: object) -> object:
        """A blank ANALYTICS_WEBSITE_ID (as in .env.example) turns analytics off; not an error."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    # Paid lookups: off unless a provider and key are set. All paid calls share
    # one monthly budget; a call that would exceed it is skipped, not made.
    paid_lookups_monthly_budget_usd: float = 5.0
    paid_lookup_cache_days: int = 30
    # none | audd | mock (mock = clearly labelled placeholder, no call)
    music_id_provider: Literal["none", "audd", "mock"] = "none"
    audd_api_token: SecretStr | None = None
    audd_api_url: str = "https://api.audd.io/"
    audd_cost_per_request_usd: float = 0.005
    music_id_clip_seconds: float = 12.0
    music_id_max_clips: int = 2
    music_id_auto: bool = True  # run automatically when music is detected
    # none | google | mock
    web_detection_provider: Literal["none", "google", "mock"] = "none"
    google_vision_api_key: SecretStr | None = None
    google_vision_url: str = "https://vision.googleapis.com/v1/images:annotate"
    web_detection_cost_per_image_usd: float = 0.0035
    web_detection_max_frames: int = 4
    web_detection_auto: bool = True  # run automatically when third-party cues are found

    @property
    def music_id_configured(self) -> bool:
        if self.music_id_provider == "audd":
            return bool(self.audd_api_token and self.audd_api_token.get_secret_value())
        return self.music_id_provider == "mock"

    @property
    def web_detection_configured(self) -> bool:
        if self.web_detection_provider == "google":
            return bool(
                self.google_vision_api_key and self.google_vision_api_key.get_secret_value()
            )
        return self.web_detection_provider == "mock"

    def frame_budget(self, duration_seconds: float) -> int:
        """Frames sampled for review: frames_per_minute, kept within min/max_frames."""
        wanted = math.ceil(max(0.0, duration_seconds) / 60 * self.frames_per_minute)
        return max(self.min_frames, min(self.max_frames, wanted))

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def instagram_configured(self) -> bool:
        return bool(self.instagram_app_id and self.instagram_app_secret)

    @property
    def youtube_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def instagram_callback(self) -> str:
        return self.instagram_redirect_uri or (
            f"{self.api_public_url.rstrip('/')}/api/connections/instagram/callback"
        )

    @property
    def google_login_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def google_login_callback(self) -> str:
        return self.google_login_redirect_uri or (
            f"{self.api_public_url.rstrip('/')}/api/auth/google/callback"
        )

    @property
    def email_configured(self) -> bool:
        return self.email_provider == "resend" and bool(
            self.resend_api_key and self.resend_api_key.get_secret_value()
        )

    @property
    def youtube_callback(self) -> str:
        return self.google_redirect_uri or (
            f"{self.api_public_url.rstrip('/')}/api/connections/youtube/callback"
        )

    def ai_credentials_present(self) -> bool:
        if self.ai_provider == "anthropic":
            return self.anthropic_api_key is not None and bool(
                self.anthropic_api_key.get_secret_value()
            )
        if self.ai_provider == "openai":
            return self.openai_api_key is not None and bool(self.openai_api_key.get_secret_value())
        return True

    def public_summary(self) -> dict[str, object]:
        """Non-secret configuration safe to expose to the frontend."""
        return {
            "ai_provider": self.ai_provider,
            "ai_credentials_present": self.ai_credentials_present(),
            "mock_mode": self.ai_provider == "mock",
            "stt_provider": self.stt_provider,
            "ocr_enabled": self.ocr_enabled,
            "max_upload_mb": self.max_upload_mb,
            "max_duration_seconds": self.max_duration_seconds,
            "retention_hours": self.retention_hours,
            "delete_media_after_analysis": self.delete_media_after_analysis,
            "instagram_configured": self.instagram_configured,
            "youtube_configured": self.youtube_configured,
            "youtube_captions_scope": self.youtube_captions_scope,
            "import_max_seconds": self.import_max_seconds,
            "music_id_provider": self.music_id_provider,
            "music_id_configured": self.music_id_configured,
            "web_detection_provider": self.web_detection_provider,
            "web_detection_configured": self.web_detection_configured,
            "youtube_search_available": bool(
                self.youtube_search_api_key and self.youtube_search_api_key.get_secret_value()
            )
            or self.youtube_configured,
            "paid_lookups_monthly_budget_usd": self.paid_lookups_monthly_budget_usd,
            "catalogue_max_seconds": self.catalogue_max_seconds,
            "default_markets": list(self.default_markets),
            "stats_retention_days": self.usage_stats_retention_days,
        }

    def active_model_name(self) -> str:
        if self.ai_provider == "anthropic":
            return self.anthropic_model
        if self.ai_provider == "openai":
            return self.openai_model
        return "mock"


@lru_cache
def get_settings() -> Settings:
    return Settings()
