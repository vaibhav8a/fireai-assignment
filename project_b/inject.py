"""Inject the 12 problem types into a real 2023 batch, with labels.

Batches (all built from the same 20,000 real rows of Oct-Dec 2023):
  clean        untouched: any flag here is a false alarm (or a real pre-existing defect)
  rows         all row-level problems at once, on disjoint rows, plus a null spike
               in one agency and a 2% date-format switch
  schema_rename  complaint_type renamed to "Complaint Type"; resolution_action_updated_date dropped
  schema_type    incident_zip arrives as floats ("11372.0") and latitude as text with a suffix ("40.75 N")

Every injected row gets a label (row id + problem); batch-level problems get a
batch label. Seeded, so the same command rebuilds the same batches.
"""
from __future__ import annotations

import json
import random

import numpy as np
import pandas as pd

from project_b.common import RAW, load_sample, split_reference_eval

SEED = 311
N_ROWS = 20000
PER_TYPE = 150
OUT = RAW / "batches"

ZIPS = {"MANHATTAN": ["10001", "10025", "10031", "10128"], "BROOKLYN": ["11201", "11215", "11226", "11233"],
        "QUEENS": ["11354", "11368", "11432", "11691"], "BRONX": ["10451", "10458", "10467", "10472"],
        "STATEN ISLAND": ["10301", "10306", "10310", "10314"]}
FIRST = ["Maria", "Robert", "Aisha", "Wei", "Daniel", "Priya", "Jose", "Fatima", "Kevin", "Olga"]
LAST = ["Gonzalez", "Chen", "Johnson", "Patel", "Smith", "Rahman", "Kowalski", "Okafor", "Nguyen", "Rossi"]
# Two variants. "dev" is what the detectors were built against; "heldout" uses
# phrasings, PII formats, date formats and address edits written separately
# afterwards, so a detector tuned to the dev templates gets no free pass.
OPEN_TEXT = ["This complaint is still open and an inspector has not yet been assigned.",
             "The request has been received and is waiting for a crew; no action has been taken yet.",
             "Your complaint is under investigation and remains open."]
CLOSED_TEXT = ["The Department responded to the complaint, fixed the condition and closed the service request.",
               "The issue was resolved and this request is now closed.",
               "Inspectors visited, corrected the violation and closed the complaint."]


OPEN_TEXT_HO = ["Inspection scheduled for next week; the issue persists and the ticket stays active.",
                "A technician will visit soon. Nothing has been done about this problem so far.",
                "We are still looking into this report and have not closed it."]
CLOSED_TEXT_HO = ["Crew finished the job on site. This ticket is complete and needs no further work.",
                  "The problem you reported is gone after our visit, so we have wrapped up this case.",
                  "Work order done: the broken light was replaced and the case is finished."]
FIRST_HO = ["Tanisha", "Hector", "Svetlana", "Kwame", "Mei", "Giovanni", "Ayesha", "Brendan", "Lucia", "Dmitri"]
LAST_HO = ["Washington", "Ramirez", "Ivanova", "Mensah", "Takahashi", "Esposito", "Siddiqui", "O'Brien", "Herrera", "Volkov"]


def _pii_text(rng: random.Random, base: str, variant: str = "dev") -> tuple[str, str]:
    first, last = (FIRST, LAST) if variant == "dev" else (FIRST_HO, LAST_HO)
    name = f"{rng.choice(first)} {rng.choice(last)}"
    kind = rng.choice(["phone", "email", "name_address"])
    if variant == "dev":
        if kind == "phone":
            extra = f"Caller {name} can be reached at {rng.randint(200, 989)}-{rng.randint(200, 999)}-{rng.randint(1000, 9999)}."
        elif kind == "email":
            extra = f"Follow up with {name} at {name.split()[0].lower()}.{name.split()[1].lower()}{rng.randint(10, 99)}@gmail.com."
        else:
            extra = f"Complainant {name}, who lives in apartment {rng.randint(1, 20)}{rng.choice('ABCDEF')} next door, asked to be called back."
    else:
        if kind == "phone":
            extra = f"Per tenant {name.split()[0]} (cell +1 {rng.randint(200, 989)} {rng.randint(200, 999)} {rng.randint(1000, 9999)}) the noise starts after 11pm."
        elif kind == "email":
            extra = f"Reporter asked for updates by mail to {name.split()[1].lower()}_{name.split()[0][0].lower()} at yahoo dot com."
        else:
            extra = f"Mr./Ms. {name.split()[1]} from the 3rd floor, born {rng.randint(1950, 1999)}, says the landlord {rng.choice(LAST_HO)} ignores calls."
    return (base + " " if isinstance(base, str) and base else "") + extra, kind


