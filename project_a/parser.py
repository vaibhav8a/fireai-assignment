"""Plain-language front end: LLM extraction + deterministic clarification policy.

Split of responsibilities
  * The LLM only reads the sentence and fills a fixed set of fields (with the
    quote it relied on). It never computes tax.
  * Everything after that is deterministic code: unit checks, the decision to
    answer or ask, and the tax itself (project_a/engine.py).

Clarification policy ("ask only when the answer depends on it")
  1. No usable gross salary (missing, or only take-home pay given) -> ask for it.
  2. Otherwise build every plausible completion of what is unknown or
     conflicting: each conflicting value; for a deduction mentioned without an
     amount, nothing and the legal cap; for rent without basic/HRA, no
     exemption and the largest plausible one; metro unknown -> both; age
     unknown -> below 60 and 60-79; parents' age unknown -> both.
  3. If every completion gives the same recommended regime AND the same tax
     under it, answer and state the assumptions. Otherwise ask the one question
     that settles it (the first field that, varied alone, changes the answer).
  Deductions that are never mentioned are taken as zero, and the answer says
  how much more the old regime would need to win (engine break-even).
"""
from __future__ import annotations

import itertools
import json
import re
from dataclasses import asdict, fields as dc_fields
from pathlib import Path

from common import llm
from project_a.engine import TaxInput, compute, inr, load_law, render

FIELDS = [f.name for f in dc_fields(TaxInput)]
NUMERIC = [f for f in FIELDS if f not in ("metro", "parents_senior", "home_loan_purchase")]

SYSTEM = "You turn an Indian salaried taxpayer's message into structured fields. Output JSON only."

PROMPT = """Read the message (English, Hindi, Hinglish or mixed) and fill this JSON object.

Rules:
- All amounts are ANNUAL rupees as integers. Convert: "12 LPA"/"12 lakh" = 1200000; "1.5 cr"/"1.5 crore" = 15000000;
  "50k"/"50 hazaar" = 50000; monthly figures x 12; "1,23,45,678" = 12345678. Add a stated annual bonus to salary.
- gross_salary: annual gross salary before tax. Treat CTC/package as gross salary (set salary_basis "ctc").
  If only take-home / in-hand pay is given, leave gross_salary null and set salary_basis "take_home".
- age: the person's own age (not a parent's) on 31 March 2025, in whole years. If they say they turn a new age before that date, use the new age; otherwise use the age they state (an 81-year-old is 81). null if not stated.
- basic_da = basic + DA per year; hra_received = HRA component per year; rent_paid per year.
- metro: true if the rented home is in Delhi/New Delhi, Mumbai, Kolkata or Chennai; false for any other named city; null if no city.
- sec80c: total of PPF, ELSS, EPF, LIC, tuition fees, home-loan principal etc. "80C maxed out"/"80C full" = 150000.
- nps_80ccd_1b: own extra NPS contribution. health_ins_self: premium for self/spouse/children. health_ins_parents: premium for parents.
- checkup_self / checkup_parents: preventive health check-up spend. parents_senior: true if a parent is 60+, false if both are under 60, null if unknown.
- home_loan_interest: annual interest on a loan for the house they live in. home_loan_purchase: true if the loan was to buy/build, false if for repairs, null if unknown.
- Leave a field null if the message does not mention it. If it says there is none ("no investments", "kuch deduction nahi"), set the related amounts to 0.
- mentioned_without_amount: field names the message mentions with no usable amount (e.g. "I have a home loan" -> "home_loan_interest").
- conflicts: when the message gives two different values for the same field, list them; put null in that field.
- evidence: for each non-null field, the short quote it came from.

Return exactly:
{{"gross_salary": null, "salary_basis": "gross|ctc|take_home|not_stated", "age": null, "basic_da": null,
 "hra_received": null, "rent_paid": null, "metro": null, "sec80c": null, "nps_80ccd_1b": null,
 "health_ins_self": null, "health_ins_parents": null, "checkup_self": null, "checkup_parents": null,
 "parents_senior": null, "home_loan_interest": null, "home_loan_purchase": null,
 "mentioned_without_amount": [], "conflicts": [{{"field": "", "values": []}}], "evidence": {{}}}}

Message: <<<{text}>>>"""


_UNITS = {"crore": 10_000_000, "cr": 10_000_000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000,
          "lacs": 100_000, "l": 100_000, "lpa": 100_000, "k": 1_000, "thousand": 1_000}


