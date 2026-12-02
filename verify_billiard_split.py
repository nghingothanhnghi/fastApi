"""Read-only verification for the rate-window split release (roadmap item J, step 2).

Run it against a COPY of the production database, never the live one. It never writes: the session is
rolled back at the end and the database is put in read-only mode where the backend supports it.

    python verify_billiard_split.py check   --confirm-copy [--report report.json] [--now 2026-12-02T03:00:00+00:00]
    python verify_billiard_split.py dump    --confirm-copy --out bills.json       [--now ...]
    python verify_billiard_split.py compare previous.json new.json

`check`   integrity checks of the NEW code on the copy: for every existing session the new fee function must
          give exactly what the previous calculation gives, the bill must be built from stored values, no session
          may have frozen windows yet, and the schema must already contain every column the models need.
`dump`    writes every bill, every live board row and a grid of price quotes to JSON. It only uses functions that
          exist in the previous release too, so the SAME script runs in a checkout of the previous release and in
          the new code against the SAME copy; `compare` then diffs the two files.
`compare` the legacy fields must be identical; the only differences allowed are the new fields table_segments and
          table_fee_rounding (bill) and segments and rounding (quote), which must be null for existing sessions.

Run it with BILLIARD_SPLIT_RATE_WINDOWS unset or false. DATABASE_URL and SECRET_KEY come from the environment, as for
the app. Output holds ids, categories and amounts only (no names, no customer data).
"""
import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

NEW_BILL_KEYS = {"table_segments", "table_fee_rounding"}
NEW_QUOTE_KEYS = {"segments", "rounding"}
QUOTE_MINUTES = (15, 45, 90, 165, 400)


def _load_all_models():
    """Import every app/**/models/*.py so the User relationships resolve (main.py does this in production)."""
    import importlib
    from pathlib import Path
    import app
    root = Path(list(app.__path__)[0]).resolve()
    for path in sorted(root.rglob("*.py")):
        parts = ("app", *path.relative_to(root).with_suffix("").parts)
        if "models" not in parts[:-1] or "tests" in parts or path.stem == "__init__":
            continue
        try:
            importlib.import_module(".".join(parts))
        except Exception:
            continue


def _imports():
    _load_all_models()
    from sqlalchemy import inspect, text
    from app.database import Base, SessionLocal, engine
    import app.billiard.models  # noqa: F401  (registers the tables)
    from app.billiard import config
    from app.billiard.models import BilliardPackage, BilliardTable, SessionStatus, TableSession
    from app.billiard.services import billing_service as billing_module
    from app.billiard.services import table_service as table_module
    from app.billiard.services.session_service import session_service
    from app.billiard.utils.billing import billable_minutes
    return SimpleNamespace(
        inspect=inspect, text=text, Base=Base, SessionLocal=SessionLocal, engine=engine, config=config,
        BilliardPackage=BilliardPackage, BilliardTable=BilliardTable, SessionStatus=SessionStatus,
        TableSession=TableSession, billing=billing_module.billing_service, table_module=table_module,
        session_service=session_service, billable_minutes=billable_minutes,
    )


def _read_only(m, db):
    dialect = m.engine.dialect.name
    if dialect == "sqlite":
        db.execute(m.text("PRAGMA query_only = ON"))
    elif dialect == "postgresql":
        db.execute(m.text("SET TRANSACTION READ ONLY"))
    elif dialect in ("mysql", "mariadb"):
        db.execute(m.text("SET SESSION TRANSACTION READ ONLY"))
    return dialect


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "value") and not isinstance(value, (str, int, float)):
        return value.value
    return value


def _parse_now(text):
    return datetime.fromisoformat(text).astimezone(timezone.utc) if text else datetime.now(timezone.utc)


def _guard(args):
    if not args.confirm_copy:
        sys.exit("Refusing to run: pass --confirm-copy to confirm DATABASE_URL points at a COPY of the data.")


