"""Measure the three implementations and the plain-language parser.

    python -m project_a.measure [FY]        # FY = 2024-25 (default) or 2025-26

Writes project_a/reports/metrics_fy<FY>.json and .md. LLM calls replay from
llm_cache/ when recorded; without a cache entry and without GEMINI_API_KEY the
LLM rows are reported as "not run" instead of failing.

Sizes (env): A_LLM_CASES (query-time subset, default 44 = 4 per group),
A_DET_CASES (cases repeated 10x for determinism, default 5), A_COMPILES (default 3).
"""
from __future__ import annotations

import json
import math
import os
import statistics
import sys
import time
from pathlib import Path

from common import llm
from project_a import llm_variants as lv
from project_a.engine import TaxInput, compute, load_law

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "project_a" / "data"
REPORTS = ROOT / "project_a" / "reports"
N_B = int(os.environ.get("A_LLM_CASES", "44"))
# After the law change, (b) is re-checked on a smaller subset (2 per group) to save free-tier quota.
N_B_CHANGE = int(os.environ.get("A_LLM_CASES_2025_26", "22"))
N_DET = int(os.environ.get("A_DET_CASES", "5"))
N_COMPILES = int(os.environ.get("A_COMPILES", "3"))
REPEATS = 10


def load_cases(fy):
    name = "cases.json" if fy == "2024-25" else f"cases_fy{fy.replace('-', '_')}.json"
    return json.loads((DATA / name).read_text())


