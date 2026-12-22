# app/tests/test_route_permissions.py
# Guard: every route needs a login unless it is listed here. A new router that forgets its check fails this test.
import importlib
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.routing import APIRoute

import app.init_db  # noqa: F401  (registers all models)

APP_DIR = Path(__file__).resolve().parents[1]
ROUTER_FILES = sorted(
    p for p in APP_DIR.rglob("*.py")
    if {"routes", "controllers"} & set(p.parts) and p.stem.endswith(("_router", "_api"))
)
# Public on purpose
PUBLIC_MODULES = {"auth_router", "oauth_router", "password_reset_router"}
PUBLIC_PATHS = {
    "/health", "/invites/lookup", "/invites/accept", "/users/",        # sign-up
    "/payments/bank-feed/sepay",                                       # authenticated by its signature
    "/products/{product_id}/scan",                                     # printed QR codes
}
AUTH = {"get_current_user", "get_device"}                              # get_device = billiard controller key


def dependency_names(dependant):
    for d in dependant.dependencies:
        yield getattr(d.call, "__name__", "")
        yield from dependency_names(d)


def module_of(path: Path) -> str:
    return ".".join(("app", *path.relative_to(APP_DIR).with_suffix("").parts))


@pytest.mark.parametrize("path", ROUTER_FILES, ids=lambda p: p.stem)
def test_routes_require_a_login(path):
    module = pytest.importorskip(module_of(path))       # optional heavy libraries (vision) may be absent
    if path.stem in PUBLIC_MODULES:
        return
    open_routes = []
    for router in {id(v): v for v in vars(module).values() if isinstance(v, APIRouter)}.values():
        for route in router.routes:
            if not isinstance(route, APIRoute) or route.endpoint.__module__ != module.__name__:
                continue
            if route.path in PUBLIC_PATHS or AUTH & set(dependency_names(route.dependant)):
                continue
            if path.parts[-3] == "cms" and route.methods <= {"GET"}:    # the public website reads content
                continue
            open_routes.append(f"{sorted(route.methods)} {route.path}")
    assert not open_routes, "Routes without a login:\n" + "\n".join(open_routes)
