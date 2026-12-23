"""Family 2: statistical and ML checks learned from history (Jan-Sep 2023).

Nothing here is hand-written about the meaning of a column; each check compares
the new batch with what the reference period looked like:
  * format signatures per column (digits->9, letters->A) and their frequency
  * per-agency null rates (binomial z-test)
  * a 0.01-degree density grid of 2023 coordinates; a point in an empty
    neighbourhood is an outlier, and a swap when swapping lands it in a busy one
    (an IsolationForest was tried first and caught 0 of 150 swaps: tree splits
    only cover the training range, so far-away points score like edge points)
  * P(borough | ZIP) and P(descriptor | complaint type) from history
  * P(status | resolution text) for texts seen in history (311 resolutions are
    templates: 548 distinct texts in Jan-Sep); for unseen text a TF-IDF +
    logistic-regression classifier with balanced classes
  * duration (closed - created) far below anything seen in history
  * rare-token novelty in free text (possible PII)
  * duplicates by row hash, near-duplicates by TF-IDF similarity in a time window
"""
from __future__ import annotations

import re
from collections import Counter

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.neighbors import NearestNeighbors

SIG_COLS = ["unique_key", "created_date", "closed_date", "incident_zip", "latitude", "longitude", "status", "borough"]
TOKEN = re.compile(r"[A-Za-z][a-z]+|\d+|\S+@\S+")


def signature(v) -> str:
    if not isinstance(v, str):
        return "<null>"
    s = re.sub(r"[0-9]", "9", v)
    s = re.sub(r"[A-Za-z]+", "A", s)
    return s[:30]