def stratified(cases, n):
    groups = {}
    for c in cases:
        groups.setdefault(c["group"], []).append(c)
    k = max(1, math.ceil(n / len(groups)))
    out = []
    for g, cs in groups.items():
        step = max(1, len(cs) // k)
        out += cs[::step][:k]
    return out[:n] if len(out) > n else out


def score(new_tax, old_tax, rec, exp):
    exact = new_tax == exp["new_tax"] and old_tax == exp["old_tax"]
    near = abs(new_tax - exp["new_tax"]) <= 10 and abs(old_tax - exp["old_tax"]) <= 10
    return exact, near, rec == exp["recommended"]


def pct(x, n):
    return round(100 * x / n, 1) if n else None


def ms(xs):
    return {"median_ms": round(statistics.median(xs) * 1000, 3), "p95_ms": round(sorted(xs)[int(0.95 * (len(xs) - 1))] * 1000, 3)}


def run_engine(cases, law, label):
    """Implementations (a) and (c): deterministic interpreter over a law config."""
    exact = near = rec_ok = traced = 0
    lat, failures = [], []
    for c in cases:
        inp = TaxInput(**c["input"])
        t0 = time.perf_counter()
        r = compute(inp, law["fy"], law)
        lat.append(time.perf_counter() - t0)
        e, n_, ro = score(r.new.tax_payable, r.old.tax_payable, r.recommended, c["expected"])
        exact += e; near += n_; rec_ok += ro; traced += r.new.verify() and r.old.verify()
        if not e:
            failures.append({"id": c["id"], "note": c["note"], "got": [r.new.tax_payable, r.old.tax_payable],
                             "expected": [c["expected"]["new_tax"], c["expected"]["old_tax"]]})
    det_cases = cases[:10]
    det = all(len({json.dumps(compute(TaxInput(**c["input"]), law["fy"], law).as_dict(), default=str) for _ in range(REPEATS)}) == 1
              for c in det_cases)
    n = len(cases)
    return {"implementation": label, "cases": n, "exact_pct": pct(exact, n), "within_10_pct": pct(near, n),
            "recommendation_pct": pct(rec_ok, n), "traceable_pct": pct(traced, n),
            "deterministic_pct": 100.0 if det else 0.0, "latency": ms(lat), "llm_cost_per_1000_usd": 0.0,
            "failures": failures[:25], "n_failures": len(failures)}


def run_query_time(cases, fy):
    law = load_law(fy)
    clause_ids = set(law["clauses"]) | {"INPUT"}
    subset = stratified(cases, N_B if fy == "2024-25" else N_B_CHANGE)
    rows, lat, cost = [], [], []
    partial = None
    try:
        for c in subset:
            out, res = lv.query_time(TaxInput(**c["input"]), fy)
            lat.append(res.latency_s); cost.append(res.cost_usd)
            try:
                nt, ot = int(round(float(out["new"]["tax_payable"]))), int(round(float(out["old"]["tax_payable"])))
                rec = str(out.get("recommended", "")).strip().lower()
            except Exception:
                nt = ot = -1; rec = ""
            e, n_, ro = score(nt, ot, rec, c["expected"])
            rows.append({"id": c["id"], "group": c["group"], "exact": e, "within_10": n_, "rec_ok": ro,
                         "traceable": lv.trace_ok(out, "new", clause_ids) and lv.trace_ok(out, "old", clause_ids),
                         "got": [nt, ot], "expected": [c["expected"]["new_tax"], c["expected"]["old_tax"]]})
        # determinism: same request repeated 10 times
        det_rows = []
        for c in subset[:N_DET]:
            answers = set()
            for rep in range(REPEATS):
                out, res = lv.query_time(TaxInput(**c["input"]), fy, repeat=rep)
                if rep:
                    lat.append(res.latency_s); cost.append(res.cost_usd)
                try:
                    answers.add((int(round(float(out["new"]["tax_payable"]))), int(round(float(out["old"]["tax_payable"]))),
                                 str(out.get("recommended"))))
                except Exception:
                    answers.add(("unparseable",))
            det_rows.append({"id": c["id"], "distinct_answers": len(answers)})
    except llm.QuotaExhausted as e:
        partial = f"stopped early: {e}"
    except llm.LLMUnavailable as e:
        return {"implementation": "(b) LLM at query time", "status": f"not run: {e}"}
    if not rows:
        return {"implementation": "(b) LLM at query time", "status": f"not run: {partial}"}
    n = len(rows)
    by_group = {}
    for r in rows:
        g = by_group.setdefault(r["group"], [0, 0])
        g[0] += r["exact"]; g[1] += 1
    return {"implementation": "(b) LLM at query time", "model": llm.DEFAULT_MODEL, "cases": n,
            "exact_pct": pct(sum(r["exact"] for r in rows), n), "within_10_pct": pct(sum(r["within_10"] for r in rows), n),
            "recommendation_pct": pct(sum(r["rec_ok"] for r in rows), n), "traceable_pct": pct(sum(r["traceable"] for r in rows), n),
            "deterministic_pct": pct(sum(d["distinct_answers"] == 1 for d in det_rows), len(det_rows)),
            "determinism_cases": len(det_rows),
            "determinism": det_rows, "latency": {"median_ms": round(statistics.median(lat) * 1000), "p95_ms": round(sorted(lat)[int(0.95 * (len(lat) - 1))] * 1000)},
            "llm_cost_per_1000_usd": round(1000 * statistics.mean(cost), 4),
            "exact_by_group": {g: f"{a}/{b}" for g, (a, b) in by_group.items()},
            "planned_cases": len(subset), "partial": partial,
            "failures": [r for r in rows if not r["exact"]]}


def run_compiled(cases, fy):
    compiles = []
    try:
        for rep in range(N_COMPILES):
            compiles.append(lv.compile_and_review(fy, repeat=rep))
    except llm.LLMUnavailable as e:
        if not compiles:
            return {"implementation": "(c) LLM-compiled rules", "status": f"not run: {e}"}, None
    first = compiles[0]
    same = [json.dumps(c["config"], sort_keys=True) == json.dumps(first["config"], sort_keys=True) for c in compiles]
    res = {"implementation": "(c) LLM-compiled rules", "model": llm.DEFAULT_MODEL,
           "compiles": [{k: v for k, v in c.items() if k != "config"} for c in compiles],
           "identical_configs_across_compiles": f"{sum(same)}/{len(same)}",
           "one_time_compile_cost_usd": round(sum(c["cost_usd"] for c in compiles) / len(compiles), 5)}
    if first["schema_errors"]:
        res["status"] = "compiled config rejected by schema validation"
        return res, None
    run = run_engine(cases, first["config"], "(c) LLM-compiled rules, run unreviewed")
    res.update({k: v for k, v in run.items() if k != "implementation"})
    return res, first


def run_parser(fy="2024-25"):
    from project_a import parser
    descs = json.loads((DATA / "descriptions.json").read_text())
    rows, lat, cost, det = [], [], [], []
    partial = None
    try:
        for d in descs:
            ex, res = parser.extract(d["text"])
            lat.append(res.latency_s); cost.append(res.cost_usd)
            dec = parser.decide(ex, fy)
            gold_ex = dict(d["gold"], conflicts=[{"field": k, "values": v} for k, v in d.get("conflicts", {}).items()],
                           mentioned_without_amount=d.get("mentioned_without_amount", []),
                           salary_basis="take_home" if d["id"] == "i05" else "gross")
            gold_dec = parser.decide(gold_ex, fy)
            fields_ok = [ex.get(f) == v or (isinstance(v, bool) is False and isinstance(ex.get(f), (int, float))
                                            and abs(ex.get(f) - v) < 1) for f, v in d["gold"].items()]
            conflicts_found = {c["field"] for c in ex.get("conflicts", [])}
            conflict_ok = set(d.get("conflicts", {})) <= conflicts_found
            action_ok = dec["action"] == d["expect"] and (dec["action"] == "answer" or dec.get("ask_field") in d.get("ask_about", []))
            tax_ok = None
            if dec["action"] == "answer" and gold_dec["action"] == "answer":
                a = compute(TaxInput(**dec["input"]), fy)
                b = compute(TaxInput(**gold_dec["input"]), fy)
                tax_ok = (a.recommended, a.new.tax_payable, a.old.tax_payable) == (b.recommended, b.new.tax_payable, b.old.tax_payable)
            rows.append({"id": d["id"], "kind": d["kind"], "fields_correct": f"{sum(fields_ok)}/{len(fields_ok)}",
                         "all_fields_ok": all(fields_ok), "conflicts_ok": conflict_ok, "action_ok": action_ok,
                         "answer_ok": tax_ok, "action": dec["action"], "ask_field": dec.get("ask_field"),
                         "wrong_fields": {f: [ex.get(f), v] for (f, v), ok in zip(d["gold"].items(), fields_ok) if not ok}})
        for d in descs[:: max(1, len(descs) // N_DET)][:N_DET]:
            seen = set()
            for rep in range(REPEATS):
                ex, res = parser.extract(d["text"], repeat=rep)
                if rep:
                    lat.append(res.latency_s); cost.append(res.cost_usd)
                ex.pop("evidence", None)
                seen.add(json.dumps(ex, sort_keys=True))
            det.append({"id": d["id"], "distinct_extractions": len(seen)})
    except llm.QuotaExhausted as e:
        partial = f"stopped early: {e}"
    except llm.LLMUnavailable as e:
        return {"implementation": "plain-language parser", "status": f"not run: {e}"}
    if not rows:
        return {"implementation": "plain-language parser", "status": f"not run: {partial}"}
    n = len(rows)
    kinds = {}
    for r in rows:
        k = kinds.setdefault(r["kind"], {"n": 0, "fields": 0, "action": 0})
        k["n"] += 1; k["fields"] += r["all_fields_ok"]; k["action"] += r["action_ok"]
    answered = [r for r in rows if r["answer_ok"] is not None]
    return {"implementation": "plain-language parser (LLM extraction + deterministic policy)", "model": llm.DEFAULT_MODEL,
            "descriptions": n, "all_fields_correct_pct": pct(sum(r["all_fields_ok"] for r in rows), n),
            "conflicts_detected_pct": pct(sum(r["conflicts_ok"] for r in rows if r["kind"] == "contradictory"),
                                          sum(1 for r in rows if r["kind"] == "contradictory")),
            "right_action_pct": pct(sum(r["action_ok"] for r in rows), n),
            "answers_matching_gold_pct": pct(sum(r["answer_ok"] for r in answered), len(answered)),
            "by_kind": kinds, "deterministic_pct": pct(sum(d["distinct_extractions"] == 1 for d in det), len(det)),
            "determinism_cases": len(det), "planned_descriptions": len(descs), "partial": partial,
            "determinism": det, "latency": {"median_ms": round(statistics.median(lat) * 1000), "p95_ms": round(sorted(lat)[int(0.95 * (len(lat) - 1))] * 1000)},
            "llm_cost_per_1000_usd": round(1000 * statistics.mean(cost), 4),
            "errors": [r for r in rows if not (r["all_fields_ok"] and r["action_ok"])]}


def to_md(m) -> str:
    lines = [f"# Project A metrics, FY {m['fy']}", "", f"Generated by `python -m project_a.measure {m['fy']}`.", "",
             "| Implementation | Cases | Exact tax (both regimes) | Within Rs 10 | Right regime | Traceable | Deterministic (10 repeats) | Median latency | p95 latency | LLM cost / 1,000 requests |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in m["implementations"]:
        if "status" in r and "exact_pct" not in r:
            lines.append(f"| {r['implementation']} | {r['status']} |||||||||")
            continue
        lat = r["latency"]
        c = r.get("llm_cost_per_1000_usd", 0)
        lines.append(f"| {r['implementation']} | {r['cases']} | {r['exact_pct']}% | {r['within_10_pct']}% | {r['recommendation_pct']}% | "
                     f"{r['traceable_pct']}% | {r['deterministic_pct']}% | {lat['median_ms']} ms | {lat['p95_ms']} ms | "
                     f"${c} (Rs {round(c * llm.USD_TO_INR, 2)}) |")
    for r in m["implementations"]:
        if r.get("partial"):
            lines += ["", f"Note: {r['implementation']} covered {r['cases']} of {r['planned_cases']} planned cases ({r['partial']})."]
    p = m.get("parser", {})
    if p.get("partial"):
        lines += ["", f"Note: the parser covered {p['descriptions']} of {p['planned_descriptions']} descriptions ({p['partial']})."]
    if "descriptions" in p:
        lines += ["", "## Plain-language parser", "",
                  f"- descriptions: {p['descriptions']}; all fields right: {p['all_fields_correct_pct']}%; right action (answer vs ask, and what to ask): {p['right_action_pct']}%",
                  f"- conflicts detected in contradictory descriptions: {p['conflicts_detected_pct']}%; answers matching gold: {p['answers_matching_gold_pct']}%",
                  f"- deterministic over 10 repeats: {p['deterministic_pct']}%; median latency {p['latency']['median_ms']} ms; cost per 1,000: ${p['llm_cost_per_1000_usd']}",
                  "", "| Kind | n | all fields right | right action |", "|---|---|---|---|"]
        lines += [f"| {k} | {v['n']} | {v['fields']} | {v['action']} |" for k, v in p["by_kind"].items()]
    elif p:
        lines += ["", f"Parser: {p.get('status')}"]
    return "\n".join(lines) + "\n"


def main(fy="2024-25"):
    cases = load_cases(fy)
    law = load_law(fy)
    impls = [run_engine(cases, law, "(a) hand-coded rules")]
    impls.append(run_query_time(cases, fy))
    comp, _ = run_compiled(cases, fy)
    impls.append(comp)
    m = {"fy": fy, "implementations": impls}
    if fy == "2024-25":
        m["parser"] = run_parser(fy)
    REPORTS.mkdir(exist_ok=True)
    tag = fy.replace("-", "_")
    (REPORTS / f"metrics_fy{tag}.json").write_text(json.dumps(m, indent=1, default=str))
    (REPORTS / f"metrics_fy{tag}.md").write_text(to_md(m))
    print(to_md(m))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "2024-25")
