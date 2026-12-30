# Two organisations must never reach each other's hydroponic data.
from datetime import date

import pytest

from app.camera_object_detection.routes import hardware_detection_router
from app.hydro_system.models.actuator import HydroActuator
from app.hydro_system.models.actuator_log import HydroActuatorLog
from app.hydro_system.models.device import HydroDevice
from app.hydro_system.models.flow_reading import HydroFlowReading
from app.hydro_system.models.irrigation import IrrigationSession, ZoneBaselineSettings
from app.hydro_system.models.plant import Plant
from app.hydro_system.models.plant_batch import PlantBatch
from app.hydro_system.models.schedule import HydroSchedule
from app.hydro_system.models.sensor_data import SensorData
from app.hydro_system.models.growth_plan import GrowthPlan
from app.hydro_system.routes import (actuator_router, batch_router, flow_reading_router, flow_sensor_router,
                                     growth_plan_router, irrigation_router, schedule_router, sensor_router,
                                     system_router)
from app.tests.test_tenant_context import Session, client, db, login, uid  # noqa: F401


@pytest.fixture()
def api(client):
    for module in (actuator_router, batch_router, flow_reading_router, flow_sensor_router, growth_plan_router,
                   irrigation_router, schedule_router, sensor_router, system_router, hardware_detection_router):
        client.app.include_router(module.router)
    return client


def _farm(db, org, owner):
    """One device with a pump, a schedule, readings, a session and a batch."""
    device = HydroDevice(name=f"{org} controller", device_id=f"esp-{org}", location="Greenhouse",
                         client_id=org, user_id=uid(db, owner), thresholds={"water_level_low": 30})
    db.add(device)
    db.flush()
    pump = HydroActuator(type="pump", name=f"{org} pump", pin="1", port=1, device_id=device.id)
    db.add(pump)
    db.flush()
    plant = db.query(Plant).first() or Plant(name="Lettuce")
    db.add(plant)
    db.flush()
    plan = db.query(GrowthPlan).first() or GrowthPlan(plant_id=plant.id, name="Standard", is_default=True)
    db.add(plan)
    db.flush()
    rows = {
        "schedule": HydroSchedule(actuator_id=pump.id, start_time=__import__("datetime").time(8),
                                  end_time=__import__("datetime").time(9)),
        "session": IrrigationSession(actuator_id=pump.id, device_id=device.id, zone_id=device.id),
        "batch": PlantBatch(plant_id=plant.id, plan_id=plan.id, zone_id=device.id, start_date=date.today()),
    }
    db.add_all(rows.values())
    db.add_all([SensorData(device_id=device.id, water_level=50 if org == "A" else 77),
                HydroFlowReading(actuator_id=pump.id, device_id=device.id, flow_rate=2.0),
                HydroActuatorLog(actuator_id=pump.id, action="on", state="ON", source="user")])
    db.commit()
    return {"device": device.id, "pump": pump.id, "plant": plant.id, "plan": plan.id,
            **{k: v.id for k, v in rows.items()}}


@pytest.fixture()
def farms(api, db):
    return {"A": _farm(db, "A", "anna"), "B": _farm(db, "B", "boss")}


