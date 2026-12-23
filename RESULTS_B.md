# Project B: data-quality checks on NYC 311 (2023)

Every number here is produced by `python run_all.py` (step B2 writes `project_b/reports/metrics.md`;
step B1 writes `project_b/reports/profile.md`). LLM results replay from `llm_cache/`.

> **Status:** rules, statistics and the hybrid without its LLM stage are measured below. The LLM
> family and the hybrid's LLM stage are coded (`project_b/detect_llm.py`, `project_b/hybrid.py`) and
> waiting for a Gemini run; their rows say "not run" until then.

## 1. Data and profile

- **Source:** NYC Open Data `erm2-nwe9`, every request created in 2023: 3,224,723 rows.
- **Profile:** full-year aggregates computed server-side (SoQL), so the profile covers all 3.2M rows.
- **Working sample:** every request whose `unique_key` ends in 07, 21, 35, 48, 62, 79 or 93 (225,903 rows,
  7%). It matches the full year on agency mix (NYPD 43.2% vs 43.2%, HPD 21.3% vs 21.3%), borough mix and
  null rates. A first "first 600 rows of each day" sample was rejected: 61% of its rows were created between
  midnight and 2 a.m. (`project_b/reports/iteration_notes.md`).
- **Split:** Jan–Sep is history (detectors learn from it), Oct–Dec is where test batches come from.

The profile found real problems before anything was injected (`project_b/reports/profile.md`):

| Finding in the real data | Why it matters for detector design |
|---|---|
| 4,313 requests (0.13%) closed before they were created | A model trained on history learns these as normal. This is an invariant, so it belongs to rules. |
| DHS stopped filling `closed_date` in July (0% null Jan–Jun, ~70% from July) | A Jan–Sep baseline averages 34%, so every Oct–Dec batch alarms. The alarm is a real upstream change, not noise. |
| EDC resolution text missing in bursts (45% Feb, 52% Nov, 63% Dec) | Real drift, not a defect. Needs an acknowledge-and-rebaseline step. |
| "Smoking" became "Smoking or Vaping" in December | New (complaint, descriptor) pairs in December are taxonomy drift. |
| 548 distinct resolution texts across 164k Jan–Sep rows; only 0.04% of Oct–Dec texts are new | Text checks can be done per template, not per row. This is what makes the LLM stage cheap. |
| "still open" appears on 2,751 rows, 98.9% of them Closed | HPD closes the request and lists violations that remain open. An obvious rule phrase is wrong for this data. |
| ZIP 10463 recorded as Manhattan 115 times | Marble Hill is in Manhattan by law but has a Bronx ZIP. A static ZIP map needs history-backed exceptions. |
| DOT requests with status Pending and text "inspected this complaint and repaired the problem" | A real status/text contradiction, found by the rules on untouched rows. |

## 2. Injection

`project_b/inject.py` takes 20,000 real Oct–Dec rows (seeded) and builds four batches:
- `clean`: untouched. Any flag here is a false alarm or a real pre-existing defect.
- `rows`: every row-level problem on disjoint rows (150 each). It also has a date-format switch on 2% of rows, a 70% descriptor
  null spike in one agency (DSNY), 150 exact duplicates and 150 near-duplicates appended.
- `schema_rename`: `complaint_type` renamed to "Complaint Type", and `resolution_action_updated_date` dropped.
- `schema_type`: `incident_zip` arrives as float text ("11372.0"), and `latitude` as text with a suffix ("40.7512 N").

Status contradictions come in two kinds:
- **New free text:** text that contradicts the status.
- **Status never updated:** a real 2023 template that history only ever shows on Closed requests, put on a request marked Open, In Progress or Assigned.

**Two variants.** `dev` is the variant I built and tuned the detectors against. `heldout` was written afterwards with:
- different phrasings
- different PII formats ("+1 646 555 0199", "name at yahoo dot com", birth years)
- a different date format ("05-Nov-2023 14:22")
- different near-duplicate edits (STREET→ST, AVENUE→AVE, an added apartment number)