def _old_fee(m, s, end):
    """The previous calculation, spelled out: billable minutes, then the single-rule fee from the snapshot."""
    minutes = m.billable_minutes(s.start_time, end)
    return minutes, m.billing.table_fee(s, minutes)


def _categories(s, bill):
    snap = s.pricing_snapshot or {}
    return {
        "status": s.status.value,
        "rule_type": snap.get("rule_type") or s.billing_policy or "unknown",
        "package": "package" if s.package_snapshot else "no_package",
        "overtime": "overtime" if (bill.get("overtime_minutes") or 0) > 0 else "no_overtime",
        "discount": "discount" if (s.discount or 0) > 0 else "no_discount",
        "review": s.billing_review_state or "none",
        "payment": s.payment_state.value,
    }


# ---------------------------------------------------------------------------- dump

def build_dump(m, db, now):
    out = {"version": 1, "now": now.isoformat(), "flag": bool(getattr(m.config, "SPLIT_RATE_WINDOWS", False)),
           "sessions": {}, "board": [], "quotes": {}}
    sessions = db.query(m.TableSession).order_by(m.TableSession.id).all()
    for s in sessions:
        entry = {"status": s.status.value, "payment_state": s.payment_state.value,
                 "stored": _jsonable({
                     "duration_minutes": s.duration_minutes, "total_table_fee": s.total_table_fee,
                     "total_product_fee": s.total_product_fee, "discount": s.discount, "grand_total": s.grand_total}),
                 "bill": _jsonable(m.session_service.build_bill(s))}
        if s.status == m.SessionStatus.ACTIVE:
            minutes, fee = _old_fee(m, s, now)
            entry["live"] = {"minutes": minutes, "table_fee": str(fee)}
        elif s.status == m.SessionStatus.COMPLETED and s.end_time is not None:
            minutes, fee = _old_fee(m, s, s.end_time)
            entry["recomputed"] = {"minutes": minutes, "table_fee": str(fee)}
        out["sessions"][str(s.id)] = entry

    class _Clock(datetime):                      # the board reads the clock: freeze it so two runs are comparable
        @classmethod
        def now(cls, tz=None):
            return now if tz is None else now.astimezone(tz)
    original = m.table_module.datetime
    m.table_module.datetime = _Clock
    try:
        everyone = SimpleNamespace(is_super_admin=lambda: True, client_id=None, id=0)
        out["board"] = _jsonable(sorted(m.table_module.table_service.get_active_tables(db, everyone), key=lambda r: r["session_id"]))
    finally:
        m.table_module.datetime = original

    club_tz = ZoneInfo(m.config.TIMEZONE)
    base_day = now.astimezone(club_tz).date()
    slots = [(h, mi) for h in (3, 9, 13, 17, 19, 21, 23) for mi in (0, 30)]
    tables = db.query(m.BilliardTable).order_by(m.BilliardTable.id).all()
    packages = db.query(m.BilliardPackage).filter(m.BilliardPackage.is_active.is_(True)).order_by(m.BilliardPackage.id).all()
    for table in tables:
        for offset in (0, 4):                    # a weekday and a different weekday
            day = base_day - timedelta(days=offset)
            for h, mi in slots:
                at = datetime(day.year, day.month, day.day, h, mi, tzinfo=club_tz)
                for minutes in QUOTE_MINUTES:
                    key = f"t{table.id}|{at.isoformat()}|{minutes}|plain"
                    out["quotes"][key] = _jsonable(m.billing.preview_fee(db, table, at, minutes))
                    if minutes in (45, 165):
                        for pkg in packages:
                            if pkg.client_id == table.client_id:
                                out["quotes"][f"t{table.id}|{at.isoformat()}|{minutes}|pkg{pkg.id}"] = _jsonable(
                                    m.billing.preview_fee(db, table, at, minutes, package=pkg))
    return out


# ---------------------------------------------------------------------------- compare

