# app/tests/test_product_cms_tenancy.py
# Products and CMS content belong to one tenant: nobody else can see or change them.
import os
import tempfile

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/tenancy_test_import.db")
os.environ.setdefault("OPENAI_API_KEY", "test")
os.environ.setdefault("SECRET_KEY", "test")

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.tests._load_models  # noqa: F401
import app.init_db  # noqa: F401
from app.cms.routes import cms_router
from app.database import Base, get_db
from app.product.routes.product_router import router as product_router
from app.user.models.role import Role
from app.user.models.user import User
from app.user.models.user_role import UserRole
from app.user.utils import token as token_utils


class FakeUser:
    is_active = True

    def __init__(self, id, client_id, *roles):
        self.id, self.client_id, self.roles = id, client_id, set(roles)

    def is_super_admin(self):
        return "super_admin" in self.roles

    def has_role(self, role):
        return getattr(role, "value", role) in self.roles


USERS = {
    "root": FakeUser(1, "platform", "super_admin"),
    "a": FakeUser(2, "a", "admin"),
    "a_manager": FakeUser(3, "a", "manager"),
    "a_staff": FakeUser(4, "a", "user"),
    "b": FakeUser(5, "b", "admin"),
}


def H(key):
    return {"X-Test-User": key}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.delenv("PLATFORM_CLIENT_ID", raising=False)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    with Session() as s:
        for key, u in USERS.items():
            s.add(User(id=u.id, client_id=u.client_id, username=key, email=f"{key}@x.io", hashed_password="x"))
        s.add(Role(id=1, name="super_admin", display_name="Super admin"))
        s.add(UserRole(user_id=1, role_id=1))
        s.commit()

    app = FastAPI()
    app.include_router(cms_router)
    app.include_router(product_router)

    def _db():
        with Session() as db:
            yield db

    def _user(x_test_user: str = Header(None)):
        if x_test_user not in USERS:
            raise HTTPException(401, "Not authenticated")
        return USERS[x_test_user]

    def _user_optional(x_test_user: str = Header(None)):
        return USERS.get(x_test_user)

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[token_utils.get_current_user] = _user
    app.dependency_overrides[token_utils.get_current_user_optional] = _user_optional
    return TestClient(app)


def _product(client, who, sku="BEER"):
    body = {"name": f"{who} beer", "base_price": 10, "sku": sku,
            "variants": [{"name": "can", "sku": f"{sku}-CAN", "price": 10, "stock": 1}]}
    return client.post("/products", json=body, headers=H(who))


def test_products_are_private_to_their_tenant(client):
    made = _product(client, "a")
    assert made.status_code == 200, made.text
    pid, vid = made.json()["id"], made.json()["variants"][0]["id"]
    assert [p["id"] for p in client.get("/products", headers=H("a_staff")).json()] == [pid]
    for who in ("b", "root"):
        assert client.get("/products", headers=H(who)).json() == []
        assert client.get("/products/variants/skus", headers=H(who)).json() == []
        assert client.get(f"/products/{pid}", headers=H(who)).status_code == 404
        assert client.put(f"/products/{pid}", json={"name": "x"}, headers=H(who)).status_code == 404
        assert client.delete(f"/products/{pid}", headers=H(who)).status_code == 404
        assert client.post(f"/products/{pid}/qr-code", headers=H(who)).status_code == 404
        variant = {"name": "x", "sku": "X", "price": 1, "stock": 1}
        assert client.post(f"/products/{pid}/variants", json=variant, headers=H(who)).status_code == 404
        assert client.put(f"/products/variants/{vid}", json=variant, headers=H(who)).status_code == 404
        assert client.delete(f"/products/variants/{vid}", headers=H(who)).status_code == 404
    assert client.get(f"/products/{pid}", headers=H("a")).json()["name"] == "a beer"


def test_two_tenants_may_use_the_same_sku_but_one_tenant_may_not(client):
    assert _product(client, "a").status_code == 200
    assert _product(client, "b").status_code == 200
    assert _product(client, "a").status_code in (400, 409)


def test_only_managers_and_admins_change_products(client):
    assert _product(client, "a_staff").status_code == 403
    pid = _product(client, "a_manager").json()["id"]
    assert client.get(f"/products/{pid}", headers=H("a_staff")).status_code == 200
    assert client.put(f"/products/{pid}", json={"name": "x"}, headers=H("a_staff")).status_code == 403
    assert client.delete(f"/products/{pid}", headers=H("a_staff")).status_code == 403
    assert client.delete(f"/products/{pid}", headers=H("root")).status_code == 404


def _cms(client, who):
    """One of everything, with the same names and slugs for every tenant."""
    cat = client.post("/cms/categories", json={"name": "News"}, headers=H(who))
    tag = client.post("/cms/tags", json={"name": "Hot"}, headers=H(who))
    menu = client.post("/cms/menus", json={"name": "Main", "location": "header"}, headers=H(who))
    post = client.post("/cms/posts", json={"title": "Hello", "content": "<p>x</p>",
                                           "category_id": cat.json().get("id")}, headers=H(who))
    for r in (cat, tag, menu, post):
        assert r.status_code in (200, 201), r.text
    client.post(f"/cms/posts/{post.json()['id']}/publish", headers=H(who))
    return {"posts": post.json(), "categories": cat.json(), "tags": tag.json(), "menus": menu.json()}


def _items(response):
    data = response.json()
    return next(v for v in data.values() if isinstance(v, list)) if isinstance(data, dict) else data


def test_cms_content_is_private_and_anonymous_sees_the_platform(client):
    a, root = _cms(client, "a"), _cms(client, "root")
    for kind in ("posts", "categories", "tags", "menus"):
        assert [x["id"] for x in _items(client.get(f"/cms/{kind}", headers=H("a")))] == [a[kind]["id"]], kind
        assert [x["id"] for x in _items(client.get(f"/cms/{kind}"))] == [root[kind]["id"]], kind
        assert _items(client.get(f"/cms/{kind}", headers=H("b"))) == [], kind
    for kind in ("posts", "categories", "tags"):
        slug = a[kind]["slug"]
        assert slug == root[kind]["slug"]
        assert client.get(f"/cms/{kind}/slug/{slug}").json()["id"] == root[kind]["id"]
        assert client.get(f"/cms/{kind}/slug/{slug}", headers=H("b")).status_code == 404
    assert client.get("/cms/menus/location/header").json()["id"] == root["menus"]["id"]
    for kind in ("posts", "categories", "tags", "menus"):
        assert client.delete(f"/cms/{kind}/{a[kind]['id']}", headers=H("b")).status_code == 404, kind
    assert client.put(f"/cms/posts/{a['posts']['id']}", json={"title": "x"}, headers=H("b")).status_code == 404


def test_cms_cannot_link_to_another_tenants_records(client):
    a, b = _cms(client, "a"), _cms(client, "b")
    body = {"title": "Sneaky", "content": "<p>x</p>", "category_id": a["categories"]["id"]}
    assert client.post("/cms/posts", json=body, headers=H("b")).status_code in (400, 404, 422)
    item = {"label": "x", "target_type": "post", "target_id": a["posts"]["id"]}
    url = f"/cms/menus/{b['menus']['id']}/items"
    assert client.post(url, json=item, headers=H("b")).status_code in (400, 404, 422)
