"""The model sometimes returns amounts as the user's words; the parser must turn them into rupees or 'unknown'."""
import pytest

from project_a import parser
from project_a.parser import to_amount


@pytest.mark.parametrize("raw,want", [
    (1200000, 1200000), (1200000.0, 1200000), ("12 lakh per year", 1200000), ("1.5 lakh a month", 1800000),
    ("18 LPA", 1800000), ("50k", 50000), ("1,20,000", 120000), ("₹8,00,000", 800000), ("Rs. 9 lakh", 900000),
    ("45000 per month", 540000), ("2 crore", 20000000),
    ("unknown", None), ("about 12-14 lakh", None), (None, None), (True, None),
])
def test_to_amount(raw, want):
    assert to_amount(raw) == want


class _Res:
    def __init__(self, data): self._d = data
    def json(self): return dict(self._d)


def _extract_with(monkeypatch, data):
    monkeypatch.setattr(parser.llm, "call", lambda *a, **k: _Res(data))
    return parser.extract("x")[0]


def test_text_conflict_values_become_numbers(monkeypatch):
    ex = _extract_with(monkeypatch, {"gross_salary": None, "age": 30,
                                     "conflicts": [{"field": "gross_salary", "values": ["12 lakh per year", "1.5 lakh a month"]}]})
    assert ex["conflicts"] == [{"field": "gross_salary", "values": [1200000, 1800000]}]
    # and the policy can now reason about it instead of crashing
    assert parser.decide(ex, "2024-25")["action"] in ("ask", "answer")


def test_unreadable_conflict_means_ask(monkeypatch):
    ex = _extract_with(monkeypatch, {"gross_salary": 1200000, "age": 30,
                                     "conflicts": [{"field": "gross_salary", "values": ["somewhere around 12", "maybe more"]}]})
    assert ex["conflicts"] == [] and ex["gross_salary"] is None
    assert parser.decide(ex, "2024-25") == {"action": "ask", "ask_field": "gross_salary",
                                            "question": parser.QUESTIONS["gross_salary"]}


def test_text_field_value_is_normalised(monkeypatch):
    ex = _extract_with(monkeypatch, {"gross_salary": "15 lakh", "age": 41, "sec80c": "1.5 lakh", "conflicts": []})
    assert ex["gross_salary"] == 1500000 and ex["sec80c"] == 150000