def compare_dumps(old, new):
    problems, stats = [], Counter()

    def diff(path, a, b, ignore=()):
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                if key in ignore:
                    continue
                if key not in a or key not in b:
                    problems.append(f"{path}.{key}: present on one side only")
                else:
                    diff(f"{path}.{key}", a[key], b[key])
        elif a != b:
            problems.append(f"{path}: {a!r} != {b!r}")

    if set(old["sessions"]) != set(new["sessions"]):
        problems.append("the two dumps do not hold the same sessions: not the same database copy")
    for sid in sorted(set(old["sessions"]) & set(new["sessions"]), key=int):
        a, b = old["sessions"][sid], new["sessions"][sid]
        for key in NEW_BILL_KEYS:
            if b["bill"].get(key) is not None:
                problems.append(f"session {sid}: new bill field {key} must be null for an existing session, got {b['bill'][key]!r}")
        stats["sessions compared"] += 1
        stats[f"  {a['status']}"] += 1
        stats[f"  payment {a['payment_state']}"] += 1
        diff(f"session {sid}", {k: v for k, v in a.items() if k != "bill"} | {"bill": {k: v for k, v in a["bill"].items() if k not in NEW_BILL_KEYS}},
             {k: v for k, v in b.items() if k != "bill"} | {"bill": {k: v for k, v in b["bill"].items() if k not in NEW_BILL_KEYS}})
    if old["board"] != new["board"]:
        problems.append("the live board differs")
    stats["live board rows compared"] = len(new["board"])
    if set(old["quotes"]) != set(new["quotes"]):
        problems.append("the two dumps do not hold the same quote grid")
    for key in sorted(set(old["quotes"]) & set(new["quotes"])):
        for k in NEW_QUOTE_KEYS:
            if new["quotes"][key].get(k) is not None:
                problems.append(f"quote {key}: new field {k} must be null with the flag off")
        diff(f"quote {key}", {k: v for k, v in old["quotes"][key].items() if k not in NEW_QUOTE_KEYS},
             {k: v for k, v in new["quotes"][key].items() if k not in NEW_QUOTE_KEYS})
    stats["quotes compared"] = len(new["quotes"])
    return problems, stats


# ---------------------------------------------------------------------------- check

