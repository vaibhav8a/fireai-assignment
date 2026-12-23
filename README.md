# Rules vs LLMs: FireAI take-home

Two systems, each built three ways and measured, to decide where a deterministic
rule is the right tool, where an LLM earns its cost, and where the answer is both.

- `project_a/`: income-tax engine for salaried individuals (FY 2024-25, then FY 2025-26)
- `project_b/`: data-quality layer for NYC 311 service requests (2023)
- `common/llm.py`: Gemini client with a replayable cache (`llm_cache/`) so every number reproduces without an API key

Write-ups: `RESULTS_A.md`, `RESULTS_B.md`, `DECISION_MATRIX.md`, `AI_USAGE.md`.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# optional, only needed to make new LLM calls (recorded calls replay without it)
echo 'GEMINI_API_KEY=...' > .env
```

## Reproduce every number

```bash
python run_all.py                     # replays recorded Gemini calls from llm_cache/; calls Gemini only for misses, and only if a key is set
LLM_MODE=offline python run_all.py    # never calls Gemini: proves every number comes from the recorded calls
LLM_MODE=live python run_all.py       # re-calls Gemini for everything and overwrites llm_cache/ (needs GEMINI_API_KEY)
```

`run_all.py` runs the Project A tests (engine vs oracle, official-calculator agreement), the official
comparison and measurements for FY 2024-25 and FY 2025-26, then the Project B profile and measurement.
Reports land in `project_a/reports/` and `project_b/reports/`. About 2 minutes without new LLM calls.

LLM run size (environment variables, defaults in brackets):
`GEMINI_MODEL` [gemini-3.5-flash-lite], `A_LLM_CASES` [44], `A_LLM_CASES_2025_26` [22], `A_DET_CASES` [5],
`A_COMPILES` [3], `B_LLM_PER_TYPE` [20], `B_LLM_CLEAN` [260], `LLM_MIN_GAP_S` [4.2 s between request starts, for the
free tier's 15 requests/minute].

The recorded run (`llm_cache/`) is 283 Gemini calls, made on 23 Dec 2026 with Gemini 3.5 Flash-Lite on the free tier.
A fresh live run needs most of a day's free quota (500 requests) and takes about an hour.

## Layout

| Path | What |
|---|---|
| `project_a/law/` | FY 2024-25 and FY 2025-26 law as YAML with clause ids, plus its JSON Schema |
| `project_a/engine.py` | (a) rules engine with line-by-line clause trace |
| `project_a/llm_variants.py` | (b) LLM at query time, (c) LLM-compiled config + review diff |
| `project_a/parser.py` | plain-language extraction (LLM) + deterministic ask-or-answer policy |
| `project_a/cases.py`, `tests/` | 230-case suite, independent oracle, invariants, official-calculator agreement |
| `project_a/official.py`, `project_a/data/official_raw*.csv` | 124 runs of the official e-Filing calculator |
| `project_b/fetch.py`, `project_b/profile.py` | NYC 311 2023 sample + full-year aggregates, profile and real defects |
| `project_b/inject.py` | the 12 problem types, dev and held-out variants, with labels |
| `project_b/detect_rules.py`, `detect_stats.py`, `detect_llm.py` | the three detector families |
| `project_b/hybrid.py`, `project_b/measure.py` | hybrid pipeline and the scoring harness |
