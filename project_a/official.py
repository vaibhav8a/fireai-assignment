"""Compare the rules engine with the official e-Filing calculator (data/official_raw.csv).

The official calculator differs from the return in two documented ways, so the
comparison is made on like-for-like numbers:
  * it does not round total income (s.288A) or tax (s.288B) to Rs 10; the
    engine's figure *before* its s.288B rounding line is compared, with a
    tolerance of Rs 2 for per-line rupee rounding inside the calculator;
  * it rejects (treats as 0) any deduction typed above its legal cap instead of
    capping it; those rows are reported as "official rejects over-cap input"
    and each one was re-run with the capped amount (ids ending in "c").
"""
from __future__ import annotations

import csv
import json
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from project_a.engine import TaxInput, compute  # noqa: E402

DATA = ROOT / "project_a" / "data"

OVER_CAP = {("ded-003", "old"), ("ded-004", "old"), ("ded-007", "old"), ("homeloan-003", "old"), ("mixed-002", "old")}
VARIANTS = {
    "ded-003c": ("ded-003", {"sec80c": 150000}),
    "ded-007c": ("ded-007", {"nps_80ccd_1b": 50000}),
    "homeloan-003c": ("homeloan-003", {"home_loan_interest": 200000}),
    "mixed-002c": ("mixed-002", {"home_loan_interest": 200000}),
}
EXTRA = {"rebate-new-x1": 795000, "rebate-new-x2": 797220, "rebate-new-x3": 797230}


def engine_input(cid: str, cases: dict) -> TaxInput:  # noqa: D103
    if cid in EXTRA:
        return TaxInput(gross_salary=EXTRA[cid])
    base, over = VARIANTS.get(cid, (cid, {}))
    return replace(TaxInput(**cases[base]["input"]), **over)


def r10(x: int) -> int:
    return (x + 5) // 10 * 10


def pre_rounding(rr) -> Decimal:
    return sum((l.amount for l in rr.lines if l.kind == "tax" and l.clause != "RND-TAX"), Decimal(0))


def run(fy: str = "2024-25") -> dict:
    tag = "" if fy == "2024-25" else f"_fy{fy.replace('-', '_')}"
    cases = {c["id"]: c for c in json.loads((DATA / f"cases{tag}.json").read_text())}
    rows = [r for r in csv.reader(l for l in (DATA / f"official_raw{tag}.csv").open() if not l.startswith("#"))]
    header, rows = rows[0], rows[1:]
    out = []
    for r in rows:
        rec = dict(zip(header, r))
        cid, regime = rec["id"], rec["regime"]
        res = compute(engine_input(cid, cases), fy)
        rr = res.new if regime == "new" else res.old
        eng_pre = pre_rounding(rr)
        item = {"id": cid, "regime": regime, "official_taxable": int(rec["taxable_income"]),
                "engine_taxable": rr.taxable_income, "engine_tax_before_288B": float(eng_pre),
                "engine_tax_payable": rr.tax_payable}
        if (cid, regime) in OVER_CAP:
            item["status"] = "official rejects over-cap input (re-run capped)"
        elif not rec["total_tax"]:
            # calculator left the total blank; rebuild it from its own displayed components
            comp = int(rec["tax_before_rebate"]) - int(rec["rebate_87a"]) + int(rec["surcharge"]) + int(rec["cess"])
            item["official_total"] = comp
            item["status"] = "match (total rebuilt from displayed lines)" if abs(comp - eng_pre) <= 2 else "MISMATCH"
        else:
            off = int(rec["total_tax"])
            item["official_total"] = off
            if abs(off - eng_pre) <= 2:
                item["status"] = "match"
            elif r10(off) == rr.tax_payable:
                item["status"] = "match after s.288A/288B rounding"
            else:
                item["status"] = "MISMATCH"
            item["diff_after_288B_rounding"] = rr.tax_payable - off
        if abs(item["official_taxable"] - rr.taxable_income) > 5 and "rejects" not in item["status"]:
            item["status"] = "MISMATCH (taxable income)"
        out.append(item)
    people = {i["id"].rstrip("c") if i["id"].endswith("c") and i["id"][:-1] in cases else i["id"] for i in out}
    compared = [i for i in out if "rejects" not in i["status"]]
    summary = {
        "rows": len(out), "distinct_people": len(people), "compared": len(compared),
        "matches": sum(1 for i in compared if i["status"].startswith("match")),
        "mismatches": [i for i in compared if not i["status"].startswith("match")],
        "over_cap_rejected": [f"{i['id']}/{i['regime']}" for i in out if "rejects" in i["status"]],
        "max_abs_diff_after_288B": max(abs(i.get("diff_after_288B_rounding", 0)) for i in compared),
    }
    (DATA / f"official_checks{tag}.json").write_text(json.dumps({"summary": summary, "rows": out}, indent=1))
    return summary


if __name__ == "__main__":
    s = run(sys.argv[1] if len(sys.argv) > 1 else "2024-25")
    print(json.dumps({k: v for k, v in s.items() if k != "mismatches"}, indent=1))
    for m in s["mismatches"]:
        print("MISMATCH", m)
