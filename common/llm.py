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

# gemini-3.5-flash-lite: the free tier allows it 500 requests/day and 15/minute on this
# project (AI Studio rate-limit page, 23 Dec 2026); most other text models get 20/day,
# which is too few for ~340 measured calls.
DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

# Paid-tier list prices in USD per 1M tokens (ai.google.dev/gemini-api/docs/pricing).
# The free tier costs $0 but is rate-limited; we price every call at the paid
# rate so "cost per 1,000 requests" means something at production scale.
# Thinking tokens are billed as output tokens.
PRICES_USD_PER_M = {
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50},
    "gemini-2.5-flash": {"input": 0.30, "output": 2.50},
    "gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
    "gemini-2.5-pro": {"input": 1.25, "output": 10.00},
}
USD_TO_INR = float(os.environ.get("USD_TO_INR", "85"))

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class LLMUnavailable(RuntimeError):
    """Raised when a call is needed but there is no cache entry and no API key."""


class QuotaExhausted(LLMUnavailable):
    """The free-tier quota for this model is used up (daily cap, or still rate-limited
    after every retry). Every finished call is already cached, so re-running later
    resumes where this run stopped."""


class LLMRequestError(RuntimeError):
    """The API rejected the request itself: bad key, unknown model, malformed body."""


def _error_info(r: requests.Response) -> dict:
    """Pull status, message, quota id/limit and retry delay out of a Gemini error body."""
    info = {"status": "", "message": r.text[:300], "per_day": False, "quota_id": "", "quota_value": "",
            "retry_after": None}
    try:
        err = r.json().get("error", {})
    except ValueError:
        return info
    info["status"], info["message"] = err.get("status", ""), err.get("message", "")
    for d in err.get("details") or []:
        kind = d.get("@type", "")
        if kind.endswith("QuotaFailure"):
            for v in d.get("violations") or []:
                qid = v.get("quotaId", "")
                if "PerDay" in qid:
                    info.update(per_day=True, quota_id=qid, quota_value=v.get("quotaValue", ""))
                elif not info["quota_id"]:
                    info.update(quota_id=qid, quota_value=v.get("quotaValue", ""))
        elif kind.endswith("RetryInfo"):
            try:
                info["retry_after"] = float(str(d.get("retryDelay", "")).rstrip("s")) + 1
            except ValueError:
                pass
    return info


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
        p = PRICES_USD_PER_M.get(self.model, PRICES_USD_PER_M["gemini-3.5-flash-lite"])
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
    thinking_level: str | None = None,
    max_retries: int = 6,
) -> LLMResult:
    """Call Gemini (or replay a cached call).

    ``repeat`` is part of the cache key, so asking for repeat=0..9 makes ten
    independent calls - that is how determinism is measured.
    Gemini 2.5 models take ``temperature`` and ``thinking_budget`` (0 = off).
    Gemini 3.x models dropped the sampling parameters (temperature/top_p/top_k), so
    temperature is not sent to them and determinism has to be measured rather than
    set; their reasoning is set with ``thinking_level`` (minimal/low/medium/high,
    None = the model default, which is "minimal" on 3.5 Flash-Lite).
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
        "thinking_level": thinking_level,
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

    legacy = "gemini-2." in model
    gen: dict = {"temperature": temperature} if legacy else {}
    body: dict = {"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": gen}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    if json_mode:
        gen["responseMimeType"] = "application/json"
    if legacy and thinking_budget is not None:
        gen["thinkingConfig"] = {"thinkingBudget": thinking_budget}
    elif not legacy and thinking_level:
        gen["thinkingConfig"] = {"thinkingLevel": thinking_level}

    delay = 5.0
    for attempt in range(max_retries):
        last = attempt == max_retries - 1
        t0 = time.perf_counter()
        try:
            r = requests.post(
                API_URL.format(model=model), json=body, timeout=180,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            )
        except requests.RequestException as e:
            if last:
                raise LLMUnavailable(f"{model}: network error after {max_retries} tries: {e}") from e
            time.sleep(delay)
            delay = min(delay * 2, 90)
            continue
        latency = time.perf_counter() - t0
        if r.status_code == 200:
            data = r.json()
            break
        err = _error_info(r)
        if r.status_code == 429:
            # A daily cap will not lift by waiting; stop so the caller can report what finished.
            if err["per_day"]:
                raise QuotaExhausted(f"{model}: daily free-tier quota used up "
                                     f"({err['quota_id']}, limit {err['quota_value'] or '?'} requests)")
            if last:
                raise QuotaExhausted(f"{model}: still rate-limited after {max_retries} tries: {err['message'][:200]}")
            time.sleep(err["retry_after"] or delay)
            delay = min(delay * 2, 90)
            continue
        if r.status_code in (500, 502, 503, 504) and not last:
            time.sleep(delay)
            delay = min(delay * 2, 90)
            continue
        raise LLMRequestError(f"{model}: HTTP {r.status_code} {err['status']}: {err['message'][:300]}")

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
        "extra": {"repeat": repeat, "temperature": temperature if legacy else "model default (not settable)",
                  "thinking_level": thinking_level or ("budget " + str(thinking_budget) if legacy else "model default")},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec, indent=1, ensure_ascii=False))
    # Free tier allows 15 requests/minute on 3.5 Flash-Lite: keep request starts >= 4.2 s apart.
    time.sleep(max(0.0, float(os.environ.get("LLM_MIN_GAP_S", "4.2")) - latency))
    return LLMResult(
        text=text, model=model, input_tokens=rec["input_tokens"], output_tokens=out_tokens,
        latency_s=latency, cached=False, key=key, extra=rec["extra"],
    )


def available() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))


def probe(models: list[str]) -> int:
    """One tiny uncached call per model: checks the key and the model names work."""
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print("no GEMINI_API_KEY in .env")
        return 1
    ok = True
    for m in models:
        body = {"contents": [{"role": "user", "parts": [{"text": "Reply with the single word ok."}]}],
                "generationConfig": {"maxOutputTokens": 64}}
        t0 = time.perf_counter()
        r = requests.post(API_URL.format(model=m), json=body, timeout=60,
                          headers={"x-goog-api-key": api_key, "Content-Type": "application/json"})
        ms = round((time.perf_counter() - t0) * 1000)
        if r.status_code == 200:
            print(f"{m}: ok in {ms} ms")
        else:
            ok = False
            e = _error_info(r)
            print(f"{m}: HTTP {r.status_code} {e['status']}: {e['message'][:200]}"
                  + (f" [quota {e['quota_id']} limit {e['quota_value']}]" if e["quota_id"] else ""))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    args = sys.argv[1:]
    if args[:1] == ["--probe"]:
        sys.exit(probe(args[1:] or [DEFAULT_MODEL, "gemini-3.1-flash-lite"]))
    print("usage: python -m common.llm --probe [model ...]")
