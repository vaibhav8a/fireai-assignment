"""Thin Gemini client with a replayable on-disk cache and cost accounting.

Why a cache: the brief asks for "a single command [that] reproduces every number
you report". LLM calls are slow, rate-limited on the free tier and not perfectly
deterministic, so every call is recorded once (prompt hash -> response, token
usage, latency) under ``llm_cache/``. A later run replays the recorded response
instead of calling the API, which makes every reported number reproducible
without a key. Set ``LLM_MODE=live`` to force fresh calls (needs GEMINI_API_KEY).

Modes (env ``LLM_MODE``):
  replay (default) - use the cache; call the API only for cache misses, and
                     only if a key is available. Misses without a key raise
                     ``LLMUnavailable`` so callers can report "not run".
  live             - always call the API and overwrite the cache entry.
  offline          - never call the API; misses raise ``LLMUnavailable``.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "llm_cache"

DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")

# Paid-tier list prices in USD per 1M tokens (ai.google.dev/gemini-api/docs/pricing).
# The free tier costs $0 but is rate-limited; we price every call at the paid
# rate so "cost per 1,000 requests" means something at production scale.
# Thinking tokens are billed as output tokens.
PRICES_USD_PER_M = {
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00},
}
USD_TO_INR = float(os.environ.get("USD_TO_INR", "85"))

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class LLMUnavailable(RuntimeError):
    """Raised when a call is needed but there is no cache entry and no API key."""


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


@dataclass
class LLMResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_s: float
    cached: bool
    key: str
    extra: dict = field(default_factory=dict)

    @property
    def cost_usd(self) -> float:
        p = PRICES_USD_PER_M.get(self.model, PRICES_USD_PER_M["gemini-2.5-flash"])
        return (self.input_tokens * p["input"] + self.output_tokens * p["output"]) / 1e6

    def json(self):
        """Parse the response as JSON, tolerating ```json fences."""
        t = self.text.strip()
        if t.startswith("```"):
            t = t.split("\n", 1)[1] if "\n" in t else t
            t = t.rsplit("```", 1)[0]
        return json.loads(t)


def _cache_path(namespace: str, key: str) -> Path:
    return CACHE_DIR / namespace / f"{key}.json"


def call(
    prompt: str,
    *,
    namespace: str,
    system: str | None = None,
    model: str | None = None,
    temperature: float = 0.0,
    json_mode: bool = True,
    repeat: int = 0,
    thinking_budget: int | None = 0,
    max_retries: int = 6,
) -> LLMResult:
    """Call Gemini (or replay a cached call).

    ``repeat`` is part of the cache key, so asking for repeat=0..9 makes ten
    independent calls - that is how determinism is measured.
    ``thinking_budget=0`` turns off hidden reasoning on 2.5 Flash (cheaper,
    faster); pass None to leave the model default on.
    """
    model = model or DEFAULT_MODEL
    payload = {
        "model": model,
        "system": system,
        "prompt": prompt,
        "temperature": temperature,
        "json_mode": json_mode,
        "repeat": repeat,
        "thinking_budget": thinking_budget,
    }
    key = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]
    path = _cache_path(namespace, key)
    mode = os.environ.get("LLM_MODE", "replay")

    if mode != "live" and path.exists():
        rec = json.loads(path.read_text())
        return LLMResult(
            text=rec["text"], model=rec["model"], input_tokens=rec["input_tokens"],
            output_tokens=rec["output_tokens"], latency_s=rec["latency_s"],
            cached=True, key=key, extra=rec.get("extra", {}),
        )

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if mode == "offline" or not api_key:
        raise LLMUnavailable(f"no cached response for {namespace}/{key} and no GEMINI_API_KEY")

    body: dict = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_mode:
        body["generationConfig"]["responseMimeType"] = "application/json"
    if thinking_budget is not None and "2.5" in model:
        body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": thinking_budget}

    delay = 5.0
    for attempt in range(max_retries):
        t0 = time.perf_counter()
        r = requests.post(
            API_URL.format(model=model), json=body, timeout=180,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        )
        latency = time.perf_counter() - t0
        if r.status_code in (429, 500, 503) and attempt < max_retries - 1:
            time.sleep(delay)
            delay = min(delay * 2, 90)
            continue
        r.raise_for_status()
        data = r.json()
        break

    cand = (data.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    usage = data.get("usageMetadata", {})
    out_tokens = usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0)
    rec = {
        "namespace": namespace, "model": model, "text": text,
        "input_tokens": usage.get("promptTokenCount", 0), "output_tokens": out_tokens,
        "latency_s": round(latency, 3), "finish_reason": cand.get("finishReason"),
        "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "prompt_sha": hashlib.sha256(prompt.encode()).hexdigest()[:16],
        "extra": {"repeat": repeat, "temperature": temperature},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec, indent=1, ensure_ascii=False))
    # Free tier allows ~10 requests/minute on 2.5 Flash; stay under it.
    time.sleep(float(os.environ.get("LLM_MIN_GAP_S", "6.5")))
    return LLMResult(
        text=text, model=model, input_tokens=rec["input_tokens"], output_tokens=out_tokens,
        latency_s=latency, cached=False, key=key, extra=rec["extra"],
    )


def available() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
