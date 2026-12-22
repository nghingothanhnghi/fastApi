# app/billiard/routes/session_router.py
from datetime import datetime


from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.user.enums.role_enum import RoleEnum
from app.user.models.user import User
from app.user.utils.role_requirements import require_roles
from app.user.utils.token import get_current_user

from app.billiard.models.session import PaymentState, SessionStatus
from app.billiard.schemas.session import (
    PaginatedSessions,
    AddItemResponse, AddSessionItemRequest, BillingReviewItem, BillingReviewRequest, BillResponse, BulkStopItem,
    BulkStopRequest, BulkStopResponse, CancelSessionRequest, DiscountRequest, ExtendSessionRequest, PayResponse, SessionItemResponse,
)
from app.billiard.services.payment_service import billiard_payment_service
from app.billiard.utils.permissions import BILLING_REVIEW_RESOLVE, BILLING_REVIEW_VIEW, require_billiard_permission
from app.billiard.services.session_service import session_service
from app.payments.schemas.order import (
    CancelPaymentLineRequest, ConfirmTransferRequest, PayOrderRequest, PaymentEventResponse,
    VoidPaymentLineRequest,
)
from app.billiard.utils.session import session_list_item

from fastapi import Depends
from app.user.utils.module_access import require_module

router = APIRouter(dependencies=[Depends(require_module("billiard"))], prefix="/sessions", tags=["Billiard Sessions"])


@router.get("", response_model=PaginatedSessions)
def list_sessions(
    payment_state: PaymentState | None = Query(None),
    status: SessionStatus | None = Query(SessionStatus.COMPLETED),
    table_id: int | None = Query(None),
    start_date: datetime | None = Query(None),
    end_date: datetime | None = Query(None),
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN, RoleEnum.MANAGER)),
):
    """Manager: find sessions by payment state, e.g. ?payment_state=unpaid."""
    rows, total = session_service.list_sessions(
        db, current_user, payment_state=payment_state, status=status, table_id=table_id,
        start_date=start_date, end_date=end_date, limit=limit, offset=offset)
    return PaginatedSessions(total=total, results=[session_list_item(s) for s in rows],)

@router.get("/billing-review", response_model=list[BillingReviewItem])
def list_billing_reviews(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_billiard_permission(BILLING_REVIEW_VIEW)),
):
    """Sessions that need a billing decision before they can be paid. Needs `billiard.billing_review.view`
    (admin and manager by default). Declared before /{session_id}."""
    return session_service.list_billing_reviews(db, current_user)


