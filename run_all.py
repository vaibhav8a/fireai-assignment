"""Reproduce every number in RESULTS_A.md and RESULTS_B.md with one command.

    python run_all.py            # replay recorded LLM calls from llm_cache/ (no key needed)
    LLM_MODE=live python run_all.py   # make fresh Gemini calls (needs GEMINI_API_KEY in .env)

Steps (each is also runnable on its own):
  A1  python -m pytest -q tests            engine vs oracle, official-calculator agreement, invariants
  A2  python -m project_a.official 2024-25 / 2025-26
  A3  python -m project_a.measure  2024-25 / 2025-26
  B1  python -m project_b.profile          (python -m project_b.fetch re-downloads the sample)
  B2  python -m project_b.measure          injects dev + held-out batches and scores every family
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STEPS = [
    ("A1 tests", [sys.executable, "-m", "pytest", "-q", "tests"]),
    ("A2 official calculator FY 2024-25", [sys.executable, "-m", "project_a.official", "2024-25"]),
    ("A2 official calculator FY 2025-26", [sys.executable, "-m", "project_a.official", "2025-26"]),
    ("A3 measure FY 2024-25", [sys.executable, "-m", "project_a.measure", "2024-25"]),
    ("A3 measure FY 2025-26", [sys.executable, "-m", "project_a.measure", "2025-26"]),
    ("B1 profile", [sys.executable, "-m", "project_b.profile"]),
    ("B2 measure", [sys.executable, "-m", "project_b.measure"]),
]


def main() -> int:
    os.environ.setdefault("LLM_MODE", "replay")
    os.environ.setdefault("PYTHONWARNINGS", "ignore")
    if not any((ROOT / "project_b/data/raw").glob("sample_2023_*.parquet")):
        STEPS.insert(5, ("B0 fetch NYC 311 sample", [sys.executable, "-m", "project_b.fetch"]))
    failed = []
    for name, cmd in STEPS:
        t0 = time.time()
        print(f"\n=== {name}: {' '.join(cmd[1:])}", flush=True)
        r = subprocess.run(cmd, cwd=ROOT)
        print(f"=== {name}: {'ok' if r.returncode == 0 else 'FAILED'} in {time.time() - t0:.0f} s", flush=True)
        if r.returncode:
            failed.append(name)
    print("\nReports: project_a/reports/metrics_fy*.md, project_b/reports/metrics.md, project_b/reports/profile.md")
    print("All steps passed." if not failed else f"Failed: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
