# app/migration/controllers/ingest_api.py
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from app.database import get_db
from app.migration.schemas.base_data import RawDataIn, RawDataOut
from app.migration.services.data_ingestion import save_data

from fastapi import Depends
from app.user.utils.module_access import require_module

from app.user.models.user import User
from app.user.utils.token import get_current_user
from app.user.utils.tenant import resolve_client_id

router = APIRouter(dependencies=[Depends(require_module("data_pipeline"))], prefix="/ingest", tags=["Migration"])

@router.post("", response_model=RawDataOut)
def ingest_data(data: RawDataIn, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    resolve_client_id(current_user, data.client_id)   # 404 for another tenant
    return save_data(db, data)