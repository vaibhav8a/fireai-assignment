"""Family 1: rules and schema contracts.

Fixed, reviewable checks. The only things learned from history are two
lookup tables a data engineer would maintain as part of the contract: the set
of columns the feed carries, and the allowed (complaint_type, descriptor) pairs.
"""
from __future__ import annotations

import re
from collections import Counter

import pandas as pd

from project_b.common import CONTRACT, NULLABLE, NYC_LAT, NYC_LON, PII_PATTERNS, TEXT_COLUMNS, zip_borough_rule

ISO = re.compile(CONTRACT["created_date"])
# Candidate phrases, written from how 311 resolutions read. Each is back-tested on
# Jan-Sep history in fit(): a phrase that appears with the "wrong" status in more
# than BACKTEST_MAX of its history rows is dropped (e.g. HPD's closed template
# "The following complaint conditions are still open" kills "still open").
OPEN_PHRASES = ["still open", "remains open", "not yet", "has not been", "have not been", "waiting for", "awaiting",
                "under investigation", "no action has been taken", "will be assigned", "will be inspected",
                "will be scheduled", "pending", "in progress", "has been assigned to"]
CLOSED_PHRASES = ["closed the service request", "closed the request", "request is now closed", "closed the complaint",
                  "was resolved", "has been resolved", "fixed the condition", "corrected the violation", "repaired",
                  "completed the work", "has been completed", "issued a summons", "took action to fix"]
BACKTEST_MAX = 0.05
NOT_CLOSED = {"Open", "In Progress", "Assigned", "Pending", "Started"}


def _phrase_re(phrases):
    return re.compile(r"\b(?:" + "|".join(re.escape(p) for p in phrases) + r")\b", re.I) if phrases else re.compile(r"(?!x)x")


def _norm(c: str) -> str:
    return re.sub(r"[^a-z0-9]", "", c.lower())


