"""Profile the 2023 data: the 7% sample against full-year server aggregates,
plus the real defects the profile turns up before anything is injected.

    python -m project_b.profile   ->  project_b/reports/profile.md
"""
from __future__ import annotations

import json

import pandas as pd

from project_b.common import DATA, REPORTS, load_sample, zip_borough_rule

KEY = ["created_date", "closed_date", "agency", "complaint_type", "descriptor", "incident_zip", "borough",
       "status", "resolution_description", "latitude", "longitude", "incident_address"]


def main():
    full = json.loads((DATA / "profile_full_year_server.json").read_text())
    df = load_sample()
    n, N = len(df), full["rows"]
    L = ["# NYC 311, 2023: profile", "",
         f"Full year (server-side aggregates over all {N:,} requests created in 2023) vs the 7% key-suffix sample ({n:,} rows).", "",
         "## Representativeness", "", "| Measure | Full year | Sample |", "|---|---|---|"]
    for col in KEY:
        L.append(f"| null % `{col}` | {full['null_pct'].get(col, float('nan')):.2f} | {df[col].isna().mean() * 100:.2f} |")
    for a, c in list(full["by_agency"].items())[:6]:
        L.append(f"| share {a} | {c / N * 100:.1f}% | {(df.agency == a).mean() * 100:.1f}% |")
    for b, c in full["by_borough"].items():
        L.append(f"| share {b} | {c / N * 100:.1f}% | {(df.borough == b).mean() * 100:.1f}% |")
    closed = (df.status == "Closed").mean() * 100
    L.append(f"| status Closed | {full['by_status']['Closed'] / N * 100:.1f}% | {closed:.1f}% |")
    c = pd.to_datetime(df.created_date, format="ISO8601", errors="coerce")
    d = pd.to_datetime(df.closed_date, format="ISO8601", errors="coerce")
    L += [f"| closed before created | {full['closed_before_created']:,} ({full['closed_before_created'] / N * 100:.2f}%) | {(d < c).sum():,} ({(d < c).mean() * 100:.2f}%) |",
          f"| Closed with no closed_date | {full['closed_without_closed_date']:,} | {((df.status == 'Closed') & df.closed_date.isna()).sum():,} |",
          f"| complaint types | {full['complaint_types']} | {df.complaint_type.nunique()} |", ""]

    month = df.created_date.str[5:7]
    L += ["## Real defects and shifts already in the data (nothing injected)", ""]
    L.append(f"1. **Closed before created:** {full['closed_before_created']:,} requests in 2023 (0.13%). A statistical detector "
             "trained on this history learns some of them as normal, so this is an invariant for rules, not a pattern for a model.")
    dhs = df[df.agency == "DHS"].groupby(month[df.agency == "DHS"]).closed_date.apply(lambda s: s.isna().mean() * 100).round(0)
    L.append(f"2. **DHS stopped filling `closed_date` mid-year:** null share by month { {k: int(v) for k, v in dhs.items()} }. A detector "
             "trained on Jan-Sep sees a 34% average and alarms on Oct-Dec; that alarm is a real upstream change.")
    edc = df[df.agency == "EDC"].groupby(month[df.agency == "EDC"]).resolution_description.apply(lambda s: s.isna().mean() * 100).round(0)
    L.append(f"3. **EDC resolution text goes missing in bursts:** null share by month { {k: int(v) for k, v in edc.items()} }.")
    sv = df[df.complaint_type.str.startswith("Smoking")].groupby(["complaint_type", month[df.complaint_type.str.startswith("Smoking")]]).size()
    L.append(f"4. **Category renamed in December:** 'Smoking or Vaping' first appears in December ({sv.get('Smoking or Vaping', pd.Series()).to_dict()}); "
             "unseen (complaint type, descriptor) pairs in a December batch are taxonomy drift, not bad rows.")
    ref = df[month.astype(int) <= 9]
    t = ref.resolution_description.dropna()
    ev = df[month.astype(int) >= 10].resolution_description.dropna()
    L.append(f"5. **Resolution text is templated:** {t.nunique()} distinct texts across {len(t):,} Jan-Sep rows; "
             f"{(~ev.isin(set(t))).mean() * 100:.2f}% of Oct-Dec texts were never seen before. This is what makes a cheap LLM stage possible.")
    still = ref.resolution_description.fillna("").str.contains("still open", case=False)
    L.append(f"6. **'still open' does not mean open:** {still.sum():,} Jan-Sep rows say 'still open', and "
             f"{(ref.status[still] == 'Closed').mean() * 100:.1f}% of them are Closed (HPD closes the request and lists open violations).")
    mh = ((df.incident_zip == "10463") & (df.borough == "MANHATTAN")).sum()
    z = df.dropna(subset=["incident_zip"])
    bad = sum(1 for zz, b in zip(z.incident_zip, z.borough) if zip_borough_rule(zz) and b not in zip_borough_rule(zz) and b != "Unspecified")
    L.append(f"7. **ZIP vs borough:** {bad} sample rows disagree with USPS ZIP ranges; {mh} of them are ZIP 10463 in Manhattan "
             "(Marble Hill: Manhattan by law, Bronx by ZIP).")
    L.append(f"8. **Coordinates:** {full['coords_outside_nyc']} requests in the full year have coordinates outside the NYC box; "
             f"{full['null_pct']['latitude']:.2f}% have none. ZIPs not 5 digits: {full['zip_not_5_digits']}.")
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "profile.md").write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
