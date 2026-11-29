"""Gemini client for structured extraction. It reads documents; it never judges anyone.

Keys come from `Settings.gemini_keys` and rotate per request (request n starts on key n mod k); on a
429 / quota error the request moves on to the next key. Keys are never printed, logged or put in
exception messages. One client may be shared by several threads (the reader runs its LLM steps
concurrently). Models come from Settings (`gemini_model`, `gemini_second_model`,
`gemini_fallback_models`); a request may name one (`extract(..., model=...)`). Falling back to another
model after a request's retries is the reader's job (reader.RetryingLlm), so it knows which model read.
"""

import threading
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from auditclue.config import DEFAULT_GEMINI_MODEL, Settings

DEFAULT_MODEL = DEFAULT_GEMINI_MODEL  # an explicit name: the -latest aliases 404 on some API versions
REQUEST_TIMEOUT_MS = 240_000  # one document read; a hung request must not hold a worker for ever

SYSTEM_PROMPT = """You read company documents for an audit and extract facts as structured data.
Rules:
- Extract only what the document states. Do not infer, guess or add anything that is not written.
- For every fact, quote the passage it comes from verbatim (copy the exact words, at most two sentences).
- Name people and companies exactly as written, including any ID in brackets such as (p-00123).
- Never assess wrongdoing, guilt, intent, fraud or suspicion; do not characterise anyone's conduct.
  Report statements neutrally, e.g. "says she signed for the delivery", "asks for payment today".
- If the document states nothing relevant, return an empty list."""


class LlmUnavailable(RuntimeError):
    """The LLM cannot be used right now (every key over quota, or a run's call budget spent)."""


class LlmQuotaExhausted(LlmUnavailable):
    """Every key answered 429 on this call. Transient: worth one more try after a short wait."""


def _is_quota_error(error: Exception) -> bool:
    if getattr(error, "code", None) == 429 or getattr(error, "status_code", None) == 429:
        return True
    text = str(error)
    return "RESOURCE_EXHAUSTED" in text or "429" in text.split(" ", 1)[0]


def is_transient(error: BaseException) -> bool:
    """A 429, a 5xx or a timeout: the same call may well work a moment later. A spent call budget
    (`LlmUnavailable` other than `LlmQuotaExhausted`) and any 4xx other than 429 are not transient."""
    if isinstance(error, LlmQuotaExhausted) or (isinstance(error, Exception) and _is_quota_error(error)):
        return True
    if isinstance(error, LlmUnavailable):
        return False
    code = getattr(error, "code", None) or getattr(error, "status_code", None)
    if isinstance(code, int) and 500 <= code < 600:
        return True
    if isinstance(error, TimeoutError) or "timeout" in type(error).__name__.lower():
        return True
    text = str(error)
    return any(word in text for word in ("UNAVAILABLE", "DEADLINE_EXCEEDED", "INTERNAL")) or \
        text.split(" ", 1)[0] in ("500", "502", "503", "504")


def _default_factory(api_key: str) -> Any:
    from google import genai

    # the preview models and structured output are served on v1beta (this SDK defaults to v1)
    return genai.Client(api_key=api_key, http_options={"api_version": "v1beta", "timeout": REQUEST_TIMEOUT_MS})


class GeminiClient:
    """`extract(parts, schema)` returns an instance of `schema` (a pydantic model).

    `parts` items are strings, `(bytes, mime_type)` tuples, or ready `google.genai.types.Part`s.
    `client_factory(api_key)` builds the SDK client; tests inject a fake.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        model: str | None = None,
        client_factory: Callable[[str], Any] | None = None,
    ):
        if not settings.gemini_keys:
            raise ValueError("no Gemini API key configured (GEMINI_API_KEY)")
        self.model = model or settings.gemini_model
        self.second_model = settings.gemini_second_model
        self.fallback_models = list(settings.gemini_fallback_models)
        self._keys = list(settings.gemini_keys)
        self._factory = client_factory or _default_factory
        self._clients: dict[int, Any] = {}
        self._requests = 0
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"GeminiClient(model={self.model!r}, keys={len(self._keys)})"

    def _client(self, index: int) -> Any:
        with self._lock:
            if index not in self._clients:
                self._clients[index] = self._factory(self._keys[index])
            return self._clients[index]

    def extract(self, parts: list, schema: type[BaseModel], *, model: str | None = None,
                system_instruction: str | None = None) -> BaseModel:
        """`system_instruction` replaces SYSTEM_PROMPT (task 65: the case briefing, which explains and never decides)."""
        from google.genai import types

        contents = [self._part(part, types) for part in parts]
        config = types.GenerateContentConfig(
            system_instruction=system_instruction or SYSTEM_PROMPT,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.0,
        )
        with self._lock:
            start = self._requests % len(self._keys)
            self._requests += 1
        for step in range(len(self._keys)):
            index = (start + step) % len(self._keys)
            try:
                response = self._client(index).models.generate_content(
                    model=model or self.model, contents=contents, config=config
                )
            except Exception as error:  # noqa: BLE001 - the SDK raises several error types
                if _is_quota_error(error):
                    continue
                raise
            parsed = getattr(response, "parsed", None)
            if isinstance(parsed, schema):
                return parsed
            return schema.model_validate_json(response.text or "{}")
        raise LlmQuotaExhausted(f"all {len(self._keys)} Gemini key(s) hit their quota (HTTP 429)")

    @staticmethod
    def _part(part: Any, types: Any) -> Any:
        if isinstance(part, tuple):
            data, mime_type = part
            return types.Part.from_bytes(data=data, mime_type=mime_type)
        return part
