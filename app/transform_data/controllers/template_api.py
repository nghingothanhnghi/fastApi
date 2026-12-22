# app/transform_data/controllers/template_api.py
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from typing import List
from app.database import get_db
from app.transform_data.schemas.template import TemplateCreate, TemplateOut, TemplateUpdate
from app.transform_data.services import template_service

from fastapi import Depends
from app.user.utils.module_access import require_module

from app.user.models.user import User
from app.user.utils.token import get_current_user
from app.user.utils.tenant import resolve_client_id


def _own_client(client_id: str, current_user: User = Depends(get_current_user)) -> None:
    resolve_client_id(current_user, client_id)   # 404 for another tenant's template


router = APIRouter(dependencies=[Depends(require_module("data_pipeline"))], prefix="/templates", tags=["Templates"])

@router.post("", response_model=TemplateOut)
def create_template(
    template_data: TemplateCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Create a new transformation template for a client"""
    resolve_client_id(current_user, template_data.client_id)
    try:
        return template_service.create_template(db, template_data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("", response_model=List[TemplateOut])
def get_all_templates(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Transformation templates of the caller's tenant (all of them for the super admin)"""
    templates = template_service.get_all_templates(db)
    if current_user.is_super_admin():
        return templates
    return [t for t in templates if t.client_id == current_user.client_id]


@router.get("/{client_id}", dependencies=[Depends(_own_client)], response_model=TemplateOut)
def get_template(client_id: str, db: Session = Depends(get_db)):
    """Get transformation template for a specific client"""
    template = template_service.get_template_by_client_id(db, client_id)
    if not template:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Template not found for client_id: {client_id}"
        )
    return template


@router.put("/{client_id}", dependencies=[Depends(_own_client)], response_model=TemplateOut)
def update_template(
    client_id: str,
    template_update: TemplateUpdate,
    db: Session = Depends(get_db)
):
    """Update transformation template for a client"""
    template = template_service.update_template(db, client_id, template_update)
    if not template:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Template not found for client_id: {client_id}"
        )
    return template


@router.delete("/{client_id}", dependencies=[Depends(_own_client)])
def delete_template(client_id: str, db: Session = Depends(get_db)):
    """Delete transformation template for a client"""
    success = template_service.delete_template(db, client_id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Template not found for client_id: {client_id}"
        )
    return {"detail": f"Template deleted for client_id: {client_id}"}
