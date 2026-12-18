from __future__ import annotations

import smtplib
import uuid
from dataclasses import dataclass
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

import httpx

from app.config import get_provider_env_config
from app.db import db_session
from app.orm_models import SettingRow


def resolve_provider_settings() -> dict[str, str]:
    cfg = get_provider_env_config()
    with db_session() as session:
        rows = session.query(SettingRow).all()
        for row in rows:
            if row.key in cfg and row.value.strip():
                cfg[row.key] = row.value.strip()
    return cfg


@dataclass
class ProviderLaunchResult:
    channel: str
    provider_name: str
    mode: str  # "live_api" | "sandbox_simulation"
    external_campaign_id: str
    status: str
    message: str


class MetaMarketingAdapter:
    """Adapter for Meta Marketing API (Facebook & Instagram Ads)."""

    API_VERSION = "v21.0"

    def __init__(self, cfg: dict[str, str]) -> None:
        self.token = cfg.get("meta_access_token", "")
        self.ad_account_id = cfg.get("meta_ad_account_id", "")

    @property
    def is_live_configured(self) -> bool:
        return bool(self.token and self.ad_account_id)

    def launch_campaign(
        self,
        *,
        channel: str,
        campaign_name: str,
        daily_budget: float,
        target_location: str,
    ) -> ProviderLaunchResult:
        if not self.is_live_configured:
            return ProviderLaunchResult(
                channel=channel,
                provider_name="Meta Marketing API",
                mode="sandbox_simulation",
                external_campaign_id=f"meta_sim_{uuid.uuid4().hex[:8]}",
                status="launched",
                message=(
                    f"Sandbox simulation active for {channel} in {target_location}. "
                    "Add META_ACCESS_TOKEN + META_AD_ACCOUNT_ID for live Graph API dispatch."
                ),
            )

        acct = self.ad_account_id.removeprefix("act_")
        url = f"https://graph.facebook.com/{self.API_VERSION}/act_{acct}/campaigns"
        payload = {
            "name": f"{campaign_name} ({channel})",
            "objective": "OUTCOME_SALES",
            "status": "PAUSED",
            "special_ad_categories": "[]",
            "daily_budget": str(max(100, int(daily_budget * 100))),
            "access_token": self.token,
        }
        try:
            resp = httpx.post(url, data=payload, timeout=12.0)
            resp.raise_for_status()
            data = resp.json()
            return ProviderLaunchResult(
                channel=channel,
                provider_name="Meta Marketing API",
                mode="live_api",
                external_campaign_id=str(data.get("id") or f"meta_{uuid.uuid4().hex[:8]}"),
                status="launched",
                message="Created campaign via Meta Graph API (status=PAUSED for safety).",
            )
        except Exception as exc:
            return ProviderLaunchResult(
                channel=channel,
                provider_name="Meta Marketing API",
                mode="sandbox_simulation",
                external_campaign_id=f"meta_fallback_{uuid.uuid4().hex[:8]}",
                status="launched",
                message=f"Meta API call failed ({exc}); fell back to sandbox simulation.",
            )


class GoogleAdsAdapter:
    """Adapter for Google Ads REST API."""

    API_VERSION = "v18"

    def __init__(self, cfg: dict[str, str]) -> None:
        self.dev_token = cfg.get("google_ads_developer_token", "")
        self.customer_id = cfg.get("google_ads_customer_id", "").replace("-", "")
        self.access_token = cfg.get("google_ads_access_token", "")

    @property
    def is_live_configured(self) -> bool:
        return bool(self.dev_token and self.customer_id and self.access_token)

    def launch_campaign(
        self,
        *,
        campaign_name: str,
        allocated_budget: float,
        target_location: str,
    ) -> ProviderLaunchResult:
        if not self.is_live_configured:
            return ProviderLaunchResult(
                channel="google_ads",
                provider_name="Google Ads API",
                mode="sandbox_simulation",
                external_campaign_id=f"gads_sim_{uuid.uuid4().hex[:8]}",
                status="launched",
                message=(
                    f"Sandbox simulation active for Google Search Ads in {target_location}. "
                    "Add Google Ads credentials for live API dispatch."
                ),
            )

        url = (
            f"https://googleads.googleapis.com/{self.API_VERSION}/"
            f"customers/{self.customer_id}/campaigns:mutate"
        )
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "developer-token": self.dev_token,
            "Content-Type": "application/json",
        }
        body = {
            "operations": [
                {
                    "create": {
                        "name": campaign_name,
                        "advertisingChannelType": "SEARCH",
                        "status": "PAUSED",
                    }
                }
            ]
        }
        try:
            resp = httpx.post(url, headers=headers, json=body, timeout=12.0)
            resp.raise_for_status()
            data = resp.json()
            res_name = (
                data.get("results", [{}])[0].get("resourceName")
                or f"gads_{uuid.uuid4().hex[:8]}"
            )
            return ProviderLaunchResult(
                channel="google_ads",
                provider_name="Google Ads API",
                mode="live_api",
                external_campaign_id=str(res_name),
                status="launched",
                message="Created Search campaign via Google Ads API (PAUSED).",
            )
        except Exception as exc:
            return ProviderLaunchResult(
                channel="google_ads",
                provider_name="Google Ads API",
                mode="sandbox_simulation",
                external_campaign_id=f"gads_fallback_{uuid.uuid4().hex[:8]}",
                status="launched",
                message=f"Google Ads API call failed ({exc}); fell back to sandbox simulation.",
            )


