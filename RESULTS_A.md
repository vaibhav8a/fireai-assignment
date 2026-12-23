# Project A: income-tax engine for salaried individuals

Every number here is produced by `python run_all.py` (steps A1–A3), which writes
`project_a/reports/metrics_fy2024_25.md` and `metrics_fy2025_26.md`. LLM results replay from `llm_cache/`.

> **Status:** everything is measured. (a) on both years and against the official calculator; (b), (c) and
> the parser with Gemini 3.5 Flash-Lite on the free tier (calls cached in `llm_cache/`, so the numbers replay).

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
| (b) LLM, FY 2024-25 (44 cases) | 24/44 (54.5%) | 95.5% | 72.7% | 20% | 7.3 s | $5.59 (₹475) |
| (b) LLM, FY 2025-26 (22 cases) | 14/22 (63.6%) | 100% | 77.3% | 20% | 7.0 s | $5.91 (₹502) |
| (c) LLM-compiled, FY 2024-25 | 230/230 (100%) | 100% | 100% | 100% | 0.22 ms | ₹0, plus $0.011 once to compile |
| (c) LLM-compiled, FY 2025-26 | 230/230 (100%) | 100% | 100% | 100% | 0.33 ms | ₹0, plus $0.012 once to compile |
| Parser (50 descriptions, FY 2024-25) | right action 49/50 (98%); all fields right 46/50 (92%) | n/a | every field cites its words | 4 of 5 | 1.9 s | $0.83 (₹70) |

"Exact" means equal to the oracle to the rupee after s.288B rounding.

**What (b) got wrong.** Its errors are not rounding: "within ₹10" equals "exact" in both years. They are
law errors, in the places a person also finds hard:
- **Surcharge and its marginal relief:** the worst misses. For one FY 2024-25 case it reported ₹54.8 lakh and
  ₹63.9 lakh where the answer is ₹68.1 lakh and ₹69.8 lakh, about ₹13 lakh off.
- **The 87A rebate:** it charged ₹12,490 under the old regime to a person whose rebate makes the tax ₹0, and
  mis-applied the new-regime rebate and its marginal relief.
- **Determinism:** asked the same question 10 times, 1 of 5 cases gave one answer; the others gave 2 to 6
  different answers. Gemini 3.x has no temperature setting to turn this down.
- **Traceability:** about a quarter of its answers had tax lines that did not add up to its own total, or a
  line citing a clause that does not exist in the law text it was given.
- It did pick the better regime 95–100% of the time, so it is a fair adviser and a poor calculator.

**What the review of (c) found.** All 3 compiles in both years passed the schema, and their numbers were identical (only
the clause wording differed). Run unreviewed on all 230 cases they scored 100%. The review diff shows one
difference, the same in every compile: the metro list is Delhi, Mumbai, Kolkata and Chennai, as in the law text it
was given, while the reviewed config also lists "New Delhi" as a spelling of Delhi. **It changes nobody's tax:** the
engine takes metro as a yes/no input and never reads that list, and the parser's prompt already treats New Delhi as
a metro. So no compile had a tax error here, on this one section of law; that is not proof that the next one won't.

**(b) and (c) setup:**
- (b) is measured on a stratified 44-case subset for FY 2024-25 and a 22-case subset for FY 2025-26, plus 5 cases × 10 repeats for determinism.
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

So "I pay rent but don't know my HRA" gets an answer when the new regime wins anyway, and a question when HRA could flip the choice. On the gold extractions this policy matches all 50 labels.

**End to end, with Gemini doing the extraction:**
- **Right action (answer, or ask the right question): 49 of 50.** Clean, Hinglish, incomplete and noisy descriptions: all right.
- **The one miss, `c03`:** "I'm 35 … Oh and I'm 42 years old." Gemini reported the age conflict but also
  blanked the salary, so the parser asked for a salary it had been given. Both ages are under 60, so the
  right move was to answer.
- **Fields:** all right in 46 of 50. The other three leave `home_loan_purchase` empty when the message only
  says "self-occupied home loan"; the label assumes a purchase. The answer is unchanged in all three.
- **Contradictions noticed:** 7 of 8. **Answers matching the gold answer:** 97.5%.
- **Determinism:** 4 of 5 descriptions gave the same extraction in all 10 repeats; the Hinglish one (`h06`)
  ("Salary 8 lakh hai yaar, 25 saal ka hoon, kuch bhi deduction nahi") gave 5 different ones. They differed
  only in whether unmentioned deductions were 0 or empty; salary and age were the same, and all 5 led to the
  same answer, because the decision reruns the engine over whatever is left unknown.
