"""Argon2id password hashing for internal accounts."""

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

# Server-side floor. Routes enforce it. There are no complexity rules.
MIN_PASSWORD_LENGTH: int = 8

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """Return an argon2id hash of the password, with an embedded random salt."""
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Check a password against a stored hash.

    Returns False on any mismatch or malformed hash and never raises, so callers
    can treat a bad stored value the same as a wrong password.
    """
    try:
        return _hasher.verify(password_hash, password)
    except (Argon2Error, InvalidHashError):
        return False