def _attacks(a):
    """Every way of reaching organisation A's rows by id."""
    d, p, s, i, b = a["device"], a["pump"], a["schedule"], a["session"], a["batch"]
    new_schedule = {"actuator_id": p, "start_time": "10:00:00", "end_time": "11:00:00"}
    new_pump = {"name": "x", "type": "pump", "port": 9, "pin": "9", "device_id": d}
    return [
        ("get", f"/actuators/{p}", None), ("get", f"/actuators/device/{d}", None),
        ("post", "/actuators/", new_pump), ("post", "/actuators/bulk", [new_pump]),
        ("put", f"/actuators/{p}", {"name": "mine now"}), ("patch", f"/actuators/{p}", {"name": "mine now"}),
        ("delete", f"/actuators/{p}", None),
        ("post", "/schedules/", new_schedule), ("post", "/schedules/bulk", [new_schedule]),
        ("get", f"/schedules/{s}", None), ("get", f"/schedules/actuator/{p}", None),
        ("patch", f"/schedules/{s}", {"is_active": False}), ("delete", f"/schedules/{s}", None),
        ("get", f"/sensor/thresholds/{d}", None), ("post", f"/sensor/thresholds/{d}", {"water_level_low": 1}),
        ("post", "/sensor/data", {"device_id": d, "data": {"water_level": 1}}),
        ("post", "/sensor/data", {"device_id": "esp-A", "data": {"water_level": 1}}),
        ("post", "/hydro/flow-readings", {"actuator_id": p, "flow_rate": 9}),
        ("get", f"/hydro/flow-readings/actuator/{p}/latest", None),
        ("get", f"/hydro/flow-readings/actuator/{p}/history", None),
        ("get", f"/flow-sensors/{p}/statistics", None),
        ("post", "/irrigation/sessions/start", {"actuator_id": p, "device_id": d}),
        ("post", f"/irrigation/sessions/{i}/stop", {}), ("get", f"/irrigation/sessions/{i}", None),
        ("get", f"/irrigation/efficiency?zone_id={d}", None), ("get", f"/irrigation/baseline?zone_id={d}", None),
        ("put", f"/irrigation/baseline?zone_id={d}", {"area_m2": 1}),
        ("get", f"/batches/{b}", None), ("put", f"/batches/{b}", {"status": "failed"}),
        ("delete", f"/batches/{b}", None), ("post", f"/batches/{b}/set-stage/1", None),
        ("post", "/batches", {"plant_id": a["plant"], "zone_id": d, "start_date": str(date.today())}),
        ("post", f"/hydro/actuator/{p}/on", None), ("post", f"/hydro/actuator/{p}/off", None),
        ("post", f"/hydro/actuator/{p}/stop", None), ("post", f"/hydro/actuator/{p}/manual", {"state": True}),
        ("post", f"/hydro/actuator/{p}/reported-state", {"device_id": d, "reported_state": True}),
        ("get", "/hydro/config?device_id=esp-A", None),
        ("get", f"/hydro/devices/{d}", None), ("put", f"/hydro/devices/{d}", {"name": "mine"}),
        ("delete", f"/hydro/devices/{d}", None), ("post", f"/hydro/devices/{d}/activate", None),
        ("post", f"/hydro/devices/{d}/deactivate", None),
        ("post", "/hardware-detection/inventory",
         {"location": "Greenhouse", "hardware_type": "pump", "hydro_actuator_id": p}),
    ]


def _snapshot(db):
    db.expire_all()
    return {model.__name__: sorted(
        str({c.name: getattr(r, c.name) for c in model.__table__.columns}) for r in db.query(model))
        for model in (HydroDevice, HydroActuator, HydroSchedule, IrrigationSession, PlantBatch,
                      SensorData, HydroFlowReading, ZoneBaselineSettings, HydroActuatorLog)}


@pytest.mark.parametrize("intruder", ["bill", "boss"])          # ordinary member and admin of B
def test_other_organisation_cannot_read_or_change_anything(api, db, farms, intruder):
    headers = login(api, intruder)
    before = _snapshot(db)
    leaks = []
    for method, url, body in _attacks(farms["A"]):
        r = api.request(method.upper(), url, headers=headers, json=body)
        if r.status_code not in (403, 404):
            leaks.append(f"{method} {url} -> {r.status_code}")
    assert leaks == []
    assert _snapshot(db) == before


def test_lists_only_show_the_callers_organisation(api, db, farms):
    b, headers = farms["B"], login(api, "bill")

    def get(url):
        r = api.get(url, headers=headers)
        assert r.status_code == 200, f"{url}: {r.status_code} {r.text}"
        return r.json()

    assert [d["id"] for d in get("/hydro/devices")] == [b["device"]]
    assert get(f"/hydro/devices?user_id={uid(db, 'anna')}") == []
    assert [s["water_level"] for s in get("/sensor/data")] == [77]
    assert [s["water_level"] for s in get("/sensor/water-level/history")] == [77]
    assert [d["device_id"] for d in get("/sensor/water-level/status")["devices"]] == ["esp-B"]
    assert get("/sensor/water-level/consumption")["consumption_rate"] is None          # one point: B's only
    assert [s["device_id"] for s in get("/hydro/status")] == [b["device"]]
    assert list(get("/hydro/flow-readings/location/Greenhouse/latest")) == [str(b["pump"])]
    assert [s["id"] for s in get("/irrigation/sessions")["results"]] == [b["session"]]
    a = farms["A"]
    for query in (f"zone_id={a['device']}", f"device_id={a['device']}", f"actuator_id={a['pump']}"):
        assert get(f"/irrigation/sessions?{query}")["total"] == 0
        assert get(f"/irrigation/statistics?{query}")["sessions"] == 0
    assert [x["id"] for x in get("/batches")] == [b["batch"]]
    assert {x["actuator_id"] for x in get("/hydro/actuator-logs/")} == {b["pump"]}
    assert get(f"/hydro/actuator-logs/?actuator_id={a['pump']}") == []
    assert get(f"/hydro/actuator-logs/?device_id={a['device']}") == []
    assert [p["batch_count"] for p in get(f"/growth-plans/plant/{b['plant']}")] == [1]


