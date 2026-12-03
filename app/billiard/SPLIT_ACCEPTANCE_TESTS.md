# Rate-window split (roadmap J): acceptance test record

Manual acceptance run by the owner on 2026-12-03 against a local server with `BILLIARD_SPLIT_RATE_WINDOWS=true`
(set in `.env`; production sets it in `render.yaml`, activated 2026-12-02). This complements the automated
tests (71 split tests, the production-copy regression in `SPLIT_REGRESSION_REPORT.md`).
Legend: **PASS** = matches the expected value, **NOT RUN** = no result reported yet (not a pass).

## 1. Setup

| Item | Value |
|---|---|
| Test table | id 8, `ZZ-TEST-SPLIT`, own rate 60,000/h, per_minute |
| Fee rounding unit | 1,000 (derived from test B4: 59,666.67 became 60,000, `rounding` 333.33) |
| Local flag | first run had the flag OFF (`segments` and `rounding` were null); fixed by adding it to `.env` and restarting |

Rules in force (all the club's active rules, plus the three test rules, all test rules on table 8 only):

| id | Name | Type | Rate | Days | Window | Priority | Table |
|---|---|---|---|---|---|---|---|
| 7 | ZZ Night (test) | per_minute | 40,000/h | all | 22:00 to 02:00 | 5 | 8 |
| 8 | ZZ Base (test) | per_minute | 60,000/h | all | all day | 4 | 8 |
| 9 | ZZ Live (test) | per_minute | 30,000/h | all | a short window opening 09:56 | 6 | 8 |
| 2 | Happy hour everyday | per_minute | 30,000/h | wed,thu | 13:00 to 16:00 | 3 | all |
| 5 | Normal hourly | hourly | 70,000/h | all | 09:00 to 21:00 | 2 | all |
| 6 | Extra hour | block 60 min | 140,000 | all | 22:00 to 12:00 | 2 | all |
| 3 | Time Block 60m | block 30 min | 60,000 | sun | 09:00 to 12:00 | 0 | 1 |
| 4 | Minimum Charged | minimum_hour 60 min | 40,000/h | all | 09:00 to 21:00 | 0 | all |

Why ZZ Base exists: rule 6 (global, 22:00 to 12:00) wins on table 8 after 02:00, and a session that touches a
non-per_minute piece is billed as one rule (policy P1/P2). ZZ Base (priority 4) makes table 8 per-minute at every
hour so the split can be tested. Rules 7, 8 and 9 are removed after the run.

## 2. Quote tests on table 8 (`GET /billiard/pricing-rules/quote?table_id=8&minutes=N&at=...`, 2026-12-03 is a Thursday)

| # | `at` (club time) | min | Expected | Actual | Result |
|---|---|---|---|---|---|
| F0 | 22:30 | 30 | (flag off) old path | fee 20,000, `segments` null, `rounding` null | detected flag OFF, then fixed |
| B1 | 22:30 | 30 | one Night segment, 20,000 | 1 segment ZZ Night, 20,000, rounding 0 | PASS |
| B2 | 21:30 | 60 | ZZ Base 30 min 30,000 + Night 30 min 20,000 = 50,000 | exactly that, boundary at 22:00 | PASS |
| B3 | 01:30 | 60 | Night 20,000 + ZZ Base 30,000 = 50,000 | exactly that, boundary at 02:00 | PASS |
| B4 | 01:59:59 | 60 | Night piece of 1 second billed as 1 min, then 59 min ZZ Base | 1 min 666.67 + 59 min 59,000 = 59,666.67, rounded once to 60,000; `rounding` 333.33 | PASS |
| B5 | 02:00:00 | 30 | ZZ Base only, 30,000 (start at the excluded end) | 1 segment ZZ Base, 30,000 | PASS |
| B5b | 02:00:01 | 30 | ZZ Base only, 30,000 | 1 segment ZZ Base, 30,000 | PASS |
| B6 | 09:00 | 60 | one ZZ Base segment, 60,000 | one segment, 60,000 | PASS |
| B7a | 01:00 | 60 | Night only, 40,000 (ends exactly at 02:00) | 1 segment Night, 40,000 | PASS |
| B7b | 01:00 | 61 | Night 60 min 40,000 + ZZ Base 1 min 1,000 = 41,000 | exactly that | PASS |

Half-open boundary (review item 5): a window includes its start and excludes its end. Starting at 01:59:59 gives a
Night piece; starting at 02:00:00 or 02:00:01 gives none; ending at 02:00:00 gives no Standard piece; ending at
02:00:01 gives one Standard minute. All confirmed live (B4, B5, B5b, B7a, B7b).

### 2a. First run without ZZ Base (fallback observed on the real rules)

Before ZZ Base existed, the same times returned the old single-rule fee, `segments` null (the policy working as designed):

| `at` | min | Observed | Why |
|---|---|---|---|
| 01:30 | 60 | 40,000, rule ZZ Night | Night then Extra hour (block): mixed, whole session at the start rule |
| 01:59:59 | 60 | 40,000, rule ZZ Night | same |
| 02:00:00 | 30 | 140,000, rule Extra hour | starts in a block rule: one 60-minute block |
| 09:00 | 60 | 140,000, rule Extra hour | rules 5 and 6 tie at priority 2 and the newer rule 6 wins (see section 6) |

## 3. Real session on table 8 (session 90)

| Item | Value |
|---|---|
| Start / Stop (UTC) | 02:50:52.9 / 02:56:59.5 (09:50 / 09:56 club time) |
| Duration billed | 7 minutes (6 min 6.6 s, rounded up once) |
| Live board before the window | 3 min 3,000; 5 min 5,000 (1,000 per minute, ZZ Base) |
| `table_segments` | ZZ Base 6 min 6,000.00; ZZ Live 1 min at 30,000/h 500.00 (boundary 02:56:00Z) |
| `table_fee_rounding`, `total_table_fee`, `grand_total` | 500.00, 7,000.00, 7,000.00 |

| # | Check | Result |
|---|---|---|
| C1 | Stop total equals the sum of the segments after one rounding (6,500 to 7,000) | PASS |
| C2 | A rule that exists when the session starts is frozen in it (ZZ Live was applied) | PASS |
| C3 | Edit the ZZ Live rate after Stop, reload the bill: nothing changes (segments, totals identical) | PASS (the new rate that was typed was not recorded) |
| C4 | Live board total equals the Stop total just before Stop | NOT RUN (only the pre-window readings 3,000 and 5,000 were captured) |
| C5 | Rule created after a session started is ignored by it | not exercised: ZZ Live existed before Start |

## 4. Fallback tests on a table with no ZZ rules (table 5, "Table 4"; quotes write nothing)

| # | Request | Expected | Actual | Result |
|---|---|---|---|---|
| D1 | `table_id=5&minutes=90&at=2026-12-03T20:30:00` (hourly then per-minute) | start rule Normal hourly, 70,000 x 2 started hours = 140,000, `segments` null | rule 5 Normal hourly, fee 140,000.00, `segments` null, `rounding` null | PASS |
| D2 | `table_id=5&minutes=90&at=2026-12-03T22:30:00` (all block) | Extra hour, 140,000 x 2 blocks = 280,000, `segments` null | rule 6 Extra hour, fee 280,000.00, `segments` null | PASS |
| D3 | D1 plus `&package_id=1` ("2 hours + 1 coca", 120,000, 120 min) | package price only, overtime 0, `segments` null | package 1, fee 120,000.00, `overtime_minutes` 0, `segments` null | PASS |

Packages never split, and a session touching a non-per-minute piece is billed exactly as before the feature.

## 5. Cases not run, or run differently

| Case | Status |
|---|---|
| Discount on a split session (100% on session 90) | NOT RUN: the owner paid session 90 instead. Covered by the automated tests, not live |
| Existing paid historical bill unchanged | NOT RUN in the manual pass; covered by the production-copy run (59 paid of 88 sessions, 0 differences) |
| Live board total equals Stop total (C4) | NOT RUN live; covered by the automated test `live total equals Stop total` |
| Frontend: bill and quote screens with `table_segments` null and filled; generated types | NOT RUN |
| Cleanup: deactivate rules 7, 8, 9 and the test table | PENDING |
| Session 90 was paid by the owner: that payment is a real record in the cash and shift reports for the test table | note for reconciliation; a manager can void it with a reason if it was not real money |

## 6. Observations on the club's own rules (not caused by this feature, no change made)

1. Rules 5 (Normal hourly, 09:00 to 21:00) and 6 (Extra hour, 22:00 to 12:00) overlap from 09:00 to 12:00 at the same
   priority, so the newer rule 6 wins: a 60-minute session at 09:00 costs 140,000, not 70,000. Check whether rule 6's
   end time of 12:00 is intended.
2. Rule 2 is named "everyday" but runs only wednesday and thursday.
3. With the current rules (hourly, block and minimum-hour windows), most boundary crossings contain a non-per-minute
   piece and use the old fee. The split applies only when every piece is per-minute.
4. During testing table 4 (session 89) was found open for 11 hours (1,680,000 at the block rate). It was dealt with
   from the POS.

## 7. How to repeat

Quote: `GET /billiard/pricing-rules/quote?table_id=<id>&minutes=<n>&at=<club local time>` (add `&package_id=` for a
package). Real session: `POST /tables/{id}/start`, watch `GET /tables/active`, `POST /sessions/{id}/stop`, then
`GET /sessions/{id}`. Roll back by setting `BILLIARD_SPLIT_RATE_WINDOWS=false` and restarting.
