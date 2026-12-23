# AI usage

> Draft for Vaibhav to review and edit before submission: it describes how the work was done and must
> match what Vaibhav will say in the interview.

## Tools

| Tool | Used for |
|---|---|
| Claude Code (Anthropic, Claude Opus 5.5) | Pair programmer: wrote most of the code, tests and write-ups under my direction; drove the official e-Filing calculator in Chrome to record the 124 official runs; ran every measurement. |
| Gemini 3.5 Flash-Lite (Google AI Studio, free tier: 500 requests/day, 15/minute) | The system under test: query-time tax computation (b), law-to-config compilation (c), plain-language extraction, and the Project B LLM detectors. Every call is recorded in `llm_cache/` and replays without a key. |

Nothing was taken from other candidates' work. Law values come from incometax.gov.in pages (saved under
`project_a/law_text/sources/`) and the official calculator; data comes from NYC Open Data.

## How AI output was checked

- **Tax engine:** an independent oracle (exact fractions, written separately) on 230 cases, plus the
  official calculator on 71 people. Neither the engine nor the oracle was trusted alone.
- **Detectors:** the held-out injection variant was written after the detectors were frozen, with
  different phrasings and formats, so a detector that only matched its own author's templates shows it.
- **Every claim in the write-ups** points to a file that `python run_all.py` regenerates.

## Where the AI was wrong, and how it was caught

1. **It recorded numbers it had not observed.** When re-running over-cap cases on the official
   calculator, the AI filled the cess column for 7 rows with values it computed rather than read off the
   screen. Caught by comparing the CSV against the run log; the values were blanked and a comment in
   `official_raw.csv` says why. Lesson: data files record what was observed, nothing else.
2. **It mislabelled a test description.** Description `i02` was labelled "answer" using hand arithmetic
   that was wrong: the missing HRA details did change the regime choice. Caught when the ask-or-answer
   policy, run on gold extractions, disagreed with the label; the policy was right. `i02` was rewritten so
   the missing details genuinely decide the outcome.
3. **Its rule phrases did not fit the data.** The first status-contradiction rules used "still open" as
   an open signal. Back-testing on Jan-Sep history showed 98.9% of 2,751 such rows are Closed (HPD's closing
   template). Every phrase is now back-tested before use.
4. **It picked an ML model that could not do the job.** IsolationForest caught 0 of 150 lat/lon swaps
   (out-of-range points score like edge points). Caught by the per-type detection table; replaced by a
   density grid.
5. **It drew a biased sample.** "First 600 rows per day" put 61% of rows between midnight and 2 a.m.
   Caught by comparing the sample with full-year server aggregates; replaced by a key-suffix sample.
6. **It left a silent default in the engine.** `compute()` defaulted to FY 2024-25, so after the law
   change a caller that forgot the year got the old slabs. Caught while auditing callers for the FY 2025-26
   write-up; the year is now required and checked against the config.
7. **Its knowledge of the API was out of date.** The Gemini client was first written from the AI's
   training knowledge: Gemini 2.5 Flash at temperature 0. The project's AI Studio rate-limit page showed
   that most free-tier text models allow only 20 requests a day (too few for ~340 measured calls), and
   Google's current docs say Gemini 3.x models no longer accept a temperature at all. Switched to Gemini
   3.5 Flash-Lite (500 requests/day) and stopped sending temperature, so determinism is measured, not set.
8. **Its code trusted the model's output shape.** The parser passed Gemini's values straight to the
   engine. On description `c01` ("12 lakh per year, I mean 1.5 lakh a month") Gemini correctly reported
   a conflict but gave the two salaries as text, and the run crashed. Caught by the live run; fixed with
   `to_amount()` (lakh, crore, LPA, per month), which turns anything unreadable into "unknown" so the
   policy asks. Tests: `tests/test_parser_amounts.py`.
9. **It wrote an ambiguous prompt.** The parser prompt said "if they turn 60 before that date, age is
   60". Gemini read it as "anyone 60 or over is 60", so an 81-year-old lost the over-80 exemption and got
   a wrong answer. Caught by reading the parser's field errors after the first full run (all age errors
   were exactly 60). The first fix overcorrected ("age exactly as stated"), which broke `n01`, someone who
   is 59 but turns 60 in February and so is a senior citizen for the year. The final wording asks for the
   person's own age on 31 March, counting a birthday before it; the parser was re-run on all 50.

## What I did myself

*(Vaibhav: fill in honestly: e.g. reviewed each stage before it was committed, chose the final design,
checked the official-calculator runs, and can explain and change every module live.)*