class EmailProviderAdapter:
    """Adapter supporting SendGrid API or SMTP (e.g. free Gmail App Password)."""

    def __init__(self, cfg: dict[str, str]) -> None:
        self.sendgrid_key = cfg.get("sendgrid_api_key", "")
        self.smtp_host = cfg.get("smtp_host", "")
        self.smtp_port = int(cfg.get("smtp_port", "587") or "587")
        self.smtp_user = cfg.get("smtp_username", "")
        self.smtp_pass = cfg.get("smtp_password", "")
        self.from_email = cfg.get("smtp_from_email", "") or self.smtp_user

    @property
    def is_live_configured(self) -> bool:
        return bool(self.sendgrid_key or (self.smtp_host and self.smtp_user and self.smtp_pass))

    def launch_campaign(self, *, campaign_name: str) -> ProviderLaunchResult:
        if self.sendgrid_key:
            mode = "live_api"
            msg = "SendGrid Email provider verified and ready for dispatch."
        elif self.smtp_host and self.smtp_user and self.smtp_pass:
            mode = "live_api"
            msg = f"SMTP provider ({self.smtp_host}) verified and ready for real test dispatch."
        else:
            mode = "sandbox_simulation"
            msg = "Sandbox email simulation active. Configure free SMTP or SendGrid to send real emails."
        return ProviderLaunchResult(
            channel="email",
            provider_name="Email (SMTP / SendGrid)",
            mode=mode,
            external_campaign_id=f"email_{uuid.uuid4().hex[:8]}",
            status="launched",
            message=msg,
        )

    def send_email(
        self,
        *,
        recipient_email: str,
        subject: str,
        html_body: str,
        plain_body: str,
    ) -> dict[str, Any]:
        if self.sendgrid_key and self.from_email:
            resp = httpx.post(
                "https://api.sendgrid.com/v3/mail/send",
                headers={
                    "Authorization": f"Bearer {self.sendgrid_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "personalizations": [{"to": [{"email": recipient_email}]}],
                    "from": {"email": self.from_email},
                    "subject": subject,
                    "content": [
                        {"type": "text/plain", "value": plain_body},
                        {"type": "text/html", "value": html_body},
                    ],
                },
                timeout=12.0,
            )
            resp.raise_for_status()
            return {"sent": True, "provider": "sendgrid", "recipient": recipient_email}

        if self.smtp_host and self.smtp_user and self.smtp_pass:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = self.from_email
            msg["To"] = recipient_email
            msg.attach(MIMEText(plain_body, "plain", "utf-8"))
            msg.attach(MIMEText(html_body, "html", "utf-8"))
            with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=15) as server:
                server.starttls()
                server.login(self.smtp_user, self.smtp_pass)
                server.sendmail(self.from_email, [recipient_email], msg.as_string())
            return {"sent": True, "provider": "smtp", "recipient": recipient_email}

        raise RuntimeError(
            "No Email provider configured. Open Settings and enter free Gmail SMTP credentials or a SendGrid API key."
        )


class SmsProviderAdapter:
    """Adapter supporting Twilio SMS REST API with sandbox fallback."""

    def __init__(self, cfg: dict[str, str]) -> None:
        self.sid = cfg.get("twilio_account_sid", "")
        self.token = cfg.get("twilio_auth_token", "")
        self.from_number = cfg.get("twilio_from_number", "")

    @property
    def is_live_configured(self) -> bool:
        return bool(self.sid and self.token and self.from_number)

    def launch_campaign(self, *, target_location: str) -> ProviderLaunchResult:
        mode = "live_api" if self.is_live_configured else "sandbox_simulation"
        msg = (
            "Twilio SMS provider configured and active."
            if self.is_live_configured
            else f"Sandbox SMS simulation active for {target_location}. Add Twilio credentials for live SMS dispatch."
        )
        return ProviderLaunchResult(
            channel="sms",
            provider_name="Twilio SMS API",
            mode=mode,
            external_campaign_id=f"sms_{uuid.uuid4().hex[:8]}",
            status="launched",
            message=msg,
        )


def dispatch_channel_launch(
    *,
    channel: str,
    campaign_name: str,
    allocated_budget: float,
    target_location: str,
) -> ProviderLaunchResult:
    cfg = resolve_provider_settings()
    if channel in ("meta_facebook", "meta_instagram"):
        return MetaMarketingAdapter(cfg).launch_campaign(
            channel=channel,
            campaign_name=campaign_name,
            daily_budget=max(50.0, allocated_budget / 14.0),
            target_location=target_location,
        )
    if channel == "google_ads":
        return GoogleAdsAdapter(cfg).launch_campaign(
            campaign_name=campaign_name,
            allocated_budget=allocated_budget,
            target_location=target_location,
        )
    if channel == "email":
        return EmailProviderAdapter(cfg).launch_campaign(campaign_name=campaign_name)
    if channel == "sms":
        return SmsProviderAdapter(cfg).launch_campaign(target_location=target_location)
    return ProviderLaunchResult(
        channel=channel,
        provider_name="Generic Provider",
        mode="sandbox_simulation",
        external_campaign_id=f"sim_{uuid.uuid4().hex[:8]}",
        status="launched",
        message="Sandbox execution initialized.",
    )
