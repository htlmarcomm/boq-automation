"""Application settings. backend/.env wins; environment variables fill in what it leaves out.

.env is read first on purpose: a machine-wide variable with the same name (another tool's
GEMINI_API_KEY, for example) must never silently replace this project's own setting.
"""
import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# Found next to the code, whichever folder the server is started from. Tests point this elsewhere.
ENV_FILE = os.environ.get("BOQ_ENV_FILE", str(Path(__file__).resolve().parents[2] / ".env"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings,
                                   file_secret_settings):
        return init_settings, dotenv_settings, env_settings, file_secret_settings

    database_url: str = "sqlite:///./data/boq.db"
    storage_dir: Path = Path("./data/storage")
    # Kytes BOQ Import template (.xlsm) used when none was uploaded on the Export page.
    kytes_template_path: str = ""
    # The Kytes template's sheets are password protected. True (default): the exported file has the
    # protection removed so it can be edited after download. False: the template's protection is kept.
    kytes_unprotect: bool = True
    # True (default): the Kytes export is written twice over, once under a "Supply" heading with only
    # the supply components and once under an "Installation" heading with only the installation ones
    # (a BOQ item with both kinds appears in both). False: one tree, each item with all its components.
    kytes_split_supply_installation: bool = True

    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "medium"
    ai_mode: str = "auto"  # auto | claude | openai | gemini | mock
    ai_provider: str = "anthropic"  # anthropic | openai | gemini: which key "auto" looks for

    openai_api_key: str | None = None
    openai_model: str = "gpt-5.5"

    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.8-flash"

    # Lines sent to the AI provider at the same time. 1 = one after another (the old behaviour).
    ai_concurrency: int = 6
    # A call that takes longer than this fails over to rule scoring instead of stalling the job.
    ai_timeout_seconds: int = 60
    # Mapping runs (projects) processed at the same time; others wait in the queue. Each run
    # still sends up to AI_CONCURRENCY lines at once, so the provider sees at most the product.
    max_concurrent_jobs: int = 2
    # After this many AI failures in a row (provider down or overloaded), the rest of the job
    # uses rule scoring straight away. Those lines are flagged for manual review as usual.
    ai_failure_limit: int = 3

    embedding_backend: str = "lsa"  # lsa | sentence-transformers
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"

    # Brands whose components are never suggested, chosen, replaced in, approved or exported (see
    # services/item_master/exclusions.py). Comma-separated; empty turns the rule off.
    excluded_brands: str = "Daikin"
    # Model series of the excluded brands that the Item Master does not reveal (it finds most itself).
    excluded_model_prefixes: str = ""
    # Further words treated exactly like an excluded brand, in any spelling ("Multikit", "Multi Kit",
    # "MULTI-KIT"): records naming them are never used, and a BOQ line naming them gets no new mapping.
    excluded_terms: str = "Multikit"
    # JSON list replacing, disabling or adding business mapping rules (services/ai_matching/rules.py).
    mapping_rules_json: str = ""
    # The plain-language mapping logic document the engineers edit (services/ai_matching/logic_doc.py).
    # Empty = mapping_logic.md next to the backend folder.
    mapping_logic_path: str = ""
    enabled_cost_sheet_types: str = "Highside Supply,Highside Installation,Lowside Supply,Lowside Installation"
    cors_origins: str = "http://localhost:5173"

    default_confidence_threshold: int = 75
    # Evidence-based auto-approval (services/ai_matching/confidence.py). A component is approved
    # without a human only when every hard check passes, nothing is unresolved, and its evidence-
    # based confidence reaches this threshold. Each run can change both.
    auto_approve_enabled: bool = True
    auto_approve_threshold: int = 85
    # Add every component that passes the hard checks straight away (no review queue); lines with no
    # reliable match stay unmatched, and everything is checked in the final BOQ review. Each run can
    # change it. Off = only evidence that reaches AUTO_APPROVE_THRESHOLD is added automatically.
    add_all_matches: bool = True
    # In that mode, a match whose evidence-based confidence is below this is too weak to add: the
    # line keeps it as the closest candidate and lists the gap as unmatched.
    add_min_confidence: int = 45
    # JSON overriding the confidence factor weights, e.g. {"history": 30, "technical": 30}, for calibration.
    confidence_weights_json: str = ""
    default_max_candidates: int = 5

    # ---- authentication ----
    # Signs access tokens. Set a long random value in backend/.env (never in frontend code):
    #   python -c "import secrets; print(secrets.token_urlsafe(64))"
    # When unset a random key is made at startup: everyone stays signed in across a restart
    # (refresh tokens live in the database) but access tokens issued before it stop working.
    jwt_secret_key: str | None = None
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "boq-automation"
    access_token_expire_minutes: int = 15
    # "Keep me signed in": the refresh token lasts this long and survives closing the browser.
    refresh_token_expire_days: int = 14
    # Without "keep me signed in": a browser-session cookie, and the server ends it after this.
    session_refresh_expire_hours: int = 12
    # Secure cookies need HTTPS. Set true in production; false only for http://localhost.
    auth_cookie_secure: bool = False
    auth_cookie_samesite: str = "strict"
    # Comma-separated email domains an account may use, e.g. "yourcompany.com". Empty = any.
    allowed_email_domains: str = ""
    password_min_length: int = 10
    # Failed sign-ins allowed per account and per address within the window, then refused.
    login_max_attempts: int = 5
    login_ip_max_attempts: int = 20
    login_window_seconds: int = 900
    max_upload_mb: int = 100
    # JSON overriding which permissions each role has, e.g. {"boq_user": ["boq:view", ...]}.
    role_permissions_json: str = ""

    @property
    def allowed_domains(self) -> list[str]:
        return [d.strip().lower().lstrip("@") for d in self.allowed_email_domains.split(",") if d.strip()]

    @property
    def enabled_types(self) -> list[str]:
        return [t.strip() for t in self.enabled_cost_sheet_types.split(",") if t.strip()]

    @property
    def resolved_ai_mode(self) -> str:
        if self.ai_mode != "auto":
            return self.ai_mode
        if self.ai_provider == "openai":
            return "openai" if self.openai_api_key else "mock"
        if self.ai_provider == "gemini":
            return "gemini" if self.gemini_api_key else "mock"
        return "claude" if self.anthropic_api_key else "mock"

    @property
    def active_model(self) -> str:
        mode = self.resolved_ai_mode
        return {"claude": self.anthropic_model, "openai": self.openai_model, "gemini": self.gemini_model}.get(mode, "")


@lru_cache
def get_settings() -> Settings:
    return Settings()
