"""Implementations (b) and (c).

(b) LLM at query time: the rule text plus the person's facts go to the model on
    every request; the model returns both regimes' tax with a clause-tagged
    breakdown. Nothing is cached between people.
(c) LLM-compiled rules: the model reads the same rule text ONCE and writes a law
    config in the schema of project_a/law/schema.json. The config is validated
    against the schema, diffed field by field against the reviewed reference,
    and then executed by the deterministic engine. No LLM call per request.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import jsonschema
import yaml

from common import llm
from project_a.engine import TaxInput, load_law

ROOT = Path(__file__).resolve().parents[1]
LAW_TEXT = ROOT / "project_a" / "law_text"
LAW_DIR = ROOT / "project_a" / "law"
COMPILED = ROOT / "project_a" / "compiled"
TAX_CLAUSES_PREFIX = ("SLAB", "87A", "SUR", "CESS", "RND-TAX")

# ----------------------------------------------------------------- (b)
Q_SYSTEM = "You are a careful Indian income-tax calculator. Use only the rules given. Output JSON only."
Q_PROMPT = """RULES ({fy}):
{law}

PERSON (annual rupees; any deduction not listed is zero; booleans as given):
{facts}

Compute the tax under BOTH regimes exactly as the rules say, then recommend one.
Return exactly this JSON:
{{"new": {{"taxable_income": 0, "tax_payable": 0,
          "income_lines": [{{"label": "", "amount": 0, "clause": ""}}],
          "tax_lines": [{{"label": "", "amount": 0, "clause": ""}}]}},
  "old": {{"taxable_income": 0, "tax_payable": 0, "income_lines": [], "tax_lines": []}},
  "recommended": "new or old",
  "explanation": "one or two plain sentences"}}
income_lines: salary, each exemption/deduction (negative), total income. tax_lines: each slab's tax, rebate (negative),
surcharge, marginal relief (negative), cess, rounding. Every line's "clause" is one clause id from the rules (e.g. "SLAB-NEW").
The tax_lines must add up exactly to tax_payable."""


def facts_for(inp: TaxInput) -> str:
    d = {k: v for k, v in asdict(inp).items() if v not in (0, False) or k in ("gross_salary", "age")}
    if inp.home_loan_interest:
        d["home_loan_purchase"] = inp.home_loan_purchase
    return json.dumps(d)


def query_time(inp: TaxInput, fy: str, *, repeat: int = 0, model: str | None = None,
               temperature: float = 0.0):
    law_text = (LAW_TEXT / f"fy{fy.replace('-', '_')}.md").read_text()
    prompt = Q_PROMPT.format(fy=fy, law=law_text, facts=facts_for(inp))
    # Tax arithmetic is multi-step reasoning: Google's guidance for 3.x is thinking_level medium or high.
    res = llm.call(prompt, system=Q_SYSTEM, namespace=f"a_query_{fy}", repeat=repeat, model=model,
                   temperature=temperature, thinking_level="medium")
    try:
        out = res.json()
    except Exception:
        out = {"_parse_error": res.text[:500]}
    return out, res


def trace_ok(out: dict, regime: str, clause_ids: set[str]) -> bool:
    """Every line cites a real clause and the tax lines sum to the tax payable (within Rs 1)."""
    try:
        r = out[regime]
        lines = (r.get("income_lines") or []) + (r.get("tax_lines") or [])
        if not lines or any(str(l.get("clause", "")).strip("[] ") not in clause_ids for l in lines):
            return False
        total = sum(float(l["amount"]) for l in r["tax_lines"])
        return abs(total - float(r["tax_payable"])) <= 1
    except Exception:
        return False


# ----------------------------------------------------------------- (c)
C_SYSTEM = "You translate tax law into a machine-readable config. Output JSON only, valid against the schema."
C_PROMPT = """Translate these rules into ONE JSON object that validates against the JSON Schema below.

Conventions the interpreter relies on:
- Amounts are integer rupees; rates are fractions (5% -> 0.05).
- slabs: ordered list of {{"upto": upper bound of the band or null for the top band, "rate": rate on income inside the band}}.
  The first band is the nil band (rate 0).
