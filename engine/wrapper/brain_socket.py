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
        """Return (raw_response_text, diagnostics_dict)."""
        ...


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
        diag = {"model": "mock", "tokens_used": 42,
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
        import urllib.request

        payload = json.dumps({
            "model": self.config.model_identifier or "gpt-4o-mini",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.config.generation_params.get("temperature", 0.7),
            "max_tokens": self.config.generation_params.get("max_tokens", 512),
        }).encode("utf-8")
        req = urllib.request.Request(
            self.config.endpoint_url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
        )
        diag = {"endpoint": self.config.endpoint_url, "model": self.config.model_identifier}
        try:
            t0 = time.monotonic()
            resp = urllib.request.urlopen(req, timeout=self.config.remote_request_timeout_seconds)
            raw = resp.read().decode("utf-8")
            body = json.loads(raw)
            choice = body.get("choices", [{}])[0]
            message = choice.get("message", {}).get("content", "")
            diag["latency_ms"] = round((time.monotonic() - t0) * 1000)
            diag["tokens_used"] = choice.get("usage", {}).get("total_tokens", 0)
            return message, diag
        except urllib.error.HTTPError as e:
            body = e.read().decode()[:1000] if e.fp else ""
            diag["body"] = body
            # ── error taxonomy (Step 4): classify by HTTP code + response body ──
            if e.code == 429:
                diag["error"] = "rate_limit"
                diag["error_kind"] = "rate_limit"
            elif e.code == 400 and any(k in body.lower() for k in
                                       ("context", "max_tokens", "token", "length")):
                diag["error"] = "context_window_exceeded"
                diag["error_kind"] = "context_window_exceeded"
            elif e.code == 413:
                diag["error"] = "context_window_exceeded"
                diag["error_kind"] = "context_window_exceeded"
            elif e.code in (403, 400) and any(k in body.lower() for k in
                                              ("refusal", "safety", "policy", "not allowed")):
                diag["error"] = "safety_refusal"
                diag["error_kind"] = "safety_refusal"
                diag["refusal_detected"] = True
            elif e.code in (401, 403):
                diag["error"] = f"auth_failure HTTP {e.code}"
                diag["error_kind"] = "transport_error"
            elif e.code in (404, 400) and "model" in body.lower():
                diag["error"] = "model_unavailable"
                diag["error_kind"] = "model_unavailable"
            elif e.code in (500, 502, 503, 504):
                diag["error"] = f"server_error HTTP {e.code}"
                diag["error_kind"] = "transport_error"
            else:
                diag["error"] = f"HTTP {e.code}"
                diag["error_kind"] = "transport_error"
            return "", diag
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, ConnectionRefusedError):
                diag["error"] = "connection_failure"
                diag["error_kind"] = "connection_failure"
            else:
                diag["error"] = f"transport: {e}"
                diag["error_kind"] = "transport_error"
            return "", diag
        except TimeoutError:
            diag["error"] = "timeout"
            diag["error_kind"] = "timeout"
            return "", diag
        except OSError as e:
            diag["error"] = f"connection_failure: {e}"
            diag["error_kind"] = "connection_failure"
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
        import urllib.request

        payload = json.dumps({
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.7, "num_predict": 512},
        }).encode("utf-8")
        endpoint = f"{self.base_url.rstrip('/')}/api/generate"
        req = urllib.request.Request(endpoint, data=payload,
                                     headers={"Content-Type": "application/json"})
        diag = {"model": self.model, "endpoint": endpoint}
        try:
            t0 = time.monotonic()
            resp = urllib.request.urlopen(req, timeout=60.0)
            raw = resp.read().decode("utf-8")
            body = json.loads(raw)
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
            response = body.get("response", "")
            diag["latency_ms"] = round((time.monotonic() - t0) * 1000)
            diag["eval_count"] = body.get("eval_count", 0)
            return response, diag
        except urllib.error.HTTPError as e:
            body = e.read().decode()[:500] if e.fp else ""
            if e.code == 404:
                diag["error"] = "model_unavailable"
                diag["error_kind"] = "model_unavailable"
            elif e.code == 413:
                diag["error"] = "context_window_exceeded"
                diag["error_kind"] = "context_window_exceeded"
            else:
                diag["error"] = f"HTTP {e.code}: {body[:100]}"
                diag["error_kind"] = "transport_error"
            return "", diag
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, ConnectionRefusedError):
                diag["error"] = "connection_failure"
                diag["error_kind"] = "connection_failure"
            else:
                diag["error"] = f"transport: {e}"
                diag["error_kind"] = "transport_error"
            return "", diag
        except TimeoutError:
            diag["error"] = "timeout"
            diag["error_kind"] = "timeout"
            return "", diag
        except (OSError, ConnectionError) as e:
            diag["error"] = f"connection_failure: {e}"
            diag["error_kind"] = "connection_failure"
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
