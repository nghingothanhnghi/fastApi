# app/tests/test_rate_window_split.py
# Roadmap item J: split a session's table fee across pricing-rule windows (BILLIARD_SPLIT_RATE_WINDOWS).
# Worked examples: app/billiard/RATE_WINDOWS_DESIGN.md. The flag is OFF by default; tests turn it on explicitly.
import json
import os
import random
import subprocess
import sys
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.billiard import config
from app.billiard.config import BillingPolicy
from app.billiard.models import PricingRule, PricingRuleType, SessionStatus, TableSession
from app.billiard.services import session_lifecycle, session_service, table_service
from app.billiard.services.billing_service import billing_service, cut_segments
from app.billiard.services.session_service import session_service as svc
from app.billiard.utils.billing import as_utc, billable_minutes, calculate_fee, calculate_fee_segments
from app.tests._billiard_fixtures import db, make_table, make_user  # noqa: F401  (db is a fixture)
from app.tests.test_package_sessions import make_package, make_product

LOCAL = ZoneInfo("Asia/Ho_Chi_Minh")
REPO = Path(__file__).resolve().parents[2]
P = PricingRuleType.PER_MINUTE


def L(h, m=0, day=5, s=0):
    """Club-local time on 2026-01-<day> (the 5th is a Monday, the 9th a Friday, the 10th a Saturday)."""
    return datetime(2026, 1, day, h, m, s, tzinfo=LOCAL)


def rule(db, name, rate, start=None, end=None, days=None, rtype=P, params=None, priority=0, client="c1",
         table_id=None, active=True):
    r = PricingRule(client_id=client, table_id=table_id, name=name, rule_type=rtype,
                    hourly_rate=None if rate is None else D(rate), params=params, days_of_week=days,
                    start_time=start, end_time=end, priority=priority, is_active=active)
    db.add(r)
    db.flush()
    return r


def night(db, rate=40000, **kw):
    return rule(db, "Night", rate, time(22, 0), time(2, 0), **kw)


@pytest.fixture()
def split(monkeypatch):
    monkeypatch.setattr(config, "SPLIT_RATE_WINDOWS", True)


@pytest.fixture()
def club(db):
    user = make_user(db, client_id="c1", name="u1")
    table = make_table(db, client_id="c1", name="T1", rate="60000")
    db.commit()
    return user, table


def run(db, table, start, end, package=None):
    s = session_lifecycle.open_session(db, table, None, at=start, package=package)
    session_lifecycle.finalize_stop(db, s, table, None, at=end)
    db.commit()
    return s


def fee_of(session):
    return session.total_table_fee


def seg_view(session):
    return [(round(x["minutes"]), x["rule_name"], D(x["amount"])) for x in (session.pricing_snapshot or {}).get("segments", [])]


# ---------------------------------------------------------------- the flag

def test_the_flag_is_off_by_default():
    assert config.SPLIT_RATE_WINDOWS is False


@pytest.mark.parametrize("value, expected", [(None, "False"), ("false", "False"), ("0", "False"), ("true", "True"), ("1", "True")])
def test_the_flag_reads_the_environment(value, expected):
    env = {k: v for k, v in os.environ.items() if k != "BILLIARD_SPLIT_RATE_WINDOWS"}
    env.update(SECRET_KEY="test", DATABASE_URL="sqlite://")
    if value is not None:
        env["BILLIARD_SPLIT_RATE_WINDOWS"] = value
    out = subprocess.run([sys.executable, "-c", "from app.billiard import config; print(config.SPLIT_RATE_WINDOWS)"],
                         cwd=REPO, env=env, capture_output=True, text=True)
    assert out.stdout.strip() == expected, out.stderr


def test_flag_off_keeps_single_rule_behaviour(db, club):
    _, table = club
    night(db)
    s = run(db, table, L(20, 30), L(23, 15))                       # the flag is off
    assert "windows" not in s.pricing_snapshot and "segments" not in s.pricing_snapshot
    assert fee_of(s) == D("165000.00")                              # all at the start rate, as before
    bill = svc.build_bill(s)
    assert bill["table_segments"] is None and bill["table_fee_rounding"] is None


# ---------------------------------------------------------------- the four worked examples (design page)

def test_example_1_session_inside_one_window_same_as_today(db, club, split):
    _, table = club
    night(db)
    inside = run(db, table, L(22, 30), L(23, 30))
    day = run(db, table, L(19), L(20))
    assert fee_of(inside) == D("40000.00") == calculate_fee("per_minute", 40000, 60)
    assert fee_of(day) == D("60000.00") == calculate_fee("per_minute", 60000, 60)
    assert seg_view(inside) == [(60, "Night", D("40000.00"))]
    assert seg_view(day) == [(60, None, D("60000.00"))]            # no rule matched: the table's own rate


