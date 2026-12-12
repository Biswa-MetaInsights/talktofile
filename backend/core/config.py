from pydantic_settings import BaseSettings
from functools import lru_cache
from pydantic import Field
from typing import Literal

DEFAULT_SECRET = "change-me-in-production-use-long-random-string"


class Settings(BaseSettings):
    openai_api_key: str
    secret_key: str = DEFAULT_SECRET
    algorithm: str = "HS256"
    # 7 days. Long-lived so routine, intermittent use (e.g. editing your profile
    # after leaving a tab open) doesn't expire mid-session and silently sign you
    # out. The frontend also proactively refreshes the token while a session is
    # active (POST /auth/refresh), so an active tab effectively never expires.
    access_token_expire_minutes: int = 60 * 24 * 7
    allowed_origins: str = "http://localhost:5173,http://localhost:3000"
    environment: str = "development"

    # Tier limits
    free_max_file_size_mb: int = 5
    free_max_files: int = 1
    pro_max_file_size_mb: int = 8
    pro_max_files: int = 5

    # Daily usage caps (cost control against OpenAI bill shock)
    free_daily_questions: int = 20
    pro_daily_questions: int = 300
    free_daily_uploads: int = 5
    pro_daily_uploads: int = 50
    # Voice dictation (Whisper) — previously uncapped.
    free_daily_transcriptions: int = 20
    pro_daily_transcriptions: int = 100

    # Per-network caps (keyed by a keyed hash of the client IP — the raw IP is
    # never stored). Per-account caps alone are bypassable: every POST
    # /auth/guest mints a new guest with fresh counters. "guest_network_*" bounds
    # what ALL guest accounts from one network can do per rolling 24h;
    # "network_*" bounds every account (guest or registered) from one network.
    # Kept generous so a classroom or office behind one NAT IP still works.
    guest_network_daily_uploads: int = 40
    guest_network_daily_questions: int = 200
    guest_network_daily_transcriptions: int = 40
    network_daily_uploads: int = 300
    network_daily_questions: int = 2000
    network_daily_transcriptions: int = 300

    # Upper bound on extracted text per document (characters) before chunking
    # and embedding. Office files can decompress far beyond their upload size;
    # anything past this is not indexed and the user is told.
    max_document_chars: int = Field(default=4_000_000, ge=10_000)

    # Local PDF parsing has no model/API fees. OCR runs in memory via Tesseract.
    pdf_max_pages: int = Field(default=200, ge=1, le=1000)
    pdf_ocr_enabled: bool = True
    pdf_ocr_languages: str = "eng"
    pdf_ocr_max_pages: int = Field(default=10, ge=0, le=50)
    pdf_ocr_timeout_seconds: int = Field(default=15, ge=1, le=60)
    # Cloud parsing requires BOTH this switch and consent on the upload request.
    llamaparse_enabled: bool = False
    llama_cloud_api_key: str = ""
    llamaparse_tier: Literal["cost_effective", "agentic", "agentic_plus"] = "agentic"
    llamaparse_max_pages_per_file: int = Field(default=20, ge=1, le=100)
    llamaparse_timeout_seconds: int = Field(default=120, ge=1, le=300)
    llamaparse_monthly_credit_limit: int = Field(default=9000, ge=0, le=9000)
    llamaparse_budget_db: str = "var/parse_budget.sqlite3"

    @property
    def cloud_pdf_available(self) -> bool:
        return bool(self.llamaparse_enabled and self.llama_cloud_api_key.strip()
                    and self.llamaparse_monthly_credit_limit > 0)

    def daily_question_limit(self, plan: str) -> int:
        return self.pro_daily_questions if plan == "pro" else self.free_daily_questions

    def daily_upload_limit(self, plan: str) -> int:
        return self.pro_daily_uploads if plan == "pro" else self.free_daily_uploads

    def daily_transcription_limit(self, plan: str) -> int:
        return self.pro_daily_transcriptions if plan == "pro" else self.free_daily_transcriptions

    def network_daily_limit(self, event_type: str, guests_only: bool) -> int | None:
        """Per-network cap for an event type (None = no cap for that event)."""
        key = {"upload": "uploads", "question": "questions", "transcribe": "transcriptions"}.get(event_type)
        if key is None:
            return None
        prefix = "guest_network_daily_" if guests_only else "network_daily_"
        return getattr(self, prefix + key)

    # How much of each document's text the slide generator sends to the model
    # (characters per document). More context = better decks but a pricier call.
    free_slides_context_chars: int = 8000
    pro_slides_context_chars: int = 10000

    def slides_context_chars(self, plan: str) -> int:
        return self.pro_slides_context_chars if plan == "pro" else self.free_slides_context_chars

    # Supabase Auth (optional). When supabase_jwt_secret is set, the backend
    # verifies Supabase-issued JWTs instead of its own. Empty = legacy custom auth.
    # LTI 1.3 is opt-in. Each LMS issuer/client/deployment must be registered here.
    lti_platform_config: str = ""
    lti_redirect_uri: str = "https://talktofile.ai/api/lti/launch"
    lti_frontend_url: str = "https://talktofile.ai"

    supabase_url: str = ""
    supabase_jwt_secret: str = ""

    # Proxy for YouTube transcript fetches. YouTube blocks transcript requests from
    # datacenter/cloud IPs, so a production deploy on a VM/container will hit
    # "RequestBlocked"/"IpBlocked" without one. Two options (Webshare takes priority):
    #
    #  1. Webshare residential (recommended — youtube-transcript-api's first-class,
    #     rotating-residential integration). Set both WEBSHARE_PROXY_USERNAME and
    #     WEBSHARE_PROXY_PASSWORD from the Webshare dashboard.
    #  2. A generic proxy URL, e.g. "http://user:pass@host:port" via YOUTUBE_PROXY.
    #
    # All empty = go direct (fine on local/residential IPs). Applied in
    # routers/document.py._build_youtube_api.
    webshare_proxy_username: str = ""
    webshare_proxy_password: str = ""
    youtube_proxy: str = ""

    @property
    def webshare_proxy_enabled(self) -> bool:
        return bool(self.webshare_proxy_username.strip() and self.webshare_proxy_password.strip())

    @property
    def youtube_proxy_enabled(self) -> bool:
        return bool(self.youtube_proxy.strip())

    # Transactional email (Resend) for password-reset links. When resend_api_key
    # is empty (e.g. local dev) emails aren't sent — the reset link is logged to
    # the console instead so the flow stays fully testable. Used only by legacy
    # custom auth; in Supabase mode reset emails are sent by Supabase.
    resend_api_key: str = ""
    email_from: str = "TalkToFile <onboarding@resend.dev>"
    # Public base URL used to build links in emails. Defaults to the first
    # allowed origin (the frontend) when unset.
    frontend_url: str = ""
    reset_token_ttl_minutes: int = 30

    @property
    def public_base_url(self) -> str:
        return (self.frontend_url or self.origins[0]).rstrip("/")

    @property
    def supabase_enabled(self) -> bool:
        return bool(self.supabase_jwt_secret)


    class Config:
        env_file = ".env"
        extra = "ignore"

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",")]

    def limits_for_plan(self, plan: str) -> tuple[int, int]:
        """Return (max_files, max_file_size_mb) for the given plan."""
        if plan == "pro":
            return self.pro_max_files, self.pro_max_file_size_mb
        return self.free_max_files, self.free_max_file_size_mb

    def validate_for_runtime(self) -> None:
        """Refuse to run with insecure defaults outside development."""
        if self.environment != "development" and self.secret_key == DEFAULT_SECRET:
            raise RuntimeError(
                "SECRET_KEY is still the built-in default. Set a strong random SECRET_KEY "
                "in the environment before running outside development "
                "(e.g. `python -c \"import secrets;print(secrets.token_urlsafe(48))\"`)."
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
