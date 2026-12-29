"""Password storage and signed, expiring API credentials."""
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.low_level import Type

PASSWORD_HASHER = PasswordHasher(
    time_cost=2, memory_cost=19456, parallelism=1, type=Type.ID
)
ISSUER = "ml-system"
AUDIENCE = "ml-system-api"


def hash_password(password: str) -> str:
    return PASSWORD_HASHER.hash(password)


def verify_password(stored: str, password: str) -> bool:
    try:
        return PASSWORD_HASHER.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


def legacy_password(stored: str) -> str | None:
    """Recover the old demo format solely for an in-place upgrade."""
    return stored[7:] if stored.startswith("hashed_") else None


def create_token(user_id: int, secret: str) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"user_id": user_id, "iat": now, "exp": now + timedelta(hours=24),
         "iss": ISSUER, "aud": AUDIENCE},
        secret, algorithm="HS256",
    )


def decode_token(token: str, secret: str) -> int:
    claims = jwt.decode(
        token, secret, algorithms=["HS256"], issuer=ISSUER, audience=AUDIENCE,
        options={"require": ["user_id", "iat", "exp", "iss", "aud"]},
    )
    uid = claims["user_id"]
    if type(uid) is not int or uid <= 0:
        raise jwt.InvalidTokenError("Invalid user identity")
    return uid