def test_example_2_crossing_a_normal_night_boundary(db, club, split):
    _, table = club
    night(db)
    s = run(db, table, L(20, 30), L(23, 15))
    assert fee_of(s) == D("140000.00") and s.duration_minutes == 165
    assert seg_view(s) == [(90, None, D("90000.00")), (75, "Night", D("50000.00"))]
    bill = svc.build_bill(s)
    assert [(x["minutes"], x["amount"]) for x in bill["table_segments"]] == [(90, D("90000.00")), (75, D("50000.00"))]
    assert bill["table_fee_rounding"] == D("0.00") and bill["total_table_fee"] == D("140000.00")


def test_example_3_two_boundaries_with_an_overnight_window(db, club, split):
    _, table = club
    night(db)
    s = run(db, table, L(20, 30), L(2, 30, day=6))
    assert fee_of(s) == D("280000.00") and s.duration_minutes == 360
    assert seg_view(s) == [(90, None, D("90000.00")), (240, "Night", D("160000.00")), (30, None, D("30000.00"))]


def test_example_3b_prices_can_also_go_up(db, club, split):
    _, table = club
    night(db)
    s = run(db, table, L(1), L(3))                                  # starts inside Night, leaves it at 02:00
    assert fee_of(s) == D("100000.00")                              # today (single rule): 80,000
    assert seg_view(s) == [(60, "Night", D("40000.00")), (60, None, D("60000.00"))]


# ---------------------------------------------------------------- example 4: mixed types fall back as a WHOLE

HOURLY_NIGHT = [
    (PricingRuleType.HOURLY, None, "hourly"),
    (PricingRuleType.BLOCK, {"block_minutes": 30}, "block"),
    (PricingRuleType.MINIMUM_HOUR, {"min_minutes": 60}, "minimum_hour"),
]


@pytest.mark.parametrize("rtype, params, name", HOURLY_NIGHT)
def test_per_minute_start_into_a_non_per_minute_window_bills_the_whole_session_as_today(db, club, split, rtype, params, name):
    _, table = club
    rule(db, "Night", 40000, time(22, 0), time(2, 0), rtype=rtype, params=params)
    s = run(db, table, L(21, 50), L(22, 50))                        # 10 min Standard (per_minute) + 50 min Night
    assert fee_of(s) == calculate_fee("per_minute", 60000, 60)      # the start rule for ALL 60 minutes, no partial split
    assert "segments" not in s.pricing_snapshot and svc.build_bill(s)["table_segments"] is None
    assert s.duration_minutes == 60


@pytest.mark.parametrize("rtype, params, name", HOURLY_NIGHT)
def test_non_per_minute_start_into_a_per_minute_window_bills_the_whole_session_as_today(db, club, split, rtype, params, name):
    _, table = club
    rule(db, "Day", 60000, time(8, 0), time(22, 0), rtype=rtype, params=params)
    rule(db, "Night", 40000, time(22, 0), time(2, 0))               # per_minute
    s = run(db, table, L(21, 40), L(22, 50))                        # starts in the non-per_minute Day rule
    assert fee_of(s) == calculate_fee(rtype.value, 60000, 70, params)
    assert "segments" not in s.pricing_snapshot


def test_a_session_inside_one_non_per_minute_window_is_never_split(db, club, split):
    _, table = club
    rule(db, "Day", 60000, time(8, 0), time(22, 0), rtype=PricingRuleType.HOURLY)
    s = run(db, table, L(10), L(11, 20))
    assert fee_of(s) == calculate_fee("hourly", 60000, 80) == D("120000.00")
    assert "segments" not in s.pricing_snapshot


def test_default_policy_that_is_not_per_minute_also_falls_back(db, club, split, monkeypatch):
    """No rule matches before 22:00, so the configured default policy applies; rounded_hour is not per_minute."""
    _, table = club
    monkeypatch.setattr(config, "BILLING_POLICY", BillingPolicy.ROUNDED_HOUR)
    night(db)
    s = run(db, table, L(21, 30), L(22, 45))
    assert fee_of(s) == calculate_fee("rounded_hour", 60000, 75) and "segments" not in s.pricing_snapshot


def test_mixed_fallback_matches_a_flag_off_session_exactly(db, club, monkeypatch):
    _, table = club
    rule(db, "Night", 40000, time(22, 0), time(2, 0), rtype=PricingRuleType.BLOCK, params={"block_minutes": 30})
    off = run(db, table, L(21, 50), L(22, 50))
    monkeypatch.setattr(config, "SPLIT_RATE_WINDOWS", True)
    on = run(db, table, L(21, 50), L(22, 50))
    assert fee_of(on) == fee_of(off) and on.duration_minutes == off.duration_minutes and on.grand_total == off.grand_total


# ---------------------------------------------------------------- overnight windows, weekdays, timezone

