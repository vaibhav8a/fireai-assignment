"""The hybrid pipeline: each problem goes to the family that measured best for it,
and the LLM only sees what history cannot explain.

  batch level   schema contract + format signatures (rules, stats as second opinion);
                null spikes by per-agency z-test against history (stats; a fixed
                contract threshold false-alarms on agencies that are always sparse)
  row level     invariants and lookups from rules: ISO dates, NYC box + swap test,
                closed >= created, ZIP->borough with history exceptions, allowed
                (complaint, descriptor) pairs, exact duplicates by hash
                near-duplicates: union of the rules blocking key and stats similarity
                resolution vs status: exact-template statistics (stats)
                structured PII: regex with an allow-list of agency contacts (rules)
  LLM stage     only resolution texts never seen in Jan-Sep history (0.04% of real
                Oct-Dec rows), judged once per distinct (status, text) pair, for
                contradiction and PII. Without a key the stage falls back to the
                stats classifier and rare-token check, and the report says so.
"""
from __future__ import annotations

import time

import pandas as pd

from common import llm
from project_b import detect_llm

RULES_ROW = {"date_format_switch", "latlon_swap", "closed_before_created", "zip_borough_mismatch",
             "complaint_descriptor_mismatch", "exact_duplicate", "pii_in_text"}


class Hybrid:
    family = "hybrid"

    def __init__(self, rules, stats, use_llm: bool = True):
        self.rules, self.stats, self.use_llm = rules, stats, use_llm
        self.known_text = set(stats.text_n)
        self.llm_calls: list = []
        self.llm_status = "not used"

    def check_batch(self, df: pd.DataFrame) -> list[dict]:
        out, seen = [], set()
        r = [f for f in self.rules.check_batch(df) if f["problem"] != "null_spike_agency"]
        s = self.stats.check_batch(df)
        for f in r + [f for f in s if f["problem"] != "null_spike_agency"] + [f for f in s if f["problem"] == "null_spike_agency"]:
            key = (f["problem"], f.get("column"), f.get("agency"))
            if key not in seen:
                seen.add(key)
                out.append(f)
        return out

    def check_rows(self, df: pd.DataFrame) -> pd.DataFrame:
        R = self.rules.check_rows(df)
        S = self.stats.check_rows(df)
        parts = [R[R.problem.isin(RULES_ROW)],
                 R[R.problem == "near_duplicate"], S[S.problem == "near_duplicate"],
                 S[(S.problem == "resolution_contradicts_status") & S.explanation.str.startswith("this resolution text appeared")]]
        novel = df[df.resolution_description.notna() & ~df.resolution_description.isin(self.known_text)]
        pairs = sorted(set(zip(novel.status, novel.resolution_description)))
        llm_flags = []
        if pairs and self.use_llm:
            try:
                verdicts, calls = detect_llm.review_texts(pairs)
                self.llm_calls += calls
                self.llm_status = f"{len(pairs)} distinct unseen texts, {len(calls)} calls"
                for r, st, tx in zip(novel._row, novel.status, novel.resolution_description):
                    v = verdicts.get((st, tx), {})
                    if v.get("contradicts"):
                        llm_flags.append((r, "resolution_contradicts_status", "LLM: " + str(v.get("explanation", ""))))
                    if v.get("pii"):
                        llm_flags.append((r, "pii_in_text", "LLM: " + str(v.get("explanation", ""))))
            except llm.LLMUnavailable as e:
                self.use_llm = False
                why = "no Gemini key or cache" if type(e) is llm.LLMUnavailable else str(e)
                self.llm_status = f"fallback ({why}): stats classifier and rare-token check on unseen texts"
        if not self.use_llm:
            ids = set(novel._row)
            parts.append(S[S._row.isin(ids) & S.problem.isin(["resolution_contradicts_status", "pii_in_text"])])
        if llm_flags:
            parts.append(pd.DataFrame(llm_flags, columns=["_row", "problem", "explanation"]))
        out = pd.concat(parts, ignore_index=True).drop_duplicates(subset=["_row", "problem"])
        return out.assign(family=self.family)

    def measure(self, batches, labels, pairs, ref) -> dict:
        from project_b.measure import score_batch, score_rows, inject_truth, VCPU_HOUR_USD
        t0 = time.process_time()
        found = {name: self.check_batch(b) for name, b in batches.items()}
        flags = self.check_rows(batches["rows"])
        cpu = time.process_time() - t0
        n_rows = sum(len(b) for b in batches.values())
        llm_cost = sum(c.cost_usd for c in self.llm_calls)
        return {"family": "hybrid" if self.use_llm else "hybrid (no LLM)", "llm_stage": self.llm_status,
                "rows": score_rows(flags, labels, pairs, batches["rows"]._row.tolist(), batches["rows"]),
                "batch": score_batch(found, inject_truth()),
                "throughput_rows_per_s": round(n_rows / cpu),
                "cost_per_million_rows_usd": round((cpu / n_rows * 1e6 / 3600 * VCPU_HOUR_USD) + llm_cost / len(batches["rows"]) * 1e6, 4),
                "llm_calls": len(self.llm_calls), "llm_cost_usd": round(llm_cost, 5),
                "batch_flags": found}
