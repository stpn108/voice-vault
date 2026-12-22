"""Configuration defaults (REQ-001): safe by default."""
from pathlib import Path

import pytest

from config import load_config

REPO = Path(__file__).resolve().parents[2]
ENV_KEYS = ["PLAUD_DELETE_ENABLED", "STORE_AUDIO", "MIN_AGE_MINUTES", "IMPORT_INTERVAL_MINUTES",
            "PERMANENT_DELETE_AFTER_HOURS", "TOKEN_WARN_DAYS", "MIN_SPEAKERS_NAMED_PERCENT",
            "SPEAKER_NAMING_WAIT_DAYS", "ANTHROPIC_API_KEY", "ANALYSIS_MODEL", "ANALYSIS_EFFORT",
            "ANALYSIS_LOOKBACK_DAYS", "ANALYSIS_MAX_RECORDINGS", "ANALYSIS_MAX_REQUESTS"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


@pytest.mark.parametrize("field,expected", [
    ("delete_enabled", False),   # shadow mode until switched on
    ("store_audio", False),      # REQ-001 criterion 2
    ("min_age_minutes", 1),  # D-022: right away
    ("permanent_delete_after_hours", 0),  # D-022: right after the trash step
    ("min_speakers_named_percent", 60),  # D-041
    ("speaker_naming_wait_days", 7),  # D-024
    ("import_interval_minutes", 10),
    ("token_warn_days", 5),
    ("anthropic_api_key", ""),  # REQ-007: analysis off until a key is set
    ("analysis_model", "claude-opus-5-5"),
    ("analysis_effort", "medium"),
    ("analysis_lookback_days", 7),
    ("analysis_max_recordings", 5),
    ("analysis_max_requests", 40),
])
def test_req_001_defaults(field, expected):
    assert getattr(load_config(), field) == expected


@pytest.mark.parametrize("value,expected", [("true", True), ("1", True), ("YES", True), ("false", False), ("", False)])
def test_delete_flag_parsing(monkeypatch, value, expected):
    monkeypatch.setenv("PLAUD_DELETE_ENABLED", value)
    assert load_config().delete_enabled is expected


def test_refresh_token_is_read_and_stripped(monkeypatch):
    monkeypatch.setenv("PLAUD_REFRESH_TOKEN", "  abc  ")
    assert load_config().plaud_refresh_token == "abc"


@pytest.mark.parametrize("value", [None, ""])
def test_redirect_uris_fall_back_to_the_claude_callback_when_unset_or_empty(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("MCP_OAUTH_REDIRECT_URIS", raising=False)
    else:
        monkeypatch.setenv("MCP_OAUTH_REDIRECT_URIS", value)
    assert load_config().mcp_oauth_redirect_uris == ("https://claude.ai/api/mcp/auth_callback",)


def test_redirect_uris_can_be_extended(monkeypatch):
    monkeypatch.setenv("MCP_OAUTH_REDIRECT_URIS", "https://claude.ai/api/mcp/auth_callback, http://localhost/callback")
    assert load_config().mcp_oauth_redirect_uris == ("https://claude.ai/api/mcp/auth_callback", "http://localhost/callback")


@pytest.mark.parametrize("value", ["extreme", "0"])
def test_req_007_unknown_effort_stops_the_start(monkeypatch, value):
    from config import ConfigError
    monkeypatch.setenv("ANALYSIS_EFFORT", value)
    with pytest.raises(ConfigError):
        load_config()


@pytest.mark.parametrize("name, default", [
    ("KNOWLEDGE_ENABLED", "true"), ("KNOWLEDGE_MAX_RECORDINGS", "5"), ("KNOWLEDGE_MAX_REQUESTS", "20"),
    ("DOCUMENTATION_ENABLED", "true"), ("DOCUMENTATION_MAX_REQUESTS", "40"), ("SOLO_DECISION_HOURS", "24"),
])
@pytest.mark.skipif(not (REPO / "docker-compose.yml").exists(),
                    reason="the test container mounts only app/; the CI checkout has the file")
def test_req_016_and_req_017_settings_reach_the_app_container(name, default):
    app_service = (REPO / "docker-compose.yml").read_text(encoding="utf-8").split("\n  app:\n")[1].split("healthcheck:")[0]
    assert f"      {name}: ${{{name}:-{default}}}\n" in app_service
    assert f"\n{name}={default}\n" in (REPO / ".env.example").read_text(encoding="utf-8")