Detection on `heldout` is the honest number.

## 3. Results

Detection rate per problem type, held-out batch (dev in brackets where it differs):

| Problem | Rules / schema | Statistical / ML | LLM review | Hybrid (no LLM stage) | Hybrid |
|---|---|---|---|---|---|
| 1 renamed / dropped column | 2/2 | 2/2 | not run | 2/2 | not run |
| 2 type change | 2/2 | 2/2 | not run | 2/2 | not run |
| 3 date-format switch | 100% | 100% | not run | 100% | not run |
| 4 lat/lon swap | 100% | 100% | not run | 100% | not run |
| 5 exact duplicates | 100% | 100% | n/a (cross-row) | 100% | not run |
| 6 near-duplicates | **2%** (97%) | 77% (95%) | n/a (cross-row) | 77% (97%) | not run |
| 7 null spike in one agency | 1/1 | 1/1 | not run | 1/1 | not run |
| 8 closed before created | 100% | 81% (87%) | not run | 100% | not run |
| 9 ZIP vs borough | 100% | 100% | not run | 100% | not run |
| 10 complaint vs descriptor | 100% | 100% | not run | 100% | not run |
| 11 resolution vs status | **1%** (51%) | 51% (50%) | not run | 51% (50%) | not run |
| 12 PII in free text | 39% (67%) | 70% (100%) | not run | 70% (100%) | not run |

| Family | False alarms on untouched rows | Real defects found in untouched rows | Batch alarms on clean batch | Throughput | Cost / million rows | Explanation clarity (0–3) |
|---|---|---|---|---|---|---|
| Rules / schema | 0.49% | 14 | 3 | 104k rows/s | $0.0001 | 2.7 |
| Statistical / ML | 0.36% | 6 | 3 | 7k rows/s | $0.0016 | 2.25 |
| LLM review | not run | | | | | |
| Hybrid (no LLM stage) | 0.53% | 14 | 3 | 6.7k rows/s | $0.0016 | 2.56 |
| Hybrid | not run | | | | | |

How the columns are measured:
- **Throughput:** single-core CPU time over all four batches (81k rows).
- **Cost:** CPU time priced at $0.04 per vCPU-hour (an assumption, stated in `measure.py`). For the LLM family, cost is the measured
  token cost scaled per million rows.
- **Clarity:** a rubric, scored 0–3. Does the explanation name the column, quote the offending value, and state the expectation it
  breaks?
- **Batch alarms on the clean batch:** for both stats and the hybrid these are the DHS `closed_date` and EDC shifts from section 1. They are real
  changes in untouched data, so I count them separately rather than as false alarms.
- **Real defects found:** untouched rows where the flagged defect is objectively in the source (for now:
  closed before created).

What the remaining false alarms are (held-out, hybrid without its LLM stage, 92 of 17,291 untouched rows):
- **69 near-duplicates:** the same complaint, descriptor and address within 30 minutes. These are real repeat reports
  (noise, parking, heat), and 311 itself marks about 9% of them as duplicates. Whether they count as defects depends on the customer.
- **16 complaint/descriptor pairs never seen before:** mostly the December "Smoking or Vaping" taxonomy change.
- **6 PII:** public agency phone numbers that appear fewer than 3 times in history, so they miss the allow-list.

## 4. What the comparison says

1. **Rules are the best tool for invariants and contracts, and the worst for language.**
   - On schema, dates, coordinates, closed-before-created, ZIP/borough and allowed pairs they are exact, fast, and give the clearest explanations.
   - They broke on the held-out batch exactly where they encode wording: near-duplicates (97%→2%, because "STREET" vs "ST" changes the blocking key), status contradictions (51%→1%) and PII (67%→39%).
   - The dev scores were partly my own templates being matched by my own regexes.
2. **Statistics generalise better but learn the data's own defects.**
   - The density grid, template statistics and rare-token novelty held up on the held-out batch.
   - But the duration model accepts some negative durations because 0.13% of history has them (81% on closed-before-created).
   - The null-rate z-test cannot tell a real upstream change (DHS) from a defect.
