"""Settings from the environment and per-dataset case directories."""

import os
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parents[1]
DATASETS = ("practice", "final")
CASE_SUBDIRS = ("raw", "records", "documents", "db", "state")
DEFAULT_BASE_URL = "https://audit-clue.exe.xyz"


class Settings(BaseModel):
    token: str
    gemini_keys: list[str]
    base_url: str = DEFAULT_BASE_URL


def load_settings(env_path: Path | None = None) -> Settings:
    """Read settings from a .env file, falling back to the process environment.

    The file is `env_path` if given, else the path in AUDIT_CLUE_ENV_FILE (a secrets file kept outside the
    repo, read in place and never copied), else `.env` at the repo root.
    """
    if env_path is not None:
        path = env_path
    elif os.environ.get("AUDIT_CLUE_ENV_FILE"):
        path = Path(os.environ["AUDIT_CLUE_ENV_FILE"])
        if not path.is_file():
            raise FileNotFoundError(f"AUDIT_CLUE_ENV_FILE points to a missing file: {path}")
    else:
        path = REPO_ROOT / ".env"
    values = {**os.environ, **{k: v for k, v in dotenv_values(path).items() if v is not None}}
    keys = [values.get(name, "") for name in ("GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK")]
    return Settings(
        token=values.get("AUDIT_CLUE_TOKEN", ""),
        gemini_keys=[key for key in keys if key],
        base_url=values.get("AUDIT_CLUE_BASE_URL") or DEFAULT_BASE_URL,
    )


def case_dir(dataset: str) -> Path:
    """Return data/<dataset>/ (root overridable via AUDIT_CLUE_DATA_DIR), creating its subfolders."""
    if dataset not in DATASETS:
        raise ValueError(f"unknown dataset {dataset!r}; expected one of {DATASETS}")
    root = Path(os.environ.get("AUDIT_CLUE_DATA_DIR") or REPO_ROOT / "data")
    path = root / dataset
    for sub in CASE_SUBDIRS:
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path