def test_overnight_window_boundary_22_to_02(db, club, split):
    _, table = club
    night(db)
    inside = run(db, table, L(23), L(1, day=6))                     # 120 min fully inside 22:00 to 02:00
    assert seg_view(inside) == [(120, "Night", D("80000.00"))]
    leaving = run(db, table, L(1, 30, day=6), L(2, 30, day=6))
    assert seg_view(leaving) == [(30, "Night", D("20000.00")), (30, None, D("30000.00"))]
    entering = run(db, table, L(21, 30), L(22, 30))
    assert seg_view(entering) == [(30, None, D("30000.00")), (30, "Night", D("20000.00"))]


def test_a_window_is_half_open_at_its_end(db, club, split):
    _, table = club
    night(db)
    ends_at_boundary = run(db, table, L(20, 30), L(22))             # stops exactly at 22:00: no Night piece
    assert seg_view(ends_at_boundary) == [(90, None, D("90000.00"))]
    starts_at_window_end = run(db, table, L(2, day=6), L(3, day=6))  # starts exactly at 02:00: already outside Night
    assert seg_view(starts_at_window_end) == [(60, None, D("60000.00"))]
    assert starts_at_window_end.hourly_rate == D("60000.00")        # the start rule agrees with the split
    starts_at_window_start = run(db, table, L(22), L(23))
    assert seg_view(starts_at_window_start) == [(60, "Night", D("40000.00"))]


def test_day_of_week_boundary_at_midnight(db, club, split):
    _, table = club
    rule(db, "Weekend", 50000, days="sat,sun")                      # no time window: the weekday changes at midnight
    s = run(db, table, L(23, day=9), L(1, day=10))                  # Friday 23:00 to Saturday 01:00
    assert seg_view(s) == [(60, None, D("60000.00")), (60, "Weekend", D("50000.00"))]
    assert fee_of(s) == D("110000.00")


@pytest.mark.parametrize("start_day, end_day, expected", [
    (8, 9, [(120, None, D("120000.00"))]),                          # Thu 23:00 to Fri 01:00: Thursday has no night window
    (9, 10, [(120, "Night", D("80000.00"))]),                       # Fri 23:00 to Sat 01:00: after midnight is still Friday's
    (10, 11, [(120, "Night", D("80000.00"))]),                      # Sat 23:00 to Sun 01:00
    (11, 12, [(120, None, D("120000.00"))]),                        # Sun 23:00 to Mon 01:00: no
])
def test_overnight_window_with_weekdays_belongs_to_the_day_it_started(db, club, split, start_day, end_day, expected):
    _, table = club
    night(db, days="fri,sat")
    s = run(db, table, L(23, day=start_day), L(1, day=end_day))
    assert seg_view(s) == expected


def test_boundaries_use_the_club_timezone_not_utc(db, club, split):
    _, table = club
    night(db)
    start = datetime(2026, 1, 5, 14, 30, tzinfo=timezone.utc)       # 21:30 club-local (UTC+7)
    s = run(db, table, start, start + timedelta(minutes=105))       # to 23:15 local
    assert seg_view(s) == [(30, None, D("30000.00")), (75, "Night", D("50000.00"))]
    first, second = s.pricing_snapshot["segments"]
    assert first["end"] == second["start"] == datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc).isoformat()   # 22:00 local


def test_the_timezone_is_frozen_at_start(db, club, split, monkeypatch):
    _, table = club
    night(db)
    s = session_lifecycle.open_session(db, table, None, at=L(20, 30))
    db.commit()
    assert s.pricing_snapshot["windows"]["timezone"] == "Asia/Ho_Chi_Minh"
    monkeypatch.setattr(config, "TIMEZONE", "UTC")
    monkeypatch.setattr(config, "LOCAL_TZ", ZoneInfo("UTC"))        # the club "moves": the open session must not care
    session_lifecycle.finalize_stop(db, s, table, None, at=L(23, 15))
    assert fee_of(s) == D("140000.00")


# ---------------------------------------------------------------- rounding and minimum, applied once

def test_rounding_unit_applied_once_on_total(db, club, split, monkeypatch):
    _, table = club
    monkeypatch.setattr(config, "FEE_ROUNDING_UNIT", D(1000))
    table.hourly_rate = D(63000)
    rule(db, "Night", 42000, time(22, 0), time(2, 0))
    s = run(db, table, L(21, 50), L(22, 15))
    assert seg_view(s) == [(10, None, D("10500.00")), (15, "Night", D("10500.00"))]
    assert fee_of(s) == D("21000.00")                               # rounding each piece first would give 22,000
    assert svc.build_bill(s)["table_fee_rounding"] == D("0.00")


