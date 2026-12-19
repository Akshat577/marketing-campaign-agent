from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DEFAULT_SQLITE_PATH = DATA_DIR / "marketing_agent.db"

load_dotenv(BASE_DIR / ".env")


def get_database_url() -> str:
    """Return a configured PostgreSQL URL using the installed psycopg 3 driver."""
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        if url.startswith("postgres://"):
            return f"postgresql+psycopg://{url.removeprefix('postgres://')}"
        if url.startswith("postgresql://"):
            return f"postgresql+psycopg://{url.removeprefix('postgresql://')}"
        return url
    return f"sqlite:///{DEFAULT_SQLITE_PATH}"


def get_gemini_api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def get_commerce_webhook_secret() -> str:
    return os.getenv("COMMERCE_WEBHOOK_SECRET", "").strip()


def get_public_base_url(request_base_url: str) -> str:
    base_url = os.getenv("PUBLIC_BASE_URL", "").strip() or request_base_url.strip()
    try:
        parsed = urlsplit(base_url)
    except ValueError as exc:
        raise ValueError("PUBLIC_BASE_URL must be a public HTTPS origin.") from exc
    if (
        parsed.scheme.lower() != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("PUBLIC_BASE_URL must be a public HTTPS origin.")
    return base_url.rstrip("/")


def get_provider_env_config() -> dict[str, str]:
    return {
        "meta_access_token": os.getenv("META_ACCESS_TOKEN", "").strip(),
        "meta_ad_account_id": os.getenv("META_AD_ACCOUNT_ID", "").strip(),
        "meta_page_id": os.getenv("META_PAGE_ID", "").strip(),
        "meta_instagram_actor_id": os.getenv("META_INSTAGRAM_ACTOR_ID", "").strip(),
        "google_ads_developer_token": os.getenv("GOOGLE_ADS_DEVELOPER_TOKEN", "").strip(),
        "google_ads_customer_id": os.getenv("GOOGLE_ADS_CUSTOMER_ID", "").strip(),
        "google_ads_login_customer_id": os.getenv("GOOGLE_ADS_LOGIN_CUSTOMER_ID", "").strip(),
        "google_ads_access_token": os.getenv("GOOGLE_ADS_ACCESS_TOKEN", "").strip(),
        "sendgrid_api_key": os.getenv("SENDGRID_API_KEY", "").strip(),
        "sendgrid_event_webhook_public_key": os.getenv(
            "SENDGRID_EVENT_WEBHOOK_PUBLIC_KEY", ""
        ).strip(),
        "smtp_host": os.getenv("SMTP_HOST", "").strip(),
        "smtp_port": os.getenv("SMTP_PORT", "587").strip() or "587",
        "smtp_username": os.getenv("SMTP_USERNAME", "").strip(),
        "smtp_password": os.getenv("SMTP_PASSWORD", "").strip(),
        "smtp_from_email": os.getenv("SMTP_FROM_EMAIL", "").strip(),
        "twilio_account_sid": os.getenv("TWILIO_ACCOUNT_SID", "").strip(),
        "twilio_auth_token": os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
        "twilio_from_number": os.getenv("TWILIO_FROM_NUMBER", "").strip(),
    }
