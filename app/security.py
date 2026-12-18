from __future__ import annotations

import os

from cryptography.fernet import Fernet, InvalidToken

ENCRYPTED_SETTING_KEYS = frozenset(
    {
        "gemini_api_key",
        "meta_access_token",
        "google_ads_developer_token",
        "google_ads_access_token",
        "sendgrid_api_key",
        "smtp_password",
        "twilio_account_sid",
        "twilio_auth_token",
        "commerce_webhook_secret",
    }
)
_ENCRYPTED_PREFIX = "enc:v1:"


def _fernet() -> Fernet | None:
    key = os.getenv("SECRET_ENCRYPTION_KEY", "").strip()
    if not key:
        return None
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError("SECRET_ENCRYPTION_KEY must be a valid Fernet key.") from exc


def encrypt_setting_value(key: str, value: str) -> str:
    if key not in ENCRYPTED_SETTING_KEYS or not value or value.startswith(_ENCRYPTED_PREFIX):
        return value
    fernet = _fernet()
    if fernet is None:
        return value
    encrypted = fernet.encrypt(value.encode("utf-8")).decode("ascii")
    return f"{_ENCRYPTED_PREFIX}{encrypted}"


def decrypt_setting_value(key: str, value: str) -> str:
    if key not in ENCRYPTED_SETTING_KEYS or not value.startswith(_ENCRYPTED_PREFIX):
        return value
    fernet = _fernet()
    if fernet is None:
        raise RuntimeError(
            "SECRET_ENCRYPTION_KEY is required to read encrypted provider settings."
        )
    try:
        return fernet.decrypt(value.removeprefix(_ENCRYPTED_PREFIX).encode("ascii")).decode(
            "utf-8"
        )
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as exc:
        raise RuntimeError(
            "Encrypted provider settings could not be decrypted; verify SECRET_ENCRYPTION_KEY."
        ) from exc


def validate_security_configuration() -> None:
    username = os.getenv("APP_AUTH_USERNAME", "").strip()
    password = os.getenv("APP_AUTH_PASSWORD", "")
    production = os.getenv("APP_ENV", "development").strip().lower() in {
        "production",
        "prod",
    }

    if bool(username) != bool(password):
        raise RuntimeError("Set both APP_AUTH_USERNAME and APP_AUTH_PASSWORD.")
    if production and not username:
        raise RuntimeError("APP_AUTH_USERNAME and APP_AUTH_PASSWORD are required in production.")
    if production and not os.getenv("SECRET_ENCRYPTION_KEY", "").strip():
        raise RuntimeError("SECRET_ENCRYPTION_KEY is required in production.")
    _fernet()


def operator_credentials() -> tuple[str, str] | None:
    username = os.getenv("APP_AUTH_USERNAME", "").strip()
    password = os.getenv("APP_AUTH_PASSWORD", "")
    if not username or not password:
        return None
    return username, password