def test_the_rounding_line_is_the_difference(db, club, split, monkeypatch):
    _, table = club
    monkeypatch.setattr(config, "FEE_ROUNDING_UNIT", D(1000))
    table.hourly_rate = D(63000)
    rule(db, "Night", 42000, time(22, 0), time(2, 0))
    s = run(db, table, L(21, 50), L(22, 10))                        # 10 min x 1,050 + 10 min x 700 = 17,500
    assert seg_view(s) == [(10, None, D("10500.00")), (10, "Night", D("7000.00"))]
    bill = svc.build_bill(s)
    assert fee_of(s) == D("18000.00") and bill["table_fee_rounding"] == D("500.00")
    assert sum(x["amount"] for x in bill["table_segments"]) + bill["table_fee_rounding"] == bill["total_table_fee"]


def test_the_rounding_unit_is_frozen_at_start(db, club, split, monkeypatch):
    _, table = club
    night(db)
    s = session_lifecycle.open_session(db, table, None, at=L(21, 50))   # unit 1 at Start
    db.commit()
    monkeypatch.setattr(config, "FEE_ROUNDING_UNIT", D(100000))
    session_lifecycle.finalize_stop(db, s, table, None, at=L(22, 50))
    assert fee_of(s) == D("43333.00")                               # 10 x 1,000 + 50 x 666.67 at the Start unit (1), not 100,000


def test_min_billable_minutes_applies_to_whole_session(db, club, split, monkeypatch):
    _, table = club
    monkeypatch.setattr(config, "MIN_BILLABLE_MINUTES", 15)
    night(db)
    short = run(db, table, L(21, 58), L(22, 3))                     # 2 min Standard + 3 min Night = 5 real minutes
    assert short.duration_minutes == 15
    assert seg_view(short) == [(12, None, D("12000.00")), (3, "Night", D("2000.00"))]   # shortfall at the FIRST piece's rate
    assert fee_of(short) == D("14000.00")
    long = run(db, table, L(21, 30), L(22, 30))                     # longer than the minimum: untouched
    assert seg_view(long) == [(30, None, D("30000.00")), (30, "Night", D("20000.00"))]
    zero = run(db, table, L(22, 10), L(22, 10))                     # a session of no length still bills the minimum once
    assert zero.duration_minutes == 15 and fee_of(zero) == D("10000.00")


def test_the_minimum_is_frozen_at_start(db, club, split, monkeypatch):
    _, table = club
    night(db)
    s = session_lifecycle.open_session(db, table, None, at=L(21, 58))   # minimum 1 at Start
    monkeypatch.setattr(config, "MIN_BILLABLE_MINUTES", 30)
    session_lifecycle.finalize_stop(db, s, table, None, at=L(22, 3))
    assert s.duration_minutes == 5


def test_a_partial_minute_across_a_boundary_goes_to_the_earlier_piece(db, club, split):
    _, table = club
    night(db)
    a = run(db, table, L(21, 59, s=30), L(22, 1))                   # 90 s: 2 billable minutes
    assert a.duration_minutes == 2 and seg_view(a) == [(1, None, D("1000.00")), (1, "Night", D("666.67"))]
    b = run(db, table, L(21, 59, s=30), L(22, 0, s=30))             # 60 s: 1 minute, all before the boundary
    assert b.duration_minutes == 1 and seg_view(b) == [(1, None, D("1000.00"))]


def test_piece_minutes_always_add_up_to_the_billable_minutes(db, club, split):
    _, table = club
    night(db)
    rng = random.Random(7)
    for _ in range(120):
        start = L(0) + timedelta(seconds=rng.randrange(0, 86400 * 3))
        end = start + timedelta(seconds=rng.randrange(0, 86400))
        windows = billing_service.snapshot_windows(db, table)
        pieces = cut_segments(windows, start, end)
        assert sum(p["minutes"] for p in pieces) == billable_minutes(start, end)
        assert all(p["minutes"] > 0 for p in pieces) or len(pieces) == 1


def test_calculate_fee_segments_with_one_piece_equals_today_per_minute():
    rng = random.Random(3)
    for _ in range(200):
        rate, minutes = rng.choice([30000, 45000, 63000, 100000]), rng.randrange(0, 600)
        for unit in (D(1), D(500), D(1000)):
            fee, amounts = calculate_fee_segments([(D(rate), minutes)], unit)
            config_unit = config.FEE_ROUNDING_UNIT
            config.FEE_ROUNDING_UNIT = unit
            try:
                assert fee == calculate_fee("per_minute", rate, minutes)
            finally:
                config.FEE_ROUNDING_UNIT = config_unit


# ---------------------------------------------------------------- the Start snapshot captures everything

