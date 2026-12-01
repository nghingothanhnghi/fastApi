# app/billiard/services/billing_service.py
# Chooses the pricing rule for a session and computes the table fee from the
# SESSION'S OWN SNAPSHOT. Read-only: never writes, never commits.
# Imports no lifecycle module, so session_lifecycle can use it without a cycle.
#
# DESIGN DECISIONS
#   * The rule is chosen ONCE, at session start (by the start time, club-local).
#     The rate then stays fixed for the whole session. A session that runs past
#     the end of a happy-hour window keeps the happy-hour rate.
#   * OPTIONAL split mode (config.SPLIT_RATE_WINDOWS, off by default; design: RATE_WINDOWS_DESIGN.md):
#     a NEW session also freezes the club's rule windows at Start (pricing_snapshot["windows"]). At Stop,
#     and for the live total, session_fee() cuts the session at every window boundary and bills each
#     piece at its own rate, ONLY when every piece is per_minute, there is no package and the session has
#     frozen windows. In every other case the result is exactly the single-rule fee above, for the whole
#     session (never a partial split). The cut uses nothing but the frozen windows, so a bill can always
#     be reproduced and a rule edit or a flag change never reprices an existing session.
#   * Everything needed to bill is copied into the session (hourly_rate,
#     billing_policy, pricing_snapshot). Editing or deleting a rule later never
#     changes an existing session or bill.
#   * Which rule wins when several match: highest priority, then a table-specific
#     rule over a tenant-wide one, then the newest rule.
#   * A package (TableSession.package_snapshot) replaces the fee of its first
#     `duration_minutes` of TABLE time with its price. Time beyond that is billed by the
#     session's own rule, exactly as without a package. Products are never part of it.
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.billiard import config
from app.billiard.models import BilliardTable, PricingRule
from app.billiard.utils.billing import CENT, as_utc, billable_minutes, calculate_fee, calculate_fee_segments

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class PriceQuote:
    hourly_rate: Decimal
    rule_type: str
    params: dict = field(default_factory=dict)
    rule_id: Optional[int] = None
    rule_name: Optional[str] = None

    def snapshot(self, at: datetime) -> dict:
        """JSON stored in TableSession.pricing_snapshot (strings only)."""
        return {
            "rule_id": self.rule_id,
            "rule_name": self.rule_name,
            "rule_type": self.rule_type,
            "hourly_rate": str(self.hourly_rate),
            "params": dict(self.params),
            "priced_at": as_utc(at).isoformat(),
        }


def _to_local(at: datetime) -> datetime:
    """Naive input = already club-local time (same convention as the reports)."""
    if at.tzinfo is None:
        return at.replace(tzinfo=config.LOCAL_TZ)
    return at.astimezone(config.LOCAL_TZ)


def _matches(rule: PricingRule, local: datetime) -> bool:
    start, end = rule.start_time, rule.end_time
    now_t = local.time()
    weekday = local.weekday()

    if start is not None and end is not None:
        if start <= end:
            if not (start <= now_t <= end):
                return False
        else:   # overnight window, e.g. 22:00 -> 02:00
            if not (now_t >= start or now_t <= end):
                return False
            if now_t <= end:
                weekday = (weekday - 1) % 7   # after midnight: belongs to the previous day's window

    if rule.days_of_week:
        days = {d.strip().lower() for d in rule.days_of_week.split(",") if d.strip()}
        if _DAYS[weekday] not in days:
            return False
    return True


def snapshot_package(package) -> dict:
    """JSON stored in TableSession.package_snapshot (strings and ints only)."""
    return {
        "package_id": package.id,
        "name": package.name,
        "price": str(Decimal(str(package.price)).quantize(CENT)),
        "duration_minutes": int(package.duration_minutes),
        "items": [
            {"product_id": i.product_id, "included_quantity": int(i.included_quantity)}
            for i in sorted(package.items, key=lambda i: i.product_id)
        ],
    }


def package_overtime_minutes(package_snapshot: dict, minutes: int) -> int:
    return max(0, int(minutes) - int(package_snapshot["duration_minutes"]))


