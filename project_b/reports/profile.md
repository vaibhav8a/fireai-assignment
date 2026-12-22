# NYC 311, 2023: profile

Full year (server-side aggregates over all 3,224,723 requests created in 2023) vs the 7% key-suffix sample (225,903 rows).

## Representativeness

| Measure | Full year | Sample |
|---|---|---|
| null % `created_date` | 0.00 | 0.00 |
| null % `closed_date` | 1.90 | 1.90 |
| null % `agency` | 0.00 | 0.00 |
| null % `complaint_type` | 0.00 | 0.00 |
| null % `descriptor` | 1.22 | 1.22 |
| null % `incident_zip` | 1.19 | 1.20 |
| null % `borough` | 0.00 | 0.00 |
| null % `status` | 0.00 | 0.00 |
| null % `resolution_description` | 1.42 | 1.41 |
| null % `latitude` | 1.51 | 1.52 |
| null % `longitude` | 1.51 | 1.52 |
| null % `incident_address` | 3.83 | 3.81 |
| share NYPD | 43.2% | 43.2% |
| share HPD | 21.3% | 21.3% |
| share DSNY | 9.4% | 9.4% |
| share DOT | 6.0% | 6.0% |
| share DEP | 5.3% | 5.3% |
| share DPR | 4.0% | 3.9% |
| share BROOKLYN | 31.0% | 31.1% |
| share QUEENS | 24.1% | 24.0% |
| share MANHATTAN | 21.3% | 21.2% |
| share BRONX | 19.5% | 19.6% |
| share STATEN ISLAND | 4.0% | 3.9% |
| share Unspecified | 0.2% | 0.2% |
| status Closed | 98.5% | 98.5% |
| closed before created | 4,313 (0.13%) | 305 (0.14%) |
| Closed with no closed_date | 20,251 | 1,446 |
| complaint types | 216 | 194 |

## Real defects and shifts already in the data (nothing injected)

1. **Closed before created:** 4,313 requests in 2023 (0.13%). A statistical detector trained on this history learns some of them as normal, so this is an invariant for rules, not a pattern for a model.
2. **DHS stopped filling `closed_date` mid-year:** null share by month {'01': 0, '02': 0, '03': 0, '04': 0, '05': 0, '06': 3, '07': 74, '08': 71, '09': 62, '10': 66, '11': 72, '12': 69}. A detector trained on Jan-Sep sees a 34% average and alarms on Oct-Dec; that alarm is a real upstream change.
3. **EDC resolution text goes missing in bursts:** null share by month {'01': 0, '02': 45, '03': 15, '04': 1, '05': 3, '06': 27, '07': 0, '08': 12, '09': 3, '10': 1, '11': 52, '12': 63}.
4. **Category renamed in December:** 'Smoking or Vaping' first appears in December ({'12': 12}); unseen (complaint type, descriptor) pairs in a December batch are taxonomy drift, not bad rows.
5. **Resolution text is templated:** 548 distinct texts across 164,332 Jan-Sep rows; 0.04% of Oct-Dec texts were never seen before. This is what makes a cheap LLM stage possible.
6. **'still open' does not mean open:** 2,751 Jan-Sep rows say 'still open', and 98.9% of them are Closed (HPD closes the request and lists open violations).
7. **ZIP vs borough:** 115 sample rows disagree with USPS ZIP ranges; 115 of them are ZIP 10463 in Manhattan (Marble Hill: Manhattan by law, Bronx by ZIP).
8. **Coordinates:** 0 requests in the full year have coordinates outside the NYC box; 1.51% have none. ZIPs not 5 digits: 3.
