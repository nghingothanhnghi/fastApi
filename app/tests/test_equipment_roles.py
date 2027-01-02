# Which roles may change hydroponic equipment, including the reported case:
# an admin elsewhere who was invited into this organisation as a moderator.
import pytest

from app.hydro_system.models.actuator import HydroActuator
from app.hydro_system.models.device import HydroDevice
from app.tests.test_hydro_isolation import api, farms, login  # noqa: F401 - fixtures
from app.tests.test_tenant_context import Session, client, db, mails  # noqa: F401 - fixtures
from app.user.models.membership import Membership, MembershipRole
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole


def _role(db, name):
    role = db.query(Role).filter_by(name=name).first()
    if not role:
        role = Role(name=name, display_name=name.title())
        db.add(role)
        db.flush()
    return role


def _set_role(db, username, name):
    user = db.query(User).filter_by(username=username).one()
    db.query(UserRole).filter_by(user_id=user.id).delete()
    db.add(UserRole(user_id=user.id, role_id=_role(db, name).id))
    db.commit()


def _guest_moderator(api, db, farms):
    """boss-like case: admin of organisation B, moderator inside organisation A."""
    home = db.query(User).filter_by(username="anna").one().home_client_id
    guest = db.query(User).filter_by(username="bill").one()
    _set_role(db, "bill", "admin")
    membership = Membership(user_id=guest.id, client_id=home)
    db.add(membership)
    db.flush()
    db.add(MembershipRole(membership_id=membership.id, role_id=_role(db, "moderator").id))
    db.commit()
    headers = login(api, "bill")
    token = api.post("/auth/switch-tenant", json={"client_id": home}, headers=headers)
    assert token.status_code == 200, token.text
    return {"Authorization": f"Bearer {token.json()['access_token']}"}


def _writes(api, headers, ids):
    d, a = ids["device"], ids["pump"]
    new = {"device_id": "added", "name": "Added", "type": "esp32"}
    return {
        "add device": api.post("/hydro/devices", json=new, headers=headers),
        "edit device": api.put(f"/hydro/devices/{d}", json={"name": "Renamed"}, headers=headers),
        "deactivate device": api.post(f"/hydro/devices/{d}/deactivate", headers=headers),
        "add actuator": api.post("/actuators/", json={"type": "light", "name": "Lamp", "device_id": d, "port": 9, "pin": "9"},
                                 headers=headers),
        "edit actuator": api.patch(f"/actuators/{a}", json={"name": "Renamed"}, headers=headers),
        "add schedule": api.post("/schedules/", json={"actuator_id": a, "start_time": "06:00", "end_time": "07:00"},
                                 headers=headers),
        "thresholds": api.post(f"/sensor/thresholds/{d}", json={"light_min": 1}, headers=headers),
    }


def _deletes(api, headers, ids):
    return {"delete actuator": api.delete(f"/actuators/{ids['pump']}", headers=headers),
            "delete device": api.delete(f"/hydro/devices/{ids['device']}", headers=headers)}


def _assert_all_refused(responses):
    assert {name: r.status_code for name, r in responses.items()} == {name: 403 for name in responses}


@pytest.mark.parametrize("role", ["moderator", "user"])
def test_moderators_and_users_cannot_change_equipment(api, db, farms, role):
    _set_role(db, "anna", role)
    headers = login(api, "anna")
    _assert_all_refused({**_writes(api, headers, farms["A"]), **_deletes(api, headers, farms["A"])})
    db.expire_all()
    assert db.get(HydroActuator, farms["A"]["pump"]) and db.get(HydroDevice, farms["A"]["device"])


def test_admin_elsewhere_is_only_a_moderator_here(api, db, farms):
    headers = _guest_moderator(api, db, farms)
    _assert_all_refused({**_writes(api, headers, farms["A"]), **_deletes(api, headers, farms["A"])})
    assert api.get(f"/actuators/{farms['A']['pump']}", headers=headers).status_code == 200


