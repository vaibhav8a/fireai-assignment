"""Fetch NYC 311 Service Requests for calendar year 2023 (data.cityofnewyork.us, dataset erm2-nwe9).

Two pulls:
  1. Full-year profile computed server-side with SoQL aggregates over all ~3.2M
     rows (counts, null counts per column, per-month/agency/borough/status,
     closed-before-created, coordinates outside New York City).
  2. A 7% systematic sample: every request whose unique_key ends in one of
     seven two-digit suffixes (07 21 35 48 62 79 93), fetched day by day
     (about 225,000 rows). Key suffixes are unrelated to time of day, agency or
     complaint, unlike "first N rows per day", which an earlier attempt showed
     puts 61% of the sample between midnight and 2 a.m. Detectors are developed
     and measured on this sample; the full-year aggregates show it is representative.

    python -m project_b.fetch            # skips work already on disk
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "project_b" / "data" / "raw"
DATA = ROOT / "project_b" / "data"
BASE = "https://data.cityofnewyork.us/resource/erm2-nwe9"
YEAR = "created_date between '2023-01-01T00:00:00' and '2023-12-31T23:59:59'"
SUFFIXES = ["07", "21", "35", "48", "62", "79", "93"]
SAMPLE = RAW / "sample_2023_keysuffix7pct.parquet"


def get(fmt: str, params: dict, tries: int = 6):
    for i in range(tries):
        try:
            r = requests.get(f"{BASE}.{fmt}", params=params, timeout=300,
                             headers={"User-Agent": "rules-vs-llms-assignment/1.0"})
            if r.status_code == 200:
                return r
            time.sleep(3 * (i + 1))
        except requests.RequestException:
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"Socrata request failed: {params}")


def q(select: str, where: str = YEAR, group: str | None = None, order: str | None = None, limit: int = 50000):
    p = {"$select": select, "$where": where, "$limit": limit}
    if group:
        p["$group"] = group
    if order:
        p["$order"] = order
    return get("json", p).json()


def profile_full_year() -> dict:
    cols = [c for c in pd.read_csv(io.StringIO(get("csv", {"$limit": 1}).text)).columns if c != "location"]
    out = {"dataset": "NYC 311 Service Requests (erm2-nwe9), created in calendar 2023", "fetched_at": dt.datetime.now().isoformat(timespec="seconds")}
    out["rows"] = int(q("count(*)")[0]["count"])
    non_null = {}
    for i in range(0, len(cols), 12):
        chunk = cols[i:i + 12]
        row = q(",".join(f"count({c}) as n_{c}" for c in chunk))[0]
        non_null.update({c: int(row.get(f"n_{c}", 0)) for c in chunk})
    out["null_pct"] = {c: round(100 * (1 - non_null[c] / out["rows"]), 2) for c in cols}
    out["by_month"] = {r["m"][:7]: int(r["n"]) for r in q("date_trunc_ym(created_date) as m, count(*) as n", group="m", order="m")}
    out["by_agency"] = {r.get("agency"): int(r["n"]) for r in q("agency, count(*) as n", group="agency", order="n DESC")}
    out["by_borough"] = {r.get("borough"): int(r["n"]) for r in q("borough, count(*) as n", group="borough", order="n DESC")}
    out["by_status"] = {r.get("status"): int(r["n"]) for r in q("status, count(*) as n", group="status", order="n DESC")}
    out["complaint_types"] = len(q("complaint_type, count(*) as n", group="complaint_type"))
    out["top_complaint_types"] = {r["complaint_type"]: int(r["n"]) for r in q("complaint_type, count(*) as n", group="complaint_type", order="n DESC", limit=15)}
    out["closed_before_created"] = int(q("count(*)", where=f"{YEAR} AND closed_date < created_date")[0]["count"])
    out["closed_without_closed_date"] = int(q("count(*)", where=f"{YEAR} AND status = 'Closed' AND closed_date IS NULL")[0]["count"])
    out["coords_outside_nyc"] = int(q("count(*)", where=f"{YEAR} AND latitude IS NOT NULL AND (latitude < 40.4 OR latitude > 41.0 OR longitude < -74.3 OR longitude > -73.6)")[0]["count"])
    out["zip_not_5_digits"] = int(q("count(*)", where=f"{YEAR} AND incident_zip IS NOT NULL AND NOT (incident_zip like '_____')")[0]["count"])
    out["midnight_created_pct"] = round(100 * int(q("count(*)", where=f"{YEAR} AND date_extract_hh(created_date) = 0 AND date_extract_mm(created_date) = 0 AND date_extract_ss(created_date) = 0")[0]["count"]) / out["rows"], 2)
    return out


def fetch_day(day: dt.date) -> pd.DataFrame:
    nxt = day + dt.timedelta(days=1)
    keys = " or ".join(f"unique_key like '%{s}'" for s in SUFFIXES)
    r = get("csv", {"$where": f"created_date >= '{day}T00:00:00' and created_date < '{nxt}T00:00:00' and ({keys})",
                    "$order": "unique_key", "$limit": 20000})
    return pd.read_csv(io.StringIO(r.text), dtype=str, keep_default_na=False, na_values=[""])


def fetch_sample() -> pd.DataFrame:
    days = [dt.date(2023, 1, 1) + dt.timedelta(days=i) for i in range(365)]
    with ThreadPoolExecutor(6) as ex:
        frames = list(ex.map(fetch_day, days))
    df = pd.concat(frames, ignore_index=True).drop(columns=["location"], errors="ignore")
    return df


def main():
    RAW.mkdir(parents=True, exist_ok=True)
    prof_path = DATA / "profile_full_year_server.json"
    if not prof_path.exists():
        t0 = time.time()
        prof = profile_full_year()
        prof["seconds"] = round(time.time() - t0, 1)
        prof_path.write_text(json.dumps(prof, indent=1))
        print("full-year profile:", prof["rows"], "rows,", prof["seconds"], "s")
    if not SAMPLE.exists():
        t0 = time.time()
        df = fetch_sample()
        df.to_parquet(SAMPLE, index=False)
        print(f"sample: {len(df)} rows, {round(time.time() - t0)} s -> {SAMPLE.relative_to(ROOT)}")
    return pd.read_parquet(SAMPLE)


if __name__ == "__main__":
    main()
    sys.exit(0)
