"""Organisation-wide emergency stop: scope, authorisation, latch, log and confirmation."""
from datetime import datetime, timedelta, timezone

import pytest

from app.hydro_system.models.actuator import HydroActuator
from app.hydro_system.models.actuator_log import HydroActuatorLog
from app.hydro_system.models.device import HydroDevice
from app.hydro_system.models.emergency_stop import HydroDeviceHeartbeat, HydroEmergencyStop
from app.hydro_system.models.irrigation import IrrigationSession
from app.hydro_system.services import emergency_stop_service
from app.hydro_system.services.automation_service import automation_service
from app.tests.test_hydro_isolation import api, farms  # noqa: F401 - fixtures
from app.tests.test_tenant_context import Session, client, db, login, uid  # noqa: F401


def _everything_on(db):
    db.query(HydroActuator).update({HydroActuator.current_state: True})
    db.commit()


def _online(db, *device_ids):
    for device_id in device_ids:
        db.merge(HydroDeviceHeartbeat(device_id=device_id, last_seen_at=datetime.now(timezone.utc)))
    db.commit()


def _actuator(db, actuator_id):
    db.expire_all()
    return db.get(HydroActuator, actuator_id)


def _stop(api, headers):
    r = api.post("/hydro/emergency-stop", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _report(api, headers, farm, state, **extra):
    r = api.post(f"/hydro/actuator/{farm['pump']}/reported-state", headers=headers,
                 json={"device_id": farm["device"], "reported_state": state, **extra})
    assert r.status_code == 200, r.text


def _get(api, headers, stop_id):
    return api.get(f"/hydro/emergency-stop/{stop_id}", headers=headers).json()


def _result(body, actuator_id):
    return next(a for d in body["devices"] for a in d["actuators"] if a["actuator_id"] == actuator_id)


def test_only_the_current_organisation_is_stopped(api, db, farms):
    _everything_on(db)
    _online(db, farms["A"]["device"], farms["B"]["device"])
    body = _stop(api, login(api, "boss"))

    assert [d["device_id"] for d in body["devices"]] == [farms["B"]["device"]]
    assert _actuator(db, farms["B"]["pump"]).current_state is False
    assert _actuator(db, farms["A"]["pump"]).current_state is True
    assert db.get(IrrigationSession, farms["A"]["session"]).status.value == "running"
    assert db.get(IrrigationSession, farms["B"]["session"]).status.value == "cancelled"
    # the other organisation is not latched either
    assert api.post(f"/hydro/actuator/{farms['A']['pump']}/on",
                    headers=login(api, "anna")).status_code == 200


def test_super_admin_only_stops_the_selected_organisation(api, db, farms):
    _everything_on(db)
    _stop(api, login(api, "root"))
    assert _actuator(db, farms["A"]["pump"]).current_state is True
    assert _actuator(db, farms["B"]["pump"]).current_state is True


def test_log_and_access_to_it(api, db, farms):
    body = _stop(api, login(api, "bill"))
    stop = db.get(HydroEmergencyStop, body["id"])
    assert (stop.initiated_by, stop.initiated_by_username, stop.client_id) == (uid(db, "bill"), "bill", "B")
    assert stop.created_at and stop.outcome == body["outcome"]
    log = db.query(HydroActuatorLog).filter_by(actuator_id=farms["B"]["pump"], source="emergency_stop").one()
    assert "bill" in log.note

    assert api.get(f"/hydro/emergency-stop/{stop.id}", headers=login(api, "anna")).status_code == 404
    assert api.get("/hydro/emergency-stop", headers=login(api, "anna")).json() == []
    assert api.post("/hydro/emergency-stop/release", headers=login(api, "anna")).status_code == 404
    assert api.post("/hydro/emergency-stop").status_code == 401


def test_offline_device_is_never_reported_as_stopped(api, db, farms):
    db.merge(HydroDeviceHeartbeat(device_id=farms["B"]["device"],
                                  last_seen_at=datetime.now(timezone.utc) - timedelta(minutes=10)))
    db.commit()
    _everything_on(db)
    body = _stop(api, login(api, "boss"))

    assert body["outcome"] == "incomplete"
    assert body["devices"][0]["online_at_request"] is False
    assert _result(body, farms["B"]["pump"])["status"] == "not_executed"
    assert "NOT executed: 1" in body["message"] and body["counts"]["confirmed"] == 0

    # it comes back while the stop is still active: it is told to switch off and can confirm late
    board = login(api, "boss")
    status = api.get("/hydro/status", headers=board).json()[0]["actuators"][0]
    assert status["current_state"] is False and status["emergency_stop_id"] == body["id"]
    _report(api, board, farms["B"], False)
    late = _get(api, board, body["id"])
    assert late["outcome"] == "all_confirmed"
    assert late["devices"][0]["online_at_request"] is False


def test_confirmation_comes_only_from_the_controller(api, db, farms):
    _everything_on(db)
    _online(db, farms["B"]["device"])
    board = login(api, "boss")
    body = _stop(api, board)
    assert body["outcome"] == "awaiting_confirmation"
    assert body["counts"] == {"confirmed": 0, "pending": 1, "not_executed": 0, "failed": 0}

    _report(api, login(api, "bill"), farms["B"], False)          # same organisation, not the controller
    assert _get(api, board, body["id"])["outcome"] == "awaiting_confirmation"

    _report(api, board, farms["B"], True)
    assert _result(_get(api, board, body["id"]), farms["B"]["pump"])["status"] == "failed"
    _report(api, board, farms["B"], False, error="relay stuck")
    assert _result(_get(api, board, body["id"]), farms["B"]["pump"])["status"] == "failed"

    _report(api, board, farms["B"], False)
    done = _get(api, board, body["id"])
    assert done["outcome"] == "all_confirmed" and _result(done, farms["B"]["pump"])["confirmed_at"]
    status = api.get("/hydro/status", headers=board).json()[0]["actuators"][0]
    assert status["emergency_stop_id"] is None and status["current_state"] is False


def test_silent_device_times_out_as_not_executed(api, db, farms):
    _online(db, farms["B"]["device"])
    body = _stop(api, login(api, "boss"))
    stop = db.get(HydroEmergencyStop, body["id"])
    stop.created_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.commit()

    emergency_stop_service.expire_pending(db)
    db.expire_all()
    stop = db.get(HydroEmergencyStop, body["id"])
    assert stop.outcome == "incomplete" and stop.results[0].status == "not_executed"


def test_nothing_can_be_switched_on_until_released(api, db, farms):
    b = farms["B"]
    boss = login(api, "boss")
    pump = db.get(HydroActuator, b["pump"])
    pump.manual_state = True
    db.commit()
    _stop(api, boss)
    assert _actuator(db, b["pump"]).manual_state is None

    for path, payload in (("on", None), ("manual", {"state": True})):
        r = api.post(f"/hydro/actuator/{b['pump']}/{path}", headers=boss, json=payload)
        assert r.status_code == 409, path
    assert api.post("/irrigation/sessions/start", headers=boss,
                    json={"actuator_id": b["pump"], "device_id": b["device"]}).status_code == 409
    api.post("/hydro/devices/location/Greenhouse/control?on=true", headers=boss)
    automation_service._apply_actuator_action(db, _actuator(db, b["pump"]), True)
    pump = _actuator(db, b["pump"])
    assert pump.current_state is False and pump.manual_state is None

    # even a row that says ON is never handed to a controller
    _everything_on(db)
    assert api.get("/hydro/status", headers=boss).json()[0]["actuators"][0]["current_state"] is False
    config = api.get("/hydro/config?device_id=esp-B", headers=boss).json()["actuators"][0]
    assert (config["state"], config["manual"]) == (False, False)

    assert api.post("/hydro/emergency-stop/release", headers=login(api, "bill")).status_code == 403
    db.query(HydroActuator).update({HydroActuator.current_state: False})
    db.commit()
    assert api.post("/hydro/emergency-stop/release", headers=boss).status_code == 200
    assert _actuator(db, b["pump"]).current_state is False           # release starts nothing
    assert api.post(f"/hydro/actuator/{b['pump']}/on", headers=boss).status_code == 200


def test_pressing_again_replaces_the_stop_and_keeps_the_latch(api, db, farms):
    boss = login(api, "boss")
    first, second = _stop(api, boss), _stop(api, boss)
    active = api.get("/hydro/emergency-stop?active=true", headers=boss).json()
    assert [s["id"] for s in active] == [second["id"]]
    assert len(api.get("/hydro/emergency-stop", headers=boss).json()) == 2
    assert _get(api, boss, first["id"])["active"] is False


def test_sliding_door_is_halted_not_moved(api, db, farms):
    b, boss = farms["B"], login(api, "boss")
    door = HydroActuator(type="sliding_door", name="roof", pin="7", port=7, device_id=b["device"],
                         current_state=True, reported_state=True)
    db.add(door)
    db.commit()
    door_id = door.id
    _online(db, b["device"])
    body = _stop(api, boss)
    assert _actuator(db, door_id).current_state is True              # position unchanged

    def poll():
        actuators = api.get("/hydro/status", headers=boss).json()[0]["actuators"]
        return next(a for a in actuators if a["id"] == door_id)

    assert poll()["pending_command"] == "stop"
    assert poll()["pending_command"] == "stop"                      # resent until confirmed

    def report(**extra):
        api.post(f"/hydro/actuator/{door_id}/reported-state", headers=boss,
                 json={"device_id": b["device"], "reported_state": True, **extra})

    report()                                                        # an ordinary move report
    assert _result(_get(api, boss, body["id"]), door_id)["status"] == "pending"
    report(emergency_stop_id=body["id"])
    assert _result(_get(api, boss, body["id"]), door_id)["status"] == "confirmed"
    assert poll()["pending_command"] == "stop"                      # door stays halted until release


def test_controller_requests_mark_it_online(api, db, farms):
    b = farms["B"]
    api.post("/sensor/data", headers=login(api, "bill"), json={"device_id": "esp-B", "data": {}})
    assert emergency_stop_service.last_seen(db, b["device"]) is None
    api.post("/sensor/data", headers=login(api, "boss"), json={"device_id": "esp-B", "data": {}})
    db.expire_all()
    assert emergency_stop_service.is_online(emergency_stop_service.last_seen(db, b["device"]))


def test_sliding_door_cannot_be_moved_either_way_while_stopped(api, db, farms):
    b, boss = farms["B"], login(api, "boss")
    door = HydroActuator(type="sliding_door", name="roof", pin="7", port=7, device_id=b["device"],
                         current_state=True, reported_state=True)
    db.add(door)
    db.commit()
    door_id = door.id
    _stop(api, boss)

    for path, payload in (("on", None), ("off", None), ("manual", {"state": False})):
        r = api.post(f"/hydro/actuator/{door_id}/{path}", headers=boss, json=payload)
        assert r.status_code == 409, path
    api.post("/hydro/devices/location/Greenhouse/control?on=false", headers=boss)
    automation_service._apply_actuator_action(db, _actuator(db, door_id), False)
    door = _actuator(db, door_id)
    assert door.current_state is True and door.manual_state is None


def test_controller_is_never_given_a_way_to_switch_back_on(api, db, farms):
    """Firmware prefers manual_state to current_state, and runs schedules itself when offline."""
    b, boss = farms["B"], login(api, "boss")
    door = HydroActuator(type="sliding_door", name="roof", pin="7", port=7, device_id=b["device"])
    db.add(door)
    db.commit()
    door_id = door.id
    _online(db, b["device"])
    body = _stop(api, boss)
    # an edit can still store a manual ON during a stop
    assert api.put(f"/actuators/{b['pump']}", headers=boss, json={"manual_state": True}).status_code == 200

    entry = api.get("/hydro/status", headers=boss).json()[0]
    pump = next(a for a in entry["actuators"] if a["id"] == b["pump"])
    assert (pump["manual_state"], pump["current_state"]) == (False, False)

    config = api.get("/hydro/config?device_id=esp-B", headers=boss).json()
    assert config["emergency_stop"] == {"id": body["id"]}
    assert all(a["schedules"] == [] and a["manual"] is False for a in config["actuators"])

    # the door stays halted even after it confirmed
    api.post(f"/hydro/actuator/{door_id}/reported-state", headers=boss,
             json={"device_id": b["device"], "reported_state": False, "emergency_stop_id": body["id"]})
    entry = api.get("/hydro/status", headers=boss).json()[0]
    door = next(a for a in entry["actuators"] if a["id"] == door_id)
    assert door["pending_command"] == "stop" and door["emergency_stop_id"] is None

    assert api.post("/hydro/emergency-stop/release", headers=boss).status_code == 200
    config = api.get("/hydro/config?device_id=esp-B", headers=boss).json()
    assert config["emergency_stop"] is None
    assert any(a["schedules"] for a in config["actuators"])