def test_manager_edits_but_does_not_delete(api, db, farms):
    _set_role(db, "anna", "manager")
    headers = login(api, "anna")
    failed = {name: r.text for name, r in _writes(api, headers, farms["A"]).items() if r.status_code >= 300}
    assert not failed
    _assert_all_refused(_deletes(api, headers, farms["A"]))


def test_admin_deletes(api, db, farms):
    codes = {name: r.status_code for name, r in _deletes(api, login(api, "anna"), farms["A"]).items()}
    assert codes == {"delete actuator": 200, "delete device": 200}


@pytest.mark.parametrize("role", ["moderator", "user"])
def test_switching_stays_open_to_every_member(api, db, farms, role):
    _set_role(db, "anna", role)
    headers = login(api, "anna")
    assert api.post(f"/hydro/actuator/{farms['A']['pump']}/on", headers=headers).status_code == 200
    assert api.post("/hydro/emergency-stop", headers=headers).status_code == 200


def test_registered_board_keeps_booting_without_edit_rights(api, db, farms):
    device = db.get(HydroDevice, farms["A"]["device"])
    device.location = "Greenhouse A"
    db.commit()
    _set_role(db, "anna", "user")
    headers = login(api, "anna")
    again = api.post("/hydro/devices", headers=headers,
                     json={"device_id": device.device_id, "name": "Board", "type": "controller"})
    assert again.status_code == 400 and "already exists" in again.json()["detail"]
    same = api.put(f"/hydro/devices/{device.id}", json={"location": "Greenhouse A"}, headers=headers)
    assert same.status_code == 200
    moved = api.put(f"/hydro/devices/{device.id}", json={"location": "Elsewhere"}, headers=headers)
    assert moved.status_code == 403


def _record_writes(api, headers, ids):
    """Growing batches, irrigation sessions and baselines."""
    d, b = ids["device"], ids["batch"]
    return {
        "add batch": api.post("/batches", json={"plant_id": ids["plant"], "zone_id": d,
                                                "start_date": "2027-01-01"}, headers=headers),
        "edit batch": api.put(f"/batches/{b}", json={"status": "failed"}, headers=headers),
        "set stage": api.post(f"/batches/{b}/set-stage/1", headers=headers),
        "start irrigation": api.post("/irrigation/sessions/start",
                                     json={"actuator_id": ids["pump"], "device_id": d}, headers=headers),
        "stop irrigation": api.post(f"/irrigation/sessions/{ids['session']}/stop", json={}, headers=headers),
        "baseline": api.put(f"/irrigation/baseline?zone_id={d}", json={"area_m2": 2}, headers=headers),
    }


@pytest.mark.parametrize("role", ["moderator", "user"])
def test_moderators_and_users_cannot_change_batches_or_irrigation(api, db, farms, role):
    _set_role(db, "anna", role)
    headers, a = login(api, "anna"), farms["A"]
    _assert_all_refused({**_record_writes(api, headers, a),
                         "delete batch": api.delete(f"/batches/{a['batch']}", headers=headers)})
    for url in (f"/batches/{a['batch']}", f"/irrigation/sessions/{a['session']}",
                f"/irrigation/baseline?zone_id={a['device']}"):
        assert api.get(url, headers=headers).status_code == 200, url


def test_manager_changes_batches_and_irrigation_but_cannot_delete(api, db, farms):
    _set_role(db, "anna", "manager")
    headers = login(api, "anna")
    codes = {name: r.status_code for name, r in _record_writes(api, headers, farms["A"]).items()}
    assert 403 not in codes.values(), codes
    assert api.delete(f"/batches/{farms['A']['batch']}", headers=headers).status_code == 403


def test_admin_deletes_a_batch(api, db, farms):
    assert api.delete(f"/batches/{farms['A']['batch']}", headers=login(api, "anna")).status_code == 204