def to_amount(v):
    """Turn what the model returned for an amount into whole rupees, or None if it can't be read.

    The model is asked for plain numbers but sometimes echoes the user's words
    ("12 lakh per year", "1.5 lakh a month"). Monthly figures are annualised.
    Anything ambiguous returns None, so the policy treats it as unknown and asks.
    """
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(round(v))
    m = re.fullmatch(r"\s*(?:rs\.?|inr|₹)?\s*([\d,]*\.?\d+)\s*([a-z]+)?\b(.*)", str(v).lower())
    if not m:
        return None
    num, unit, rest = float(m.group(1).replace(",", "")), m.group(2), m.group(3)
    if unit and unit not in _UNITS and unit not in ("per", "a", "an", "pa", "p"):
        return None
    if unit in _UNITS:
        num *= _UNITS[unit]
    elif unit in ("per", "a", "an", "pa", "p"):
        rest = unit + rest
    if re.search(r"\b(month|monthly|pm|p\.m)\b", rest):
        num *= 12
    return int(round(num))


def extract(text: str, *, repeat: int = 0, model: str | None = None) -> tuple[dict, llm.LLMResult]:
    res = llm.call(PROMPT.format(text=text), system=SYSTEM, namespace="a_parser", repeat=repeat, model=model)
    data = res.json()
    for f in NUMERIC:
        if data.get(f) is not None:
            data[f] = to_amount(data[f])
    conflicts = []
    for c in data.get("conflicts") or []:
        if not c.get("field"):
            continue
        vals = c.get("values") or []
        if c["field"] in NUMERIC:
            vals = sorted({a for a in map(to_amount, vals) if a is not None})
        if len(vals) >= 2:
            conflicts.append({"field": c["field"], "values": vals})
        elif c["field"] in NUMERIC and len(c.get("values") or []) >= 2:
            # the user gave two figures we can't both read: treat the field as unknown so we ask
            data[c["field"]] = None
    data["conflicts"] = conflicts
    return data, res


# ---------------------------------------------------------------- policy
CAPS = {"sec80c": [0, 150000], "nps_80ccd_1b": [0, 50000], "health_ins_self": [0, 50000],
        "health_ins_parents": [0, 50000], "home_loan_interest": [0, 200000], "checkup_self": [0, 5000],
        "checkup_parents": [0, 5000]}
QUESTIONS = {
    "gross_salary": "What is your total annual salary before tax (gross, not take-home)?",
    "age": "How old are you (on 31 March 2025)?",
    "basic_da": "What are your annual basic salary + DA and the HRA you receive? Both are needed for the HRA exemption.",
    "hra_received": "What are your annual basic salary + DA and the HRA you receive? Both are needed for the HRA exemption.",
    "rent_paid": "How much rent do you pay in a year?",
    "metro": "Which city is your rented home in? (Delhi, Mumbai, Kolkata and Chennai get a higher HRA limit.)",
    "home_loan_interest": "How much interest did you pay on the home loan this year?",
    "home_loan_purchase": "Was the home loan taken to buy or build the house (not for repairs)?",
    "parents_senior": "Is either of your parents 60 or older?",
}


def _questions_for(field: str) -> str:
    return QUESTIONS.get(field, f"What is the amount for {field.replace('_', ' ')} this year?")


