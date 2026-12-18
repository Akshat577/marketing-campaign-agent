from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, Field, field_validator

ChannelName = Literal[
    "meta_facebook",
    "meta_instagram",
    "google_ads",
    "email",
    "sms",
]

ALL_CHANNELS: list[ChannelName] = [
    "meta_facebook",
    "meta_instagram",
    "google_ads",
    "email",
    "sms",
]

CHANNEL_LABELS: dict[str, str] = {
    "meta_facebook": "Meta Ads (Facebook)",
    "meta_instagram": "Meta Ads (Instagram)",
    "google_ads": "Google Ads",
    "email": "Email Marketing",
    "sms": "SMS Campaign",
}


def _default_campaign_start_date() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


class CampaignCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=160)
    product_name: str = Field(..., min_length=2, max_length=160)
    product_description: str = Field(..., min_length=5, max_length=2000)
    target_audience_desc: str = Field(
        default="Urban young professionals and online shoppers aged 22-42",
        max_length=500,
    )
    target_location: str = Field(
        default="India (Metro & Tier-1 Cities)",
        min_length=2,
        max_length=200,
    )
    target_country_code: str = Field(default="IN", pattern=r"^[A-Z]{2}$")
    target_audience_size: int = Field(default=500000, ge=100, le=100000000)
    destination_url: str | None = Field(default=None, max_length=2048)
    meta_image_url: str | None = Field(default=None, max_length=2048)
    currency: Literal["INR", "USD"] = "INR"
    selling_price: float = Field(..., gt=0)
    unit_cost: float = Field(..., ge=0)
    shipping_cost_per_unit: float = Field(default=0.0, ge=0)
    fulfillment_cost_per_unit: float = Field(default=0.0, ge=0)
    payment_processing_fee_percent: float = Field(default=0.0, ge=0, le=100)
    other_variable_cost_per_unit: float = Field(default=0.0, ge=0)
    one_time_campaign_cost: float = Field(default=0.0, ge=0)
    marketing_budget: float = Field(..., gt=0)
    goal_type: Literal["profit", "revenue"] = "profit"
    goal_target: float = Field(default=250000.0, ge=0)
    sales_target_units: int | None = Field(default=None, ge=1, le=100000000)
    campaign_duration_days: int = Field(default=30, ge=1, le=3650)
    campaign_start_date: date = Field(default_factory=_default_campaign_start_date)
    campaign_timezone: str = Field(default="Asia/Kolkata", min_length=1, max_length=64)
    marketing_notes: str = Field(default="", max_length=2000)
    channels: list[ChannelName] = Field(default_factory=lambda: list(ALL_CHANNELS))

    @field_validator("campaign_timezone")
    @classmethod
    def validate_campaign_timezone(cls, value: str) -> str:
        timezone_name = value.strip()
        try:
            ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("campaign_timezone must be a valid IANA timezone.") from exc
        return timezone_name

    @field_validator("destination_url")
    @classmethod
    def validate_destination_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        url = value.strip()
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise ValueError("destination_url must be a valid HTTPS URL.") from exc
        if (
            parsed.scheme.lower() != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValueError("destination_url must be an HTTPS URL without embedded credentials.")
        return url

    @field_validator("meta_image_url")
    @classmethod
    def validate_meta_image_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        url = value.strip()
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise ValueError("meta_image_url must be a public HTTPS image URL.") from exc
        if (
            parsed.scheme.lower() != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValueError("meta_image_url must be a public HTTPS image URL.")
        return url


class CampaignBriefRequest(BaseModel):
    brief: str = Field(..., min_length=10, max_length=8000)


class ApprovalRequest(BaseModel):
    approved: bool = True
    feedback_notes: str = Field(default="", max_length=1000)


class AgentRefineRequest(BaseModel):
    instruction: str = Field(..., min_length=2, max_length=2000)


class RunCampaignRequest(BaseModel):
    mode: Literal["simulate_full", "simulate_pulse"] = "simulate_full"
    reach_ratio: float = Field(default=0.72, ge=0.05, le=1.0)


class LeadSubmitRequest(BaseModel):
    tracking_code: str = ""
    lead_name: str = Field(..., min_length=1, max_length=160)
    lead_contact: str = Field(..., min_length=3, max_length=160)
    notes: str = Field(default="", max_length=500)
    intent: Literal["interested"] = "interested"


class CommerceOrderEventRequest(BaseModel):
    event_id: str = Field(..., min_length=1, max_length=160)
    order_id: str = Field(..., min_length=1, max_length=160)
    event_type: Literal["paid", "refund"]
    amount: float = Field(..., gt=0)
    currency: Literal["INR", "USD"]
    quantity: int = Field(..., ge=1)
    tracking_code: str | None = Field(default=None, max_length=40)
    occurred_at: datetime

    @field_validator("occurred_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone.")
        return value.astimezone(timezone.utc)


class SendEmailRequest(BaseModel):
    creative_id: str
    recipient_email: str = Field(..., min_length=5, max_length=200)


class CampaignContactCsvRequest(BaseModel):
    csv_text: str = Field(..., min_length=1, max_length=2_000_000)


class CampaignMessageSendRequest(BaseModel):
    creative_id: str = Field(..., min_length=1, max_length=40)
    confirmed: bool = False


class CampaignPublishRequest(BaseModel):
    confirmed: bool = False
    campaign_name_confirmation: str = Field(default="", min_length=1, max_length=160)


class SettingsUpdateRequest(BaseModel):
    gemini_api_key: str | None = None
    meta_access_token: str | None = None
    meta_ad_account_id: str | None = None
    meta_page_id: str | None = None
    meta_instagram_actor_id: str | None = None
    commerce_webhook_secret: str | None = None
    google_ads_developer_token: str | None = None
    google_ads_customer_id: str | None = None
    google_ads_login_customer_id: str | None = None
    google_ads_access_token: str | None = None
    sendgrid_api_key: str | None = None
    sendgrid_event_webhook_public_key: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str | None = None
    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_from_number: str | None = None
