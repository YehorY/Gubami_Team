"""Gemini client: structured output, key fallback on quota errors, no network in tests."""

import pytest
from pydantic import BaseModel

from auditclue.config import Settings
from auditclue.gemini import DEFAULT_MODEL, SYSTEM_PROMPT, GeminiClient


class Answer(BaseModel):
    text: str


class QuotaError(Exception):
    code = 429


class FakeResponse:
    def __init__(self, text):
        self.text = text
        self.parsed = None


class FakeModels:
    def __init__(self, key, log, fail_keys):
        self.key, self.log, self.fail_keys = key, log, fail_keys

    def generate_content(self, *, model, contents, config):
        self.log.append((self.key, model, contents, config))
        if self.key in self.fail_keys:
            raise QuotaError("RESOURCE_EXHAUSTED")
        return FakeResponse('{"text": "ok"}')


def factory(log, fail_keys=()):
    def make(api_key):
        client = type("FakeClient", (), {})()
        client.models = FakeModels(api_key, log, set(fail_keys))
        return client

    return make


SETTINGS = Settings(token="t", gemini_keys=["key-one", "key-two"])


def test_extract_returns_schema_instance_with_structured_config():
    log = []
    client = GeminiClient(SETTINGS, client_factory=factory(log))
    assert client.extract(["hello"], Answer) == Answer(text="ok")
    key, model, contents, config = log[0]
    assert (key, model) == ("key-one", DEFAULT_MODEL) and DEFAULT_MODEL == "gemini-3.1-pro-preview"
    assert config.response_mime_type == "application/json"
    assert config.response_schema is Answer
    assert "hello" in contents


def test_falls_back_to_next_key_on_quota_error():
    log = []
    client = GeminiClient(SETTINGS, client_factory=factory(log, fail_keys={"key-one"}))
    assert client.extract(["x"], Answer).text == "ok"
    assert [entry[0] for entry in log] == ["key-one", "key-two"]
    assert client.extract(["y"], Answer).text == "ok"
    assert log[-1][0] == "key-two"  # the next request starts on the next key and it works
    assert client.extract(["z"], Answer).text == "ok"
    assert [entry[0] for entry in log[-2:]] == ["key-one", "key-two"]  # key-one is tried again, then key-two


def test_all_keys_exhausted_raises_without_leaking_keys():
    client = GeminiClient(SETTINGS, client_factory=factory([], fail_keys={"key-one", "key-two"}))
    with pytest.raises(RuntimeError) as error:
        client.extract(["x"], Answer)
    assert "key-one" not in str(error.value) and "key-two" not in str(error.value)
    assert "key-one" not in repr(client)


def test_other_errors_are_not_retried_on_the_next_key():
    log = []

    def make(api_key):
        client = type("FakeClient", (), {})()

        class Models:
            def generate_content(self, **kwargs):
                log.append(api_key)
                raise ValueError("bad request")

        client.models = Models()
        return client

    with pytest.raises(ValueError):
        GeminiClient(SETTINGS, client_factory=make).extract(["x"], Answer)
    assert log == ["key-one"]


def test_requires_a_key():
    with pytest.raises(ValueError):
        GeminiClient(Settings(token="t", gemini_keys=[]), client_factory=factory([]))


def test_prompt_forbids_judgement():
    text = SYSTEM_PROMPT.lower()
    assert "only what the document states" in text
    assert "quote" in text
    assert "never assess wrongdoing" in text and "guilt" in text


def test_bytes_part_is_sent_as_inline_pdf():
    log = []
    client = GeminiClient(SETTINGS, client_factory=factory(log))
    client.extract(["read this", (b"%PDF-1.4 x", "application/pdf")], Answer)
    part = log[0][2][1]
    assert part.inline_data.mime_type == "application/pdf" and part.inline_data.data == b"%PDF-1.4 x"