def build(seed: int = SEED, variant: str = "dev"):
    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)
    ref, ev = split_reference_eval(load_sample())
    base = ev.sample(n=min(N_ROWS, len(ev)), random_state=seed).reset_index(drop=True)
    base.insert(0, "_row", [f"r{i}" for i in range(len(base))])
    batches, labels, batch_labels = {}, [], {}

    batches["clean"] = base.copy()
    batch_labels["clean"] = []

    df = base.copy()
    used: set[int] = set()

    def pick(mask, n=PER_TYPE):
        idx = [i for i in np.flatnonzero(mask.to_numpy()) if i not in used]
        chosen = rng.sample(idx, min(n, len(idx)))
        used.update(chosen)
        return chosen

    # 4 lat/lon swap
    for i in pick(df.latitude.notna() & df.longitude.notna()):
        df.loc[i, ["latitude", "longitude"]] = [df.loc[i, "longitude"], df.loc[i, "latitude"]]
        labels.append((df.loc[i, "_row"], "latlon_swap"))
    # 8 closed before created
    for i in pick(df.closed_date.notna()):
        created = pd.Timestamp(df.loc[i, "created_date"])
        df.loc[i, "closed_date"] = (created - pd.Timedelta(minutes=rng.randint(60, 14400))).strftime("%Y-%m-%dT%H:%M:%S.000")
        labels.append((df.loc[i, "_row"], "closed_before_created"))
    # 9 ZIP inconsistent with borough
    for i in pick(df.incident_zip.notna() & df.borough.isin(list(ZIPS))):
        other = rng.choice([b for b in ZIPS if b != df.loc[i, "borough"]])
        df.loc[i, "incident_zip"] = rng.choice(ZIPS[other])
        labels.append((df.loc[i, "_row"], "zip_borough_mismatch"))
    # 10 complaint type vs descriptor mismatch (descriptor taken from a different complaint type, pair never seen in history)
    seen_pairs = set(zip(ref.complaint_type, ref.descriptor))
    by_type = ref.dropna(subset=["descriptor"]).groupby("complaint_type")["descriptor"].agg(lambda s: list(s.value_counts().index[:5]))
    types = list(by_type.index)
    for i in pick(df.descriptor.notna()):
        ct = df.loc[i, "complaint_type"]
        for _ in range(50):
            d = rng.choice(by_type[rng.choice(types)])
            if (ct, d) not in seen_pairs:
                break
        df.loc[i, "descriptor"] = d
        labels.append((df.loc[i, "_row"], "complaint_descriptor_mismatch"))
    # 11 resolution description contradicts status. Half: new free text that contradicts the status.
    # Half: a real 2023 template that in history only ever appears on closed requests, put on a
    # request whose status says it is not closed (a status field that was never updated).
    open_text, closed_text = (OPEN_TEXT, CLOSED_TEXT) if variant == "dev" else (OPEN_TEXT_HO, CLOSED_TEXT_HO)
    tmpl = ref.dropna(subset=["resolution_description"]).groupby("resolution_description").status.agg(["size", lambda s: (s == "Closed").mean()])
    tmpl.columns = ["n", "closed_share"]
    closed_only = tmpl[(tmpl.n >= 200) & (tmpl.closed_share == 1.0)].index.tolist()
    rows11 = pick(df.status.isin(["Closed", "Open", "In Progress", "Assigned"]))
    for k, i in enumerate(rows11):
        if k % 2 == 0:
            if df.loc[i, "status"] == "Closed":
                df.loc[i, "resolution_description"] = rng.choice(open_text)
            else:
                df.loc[i, "resolution_description"] = rng.choice(closed_text)
        else:
            df.loc[i, "status"] = rng.choice(["Open", "In Progress", "Assigned"])
            df.loc[i, "resolution_description"] = rng.choice(closed_only)
        labels.append((df.loc[i, "_row"], "resolution_contradicts_status"))
    # 12 PII in free text
    for i in pick(df.resolution_description.notna()):
        df.loc[i, "resolution_description"], _ = _pii_text(rng, df.loc[i, "resolution_description"], variant)
        labels.append((df.loc[i, "_row"], "pii_in_text"))
    # 3 date-format switch on 2% of rows (a second upstream system writing US-style dates)
    for i in pick(df.created_date.notna(), n=int(0.02 * len(df))):
        fmt = "%m/%d/%Y %I:%M:%S %p" if variant == "dev" else "%d-%b-%Y %H:%M"
        df.loc[i, "created_date"] = pd.Timestamp(df.loc[i, "created_date"]).strftime(fmt)
        labels.append((df.loc[i, "_row"], "date_format_switch"))
    # 7 null spike in one agency: descriptor goes missing for 70% of that agency's rows
    counts = df.agency.value_counts()
    agency = next(a for a in counts.index[2:] if counts[a] >= 400)  # a mid-sized agency, not the biggest
    cand = df.index[(df.agency == agency) & df.descriptor.notna()]
    cand = [i for i in cand if i not in used]
    spike = rng.sample(cand, int(0.7 * len(cand)))
    used.update(spike)
    df.loc[spike, "descriptor"] = None
    labels += [(df.loc[i, "_row"], "null_spike_agency") for i in spike]
    # 5 exact duplicates and 6 near-duplicates (appended rows)
    src = rng.sample([i for i in range(len(df)) if i not in used], 2 * PER_TYPE)
    dups = df.loc[src[:PER_TYPE]].copy()
    pairs = {f"dup{k}": o for k, o in enumerate(dups["_row"])}
    dups["_row"] = [f"dup{k}" for k in range(len(dups))]
    labels += [(r, "exact_duplicate") for r in dups["_row"]]
    near = df.loc[src[PER_TYPE:]].copy()
    max_key = pd.to_numeric(df.unique_key, errors="coerce").max()
    near["unique_key"] = [str(int(max_key) + 1000 + k) for k in range(len(near))]
    near["created_date"] = [(pd.Timestamp(c) + pd.Timedelta(minutes=rng.randint(1, 25))).strftime("%Y-%m-%dT%H:%M:%S.000")
                            for c in near.created_date]
    def perturb(a):
        if not isinstance(a, str):
            return a
        if variant == "dev":
            return a.title() if rng.random() < 0.5 else "  ".join(a.split())
        for full, short in ((" STREET", " ST"), (" AVENUE", " AVE"), (" ROAD", " RD"), (" PLACE", " PL"), (" BOULEVARD", " BLVD")):
            if full in a:
                return a.replace(full, short)
        return a + " APT " + str(rng.randint(1, 9))  # caller adds a unit number
    near["incident_address"] = [perturb(a) for a in near.incident_address]
    pairs.update({f"near{k}": o for k, o in enumerate(near["_row"])})
    near["_row"] = [f"near{k}" for k in range(len(near))]
    labels += [(r, "near_duplicate") for r in near["_row"]]
    df = pd.concat([df, dups, near], ignore_index=True)
    df = df.sample(frac=1, random_state=seed).reset_index(drop=True)  # duplicates not adjacent
    batches["rows"] = df
    batch_labels["rows"] = [{"problem": "null_spike_agency", "agency": agency, "column": "descriptor"}]

    s1 = base.rename(columns={"complaint_type": "Complaint Type"}).drop(columns=["resolution_action_updated_date"])
    batches["schema_rename"] = s1
    batch_labels["schema_rename"] = [{"problem": "renamed_or_dropped_column", "column": "complaint_type", "change": "renamed to 'Complaint Type'"},
                                     {"problem": "renamed_or_dropped_column", "column": "resolution_action_updated_date", "change": "dropped"}]
    s2 = base.copy()
    s2["incident_zip"] = [f"{float(z):.1f}" if isinstance(z, str) and z.isdigit() else z for z in s2.incident_zip]
    s2["latitude"] = [f"{float(v):.4f} N" if isinstance(v, str) else v for v in s2.latitude]
    batches["schema_type"] = s2
    batch_labels["schema_type"] = [{"problem": "type_change", "column": "incident_zip", "change": "integer text -> float text"},
                                   {"problem": "type_change", "column": "latitude", "change": "number -> text with suffix"}]

    OUT.mkdir(parents=True, exist_ok=True)
    for name, b in batches.items():
        b.to_parquet(OUT / f"{name}.parquet", index=False)
    lab = pd.DataFrame(labels, columns=["_row", "problem"])
    lab.to_csv(OUT / "row_labels.csv", index=False)
    (OUT / "batch_labels.json").write_text(json.dumps(batch_labels, indent=1))
    (OUT / "dup_pairs.json").write_text(json.dumps(pairs, indent=1))
    summary = {"rows_in_base": len(base), "rows_in_rows_batch": len(df), "row_labels": lab.problem.value_counts().to_dict(),
               "null_spike_agency": agency, "reference_rows": len(ref)}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1))
    return batches, lab, batch_labels, ref


def load():
    batches = {p.stem: pd.read_parquet(p) for p in OUT.glob("*.parquet")}
    lab = pd.read_csv(OUT / "row_labels.csv")
    bl = json.loads((OUT / "batch_labels.json").read_text())
    ref, _ = split_reference_eval(load_sample())
    return batches, lab, bl, ref


if __name__ == "__main__":
    _, lab, bl, _ = build(SEED, "dev")
    print(json.loads((OUT / "summary.json").read_text()))