def test_the_start_snapshot_has_everything_needed_to_reproduce_the_cut(db, club, split, monkeypatch):
    _, table = club
    monkeypatch.setattr(config, "FEE_ROUNDING_UNIT", D(1000))
    monkeypatch.setattr(config, "MIN_BILLABLE_MINUTES", 5)
    tenant = night(db, days="fri,sat", priority=3)
    mine = rule(db, "Table special", None, time(10), time(12), priority=1, table_id=table.id, params={"x": 1})
    rule(db, "Off", 1, active=False)                                # inactive: not applicable
    rule(db, "Other club", 1, client="c2")                          # another club: never visible
    other = make_table(db, client_id="c1", name="T2")
    rule(db, "Other table", 1, table_id=other.id)                   # another table of this club
    s = session_lifecycle.open_session(db, table, None, at=L(20))
    db.commit()
    w = s.pricing_snapshot["windows"]
    assert (w["version"], w["timezone"], w["fee_rounding_unit"], w["min_billable_minutes"]) == (1, "Asia/Ho_Chi_Minh", "1000", 5)
    assert w["default"] == {"rule_type": "per_minute", "hourly_rate": "60000.00", "params": {}}
    by_name = {r["name"]: r for r in w["rules"]}
    assert set(by_name) == {"Night", "Table special"}
    assert by_name["Night"] == {
        "rule_id": tenant.id, "name": "Night", "rule_type": "per_minute", "hourly_rate": "40000.00", "params": {},
        "days_of_week": "fri,sat", "start_time": "22:00:00", "end_time": "02:00:00", "priority": 3, "table_specific": False}
    assert by_name["Table special"]["hourly_rate"] == "60000.00"    # no rate on the rule: the table's rate, frozen
    assert by_name["Table special"]["table_specific"] is True and by_name["Table special"]["params"] == {"x": 1}
    assert mine.id == by_name["Table special"]["rule_id"]
    assert json.loads(json.dumps(s.pricing_snapshot)) == s.pricing_snapshot     # plain JSON


def test_priority_then_table_specific_then_newest_decide_each_piece(db, club, split):
    _, table = club
    rule(db, "Cheap evening", 30000, time(18), time(23), priority=0)
    rule(db, "Late tenant", 20000, time(21), time(23), priority=5)
    rule(db, "Late table", 25000, time(21), time(23), priority=5, table_id=table.id)   # same priority: table wins
    s = run(db, table, L(17, 30), L(22, 30))
    assert seg_view(s) == [(30, None, D("30000.00")), (180, "Cheap evening", D("90000.00")), (90, "Late table", D("37500.00"))]


# ---------------------------------------------------------------- frozen at Start: edits and flag changes

def test_session_opened_with_the_flag_off_is_not_split_when_the_flag_is_turned_on(db, club, monkeypatch):
    _, table = club
    night(db)
    s = session_lifecycle.open_session(db, table, None, at=L(20, 30))
    monkeypatch.setattr(config, "SPLIT_RATE_WINDOWS", True)
    session_lifecycle.finalize_stop(db, s, table, None, at=L(23, 15))
    assert fee_of(s) == D("165000.00") and "windows" not in s.pricing_snapshot


def test_session_opened_with_the_flag_on_is_still_split_when_the_flag_is_turned_off(db, club, monkeypatch):
    _, table = club
    night(db)
    monkeypatch.setattr(config, "SPLIT_RATE_WINDOWS", True)
    s = session_lifecycle.open_session(db, table, None, at=L(20, 30))
    monkeypatch.setattr(config, "SPLIT_RATE_WINDOWS", False)
    session_lifecycle.finalize_stop(db, s, table, None, at=L(23, 15))
    assert fee_of(s) == D("140000.00")


def test_rule_edits_during_the_session_do_not_change_it(db, club, split):
    _, table = club
    n = night(db)
    s = session_lifecycle.open_session(db, table, None, at=L(20, 30))
    db.commit()
    n.hourly_rate, n.start_time, n.priority = D(1), time(21, 0), 99          # edited while the game runs
    rule(db, "New happy hour", 1000, time(20), time(23), priority=50)         # and a brand new rule
    db.delete(n)
    db.commit()
    session_lifecycle.finalize_stop(db, s, table, None, at=L(23, 15))
    assert fee_of(s) == D("140000.00")


def test_segments_survive_rule_edit_after_stop(db, club, split):
    _, table = club
    n = night(db)
    s = run(db, table, L(20, 30), L(23, 15))
    before = (svc.build_bill(s), json.loads(json.dumps(s.pricing_snapshot)))
    n.hourly_rate = D(1)
    n.start_time = time(21)
    db.commit()
    db.delete(n)
    db.commit()
    db.expire_all()
    s = db.get(TableSession, s.id)
    after = (svc.build_bill(s), json.loads(json.dumps(s.pricing_snapshot)))
    assert after == before and fee_of(s) == D("140000.00")


