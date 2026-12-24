# app/tests/test_product_description_html.py
# Product descriptions are rendered as HTML by the frontend, so the API must never return a script.
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.product.schemas.product import ProductCreate, ProductOut, ProductUpdate

DIRTY = ('<p onclick="x()">Cold <strong>beer</strong></p><script>alert(1)</script>'
         '<img src="x" onerror="alert(1)"><a href="javascript:alert(1)">link</a>')


def _clean(html):
    assert "<p>Cold <strong>beer</strong></p>" in html
    for bad in ("<script", "alert", "onclick", "onerror", "javascript:"):
        assert bad not in html


@pytest.mark.parametrize("schema", [ProductCreate, ProductUpdate])
def test_description_is_cleaned_when_saved(schema):
    _clean(schema(name="Beer", base_price=1, sku=None, description=DIRTY).description)


def test_description_already_in_the_database_is_cleaned_when_read():
    row = SimpleNamespace(id=1, name="Beer", base_price=1, sku=None, description=DIRTY, is_active=True,
                          image_url=None, qr_code_url=None, created_at=datetime(2026, 1, 1),
                          updated_at=None, variants=[])
    _clean(ProductOut.model_validate(row).description)


def test_no_description_stays_empty():
    assert ProductUpdate().description is None
    assert ProductCreate(name="Beer", base_price=1, sku=None).description is None
