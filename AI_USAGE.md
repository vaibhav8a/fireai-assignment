# AI usage

## Tools

| Tool | Used for |
|---|---|
| Claude Code (Anthropic) | Wrote most of the code, tests and write-ups, ran the measurements, and entered the test people into the official e-Filing calculator through the browser. |
| Gemini 3.5 Flash-Lite (free tier) | The model being tested: computing tax at query time (b), compiling the law into a config (c), reading plain-language descriptions, and the LLM checks in Project B. Every call is saved in `llm_cache/`. |

## One place the AI was wrong, and how it was caught

**The mistake.** The AI-written near-duplicate check turned timestamps into minutes by assuming pandas stores
them in nanoseconds. In pandas 3 the default is microseconds, so the 30-minute window became about 3 weeks. The
hybrid's false-alarm rate went from 0.53% to about 7.5%, with no error message. `requirements.txt` was also
missing `pyarrow`, so Project B crashed on a new machine.

**How it was caught.** Everything passed on the development machine, which had older versions installed. Before
submitting, the repo was cloned into a clean environment and run from scratch. Project B crashed, and once
`pyarrow` was added its numbers did not match the reports. Changing one library at a time showed pandas was the cause.

**The fix.** The code now converts to nanoseconds explicitly, and `requirements.txt` includes `pyarrow` and keeps
pandas below version 3. A second clean install reproduced the reported accuracy and detection numbers.

## How AI output was checked

- **Tax engine:** against a separately written second implementation (230 cases a year) and the official calculator (71 people).
- **Detectors:** on a held-out batch with different wording and formats, written after the detectors were frozen.