def test_historical_bills_reproduce_from_their_frozen_snapshots(db, club, split, monkeypatch):
    """Delete the rules, change the timezone, rounding and minimum: the snapshot alone gives the same bill."""
    _, table = club
    night(db)
    cases = [(L(20, 30), L(23, 15)), (L(20, 30), L(2, 30, day=6)), (L(1), L(3)), (L(21, 59, s=30), L(22, 1)), (L(19), L(20))]
    sessions = [run(db, table, a, b) for a, b in cases]
    db.query(PricingRule).delete()
    db.commit()
    monkeypatch.setattr(config, "TIMEZONE", "UTC")
    monkeypatch.setattr(config, "LOCAL_TZ", ZoneInfo("UTC"))
    monkeypatch.setattr(config, "FEE_ROUNDING_UNIT", D(100000))
    monkeypatch.setattr(config, "MIN_BILLABLE_MINUTES", 60)
    db.expire_all()
    for sid in [x.id for x in sessions]:
        s = db.get(TableSession, sid)
        snap = json.loads(json.dumps(s.pricing_snapshot))           # through plain JSON, as stored
        again = billing_service.split_fee(snap["windows"], s.start_time, s.end_time)
        assert again is not None
        assert again.fee == s.total_table_fee and again.segments == snap["segments"]
        assert again.minutes == s.duration_minutes and str(again.rounding) == snap["segments_rounding"]


# ---------------------------------------------------------------- live total equals the Stop total

@pytest.mark.parametrize("start, end", [
    (L(20, 30), L(23, 15)), (L(20, 30), L(2, 30, day=6)), (L(1), L(3)), (L(19), L(20)), (L(21, 59, s=30), L(22, 1)),
    (L(22), L(22)),
])
def test_live_total_equals_stop_total(db, club, split, start, end):
    _, table = club
    night(db)
    s = session_lifecycle.open_session(db, table, None, at=start)
    live = billing_service.session_fee(s, end)                      # what the board shows at `end`
    session_lifecycle.finalize_stop(db, s, table, None, at=end)
    assert (live.minutes, live.fee) == (s.duration_minutes, s.total_table_fee)


def test_the_tables_board_shows_the_same_total_as_stop(db, club, split, monkeypatch):
    user, table = club
    night(db)
    now = L(23, 15).astimezone(timezone.utc)

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)
    monkeypatch.setattr(table_service, "datetime", FrozenClock)
    session_lifecycle.open_session(db, table, None, at=L(20, 30))
    db.commit()
    [row] = [r for r in table_service.table_service.get_active_tables(db, user) if r["name"] == "T1"]
    assert row["current_table_fee"] == D("140000.00") and row["elapsed_minutes"] == 165
    other = make_table(db, client_id="c1", name="T3", rate="60000")
    stopped = run(db, other, L(20, 30), L(23, 15))
    assert row["current_table_fee"] == stopped.total_table_fee


def test_live_total_without_split_is_unchanged(db, club):
    _, table = club
    night(db)
    s = session_lifecycle.open_session(db, table, None, at=L(20, 30))          # flag off
    live = billing_service.session_fee(s, L(23, 15))
    assert live.segments is None and live.fee == D("165000.00") == billing_service.table_fee(s, 165)


# ---------------------------------------------------------------- packages stay completely unchanged

def package_pair(db, split_flag, monkeypatch, table, pkg, start, end):
    monkeypatch.setattr(config, "SPLIT_RATE_WINDOWS", split_flag)
    return run(db, table, start, end, package=pkg)


def test_package_bills_are_identical_with_the_flag_on_and_off(db, club, monkeypatch):
    _, table = club
    night(db)
    beer = make_product(db)
    pkg = make_package(db, items=[(beer.id, 2)])                    # 60 min for 80,000 + 2 free beers
    other = make_table(db, client_id="c1", name="T2", rate="60000")
    db.commit()
    off = package_pair(db, False, monkeypatch, table, pkg, L(21, 30), L(23))
    on = package_pair(db, True, monkeypatch, other, pkg, L(21, 30), L(23))
    assert fee_of(off) == fee_of(on) == D("110000.00")              # 80,000 + 30 min overtime at the START rule
    assert "windows" not in on.pricing_snapshot and "segments" not in on.pricing_snapshot
    drop = {"session_id", "table_id", "table_name", "start_time", "end_time", "ends_at", "created_at"}
    clean = lambda b: {k: v for k, v in b.items() if k not in drop and k != "items"}
    assert clean(svc.build_bill(on)) == clean(svc.build_bill(off))
    assert svc.build_bill(on)["table_segments"] is None and svc.build_bill(on)["overtime_minutes"] == 30


def test_package_with_no_overtime_and_package_inside_a_window_are_identical_too(db, club, monkeypatch):
    _, table = club
    night(db)
    pkg = make_package(db)
    other = make_table(db, client_id="c1", name="T2", rate="60000")
    db.commit()
    for start, end in [(L(22), L(23)), (L(21), L(22)), (L(21, 30), L(22, 30)), (L(21, 30), L(1, day=6))]:
        off = package_pair(db, False, monkeypatch, table, pkg, start, end)
        on = package_pair(db, True, monkeypatch, other, pkg, start, end)
        assert (on.total_table_fee, on.duration_minutes, on.grand_total) == (off.total_table_fee, off.duration_minutes, off.grand_total)


