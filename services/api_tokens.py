"""API token generation, hashing, and verification."""

from __future__ import annotations

import secrets

from werkzeug.security import check_password_hash, generate_password_hash

TOKEN_PREFIX = "ak_"
SECRET_LENGTH = 32
PREFIX_LENGTH = 12


def generate_api_token() -> tuple[str, str, str]:
    """Return (public_token, prefix, raw_secret) for a new token.

    public_token is "ak_<prefix>.<secret>"; only the secret's hash is stored.
    """
    raw_secret = secrets.token_urlsafe(SECRET_LENGTH)
    prefix = raw_secret[:PREFIX_LENGTH]
    public_token = f"{TOKEN_PREFIX}{prefix}.{raw_secret}"
    return public_token, prefix, raw_secret


def hash_api_token_secret(secret: str) -> str:
    """Hash a secret with werkzeug's salted password hashing."""
    return generate_password_hash(secret)


def verify_api_token_secret(stored_hash: str, provided_secret: str) -> bool:
    """Verify a secret against its stored hash in constant time."""
    if not stored_hash or not provided_secret:
        return False
    return check_password_hash(stored_hash, provided_secret)


def prefix_exists(prefix: str) -> bool:
    from models import ApiToken

    return ApiToken.query.filter(ApiToken.token_prefix == prefix).first() is not None


def parse_api_token(token: str) -> tuple[str, str] | None:
    """Parse "ak_<prefix>.<secret>" into (prefix, secret), or None if malformed."""
    if not token or not token.strip():
        return None

    if not token.startswith(TOKEN_PREFIX):
        return None

    remainder = token[len(TOKEN_PREFIX) :]

    if "." not in remainder:
        return None

    parts = remainder.split(".")
    if len(parts) != 2:
        return None

    prefix, secret = parts
    if not prefix or not secret:
        return None

    if len(prefix) != PREFIX_LENGTH:
        return None

    return prefix, secret
