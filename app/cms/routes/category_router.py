# app/cms/routes/category_router.py
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from typing import List, Optional

from app.database import get_db
from app.user.utils.role_requirements import require_roles
from app.user.enums.role_enum import RoleEnum
from app.cms.schemas.category import CategoryCreate, CategoryUpdate, CategoryOut, CategoryDeleteOut
from app.cms.controllers.category_controller import category_controller

from fastapi import Depends
from app.user.utils.module_access import require_module
_CMS = [Depends(require_module("cms"))]
from app.user.utils.tenant_scope import public_tenant_scope

router = APIRouter(prefix="/cms/categories", tags=["CMS - Categories"], dependencies=[Depends(public_tenant_scope)])


@router.get("", response_model=List[CategoryOut])
def list_categories(
    parent_id: Optional[int] = Query(None, description="Filter by parent category id (omit for all)"),
    db: Session = Depends(get_db),
):
    """Public: list categories, optionally filtered by parent (pass parent_id= for a subtree)."""
    return category_controller.get_all_categories(db, parent_id)


@router.get("/slug/{slug}", response_model=CategoryOut)
def get_category_by_slug(slug: str, db: Session = Depends(get_db)):
    """Public: resolve a category from its URL slug (e.g. for /categories/:slug pages)."""
    return category_controller.get_category_by_slug(db, slug)


@router.get("/{category_id}", response_model=CategoryOut)
def get_category(category_id: int, db: Session = Depends(get_db)):
    return category_controller.get_category(db, category_id)


@router.post("", dependencies=_CMS, response_model=CategoryOut, status_code=201)
def create_category(
    data: CategoryCreate,
    db: Session = Depends(get_db),
    current_user=Depends(require_roles(RoleEnum.ADMIN, RoleEnum.MODERATOR)),
):
    return category_controller.create_category(db, data)


@router.put("/{category_id}", dependencies=_CMS, response_model=CategoryOut)
def update_category(
    category_id: int,
    data: CategoryUpdate,
    db: Session = Depends(get_db),
    current_user=Depends(require_roles(RoleEnum.ADMIN, RoleEnum.MODERATOR)),
):
    return category_controller.update_category(db, category_id, data)


@router.delete("/{category_id}", dependencies=_CMS, response_model=CategoryDeleteOut)
def delete_category(
    category_id: int,
    reassign_to: Optional[int] = Query(None, description="Move child categories and posts here instead of to the parent"),
    db: Session = Depends(get_db),
    current_user=Depends(require_roles(RoleEnum.ADMIN)),
):
    """
    Child categories and posts are moved (default: up to the deleted category's parent,
    or uncategorised if it was top-level) rather than orphaned.
    409 while a menu item still links to this category.
    """
    return category_controller.delete_category(db, category_id, reassign_to)