def run_check(m, db, now):
    report = {"flag": bool(m.config.SPLIT_RATE_WINDOWS), "now": now.isoformat(), "failures": [], "notes": [], "categories": {}}
    fails, notes = report["failures"], report["notes"]
    if report["flag"]:
        notes.append("BILLIARD_SPLIT_RATE_WINDOWS is ON in this process: run the check with it off to prove flag-off behaviour.")

    # 1. the schema: the new code needs no new column (the windows live in the existing JSON column)
    insp = m.inspect(m.engine)
    missing = []
    for table in m.Base.metadata.sorted_tables:
        if not table.name.startswith(("billiard_", "table_", "session_", "game_", "device_")):
            continue
        if not insp.has_table(table.name):
            missing.append(f"{table.name} (whole table)")
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        missing += [f"{table.name}.{c.name}" for c in table.columns if c.name not in have]
    report["schema_missing"] = missing
    if missing:
        notes.append("The copy lacks columns the models expect (earlier migrations not applied?): " + ", ".join(missing[:20]))
    if "pricing_snapshot" in {c["name"] for c in insp.get_columns("table_sessions")}:
        report["j_needs_new_columns"] = False

    # 2. every session
    counters, drift = Counter(), defaultdict(list)
    sessions = db.query(m.TableSession).order_by(m.TableSession.id).all()
    for s in sessions:
        bill = m.session_service.build_bill(s)
        cat = _categories(s, bill)
        for k, v in cat.items():
            counters[(k, v)] += 1
        counters[("total", "sessions")] += 1
        snap = s.pricing_snapshot or {}
        if "windows" in snap or "segments" in snap:
            fails.append(f"session {s.id}: already has frozen windows/segments (was the flag ever on?)")
        for k in NEW_BILL_KEYS:
            if bill.get(k) is not None:
                fails.append(f"session {s.id}: bill field {k} should be null, got {bill[k]!r}")
        # the bill is built from stored values (paid bills must never be recomputed)
        if bill["total_table_fee"] != s.total_table_fee or bill["grand_total"] != s.grand_total:
            fails.append(f"session {s.id}: the bill does not show the stored totals")
        if s.grand_total != s.total_table_fee + s.total_product_fee - (s.discount or 0):
            drift["grand_total != table + products - discount (stored data)"].append(s.id)
        end = s.end_time if s.status == m.SessionStatus.COMPLETED and s.end_time is not None else (now if s.status == m.SessionStatus.ACTIVE else None)
        if end is None:
            continue
        old_minutes, old_fee = _old_fee(m, s, end)
        new = m.billing.session_fee(s, end)
        counters[("compared", "new fee vs previous calculation")] += 1
        if (new.minutes, new.fee) != (old_minutes, old_fee) or new.segments is not None:
            fails.append(f"session {s.id}: NEW session_fee {new.minutes} min / {new.fee} differs from the previous "
                         f"calculation {old_minutes} min / {old_fee}")
        if s.status == m.SessionStatus.COMPLETED:
            if s.total_table_fee != old_fee:
                drift["stored total_table_fee != recomputed (existing data, not caused by J)"].append(s.id)
            if s.duration_minutes != old_minutes:
                drift["stored duration_minutes != recomputed (existing data, not caused by J)"].append(s.id)
    report["categories"] = {f"{k}={v}": n for (k, v), n in sorted(counters.items())}
    report["pre_existing_drift"] = {k: {"count": len(v), "session_ids_sample": v[:15]} for k, v in drift.items()}
    return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="mode", required=True)
    for name in ("check", "dump"):
        sp = sub.add_parser(name)
        sp.add_argument("--confirm-copy", action="store_true", help="confirm DATABASE_URL is a COPY of production")
        sp.add_argument("--now", help="ISO time used for live totals (default: now)")
        if name == "check":
            sp.add_argument("--report", help="write the JSON report here")
        else:
            sp.add_argument("--out", required=True)
    cp = sub.add_parser("compare")
    cp.add_argument("previous")
    cp.add_argument("new")
    args = p.parse_args(argv)

    if args.mode == "compare":
        with open(args.previous) as f1, open(args.new) as f2:
            problems, stats = compare_dumps(json.load(f1), json.load(f2))
        print("\n".join(f"{k}: {v}" for k, v in stats.items()))
        print(f"\n{len(problems)} difference(s)")
        for line in problems[:50]:
            print("  -", line)
        return 1 if problems else 0

    _guard(args)
    m = _imports()
    now = _parse_now(args.now)
    db = m.SessionLocal()
    try:
        dialect = _read_only(m, db)
        print(f"database backend: {dialect}; flag BILLIARD_SPLIT_RATE_WINDOWS = {getattr(m.config, 'SPLIT_RATE_WINDOWS', 'n/a (previous release)')}")
        if args.mode == "dump":
            data = build_dump(m, db, now)
            with open(args.out, "w") as f:
                json.dump(data, f, indent=1, sort_keys=True, default=str)
            print(f"wrote {args.out}: {len(data['sessions'])} sessions, {len(data['board'])} board rows, {len(data['quotes'])} quotes")
            return 0
        report = run_check(m, db, now)
    finally:
        db.rollback()
        db.close()

    print(f"\nsessions: {report['categories'].get('total=sessions', 0)}   compared with the previous calculation: "
          f"{report['categories'].get('compared=new fee vs previous calculation', 0)}")
    for key, n in report["categories"].items():
        if not key.startswith(("total=", "compared=")):
            print(f"  {key:42s} {n}")
    for note in report["notes"]:
        print("NOTE:", note)
    for name, info in report["pre_existing_drift"].items():
        print(f"INFO (pre-existing): {info['count']} x {name}; ids {info['session_ids_sample']}")
    print(f"\n{len(report['failures'])} failure(s)")
    for line in report["failures"][:50]:
        print("  -", line)
    if args.report:
        with open(args.report, "w") as f:
            json.dump(report, f, indent=1, sort_keys=True)
        print("report:", args.report)
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
