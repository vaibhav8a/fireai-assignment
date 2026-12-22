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

(Work in progress: the one-command runner is added in a later commit.)
