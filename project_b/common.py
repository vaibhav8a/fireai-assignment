"""Shared contract and helpers for the NYC 311 data-quality layer."""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "project_b" / "data"
RAW = DATA / "raw"
REPORTS = ROOT / "project_b" / "reports"

PROBLEMS = [
    "renamed_or_dropped_column", "type_change", "date_format_switch", "latlon_swap", "exact_duplicate",
    "near_duplicate", "null_spike_agency", "closed_before_created", "zip_borough_mismatch",
    "complaint_descriptor_mismatch", "resolution_contradicts_status", "pii_in_text",
]
BATCH_LEVEL = {"renamed_or_dropped_column", "type_change", "null_spike_agency"}

# The contract a downstream consumer relies on (columns the feed must carry, and their shape).
CONTRACT = {
    "unique_key": r"^\d{6,10}$",
    "created_date": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{3})?$",
    "closed_date": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{3})?$",
    "agency": r"^[A-Z&/ -]{2,12}$",
    "complaint_type": r".+",
    "descriptor": r".+",
    "incident_zip": r"^\d{5}$",
    "borough": r"^(MANHATTAN|BROOKLYN|QUEENS|BRONX|STATEN ISLAND|Unspecified)$",
    "status": r"^(Open|Closed|In Progress|Pending|Assigned|Started|Unspecified)$",
    "resolution_description": r".*",
    "latitude": r"^-?\d{1,3}\.\d+$",
    "longitude": r"^-?\d{1,3}\.\d+$",
}
NULLABLE = {"closed_date", "descriptor", "incident_zip", "resolution_description", "latitude", "longitude", "borough"}

NYC_LAT = (40.49, 40.92)
NYC_LON = (-74.27, -73.68)


def zip_borough_rule(z: str) -> set[str]:
    """USPS ZIP ranges for the five boroughs (static reference, no data needed)."""
    try:
        n = int(str(z)[:5])
    except ValueError:
        return set()
    if 10001 <= n <= 10299:
        return {"MANHATTAN"}
    if 10301 <= n <= 10314:
        return {"STATEN ISLAND"}
    if 10451 <= n <= 10475:
        return {"BRONX"}
    if 11201 <= n <= 11256:
        return {"BROOKLYN"}
    if 11001 <= n <= 11109 or 11351 <= n <= 11697 or n in (11004, 11005):
        return {"QUEENS"}
    return set()  # not an NYC ZIP: unknown, not a mismatch


PII_PATTERNS = {
    "phone": re.compile(r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]\d{4}(?!\d)"),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "ssn": re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
}
TEXT_COLUMNS = ["resolution_description", "descriptor", "incident_address"]


def load_sample() -> pd.DataFrame:
    files = sorted(RAW.glob("sample_2023_*.parquet"))
    if not files:
        raise FileNotFoundError("run `python -m project_b.fetch` first")
    return pd.read_parquet(files[-1])


def split_reference_eval(df: pd.DataFrame):
    """History (Jan-Sep) to learn from; a later batch (Oct-Dec) to check."""
    month = df["created_date"].str[5:7].astype(int)
    return df[month <= 9].reset_index(drop=True), df[month >= 10].reset_index(drop=True)
