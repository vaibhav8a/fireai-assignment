"""Family 3: LLM review.

  * review_rows: records go to the model in chunks of 25 (compact JSON); the
    model returns only the records with a clear problem, each with an
    explanation. Cross-row problems (duplicates) are out of reach here.
  * review_schema: one call per batch with the column list, five sample values
    per column, and the contract columns; the model names renamed/dropped
    columns and type or date-format changes.
  * review_null_rates: one call with per-agency null rates now vs history; the
    model names any agency/column whose nulls jumped.
"""
from __future__ import annotations

import json

import pandas as pd

from common import llm

ROW_FIELDS = ["created_date", "closed_date", "agency", "complaint_type", "descriptor", "incident_zip", "borough",
              "status", "resolution_description", "latitude", "longitude", "incident_address"]
CHUNK = 25
SYSTEM = "You are a meticulous data-quality reviewer for New York City 311 service-request data. Output JSON only."
ROW_PROMPT = """Check each record for these problems (use exactly these names):
- date_format_switch: created_date is not ISO 8601 (YYYY-MM-DDThh:mm:ss.sss)
- latlon_swap: latitude and longitude are swapped (NYC latitude is about 40.5 to 40.9, longitude about -74.26 to -73.70)
- closed_before_created: closed_date is earlier than created_date
- zip_borough_mismatch: incident_zip is not a ZIP code of the stated borough
- complaint_descriptor_mismatch: the descriptor does not describe the complaint_type
- resolution_contradicts_status: resolution_description contradicts status (e.g. says closed/resolved while status is Open, or says still open while status is Closed)
- pii_in_text: a free-text field names a private person or contains a phone number, email or similar personal detail
Report only problems you are confident about; most records are fine. Explanations: one sentence naming the field and the offending value.
Return {{"flags": [{{"id": "record id", "problem": "one name above", "explanation": "..."}}]}} (empty list if none).

Records:
{records}"""


def review_rows(df: pd.DataFrame, *, model: str | None = None) -> tuple[pd.DataFrame, list[llm.LLMResult]]:
    flags, calls = [], []
    for start in range(0, len(df), CHUNK):
        part = df.iloc[start:start + CHUNK]
        ids = {f"r{k}": row for k, row in enumerate(part["_row"])}
        recs = [json.dumps({"id": k, **{f: (None if pd.isna(v) else v) for f, v in zip(ROW_FIELDS, part.loc[part._row == r, ROW_FIELDS].iloc[0])}},
                           ensure_ascii=False) for k, r in ids.items()]
        res = llm.call(ROW_PROMPT.format(records="\n".join(recs)), system=SYSTEM, namespace="b_rows", model=model)
        calls.append(res)
        try:
            for f in res.json().get("flags", []):
                if f.get("id") in ids:
                    flags.append((ids[f["id"]], f.get("problem", ""), f.get("explanation", "")))
        except Exception:  # noqa: BLE001 - unparseable output counts as no flags
            pass
    return pd.DataFrame(flags, columns=["_row", "problem", "explanation"]).assign(family="llm"), calls


SCHEMA_PROMPT = """A daily batch of NYC 311 data arrived. The contract says it must have these columns:
{contract}

The batch has these columns, with five sample values each:
{sample}

List problems of these kinds (use exactly these names): renamed_or_dropped_column (a contract column is missing or renamed),
type_change (values of a column no longer have the contract's type/shape), date_format_switch (a date column changed format).
Return {{"problems": [{{"problem": "...", "column": "contract column name", "explanation": "one sentence"}}]}} (empty list if none)."""


def review_schema(df: pd.DataFrame, contract_cols: list[str], *, model: str | None = None):
    sample = {c: [None if pd.isna(v) else str(v) for v in df[c].dropna().head(5)] for c in df.columns if c != "_row"}
    res = llm.call(SCHEMA_PROMPT.format(contract=json.dumps(contract_cols), sample=json.dumps(sample, ensure_ascii=False)),
                   system=SYSTEM, namespace="b_schema", model=model)
    try:
        return res.json().get("problems", []), res
    except Exception:  # noqa: BLE001
        return [], res


NULL_PROMPT = """Share of rows with a missing value, per agency, in today's batch and in the January-September 2023 history
(columns: agency, column, rows_today, null_rate_today, null_rate_history):
{table}

Name any agency/column whose missing-value rate jumped enough to indicate an upstream problem.
Return {{"problems": [{{"problem": "null_spike_agency", "agency": "...", "column": "...", "explanation": "one sentence"}}]}}."""


def review_null_rates(df: pd.DataFrame, ref: pd.DataFrame, *, model: str | None = None):
    cols = [c for c in ("descriptor", "incident_zip", "resolution_description", "closed_date", "latitude") if c in df.columns]
    now = df[cols].isna().groupby(df.agency).mean()
    size = df.groupby("agency").size()
    hist = ref[cols].isna().groupby(ref.agency).mean()
    rows = []
    for ag in now.index:
        if size[ag] < 50:
            continue
        for c in cols:
            rows.append(f"{ag},{c},{size[ag]},{now.loc[ag, c]:.3f},{hist.loc[ag, c] if ag in hist.index else float('nan'):.3f}")
    res = llm.call(NULL_PROMPT.format(table="\n".join(rows)), system=SYSTEM, namespace="b_nulls", model=model)
    try:
        return res.json().get("problems", []), res
    except Exception:  # noqa: BLE001
        return [], res


TEXT_PROMPT = """Each item is a NYC 311 service request: its status and its resolution text. For each item decide:
- contradicts: the text clearly says the request was resolved/closed/finished while status is not Closed, or clearly
  says it is still open / not yet acted on / still being worked while status is Closed. Agency templates that close a
  request while noting that violations or conditions remain are NOT contradictions.
- pii: the text contains personal information about a private individual: a person's name, phone number, email
  address (even written out, like "name at yahoo dot com"), apartment, birth year or similar. Public agency phone
  numbers, websites and agency names are not PII.
Return {{"items": [{{"id": "...", "contradicts": true|false, "pii": true|false, "explanation": "one sentence quoting the decisive words"}}]}} with one entry per id.

Items:
{items}"""
TEXT_CHUNK = 20


def review_texts(pairs: list[tuple[str, str]], *, model: str | None = None):
    """Judge distinct (status, resolution text) pairs once each. Returns {pair: verdict}, calls."""
    verdicts, calls = {}, []
    for start in range(0, len(pairs), TEXT_CHUNK):
        part = pairs[start:start + TEXT_CHUNK]
        items = "\n".join(json.dumps({"id": f"t{k}", "status": st, "resolution_description": tx}, ensure_ascii=False)
                          for k, (st, tx) in enumerate(part))
        res = llm.call(TEXT_PROMPT.format(items=items), system=SYSTEM, namespace="b_texts", model=model)
        calls.append(res)
        try:
            got = {d.get("id"): d for d in res.json().get("items", [])}
        except Exception:  # noqa: BLE001
            got = {}
        for k, pr in enumerate(part):
            verdicts[pr] = got.get(f"t{k}", {"contradicts": False, "pii": False, "explanation": "no verdict returned"})
    return verdicts, calls
