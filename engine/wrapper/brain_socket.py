"""OpenGenesis wrapper — BrainSocketInterface.

Hot-swappable LLM abstraction layer. Three concrete implementations:

  MockBrain       Returns deterministic or random schema-valid responses for testing.
  RemoteAPIBrain  OpenAI-compatible API endpoint (user-provided key + endpoint).
  OllamaBrain     Local LLM via Ollama's HTTP API (http://localhost:11434).

All handle timeouts, transport errors, refusals gracefully. The wrapper
never performs prompt-engineering jailbreaking — it only decorates the
agent's prompt with facts, never coercions.

API keys: placeholder encryption via base64 obfuscation (real encryption
deferred to platform secrets manager). Keys are NEVER logged or exposed
in prompt text.
"""
from __future__ import annotations

import base64
import json
import os
import time
from abc import ABC, abstractmethod
from typing import Any

import requests

from wrapper.schemas import BrainSocketConfig


def _obscure(text: str) -> str:
    """Placeholder key encryption — real HSM / secrets manager in production."""
    return base64.b64encode(text.encode()).decode()


def _clarify(obscured: str) -> str:
    try:
        return base64.b64decode(obscured.encode()).decode()
    except Exception:
        return ""


# ------------------------------------------------------------------ interface
class BrainSocketInterface(ABC):
    """Abstract brain socket — swap implementations at runtime."""

    @abstractmethod
    def think(self, prompt: str) -> tuple[str, dict]:
        """Single-shot prompt (kept for compat: tests, demo pre-flight probe)."""
        ...

    def think_messages(self, messages: list[dict]) -> tuple[str, dict]:
        """Multi-turn chat-session call.

        messages is the OpenAI-style [{role, content}, ...] array (may include a
        leading system message). Default implementation concatenates user
        contents for brains that only accept a single prompt (MockBrain).
        Returns (raw_response_text, diagnostics_dict).
        """
        joined = "\n\n".join(m.get("content", "") for m in messages if m.get("role") == "user")
        return self.think(joined)


