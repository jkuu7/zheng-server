"""Groq free-tier backup for the primary (Gemini) model client.

Wiring (see main.py): when GROQ_API_KEY is set, the primary client is
wrapped in FallbackModelClient. Every endpoint already calls
``model_client.generate(prompt)``, so no endpoint code changes.

Behaviour:
  - Primary succeeds -> return its text, exactly as before.
  - Primary fails with a rate-limit / server / timeout / auth error
    (or returns empty text) -> retry ONCE on Groq's OpenAI-compatible
    chat API and return that text.
  - Groq also fails -> raise a plain RuntimeError naming both errors
    (never any key), so existing endpoint error handling (502 JSON)
    takes over instead of crashing the server.
  - No GROQ_API_KEY -> main.py does not wrap at all; behaviour is
    identical to before this module existed.
  - No primary client (Gemini key missing) but GROQ_API_KEY set ->
    GroqClient is used on its own, so the service still has an LLM.

Env vars:
  GROQ_API_KEY     required to enable the backup (set in Render
                   dashboard by Zheng himself; never in code/chat)
  GROQ_MODEL       default "openai/gpt-oss-120b" (Groq production
                   model on the free plan as of 2026-12; the old
                   llama-3.3-70b-versatile left the free plan in
                   2026-08 and is enterprise-only now). For stronger
                   Chinese, "qwen/qwen3.8-27b" also exists on Groq
                   but is a preview model.
  GROQ_MAX_TOKENS  default 4096. Groq free plan is ~8K tokens/min
                   for these models, so the primary's 8192 output
                   cap could get the whole request rejected when the
                   prompt is long; 4096 keeps prompt+output inside.
  GROQ_TIMEOUT     seconds, default 60.
"""
import os

import requests

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_MODEL = "openai/gpt-oss-120b"

# Mirror of mingli_bench.models.base.ModelClient.SYSTEM_PROMPT, which
# is what the Gemini client sends as system instruction for every
# endpoint; the backup sends the same so prompts behave alike.
SYSTEM_PROMPT = "你是一位精通中国传统命理学的专家，包括八字命理、紫微斗数等。请根据给定的信息进行分析和回答。"

# HTTP statuses worth falling back on: timeout/conflict/rate-limit,
# auth (a dead Gemini key should not take the whole service down),
# and any server-side error.
_FALLBACK_STATUSES = {401, 403, 408, 409, 429}
_FALLBACK_ERROR_NAMES = {
    "ResourceExhausted",       # google.api_core 429
    "ServiceUnavailable",      # google.api_core 503
    "InternalServerError",     # google.api_core 500
    "DeadlineExceeded",        # google.api_core timeout
    "GatewayTimeout",
    "RateLimitError",
    "APITimeoutError",
    "APIConnectionError",
    "Timeout",
    "ConnectTimeout",
    "ReadTimeout",
    "ConnectionError",
}
_FALLBACK_MESSAGE_HINTS = (
    "429", "500", "502", "503", "504",
    "quota", "rate limit", "resource_exhausted", "resource exhausted",
    "unavailable", "deadline", "timed out", "timeout",
    "api key not valid", "permission denied",
)


def _should_fallback(error):
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(error, "code", None)
    if isinstance(status, int):
        return status in _FALLBACK_STATUSES or status >= 500
    if error.__class__.__name__ in _FALLBACK_ERROR_NAMES:
        return True
    message = str(error).lower()
    return any(hint in message for hint in _FALLBACK_MESSAGE_HINTS)


