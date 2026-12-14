# app/utils/invite_email.py
# Invitation e-mail. Reuses the mail configuration of app.utils.email (no second set of credentials).
# The link carries the one-time token, so it is never logged. User-supplied text is HTML-escaped.
import html
import logging

from fastapi_mail import FastMail, MessageSchema, MessageType

from app.core import config
from app.utils.email import conf

logger = logging.getLogger(__name__)


def build_invite_link(token: str) -> str:
    base = (getattr(config, "FRONTEND_URL", None) or "http://localhost:5173").rstrip("/")
    return f"{base}/accept-invite?token={token}"


async def send_invite_email(email: str, tenant_name: str, token: str, role_label: str, inviter_name: str) -> bool:
    link = build_invite_link(token)
    body = f"""
    <html><body style="font-family:Arial,sans-serif;background:#f2f2f2;margin:0;padding:24px;">
      <div style="max-width:560px;margin:auto;background:#fff;border-radius:10px;padding:32px;text-align:center;">
        <h2 style="margin:0 0 16px;color:#333;">You are invited to {html.escape(tenant_name)}</h2>
        <p style="color:#666;font-size:16px;">{html.escape(inviter_name)} invited you to join as
           <strong>{html.escape(role_label)}</strong>.</p>
        <p style="margin:28px 0;">
          <a href="{html.escape(link)}" style="background:#007bff;color:#fff;padding:14px 28px;border-radius:5px;
             text-decoration:none;font-weight:bold;">Accept invitation</a></p>
        <p style="color:#999;font-size:12px;">This link works once and expires in a few days.
           If you did not expect this invitation, ignore this email.</p>
      </div></body></html>
    """
    message = MessageSchema(
        subject=f"Invitation to join {tenant_name}", recipients=[email], body=body, subtype=MessageType.html,
    )
    try:
        await FastMail(conf).send_message(message)
        return True
    except Exception as exc:
        logger.error("Failed to send invitation email (%s)", type(exc).__name__)   # no address, no link
        return False