def package_table_fee(package_snapshot: dict, rule_type: str, hourly_rate, minutes: int, params: Optional[dict]) -> Decimal:
    """package price + the session's rule applied to the minutes beyond the package.
    With no overtime the rule is NOT called. minimum_hour's floor is also not applied to the overtime:
    the package already covers the included time, so extra minutes are prorated at the session's rate
    (per_minute) and the normal fee rounding still applies. hourly and block keep their own rounding."""
    fee = Decimal(str(package_snapshot["price"])).quantize(CENT)
    over = package_overtime_minutes(package_snapshot, minutes)
    if over > 0:
        overtime_rule = "per_minute" if rule_type == "minimum_hour" else rule_type
        fee += calculate_fee(overtime_rule, hourly_rate, over, params)
    return fee


# ── split mode: frozen windows, cutting and the session fee ─────────────────────
WINDOWS_VERSION = 1
_MICRO = timedelta(microseconds=1)
_PER_MINUTE = "per_minute"


@dataclass(frozen=True)
class SessionFee:
    """What a session's table time costs, from its own snapshot. `segments` is None when the fee was
    computed as a single rule (today's calculation); otherwise the JSON-ready pieces that were added up."""
    minutes: int
    fee: Decimal
    segments: Optional[list] = None
    rounding: Optional[Decimal] = None       # fee minus the sum of the piece amounts


def _window_ns(rule: dict) -> SimpleNamespace:
    """A frozen rule as the object _matches expects."""
    return SimpleNamespace(
        start_time=time.fromisoformat(rule["start_time"]) if rule.get("start_time") else None,
        end_time=time.fromisoformat(rule["end_time"]) if rule.get("end_time") else None,
        days_of_week=rule.get("days_of_week"),
    )


def _frozen_winner(parsed: list, default: dict, local: datetime) -> dict:
    """Same choice as select_rule (priority, then table-specific, then newest), from frozen rules."""
    matching = [rule for rule, ns in parsed if _matches(ns, local)]
    return max(
        matching, key=lambda r: (r["priority"], 1 if r["table_specific"] else 0, r["rule_id"]), default=default,
    )