def test_owners_keep_working(api, db, farms):
    a = farms["A"]
    for name in ("amy", "anna", "root"):
        headers = login(api, name)
        for url in (f"/actuators/{a['pump']}", f"/schedules/{a['schedule']}", f"/sensor/thresholds/{a['device']}",
                    f"/irrigation/sessions/{a['session']}", f"/irrigation/baseline?zone_id={a['device']}",
                    f"/batches/{a['batch']}", "/hydro/actuator-logs/"):
            r = api.get(url, headers=headers)
            assert r.status_code == 200, f"{name} {url}: {r.status_code} {r.text}"
    headers = login(api, "amy")
    assert api.post(f"/hydro/actuator/{a['pump']}/on", headers=headers).status_code == 200
    assert api.post("/sensor/data", headers=headers,
                    json={"device_id": "esp-A", "data": {"water_level": 40}}).status_code == 200
    r = api.post("/schedules/", headers=headers,
                 json={"actuator_id": a["pump"], "start_time": "10:00:00", "end_time": "11:00:00"})
    assert r.status_code == 200
    assert api.patch(f"/actuators/{a['pump']}", headers=headers, json={"name": "Main"}).status_code == 200
    assert {x["id"] for x in api.get("/batches", headers=login(api, "root")).json()} == {
        farms["A"]["batch"], farms["B"]["batch"]}


def test_emergency_stop_leaves_other_organisations_running(api, db, farms):
    db.query(HydroActuator).update({HydroActuator.current_state: True})
    db.commit()
    r = api.post("/hydro/emergency-stop", headers=login(api, "boss"))
    assert r.status_code == 200 and r.json()["devices_stopped"] == [farms["B"]["device"]]
    db.expire_all()
    assert db.get(HydroActuator, farms["A"]["pump"]).current_state is True
    assert db.get(HydroActuator, farms["B"]["pump"]).current_state is False


def test_location_control_and_scheduler(api, db, farms):
    headers = login(api, "boss")
    r = api.post("/hydro/devices/location/Greenhouse/control?on=true", headers=headers)
    assert [d["device_id"] for d in r.json()["details"]] == [farms["B"]["device"]]
    for action in ("start", "stop", "restart"):
        assert api.post(f"/hydro/scheduler/{action}", headers=headers).status_code == 403


def test_owner_cannot_move_device_to_another_organisation(api, db, farms):
    a, headers = farms["A"], login(api, "anna")
    assert api.put(f"/hydro/devices/{a['device']}", headers=headers, json={"client_id": "B"}).status_code == 403
    r = api.put(f"/hydro/devices/{a['device']}", headers=headers, json={"client_id": None, "name": "North"})
    assert r.status_code == 200
    db.expire_all()
    device = db.get(HydroDevice, a["device"])
    assert (device.client_id, device.name) == ("A", "North")


def test_batch_cannot_be_moved_onto_another_organisations_zone(api, farms):
    r = api.put(f"/batches/{farms['B']['batch']}", headers=login(api, "boss"),
                json={"zone_id": farms["A"]["device"]})
    assert r.status_code == 403


def test_camera_module_shows_only_own_hydro_data(api, farms):
    a, b, headers = farms["A"], farms["B"], login(api, "bill")
    base = "/hardware-detection"
    synced = api.post(f"{base}/inventory/sync/Greenhouse", headers=headers).json()
    assert {i["hydro_device_id"] for i in synced} == {b["device"]}
    api.post(f"{base}/inventory/sync/Greenhouse", headers=login(api, "amy"))
    status = api.get(f"{base}/location/Greenhouse/status", headers=headers).json()
    assert status["total_expected"] == 2                       # B's controller and pump only
    report = api.get(f"{base}/hydro-integration/location/Greenhouse/health", headers=headers).json()
    assert [d["id"] for d in report["hydro_system"]["devices"]] == [b["device"]]
    setup = api.post(f"{base}/hydro-integration/location/Greenhouse/setup-inventory", headers=headers).json()
    assert {i["hydro_device_id"] for i in setup["items"]} == {b["device"]}
    assert a["device"] not in {i["hydro_device_id"] for i in setup["items"]}
