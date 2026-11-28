import pytest

from auditclue.config import Settings, case_dir, load_settings


def test_load_settings_reads_env_file(tmp_path, monkeypatch):
    for name in ("AUDIT_CLUE_TOKEN", "GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK", "AUDIT_CLUE_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("AUDIT_CLUE_TOKEN=t\nGEMINI_API_KEY=a\nGEMINI_API_KEY_FALLBACK=b\n")

    settings = load_settings(env)

    assert settings.token == "t"
    assert settings.gemini_keys == ["a", "b"]
    assert settings.base_url == "https://audit-clue.exe.xyz"


def test_case_dir_rejects_unknown_dataset():
    with pytest.raises(ValueError):
        case_dir("x")


def test_case_dir_creates_subfolders(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))

    path = case_dir("final")

    assert path == tmp_path / "final"
    for sub in ("raw", "records", "documents", "db", "state"):
        assert (path / sub).is_dir()


def test_load_settings_reads_tavily_key(tmp_path, monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("TAVILY_API_KEY=tv\n")
    assert load_settings(env).tavily_key == "tv"

    env.write_text("")
    assert load_settings(env).tavily_key == ""


def test_settings_repr_hides_secrets():
    settings = Settings(token="tok-secret", gemini_keys=["gem-secret"], tavily_key="tv-secret")
    for text in (repr(settings), str(settings)):
        assert "tok-secret" not in text and "gem-secret" not in text and "tv-secret" not in text
    assert settings.token == "tok-secret" and settings.gemini_keys == ["gem-secret"]
    assert settings.tavily_key == "tv-secret"


def test_process_environment_wins_over_env_file(tmp_path, monkeypatch):
    """Task 40: an operator overrides a value from the shell (e.g. a local stub) without editing the repo .env."""
    env = tmp_path / ".env"
    env.write_text("AUDIT_CLUE_BASE_URL=https://from-the-file.example\nAUDIT_CLUE_TOKEN=file-token\n")
    monkeypatch.setenv("AUDIT_CLUE_BASE_URL", "http://127.0.0.1:8799")
    monkeypatch.delenv("AUDIT_CLUE_TOKEN", raising=False)

    settings = load_settings(env)

    assert settings.base_url == "http://127.0.0.1:8799"
    assert settings.token == "file-token"  # the file still fills what the environment does not set