def cut_segments(windows: dict, start: datetime, end: datetime, min_billable: Optional[int] = None) -> list[dict]:
    """Cut [start, end] at every window boundary of the FROZEN `windows` (club-local time) and return the
    pieces [{start, end, minutes, rule}]. Pure: nothing but the arguments is read.

    * Between two boundaries the winning rule cannot change; it is evaluated at the middle of the piece,
      so windows behave as half-open [start, end) and the overnight / previous-day rule of _matches is reused.
    * Adjacent pieces won by the same rule are merged.
    * Minutes are rounded up ONCE on the whole session; piece minutes are the difference of the cumulative
      rounded-up minutes, so a partial minute across a boundary goes to the earlier piece and the pieces
      always add up to the session's billable minutes. The minimum billable minutes also apply once, to the
      whole session, and any shortfall is charged at the FIRST piece's rate."""
    tz = ZoneInfo(windows["timezone"])
    s, e = as_utc(start).astimezone(tz), as_utc(end).astimezone(tz)
    if e < s:
        e = s
    default = dict(windows["default"], rule_id=None, name=None)
    parsed = [(rule, _window_ns(rule)) for rule in windows["rules"]]

    cuts = set()
    day = s.date() - timedelta(days=1)
    while day <= e.date():
        for _, ns in parsed:
            for t in (ns.start_time, ns.end_time):
                if t is not None:
                    cuts.add(datetime.combine(day, t, tzinfo=tz))
        cuts.add(datetime.combine(day, time(0, 0), tzinfo=tz))      # weekdays change at midnight
        day += timedelta(days=1)
    points = [s, *sorted(c for c in cuts if s < c < e), e]

    pieces = []
    for a, b in zip(points, points[1:]):
        rule = _frozen_winner(parsed, default, a + (b - a) / 2)
        if pieces and pieces[-1]["rule"]["rule_id"] == rule["rule_id"]:
            pieces[-1]["end"] = b
        else:
            pieces.append({"start": a, "end": b, "rule": rule})

    def ceil_minutes(x: datetime) -> int:
        return -(-((x - s) // _MICRO) // 60_000_000)

    floor = windows.get("min_billable_minutes", 1) if min_billable is None else min_billable
    base = ceil_minutes(e)
    shortfall = max(int(floor), base) - base
    previous = 0
    for i, piece in enumerate(pieces):
        cumulative = ceil_minutes(piece["end"])
        piece["minutes"] = cumulative - previous + (shortfall if i == 0 else 0)
        previous = cumulative
    kept = [p for p in pieces if p["minutes"] > 0]
    return kept or pieces[:1]


class BillingService:

    @staticmethod
    def applicable_rules(db: Session, table: BilliardTable) -> list[PricingRule]:
        return db.execute(
            select(PricingRule).where(
                PricingRule.client_id == table.client_id,
                PricingRule.is_active.is_(True),
                or_(PricingRule.table_id.is_(None), PricingRule.table_id == table.id),
            )
        ).scalars().all()

    @staticmethod
    def snapshot_windows(db: Session, table: BilliardTable) -> dict:
        """Everything needed to cut and price a session later, as plain JSON (strings and numbers only):
        every active rule that applies to the table with its priority, rate, type, params, weekdays and
        time window, the table's own rate and default policy for when no rule matches, the club timezone,
        and the rounding unit and minimum billable minutes in force at Start."""
        table_rate = Decimal(str(table.hourly_rate)).quantize(CENT)      # always 2 decimals, whatever the database returns
        rules = []
        for r in BillingService.applicable_rules(db, table):
            rules.append({
                "rule_id": r.id,
                "name": r.name,
                "rule_type": r.rule_type.value,
                "hourly_rate": str(Decimal(str(r.hourly_rate)).quantize(CENT) if r.hourly_rate is not None else table_rate),
                "params": dict(r.params or {}),
                "days_of_week": r.days_of_week,
                "start_time": r.start_time.isoformat() if r.start_time else None,
                "end_time": r.end_time.isoformat() if r.end_time else None,
                "priority": r.priority,
                "table_specific": r.table_id is not None,
            })
        return {
            "version": WINDOWS_VERSION,
            "timezone": config.TIMEZONE,
            "default": {"rule_type": config.BILLING_POLICY.value, "hourly_rate": str(table_rate), "params": {}},
            "rules": rules,
            "fee_rounding_unit": str(config.FEE_ROUNDING_UNIT),
            "min_billable_minutes": config.MIN_BILLABLE_MINUTES,
        }

    @staticmethod
    def split_fee(windows: dict, start: datetime, end: datetime) -> Optional[SessionFee]:
        """The split fee, or None when any piece is not per_minute (the caller then bills the WHOLE session
        as a single rule, exactly as before: never a partial split)."""
        pieces = cut_segments(windows, start, end)
        if any(p["rule"]["rule_type"] != _PER_MINUTE for p in pieces):
            return None
        fee, amounts = calculate_fee_segments(
            [(Decimal(p["rule"]["hourly_rate"]), p["minutes"]) for p in pieces], Decimal(windows["fee_rounding_unit"]),
        )
        segments = [{
            "start": as_utc(p["start"]).isoformat(), "end": as_utc(p["end"]).isoformat(), "minutes": p["minutes"],
            "rule_id": p["rule"]["rule_id"], "rule_name": p["rule"]["name"], "rule_type": _PER_MINUTE,
            "hourly_rate": p["rule"]["hourly_rate"], "amount": str(amount),
        } for p, amount in zip(pieces, amounts)]
        return SessionFee(
            minutes=sum(p["minutes"] for p in pieces), fee=fee, segments=segments,
            rounding=fee - sum(amounts, Decimal("0")),
        )

    @staticmethod
    def session_fee(session, end: datetime) -> SessionFee:
        """THE table fee of a session that runs (or ran) until `end`: used at Stop and for the live total,
        so the two can never differ. Split only when the session has frozen windows, no package, and every
        piece is per_minute; otherwise the single-rule fee from the session's own snapshot (today's)."""
        windows = (getattr(session, "pricing_snapshot", None) or {}).get("windows")
        if windows and not getattr(session, "package_snapshot", None):
            split = BillingService.split_fee(windows, session.start_time, end)
            if split is not None:
                return split
        minutes = billable_minutes(session.start_time, end)
        return SessionFee(minutes=minutes, fee=BillingService.table_fee(session, minutes))

    @staticmethod
    def select_rule(db: Session, table: BilliardTable, at: datetime) -> Optional[PricingRule]:
        rules = BillingService.applicable_rules(db, table)
        local = _to_local(at)
        matching = [r for r in rules if _matches(r, local)]
        return max(
            matching,
            key=lambda r: (r.priority, 1 if r.table_id is not None else 0, r.id),
            default=None,
        )

    @staticmethod
    def quote_for_table(db: Session, table: BilliardTable, at: datetime) -> PriceQuote:
        rule = BillingService.select_rule(db, table, at)
        if rule is None:   # no rule: table's own rate + the configured default policy
            return PriceQuote(
                hourly_rate=Decimal(str(table.hourly_rate)),
                rule_type=config.BILLING_POLICY.value,
            )
        rate = rule.hourly_rate if rule.hourly_rate is not None else table.hourly_rate
        return PriceQuote(
            hourly_rate=Decimal(str(rate)),
            rule_type=rule.rule_type.value,
            params=dict(rule.params or {}),
            rule_id=rule.id,
            rule_name=rule.name,
        )

    @staticmethod
    def table_fee(session, minutes: int) -> Decimal:
        """Fee from the session's own snapshot. Sessions created before pricing
        rules existed have no snapshot and fall back to billing_policy
        ('per_minute' / 'rounded_hour'), giving exactly the old result."""
        snap = getattr(session, "pricing_snapshot", None) or {}
        rule_type = snap.get("rule_type") or session.billing_policy
        package = getattr(session, "package_snapshot", None)
        if package:
            return package_table_fee(package, rule_type, session.hourly_rate, minutes, snap.get("params"))
        return calculate_fee(rule_type, session.hourly_rate, minutes, snap.get("params"))

    @staticmethod
    def preview_fee(db: Session, table: BilliardTable, at: datetime, minutes: int, package=None) -> dict:
        """What a session starting at `at` and lasting `minutes` would cost (with `package`, if given).
        Rule selection still runs with a package: it decides the rate for any overtime."""
        splitting = config.SPLIT_RATE_WINDOWS and package is None      # same condition as a real Start
        quote = BillingService.quote_for_table(db, table, at + _MICRO if splitting else at)
        pkg = snapshot_package(package) if package is not None else None
        split = None
        if pkg:
            fee = package_table_fee(pkg, quote.rule_type, quote.hourly_rate, minutes, quote.params)
        else:
            fee = calculate_fee(quote.rule_type, quote.hourly_rate, minutes, quote.params)
            if splitting:
                start = _to_local(at).astimezone(timezone.utc)
                split = BillingService.split_fee(BillingService.snapshot_windows(db, table), start, start + timedelta(minutes=minutes))
                if split is not None:
                    fee = split.fee
        return {
            "table_id": table.id,
            "at": _to_local(at),
            "minutes": minutes,
            "rule_id": quote.rule_id,
            "rule_name": quote.rule_name,
            "rule_type": quote.rule_type,
            "hourly_rate": quote.hourly_rate,
            "params": quote.params,
            "package_id": pkg["package_id"] if pkg else None,
            "package_name": pkg["name"] if pkg else None,
            "package_price": Decimal(pkg["price"]) if pkg else None,
            "package_minutes": pkg["duration_minutes"] if pkg else None,
            "overtime_minutes": package_overtime_minutes(pkg, minutes) if pkg else None,
            "fee": fee,
            "segments": split.segments if split else None,        # None: billed as one rule
            "rounding": split.rounding if split else None,
        }


billing_service = BillingService()