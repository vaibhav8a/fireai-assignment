# Project B: what changed while building, and why

Kept so the final numbers can be read against the first attempts.

1. **Sample bias.** The first sample took the first 600 rows of each day ordered by `unique_key`.
   61% of those rows were created between 00:00 and 02:00 and 73% were NYPD (43% in the full year).
   Replaced by a key-suffix sample (keys ending 07/21/35/48/62/79/93, about 7%): agency shares now match
   the full-year server profile to 0.1 point and 6% of rows fall between 00:00 and 02:00.
2. **Rule phrases written from intuition were wrong for this data.** "still open" appears on 2,751
   Jan-Sep rows, 98.9% of them Closed: HPD's closing template lists violations that remain open. "will be
   scheduled" (699 rows) is also a closed-request template. Rules now back-test every phrase on history
   and drop any with more than 5% wrong-status rows. Rule false alarms on the clean batch fell from about
   2,000 rows to 113.
3. **Agency phone numbers are not PII.** 643 clean rows contained phone numbers or emails, all of them
   public agency contacts in templates (e.g. DOHMH's (212) 639-9675). Contacts seen 3+ times in history
   are allow-listed.
4. **Marble Hill.** ZIP 10463 is a Bronx ZIP, but Marble Hill is legally Manhattan; history has it 20+
   times. Static ZIP rules now accept pairs that history shows 20+ times.
5. **IsolationForest missed every lat/lon swap (0/150).** Out-of-range points fall in the outermost
   leaves and score like ordinary edge points. Replaced by a density grid from 2023 coordinates.
6. **Text classifier missed contradictions (2/150).** With 98.5% Closed in training, novel text was
   always predicted Closed. Now: exact-template statistics for known text, a class-balanced classifier
   only for unseen text.
7. **Held-out variant.** After 1-6, a second injection variant was written with different phrasings, PII
   formats, a different date format and different near-duplicate edits (street-suffix abbreviations,
   added unit numbers), to measure how much of the dev score came from tuning to my own templates.