def test_a_package_added_later_by_billing_review_is_billed_as_a_package_not_split(db, club, split):
    user, table = club
    night(db)
    pkg = make_package(db)
    s = session_lifecycle.open_session(db, table, None, at=L(21, 30))
    session_lifecycle.flag_billing_review(s, 31337, "Package not found")
    session_lifecycle.finalize_stop(db, s, table, None, at=L(23))
    db.commit()
    assert "windows" in s.pricing_snapshot                          # opened without a package: windows were recorded
    assert seg_view(s) == [(30, None, D("30000.00")), (60, "Night", D("40000.00"))] and fee_of(s) == D("70000.00")
    session_lifecycle.resolve_billing_review(s, action="assign_package", package=pkg, note=None, by_id=user.id)
    db.commit()
    assert fee_of(s) == D("110000.00")                              # package price + 30 min overtime at the start rule
    assert "segments" not in s.pricing_snapshot and svc.build_bill(s)["table_segments"] is None


def test_a_package_assigned_while_the_session_is_active_is_never_split(db, club, split):
    """Windows were recorded at Start (no package then). Once a package is assigned, live total and Stop ignore them."""
    user, table = club
    night(db)
    pkg = make_package(db)
    s = session_lifecycle.open_session(db, table, None, at=L(21, 30))
    session_lifecycle.flag_billing_review(s, 31337, "Package not found")
    assert billing_service.session_fee(s, L(23)).segments is not None            # before: split (70,000)
    session_lifecycle.resolve_billing_review(s, action="assign_package", package=pkg, note=None, by_id=user.id)
    live = billing_service.session_fee(s, L(23))
    session_lifecycle.finalize_stop(db, s, table, None, at=L(23))
    db.commit()
    assert live.segments is None and live.fee == D("110000.00") == fee_of(s)     # 80,000 + 30 min at the START rule
    assert "segments" not in s.pricing_snapshot and svc.build_bill(s)["table_segments"] is None


# ---------------------------------------------------------------- discount, quote, bill

def test_the_discount_applies_after_the_split(db, club, split):
    user, table = club
    night(db)
    s = session_lifecycle.open_session(db, table, None, at=L(20, 30))
    session_lifecycle.apply_discount(s, percent=D("10"), by_id=user.id)
    session_lifecycle.finalize_stop(db, s, table, None, at=L(23, 15))
    db.commit()
    assert fee_of(s) == D("140000.00") and s.discount == D("14000.00") and s.grand_total == D("126000.00")
    assert "windows" in s.pricing_snapshot and s.pricing_snapshot["discount"]["value"] == "10"   # the spec shares the snapshot


def test_quote_matches_the_real_bill(db, club, split):
    _, table = club
    night(db)
    quote = billing_service.preview_fee(db, table, L(20, 30), 165)
    stopped = run(db, table, L(20, 30), L(23, 15))
    assert quote["fee"] == fee_of(stopped) == D("140000.00")
    assert [(x["minutes"], x["amount"]) for x in quote["segments"]] == [(90, "90000.00"), (75, "50000.00")]


def test_quote_without_the_flag_and_with_a_package_is_unchanged(db, club, monkeypatch):
    _, table = club
    night(db)
    pkg = make_package(db)
    db.commit()
    off = billing_service.preview_fee(db, table, L(20, 30), 165)
    assert off["fee"] == D("165000.00") and off["segments"] is None and off["rounding"] is None
    monkeypatch.setattr(config, "SPLIT_RATE_WINDOWS", True)
    with_pkg = billing_service.preview_fee(db, table, L(21, 30), 90, package=pkg)
    assert with_pkg["segments"] is None and with_pkg["fee"] == D("110000.00")


def test_quote_falls_back_when_a_piece_is_not_per_minute(db, club, split):
    _, table = club
    rule(db, "Night", 40000, time(22), time(2), rtype=PricingRuleType.HOURLY)
    q = billing_service.preview_fee(db, table, L(21, 30), 90)
    assert q["segments"] is None and q["fee"] == D("90000.00")


def test_the_bill_lines_come_from_the_frozen_snapshot_not_a_recompute(db, club, split):
    _, table = club
    night(db)
    s = run(db, table, L(20, 30), L(23, 15))
    s.pricing_snapshot = {**s.pricing_snapshot, "segments": [{**s.pricing_snapshot["segments"][0], "amount": "1.00"}] + s.pricing_snapshot["segments"][1:]}
    assert svc.build_bill(s)["table_segments"][0]["amount"] == D("1.00")   # shown as stored


