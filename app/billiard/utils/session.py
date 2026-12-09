from app.billiard.models import TableSession
from app.billiard.models.session import BILLING_REVIEW_REQUIRED
from app.billiard.schemas.session import SessionListItem


def session_list_item(session: TableSession) -> SessionListItem:
    return SessionListItem(
        session_id=session.id,
        table_id=session.table_id,
        table_name=session.table.name,
        status=session.status.value,
        payment_state=session.payment_state.value,
        payment_method=session.payment_method,
        end_time=session.end_time,
        grand_total=session.grand_total,
        needs_billing_review=(
            session.billing_review_state == BILLING_REVIEW_REQUIRED
        ),
    )