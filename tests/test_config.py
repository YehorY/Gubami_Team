import pytest

from auditclue.config import case_dir, load_settings


def test_load_settings_reads_env_file(tmp_path, monkeypatch):
    for name in ("AUDIT_CLUE_TOKEN", "GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK", "AUDIT_CLUE_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("AUDIT_CLUE_TOKEN=t\nGEMINI_API_KEY=a\nGEMINI_API_KEY_FALLBACK=b\n")

    settings = load_settings(env)

    assert settings.token == "t"
    assert settings.gemini_keys == ["a", "b"]
    assert settings.base_url == "https://audit-clue.exe.xyz"


def test_load_settings_reads_env_file_named_by_variable(tmp_path, monkeypatch):
    for name in ("AUDIT_CLUE_TOKEN", "GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK"):
        monkeypatch.delenv(name, raising=False)
    secrets = tmp_path / "outside the repo.env"
    secrets.write_text("GEMINI_API_KEY=k1\n")
    monkeypatch.setenv("AUDIT_CLUE_ENV_FILE", str(secrets))

    assert load_settings().gemini_keys == ["k1"]

    monkeypatch.setenv("AUDIT_CLUE_ENV_FILE", str(tmp_path / "missing.env"))
    with pytest.raises(FileNotFoundError, match="AUDIT_CLUE_ENV_FILE"):
        load_settings()


def test_case_dir_rejects_unknown_dataset():
    with pytest.raises(ValueError):
        case_dir("x")


def test_case_dir_creates_subfolders(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))

    path = case_dir("final")

    assert path == tmp_path / "final"
    for sub in ("raw", "records", "documents", "db", "state"):
        assert (path / sub).is_dir()
