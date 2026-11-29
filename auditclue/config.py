"""Settings from the environment and per-dataset case directories."""

import os
from pathlib import Path

from dotenv import dotenv_values
from typing import Literal

from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parents[1]
DATASETS = ("practice", "final")
CASE_SUBDIRS = ("raw", "records", "documents", "db", "state")
DEFAULT_BASE_URL = "https://audit-clue.exe.xyz"
# Gemini models (all listed for this key on 28 Nov). The primary reads every document; a document with no
# text layer (photo, scan) is read a second time by a DIFFERENT model; on 429/5xx/timeout after the
# retries a reading falls back to the next model of [primary, second, *fallbacks] it has not used.
DEFAULT_GEMINI_MODEL = "gemini-3.1-pro-preview"  # an explicit name: the -latest aliases 404 on some API versions
DEFAULT_GEMINI_SECOND_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_FALLBACK_MODELS = ("gemini-3.5-flash", "gemini-3.7-flash")


class Settings(BaseModel):
    """Secrets are plain strings for callers but never shown by repr()/str()."""

    token: str = Field(repr=False)
    gemini_keys: list[str] = Field(repr=False)
    base_url: str = DEFAULT_BASE_URL
    tavily_key: str = Field(default="", repr=False)
    gemini_model: str = DEFAULT_GEMINI_MODEL
    gemini_second_model: str = DEFAULT_GEMINI_SECOND_MODEL
    gemini_fallback_models: list[str] = Field(default_factory=lambda: list(DEFAULT_GEMINI_FALLBACK_MODELS))
    # The reader's LLM pass: documents read concurrently, and failed batches before one is unreadable.
    llm_workers: int = Field(default=6, ge=1)
    llm_max_attempts: int = Field(default=3, ge=1)
    # Second factor for the auditor's accusation batch (auditclue.api). "offline" is the default;
    # "vonage" sends a real SMS through Vonage Verify v2 and must be chosen explicitly.
    twofa_mode: Literal["offline", "vonage"] = "offline"
    vonage_api_key: str = Field(default="", repr=False)
    vonage_api_secret: str = Field(default="", repr=False)
    vonage_verify_to: str = Field(default="", repr=False)  # the auditor's phone number, E.164
    vonage_brand: str = "Audit Clue"
    # The API server's (auditclue.api) bearer token for the auditor's UI. Never the organisers'
    # AUDIT_CLUE_TOKEN: the server refuses to start if the two are equal.
    ui_token: str = Field(default="", repr=False)
    cors_origins: list[str] = Field(default_factory=list)  # empty: auditclue.api's defaults


def _positive(text: str | None, default: int) -> int:
    try:
        return max(1, int(text)) if text else default
    except ValueError:
        return default


def load_settings(env_path: Path | None = None) -> Settings:
    """Read settings from the process environment, falling back to a .env file (default: repo root). The process
    environment wins (task 40), as usual: an operator can override a value from the shell, e.g. point
    AUDIT_CLUE_BASE_URL at a local stub, without editing the repo's .env."""
    path = env_path if env_path is not None else REPO_ROOT / ".env"
    values = {**{k: v for k, v in dotenv_values(path).items() if v is not None}, **os.environ}
    keys = [values.get(name, "") for name in ("GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK")]
    return Settings(
        token=values.get("AUDIT_CLUE_TOKEN", ""),
        gemini_keys=[key for key in keys if key],
        base_url=values.get("AUDIT_CLUE_BASE_URL") or DEFAULT_BASE_URL,
        tavily_key=values.get("TAVILY_API_KEY", ""),
        gemini_model=values.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL,
        gemini_second_model=values.get("GEMINI_SECOND_MODEL") or DEFAULT_GEMINI_SECOND_MODEL,
        gemini_fallback_models=[name.strip() for name in values["GEMINI_FALLBACK_MODELS"].split(",") if name.strip()]
        if values.get("GEMINI_FALLBACK_MODELS") else list(DEFAULT_GEMINI_FALLBACK_MODELS),
        llm_workers=_positive(values.get("AUDIT_CLUE_LLM_WORKERS"), 6),
        llm_max_attempts=_positive(values.get("AUDIT_CLUE_LLM_MAX_ATTEMPTS"), 3),
        twofa_mode=values.get("AUDIT_CLUE_TWOFA") or "offline",
        vonage_api_key=values.get("VONAGE_API_KEY", ""),
        vonage_api_secret=values.get("VONAGE_API_SECRET", ""),
        vonage_verify_to=values.get("VONAGE_VERIFY_TO", ""),
        vonage_brand=values.get("VONAGE_BRAND") or "Audit Clue",
        ui_token=values.get("AUDITCLUE_UI_TOKEN", ""),
        cors_origins=[o.strip() for o in (values.get("AUDITCLUE_CORS_ORIGINS") or "").split(",") if o.strip()],
    )


ENV_PREFIX = "AUDIT_CLUE_"
ENV_NOT_EXPORTED = ("AUDIT_CLUE_TOKEN",)  # a secret: `load_settings` reads it from .env; never put into os.environ


def load_env_file(env_path: Path | None = None) -> list[str]:
    """Task 56: put every AUDIT_CLUE_* setting of the repo's .env into os.environ when the process environment does not
    set it already (the process environment wins, task 40), so the loop, the sender, the reader and a standby re-ingest
    all read the same ingest/register/LLM overrides whichever terminal they start in. The organiser token stays out
    of os.environ (`load_settings` reads it). Returns the names set (never the values)."""
    path = env_path if env_path is not None else REPO_ROOT / ".env"
    if not Path(path).is_file():
        return []
    names = []
    for key, value in dotenv_values(path).items():
        if key.startswith(ENV_PREFIX) and value is not None and key not in ENV_NOT_EXPORTED and key not in os.environ:
            os.environ[key] = value
            names.append(key)
    return names


def case_dir(dataset: str) -> Path:
    """Return data/<dataset>/ (root overridable via AUDIT_CLUE_DATA_DIR), creating its subfolders."""
    if dataset not in DATASETS:
        raise ValueError(f"unknown dataset {dataset!r}; expected one of {DATASETS}")
    root = Path(os.environ.get("AUDIT_CLUE_DATA_DIR") or REPO_ROOT / "data")
    path = root / dataset
    for sub in CASE_SUBDIRS:
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path
