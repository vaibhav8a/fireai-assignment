# Decision matrix: rules, statistics or an LLM?

Built from the measurements in `RESULTS_A.md` and `RESULTS_B.md`, including the Gemini 3.5 Flash-Lite run.
The choices were written before that run; the LLM numbers confirmed them rather than changing them.

## The question to ask first

| If the check is… | Use | Because |
|---|---|---|
| An invariant or a published formula (tax slabs, closed ≥ created, coordinates inside NYC) | **Rules** | Exact, ~µs per row, free, and the explanation is the rule itself. Statistics learn the data's own violations as normal (0.13% of 2023 requests close before they open). |
| A contract between systems (column set, types, date format) | **Rules**, with statistical shape signatures as a second opinion | The contract is known; a signature learned from history also catches shapes nobody wrote down. |
| A lookup that history knows better than a map (ZIP→borough, complaint→descriptor, templates) | **Rules built from history** | Static maps miss local truths (Marble Hill). A table learned from history and reviewed like code gets both. |
| A rate or distribution (null spike in one agency) | **Statistics** | A fixed threshold false-alarms on segments that are always sparse. A per-segment baseline doesn't, but it cannot tell a defect from a real upstream change (DHS in July), so a person triages. |
| Near-duplicates | **Rules key + similarity, union** | Exact keys broke on "STREET" vs "ST" (97%→2% held-out). Character-trigram similarity held 77%. |
| Meaning in free text (a status contradiction in new words, PII in unusual formats) | **LLM, only on text history has not seen** | The one place rules and statistics both fall to ~50–70% on held-out phrasing. 311 text is 99.96% templates, so the LLM sees ~0.04% of rows. |
| Understanding a person's description of their own situation | **LLM to extract; rules to decide and compute** | Extraction is language. Whether a gap matters is arithmetic: rerun the engine over the possibilities. |
| Turning a new law into a config | **LLM drafts, schema validates, human reviews the diff** | Faster than writing from scratch, but an unreviewed config can be silently wrong; the review diff shows exactly what changed. |

## Per problem (Project B, held-out batch)

| # | Problem | Best family | Held-out detection | Why not the others |
|---|---|---|---|---|
| 1 | Renamed / dropped column | Rules (contract) | 2/2 | Stats also 2/2; LLM 1/2 on dev |
| 2 | Type change | Rules (contract) | 2/2 | Stats 2/2; LLM 0/2 on dev |
| 3 | Date-format switch | Rules (ISO pattern) | 100% | Any non-ISO value fails; nothing to learn |
| 4 | Lat/lon swap | Rules (box + swap test) | 100% | IsolationForest caught 0/150; density grid 100% but more machinery |
| 5 | Exact duplicates | Rules (hash) | 100% | LLM cannot see across rows |
| 6 | Near-duplicates | Rules ∪ similarity | 77% | Rules alone 2% on new edits |
| 7 | Null spike in one agency | Stats (per-agency z-test) | 1/1 | Fixed threshold alarms on DHS/EDC all year |
| 8 | Closed before created | Rules (invariant) | 100% | Stats 81%: history contains the defect |
| 9 | ZIP vs borough | Rules + history exceptions | 100% | LLM 75% on dev: it doesn't know NYC ZIPs |
| 10 | Complaint vs descriptor | Rules (allowed pairs from history) | 100% | LLM 25% on dev. New taxonomy (Dec "Smoking or Vaping") alarms until the table is refreshed |
| 11 | Resolution vs status | Stats (template table) + LLM on new text | **100%** (51% without the LLM stage) | Rules 1% on new phrasing; LLM alone 30% on dev |
| 12 | PII in free text | Rules (regex + allow-list) + LLM on new text | **100%** (70% without the LLM stage) | Rules 39% on new formats |

## Per task (Project A)

| Task | Choice | Evidence |
|---|---|---|
| Compute tax | Rules engine (a) | 230/230 exact on both years, 124/124 official runs, 0.25 ms, ₹0. (b) was exact on 55–64%, 7 s, ≈ ₹0.5 a request |
| Apply a law change | Config edit (a); LLM draft (c) optional | 16 config lines, 0 engine lines. (c) drafted it in 7–13 s for $0.01 and scored 230/230; the review diff showed one difference, a metro-list alias the engine does not use |
| Understand a description | LLM extraction + deterministic ask-or-answer | Policy matches 50/50 gold labels; end to end with Gemini, 49/50 right actions at 1.9 s and ≈ ₹0.07 a description |
| Explain the answer | Rules trace with clause ids | Every line traceable. (b)'s traces were valid in 73–77% of answers |

## Costs that decide it at scale

| | Rules | Statistics | LLM on every row | Hybrid |
|---|---|---|---|---|
| Cost / million rows | $0.0001 | $0.0016 | $112 (246 tokens/row) ≈ $5,600/day at 50M rows | $1.47 on a test batch; ≈ $0.05 at production's 0.04% new text |
| Throughput (1 core) | 104k rows/s | 7k rows/s | 6.8 rows/s (free-tier pacing) | 6.5k rows/s + LLM queue |
| Determinism | Yes | Yes (seeded) | No: in Project A, 4 of 5 tax questions got 2–6 different answers over 10 repeats | Yes except the LLM stage, which is cached per text |
| Data leaves the system | No | No | Yes, every row | Only unseen text (redact regex-flagged PII first in production; the prototype doesn't) |