- **Two bugs the live run found:** Gemini sometimes returns amounts as words
  ("1.5 lakh a month"), which crashed the parser until `to_amount()`; and an ambiguous prompt line made
  Gemini cap every age at 60, which gave an 81-year-old the wrong answer until it was reworded.

## 4. The FY 2025-26 change

The new-regime slabs became 4/8/12/16/20/24 lakh at 5–30%. The 87A rebate rose to ₹60,000 for income up to ₹12 lakh, with marginal relief. The old regime is unchanged.

| | (a) Rules | (b) LLM at query time | (c) LLM-compiled |
|---|---|---|---|
| What had to change | New config `fy2025_26.yaml`: 16 non-comment lines differ. Engine code: 0 lines. | The law text given to the prompt. | Recompile from the new law text, then review the diff. |
| Verification | 230 cases vs oracle; 18 people on the official calculator (FY 2025-26 / AY 2026-27). | 22-case subset vs oracle: 14/22 exact. | Schema check, review diff, then 230 cases vs oracle: 230/230. |
| What broke | (1) The case generator hard-coded FY 2024-25 slab edges, so it had to become FY-aware. Changing its edge list renumbered the FY 2024-25 case ids that `official_raw.csv` points to, and the official-agreement test failed until the old list was restored. (2) See silent failure below. | Nothing to change but the law text, and it still broke: 3 of its 4 new-slab and rebate cases were wrong, and 1 of 2 surcharge cases. | Nothing in the code. The compile took 7–13 s and cost about $0.01. |
| Silent failure found | `compute()` and the parser's `respond()` defaulted to FY 2024-25. A caller that forgot the year got the old slabs with no error. The year is now required, and a config whose `fy` field doesn't match the requested year is refused (regression test `test_year_is_required_and_checked`). | A wrong answer looks exactly like a right one: same format, line items, clause ids, a confident recommendation. Only the oracle shows it. | None found. The one diff (no "New Delhi" alias in the metro list) has no effect, because the engine does not read that list. The tests could not show the difference; the diff did. |

**How long it took:** the change was not stopwatch-timed. For (a) the edit is small, and nearly all the effort was verification (18 more people on the official calculator). For (c) the compile itself took 7–13 s per run; the time that matters is reviewing its diff (one line here, a metro-list alias with no effect on tax).

## 5. Final design (recommendation)

**Compute with rules. Use the LLM at the edges, where language is.**

1. **Computation:** the config-driven rules engine (a).
   - Tax is a pure function of a few numbers and a published law, and the user needs the exact rupee, every time, with a reason for each line.
   - (a) gives that at about 0.25 ms and ₹0 per request, and a law change is a reviewed config diff.
   - An LLM computing tax at query time (b) was exactly right only 55–64% of the time, gave different answers to the same question, took about 7 s and cost about ₹0.5 per request. A tax answer that is wrong 1 time in 50 is not usable; this was wrong about 2 times in 5.
2. **Input:** the LLM parser.
   - People describe their situation in mixed language ("Meri salary 18 LPA hai, rent 35k Bangalore mein").
   - Extraction is what LLMs are good at, and a wrong extraction is visible because each field comes with its evidence.
   - The ask-or-answer decision is deterministic and reruns the engine, so the LLM never decides whether an ambiguity matters.
3. **Authoring:** the LLM compiler (c), as a drafting aid only.
   - When the Finance Act changes, the LLM drafts the config from the new text. The schema rejects malformed output, the diff against the last reviewed config shows exactly what changed, and a human approves it.
   - The engine never runs an unreviewed compiled config. That is a policy, not something these results forced: here the unreviewed configs passed all 230 cases with no tax error. But the cases only cover what someone thought to test, and a diff shows every change, so a person still approves it.
4. **Traceability:** every tax line carries a clause id. `RegimeResult.verify()` checks that the lines add up, and the explanation names the clauses, so an answer can be audited line by line.
5. **Where it fails:**
   - Anything outside scope: capital gains, business income, other heads of income, relief under s.89, and the many smaller deductions not modelled.
   - The parser cannot answer those. It should say so rather than guess.
