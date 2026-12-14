# app/user/utils/password_policy.py
# One password rule for every place a password is chosen (reset, invite acceptance, ...).
# bcrypt only uses the first 72 bytes, so longer passwords are refused instead of silently truncated.


def validate_password(value: str) -> str:
    if len(value) < 8:
        raise ValueError("Password must be at least 8 characters")
    if len(value.encode("utf-8")) > 72:
        raise ValueError("Password is too long (max 72 bytes)")
    return value
