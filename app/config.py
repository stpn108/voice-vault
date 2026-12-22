"""All environment configuration, read in one place (.claude/architecture.md §3)."""
import os
from dataclasses import dataclass
from urllib.parse import urlparse


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


class ConfigError(RuntimeError):
    """The configuration is not safe or complete enough to start a service."""


def _csv(name: str, default: str = "") -> tuple:
    raw = os.getenv(name) or default  # compose passes unset variables on as empty strings
    return tuple(v.strip() for v in raw.split(",") if v.strip())


def host_name(value: str) -> str:
    """A bare lowercase host name from a host, host:port or full URL (a pasted https://host/path works)."""
    value = value.strip().lower()
    if "://" in value:
        value = urlparse(value).netloc
    value = value.split("/")[0]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _int(name: str, default: int, minimum: int, maximum: int = None) -> int:
    """A whole number of at least `minimum` (and at most `maximum`). Empty means the default. A value
    outside the range stops the start instead of silently changing a safety gate."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got '{raw[:20]}'") from None
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be at most {maximum}, got {value}")
    return value


ANALYSIS_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def _effort() -> str:
    """Effort of the analysis (REQ-007); an unknown value stops the start instead of failing every run."""
    value = os.getenv("ANALYSIS_EFFORT", "").strip().lower() or "medium"
    if value not in ANALYSIS_EFFORTS:
        raise ConfigError(f"ANALYSIS_EFFORT must be one of {', '.join(ANALYSIS_EFFORTS)}, got '{value[:20]}'")
    return value


def _redact_terms() -> tuple:
    """The company's names (REQ-012), separated by ";". An entry too short to be a name stops the start; the
    error names its position, never its text."""
    terms = tuple(" ".join(t.split()) for t in (os.getenv("REDACT_TERMS") or "").split(";") if t.strip())
    for position, term in enumerate(terms, 1):
        if len(term) < 2:
            raise ConfigError(f"REDACT_TERMS entry {position} must have at least 2 characters")
    return terms


def _redact_key() -> str:
    """Key of the name fingerprints (REQ-015). A short key would make the fingerprints guessable."""
    value = os.getenv("REDACT_KEY", "").strip()
    if value and len(value) < 32:
        raise ConfigError("REDACT_KEY must have at least 32 characters, e.g. from: openssl rand -hex 32")
    return value


def _hosts(name: str) -> tuple:
    return tuple(h for h in (host_name(v) for v in _csv(name)) if h)


@dataclass(frozen=True)
class Config:
    plaud_token: str
    plaud_refresh_token: str
    plaud_api_base: str
    import_interval_minutes: int
    min_age_minutes: int
    stability_minutes: int
    permanent_delete_after_hours: int
    min_speakers_named_percent: int
    speaker_naming_wait_days: int
    delete_enabled: bool
    store_audio: bool
    token_warn_days: int
    max_trash_per_cycle: int
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    mail_from: str
    mail_to: str
    ui_lang: str
    ui_allowed_hosts: tuple
    mcp_tokens: tuple
    mcp_allowed_hosts: tuple
    mcp_allowed_origins: tuple
    mcp_public_url: str
    mcp_oauth_client_id: str
    mcp_oauth_client_secret: str
    mcp_oauth_password: str
    mcp_oauth_redirect_uris: tuple
    mcp_trust_forwarded_for: bool
    anthropic_api_key: str
    analysis_model: str
    analysis_effort: str
    analysis_lookback_days: int
    analysis_max_recordings: int
    analysis_max_requests: int
    redact_terms: tuple = ()
    redact_key: str = ""
    knowledge_enabled: bool = True  # the lexicon run (REQ-016) when an API key is set
    knowledge_max_recordings: int = 5
    knowledge_max_requests: int = 20
    documentation_enabled: bool = True  # the documentation run (REQ-017) when an API key is set
    documentation_max_requests: int = 40
    solo_decision_hours: int = 24


def load_config() -> Config:
    return Config(
        plaud_token=os.getenv("PLAUD_TOKEN", "").strip(),
        plaud_refresh_token=os.getenv("PLAUD_REFRESH_TOKEN", "").strip(),
        plaud_api_base=os.getenv("PLAUD_API_BASE", "https://api-euc1.plaud.ai").rstrip("/"),
        import_interval_minutes=_int("IMPORT_INTERVAL_MINUTES", 10, 1),
        min_age_minutes=_int("MIN_AGE_MINUTES", 1, 1),
        stability_minutes=_int("STABILITY_MINUTES", 10, 1),
        permanent_delete_after_hours=_int("PERMANENT_DELETE_AFTER_HOURS", 0, 0),
        min_speakers_named_percent=_int("MIN_SPEAKERS_NAMED_PERCENT", 60, 0, 100),
        speaker_naming_wait_days=_int("SPEAKER_NAMING_WAIT_DAYS", 7, 0),
        delete_enabled=_bool("PLAUD_DELETE_ENABLED", False),
        store_audio=_bool("STORE_AUDIO", False),
        token_warn_days=_int("TOKEN_WARN_DAYS", 5, 0),
        max_trash_per_cycle=_int("MAX_TRASH_PER_CYCLE", 20, 1),
        smtp_host=os.getenv("SMTP_HOST", ""),
        smtp_port=int(os.getenv("SMTP_PORT", "587")),
        smtp_user=os.getenv("SMTP_USER", ""),
        smtp_password=os.getenv("SMTP_PASSWORD", ""),
        mail_from=os.getenv("MAIL_FROM", ""),
        mail_to=os.getenv("MAIL_TO", ""),
        ui_lang=os.getenv("UI_LANG", "de").strip() or "de",
        ui_allowed_hosts=tuple(h.strip() for h in os.getenv("UI_ALLOWED_HOSTS", "").split(",") if h.strip()),
        mcp_tokens=_csv("MCP_TOKENS"),
        mcp_allowed_hosts=_hosts("MCP_ALLOWED_HOSTS"),
        mcp_allowed_origins=_csv("MCP_ALLOWED_ORIGINS"),
        mcp_public_url=os.getenv("MCP_PUBLIC_URL", "").strip().rstrip("/"),
        mcp_oauth_client_id=os.getenv("MCP_OAUTH_CLIENT_ID", "").strip(),
        mcp_oauth_client_secret=os.getenv("MCP_OAUTH_CLIENT_SECRET", "").strip(),
        mcp_oauth_password=os.getenv("MCP_OAUTH_PASSWORD", ""),
        mcp_oauth_redirect_uris=_csv("MCP_OAUTH_REDIRECT_URIS", "https://claude.ai/api/mcp/auth_callback"),
        mcp_trust_forwarded_for=_bool("MCP_TRUST_FORWARDED_FOR", False),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        analysis_model=os.getenv("ANALYSIS_MODEL", "").strip() or "claude-opus-5-5",
        analysis_effort=_effort(),
        analysis_lookback_days=_int("ANALYSIS_LOOKBACK_DAYS", 7, 1),
        analysis_max_recordings=_int("ANALYSIS_MAX_RECORDINGS", 5, 1, 20),
        analysis_max_requests=_int("ANALYSIS_MAX_REQUESTS", 40, 1, 200),
        redact_terms=_redact_terms(),
        redact_key=_redact_key(),
        knowledge_enabled=_bool("KNOWLEDGE_ENABLED", True),
        knowledge_max_recordings=_int("KNOWLEDGE_MAX_RECORDINGS", 5, 1, 20),
        knowledge_max_requests=_int("KNOWLEDGE_MAX_REQUESTS", 20, 1, 200),
        documentation_enabled=_bool("DOCUMENTATION_ENABLED", True),
        documentation_max_requests=_int("DOCUMENTATION_MAX_REQUESTS", 40, 1, 200),
        solo_decision_hours=_int("SOLO_DECISION_HOURS", 24, 1),
    )