class Rules:
    family = "rules"

    def fit(self, ref: pd.DataFrame):
        self.columns = [c for c in ref.columns if c != "_row"]
        self.pairs = set(zip(ref.complaint_type, ref.descriptor.fillna("")))
        text, closed = ref.resolution_description.fillna(""), ref.status == "Closed"
        self.backtest = {}
        keep_open, keep_closed = [], []
        for ph in OPEN_PHRASES + CLOSED_PHRASES:
            m = text.str.contains(_phrase_re([ph]))
            wrong = (closed[m] if ph in OPEN_PHRASES else ~closed[m]).mean() if m.any() else 0.0
            self.backtest[ph] = {"history_rows": int(m.sum()), "wrong_status_share": round(float(wrong), 3)}
            if wrong <= BACKTEST_MAX:
                (keep_open if ph in OPEN_PHRASES else keep_closed).append(ph)
        self.open_re, self.closed_re = _phrase_re(keep_open), _phrase_re(keep_closed)
        # Public agency contacts repeat in templates: allow-list any phone/email seen 3+ times in history.
        allowed = Counter()
        for t in ref.resolution_description.dropna().unique():
            n = int((ref.resolution_description == t).sum())
            for pat in PII_PATTERNS.values():
                for hit in pat.findall(t):
                    allowed[hit if isinstance(hit, str) else hit[0]] += n
        self.pii_allow = {h for h, n in allowed.items() if n >= 3}
        # ZIP/borough pairs the static USPS map calls wrong but history shows 20+ times (e.g. Marble Hill,
        # ZIP 10463, is in Manhattan) become documented exceptions.
        zb = ref.dropna(subset=["incident_zip"]).groupby(["incident_zip", "borough"]).size()
        self.zip_exceptions = {k for k, n in zb.items() if n >= 20 and zip_borough_rule(k[0]) and k[1] not in zip_borough_rule(k[0])}
        return self

    # ---------------------------------------------------------------- batch level
    def check_batch(self, df: pd.DataFrame) -> list[dict]:
        out = []
        cols = [c for c in df.columns if c != "_row"]
        missing = [c for c in self.columns if c not in cols]
        extra = [c for c in cols if c not in self.columns]
        for m in missing:
            twin = next((e for e in extra if _norm(e) == _norm(m)), None)
            if twin:
                out.append({"problem": "renamed_or_dropped_column", "column": m,
                            "explanation": f"Contract column '{m}' is missing and a new column '{twin}' appeared with the same normalised name: looks renamed."})
            else:
                out.append({"problem": "renamed_or_dropped_column", "column": m,
                            "explanation": f"Contract column '{m}' is missing from the batch (dropped)."})
        for c, pat in CONTRACT.items():
            if c not in df.columns or c in ("created_date", "closed_date"):
                continue
            s = df[c].dropna().astype(str)
            if len(s) == 0:
                continue
            bad = ~s.str.match(pat)
            if bad.mean() > 0.01:
                out.append({"problem": "type_change", "column": c,
                            "explanation": f"{bad.mean():.0%} of '{c}' values break the contract pattern {pat}; e.g. {s[bad].iloc[0]!r}."})
        for c in ("created_date", "closed_date"):
            if c in df.columns:
                s = df[c].dropna().astype(str)
                bad = ~s.str.match(ISO.pattern)
                if bad.any():
                    out.append({"problem": "date_format_switch", "column": c,
                                "explanation": f"{bad.sum()} '{c}' values ({bad.mean():.1%}) are not ISO-8601, e.g. {s[bad].iloc[0]!r}."})
        if "agency" in df.columns:
            for col in ("descriptor", "incident_zip", "resolution_description"):
                if col in df.columns:
                    rate = df[col].isna().groupby(df.agency).agg(["mean", "size"])
                    for ag, r in rate[(rate["size"] >= 100) & (rate["mean"] > 0.20)].iterrows():
                        out.append({"problem": "null_spike_agency", "agency": ag, "column": col,
                                    "explanation": f"{r['mean']:.0%} of {ag} rows have no '{col}' (contract limit 20%)."})
        return out

    # ---------------------------------------------------------------- row level
    def check_rows(self, df: pd.DataFrame) -> pd.DataFrame:
        flags = []

        def add(mask, problem, why):
            for r, w in zip(df.loc[mask, "_row"], why[mask] if isinstance(why, pd.Series) else [why] * int(mask.sum())):
                flags.append((r, problem, w))

        cols = set(df.columns)
        if {"created_date"} <= cols:
            created_s = df.created_date.astype(str)
            bad_fmt = df.created_date.notna() & ~created_s.str.match(ISO.pattern)
            add(bad_fmt, "date_format_switch", "created_date " + created_s + " is not ISO-8601 (YYYY-MM-DDThh:mm:ss)")
        if {"created_date", "closed_date"} <= cols:
            c = pd.to_datetime(df.created_date, format="ISO8601", errors="coerce")
            d = pd.to_datetime(df.closed_date, format="ISO8601", errors="coerce")
            m = d.notna() & c.notna() & (d < c)
            add(m, "closed_before_created", "closed_date " + df.closed_date.astype(str) + " is before created_date " + df.created_date.astype(str))
        if {"latitude", "longitude"} <= cols:
            lat = pd.to_numeric(df.latitude, errors="coerce")
            lon = pd.to_numeric(df.longitude, errors="coerce")
            inside = lat.between(*NYC_LAT) & lon.between(*NYC_LON)
            swapped = lon.between(*NYC_LAT) & lat.between(*NYC_LON)
            add(swapped, "latlon_swap", "latitude " + df.latitude.astype(str) + " / longitude " + df.longitude.astype(str) + " are outside NYC but valid NYC coordinates when swapped")
            add(lat.notna() & ~inside & ~swapped, "coords_outside_nyc", "coordinates outside the NYC bounding box")
        if {"incident_zip", "borough"} <= cols:
            exp = df.incident_zip.map(lambda z: zip_borough_rule(z) if isinstance(z, str) else set())
            m = pd.Series([bool(e) and b not in e and b != "Unspecified" and (z, b) not in self.zip_exceptions
                           for e, b, z in zip(exp, df.borough, df.incident_zip)], index=df.index)
            add(m, "zip_borough_mismatch", "ZIP " + df.incident_zip.astype(str) + " belongs to " + exp.map(lambda e: "/".join(sorted(e))) + " but borough is " + df.borough.astype(str))
        if {"complaint_type", "descriptor"} <= cols:
            m = pd.Series([(ct, ds if isinstance(ds, str) else "") not in self.pairs for ct, ds in zip(df.complaint_type, df.descriptor)], index=df.index)
            m &= df.descriptor.notna()
            add(m, "complaint_descriptor_mismatch", "descriptor '" + df.descriptor.astype(str) + "' is not an allowed descriptor for complaint type '" + df.complaint_type.astype(str) + "'")
        if {"status", "resolution_description"} <= cols:
            t = df.resolution_description.fillna("")
            m1 = (df.status == "Closed") & t.str.contains(self.open_re)
            m2 = df.status.isin(NOT_CLOSED) & t.str.contains(self.closed_re)
            add(m1, "resolution_contradicts_status", "status is Closed but the resolution text says the request is still open: " + t.str[:80])
            add(m2, "resolution_contradicts_status", "status is " + df.status.astype(str) + " but the resolution text says it was resolved/closed: " + t.str[:80])
        for col in TEXT_COLUMNS:
            if col in cols:
                t = df[col].fillna("")
                for kind, pat in PII_PATTERNS.items():
                    hits = t.str.findall(pat).map(lambda xs: [x if isinstance(x, str) else x[0] for x in xs if (x if isinstance(x, str) else x[0]) not in self.pii_allow])
                    m = hits.str.len() > 0
                    if m.any():
                        found = hits[m].str[0].astype(str)
                        add(m, "pii_in_text", (f"{col} contains a {kind}: '" + found + "'").reindex(df.index, fill_value=""))
        key_cols = [c for c in df.columns if c != "_row"]
        dup = df.duplicated(subset=key_cols, keep="first")
        add(dup, "exact_duplicate", pd.Series("identical to an earlier row in the batch (all columns equal)", index=df.index))
        if {"complaint_type", "incident_address", "created_date"} <= cols:
            norm_addr = df.incident_address.fillna("").str.upper().str.split().str.join(" ")
            ts = pd.to_datetime(df.created_date, format="ISO8601", errors="coerce")
            key = df.complaint_type.astype(str) + "|" + df.descriptor.fillna("").astype(str) + "|" + norm_addr
            tmp = pd.DataFrame({"key": key, "ts": ts, "row": df._row, "dup": dup, "addr": norm_addr}).sort_values(["key", "ts"])
            gap = tmp.groupby("key").ts.diff()
            near = (gap <= pd.Timedelta(minutes=30)) & ~tmp.dup & (tmp.addr != "")
            for r in tmp.loc[near, "row"]:
                flags.append((r, "near_duplicate", "same complaint, descriptor and address as another request within 30 minutes"))
        return pd.DataFrame(flags, columns=["_row", "problem", "explanation"]).assign(family=self.family)
