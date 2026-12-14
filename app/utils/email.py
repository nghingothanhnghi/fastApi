# app/utils/email.py

import logging
import os

from dotenv import load_dotenv
from fastapi_mail import (
    ConnectionConfig,
    FastMail,
    MessageSchema,
    MessageType,
)
from pydantic import EmailStr

load_dotenv()

logger = logging.getLogger(__name__)


def get_required_env(name: str) -> str:
    value = os.getenv(name)

    if not value or not value.strip():
        raise RuntimeError(
            f"Missing required environment variable: {name}"
        )

    return value.strip()


def get_bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in {"true", "1", "yes", "on"}


MAIL_USERNAME = get_required_env("MAIL_USERNAME")
MAIL_PASSWORD = get_required_env("MAIL_PASSWORD")

conf = ConnectionConfig(
    MAIL_USERNAME=MAIL_USERNAME,
    MAIL_PASSWORD=MAIL_PASSWORD,
    MAIL_FROM=os.getenv("MAIL_FROM", MAIL_USERNAME),
    MAIL_PORT=int(os.getenv("MAIL_PORT", "587")),
    MAIL_SERVER=os.getenv("MAIL_SERVER", "smtp.gmail.com"),
    MAIL_STARTTLS=get_bool_env("MAIL_STARTTLS", True),
    MAIL_SSL_TLS=get_bool_env("MAIL_SSL_TLS", False),
    USE_CREDENTIALS=True,
    VALIDATE_CERTS=True,
)


async def send_reset_code_email(email: EmailStr, code: str) -> bool:
    """Send a password reset code by email."""

    html_body = f"""
    <html>
      <body style="margin:0;padding:0;font-family:Arial,sans-serif;background-color:#f2f2f2;">
        <table width="100%" cellpadding="0" cellspacing="0" border="0"
               style="background-color:#f2f2f2;">
          <tr>
            <td align="center">
              <table width="600" cellpadding="0" cellspacing="0" border="0"
                     style="background-color:#ffffff;padding:40px;border-radius:10px;">
                <tr>
                  <td align="center" style="padding-bottom:20px;">
                    <h2 style="color:#333333;margin:0;">Password Reset Code</h2>
                  </td>
                </tr>
                <tr>
                  <td style="color:#666666;font-size:16px;padding-bottom:30px;text-align:center;">
                    You requested a password reset. Use the code below:
                  </td>
                </tr>
                <tr>
                  <td align="center">
                    <div style="display:inline-block;background-color:#007bff;color:white;
                                padding:15px 30px;border-radius:5px;font-size:24px;
                                font-weight:bold;letter-spacing:3px;">
                      {code}
                    </div>
                  </td>
                </tr>
                <tr>
                  <td style="color:#666666;font-size:14px;padding-top:30px;text-align:center;">
                    This code expires in 10 minutes.
                  </td>
                </tr>
                <tr>
                  <td style="color:#999999;font-size:12px;padding-top:20px;text-align:center;">
                    If you didn't request this password reset, please ignore this email.
                  </td>
                </tr>
              </table>
            </td>
          </tr>
        </table>
      </body>
    </html>
    """

    message = MessageSchema(
        subject="Password Reset Code - IoT System",
        recipients=[email],
        body=html_body,
        subtype=MessageType.html,
    )

    try:
        fm = FastMail(conf)
        await fm.send_message(message)
        return True

    except Exception as exc:
        # Do not log the recipient's email or SMTP credentials.
        logger.error(
            "Failed to send password reset email (%s)",
            type(exc).__name__,
        )
        return False
