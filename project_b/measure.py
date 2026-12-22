"""Measure the detector families (and the hybrid) on the injected batches.

    python -m project_b.measure            # dev batch (seed 311) + held-out batch (seed 2024)

Per problem type: detection rate. Per family: false-alarm rate on untouched
rows, throughput, cost per million rows, explanation clarity (rubric 0-3).
The LLM family reviews a stratified subset (B_LLM_PER_TYPE injected rows per
type + B_LLM_CLEAN untouched rows); its cost and speed are scaled per million rows.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

import pandas as pd

from common import llm
from project_b import detect_llm, inject
from project_b.common import BATCH_LEVEL, CONTRACT, PROBLEMS, REPORTS
from project_b.detect_rules import Rules
from project_b.detect_stats import Stats

ROW_TYPES = [p for p in PROBLEMS if p not in BATCH_LEVEL]
LLM_TYPES = ["date_format_switch", "latlon_swap", "closed_before_created", "zip_borough_mismatch",
             "complaint_descriptor_mismatch", "resolution_contradicts_status", "pii_in_text"]
PER_TYPE = int(os.environ.get("B_LLM_PER_TYPE", "20"))
N_CLEAN = int(os.environ.get("B_LLM_CLEAN", "260"))
VCPU_HOUR_USD = 0.04  # assumption: on-demand ARM vCPU-hour, us-east-1, Dec 2026 order of magnitude
COLS = set(CONTRACT) | {"incident_address", "unique_key"}


def clarity(expl: str) -> int:
    """0-3: names a column, quotes the offending value, states the expectation it breaks."""
    e = str(expl)
    names_col = any(c.replace("_", " ") in e.replace("_", " ").lower() for c in COLS) or "zip" in e.lower() or "borough" in e.lower()
    has_value = bool(re.search(r"\d|'[^']+'|\"[^\"]+\"", e))
    expectation = bool(re.search(r"expected|should|allowed|history|contract|belongs|before|outside|never|only|not a|not iso|contradict|instead|swapped|identical|same", e, re.I))
    return int(names_col) + int(has_value) + int(expectation)


def with_batch_rows(flags: pd.DataFrame, batch_flags: list[dict], df: pd.DataFrame, family: str) -> pd.DataFrame:
    extra = []
    for b in batch_flags:
        if b.get("problem") == "null_spike_agency" and b.get("agency") in set(df.agency) and b.get("column") in df.columns:
            m = (df.agency == b["agency"]) & df[b["column"]].isna()
            extra += [(r, "null_spike_agency", b.get("explanation", "")) for r in df._row[m]]
    if extra:
        flags = pd.concat([flags, pd.DataFrame(extra, columns=["_row", "problem", "explanation"]).assign(family=family)])
    return flags.drop_duplicates(subset=["_row", "problem"])


def _verified_real(row: pd.Series, problem: str) -> bool:
    """Objective check for flags on untouched rows: is the defect really in the source data?"""
    if problem == "closed_before_created":
        c = pd.to_datetime(row.get("created_date"), format="ISO8601", errors="coerce")
        d = pd.to_datetime(row.get("closed_date"), format="ISO8601", errors="coerce")
        return bool(pd.notna(c) and pd.notna(d) and d < c)
    return False


def score_rows(flags: pd.DataFrame, labels: pd.DataFrame, pairs: dict, rows: list[str], df: pd.DataFrame | None = None) -> dict:
    rows = set(rows)
    lab = labels[labels._row.isin(rows)]
    flags = flags[flags._row.isin(rows)]
    label_of = dict(zip(lab._row, lab.problem))
    originals = {o for c, o in pairs.items() if c in rows}
    untouched = rows - set(lab._row) - originals
    flagged = flags.groupby("_row").problem.agg(set).to_dict()
    per_type = {}
    for p in ROW_TYPES:
        inj = lab[lab.problem == p]._row.tolist()
        if not inj:
            continue
        hit = sum(1 for r in inj if p in flagged.get(r, set()) or (p in ("exact_duplicate", "near_duplicate") and p in flagged.get(pairs.get(r), set())))
        per_type[p] = {"injected": len(inj), "detected": hit, "rate": round(hit / len(inj), 3)}
    real = set()
    if df is not None:
        by_row = df.set_index("_row")
        real = {r for r in untouched if r in flagged and any(_verified_real(by_row.loc[r], p) for p in flagged[r])}
    fa = [r for r in untouched if r in flagged and r not in real]
    tp = flags[[label_of.get(r) == p or (p in ("exact_duplicate", "near_duplicate") and (label_of.get(r) == p or r in originals))
                for r, p in zip(flags._row, flags.problem)]]
    return {"per_type": per_type, "untouched_rows": len(untouched), "false_alarm_rows": len(fa),
            "real_source_defects_found": len(real),
            "false_alarm_rate": round(len(fa) / max(1, len(untouched)), 4),
            "false_alarms_by_problem": flags[flags._row.isin(fa)].problem.value_counts().to_dict(),
            "clarity_tp_mean": round(tp.explanation.map(clarity).mean(), 2) if len(tp) else None,
            "examples": tp.groupby("problem").explanation.first().to_dict()}


def _match(f, l):
    return f.get("problem") == l["problem"] and f.get("column") == l.get("column") and f.get("agency") == l.get("agency")


def score_batch(found: dict[str, list[dict]], truth: dict[str, list[dict]]) -> dict:
    """Batch-level problems. Row-level date-format flags are excluded from 'other alarms'."""
    res, other = {}, []
    for name, labs in truth.items():
        for l in labs:
            key = f"{name}:{l['problem']}:{l.get('column')}" + (f":{l['agency']}" if "agency" in l else "")
            res[key] = any(_match(f, l) for f in found.get(name, []))
        for f in found.get(name, []):
            if f["problem"] == "date_format_switch" and name == "rows":
                continue
            if not any(_match(f, l) for l in labs):
                other.append({"batch": name, **f})
    clean_alarms = [o for o in other if o["batch"] == "clean"]
    return {"detected": res, "rate": round(sum(res.values()) / len(res), 3),
            "false_batch_alarms_on_clean": len(clean_alarms), "other_batch_alarms": other}


def llm_subset(df: pd.DataFrame, labels: pd.DataFrame, pairs: dict, seed: int) -> pd.DataFrame:
    parts = []
    for p in LLM_TYPES:
        ids = labels[labels.problem == p]._row
        parts.append(df[df._row.isin(ids)].sample(n=min(PER_TYPE, len(ids)), random_state=seed))
    touched = set(labels._row) | set(pairs.values())
    parts.append(df[~df._row.isin(touched)].sample(n=N_CLEAN, random_state=seed))
    return pd.concat(parts).sample(frac=1, random_state=seed)


def run_family(fam, batches, labels, pairs, ref) -> dict:
    t0 = time.process_time()
    found = {name: fam.check_batch(b) for name, b in batches.items()}
    df = batches["rows"]
    flags = fam.check_rows(df)
    cpu = time.process_time() - t0
    clean_flags = fam.check_rows(batches["clean"])
    s = score_rows(flags, labels, pairs, df._row.tolist(), df)
    n_rows = sum(len(b) for b in batches.values())
    return {"family": fam.family, "rows": s, "batch": score_batch(found, inject_truth()),
            "clean_batch_flag_rate": round(clean_flags._row.nunique() / len(batches["clean"]), 4),
            "throughput_rows_per_s": round(n_rows / cpu), "cost_per_million_rows_usd": round(cpu / n_rows * 1e6 / 3600 * VCPU_HOUR_USD, 4),
            "batch_flags": {k: v for k, v in found.items()}}


def inject_truth():
    return json.loads((inject.OUT / "batch_labels.json").read_text())


def run_llm(batches, labels, pairs, ref, seed) -> dict:
    df = batches["rows"]
    sub = llm_subset(df, labels, pairs, seed)
    try:
        flags, calls = detect_llm.review_rows(sub)
        found = {}
        for name in ("clean", "schema_rename", "schema_type"):
            probs, res = detect_llm.review_schema(batches[name], [c for c in ref.columns if c != "_row"])
            found[name] = probs; calls.append(res)
        for name in ("rows", "clean"):
            probs, res = detect_llm.review_null_rates(batches[name], ref)
            found[name] = found.get(name, []) + probs; calls.append(res)
    except llm.LLMUnavailable as e:
        return {"family": "llm", "status": f"not run: {e}"}
    row_calls = calls[: -5]
    s = score_rows(flags, labels, pairs, sub._row.tolist(), sub)
    rows_cost = sum(c.cost_usd for c in row_calls)
    rows_lat = sum(c.latency_s for c in row_calls)
    return {"family": "llm", "model": llm.DEFAULT_MODEL, "rows_reviewed": len(sub), "calls": len(calls), "rows": s,
            "batch": score_batch(found, inject_truth()),
            "throughput_rows_per_s": round(len(sub) / rows_lat, 2) if rows_lat else None,
            "cost_per_million_rows_usd": round(rows_cost / len(sub) * 1e6, 2),
            "tokens_per_row": round(sum(c.input_tokens + c.output_tokens for c in row_calls) / len(sub), 1),
            "batch_flags": found, "note": "null spike row credit only via the batch-level null-rate review; duplicates are cross-row and not attempted"}


def main():
    from project_b.hybrid import Hybrid
    out = {}
    for tag, seed in (("dev", inject.SEED), ("heldout", 2024)):
        batches, labels, _, ref = inject.build(seed, tag)
        pairs = json.loads((inject.OUT / "dup_pairs.json").read_text())
        rules, stats = Rules().fit(ref), Stats().fit(ref)
        res = {"seed": seed, "families": [run_family(rules, batches, labels, pairs, ref), run_family(stats, batches, labels, pairs, ref)]}
        if tag == "dev":
            res["families"].append(run_llm(batches, labels, pairs, ref, seed))
        res["families"].append(Hybrid(rules, stats, use_llm=False).measure(batches, labels, pairs, ref))
        hy = Hybrid(rules, stats, use_llm=True)
        m = hy.measure(batches, labels, pairs, ref)
        if hy.use_llm:
            res["families"].append(m)
        else:
            res["families"].append({"family": "hybrid", "status": "LLM stage not run: no Gemini key or cache"})
        out[tag] = res
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "metrics.json").write_text(json.dumps(out, indent=1, default=str))
    md = to_md(out)
    (REPORTS / "metrics.md").write_text(md)
    print(md)


def to_md(out) -> str:
    L = ["# Project B metrics", "", "Generated by `python -m project_b.measure`.", ""]
    for tag, res in out.items():
        fams = [f for f in res["families"] if "rows" in f]
        L += [f"## {tag} batch (seed {res['seed']})", "", "Detection rate by problem type:", "",
              "| Problem | " + " | ".join(f["family"] for f in fams) + " |", "|---" * (len(fams) + 1) + "|"]
        for p in PROBLEMS:
            cells = []
            for f in fams:
                if p in f["rows"]["per_type"]:
                    t = f["rows"]["per_type"][p]; cells.append(f"{t['detected']}/{t['injected']} ({t['rate']:.0%})")
                else:
                    keys = [k for k, v in f["batch"]["detected"].items() if f":{p}:" in k]
                    cells.append(f"{sum(f['batch']['detected'][k] for k in keys)}/{len(keys)} batch" if keys else "n/a")
            L.append(f"| {p} | " + " | ".join(cells) + " |")
        L += ["", "| Family | False-alarm rate (untouched rows) | Real source defects found in untouched rows | Batch alarms on the clean batch (real 2023 shifts) | Throughput (rows/s) | Cost per million rows | Explanation clarity (0-3) |",
              "|---|---|---|---|---|---|---|"]
        for f in fams:
            L.append(f"| {f['family']} | {f['rows']['false_alarm_rate']:.2%} | {f['rows'].get('real_source_defects_found', 0)} | {f['batch']['false_batch_alarms_on_clean']} | "
                     f"{f.get('throughput_rows_per_s')} | ${f.get('cost_per_million_rows_usd')} | {f['rows']['clarity_tp_mean']} |")
        for f in res["families"]:
            if "status" in f and "rows" not in f:
                L.append(f"| {f['family']} | {f['status']} ||||||")
        L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    main()
    sys.exit(0)