def test_default_client_uses_api_v1beta(monkeypatch):
    from auditclue import gemini

    seen = {}

    class Client:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    import google.genai

    monkeypatch.setattr(google.genai, "Client", Client)
    gemini._default_factory("key-x")
    assert seen["http_options"]["api_version"] == "v1beta"


def test_all_keys_over_quota_is_a_transient_unavailability():
    from auditclue.gemini import LlmQuotaExhausted, LlmUnavailable, is_transient

    client = GeminiClient(SETTINGS, client_factory=factory([], fail_keys={"key-one", "key-two"}))
    with pytest.raises(LlmQuotaExhausted) as error:
        client.extract(["x"], Answer)
    assert isinstance(error.value, LlmUnavailable) and is_transient(error.value)
    assert not is_transient(LlmUnavailable("LLM call budget for this run is spent"))
    assert not is_transient(ValueError("400 bad request"))


def test_default_client_has_a_request_timeout(monkeypatch):
    from auditclue import gemini

    seen = {}

    class Client:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    import google.genai

    monkeypatch.setattr(google.genai, "Client", Client)
    gemini._default_factory("key-x")
    assert seen["http_options"]["timeout"] >= 60_000


# --- task 24: key rotation, configurable models --------------------------------------------------


def test_keys_rotate_per_request_instead_of_latching_on_one():
    log = []
    client = GeminiClient(SETTINGS, client_factory=factory(log))
    for _ in range(4):
        client.extract(["x"], Answer)
    assert [entry[0] for entry in log] == ["key-one", "key-two", "key-one", "key-two"]


def test_rotation_is_even_across_threads():
    import threading

    log = []
    client = GeminiClient(SETTINGS, client_factory=factory(log))
    threads = [threading.Thread(target=client.extract, args=(["x"], Answer)) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    keys = [entry[0] for entry in log]
    assert keys.count("key-one") == keys.count("key-two") == 5


def test_models_are_configurable_and_a_request_may_name_one():
    from auditclue.config import Settings

    settings = Settings(token="t", gemini_keys=["key-one"], gemini_model="model-alpha",
                        gemini_second_model="model-beta", gemini_fallback_models=["model-gamma"])
    log = []
    client = GeminiClient(settings, client_factory=factory(log))
    assert (client.model, client.second_model, client.fallback_models) == ("model-alpha", "model-beta",
                                                                          ["model-gamma"])
    client.extract(["x"], Answer)
    client.extract(["x"], Answer, model="model-gamma")
    assert [entry[1] for entry in log] == ["model-alpha", "model-gamma"]
    assert GeminiClient(settings, model="model-delta", client_factory=factory([])).model == "model-delta"


def test_default_models_are_two_different_models():
    client = GeminiClient(SETTINGS, client_factory=factory([]))
    assert client.model == DEFAULT_MODEL and client.second_model and client.second_model != client.model
    assert client.model not in client.fallback_models and client.second_model not in client.fallback_models


def test_models_come_from_the_environment(tmp_path, monkeypatch):
    from auditclue.config import load_settings

    for name in ("GEMINI_MODEL", "GEMINI_SECOND_MODEL", "GEMINI_FALLBACK_MODELS"):
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=invented-key\nGEMINI_MODEL=model-alpha\nGEMINI_SECOND_MODEL=model-beta\n"
                   "GEMINI_FALLBACK_MODELS=model-gamma, model-delta\n")
    settings = load_settings(env)
    assert (settings.gemini_model, settings.gemini_second_model) == ("model-alpha", "model-beta")
    assert settings.gemini_fallback_models == ["model-gamma", "model-delta"]
    plain = tmp_path / "plain.env"
    plain.write_text("GEMINI_API_KEY=invented-key\n")
    defaults = load_settings(plain)
    assert defaults.gemini_model == DEFAULT_MODEL and defaults.gemini_second_model != DEFAULT_MODEL
    assert "invented-key" not in repr(settings)
