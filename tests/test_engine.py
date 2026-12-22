"""Rules engine (implementation a) against the independent oracle and the official calculator."""
import json
from pathlib import Path

import pytest

from project_a.engine import TaxInput, compute
from project_a import official

DATA = Path(__file__).resolve().parents[1] / "project_a" / "data"
CASES = json.loads((DATA / "cases.json").read_text())


def test_suite_size():
    assert len(CASES) >= 200
    assert len({c["id"] for c in CASES}) == len(CASES)


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_engine_matches_oracle(case):
    r = compute(TaxInput(**case["input"]))
    e = case["expected"]
    assert (r.new.taxable_income, r.new.tax_payable) == (e["new_taxable"], e["new_tax"]), case["note"]
    assert (r.old.taxable_income, r.old.tax_payable) == (e["old_taxable"], e["old_tax"]), case["note"]
    assert r.recommended == e["recommended"]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_every_rupee_traces_to_a_clause(case):
    r = compute(TaxInput(**case["input"]))
    assert r.new.verify() and r.old.verify()


def test_official_calculator_agreement():
    s = official.run()
    assert s["distinct_people"] >= 30
    assert s["mismatches"] == []


@pytest.mark.parametrize("age", [30, 65, 85])
def test_tax_never_falls_when_salary_rises(age):
    prev_new = prev_old = -1
    for g in range(0, 9_000_000, 7_919):
        r = compute(TaxInput(gross_salary=g, age=age))
        assert r.new.tax_payable >= prev_new and r.old.tax_payable >= prev_old, g
        prev_new, prev_old = r.new.tax_payable, r.old.tax_payable


def test_marginal_relief_edges():
    # 87A relief ends where slab tax equals income above 7L: 20,000 + 10% x = x  ->  x = 22,222
    assert compute(TaxInput(gross_salary=797_220)).new.tax_payable == 23_110  # official: 23,108 before s.288B
    assert compute(TaxInput(gross_salary=795_000)).new.tax_payable == 20_800  # official: 20,800


def test_official_calculator_agreement_fy2025_26():
    s = official.run("2025-26")
    assert s["compared"] >= 20 and s["mismatches"] == []


def test_fy2025_26_engine_matches_oracle():
    from project_a.engine import load_law
    law = load_law("2025-26")
    for c in json.loads((DATA / "cases_fy2025_26.json").read_text()):
        r = compute(TaxInput(**c["input"]), law=law)
        assert (r.new.tax_payable, r.old.tax_payable) == (c["expected"]["new_tax"], c["expected"]["old_tax"]), c["id"]
