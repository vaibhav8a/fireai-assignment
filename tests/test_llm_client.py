"""The Gemini client must stop on a daily-quota 429 (waiting will not help) and keep
retrying on a per-minute one; errors must never echo the key."""
import json

import pytest

from common import llm


class FakeResponse:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


def quota_body(quota_id, value, delay="30s"):
    return {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "quota exceeded", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": quota_id, "quotaValue": value}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}]}}


def test_daily_quota_is_recognised():
    info = llm._error_info(FakeResponse(429, quota_body("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "250")))
    assert info["per_day"] and info["quota_value"] == "250" and info["retry_after"] == 31


def test_per_minute_quota_is_not_daily():
    info = llm._error_info(FakeResponse(429, quota_body("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "10", "7s")))
    assert not info["per_day"] and info["retry_after"] == 8


def test_daily_quota_stops_the_call(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("LLM_MODE", "replay")
    calls = []

    def fake_post(*a, **k):
        calls.append(1)
        return FakeResponse(429, quota_body("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "250"))

    monkeypatch.setattr(llm.requests, "post", fake_post)
    with pytest.raises(llm.QuotaExhausted) as e:
        llm.call("hello", namespace="t")
    assert len(calls) == 1                      # no pointless retries
    assert "test-key-not-real" not in str(e.value)
    assert isinstance(e.value, llm.LLMUnavailable)  # callers that report "not run" still catch it


def test_bad_key_is_a_request_error(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("LLM_MODE", "replay")
    body = {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid."}}
    monkeypatch.setattr(llm.requests, "post", lambda *a, **k: FakeResponse(400, body))
    with pytest.raises(llm.LLMRequestError, match="API key not valid"):
        llm.call("hello", namespace="t")