def test_nothing_changes_in_the_database_schema(db, club, split):
    """The windows and segments live in the existing JSON column; they survive a round trip through the database."""
    _, table = club
    night(db)
    s = run(db, table, L(20, 30), L(23, 15))
    db.expire_all()
    stored = db.get(TableSession, s.id)
    assert stored.status == SessionStatus.COMPLETED and stored.pricing_snapshot["windows"]["rules"][0]["name"] == "Night"
    assert len(stored.pricing_snapshot["segments"]) == 2


# ---------------------------------------------------------------- the half-open boundary at 02:00 (review item)
# Night = 22:00-02:00, Standard (name None, the table default) = the table rate. A window includes its start and excludes its end: [22:00, 02:00).
# Day 6 is Tuesday; the Night window that ends at 02:00 on the 6th started at 22:00 on the 5th.

STD = None                                                      # the default (table-rate) piece has no rule name


def _names(session):
    return [name for _, name, _ in seg_view(session)]


def test_start_at_01_59_59_has_a_one_second_night_piece_then_standard(db, club, split):
    night(db)
    db.commit()
    _, table = club
    start = L(1, 59, day=6, s=59)
    s = run(db, table, start, start + timedelta(hours=1))        # ends 02:59:59
    view = seg_view(s)
    assert [n for _, n, _ in view] == ["Night", STD]
    assert sum(m for m, _, _ in view) == 60                     # 3600 s -> 60 minutes in total
    assert s.pricing_snapshot["rule_id"] is not None             # 01:59:59 is inside [22:00, 02:00): Night at Start
    first = s.pricing_snapshot["segments"][0]                    # the Night piece spans one second (01:59:59 -> 02:00:00)
    assert (datetime.fromisoformat(first["end"]) - datetime.fromisoformat(first["start"])).total_seconds() == 1
    assert D(first["minutes"]) == 1                              # ...and is billed as one minute (rounded up once, cumulatively)
    assert s.total_table_fee == D("59667")                       # 1 min Night 666.67 + 59 min Standard 59,000 = 59,666.67 -> 59,667


@pytest.mark.parametrize("h,m,s", [(2, 0, 0), (2, 0, 1)])
def test_start_at_or_after_02_00_00_is_standard_only(db, club, split, h, m, s):
    night(db)
    db.commit()
    _, table = club
    start = L(h, m, day=6, s=s)
    run_ = run(db, table, start, start + timedelta(minutes=30))
    assert _names(run_) == [STD]
    assert run_.total_table_fee == D("30000")                    # 30 min at 60,000/h
    assert run_.pricing_snapshot["rule_id"] is None              # the Start rule is chosen half-open too: not Night


@pytest.mark.parametrize("end_h,end_m,end_s,expected", [
    (1, 59, 59, ["Night"]),                 # ends inside the window
    (2, 0, 0, ["Night"]),                   # ends exactly at the excluded end: nothing is charged at Standard
    (2, 0, 1, ["Night", STD]),       # one second past it: a 1-second Standard piece (rounded up to a minute)
])
def test_stop_around_0200_charges_each_side_of_the_half_open_boundary(db, club, split, end_h, end_m, end_s, expected):
    night(db)
    db.commit()
    _, table = club
    s = run(db, table, L(1, 0, day=6), L(end_h, end_m, day=6, s=end_s))
    assert _names(s) == expected


def test_stop_at_02_00_01_bills_sixty_night_minutes_plus_one_standard_minute(db, club, split):
    night(db)
    db.commit()
    _, table = club
    s = run(db, table, L(1, 0, day=6), L(2, 0, day=6, s=1))      # 60 min 1 s -> 61 billable minutes
    assert seg_view(s) == [(60, "Night", D("40000.00")), (1, STD, D("1000.00"))]
    assert s.total_table_fee == D("41000")


def test_stop_at_02_00_00_is_exactly_sixty_night_minutes(db, club, split):
    night(db)
    db.commit()
    _, table = club
    s = run(db, table, L(1, 0, day=6), L(2, 0, day=6))
    assert seg_view(s) == [(60, "Night", D("40000.00"))]
    assert s.total_table_fee == D("40000")


def test_flag_off_keeps_the_old_inclusive_start_rule_at_02_00_00(db, club, monkeypatch):
    """Documented difference: with the flag OFF a session that starts exactly at 02:00:00 still gets Night
    (the old _matches treats the end time as inclusive). Only flag-on sessions use the half-open rule."""
    monkeypatch.setattr(config, "SPLIT_RATE_WINDOWS", False)
    night(db)
    db.commit()
    _, table = club
    s = run(db, table, L(2, 0, day=6), L(2, 30, day=6))
    assert s.pricing_snapshot["rule_type"] == "per_minute"
    assert s.total_table_fee == D("20000")                       # 30 min at the Night rate 40,000/h
    assert "windows" not in s.pricing_snapshot and "segments" not in s.pricing_snapshot
