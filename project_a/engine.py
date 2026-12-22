"""Implementation (a): hand-coded rules.

The arithmetic lives here; every number it uses comes from a law config in
``project_a/law/*.yaml``. Each line of the computation carries the clause id it
was computed under, and the tax lines add up exactly to the tax payable, so
every rupee in an answer traces to a clause (checked in ``Result.verify``).

The same interpreter also runs the LLM-compiled configs (implementation c),
which is the point of that design: the LLM writes the numbers once, a person
reviews them, and execution stays deterministic.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path

import yaml

LAW_DIR = Path(__file__).resolve().parent / "law"
D = Decimal


@dataclass(frozen=True)
class TaxInput:
    """Structured facts about one salaried person for one financial year (annual rupees)."""
    gross_salary: int
    age: int = 30
    basic_da: int = 0            # basic + DA forming part of retirement benefits (for HRA)
    hra_received: int = 0
    rent_paid: int = 0
    metro: bool = False          # rented house in Delhi, Mumbai, Kolkata or Chennai
    sec80c: int = 0              # PPF, ELSS, EPF, LIC, tuition fees, principal... (aggregate)
    nps_80ccd_1b: int = 0        # own extra NPS contribution
    health_ins_self: int = 0     # premium for self, spouse, dependent children
    health_ins_parents: int = 0
    checkup_self: int = 0        # preventive health check-up (self/family)
    checkup_parents: int = 0
    parents_senior: bool = False
    home_loan_interest: int = 0  # self-occupied house
    home_loan_purchase: bool = True  # loan for purchase/construction taken on/after 1-4-1999

    @property
    def age_band(self) -> str:
        if self.age >= 80:
            return "super_senior_80_plus"
        if self.age >= 60:
            return "senior_60_79"
        return "below_60"


@dataclass
class Line:
    label: str
    amount: Decimal
    clause: str
    kind: str  # "income" | "deduction" | "tax" | "info"

    def as_dict(self):
        return {"label": self.label, "amount": str(self.amount), "clause": self.clause, "kind": self.kind}


@dataclass
class RegimeResult:
    regime: str
    taxable_income: int
    tax_payable: int
    lines: list[Line] = field(default_factory=list)

    def verify(self) -> bool:
        """Every rupee traces to a clause: tax lines sum to tax payable and all carry a clause id."""
        tax_lines = [l for l in self.lines if l.kind == "tax"]
        return (
            all(l.clause for l in self.lines)
            and sum((l.amount for l in tax_lines), D(0)) == D(self.tax_payable)
        )


@dataclass
class Result:
    fy: str
    new: RegimeResult
    old: RegimeResult
    recommended: str
    saving: int
    explanation: str

    def as_dict(self):
        return {
            "fy": self.fy, "recommended": self.recommended, "saving": self.saving,
            "new": {"taxable_income": self.new.taxable_income, "tax": self.new.tax_payable,
                    "lines": [l.as_dict() for l in self.new.lines]},
            "old": {"taxable_income": self.old.taxable_income, "tax": self.old.tax_payable,
                    "lines": [l.as_dict() for l in self.old.lines]},
            "explanation": self.explanation,
        }


@lru_cache(maxsize=None)
def load_law(fy: str, path: str | None = None) -> dict:
    p = Path(path) if path else LAW_DIR / f"fy{fy.replace('-', '_')}.yaml"
    return yaml.safe_load(p.read_text())


def _round_to(x: Decimal, nearest: int) -> int:
    """s.288A / s.288B: nearest multiple of `nearest`; a part of 5 or more rounds up."""
    return int((x / nearest).quantize(D(1), rounding=ROUND_HALF_UP) * nearest)


def inr(x) -> str:
    """Indian digit grouping: 1234567 -> '12,34,567'."""
    x = int(D(str(x)).quantize(D(1), rounding=ROUND_HALF_UP))
    s, neg = str(abs(x)), x < 0
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + "Rs " + s


def slab_tax(income: int, slabs: list[dict]) -> tuple[Decimal, list[tuple[int, int, float, Decimal]]]:
    """Tax on `income` under progressive slabs. Returns total and per-slab pieces."""
    total, lower, pieces = D(0), 0, []
    for s in slabs:
        upper = s["upto"]
        if income <= lower:
            break
        top = income if upper is None else min(income, upper)
        part = D(top - lower) * D(str(s["rate"]))
        pieces.append((lower, top, s["rate"], part))
        total += part
        if upper is None or income <= upper:
            break
        lower = upper
    return total, pieces


def _surcharge(income: int, tax: Decimal, slabs: list[dict], schedule: list[dict]):
    """Surcharge with marginal relief. Returns (surcharge_before_relief, relief, rate, threshold)."""
    rate, threshold, prev_rate = 0.0, 0, 0.0
    for i, s in enumerate(schedule):
        if income > s["above"]:
            rate, threshold = s["rate"], s["above"]
            prev_rate = schedule[i - 1]["rate"] if i > 0 else 0.0
    if rate == 0:
        return D(0), D(0), 0.0, 0
    sur = tax * D(str(rate))
    tax_at_t, _ = slab_tax(threshold, slabs)
    cap = tax_at_t * (1 + D(str(prev_rate))) + D(income - threshold)
    relief = max(D(0), tax + sur - cap)
    relief = min(relief, sur)
    return sur, relief, rate, threshold


def _finish(regime: str, income: int, slabs, rebate_cfg, sur_cfg, law, lines, clause_slab, clause_87a) -> RegimeResult:
    c = law["clauses"]
    tax, pieces = slab_tax(income, slabs)
    for lo, hi, rate, part in pieces:
        if part:
            lines.append(Line(f"{int(rate*100)}% on {inr(hi - lo)} ({inr(lo + 1 if lo else 0)} to {inr(hi)})",
                              part, clause_slab, "tax"))
    # s.87A rebate (resident individuals)
    rebate = D(0)
    if income <= rebate_cfg["income_limit"]:
        rebate = min(tax, D(rebate_cfg["max_rebate"]))
        why = f"total income {inr(income)} does not exceed {inr(rebate_cfg['income_limit'])}"
    elif rebate_cfg.get("marginal_relief"):
        excess = D(income - rebate_cfg["income_limit"])
        if tax > excess:
            rebate = tax - excess
            why = (f"marginal relief: tax may not exceed the {inr(excess)} by which income exceeds "
                   f"{inr(rebate_cfg['income_limit'])}")
    if rebate:
        lines.append(Line(f"Rebate u/s 87A ({why})", -rebate, clause_87a, "tax"))
    tax_after = tax - rebate
    sur, relief, rate, thr = _surcharge(income, tax_after, slabs, sur_cfg)
    if sur:
        lines.append(Line(f"Surcharge {int(rate*100)}% (total income above {inr(thr)})", sur, "SUR", "tax"))
    if relief:
        lines.append(Line(f"Marginal relief on surcharge (threshold {inr(thr)})", -relief, "SUR-MR", "tax"))
    base = tax_after + sur - relief
    cess = base * D(str(law["cess_rate"]))
    if cess:
        lines.append(Line(f"Health and Education Cess {int(law['cess_rate']*100)}% of {inr(base)}", cess, "CESS", "tax"))
    gross = base + cess
    payable = _round_to(gross, law["rounding"]["tax"])
    if D(payable) != gross:
        lines.append(Line("Rounding to nearest Rs 10", D(payable) - gross, "RND-TAX", "tax"))
    return RegimeResult(regime, income, payable, lines)


def compute_new(inp: TaxInput, law: dict) -> RegimeResult:
    cfg, lines = law["new_regime"], []
    lines.append(Line("Gross salary", D(inp.gross_salary), "INPUT", "income"))
    sd = min(cfg["standard_deduction"], inp.gross_salary)
    lines.append(Line("Standard deduction", D(-sd), "SD-NEW", "deduction"))
    if inp.hra_received and inp.rent_paid:
        lines.append(Line("HRA exemption not allowed (HRA fully taxable)", D(0), "HRA-NEW", "info"))
    if inp.home_loan_interest:
        lines.append(Line("Home-loan interest on self-occupied house not allowed", D(0), "HP-NEW", "info"))
    if inp.sec80c or inp.nps_80ccd_1b or inp.health_ins_self or inp.health_ins_parents:
        lines.append(Line("80C / 80CCD(1B) / 80D not allowed", D(0), "VIA-NEW", "info"))
    raw = max(0, inp.gross_salary - sd)
    income = _round_to(D(raw), law["rounding"]["total_income"])
    lines.append(Line("Total income (rounded)", D(income), "RND-INC", "income"))
    return _finish("new", income, cfg["slabs"], cfg["rebate_87a"], cfg["surcharge"], law, lines, "SLAB-NEW", "87A-NEW")


def hra_exemption(inp: TaxInput, cfg: dict) -> tuple[int, str]:
    if not (inp.hra_received and inp.rent_paid):
        return 0, ""
    sal = D(inp.basic_da)
    pct = cfg["metro_pct"] if inp.metro else cfg["non_metro_pct"]
    a = D(inp.hra_received)
    b = max(D(0), D(inp.rent_paid) - sal * D(str(cfg["rent_excess_over_salary_pct"])))
    c = sal * D(str(pct))
    ex = min(a, b, c)
    why = (f"least of HRA received {inr(a)}, rent minus 10% of salary {inr(b)}, "
           f"{int(pct*100)}% of salary {inr(c)}")
    return int(ex.quantize(D(1), rounding=ROUND_HALF_UP)), why


def deduction_80d(inp: TaxInput, cfg: dict) -> tuple[int, int]:
    """Returns (self/family deduction, parents deduction); check-up capped in aggregate."""
    cap = cfg["preventive_checkup_cap"]
    ck_self = min(inp.checkup_self, cap)
    ck_par = min(inp.checkup_parents, cap - ck_self)
    lim_self = cfg["self_family_senior"] if inp.age >= 60 else cfg["self_family"]
    lim_par = cfg["parents_senior"] if inp.parents_senior else cfg["parents"]
    return (min(inp.health_ins_self + ck_self, lim_self), min(inp.health_ins_parents + ck_par, lim_par))


def compute_old(inp: TaxInput, law: dict) -> RegimeResult:
    cfg, lines = law["old_regime"], []
    lines.append(Line("Gross salary", D(inp.gross_salary), "INPUT", "income"))
    hra, why = hra_exemption(inp, cfg["hra"])
    if hra:
        lines.append(Line(f"HRA exemption ({why})", D(-hra), "HRA", "deduction"))
    after_hra = inp.gross_salary - hra
    sd = min(cfg["standard_deduction"], after_hra)
    lines.append(Line("Standard deduction", D(-sd), "SD-OLD", "deduction"))
    salary_income = max(0, after_hra - sd)
    hp = 0
    if inp.home_loan_interest:
        cap = cfg["sec24b"]["self_occupied_cap"] if inp.home_loan_purchase else cfg["sec24b"]["other_cap"]
        hp = min(inp.home_loan_interest, cap)
        lines.append(Line(f"Loss from self-occupied house: interest u/s 24(b), capped at {inr(cap)}",
                          D(-hp), "HP-24B", "deduction"))
    gti = max(0, salary_income - hp)
    via = []
    if inp.sec80c:
        via.append(("Section 80C", min(inp.sec80c, cfg["sec80c_limit"]), "80C"))
    if inp.nps_80ccd_1b:
        via.append(("Section 80CCD(1B) NPS", min(inp.nps_80ccd_1b, cfg["sec80ccd_1b_limit"]), "80CCD1B"))
    d_self, d_par = deduction_80d(inp, cfg["sec80d"])
    if d_self:
        via.append(("Section 80D (self/family)", d_self, "80D"))
    if d_par:
        via.append(("Section 80D (parents" + (", senior)" if inp.parents_senior else ")"), d_par, "80D"))
    room = gti
    for label, amt, clause in via:
        take = min(amt, room)
        room -= take
        lines.append(Line(label + ("" if take == amt else " (limited to gross total income)"),
                          D(-take), clause if take == amt else "VIA-CAP", "deduction"))
    raw = room
    income = _round_to(D(raw), law["rounding"]["total_income"])
    lines.append(Line("Total income (rounded)", D(income), "RND-INC", "income"))
    return _finish("old", income, cfg["slabs"][inp.age_band], cfg["rebate_87a"], cfg["surcharge"],
                   law, lines, "SLAB-OLD", "87A-OLD")


def break_even_extra_deduction(inp: TaxInput, law: dict, new_tax: int) -> int | None:
    """Smallest extra old-regime deduction (beyond what the person has) that makes old <= new."""
    if compute_old(inp, law).tax_payable <= new_tax:
        return 0
    lo, hi = 0, inp.gross_salary
    probe = lambda extra: compute_old(TaxInput(**{**asdict(inp), "gross_salary": max(0, inp.gross_salary - extra)}), law)
    if probe(hi).tax_payable > new_tax:
        return None
    while hi - lo > 100:
        mid = (lo + hi) // 2
        if probe(mid).tax_payable <= new_tax:
            hi = mid
        else:
            lo = mid
    return hi


def compute(inp: TaxInput, fy: str, law: dict | None = None) -> Result:
    """fy is required: a default year silently computed the old law after the FY 2025-26 change."""
    law = law or load_law(fy)
    if law["fy"] != fy:
        raise ValueError(f"law config is for FY {law['fy']} but FY {fy} was requested")
    new, old = compute_new(inp, law), compute_old(inp, law)
    if old.tax_payable < new.tax_payable:
        rec, saving = "old", new.tax_payable - old.tax_payable
    else:
        rec, saving = "new", old.tax_payable - new.tax_payable
    parts = [f"New regime tax {inr(new.tax_payable)} on total income {inr(new.taxable_income)}; "
             f"old regime tax {inr(old.tax_payable)} on total income {inr(old.taxable_income)}."]
    if rec == "new":
        parts.append("Choose the new regime" + (f": it saves {inr(saving)}." if saving else
                     ": both cost the same and the new regime is the default [REGIME]."))
        be = break_even_extra_deduction(inp, law, new.tax_payable)
        if be:
            parts.append(f"The old regime would need about {inr(be)} more in deductions to match it.")
    else:
        parts.append(f"Choose the old regime: your deductions save {inr(saving)} over the new regime. "
                     "Opt out of the default new regime when filing the return [REGIME].")
    return Result(law["fy"], new, old, rec, saving, " ".join(parts))


def render(res: Result, law: dict) -> str:
    """Human-readable answer with clause citations."""
    out = [res.explanation, ""]
    for rr in (res.new, res.old):
        out.append(f"{rr.regime.upper()} REGIME")
        for l in rr.lines:
            if l.kind == "info":
                out.append(f"  - {l.label} [{l.clause}]")
            else:
                out.append(f"  {l.label:<70} {inr(l.amount):>16}  [{l.clause}]")
        out.append(f"  {'Tax payable':<70} {inr(rr.tax_payable):>16}")
        out.append("")
    used = sorted({l.clause for rr in (res.new, res.old) for l in rr.lines if l.clause in law["clauses"]})
    out.append("Clauses:")
    out += [f"  [{c}] {law['clauses'][c]}" for c in used]
    return "\n".join(out)


if __name__ == "__main__":
    import sys
    law = load_law(sys.argv[1] if len(sys.argv) > 1 else "2024-25")
    demo = TaxInput(gross_salary=1800000, age=32, basic_da=720000, hra_received=360000, rent_paid=300000,
                    metro=True, sec80c=150000, nps_80ccd_1b=50000, health_ins_self=22000,
                    health_ins_parents=38000, parents_senior=True, home_loan_interest=0)
    print(render(compute(demo, law["fy"], law), law))