class GroqClient:
    """Minimal OpenAI-compatible client for Groq, same duck-typed
    interface the endpoints use: generate(prompt) -> str, model_name."""

    def __init__(self, api_key=None, model_name=None, temperature=0.0):
        self.api_key = api_key or os.environ.get("GROQ_API_KEY")
        if not self.api_key:
            raise ValueError("GROQ_API_KEY not set")
        self.model_name = (
            model_name or os.environ.get("GROQ_MODEL") or DEFAULT_GROQ_MODEL
        )
        self.temperature = temperature
        self.max_tokens = int(os.environ.get("GROQ_MAX_TOKENS", "4096"))
        self.timeout = float(os.environ.get("GROQ_TIMEOUT", "60"))
        self.config = {"provider": "groq"}

    def generate(self, prompt, **kwargs):
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": kwargs.get("temperature", self.temperature),
            "max_tokens": min(
                int(kwargs.get("max_tokens", self.max_tokens)),
                self.max_tokens,
            ),
        }
        if "gpt-oss" in self.model_name:
            # Reasoning models spend completion tokens thinking; low
            # effort leaves the budget for the actual answer and keeps
            # JSON outputs cleaner. Only gpt-oss accepts this field.
            payload["reasoning_effort"] = "low"
        response = requests.post(
            GROQ_CHAT_URL,
            headers={
                "Authorization": "Bearer " + self.api_key,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=self.timeout,
        )
        if response.status_code != 200:
            # Body may echo the request; keep only status + short text,
            # never headers (which would carry the key).
            raise RuntimeError(
                "Groq HTTP %s: %s"
                % (response.status_code, response.text[:200])
            )
        try:
            data = response.json()
            text = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise RuntimeError(
                "Groq 返回格式异常：%s" % response.text[:200]
            ) from error
        text = (text or "").strip()
        if not text:
            raise RuntimeError("Groq 返回空内容")
        return text

    def validate_api_key(self):
        return bool(self.api_key)

    def get_config(self):
        return {
            "model_name": self.model_name,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "provider": "groq",
        }


class FallbackModelClient:
    """Primary client with one Groq retry on transient failure."""

    def __init__(self, primary, groq_client):
        self.primary = primary
        self.groq = groq_client
        # Keep the primary's identity so /health and result["model"]
        # are unchanged; last_provider records who actually answered.
        self.model_name = primary.model_name
        self.temperature = getattr(primary, "temperature", None)
        self.max_tokens = getattr(primary, "max_tokens", None)
        self.config = getattr(primary, "config", {})
        self.last_provider = "primary"

    def generate(self, prompt, **kwargs):
        try:
            text = self.primary.generate(prompt, **kwargs)
        except Exception as error:
            if not _should_fallback(error):
                raise
            return self._generate_via_groq(prompt, kwargs, error)
        if text and text.strip():
            self.last_provider = "primary"
            return text
        return self._generate_via_groq(
            prompt, kwargs, RuntimeError("主模型返回空内容"))

    def _generate_via_groq(self, prompt, kwargs, primary_error):
        print(
            "WARNING: primary model failed (%s: %s); retrying via "
            "Groq backup %s"
            % (primary_error.__class__.__name__, primary_error,
               self.groq.model_name),
            flush=True,
        )
        try:
            text = self.groq.generate(prompt, **kwargs)
        except Exception as groq_error:
            raise RuntimeError(
                "主模型与备用模型都调用失败。主模型：%s；备用 Groq：%s"
                % (primary_error, groq_error)
            ) from groq_error
        self.last_provider = "groq"
        return text

    def validate_api_key(self):
        return self.primary.validate_api_key()

    def get_config(self):
        config = dict(self.primary.get_config())
        config["fallback_provider"] = "groq"
        config["fallback_model"] = self.groq.model_name
        return config


def maybe_wrap_with_groq_fallback(model_client):
    """Return model_client wrapped with Groq backup when GROQ_API_KEY
    is set; unchanged (same object) when it is not. If there is no
    primary client but a Groq key exists, return a Groq-only client.
    A bad GROQ_* env value must not kill startup: warn and keep the
    primary as-is."""
    if not os.environ.get("GROQ_API_KEY"):
        return model_client
    try:
        temperature = getattr(model_client, "temperature", 0.0) or 0.0
        groq = GroqClient(temperature=temperature)
    except Exception as error:
        print(
            "WARNING: Groq backup unavailable (%s); continuing with "
            "primary model only." % error,
            flush=True,
        )
        return model_client
    if model_client is None:
        print(
            "No primary model; using Groq %s as the only LLM."
            % groq.model_name,
            flush=True,
        )
        return groq
    print(
        "Groq backup enabled: %s (used only when the primary fails)."
        % groq.model_name,
        flush=True,
    )
    return FallbackModelClient(model_client, groq)
