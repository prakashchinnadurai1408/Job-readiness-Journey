"""Versioned authenticated encryption; keys are resolved only from deployment secrets."""

import hashlib
import hmac
import json
import os
from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException


def keys():
    try:
        values = json.loads(os.getenv("DATA_ENCRYPTION_KEYS") or "{}")
        if not isinstance(values, dict) or len(values) > 10:
            raise ValueError
        result = {
            name: Fernet(value.encode())
            for name, value in values.items()
            if isinstance(name, str) and name and ":" not in name
        }
        if len(result) != len(values):
            raise ValueError
        return result
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(503, "Data encryption configuration is invalid") from None


def enabled():
    result = bool(keys())
    if not result and os.getenv("REQUIRE_DATA_ENCRYPTION", "false").lower() == "true":
        raise HTTPException(503, "Data encryption must be configured")
    return result


def seal_text(value):
    if value is None or not enabled():
        return value
    ring = keys()
    primary = os.getenv("DATA_ENCRYPTION_PRIMARY") or next(iter(ring))
    if primary not in ring:
        raise HTTPException(503, "Active encryption key is unavailable")
    return f"enc1:{primary}:" + ring[primary].encrypt(value.encode()).decode()


def open_text(value):
    if not isinstance(value, str) or not value.startswith("enc1:"):
        return value
    try:
        _, name, token = value.split(":", 2)
        return keys()[name].decrypt(token.encode()).decode()
    except (InvalidToken, ValueError, KeyError, UnicodeError):
        raise HTTPException(
            503, "Encrypted data cannot be opened with the configured keys"
        ) from None


def seal_json(value):
    return (
        {"$private": seal_text(json.dumps(value, separators=(",", ":"), default=str))}
        if enabled()
        else value
    )


def open_json(value):
    return (
        json.loads(open_text(value["$private"]))
        if isinstance(value, dict) and set(value) == {"$private"}
        else value
    )


def email_lookup(value):
    value = value.strip().casefold()
    if not enabled():
        return value
    secret = os.getenv("PII_LOOKUP_SECRET", "")
    if len(secret) < 32:
        raise HTTPException(503, "Private identity lookup secret is not configured")
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()
