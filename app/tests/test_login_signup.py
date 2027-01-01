# A deactivated account gets no token, and one e-mail address cannot sign up twice.
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.auth_provider.services.oauth_service import oauth_service
from app.tests.test_tenant_context import PW, Session, client, db, login, uid  # noqa: F401
from app.user.models.client import Client
from app.user.models.user import User


def _deactivate(db, name):
    db.get(User, uid(db, name)).is_active = False
    db.commit()


def test_deactivated_account_cannot_log_in(client, db):
    _deactivate(db, "amy")
    r = client.post("/auth/login", data={"username": "amy", "password": PW})
    assert r.status_code == 403 and "deactivated" in r.json()["detail"]
    assert "access_token" not in r.json()


def test_wrong_password_does_not_reveal_a_deactivated_account(client, db):
    _deactivate(db, "amy")
    r = client.post("/auth/login", data={"username": "amy", "password": "wrong-password"})
    assert r.status_code == 401 and r.json()["detail"] == "Invalid credentials"


def test_reactivated_account_can_log_in_again(client, db):
    _deactivate(db, "amy")
    db.get(User, uid(db, "amy")).is_active = True
    db.commit()
    assert login(client, "amy")


def test_social_sign_in_refuses_a_deactivated_account(client, db):
    _deactivate(db, "amy")
    with pytest.raises(HTTPException) as refused:
        oauth_service._issue_token(db.get(User, uid(db, "amy")))
    assert refused.value.status_code == 403


def _counts(db):
    db.expire_all()
    return db.scalar(select(func.count(User.id))), db.scalar(select(func.count(Client.id)))


@pytest.mark.parametrize("email", ["anna@example.com", "ANNA@Example.com"])
def test_sign_up_refuses_an_existing_email(client, db, email):
    before = _counts(db)
    r = client.post("/users/", json={"username": "newperson", "email": email, "password": PW,
                                     "tenant_name": "New farm", "phone_number": None,
                                     "first_name": None, "last_name": None})
    assert r.status_code == 400 and r.json()["detail"] == "Email already exists"
    assert _counts(db) == before                      # no half-created user or organisation


def test_admin_cannot_add_a_user_with_an_existing_email(client, db):
    r = client.post("/users/", headers=login(client, "anna"),
                    json={"username": "copy", "email": "Boss@example.com", "password": PW})
    assert r.status_code == 400 and r.json()["detail"] == "Email already exists"
