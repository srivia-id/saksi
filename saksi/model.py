"""Live model call (Stage 3): planning via a chat-completions API.

The agent model is Muse Spark (Muse family, Meta). It is called through
an OpenAI-compatible ``/chat/completions`` endpoint configured entirely
from the environment:

* ``MODEL_API_KEY`` — the model API key (only from ``.env``, never logged)
* ``MODEL_API_BASE_URL`` — e.g. ``https://api.example.com/v1`` (no default:
  without an explicit base URL the model is not called)
* ``MODEL_NAME`` — model name sent in the request (default ``muse-spark``)
* ``MODEL_TIMEOUT_S`` — request timeout in seconds (default 30)

When any of the three required pieces is missing — or the call fails,
times out, or returns something that does not validate — planning falls
back to the deterministic planner in ``loop.py`` and the run continues.
The model is used for ONE thing only: splitting the research question
into sub-questions. Synthesis stays computed in code, and derived
figures are never taken from the model.

The model's reply is treated as DATA, exactly like fetched page text:
a returned sub-question that looks like an embedded instruction is
dropped, and fewer than two usable sub-questions means fallback.
The API key is never written to a trace, a brief, or a log.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import guardrails

DEFAULT_MODEL_NAME = "muse-spark"
DEFAULT_MODEL_TIMEOUT_S = 30
MIN_SUBQUESTIONS = 2
MAX_SUBQUESTIONS = 4
MAX_SUBQUESTION_CHARS = 300

_SYSTEM_PROMPT = (
    "You are the planner of a research agent. Split the user's research "
    "question into 2-4 focused sub-questions that official sources can "
    "answer. Reply with JSON only, exactly in this shape: "
    '{"subquestions": ["...", "..."]}. No other text.'
)


@dataclass
class ModelConfig:
    """Model endpoint configuration, read from the environment."""

    api_key: str | None = None
    base_url: str | None = None
    model_name: str = DEFAULT_MODEL_NAME
    timeout_s: int = DEFAULT_MODEL_TIMEOUT_S

    @classmethod
    def from_env(cls, environ: dict | None = None) -> "ModelConfig":
        env = os.environ if environ is None else environ
        timeout_raw = env.get("MODEL_TIMEOUT_S", "")
        try:
            timeout = int(timeout_raw) if timeout_raw else DEFAULT_MODEL_TIMEOUT_S
        except ValueError:
            timeout = DEFAULT_MODEL_TIMEOUT_S
        return cls(
            api_key=env.get("MODEL_API_KEY") or None,
            base_url=(env.get("MODEL_API_BASE_URL") or "").rstrip("/") or None,
            model_name=env.get("MODEL_NAME") or DEFAULT_MODEL_NAME,
            timeout_s=timeout,
        )

    @property
    def configured(self) -> bool:
        """True only when a key AND an explicit base URL are both set."""
        return bool(self.api_key and self.base_url)


class ModelError(RuntimeError):
    """The model call failed (network, HTTP error, bad response)."""


def _default_transport(method: str, url: str, headers: dict,
                       body: bytes, timeout: int) -> tuple[int, bytes]:
    """One HTTP request with the standard library. Returns (status, body)."""
    request = urllib.request.Request(url, data=body, headers=headers,
                                     method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ModelError(f"model request failed: {exc}") from exc


def _parse_subquestions(payload: bytes) -> list[str]:
    """Extract and validate sub-questions from a chat-completions reply.

    Raises ModelError when the reply is not usable JSON with a list of
    2-4 plain sub-questions. Instruction-like lines are dropped, never
    returned.
    """
    try:
        data = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelError(f"model reply is not valid JSON: {exc}") from exc
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ModelError("model reply has no choices[0].message.content") from exc
    if not isinstance(content, str):
        raise ModelError("model reply content is not text")
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ModelError(f"model content is not JSON: {exc}") from exc
    if isinstance(parsed, dict):
        raw = parsed.get("subquestions")
    else:
        raw = parsed
    if not isinstance(raw, list):
        raise ModelError("model reply has no subquestions list")
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        item = " ".join(item.split())
        if not item or len(item) > MAX_SUBQUESTION_CHARS:
            continue
        if guardrails.find_suspicious_instructions(item):
            continue  # model output is data: never let it smuggle instructions
        if item not in cleaned:
            cleaned.append(item)
    if len(cleaned) < MIN_SUBQUESTIONS:
        raise ModelError(
            f"model returned only {len(cleaned)} usable sub-question(s)")
    return cleaned[:MAX_SUBQUESTIONS]


def plan_subquestions(question: str, fallback: list[str],
                      config: ModelConfig | None = None,
                      transport=None) -> tuple[list[str], bool, int, str]:
    """Ask the model to split *question* into sub-questions.

    Returns ``(subquestions, used_model, tokens, reason)``. On any
    failure the deterministic *fallback* is returned with
    ``used_model=False`` and a human-readable *reason* — the caller
    logs the reason and continues; the run never fails on the model.
    ``tokens`` is the estimated token cost of the call (0 on fallback).
    ``transport`` is an injectable ``(method, url, headers, body,
    timeout) -> (status, body)`` callable, for tests.
    """
    config = config or ModelConfig.from_env()
    if not config.configured:
        return fallback, False, 0, "model not configured (MODEL_API_KEY / MODEL_API_BASE_URL unset)"
    transport = transport or _default_transport
    body = json.dumps({
        "model": config.model_name,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ],
        "temperature": 0,
        "max_tokens": 300,
    }).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    url = f"{config.base_url}/chat/completions"
    try:
        status, payload = transport("POST", url, headers, body,
                                    config.timeout_s)
    except ModelError as exc:
        return fallback, False, 0, str(exc)
    tokens = guardrails.estimate_tokens(body.decode("utf-8", errors="replace"))
    tokens += guardrails.estimate_tokens(payload.decode("utf-8", errors="replace"))
    if status != 200:
        return fallback, False, tokens, f"model API HTTP {status}"
    try:
        subquestions = _parse_subquestions(payload)
    except ModelError as exc:
        return fallback, False, tokens, str(exc)
    return subquestions, True, tokens, "model plan used"