class Stats:
    family = "stats"

    def fit(self, ref: pd.DataFrame):
        self.columns = [c for c in ref.columns if c != "_row"]
        self.sig = {c: Counter(ref[c].map(signature)) for c in SIG_COLS if c in ref}
        self.sig_n = len(ref)
        self.top_values = {c: set(ref[c].dropna().astype(str).value_counts().index[:200]) for c in self.columns}
        self.null_rate = ref[self.columns].isna().groupby(ref.agency).mean()
        self.null_rate_all = ref[self.columns].isna().mean()
        lat = pd.to_numeric(ref.latitude, errors="coerce")
        lon = pd.to_numeric(ref.longitude, errors="coerce")
        ok = lat.notna() & lon.notna()
        cells = Counter(zip((lat[ok] * 100).round().astype(int), (lon[ok] * 100).round().astype(int)))
        self.grid = cells
        zb = ref.dropna(subset=["incident_zip"]).groupby(["incident_zip", "borough"]).size()
        self.p_borough = (zb / zb.groupby(level=0).transform("sum")).to_dict()
        self.zip_n = ref.incident_zip.value_counts().to_dict()
        cd = ref.groupby(["complaint_type", ref.descriptor.fillna("")]).size()
        self.p_desc = (cd / cd.groupby(level=0).transform("sum")).to_dict()
        self.ct_n = ref.complaint_type.value_counts().to_dict()
        txt = ref.dropna(subset=["resolution_description"])
        txt = txt.sample(min(len(txt), 60000), random_state=0)
        self.vec = TfidfVectorizer(ngram_range=(1, 2), min_df=3, max_features=50000)
        X = self.vec.fit_transform(txt.resolution_description)
        self.clf = LogisticRegression(max_iter=300, C=4.0, class_weight="balanced").fit(X, (txt.status == "Closed").astype(int))
        t = ref.dropna(subset=["resolution_description"])
        self.text_status = t.groupby(["resolution_description", "status"]).size().to_dict()
        self.text_n = t.resolution_description.value_counts().to_dict()
        dur = (pd.to_datetime(ref.closed_date, format="ISO8601", errors="coerce") - pd.to_datetime(ref.created_date, format="ISO8601", errors="coerce")).dt.total_seconds()
        self.dur_floor = float(np.nanpercentile(dur, 0.1))
        vocab = Counter()
        for t in ref.resolution_description.dropna().unique():
            vocab.update(set(TOKEN.findall(t)))
        self.vocab = vocab
        return self

    # ---------------------------------------------------------------- batch level
    def check_batch(self, df: pd.DataFrame) -> list[dict]:
        out = []
        cols = [c for c in df.columns if c != "_row"]
        missing = [c for c in self.columns if c not in cols]
        extra = [c for c in cols if c not in self.columns]
        for m in missing:
            best, score = None, 0.0
            for e in extra:  # renamed column: values overlap with the missing column's usual values
                vals = set(df[e].dropna().astype(str).value_counts().index[:200])
                j = len(vals & self.top_values[m]) / max(1, len(vals | self.top_values[m]))
                if j > score:
                    best, score = e, j
            if best and score > 0.3:
                out.append({"problem": "renamed_or_dropped_column", "column": m,
                            "explanation": f"'{m}' is missing; new column '{best}' shares {score:.0%} of its common values with it, so it is probably renamed."})
            else:
                out.append({"problem": "renamed_or_dropped_column", "column": m, "explanation": f"'{m}' (present in every reference batch) is missing."})
        for c, ref_sig in self.sig.items():
            if c not in df.columns:
                continue
            sigs = df[c].map(signature)
            novel = sigs.map(lambda s: ref_sig.get(s, 0) / self.sig_n < 1e-4)
            if novel.mean() > 0.01:
                kind = "date_format_switch" if "date" in c else "type_change"
                ex = df.loc[novel, c].dropna().astype(str)
                out.append({"problem": kind, "column": c,
                            "explanation": f"{novel.mean():.1%} of '{c}' values have a shape never seen in history ({sigs[novel].iloc[0]!r}, e.g. {ex.iloc[0] if len(ex) else None!r})."})
        if "agency" in df.columns:
            now = df[[c for c in cols if c in self.columns]].isna().groupby(df.agency).agg(["mean", "size"])
            for ag in now.index:
                for c in ("descriptor", "incident_zip", "resolution_description", "closed_date", "latitude"):
                    if (c, "mean") not in now.columns:
                        continue
                    p_now, n = now.loc[ag, (c, "mean")], now.loc[ag, (c, "size")]
                    p_ref = self.null_rate.loc[ag, c] if ag in self.null_rate.index else self.null_rate_all[c]
                    p0 = max(p_ref, 0.002)
                    z = (p_now - p0) / np.sqrt(p0 * (1 - p0) / max(n, 1))
                    if n >= 50 and z > 6 and p_now - p_ref > 0.10:
                        out.append({"problem": "null_spike_agency", "agency": ag, "column": c,
                                    "explanation": f"{ag}: '{c}' missing in {p_now:.0%} of {n} rows vs {p_ref:.1%} in history (z={z:.0f})."})
        return out

    def _density(self, la, lo) -> int:
        if not (-90 <= la <= 90 and -180 <= lo <= 180):
            return 0
        i, j = int(round(la * 100)), int(round(lo * 100))
        return sum(self.grid.get((i + di, j + dj), 0) for di in (-1, 0, 1) for dj in (-1, 0, 1))

    # ---------------------------------------------------------------- row level
    def check_rows(self, df: pd.DataFrame, batch_flags: list[dict] | None = None) -> pd.DataFrame:
        flags = []
        cols = set(df.columns)
        if "created_date" in cols:
            sig = df.created_date.map(signature)
            m = sig.map(lambda s: self.sig["created_date"].get(s, 0) / self.sig_n < 1e-4) & df.created_date.notna()
            flags += [(r, "date_format_switch", f"created_date shape {s!r} never seen in history") for r, s in zip(df._row[m], sig[m])]
        if {"latitude", "longitude"} <= cols:
            lat = pd.to_numeric(df.latitude, errors="coerce")
            lon = pd.to_numeric(df.longitude, errors="coerce")
            for r, la, lo in zip(df._row, lat, lon):
                if pd.isna(la) or pd.isna(lo):
                    continue
                here = self._density(la, lo)
                if here == 0:
                    if self._density(lo, la) >= 5:
                        flags.append((r, "latlon_swap", f"no 2023 request within ~1 km of ({la:.4f}, {lo:.4f}); swapped, the point has {self._density(lo, la)} neighbours"))
                    else:
                        flags.append((r, "coords_outlier", f"no 2023 request within ~1 km of ({la:.4f}, {lo:.4f})"))
        if {"created_date", "closed_date"} <= cols:
            dur = (pd.to_datetime(df.closed_date, format="ISO8601", errors="coerce") - pd.to_datetime(df.created_date, format="ISO8601", errors="coerce")).dt.total_seconds()
            m = dur < min(self.dur_floor, -1)
            flags += [(r, "closed_before_created", f"closed {abs(d) / 3600:.1f} h before created; below the 0.1th percentile of history ({self.dur_floor / 3600:.1f} h)") for r, d in zip(df._row[m], dur[m])]
        if {"incident_zip", "borough"} <= cols:
            for r, z, b in zip(df._row, df.incident_zip, df.borough):
                if isinstance(z, str) and self.zip_n.get(z, 0) >= 30 and b != "Unspecified":
                    p = self.p_borough.get((z, b), 0.0)
                    if p < 0.02:
                        flags.append((r, "zip_borough_mismatch", f"in history only {p:.1%} of ZIP {z} requests are in {b}"))
        if {"complaint_type", "descriptor"} <= cols:
            for r, ct, ds in zip(df._row, df.complaint_type, df.descriptor):
                if isinstance(ds, str) and self.ct_n.get(ct, 0) >= 50:
                    p = self.p_desc.get((ct, ds), 0.0)
                    if p < 0.001:
                        flags.append((r, "complaint_descriptor_mismatch", f"descriptor '{ds}' appears in {p:.2%} of '{ct}' requests in history"))
        if {"status", "resolution_description"} <= cols:
            novel_idx = []
            for i, r, st, t in zip(df.index, df._row, df.status, df.resolution_description):
                if not isinstance(t, str) or st in ("Unspecified",):
                    continue
                n = self.text_n.get(t, 0)
                if n >= 20:
                    p = self.text_status.get((t, st), 0) / n
                    if p < 0.005:
                        flags.append((r, "resolution_contradicts_status", f"this resolution text appeared {n} times in 2023 history and never (or <0.5%) with status '{st}'"))
                elif n == 0:
                    novel_idx.append(i)
            if novel_idx:
                sub = df.loc[novel_idx]
                p_closed = self.clf.predict_proba(self.vec.transform(sub.resolution_description))[:, 1]
                for r, st, p in zip(sub._row, sub.status, p_closed):
                    p_actual = p if st == "Closed" else 1 - p
                    if p_actual < 0.2:
                        flags.append((r, "resolution_contradicts_status", f"unseen resolution text; a model trained on 2023 text gives status '{st}' {p_actual:.0%} probability"))
        if "resolution_description" in cols:
            for r, t in zip(df._row, df.resolution_description):
                if isinstance(t, str):
                    toks = [w for w in set(TOKEN.findall(t)) if self.vocab.get(w, 0) == 0 and (w[0].isupper() or w[0].isdigit() or "@" in w)]
                    if len(toks) >= 2:
                        flags.append((r, "pii_in_text", f"free text has tokens never seen in 2023 resolution texts: {', '.join(sorted(toks)[:4])}"))
        key_cols = [c for c in df.columns if c != "_row"]
        dup = df.duplicated(subset=key_cols, keep="first")
        flags += [(r, "exact_duplicate", "row hash equals an earlier row") for r in df._row[dup]]
        if {"incident_address", "complaint_type", "created_date"} <= cols:
            text = (df.complaint_type.astype(str) + " " + df.descriptor.fillna("").astype(str) + " " + df.incident_address.fillna("").str.upper().str.split().str.join(" "))
            ts = pd.to_datetime(df.created_date, format="ISO8601", errors="coerce").astype("datetime64[ns]").astype("int64") // 60_000_000_000
            V = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 3), min_df=1).fit_transform(text)
            nn = NearestNeighbors(n_neighbors=4, metric="cosine").fit(V)
            dist, idx = nn.kneighbors(V)
            seen = set()
            for i in range(len(df)):
                if dup.iloc[i] or not isinstance(df.incident_address.iloc[i], str):
                    continue
                for d, j in zip(dist[i][1:], idx[i][1:]):
                    if d < 0.05 and abs(int(ts.iloc[i]) - int(ts.iloc[j])) <= 30 and df.unique_key.iloc[i] != df.unique_key.iloc[j]:
                        later = i if ts.iloc[i] >= ts.iloc[j] else j
                        if later not in seen:
                            seen.add(later)
                            flags.append((df._row.iloc[later], "near_duplicate", f"text similarity {1 - d:.2f} with another request {abs(int(ts.iloc[i]) - int(ts.iloc[j]))} min apart"))
        for b in batch_flags or []:
            if b["problem"] == "null_spike_agency":
                m = (df.agency == b["agency"]) & df[b["column"]].isna()
                flags += [(r, "null_spike_agency", b["explanation"]) for r in df._row[m]]
        return pd.DataFrame(flags, columns=["_row", "problem", "explanation"]).assign(family=self.family)
