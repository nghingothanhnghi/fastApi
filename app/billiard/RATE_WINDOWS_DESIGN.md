# Item J0: Split bills across rate windows (design spike, for sign-off)

**Status: approved, implemented, regression-verified and ACTIVATED on 2026-12-02 by the owner's explicit approval (`BILLIARD_SPLIT_RATE_WINDOWS=true` in `render.yaml`; the code default stays `false`).** The mode is optional and OFF by default
(`BILLIARD_SPLIT_RATE_WINDOWS=false`). Approve the examples and the policies in section 5, then J1 to J6 are built.
All amounts below were computed with the real `calculate_fee` code, not by hand.

## 1. The problem

Today one rule is chosen at Start. A session that starts at 20:30 and ends at 23:15 is billed all at the 20:30 rate,
even though a night window starts at 22:00 (`billing_service` header comment). Split mode would bill each part of the
session at the rate of the window it was played in.

## 2. Rules used in the examples (club-local time)

| Rule | Type | Rate | Window |
|------|------|------|--------|
| Standard (the table's own rate) | `per_minute` | 60,000 / h (1,000 per minute) | any time |
| Night | `per_minute` | 40,000 / h (about 666.67 per minute) | 22:00 to 02:00, every day |

`FEE_ROUNDING_UNIT` is 1 unless stated.

## 3. How a session would be cut

1. Collect every window boundary (each rule's start and end time, and midnight for day-of-week rules) in club-local
   time between Start and Stop. Between two boundaries the winning rule cannot change.
2. For each piece, pick the winner with the same selection as today (highest priority, then table-specific, then newest).
   Windows are **half-open** `[start, end)` here, so 02:00:00 already belongs to the next window. The overnight and
   previous-day-after-midnight rule of `_matches` is reused unchanged. Adjacent pieces won by the same rule are merged.
3. **Minutes are rounded up once on the whole session**, exactly as today (`ceil(total seconds / 60)`), then shared
   out: piece minutes = `ceil(cumulative seconds)` minus the previous cumulative value. A partial minute that straddles a
   boundary goes to the earlier piece. The pieces always add up to today's total minutes.
4. Each piece costs `rate x minutes / 60`, **unrounded**. The pieces are added, then `FEE_ROUNDING_UNIT` is applied
   **once** to the sum. The bill shows a `rounding` line for the difference.

## 4. The four worked examples

### Example 1. Entirely inside one window: nothing changes

| Session | Pieces | Split mode | Today |
|---------|--------|-----------|-------|
| 22:30 to 23:30 (60 min) | 22:30 to 23:30 Night, 60 min | 40,000 | 40,000 |
| 19:00 to 20:00 (60 min) | 19:00 to 20:00 Standard, 60 min | 60,000 | 60,000 |

One piece, same result as today to the cent. The bill shows one segment line.

### Example 2. Crossing a normal/night boundary

Session 20:30 to 23:15 (165 min).

| Piece | Minutes | Rate | Amount |
|-------|---------|------|--------|
| 20:30 to 22:00 Standard | 90 | 1,000 / min | 90,000 |
| 22:00 to 23:15 Night | 75 | 666.67 / min | 50,000 |
| **Table fee** | 165 | | **140,000** |

Today: 165,000 (all at the start rate).

### Example 3. Two boundaries, including an overnight window

Session 20:30 to 02:30 (360 min). The Night window 22:00 to 02:00 runs past midnight.

| Piece | Minutes | Rate | Amount |
|-------|---------|------|--------|
| 20:30 to 22:00 Standard | 90 | 1,000 / min | 90,000 |
| 22:00 to 02:00 Night (over midnight) | 240 | 666.67 / min | 160,000 |
| 02:00 to 02:30 Standard | 30 | 1,000 / min | 30,000 |
| **Table fee** | 360 | | **280,000** |

Today: 360,000.

**3b. Prices can also go UP.** Session 01:00 to 03:00 (120 min): 60 min Night (40,000) plus 60 min Standard (60,000) =
**100,000**. Today it is 80,000, because it started inside the Night window and kept that rate for the whole session.
Split mode is symmetric: leaving a cheap window costs more than today. The club must accept this before enabling it.

If the Night rule has `days_of_week = "fri,sat"`, the hours after midnight belong to the previous day's window, as
`_matches` already does (Saturday 01:00 is part of Friday's night).

### Example 4. Crossing a boundary with `block` or `minimum_hour`

This is where "rounded up" becomes a business choice. Three ways to do it, for Standard and Night rules of the same type.

**Block (30-minute blocks: Standard 30,000 per block, Night 20,000 per block)**

| Session | Today | (a) No split for this type | (b) Each piece rounds up on its own | (c) Each block is priced where it starts |
|---------|-------|-----------------------------|--------------------------------------|-------------------------------------------|
| 21:50 to 22:20 (30 min) | 30,000 | 30,000 | **50,000** (two blocks for 30 minutes) | 30,000 |
| 21:50 to 22:50 (60 min) | 60,000 | 60,000 | **70,000** | 50,000 (30,000 + 20,000) |

**Minimum hour (min 60 min: Standard 60,000, Night 40,000)**

| Session | Today | (a) No split for this type | (b) Floor on each piece | (c) Pieces prorated, one minimum charge on the whole session |
|---------|-------|-----------------------------|--------------------------|----------------------------------------------------------------|
| 21:50 to 22:20 (30 min) | 60,000 | 60,000 | **100,000** | 60,000 (pieces 23,333, raised to the 60,000 minimum) |
| 21:50 to 23:20 (90 min) | 90,000 | 90,000 | **113,333** | 63,333 (10 min Standard 10,000 + 80 min Night 53,333) |

**(b) is rejected**: it bills two blocks or two minimum hours for a 30-minute game. **(a)** keeps today's behaviour for
these types. **(c)** is fairer but is a second billing algorithm for each type.

### Rounding and minimum, with numbers

* **Rounding once.** Standard 63,000 / h, Night 42,000 / h, `FEE_ROUNDING_UNIT = 1000`, session 21:50 to 22:15:
  10 min Standard = 10,500.00 and 15 min Night = 10,500.00, sum 21,000, rounded **once** = **21,000**. Rounding each piece
  first would give 11,000 + 11,000 = **22,000** (1,000 more than the exact price). Today's single-rate result is 26,000.
* **`BILLIARD_MIN_BILLABLE_MINUTES` = 15.** Session 21:58 to 22:03 (5 real minutes: 2 Standard, 3 Night). The minimum
  applies to the whole session: 10 extra minutes are added to the **first** piece (the rate agreed at Start), giving
  12 min Standard (12,000) + 3 min Night (2,000) = **14,000**. Today: 15,000.

## 5. Policies to confirm (recommended answer first)

| # | Question | Recommendation |
|---|----------|----------------|
| P1 | `hourly`, `block`, `minimum_hour` rules | **Phase 1 splits only `per_minute`.** If any piece's winning rule is another type, the whole session is billed exactly as today (option (a)). (c) can be added later as a separate step. |
| P2 | `minimum_hour` | Stays single-rule in phase 1. Its floor is a minimum charge at the start rule. |
| P3 | Rounding | `FEE_ROUNDING_UNIT` applied once to the sum of unrounded pieces; minutes rounded up once on the whole session. The bill shows a `rounding` line. |
| P4 | `MIN_BILLABLE_MINUTES` | Applies to the whole session; the shortfall is billed at the first piece's rate. |
| P5 | **Packages** | **A session with a package is never split.** See section 6. |
| P6 | Which rules are used | The club's active rules are **frozen into the session at Start** (`pricing_snapshot["windows"]`). A rule edited or added later, even during the game, never changes an open or closed session. |
| P7 | The flag | `BILLIARD_SPLIT_RATE_WINDOWS` only decides whether a **new** session records its windows at Start. A session without windows is billed as today. Turning the flag on or off never changes an existing session or bill. |
| P8 | Prices can rise | Accept example 3b: leaving a cheaper window costs more than today. |
| P9 | Discount, items, payment | Unchanged. The discount still applies to the table fee plus products after the split. |

## 6. Packages (explicit)

Today (decided in item F and its follow-up): the package price replaces the fee of its first `duration_minutes` of
**table time**; time beyond that is billed by the session's own start rule, prorated for `minimum_hour`.

**In split mode a package session is not split at all**, neither the included part nor the overtime. Both stay exactly as
today. Example: Standard rule, package 60 min for 80,000, started 21:30, stopped 23:00 (90 min), part of it after 22:00:

| | Included | Overtime | Table fee |
|-|----------|----------|-----------|
| Today and recommended | 80,000 | 30 min at the start rule = 30,000 | **110,000** |
| Not chosen: overtime follows the windows | 80,000 | 30 min Night = 20,000 | 100,000 |

The package part can never become subject to window rates. If you later want overtime to follow the windows, that is a
separate option and needs a new decision. The package tests (free items, `from_package` lines, the review flow) run
again with the flag on and must give identical bills.

## 7. Plan after sign-off (J1 to J6, adjusted)

| # | Task |
|---|------|
| J1 | Config `BILLIARD_SPLIT_RATE_WINDOWS` (default `false`) |
| J2 | At Start (flag on, no package): freeze the club's active rules into `pricing_snapshot["windows"]` |
| J3 | Pure functions, no database: `cut_segments(windows, start, end)` and `calculate_fee_segments(...)` (per_minute only, P1 to P4) |
| J4 | `table_fee` uses segments when the session has windows, no package and every piece is `per_minute`; the breakdown is frozen into `pricing_snapshot["segments"]` at Stop |
| J5 | Bill and `/quote` show the segment lines and the `rounding` line (additive fields only) |
| J6 | Live total uses the same function as Stop (it is pure, so they cannot differ) |

Tests (`test_rate_window_split.py`) add to the roadmap list: examples 1 to 4 and 3b as written above, a package session
crossing a boundary with the flag on equals the flag-off bill, a session opened with the flag off stays unchanged after the
flag is turned on, a rule edited mid-session does not change the open session, a non-`per_minute` piece falls back to
today's bill, the shortfall rule of P4, and the half-open boundary at 02:00:00.

## 8. Sign-off

- [ ] The four examples (and 3b) show the bills you expect.
- [ ] P1 and P2: split `per_minute` only in phase 1.
- [ ] P3 and P4: rounding once, minimum on the whole session.
- [ ] P5: packages are never split.
- [ ] P6 and P7: rules frozen at Start; the flag only affects new sessions.
- [ ] P8: you accept that some bills go up.
