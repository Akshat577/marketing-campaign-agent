from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field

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
    target_audience_size: int = Field(default=500000, ge=100, le=100000000)
    currency: Literal["INR", "USD"] = "INR"
    selling_price: float = Field(..., gt=0)
    unit_cost: float = Field(..., ge=0)
    marketing_budget: float = Field(..., gt=0)
    goal_type: Literal["profit", "revenue"] = "profit"
    goal_target: float = Field(default=250000.0, ge=0)
    marketing_notes: str = Field(default="", max_length=2000)
    channels: list[ChannelName] = Field(default_factory=lambda: list(ALL_CHANNELS))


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
    intent: Literal["interested", "purchase"] = "interested"


class SendEmailRequest(BaseModel):
    creative_id: str
    recipient_email: str = Field(..., min_length=5, max_length=200)


class SettingsUpdateRequest(BaseModel):
    gemini_api_key: str | None = None
    meta_access_token: str | None = None
    meta_ad_account_id: str | None = None
    google_ads_developer_token: str | None = None
    google_ads_customer_id: str | None = None
    google_ads_access_token: str | None = None
    sendgrid_api_key: str | None = None
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str | None = None
    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_from_number: str | None = None
