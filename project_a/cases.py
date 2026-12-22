"""Generate the structured test suite (project_a/data/cases.json).

Groups:
  new-slab     every new-regime slab edge, both sides
  rebate-new   87A rebate and its marginal relief band above Rs 7 lakh
  old-slab     old-regime edges for all three age bands
  rebate-old   87A in the old regime (no marginal relief)
  surcharge    every surcharge threshold, both regimes, with marginal relief
  hra          each branch of the three-way minimum, metro and non-metro
  ded          80C / 80CCD(1B) / 80D caps, senior parents, check-up cap
  homeloan     24(b) caps for purchase and repair loans
  degenerate   zero salary, salary below standard deduction, deductions > income
  rounding     incomes that are not multiples of Rs 10
  mixed        seeded random realistic profiles

Expected values come from tests/oracle.py (independent implementation);
cases also checked on the official e-Filing calculator carry `official`.
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.oracle import oracle  # noqa: E402

OUT = ROOT / "project_a" / "data" / "cases.json"


def build(fy: str = "2024-25") -> list[dict]:
    cases: list[dict] = []

    def add(group, note, **inp):
        inp.setdefault("age", 30)
        cases.append({"id": f"{group}-{len([c for c in cases if c['group'] == group]) + 1:03d}",
                      "group": group, "note": note, "input": inp})

    SDN = 75000
    new_edges = [300000, 700000, 1000000, 1200000, 1500000] if fy == "2024-25" else \
        [400000, 800000, 1200000, 1600000, 2000000, 2400000]
    for edge in new_edges:
        for d in (-10, 0, 10, 1000):
            add("new-slab", f"new-regime taxable income {edge + d} (edge {edge})", gross_salary=edge + d + SDN)
    rebate_band = [700000, 700010, 705000, 710000, 720000, 727000, 727770, 727780, 728000, 735000, 750000] if fy == "2024-25" else \
        [1200000, 1200010, 1210000, 1230000, 1250000, 1270580, 1270590, 1275000, 1280000, 1300000, 1350000]
    for ti in rebate_band:
        add("rebate-new", f"new-regime taxable {ti}: 87A rebate / marginal relief band", gross_salary=ti + SDN)
    SDO = 50000
    for age in (30, 65, 85):
        for edge in [250000, 300000, 500000, 1000000]:
            for d in (-10, 0, 10):
                add("old-slab", f"old regime age {age}, taxable {edge + d}", age=age, gross_salary=edge + d + SDO)
    for age in (30, 65):
        for ti in [480000, 499990, 500000, 500010, 510000]:
            add("rebate-old", f"old regime age {age}, taxable {ti}: rebate cliff at 5 lakh", age=age, gross_salary=ti + SDO)
    for edge in [5000000, 10000000, 20000000, 50000000]:
        for d in (0, 10, 50000, 300000, 2000000):
            add("surcharge", f"taxable about {edge + d}: surcharge step at {edge}", gross_salary=edge + d + SDN)
    # HRA: which leg of the minimum binds
    add("hra", "HRA received binds", gross_salary=1200000, basic_da=600000, hra_received=100000, rent_paid=400000, metro=True)
    add("hra", "rent minus 10% of salary binds", gross_salary=1200000, basic_da=600000, hra_received=300000, rent_paid=180000, metro=True)
    add("hra", "50% of salary binds (metro)", gross_salary=1500000, basic_da=400000, hra_received=300000, rent_paid=600000, metro=True)
    add("hra", "40% of salary binds (non-metro)", gross_salary=1500000, basic_da=400000, hra_received=300000, rent_paid=600000, metro=False)
    add("hra", "rent below 10% of salary: no exemption", gross_salary=1000000, basic_da=500000, hra_received=200000, rent_paid=40000, metro=True)
    add("hra", "rent exactly 10% of salary", gross_salary=1000000, basic_da=500000, hra_received=200000, rent_paid=50000)
    add("hra", "HRA received but no rent paid", gross_salary=900000, basic_da=450000, hra_received=180000, rent_paid=0)
    add("hra", "rent paid but no HRA in salary", gross_salary=900000, basic_da=450000, hra_received=0, rent_paid=240000)
    add("hra", "metro vs non-metro identical except city (metro)", gross_salary=2000000, basic_da=800000, hra_received=480000, rent_paid=500000, metro=True)
    add("hra", "metro vs non-metro identical except city (non-metro)", gross_salary=2000000, basic_da=800000, hra_received=480000, rent_paid=500000, metro=False)
    add("hra", "HRA plus full deductions, old regime clearly better", gross_salary=1600000, basic_da=640000, hra_received=320000, rent_paid=360000, metro=True, sec80c=150000, nps_80ccd_1b=50000, health_ins_self=25000)
    add("hra", "large rent, small salary: exemption equals HRA received", gross_salary=700000, basic_da=350000, hra_received=140000, rent_paid=300000)
    # deductions
    for amt in (100000, 150000, 150001, 250000):
        add("ded", f"80C claimed {amt} (cap 1.5 lakh)", gross_salary=1100000, sec80c=amt)
    for amt in (30000, 50000, 80000):
        add("ded", f"80CCD(1B) claimed {amt} (cap 50k)", gross_salary=1100000, sec80c=150000, nps_80ccd_1b=amt)
    add("ded", "80D self 25k cap", gross_salary=1000000, health_ins_self=30000)
    add("ded", "80D parents non-senior 25k cap", gross_salary=1000000, health_ins_parents=40000)
    add("ded", "80D parents senior 50k cap", gross_salary=1000000, health_ins_parents=60000, parents_senior=True)
    add("ded", "80D self senior taxpayer 50k cap", age=62, gross_salary=1000000, health_ins_self=45000)
    add("ded", "80D check-up within limit", gross_salary=1000000, health_ins_self=18000, checkup_self=5000)
    add("ded", "80D check-up over 5k cap", gross_salary=1000000, health_ins_self=10000, checkup_self=9000)
    add("ded", "80D check-up split self + parents (5k aggregate)", gross_salary=1000000, checkup_self=3000, checkup_parents=4000)
    add("ded", "80D maximum: 25k self + 50k senior parents", gross_salary=1400000, health_ins_self=25000, health_ins_parents=50000, parents_senior=True)
    add("ded", "all deductions at their caps", gross_salary=1500000, sec80c=150000, nps_80ccd_1b=50000, health_ins_self=25000, health_ins_parents=50000, parents_senior=True)
    add("ded", "deductions only matter in old regime (new unaffected)", gross_salary=800000, sec80c=150000)
    add("ded", "break-even near 15.75L with 3.75L+ deductions", gross_salary=1575000, sec80c=150000, nps_80ccd_1b=50000, health_ins_self=25000, health_ins_parents=50000, parents_senior=True, home_loan_interest=200000)
    # home loan
    for amt in (150000, 200000, 250000):
        add("homeloan", f"self-occupied purchase loan interest {amt} (cap 2L)", gross_salary=1400000, home_loan_interest=amt)
    add("homeloan", "repair loan interest (cap 30k)", gross_salary=1400000, home_loan_interest=80000, home_loan_purchase=False)
    add("homeloan", "home loan + 80C: old regime wins", gross_salary=1800000, home_loan_interest=200000, sec80c=150000, nps_80ccd_1b=50000)
    add("homeloan", "home loan ignored by new regime", gross_salary=900000, home_loan_interest=200000)
    # degenerate
    add("degenerate", "zero salary", gross_salary=0)
    add("degenerate", "salary below old standard deduction", gross_salary=40000)
    add("degenerate", "salary between 50k and 75k", gross_salary=60000)
    add("degenerate", "deductions exceed gross total income", gross_salary=200000, sec80c=150000, nps_80ccd_1b=50000, health_ins_self=25000)
    add("degenerate", "age exactly 60 is senior", age=60, gross_salary=800000)
    add("degenerate", "age exactly 80 is super senior", age=80, gross_salary=800000)
    add("degenerate", "age 59 is not senior", age=59, gross_salary=800000)
    add("degenerate", "age 79 is senior not super senior", age=79, gross_salary=800000)
    # rounding
    for g in (1275004, 1275005, 1275006, 975003, 1137777, 2333333):
        add("rounding", f"salary {g}: income not a multiple of 10", gross_salary=g)
    # mixed realistic profiles
    rng = random.Random(2425)
    while len(cases) < 230:
        g = rng.choice([4, 6, 8, 9, 10, 12, 14, 16, 18, 22, 28, 35, 45, 60, 85]) * 100000 + rng.randrange(0, 100000, 500)
        basic = int(g * rng.choice([0.4, 0.5]))
        p = dict(gross_salary=g, age=rng.choice([25, 30, 38, 45, 52, 61, 67, 82]), basic_da=basic)
        if rng.random() < 0.6:
            p.update(hra_received=int(basic * rng.choice([0.4, 0.5])), rent_paid=rng.randrange(120000, 720000, 6000),
                     metro=rng.random() < 0.5)
        if rng.random() < 0.7:
            p["sec80c"] = rng.choice([50000, 100000, 150000, 200000])
        if rng.random() < 0.3:
            p["nps_80ccd_1b"] = rng.choice([25000, 50000])
        if rng.random() < 0.5:
            p["health_ins_self"] = rng.choice([12000, 20000, 25000, 32000])
        if rng.random() < 0.4:
            p["health_ins_parents"] = rng.choice([18000, 30000, 45000])
            p["parents_senior"] = rng.random() < 0.6
        if rng.random() < 0.25:
            p["home_loan_interest"] = rng.choice([90000, 160000, 200000, 240000])
        add("mixed", "seeded realistic profile", **p)

    for c in cases:
        c["expected"] = oracle(c["input"], fy)
    return cases


def main():
    fy = sys.argv[1] if len(sys.argv) > 1 else "2024-25"
    cases = build(fy)
    out = OUT if fy == "2024-25" else OUT.with_name(f"cases_fy{fy.replace('-', '_')}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(cases, indent=1))
    groups = {}
    for c in cases:
        groups[c["group"]] = groups.get(c["group"], 0) + 1
    print(f"{len(cases)} cases -> {out.relative_to(ROOT)}  {groups}")


if __name__ == "__main__":
    main()