@router.get("/{session_id}", response_model=BillResponse)
def get_bill(session_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Re-print a bill / receipt at any time (built from snapshots)."""
    return session_service.build_bill(session_service.get_session(db, session_id, current_user))


@router.post("/{session_id}/items", response_model=AddItemResponse, status_code=201)
def add_item(
    session_id: int, request: AddSessionItemRequest,
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    lines = session_service.add_item_lines(
        db, session_id, request.product_id, request.quantity, request.variant_id, current_user
    )
    db.commit()
    views = [
        SessionItemResponse(
            id=i.id, product_id=i.product_id, variant_id=i.variant_id,
            product_name=i.product_name, quantity=i.quantity,
            unit_price=i.unit_price, total_price=i.total_price, from_package=i.from_package,
        ) for i in lines
    ]
    return AddItemResponse(**views[-1].model_dump(), lines=views)    # top level = paid line if any, as before


@router.post("/{session_id}/billing-review", response_model=BillResponse)
def resolve_billing_review(
    session_id: int, request: BillingReviewRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_billiard_permission(BILLING_REVIEW_RESOLVE)),
):
    """Resolve a flagged session: assign a valid package, or confirm normal pricing (note required).
    Needs `billiard.billing_review.resolve` (admin and manager by default; a trusted cashier through a role).
    The decision is recorded (who, when, what, note, before/after bill) and unblocks payment."""
    session = session_service.resolve_billing_review(
        db, session_id, request.action, request.package_id, request.note, current_user
    )
    db.commit()
    db.refresh(session)
    return session_service.build_bill(session)


@router.post("/bulk-stop", response_model=BulkStopResponse)
def bulk_stop_sessions(
    request: BulkStopRequest, db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """Stop several running tables at once (up to 20) with ONE shared stop time: the server clock, read once.
    Each session is stopped exactly like `POST /sessions/{id}/stop`. Partial success is normal: see each item's
    `status` (`stopped`, `already_stopped`, `failed`). Repeating the call is safe. Payment stays per session."""
    stopped_at, outcomes = session_service.bulk_stop(db, request.session_ids, current_user)
    db.commit()
    items = []
    for o in outcomes:
        bill = None
        if o.get("session") is not None:
            db.refresh(o["session"])
            bill = session_service.build_bill(o["session"])
        items.append(BulkStopItem(
            session_id=o["session_id"], status=o["status"], error=o.get("error"),
            error_status=o.get("error_status"), bill=bill,
        ))
    stopped = sum(i.status == "stopped" for i in items)
    return BulkStopResponse(
        stopped_at=stopped_at if stopped else None, stopped_count=stopped,
        already_stopped_count=sum(i.status == "already_stopped" for i in items),
        failed_count=sum(i.status == "failed" for i in items), results=items,
    )


@router.post("/{session_id}/stop", response_model=BillResponse)
def stop_session(session_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    session = session_service.stop_session(db, session_id, current_user)
    db.commit()
    db.refresh(session)
    return session_service.build_bill(session)


@router.post("/{session_id}/extend", response_model=BillResponse)
def extend_session(
    session_id: int, request: ExtendSessionRequest,
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """Add `minutes` to the countdown (ends_at) of an ACTIVE session. Billing is not changed."""
    session = session_service.extend_session(db, session_id, request.minutes, current_user)
    db.commit()
    db.refresh(session)
    return session_service.build_bill(session)


@router.post("/{session_id}/discount", response_model=BillResponse)
def set_discount(
    session_id: int, request: DiscountRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN, RoleEnum.MANAGER)),
):
    """Manager only. Fixed amount or percent off (table fee + products); amount 0 removes it.
    `409` once a payment was started, because the payment total is then fixed."""
    session = session_service.set_discount(
        db, session_id, request.amount, request.percent, request.reason, current_user
    )
    db.commit()
    db.refresh(session)
    return session_service.build_bill(session)


@router.post("/{session_id}/cancel", response_model=BillResponse)
def cancel_session(
    session_id: int, request: CancelSessionRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN, RoleEnum.MANAGER)),
):
    """Manager only. Cancel an ACTIVE session opened by mistake: no bill, table freed, reason audited."""
    session = session_service.cancel_session(db, session_id, request.reason, current_user)
    db.commit()
    db.refresh(session)
    return session_service.build_bill(session)


@router.post("/{session_id}/pay", response_model=PayResponse)
def pay_session(
    session_id: int, request: PayOrderRequest,
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    session, gateway = billiard_payment_service.pay_session(db, session_id, request, current_user)
    return {**session_service.build_bill(session), "gateway": gateway}


@router.post("/{session_id}/pay/confirm", response_model=BillResponse)
def confirm_payment(session_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Settle a gateway (Stripe) payment after the customer completes it."""
    session = billiard_payment_service.confirm_payment(db, session_id, current_user)
    return session_service.build_bill(session)


@router.post("/{session_id}/pay/lines/{line_id}/confirm", response_model=BillResponse)
def confirm_transfer_line(
    session_id: int, line_id: int, request: ConfirmTransferRequest | None = None,
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """Cashier confirms a bank transfer line was received."""
    session = billiard_payment_service.confirm_transfer(
        db, session_id, line_id, current_user, request.note if request else None
    )
    return session_service.build_bill(session)


@router.post("/{session_id}/pay/lines/{line_id}/cancel", response_model=BillResponse)
def cancel_payment_line(
    session_id: int, line_id: int, request: CancelPaymentLineRequest | None = None,
    db: Session = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """Void a pending line (e.g. the transfer never came); the balance can then be paid another way."""
    session = billiard_payment_service.cancel_line(
        db, session_id, line_id, current_user, request.reason if request else None
    )
    return session_service.build_bill(session)


@router.post("/{session_id}/pay/lines/{line_id}/void", response_model=BillResponse)
def void_payment_line(
    session_id: int, line_id: int, request: VoidPaymentLineRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(RoleEnum.ADMIN, RoleEnum.MANAGER)),
):
    """Manager only. Reverse a completed payment line; a reason is required and audited."""
    session = billiard_payment_service.void_line(db, session_id, line_id, current_user, request.reason)
    return session_service.build_bill(session)


@router.get("/{session_id}/pay/events", response_model=list[PaymentEventResponse])
def payment_events(session_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Audit trail of every payment action on this bill."""
    return billiard_payment_service.list_events(db, session_id, current_user)
