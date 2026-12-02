# Rate-window split (roadmap J): regression report, step 2

Status: J1-J6 code-complete and merged behind `BILLIARD_SPLIT_RATE_WINDOWS` (default `false`).
**Not activated. No deployment configuration was changed.** Activation needs explicit approval after the
production-copy run below has been done by the owner of the data.

## 1. Code-review map (`git diff a0e313e..origin/main`, 8 source files, +245/-17; no model or migration file touched)

| Area | Change |
|---|---|
| `config.py` | `SPLIT_RATE_WINDOWS` (env, default false) |
| `utils/billing.py` | `round_fee(fee, unit)` extracted (`_round_fee` delegates, same result); new pure `calculate_fee_segments`. `calculate_fee` / `billable_minutes` untouched |
| `services/billing_service.py` | `snapshot_windows` (what Start freezes), `cut_segments`, `split_fee`, **`session_fee(session, end)`** (single fee function), `preview_fee` returns `segments`/`rounding` |
| `services/session_lifecycle.py` | Start records `pricing_snapshot["windows"]` only if flag on and no package; Stop calls `session_fee` and freezes `segments`/`segments_rounding`; `_set_package` drops them |
| `services/table_service.py` | live board uses the same `session_fee` |
| `services/session_service.py` | `build_bill` adds `table_segments`, `table_fee_rounding` |
| `schemas/` | `RateSegmentOut`; optional fields on `PricingQuoteOut`, `BillResponse` (and `PayResponse`, which extends it) |

`session_fee` splits only when the session has frozen windows, no package, and every piece is `per_minute`.
In every other case it runs the old path verbatim: `billable_minutes` then `table_fee(session, minutes)`.

## 2. Flag-off equals the previous implementation
* `table_fee`, `calculate_fee`, `billable_minutes` and rule selection are unchanged in the diff.
* Differential run: the pre-J tree (a0e313e) and the new tree, flag off, over the same database, via
  `verify_billiard_split.py dump` + `compare`: every bill, stored total, live total, board row and 1,512 price quotes
  identical (0 differences). The compare step was mutation-checked (a changed amount is reported).
* Dataset (synthetic, created by the OLD code; see section 6): 43 sessions in 2 clubs: per_minute 26, block 6,
  hourly 4, minimum_hour 4, rounded_hour 3; 9 package sessions, 5 sessions with overtime,
  6 with discounts, 2 billing-review resolutions, 2 cancelled, 4 active, 19 marked paid, 3 with no pricing snapshot.
* Flag ON over the same data: the existing sessions, stored totals, live totals and board are still identical (nothing
  is frozen on them); only quotes for NEW sessions differ (96 of 1,512 quote cells touch a Night window).

## 3. No migration or backfill
`Base.metadata` is identical between the trees (72 tables, every column type/nullability/default). Windows and segments
live inside the existing `pricing_snapshot` JSON column and exist only on sessions started with the flag on.
The new code reads and bills an old-code database (section 2). Rows without `windows` follow the old path forever.

## 4. API compatibility
OpenAPI old vs new: the same 38 paths. Added only: schema `RateSegmentOut`; optional, nullable (`null` default),
non-required properties `table_segments`, `table_fee_rounding` (on `BillResponse` and `PayResponse`) and `segments`,
`rounding` (on `PricingQuoteOut`). No property removed or changed, `required` lists unchanged.
Risk to know: the new keys are always present (as `null` with the flag off). A client that rejects unknown keys
(strict zod / `additionalProperties: false`) must be regenerated first; tolerant clients and generated types need
nothing (the generated fields are optional).

## 5. Half-open boundary (Night 22:00-02:00, `[start, end)`)
Tests in `test_rate_window_split.py`: start at 01:59:59 (1 s Night piece, then Standard), 02:00:00 and 02:00:01
(Standard only); stop at 01:59:59 and 02:00:00 (Night only), stop at 02:00:01 (60 Night + 1 Standard minute, 41,000).
A mutant that removes the half-open start nudge is caught. Documented: with the flag OFF a session starting exactly
at 02:00:00 still gets Night (old inclusive end); this is existing behaviour and is kept.

## 6. Production-copy verification (to run by the data owner)
No production copy exists in the sandbox, so the numbers above come from a synthetic database seeded by the old code.
Run on a COPY (never the live DB), flag unset/false:

    python verify_billiard_split.py check --confirm-copy --report check.json
    # optional, differential: run `dump` in a checkout of a0e313e and in main, same copy and --now, then compare
    python verify_billiard_split.py dump --confirm-copy --now 2026-12-02T03:00:00+00:00 --out new.json
    python verify_billiard_split.py compare old.json new.json

The tool refuses to run without `--confirm-copy`, is read-only (`PRAGMA query_only` / `SET TRANSACTION READ ONLY`),
rolls back, and prints ids/categories/amounts only. Pass criteria: 0 failures from `check`, 0 differences from `compare`;
"pre-existing drift" lines are informational (stored totals that differ from a recomputation were already so before J).

## 7. Result of the production-copy run (2026-12-02, run by the data owner on a copy of the real database)
Flag `BILLIARD_SPLIT_RATE_WINDOWS` = false. Backend: SQLite. No deployment configuration changed.

| Check | Result |
|---|---|
| `check`: new `session_fee` vs previous calculation | 88 of 88 sessions match, 0 failures |
| Pre-existing drift (stored totals vs recomputation) | none |
| Schema | nothing missing: no migration or backfill needed |
| `compare`: previous release (pre-J) vs new code, flag off | **0 differences** |
| Sessions compared | 88 (85 completed, 3 active), of which 59 already paid |
| Live board rows | 3, identical |
| Price quotes | 1,372, identical |

Coverage of that copy: per_minute 23, hourly 59, block 6; 2 package sessions, 1 with overtime, 4 with discounts.
It has no minimum_hour, rounded_hour or billing-review-resolution sessions; those, and more package/overtime
cases, are covered by the synthetic run in section 2 (0 differences). The split path is not exercised on existing
data because the flag is off; it is covered by the split tests and the half-open boundary tests.

Step 2 passed. The owner approved activation on 2026-12-02 (section 8).

## 8. Activation (2026-12-02)
`BILLIARD_SPLIT_RATE_WINDOWS=true` is set in `render.yaml` (the code default stays `false`). Only sessions started after the deploy are split; running and past sessions keep their frozen price. Rollback: set it to `false` (new sessions stop being split; sessions already split keep their frozen bill).
