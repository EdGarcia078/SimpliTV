"""Local account policies shared by the panel, authentication, and CLI."""

import unicodedata

from sqlmodel import Session, SQLModel, Field

from app.services.languages import Message
from app.core.security import MIN_PASSWORD_LENGTH, validate_new_password

DAY_MINUTES = 1440
POLICY_ID = 1

_COMMON_PASSWORDS = frozenset({
    "123456789012", "123456789012345", "123456789123456", "0123456789012345",
    "111111111111", "111111111111111", "qwertyuiop123", "qwertyuiopasdfgh",
    "passwordpassword", "password123456", "password123456789", "adminadminadmin",
    "administrator", "administrator123", "contraseña123", "contraseña123456",
    "contrasena123", "contrasena123456", "simplitv", "letmeinletmein",
    "iloveyouiloveyou", "changemechangeme", "correcthorsebatterystaple",
})


class AccountPolicy(SQLModel, table=True):
    id: int = Field(default=POLICY_ID, primary_key=True)
    idle_minutes: int | None = None
    min_password_length: int = MIN_PASSWORD_LENGTH


def validate_account_password(db: Session, password: str, username: str) -> None:
    policy = db.get(AccountPolicy, POLICY_ID)
    validate_new_password(
        password,
        min_length=policy.min_password_length if policy else MIN_PASSWORD_LENGTH,
    )

    def normalize(value: str) -> str:
        return unicodedata.normalize("NFKC", value).casefold().strip()

    candidate = normalize(password)
    base = candidate.rstrip("0123456789!@#$%^&*._-?")
    predictable = {
        "simplitv", normalize(username), "password", "contraseña", "contrasena",
        "administrator", "admin", "qwertyuiop",
    }
    if candidate in _COMMON_PASSWORDS or {candidate, base} & predictable or len(set(candidate)) < 2:
        raise ValueError(Message("account_policy.choose_a_less_predictable_password"))