# ------------------------------------------------------------------ mock
class MockBrain(BrainSocketInterface):
    """Testing brain — returns deterministic schema-valid JSON responses.

    Response profile configurable via mode:
      'healthy'       — always valid idle action + short reflection
      'creative'      — randomize action kind and reflection
      'flakey'        — sometimes malformed JSON or empty (simulate model failure)
      'timeout'       — always timeout after configurable delay
      'rate_limit'    — always return rate_limit diagnostic (Step 4 taxonomy test)
      'refusal'       — always return safety_refusal diagnostic
      'connection'    — always raise ConnectionRefusedError
      'context_exceeded' — always return context_window_exceeded diagnostic
    """

    DEFAULT_REFLECTIONS = [
        "I sense the world around me and consider my options.",
        "My body feels tired; I should find shelter soon.",
        "Something interesting lies ahead — I will investigate.",
        "The cold bites deep. I must find warmth or fire.",
    ]

    def __init__(self, mode: str = "healthy", flake_chance: float = 0.0,
                 timeout_seconds: float = 0.0):
        self.mode = mode
        self.flake_chance = flake_chance
        self.timeout_seconds = timeout_seconds
        self._counter = 0

    def think(self, prompt: str) -> tuple[str, dict]:
        self._counter += 1
        est = max(1, len(prompt) // 4)
        diag = {"model": "mock", "tokens_used": est + 8,
                "prompt_tokens": est, "completion_tokens": 8,
                "latency_ms": round(self.timeout_seconds * 1000), "counter": self._counter}
        # ── Step 4 taxonomy test modes ──
        if self.mode == "rate_limit":
            return "", {**diag, "error": "rate_limit", "error_kind": "rate_limit"}
        if self.mode == "refusal":
            return "", {**diag, "error": "safety_refusal", "error_kind": "safety_refusal",
                        "refusal_detected": True}
        if self.mode == "context_exceeded":
            return "", {**diag, "error": "context_window_exceeded",
                        "error_kind": "context_window_exceeded"}
        if self.mode == "connection":
            import socket
            raise ConnectionRefusedError("mock: connection refused")

        if self.timeout_seconds > 0:
            time.sleep(self.timeout_seconds)
            return "", {**diag, "error": "timeout", "error_kind": "timeout",
                        "timeout_seconds": self.timeout_seconds}

        if self.mode == "timeout":
            return "", {**diag, "error": "timeout", "error_kind": "timeout"}

        if self.mode == "flakey" and self._counter % 3 == 0:
            return "not json at all {{", {**diag, "error": "parse_failure"}

        idx = self._counter % len(self.DEFAULT_REFLECTIONS)
        reflection = self.DEFAULT_REFLECTIONS[idx]
        actions = ["idle", "move", "gather", "rest", "idle", "consume"]
        action = actions[(self._counter // 2) % len(actions)]
        response = json.dumps({
            "reflection": reflection,
            "action": {"kind": action, "target_id": None, "parameters": {}},
        })
        return response, diag


# ------------------------------------------------------------------ remote API
class RemoteAPIBrain(BrainSocketInterface):
    """OpenAI-compatible API endpoint brain.

    Config is encrypted at rest (config.api_key_encrypted). The key is
    decrypted at runtime and passed in the Authorization header ONLY.
    It is never logged or embedded in prompt text.
    """

    def __init__(self, config: BrainSocketConfig):
        self.config = config
        self._api_key = _clarify(config.api_key_encrypted) if config.api_key_encrypted else ""

    def think(self, prompt: str) -> tuple[str, dict]:
        """Single-shot compat shim → multi-turn chat with one user message."""
        return self.think_messages([{"role": "user", "content": prompt}])

    def think_messages(self, messages: list[dict]) -> tuple[str, dict]:
        payload = {
            "model": self.config.model_identifier or "gpt-4o-mini",
            "messages": messages,
            "temperature": self.config.generation_params.get("temperature", 0.7),
            # explicitly bounded output: prevents silent mid-sentence truncation
            # from blowing past the model's context window on long sessions
            "max_tokens": 768,
        }
        connect_timeout = self.config.connect_timeout_seconds
        read_timeout = (self.config.read_timeout_seconds
                        or self.config.remote_request_timeout_seconds)
        diag = {"endpoint": self.config.endpoint_url, "model": self.config.model_identifier}
        try:
            t0 = time.monotonic()
            resp = requests.post(
                self.config.endpoint_url,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self._api_key}",
                },
                timeout=(connect_timeout, read_timeout),
            )
            if resp.status_code != 200:
                return self._classify_http_error(resp, diag)
            try:
                body = resp.json()
            except ValueError:
                diag["error"] = "response body is not valid JSON"
                diag["error_kind"] = "transport_error"
                return "", diag
            # ── null-tolerant response parsing ──
            choices = body.get("choices") or [{}]
            choice = (choices[0] if choices else {}) or {}
            message = choice.get("message") or {}
            content = message.get("content") or ""
            finish_reason = choice.get("finish_reason")
            diag["finish_reason"] = finish_reason
            diag["latency_ms"] = round((time.monotonic() - t0) * 1000)
            # usage is TOP-LEVEL in the OpenAI/OpenRouter spec (some non-standard
            # gateways put it per-choice; accept both)
            usage = body.get("usage") or choice.get("usage") or {}
            diag["tokens_used"] = usage.get("total_tokens", 0)
            diag["prompt_tokens"] = usage.get("prompt_tokens", 0)
            diag["completion_tokens"] = usage.get("completion_tokens", 0)

            # ── strict finish_reason classification ──
            # Only "stop" is a complete response. Anything else means the model
            # was cut off: length = hit output limit, content_filter = safety
            # refusal, null/empty/other = truncated mid-generation. The caller
            # must NOT inject partial text into the chat session.
            if finish_reason == "content_filter":
                diag["error"] = "safety_refusal (finish_reason=content_filter)"
                diag["error_kind"] = "safety_refusal"
                diag["refusal_detected"] = True
                return "", diag
            if finish_reason == "length":
                diag["error"] = "context_window_exceeded (finish_reason=length)"
                diag["error_kind"] = "context_window_exceeded"
                return "", diag
            if finish_reason != "stop":
                reason_txt = finish_reason if finish_reason is not None else "null"
                diag["error"] = f"response_truncated (finish_reason={reason_txt})"
                diag["error_kind"] = "response_truncated"
                return "", diag
            return content, diag
        except requests.exceptions.Timeout:
            diag["error"] = "timeout"
            diag["error_kind"] = "timeout"
            return "", diag
        except requests.exceptions.ConnectionError as e:
            diag["error"] = f"connection_failure: {e}"
            diag["error_kind"] = "connection_failure"
            return "", diag
        except Exception as e:  # noqa: BLE001 — anything else is transport-level
            diag["error"] = f"transport_error: {e}"
            diag["error_kind"] = "transport_error"
            return "", diag

    @staticmethod
    def _classify_http_error(resp, diag: dict) -> tuple[str, dict]:
        """Classify non-200 responses via the Step-4 error taxonomy."""
        body = resp.text[:1000] or ""
        diag["body"] = body
        code = resp.status_code
        if code == 429:
            diag["error"] = "rate_limit"
            diag["error_kind"] = "rate_limit"
        elif code == 400 and any(k in body.lower() for k in
                                 ("context", "max_tokens", "token", "length")):
            diag["error"] = "context_window_exceeded"
            diag["error_kind"] = "context_window_exceeded"
        elif code == 413:
            diag["error"] = "context_window_exceeded"
            diag["error_kind"] = "context_window_exceeded"
        elif code in (403, 400) and any(k in body.lower() for k in
                                        ("refusal", "safety", "policy", "not allowed")):
            diag["error"] = "safety_refusal"
            diag["error_kind"] = "safety_refusal"
            diag["refusal_detected"] = True
        elif code in (401, 403):
            diag["error"] = f"auth_failure HTTP {code}"
            diag["error_kind"] = "transport_error"
        elif code in (404, 400) and "model" in body.lower():
            diag["error"] = "model_unavailable"
            diag["error_kind"] = "model_unavailable"
        elif code in (500, 502, 503, 504):
            diag["error"] = f"server_error HTTP {code}"
            diag["error_kind"] = "transport_error"
        else:
            diag["error"] = f"HTTP {code}"
            diag["error_kind"] = "transport_error"
        return "", diag


# ------------------------------------------------------------------ local ollama
class OllamaBrain(BrainSocketInterface):
    """Local LLM via Ollama HTTP API (default http://localhost:11434).

    No API key needed — the model runs on the user's hardware.
    Compatible with the roadmap's 'local model inference' tier.
    """

    DEFAULT_BASE = "http://localhost:11434"

    def __init__(self, model: str = "llama3.2", base_url: str = ""):
        self.model = model
        self.base_url = base_url or self.DEFAULT_BASE

    def think(self, prompt: str) -> tuple[str, dict]:
        """Single-shot compat shim → chat endpoint with one user message."""
        return self.think_messages([{"role": "user", "content": prompt}])

    def think_messages(self, messages: list[dict]) -> tuple[str, dict]:
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0.7, "num_predict": 768},  # bounded output
        }
        endpoint = f"{self.base_url.rstrip('/')}/api/chat"
        diag = {"model": self.model, "endpoint": endpoint}
        try:
            t0 = time.monotonic()
            resp = requests.post(endpoint, json=payload,
                                 headers={"Content-Type": "application/json"},
                                 timeout=(10.0, 60.0))
            try:
                body = resp.json()
            except ValueError:
                diag["error"] = "response body is not valid JSON"
                diag["error_kind"] = "transport_error"
                return "", diag
            if body.get("error"):
                err = str(body["error"])
                # ── error taxonomy: classify Ollama error payloads ──
                if any(k in err.lower() for k in ("model", "not found", "does not exist")):
                    diag["error"] = "model_unavailable"
                    diag["error_kind"] = "model_unavailable"
                elif "context" in err.lower() or "token" in err.lower():
                    diag["error"] = "context_window_exceeded"
                    diag["error_kind"] = "context_window_exceeded"
                else:
                    diag["error"] = f"ollama_error: {err[:200]}"
                    diag["error_kind"] = "transport_error"
                return "", diag
            response = (body.get("message") or {}).get("content") or ""
            done = body.get("done", True)
            done_reason = body.get("done_reason") or ""
            diag["finish_reason"] = done_reason or ("stop" if done else None)
            diag["latency_ms"] = round((time.monotonic() - t0) * 1000)
            diag["eval_count"] = body.get("eval_count", 0)
            diag["prompt_tokens"] = body.get("prompt_eval_count", 0)
            diag["completion_tokens"] = body.get("eval_count", 0)
            diag["tokens_used"] = diag["prompt_tokens"] + diag["completion_tokens"]
            # ── strict completion classification (mirror of RemoteAPIBrain) ──
            if done_reason == "length" or not done:
                diag["error"] = ("response_truncated" if not done
                                 else "context_window_exceeded (done_reason=length)")
                diag["error_kind"] = ("response_truncated" if not done
                                      else "context_window_exceeded")
                return "", diag
            return response, diag
        except requests.exceptions.Timeout:
            diag["error"] = "timeout"
            diag["error_kind"] = "timeout"
            return "", diag
        except requests.exceptions.ConnectionError as e:
            diag["error"] = f"connection_failure: {e}"
            diag["error_kind"] = "connection_failure"
            return "", diag
        except Exception as e:  # noqa: BLE001 — anything else is transport-level
            diag["error"] = f"transport_error: {e}"
            diag["error_kind"] = "transport_error"
            return "", diag


# ------------------------------------------------------------------ factory
def create_brain(config: BrainSocketConfig) -> BrainSocketInterface:
    """Factory: returns the appropriate brain implementation from config."""
    if config.brain_type == "mock":
        return MockBrain()
    if config.brain_type == "remote_api":
        return RemoteAPIBrain(config)
    if config.brain_type == "local_ollama":
        return OllamaBrain(
            model=config.model_identifier,
            base_url=config.endpoint_url or OllamaBrain.DEFAULT_BASE,
        )
    raise ValueError(f"unknown brain_type: {config.brain_type}")