3. **Two of the twelve need understanding of text:** new-text status contradictions and PII written in unusual formats. The
   hybrid without an LLM catches only about half of item 11 (the "status never updated" kind, through template statistics) and 70% of item 12.
   This is the only place the LLM is sent work.
4. **Item 11 has two halves that need different tools.**
   - The "status never updated" half reuses a real template on the wrong status. Template statistics catch it perfectly, and an LLM reading the text alone would have to recognise that "took action to fix the condition" contradicts "Assigned".
   - The "new free text" half is new language, and that half goes to the LLM.

## 5. Hybrid pipeline (`project_b/hybrid.py`)

- **Batch stage:**
  - Contract checks first: column set, value shapes, ISO dates.
  - Format signatures learned from history as a second opinion.
  - Null spikes by a per-agency binomial z-test against history (the fixed 20% contract threshold false-alarms on DHS and EDC all year).
  - A batch with a missing or renamed contract column is quarantined before the row stage.
- **Row stage, deterministic:**
  - ISO dates; NYC bounding box with a swap test; closed >= created.
  - ZIP→borough with history-backed exceptions; allowed (complaint, descriptor) pairs.
  - Exact duplicates by hash; near-duplicates as the union of the rules key and character-trigram similarity.
  - Status/text by exact-template statistics; structured PII by regex with an allow-list of agency contacts.
- **LLM stage:**
  - Only resolution texts never seen in history: 0.04% of real Oct–Dec rows.
  - Judged once per distinct (status, text) pair, for contradiction and PII, and cached.
  - Without a key it falls back to the stats classifier and rare-token check, and the report says so.

## 6. Scale design: 50M rows/day across 120 customers

**Load:**
- 50M rows/day is 580 rows/s on average. Assume a peak of about 5×, so 3,000 rows/s.
- The prototype's deterministic stages run at 6.7k rows/s on one core in pure Python, so compute is not the constraint. A vectorised rewrite
  (Polars or DuckDB) would be faster still (not measured).
- The constraints are per-customer state, the LLM queue, and what may be sent to an LLM at all.

**Per customer:**
- **Learned state:** a versioned contract and history profile, refit weekly on a trailing 90 days and kept with the batch it judged. It holds the column set and shapes, per-segment null baselines, lookup tables (ZIP→region, allowed pairs), the template table, the density grid and the PII allow-list.
  - The profile is small (tens of MB).
  - Refitting this prototype on 166k history rows takes 10 s of CPU (rules 6.9 s, stats 3.0 s), so 120 weekly refits are about 20 CPU-minutes.
- **Batch alarms go to triage.** An acknowledged shift (like DHS `closed_date`) becomes the new baseline instead of alarming daily.

**LLM stage:**
- Keyed by hash(customer, status, text) and cached forever per customer. A template judged once is never sent again.
- Not shared across customers, because texts can contain their data.
- With 311-like data, 0.04% new text is about 20,000 rows/day across all customers before deduplication, so the LLM bill stays small.

| Design | LLM rows/day | Calls/day (25 rows per call) | Cost/day (3.5 Flash-Lite list price, $0.30 in / $2.50 out per M tokens) |
|---|---|---|---|
| LLM on every row | 50,000,000 | 2,000,000 (23/s sustained) | `tokens_per_row` × price × 50M: filled in from the LLM run |
| Hybrid (new texts only) | ≈ 20,000, fewer after dedup | ≤ 800 | filled in from the LLM run |

**Privacy:**
- The rows most likely to reach the LLM are exactly the ones that may contain PII. In production, structured PII (phones, emails)
  that the regex stage already flagged should be redacted before any call. The prototype sends the text as is: NYC 311 data is
  public and the injected PII is synthetic.
- Customers who cannot send free text to a third-party API get a self-hosted model for the LLM stage, or the no-LLM fallback with its measured lower recall.

**Budgets:** each customer has a daily LLM budget. Past it, new texts are queued, marked "unreviewed" in the output, and
reviewed in the next window, instead of being silently skipped.