def _hra_options(base: dict, metro_opts) -> list[dict]:
    """Smallest and largest plausible HRA exemption when basic/HRA are unknown."""
    g, rent = base["gross_salary"], base.get("rent_paid") or 0
    opts = [{"basic_da": 0, "hra_received": 0}]
    best, best_ex = None, -1
    for share in (0.3, 0.4, 0.5, 0.6):
        b = int(g * share)
        for hshare in (0.4, 0.5):
            h = int(b * hshare)
            for m in metro_opts:
                ex = min(h, max(0, rent - b // 10), b * (0.5 if m else 0.4))
                if ex > best_ex:
                    best_ex, best = ex, {"basic_da": b, "hra_received": h}
    return opts + [best]


def decide(ex: dict, fy: str) -> dict:
    law = load_law(fy)
    conflicts = {c["field"]: c["values"] for c in ex.get("conflicts", []) if c.get("field") in FIELDS}
    unknown_amounts = [f for f in ex.get("mentioned_without_amount") or [] if f in FIELDS]
    if "gross_salary" not in conflicts and not ex.get("gross_salary"):
        why = " Take-home pay is after tax and deductions, so it cannot be used." if ex.get("salary_basis") == "take_home" else ""
        return {"action": "ask", "ask_field": "gross_salary", "question": QUESTIONS["gross_salary"] + why}

    base = {f: ex.get(f) for f in FIELDS if ex.get(f) is not None}
    assumptions = []
    # dimensions to vary: field -> list of partial dicts
    dims: dict[str, list[dict]] = {}
    for f, vals in conflicts.items():
        dims[f] = [{f: v} for v in vals if v is not None] or [{}]
    for f in unknown_amounts:
        if f == "gross_salary" or f in conflicts:
            continue
        if f in CAPS:
            dims[f] = [{f: v} for v in CAPS[f]]
    if "age" not in base and "age" not in conflicts:
        dims["age"] = [{"age": 30}, {"age": 65}]
        assumptions.append("age taken as below 60")
    rent = base.get("rent_paid") or 0
    metro_known = "metro" in base or "metro" in conflicts
    if rent and ("basic_da" not in base or "hra_received" not in base):
        mopts = conflicts.get("metro") or ([base["metro"]] if "metro" in base else [True, False])
        dims["basic_da"] = _hra_options({**base, "gross_salary": base.get("gross_salary") or max(conflicts.get("gross_salary", [0]))}, mopts)
        assumptions.append("no HRA exemption counted (basic and HRA not given)")
    elif rent and not metro_known:
        dims["metro"] = [{"metro": True}, {"metro": False}]
        assumptions.append("rented home taken as outside the four metros")
    if (base.get("health_ins_parents") or "health_ins_parents" in unknown_amounts) and "parents_senior" not in base:
        dims["parents_senior"] = [{"parents_senior": False}, {"parents_senior": True}]
        assumptions.append("parents taken as under 60")
    if base.get("home_loan_interest") or "home_loan_interest" in dims:
        base.setdefault("home_loan_purchase", True)

    def outcome(over: dict):
        inp = {**base, **over}
        inp.setdefault("gross_salary", 0)
        r = compute(TaxInput(**{k: v for k, v in inp.items() if k in FIELDS}), fy, law)
        tax = r.new.tax_payable if r.recommended == "new" else r.old.tax_payable
        return r.recommended, tax

    def all_outcomes(dim_names):
        combos = itertools.product(*[dims[d] for d in dim_names]) if dim_names else [()]
        return {outcome({k: v for part in combo for k, v in part.items()}) for combo in combos}

    outs = all_outcomes(list(dims))
    if len(outs) > 1:
        # find the single field whose variation alone changes the answer (priority: conflicts first)
        order = list(conflicts) + [d for d in dims if d not in conflicts]
        culprit = next((d for d in order if len({outcome(p) for p in dims[d]}) > 1), order[0])
        if culprit in conflicts:
            q = f"You gave two values for {culprit.replace('_', ' ')} ({', '.join(str(v) for v in conflicts[culprit])}). Which is right?"
        else:
            q = _questions_for(culprit)
        return {"action": "ask", "ask_field": culprit, "question": q, "scenarios": len(outs)}

    # answer: pick the default completion (first option on every dimension except conflicts, which do not matter)
    chosen = {k: v for d in dims for k, v in dims[d][0].items()}
    for f in unknown_amounts:
        if f in CAPS and f not in conflicts:
            assumptions.append(f"{f.replace('_', ' ')} amount not given; the recommendation is the same from 0 to {inr(CAPS[f][1])}")
    for f, vals in conflicts.items():
        assumptions.append(f"conflicting {f.replace('_', ' ')} ({vals}) does not change the answer")
    inp = TaxInput(**{k: v for k, v in {**base, **chosen}.items() if k in FIELDS})
    return {"action": "answer", "input": asdict(inp), "assumptions": assumptions}


def respond(text: str, fy: str, *, repeat: int = 0, model: str | None = None) -> dict:
    ex, res = extract(text, repeat=repeat, model=model)
    d = decide(ex, fy)
    d["extraction"] = ex
    d["llm"] = {"input_tokens": res.input_tokens, "output_tokens": res.output_tokens,
                "latency_s": res.latency_s, "cost_usd": res.cost_usd, "cached": res.cached}
    if d["action"] == "answer":
        law = load_law(fy)
        r = compute(TaxInput(**d["input"]), fy, law)
        d["result"] = r.as_dict()
        d["text"] = ("Assumptions: " + "; ".join(d["assumptions"]) + ".\n\n" if d["assumptions"] else "") + render(r, law)
    else:
        d["text"] = d["question"]
    return d


if __name__ == "__main__":
    import sys
    print(json.dumps(respond(" ".join(sys.argv[1:]) or "Meri salary 12 lakh hai, age 30", "2024-25"), indent=1, default=str)[:4000])