- rebate_87a: income_limit, max_rebate, marginal_relief (true if tax may not exceed the income above the limit).
- surcharge: list of {{"above": threshold, "rate": rate}} in increasing order; omit thresholds that do not apply to that regime.
- hra: metro_pct and non_metro_pct are fractions of basic+DA; rent_excess_over_salary_pct is the 10% in "rent minus 10% of salary";
  metro_cities in lower case.
- clauses: map each clause id used in the rules to a one-line citation.
- rounding: nearest multiple used for total income and for tax.

JSON Schema:
{schema}

RULES ({fy}):
{law}"""


def compile_law(fy: str, *, repeat: int = 0, model: str | None = None) -> tuple[dict, llm.LLMResult]:
    law_text = (LAW_TEXT / f"fy{fy.replace('-', '_')}.md").read_text()
    schema = (LAW_DIR / "schema.json").read_text()
    res = llm.call(C_PROMPT.format(schema=schema, fy=fy, law=law_text), system=C_SYSTEM,
                   namespace=f"a_compile_{fy}", repeat=repeat, model=model, thinking_budget=None,
                   thinking_level="medium")
    return res.json(), res


def validate(cfg: dict) -> list[str]:
    schema = json.loads((LAW_DIR / "schema.json").read_text())
    v = jsonschema.Draft202012Validator(schema)
    errs = [f"{'/'.join(map(str, e.path))}: {e.message}" for e in v.iter_errors(cfg)]
    # semantic checks the schema cannot express
    def slabs_ok(s):
        ups = [b["upto"] for b in s]
        return ups[-1] is None and all(isinstance(u, int) for u in ups[:-1]) and ups[:-1] == sorted(ups[:-1]) and s[0]["rate"] == 0
    try:
        if not slabs_ok(cfg["new_regime"]["slabs"]):
            errs.append("new_regime/slabs: bands not increasing, or top band not open, or first band not nil")
        for k, s in cfg["old_regime"]["slabs"].items():
            if not slabs_ok(s):
                errs.append(f"old_regime/slabs/{k}: bands not increasing, or top band not open, or first band not nil")
    except Exception as e:  # noqa: BLE001
        errs.append(f"structure: {e}")
    return errs


def review_diff(cfg: dict, ref: dict, path: str = "") -> list[str]:
    """Leaf-by-leaf differences from the reviewed reference config (clause wording ignored)."""
    out = []
    if isinstance(ref, dict):
        for k in ref:
            if path == "" and k == "clauses":
                missing = sorted(set(ref["clauses"]) - set(cfg.get("clauses", {})))
                if missing:
                    out.append(f"clauses: missing ids {missing}")
                continue
            if k not in (cfg or {}):
                out.append(f"{path}{k}: missing")
            else:
                out += review_diff(cfg[k], ref[k], f"{path}{k}/")
    elif isinstance(ref, list):
        if not isinstance(cfg, list) or len(cfg) != len(ref):
            out.append(f"{path[:-1]}: {cfg!r} != reference {ref!r}")
        else:
            for i, (a, b) in enumerate(zip(cfg, ref)):
                out += review_diff(a, b, f"{path}{i}/")
    else:
        same = (cfg == ref) or (isinstance(cfg, str) and isinstance(ref, str) and cfg.lower() == ref.lower()) \
            or (isinstance(cfg, (int, float)) and isinstance(ref, (int, float)) and abs(cfg - ref) < 1e-9)
        if not same:
            out.append(f"{path[:-1]}: {cfg!r} != reference {ref!r}")
    return out


def compile_and_review(fy: str, *, repeat: int = 0, model: str | None = None) -> dict:
    cfg, res = compile_law(fy, repeat=repeat, model=model)
    errs = validate(cfg)
    ref = load_law(fy)
    diff = review_diff(cfg, ref)
    COMPILED.mkdir(exist_ok=True)
    name = f"fy{fy.replace('-', '_')}.llm{'' if repeat == 0 else f'.r{repeat}'}.yaml"
    (COMPILED / name).write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True))
    return {"file": f"project_a/compiled/{name}", "schema_errors": errs, "review_diff": diff,
            "input_tokens": res.input_tokens, "output_tokens": res.output_tokens,
            "latency_s": round(res.latency_s, 2), "cost_usd": res.cost_usd, "config": cfg}
