# Project A: income-tax engine for salaried individuals

Every number here is produced by `python run_all.py` (steps A1–A3), which writes
`project_a/reports/metrics_fy2024_25.md` and `metrics_fy2025_26.md`. LLM results replay from `llm_cache/`.

> **Status:** (a) is fully measured on both years and checked against the official calculator. (b), (c)
> and the parser are coded and waiting for a Gemini run; their rows say "not run" until then.

## 1. What was built

| Piece | File | What it does |
|---|---|---|
| Law as config | `project_a/law/fy2024_25.yaml`, `fy2025_26.yaml`, `schema.json` | Every number in the law has a clause id (SD-NEW, SLAB-NEW, 87A-NEW, SUR-MR, HRA, 80D, RND-TAX, …). The schema validates any config, including the LLM's. |
| (a) Rules engine | `project_a/engine.py` | Integer and Decimal arithmetic. Both regimes. A line-by-line trace in which every tax line carries a clause id and the lines sum to the tax payable. Recommends a regime, and when the new regime wins, says how much more in deductions the old one would need to match it. |
| Independent oracle | `tests/oracle.py` | A second implementation with exact `Fraction` arithmetic, written separately from the engine, so a shared bug is less likely. |
| Test suite | `project_a/cases.py`, `tests/test_engine.py` | 230 seeded cases: slab edges, the 87A edge and its marginal relief, surcharge bands, HRA, deduction caps, home loans, degenerate inputs, ₹10 rounding, mixed. Plus invariants (tax never falls as salary rises, at ages 30, 65 and 85). |
| Official checks | `project_a/official.py`, `data/official_raw*.csv` | 53 people (102 comparable runs) for FY 2024-25 and 18 people (22 runs) for FY 2025-26, typed into the e-Filing portal's Advance Calculator. |
| Plain-language parser | `project_a/parser.py`, `data/descriptions.json` | The LLM extracts fields with evidence. A deterministic policy then decides whether to answer or ask (below). 50 descriptions: clean, Hinglish, incomplete, contradictory, noisy. |
| (b) LLM at query time | `project_a/llm_variants.py` | Gemini gets the law text (`law_text/*.md`) and the facts, and returns both regimes, line items with clause ids, and a recommendation. |
| (c) LLM-compiled rules | `project_a/llm_variants.py` | Gemini writes the YAML config from the law text. It is schema-validated, diffed against the reviewed config, then run by the same engine. |

## 2. Results

| Implementation | Exact tax (both regimes) | Right regime | Traceable | Deterministic (10×) | Median latency | Cost / 1,000 requests |
|---|---|---|---|---|---|---|
| (a) rules, FY 2024-25 | 230/230 (100%) | 100% | 100% | 100% | 0.24 ms | ₹0 |
| (a) rules, FY 2025-26 | 230/230 (100%) | 100% | 100% | 100% | 0.25 ms | ₹0 |
| (b) LLM at query time | not run | | | | | |
| (c) LLM-compiled rules | not run | | | | | |
| Parser (50 descriptions) | not run | | | | | |

"Exact" means equal to the oracle to the rupee after s.288B rounding.

**(b) and (c) setup:**
- (b) is measured on a stratified 44-case subset, plus 5 cases × 10 repeats for determinism.
- (c) is compiled 3 times to see whether the compiles agree, and the first compile runs, unreviewed, on all 230 cases.
- The subsets keep the run inside the Gemini free tier.

**Official calculator agreement:**
- FY 2024-25: 102 of 102 comparable runs agree within ₹2 before s.288B rounding (largest difference ₹4 after it).
- FY 2025-26: 22 of 22 agree.

**Two calculator behaviours had to be handled to compare like with like:**
1. **It does not round** total income to ₹10 (s.288A) or the tax to ₹10 (s.288B). The engine's figure before its rounding line is the one compared.
2. **It rejects over-cap deductions instead of capping them.** Typing 80C = ₹2,00,000 sets 80C to 0, not to ₹1,50,000; the same happens for 80CCD(1B) above ₹50k and home-loan interest above ₹2L.
   - The engine caps, as the law does.
   - The 5 affected cases were re-run with capped inputs and agree.
   - The calculator also left the total blank for one 8-digit result; that run is excluded and noted.

## 3. Parser: when to ask

The LLM only extracts facts: amounts, the salary basis (monthly or annual), fields mentioned without an amount, and conflicting statements, each with the words it came from.

The decision is deterministic (`parser.decide`):
1. **Expand the unknowns.** Every plausible completion is generated:
   - both values of a conflict
   - cap bounds for "I have 80C" without an amount
   - age 30 vs 65
   - a grid of HRA splits when rent is given without basic/HRA
   - metro both ways
   - parents senior or not
2. **Answer or ask.** If every completion gives the same recommended regime and the same tax under it, answer and state the assumptions. Otherwise ask about the field that changes the answer.

So "I pay rent but don't know my HRA" gets an answer when the new regime wins anyway, and a question when HRA could flip the choice. On the gold extractions this policy matches all 50 labels. The end-to-end number with Gemini extraction is pending.

## 4. The FY 2025-26 change

The new-regime slabs became 4/8/12/16/20/24 lakh at 5–30%. The 87A rebate rose to ₹60,000 for income up to ₹12 lakh, with marginal relief. The old regime is unchanged.

| | (a) Rules | (b) LLM at query time | (c) LLM-compiled |
|---|---|---|---|
| What had to change | New config `fy2025_26.yaml`: 16 non-comment lines differ. Engine code: 0 lines. | The law text given to the prompt. | Recompile from the new law text, then review the diff. |
| Verification | 230 cases vs oracle; 18 people on the official calculator (FY 2025-26 / AY 2026-27). | pending | pending |
| What broke | (1) The case generator hard-coded FY 2024-25 slab edges, so it had to become FY-aware. Changing its edge list renumbered the FY 2024-25 case ids that `official_raw.csv` points to, and the official-agreement test failed until the old list was restored. (2) See silent failure below. | pending | pending |
| Silent failure found | `compute()` and the parser's `respond()` defaulted to FY 2024-25. A caller that forgot the year got the old slabs with no error. The year is now required, and a config whose `fy` field doesn't match the requested year is refused (regression test `test_year_is_required_and_checked`). | pending | pending |

**How long it took:** the change was not stopwatch-timed. For (a) the edit is small, and nearly all the effort was verification (18 more people on the official calculator). For (c) the compile time is measured automatically and will be reported here.

## 5. Final design (recommendation)

**Compute with rules. Use the LLM at the edges, where language is.**

1. **Computation:** the config-driven rules engine (a).
   - Tax is a pure function of a few numbers and a published law, and the user needs the exact rupee, every time, with a reason for each line.
   - (a) gives that at about 0.25 ms and ₹0 per request, and a law change is a reviewed config diff.
   - An LLM computing tax at query time (b) adds cost, latency and a nonzero chance of a wrong rupee on every request. Its numbers here will show how often. A tax answer that is wrong 1 time in 50 is not usable.
2. **Input:** the LLM parser.
   - People describe their situation in mixed language ("Meri salary 18 LPA hai, rent 35k Bangalore mein").
   - Extraction is what LLMs are good at, and a wrong extraction is visible because each field comes with its evidence.
   - The ask-or-answer decision is deterministic and reruns the engine, so the LLM never decides whether an ambiguity matters.
3. **Authoring:** the LLM compiler (c), as a drafting aid only.
   - When the Finance Act changes, the LLM drafts the config from the new text. The schema rejects malformed output, the diff against the last reviewed config shows exactly what changed, and a human approves it.
   - The engine never runs an unreviewed compiled config. That is a policy, not a property of the model.
4. **Traceability:** every tax line carries a clause id. `RegimeResult.verify()` checks that the lines add up, and the explanation names the clauses, so an answer can be audited line by line.
5. **Where it fails:**
   - Anything outside scope: capital gains, business income, other heads of income, relief under s.89, and the many smaller deductions not modelled.
   - The parser cannot answer those. It should say so rather than guess.
