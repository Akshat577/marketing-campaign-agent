from __future__ import annotations

import smtplib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import httpx

from app.config import get_provider_env_config
from app.db import db_session
from app.orm_models import SettingRow
from app.security import decrypt_setting_value

logger = logging.getLogger(__name__)


def resolve_provider_settings() -> dict[str, str]:
    cfg = get_provider_env_config()
    with db_session() as session:
        rows = session.query(SettingRow).all()
        for row in rows:
            if row.key in cfg and row.value.strip():
                cfg[row.key] = decrypt_setting_value(row.key, row.value.strip())
    return cfg


@dataclass
class ProviderLaunchResult:
    channel: str
    provider_name: str
    mode: str
    external_campaign_id: str
    status: str
    message: str
    provider_resources: dict[str, Any] = field(default_factory=dict)


class ProviderDispatchError(RuntimeError):
    pass


class ProviderMetricsError(ProviderDispatchError):
    pass


@dataclass(frozen=True)
class PlatformMetrics:
    reach: int | None
    impressions: int
    clicks: int
    spend: float
    currency: str


_GOOGLE_COUNTRY_GEO_IDS = {
    "AE": "2784",
    "AU": "2036",
    "CA": "2124",
    "GB": "2826",
    "IN": "2356",
    "SG": "2702",
    "US": "2840",
}


def _ad_final_url(destination_url: str, creative: dict[str, Any]) -> str:
    parts = urlsplit(destination_url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update(creative.get("utm_params") or {})
    query["ref"] = str(creative["tracking_code"])
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


def _provider_error(provider: str, response: httpx.Response) -> ProviderDispatchError:
    return ProviderDispatchError(
        f"{provider} ad preparation failed (HTTP {response.status_code})."
    )


def _integer_metric(value: object, provider: str, field: str) -> int:
    try:
        result = int(value or 0)
    except (TypeError, ValueError) as exc:
        raise ProviderMetricsError(f"{provider} returned invalid {field} metrics.") from exc
    if result < 0:
        raise ProviderMetricsError(f"{provider} returned negative {field} metrics.")
    return result


def _float_metric(value: object, provider: str, field: str) -> float:
    try:
        result = float(value or 0)
    except (TypeError, ValueError) as exc:
        raise ProviderMetricsError(f"{provider} returned invalid {field} metrics.") from exc
    if result < 0:
        raise ProviderMetricsError(f"{provider} returned negative {field} metrics.")
    return round(result, 2)


class MetaMarketingAdapter:
    """Adapter for Meta Marketing API (Facebook & Instagram Ads)."""

    API_VERSION = "v27.0"

    def __init__(self, cfg: dict[str, str]) -> None:
        self.token = cfg.get("meta_access_token", "")
        self.ad_account_id = cfg.get("meta_ad_account_id", "")
        self.page_id = cfg.get("meta_page_id", "")
        self.instagram_actor_id = cfg.get("meta_instagram_actor_id", "")

    @property
    def is_live_configured(self) -> bool:
        return bool(self.token and self.ad_account_id)

    def fetch_campaign_metrics(
        self,
        *,
        campaign_id: str,
        start_date: date,
        end_date: date,
    ) -> PlatformMetrics:
        if not self.is_live_configured:
            raise ProviderMetricsError("Meta Ads credentials are not configured.")
        if not campaign_id.isdecimal():
            raise ProviderMetricsError("Meta campaign ID is invalid.")

        headers = {"Authorization": f"Bearer {self.token}"}
        account_id = self.ad_account_id.removeprefix("act_")
        try:
            account_response = httpx.get(
                f"https://graph.facebook.com/{self.API_VERSION}/act_{account_id}",
                headers=headers,
                params={"fields": "currency"},
                timeout=20.0,
            )
            account_response.raise_for_status()
            account_data = account_response.json()
            currency = account_data.get("currency") if isinstance(account_data, dict) else None
            if not isinstance(currency, str) or not currency:
                raise ProviderMetricsError("Meta Ads returned no account currency.")

            next_cursor = ""
            seen_cursors: set[str] = set()
            rows: list[dict[str, Any]] = []
            while True:
                params: dict[str, str] = {
                    "fields": "reach,impressions,clicks,spend",
                    "time_range": json.dumps(
                        {
                            "since": start_date.isoformat(),
                            "until": end_date.isoformat(),
                        }
                    ),
                    "limit": "500",
                }
                if next_cursor:
                    params["after"] = next_cursor
                response = httpx.get(
                    f"https://graph.facebook.com/{self.API_VERSION}/{campaign_id}/insights",
                    headers=headers,
                    params=params,
                    timeout=30.0,
                )
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("data"), list):
                    raise ProviderMetricsError("Meta Ads returned an invalid insights response.")
                rows.extend(row for row in data["data"] if isinstance(row, dict))
                paging = data.get("paging") or {}
                cursor = ((paging.get("cursors") or {}).get("after")
                          if isinstance(paging, dict)
                          else None)
                if not cursor:
                    break
                if cursor in seen_cursors:
                    raise ProviderMetricsError("Meta Ads repeated an insights page cursor.")
                seen_cursors.add(cursor)
                next_cursor = str(cursor)
        except httpx.HTTPStatusError as exc:
            raise ProviderMetricsError(
                f"Meta Ads metrics sync failed (HTTP {exc.response.status_code})."
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderMetricsError("Meta Ads metrics sync failed (network error).") from exc
        except ValueError as exc:
            raise ProviderMetricsError("Meta Ads returned invalid JSON.") from exc

        # Insights without breakdowns returns one campaign-level row; reach must not
        # be summed across rows if Meta changes that response shape.
        if len(rows) > 1:
            raise ProviderMetricsError(
                "Meta Ads returned multiple aggregate rows; refusing to overcount reach."
            )
        row = rows[0] if rows else {}
        return PlatformMetrics(
            reach=_integer_metric(row.get("reach"), "Meta Ads", "reach"),
            impressions=_integer_metric(row.get("impressions"), "Meta Ads", "impressions"),
            clicks=_integer_metric(row.get("clicks"), "Meta Ads", "clicks"),
            spend=_float_metric(row.get("spend"), "Meta Ads", "spend"),
            currency=currency,
        )

    def launch_campaign(
        self,
        *,
        channel: str,
        campaign_name: str,
        daily_budget: float,
        target_location: str,
        campaign_id: str = "",
        target_country_code: str = "IN",
        target_audience_desc: str = "",
        destination_url: str = "",
        meta_image_url: str = "",
        campaign_start_date: date | None = None,
        campaign_duration_days: int = 30,
        campaign_timezone: str = "Asia/Kolkata",
        creatives: list[dict[str, Any]] | None = None,
    ) -> ProviderLaunchResult:
        if not self.is_live_configured:
            return ProviderLaunchResult(
                channel=channel,
                provider_name="Meta Marketing API",
                mode="unavailable",
                external_campaign_id="",
                status="requires_configuration",
                message="Meta account credentials are not configured. No campaign was created.",
            )
        if not self.page_id:
            return ProviderLaunchResult(
                channel=channel,
                provider_name="Meta Marketing API",
                mode="unavailable",
                external_campaign_id="",
                status="requires_configuration",
                message="Configure a Facebook Page ID before preparing Meta ad creatives.",
            )
        if channel == "meta_instagram" and not self.instagram_actor_id:
            return ProviderLaunchResult(
                channel=channel,
                provider_name="Meta Marketing API",
                mode="unavailable",
                external_campaign_id="",
                status="requires_configuration",
                message="Configure an Instagram professional account ID before preparing Instagram ads.",
            )
        if not destination_url or not meta_image_url:
            raise ProviderDispatchError(
                "Meta ad drafts require a public HTTPS product URL and a public HTTPS JPG/PNG image URL."
            )
        if not campaign_id or not creatives:
            raise ProviderDispatchError("Meta ad drafts require a campaign ID and creative variants.")
        if campaign_start_date is None:
            raise ProviderDispatchError("A planned campaign start date is required for Meta ads.")
        try:
            timezone = ZoneInfo(campaign_timezone)
        except (KeyError, ValueError) as exc:
            raise ProviderDispatchError("The campaign timezone is invalid.") from exc
        now = datetime.now(timezone)
        if campaign_start_date < now.date():
            raise ProviderDispatchError(
                "The planned start date has passed. Update the campaign schedule before preparing ads."
            )
        if campaign_start_date == now.date():
            starts_at = now + timedelta(minutes=10)
        else:
            starts_at = datetime.combine(
                campaign_start_date, time(hour=9), tzinfo=timezone
            )
        ends_at = starts_at + timedelta(days=campaign_duration_days)
        daily_budget_cents = int(round(daily_budget * 100))
        if daily_budget_cents < 100:
            raise ProviderDispatchError(
                "Meta's daily budget allocation is below the minimum of one account-currency unit."
            )

        targeting: dict[str, Any] = {
            "geo_locations": {"countries": [target_country_code]},
            "publisher_platforms": [
                "facebook" if channel == "meta_facebook" else "instagram"
            ],
        }
        age_match = re.search(
            r"\b(\d{2})\s*(?:[-–—]|to)\s*(\d{2})\b",
            target_audience_desc,
            flags=re.IGNORECASE,
        )
        if age_match:
            targeting["age_min"] = max(18, min(65, int(age_match.group(1))))
            targeting["age_max"] = max(
                targeting["age_min"], min(65, int(age_match.group(2)))
            )
        if channel == "meta_facebook":
            targeting["facebook_positions"] = ["feed"]
        else:
            targeting["instagram_positions"] = ["stream", "story", "reels"]

        resources: dict[str, Any] = {
            "platform": "meta",
            "campaign_id": "",
            "adset_id": "",
            "creative_ids": [],
            "ad_ids": [],
        }
        acct = self.ad_account_id.removeprefix("act_")
        base_url = f"https://graph.facebook.com/{self.API_VERSION}/act_{acct}"
        headers = {"Authorization": f"Bearer {self.token}"}

        def create_object(
            edge: str,
            payload: dict[str, Any],
            idempotency_key: str,
            label: str,
        ) -> str:
            try:
                response = httpx.post(
                    f"{base_url}/{edge}",
                    data=payload,
                    headers={
                        **headers,
                        "X-Client-Idempotent-Key": idempotency_key,
                    },
                    timeout=30.0,
                )
                response.raise_for_status()
                body = response.json()
            except httpx.HTTPStatusError as exc:
                raise _provider_error("Meta", exc.response) from exc
            except httpx.HTTPError as exc:
                raise ProviderDispatchError(
                    f"Meta {label} creation failed (network error)."
                ) from exc
            except ValueError as exc:
                raise ProviderDispatchError(
                    f"Meta returned invalid JSON while creating {label}."
                ) from exc
            object_id = body.get("id") if isinstance(body, dict) else None
            if not isinstance(object_id, str) or not object_id.isdecimal():
                raise ProviderDispatchError(f"Meta returned no valid ID for {label}.")
            return object_id

        try:
            resources["campaign_id"] = create_object(
                "campaigns",
                {
                    "name": f"{campaign_name} ({channel})",
                    "objective": "OUTCOME_TRAFFIC",
                    "status": "PAUSED",
                    "special_ad_categories": "[]",
                },
                f"{campaign_id}_{channel}_campaign",
                "campaign",
            )
            resources["adset_id"] = create_object(
                "adsets",
                {
                    "name": f"{campaign_name} {channel} Ad Set",
                    "campaign_id": resources["campaign_id"],
                    "daily_budget": str(daily_budget_cents),
                    "billing_event": "IMPRESSIONS",
                    "optimization_goal": "LINK_CLICKS",
                    "status": "PAUSED",
                    "start_time": starts_at.isoformat(),
                    "end_time": ends_at.isoformat(),
                    "targeting": json.dumps(targeting, separators=(",", ":")),
                },
                f"{campaign_id}_{channel}_adset",
                "ad set",
            )
            for creative in creatives:
                variant_id = str(creative["id"])
                final_url = _ad_final_url(destination_url, creative)
                creative_id = create_object(
                    "adcreatives",
                    {
                        "name": f"{campaign_name} {creative['variant_name']}",
                        "object_story_spec": json.dumps(
                            {
                                "page_id": self.page_id,
                                **(
                                    {"instagram_actor_id": self.instagram_actor_id}
                                    if channel == "meta_instagram"
                                    else {}
                                ),
                                "link_data": {
                                    "message": str(creative["body_text"]),
                                    "link": final_url,
                                    "name": str(creative["headline"]),
                                    "description": str(creative["body_text"])[:200],
                                    "picture": meta_image_url,
                                    "call_to_action": {
                                        "type": "SHOP_NOW",
                                        "value": {"link": final_url},
                                    },
                                },
                            },
                            separators=(",", ":"),
                        ),
                    },
                    f"{campaign_id}_{channel}_{variant_id}_creative",
                    "ad creative",
                )
                resources["creative_ids"].append(creative_id)
                ad_id = create_object(
                    "ads",
                    {
                        "name": f"{campaign_name} {creative['variant_name']}",
                        "adset_id": resources["adset_id"],
                        "creative": json.dumps({"creative_id": creative_id}),
                        "status": "PAUSED",
                    },
                    f"{campaign_id}_{channel}_{variant_id}_ad",
                    "ad",
                )
                resources["ad_ids"].append(ad_id)
        except ProviderDispatchError:
            raise

        resources["complete"] = True
        return ProviderLaunchResult(
            channel=channel,
            provider_name="Meta Marketing API",
            mode="paused_draft",
            external_campaign_id=resources["campaign_id"],
            status="paused_draft_ready",
            message="Complete campaign, targeted ad set, creatives, and ads are prepared paused.",
            provider_resources=resources,
        )

    def enable_ad_children(self, resources: dict[str, Any]) -> None:
        adset_id = resources.get("adset_id")
        ad_ids = resources.get("ad_ids")
        if (
            not isinstance(adset_id, str)
            or not adset_id.isdecimal()
            or not isinstance(ad_ids, list)
            or not ad_ids
            or any(not isinstance(ad_id, str) or not ad_id.isdecimal() for ad_id in ad_ids)
        ):
            raise ProviderDispatchError("Meta draft is missing its ad set or ad IDs.")
        self._set_meta_statuses(
            [(ad_id, "ACTIVE") for ad_id in ad_ids]
            + [(adset_id, "ACTIVE")]
        )

    def enable_campaign(self, resources: dict[str, Any]) -> None:
        campaign_id = resources.get("campaign_id")
        if not isinstance(campaign_id, str) or not campaign_id.isdecimal():
            raise ProviderDispatchError("Meta draft is missing its campaign ID.")
        self._set_meta_statuses([(campaign_id, "ACTIVE")])

    def _set_meta_statuses(self, updates: list[tuple[str, str]]) -> None:
        if not self.is_live_configured:
            raise ProviderDispatchError("Meta Ads credentials are not configured.")
        for object_id, status in updates:
            try:
                response = httpx.post(
                    f"https://graph.facebook.com/{self.API_VERSION}/{object_id}",
                    data={"status": status},
                    headers={"Authorization": f"Bearer {self.token}"},
                    timeout=20.0,
                )
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise _provider_error("Meta", exc.response) from exc
            except httpx.HTTPError as exc:
                raise ProviderDispatchError(
                    "Meta ad publishing failed (network error)."
                ) from exc


class GoogleAdsAdapter:
    """Adapter for Google Ads REST API."""

    API_VERSION = "v26"

    def __init__(self, cfg: dict[str, str]) -> None:
        self.dev_token = cfg.get("google_ads_developer_token", "")
        self.customer_id = cfg.get("google_ads_customer_id", "").replace("-", "")
        self.login_customer_id = cfg.get("google_ads_login_customer_id", "").replace("-", "")
        self.access_token = cfg.get("google_ads_access_token", "")

    @property
    def is_live_configured(self) -> bool:
        return bool(self.dev_token and self.customer_id and self.access_token)

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "developer-token": self.dev_token,
            "Content-Type": "application/json",
        }
        if self.login_customer_id:
            headers["login-customer-id"] = self.login_customer_id
        return headers

    def _mutate(self, operations: list[dict[str, Any]], *, validate_only: bool) -> dict[str, Any]:
        url = (
            f"https://googleads.googleapis.com/{self.API_VERSION}/"
            f"customers/{self.customer_id}/googleAds:mutate"
        )
        try:
            response = httpx.post(
                url,
                headers=self._headers(),
                json={
                    "mutateOperations": operations,
                    "partialFailure": False,
                    "validateOnly": validate_only,
                },
                timeout=45.0,
            )
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPStatusError as exc:
            raise _provider_error("Google Ads", exc.response) from exc
        except httpx.HTTPError as exc:
            raise ProviderDispatchError(
                "Google Ads mutation failed (network error)."
            ) from exc
        except ValueError as exc:
            raise ProviderDispatchError("Google Ads returned invalid JSON.") from exc
        if not isinstance(body, dict):
            raise ProviderDispatchError("Google Ads returned an invalid mutation response.")
        return body

    def _search(self, query: str) -> list[dict[str, Any]]:
        url = (
            f"https://googleads.googleapis.com/{self.API_VERSION}/"
            f"customers/{self.customer_id}/googleAds:search"
        )
        try:
            response = httpx.post(
                url,
                headers=self._headers(),
                json={"query": query, "pageSize": 1000},
                timeout=30.0,
            )
            response.raise_for_status()
            body = response.json()
        except httpx.HTTPStatusError as exc:
            raise _provider_error("Google Ads", exc.response) from exc
        except httpx.HTTPError as exc:
            raise ProviderDispatchError(
                "Google Ads draft lookup failed (network error)."
            ) from exc
        except ValueError as exc:
            raise ProviderDispatchError("Google Ads returned invalid lookup JSON.") from exc
        results = body.get("results", []) if isinstance(body, dict) else None
        if not isinstance(results, list) or not all(
            isinstance(row, dict) for row in results
        ):
            raise ProviderDispatchError("Google Ads returned an invalid draft lookup response.")
        return results

    def fetch_campaign_metrics(
        self,
        *,
        campaign_id: str,
        start_date: date,
        end_date: date,
    ) -> PlatformMetrics:
        if not self.is_live_configured:
            raise ProviderMetricsError("Google Ads credentials are not configured.")
        if not campaign_id.isdecimal():
            raise ProviderMetricsError("Google Ads campaign ID is invalid.")

        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "developer-token": self.dev_token,
            "Content-Type": "application/json",
        }
        if self.login_customer_id:
            headers["login-customer-id"] = self.login_customer_id
        url = (
            f"https://googleads.googleapis.com/{self.API_VERSION}/"
            f"customers/{self.customer_id}/googleAds:search"
        )
        reach_supported = (end_date - start_date).days < 92
        selected_metrics = (
            "metrics.impressions, metrics.clicks, metrics.cost_micros"
            + (", metrics.unique_users" if reach_supported else "")
        )
        query = (
            "SELECT campaign.id, customer.currency_code, "
            f"{selected_metrics} FROM campaign "
            f"WHERE campaign.id = {campaign_id} "
            f"AND segments.date BETWEEN '{start_date.isoformat()}' "
            f"AND '{end_date.isoformat()}'"
        )
        try:
            rows: list[dict[str, Any]] = []
            page_token = ""
            seen_tokens: set[str] = set()
            while True:
                body: dict[str, Any] = {"query": query, "pageSize": 10000}
                if page_token:
                    body["pageToken"] = page_token
                response = httpx.post(url, headers=headers, json=body, timeout=30.0)
                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict) or not isinstance(data.get("results", []), list):
                    raise ProviderMetricsError("Google Ads returned an invalid search response.")
                rows.extend(row for row in data.get("results", []) if isinstance(row, dict))
                next_token = data.get("nextPageToken")
                if not next_token:
                    break
                if next_token in seen_tokens:
                    raise ProviderMetricsError("Google Ads repeated a metrics page token.")
                seen_tokens.add(str(next_token))
                page_token = str(next_token)

            if len(rows) > 1:
                raise ProviderMetricsError(
                    "Google Ads returned multiple aggregate rows; refusing to overcount reach."
                )
            if rows:
                row = rows[0]
                currency = (row.get("customer") or {}).get("currencyCode")
                metrics = row.get("metrics") or {}
                if not isinstance(currency, str) or not currency:
                    raise ProviderMetricsError("Google Ads returned no customer currency.")
                reach = (
                    _integer_metric(metrics.get("uniqueUsers"), "Google Ads", "reach")
                    if reach_supported
                    else None
                )
                return PlatformMetrics(
                    reach=reach,
                    impressions=_integer_metric(
                        metrics.get("impressions"), "Google Ads", "impressions"
                    ),
                    clicks=_integer_metric(metrics.get("clicks"), "Google Ads", "clicks"),
                    spend=round(
                        _integer_metric(metrics.get("costMicros"), "Google Ads", "spend")
                        / 1_000_000,
                        2,
                    ),
                    currency=currency,
                )
        except httpx.HTTPStatusError as exc:
            raise ProviderMetricsError(
                f"Google Ads metrics sync failed (HTTP {exc.response.status_code})."
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderMetricsError("Google Ads metrics sync failed (network error).") from exc
        except ValueError as exc:
            raise ProviderMetricsError("Google Ads returned invalid JSON.") from exc

        # Empty campaign reports still need the customer currency for validation.
        currency_query = "SELECT customer.currency_code FROM customer LIMIT 1"
        try:
            response = httpx.post(
                url,
                headers=headers,
                json={"query": currency_query, "pageSize": 1},
                timeout=20.0,
            )
            response.raise_for_status()
            data = response.json()
            results = data.get("results", []) if isinstance(data, dict) else []
            currency = (
                (results[0].get("customer") or {}).get("currencyCode")
                if results and isinstance(results[0], dict)
                else None
            )
            if not isinstance(currency, str) or not currency:
                raise ProviderMetricsError("Google Ads returned no customer currency.")
        except httpx.HTTPStatusError as exc:
            raise ProviderMetricsError(
                f"Google Ads metrics sync failed (HTTP {exc.response.status_code})."
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderMetricsError("Google Ads metrics sync failed (network error).") from exc
        except ValueError as exc:
            raise ProviderMetricsError("Google Ads returned invalid JSON.") from exc
        return PlatformMetrics(
            reach=None if not reach_supported else 0,
            impressions=0,
            clicks=0,
            spend=0.0,
            currency=currency,
        )

    def launch_campaign(
        self,
        *,
        campaign_name: str,
        allocated_budget: float,
        target_location: str,
        campaign_id: str = "",
        target_country_code: str = "IN",
        destination_url: str = "",
        campaign_start_date: date | None = None,
        campaign_duration_days: int = 30,
        campaign_timezone: str = "Asia/Kolkata",
        creatives: list[dict[str, Any]] | None = None,
    ) -> ProviderLaunchResult:
        if not self.is_live_configured:
            return ProviderLaunchResult(
                channel="google_ads",
                provider_name="Google Ads API",
                mode="unavailable",
                external_campaign_id="",
                status="requires_configuration",
                message="Google Ads credentials are not configured. No campaign was created.",
            )
        if not campaign_id or not creatives:
            raise ProviderDispatchError(
                "Google Search ad drafts require a campaign ID and creative variants."
            )
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", campaign_id):
            raise ProviderDispatchError("Google Search campaign ID is invalid.")
        if not destination_url:
            raise ProviderDispatchError(
                "Google Search ad drafts require a public HTTPS product or checkout URL."
            )
        if campaign_start_date is None:
            raise ProviderDispatchError("A planned campaign start date is required for Google Ads.")
        try:
            local_today = datetime.now(ZoneInfo(campaign_timezone)).date()
        except (KeyError, ValueError) as exc:
            raise ProviderDispatchError("The campaign timezone is invalid.") from exc
        if campaign_start_date < local_today:
            raise ProviderDispatchError(
                "The planned start date has passed. Update the campaign schedule before preparing ads."
            )
        geo_id = _GOOGLE_COUNTRY_GEO_IDS.get(target_country_code)
        if not geo_id:
            raise ProviderDispatchError(
                f"Google Ads country targeting is not configured for {target_country_code}."
            )
        budget_micros = int(round(allocated_budget / campaign_duration_days * 1_000_000))
        if budget_micros <= 0:
            raise ProviderDispatchError("The Google Ads daily budget must be positive.")

        customer = self.customer_id
        provider_campaign_name = f"{campaign_name[:190]} [{campaign_id}]"
        budget_resource = f"customers/{customer}/campaignBudgets/-1"
        campaign_resource = f"customers/{customer}/campaigns/-2"
        ad_group_resource = f"customers/{customer}/adGroups/-3"
        end_date = campaign_start_date + timedelta(days=campaign_duration_days - 1)
        operations: list[dict[str, Any]] = [
            {
                "campaignBudgetOperation": {
                    "create": {
                        "resourceName": budget_resource,
                        "name": f"{provider_campaign_name} Budget",
                        "amountMicros": str(budget_micros),
                        "deliveryMethod": "STANDARD",
                        "explicitlyShared": False,
                    }
                }
            },
            {
                "campaignOperation": {
                    "create": {
                        "resourceName": campaign_resource,
                        "name": provider_campaign_name,
                        "advertisingChannelType": "SEARCH",
                        "status": "PAUSED",
                        "campaignBudget": budget_resource,
                        "startDate": campaign_start_date.strftime("%Y%m%d"),
                        "endDate": end_date.strftime("%Y%m%d"),
                        "containsEuPoliticalAdvertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
                        "biddingStrategyType": "MANUAL_CPC",
                        "manualCpc": {"enhancedCpcEnabled": False},
                        "networkSettings": {
                            "targetGoogleSearch": True,
                            "targetSearchNetwork": False,
                            "targetContentNetwork": False,
                        },
                    }
                }
            },
            {
                "campaignCriterionOperation": {
                    "create": {
                        "campaign": campaign_resource,
                        "location": {
                            "geoTargetConstant": f"geoTargetConstants/{geo_id}"
                        },
                    }
                }
            },
            {
                "adGroupOperation": {
                    "create": {
                        "resourceName": ad_group_resource,
                        "name": f"{provider_campaign_name} Search",
                        "campaign": campaign_resource,
                        "status": "PAUSED",
                        "type": "SEARCH_STANDARD",
                        "cpcBidMicros": "1000000",
                    }
                }
            },
        ]

        keywords: list[str] = []
        for creative in creatives:
            for keyword in (creative.get("metadata") or {}).get("keywords", []):
                normalized = str(keyword).strip()
                if normalized and normalized.casefold() not in {
                    item.casefold() for item in keywords
                }:
                    keywords.append(normalized[:80])
        if not keywords:
            raise ProviderDispatchError(
                "Google Search ad drafts need at least one valid keyword."
            )
        for keyword in keywords[:20]:
            operations.append(
                {
                    "adGroupCriterionOperation": {
                        "create": {
                            "adGroup": ad_group_resource,
                            "status": "PAUSED",
                            "keyword": {"text": keyword, "matchType": "PHRASE"},
                        }
                    }
                }
            )

        for creative in creatives:
            metadata = creative.get("metadata") or {}
            headlines = self._unique_ad_texts(metadata.get("headlines", []), 30, 15)
            descriptions = self._unique_ad_texts(
                metadata.get("descriptions", []), 90, 4
            )
            headlines = self._complete_rsa_headlines(
                headlines, str(creative.get("headline") or campaign_name)
            )
            if len(descriptions) < 2:
                body_text = str(creative.get("body_text") or "")
                descriptions = self._unique_ad_texts(
                    [*descriptions, body_text, f"Explore {campaign_name} online."],
                    90,
                    4,
                )
            if len(descriptions) < 2:
                raise ProviderDispatchError(
                    f"Google Search creative '{creative.get('variant_name')}' needs two distinct descriptions."
                )
            path = str(metadata.get("display_path") or "shop/offer").split("/")
            rsa: dict[str, Any] = {
                "headlines": [{"text": text} for text in headlines],
                "descriptions": [{"text": text} for text in descriptions],
            }
            if path and path[0]:
                rsa["path1"] = re.sub(r"[^A-Za-z0-9_-]", "", path[0])[:15]
            if len(path) > 1 and path[1]:
                rsa["path2"] = re.sub(r"[^A-Za-z0-9_-]", "", path[1])[:15]
            operations.append(
                {
                    "adGroupAdOperation": {
                        "create": {
                            "adGroup": ad_group_resource,
                            "status": "PAUSED",
                            "ad": {
                                "finalUrls": [
                                    _ad_final_url(destination_url, creative)
                                ],
                                "responsiveSearchAd": rsa,
                            },
                        }
                    }
                }
            )

        existing_resources = self._find_existing_campaign(
            provider_campaign_name,
            expected_ads=len(creatives),
        )
        if existing_resources:
            campaign_id_match = re.search(
                r"/campaigns/(\d+)$",
                existing_resources["campaign_resource_name"],
            )
            if not campaign_id_match:
                raise ProviderDispatchError(
                    "Google Ads returned an invalid existing campaign ID."
                )
            return ProviderLaunchResult(
                channel="google_ads",
                provider_name="Google Ads API",
                mode="paused_draft",
                external_campaign_id=campaign_id_match.group(1),
                status="paused_draft_ready",
                message="Recovered the complete paused Search draft from the Google Ads account.",
                provider_resources=existing_resources,
            )

        try:
            self._mutate(operations, validate_only=True)
            result = self._mutate(operations, validate_only=False)
        except ProviderDispatchError:
            raise

        responses = result.get("mutateOperationResponses")
        if not isinstance(responses, list) or len(responses) != len(operations):
            raise ProviderDispatchError(
                "Google Ads returned an incomplete campaign creation response."
            )

        def result_resource(index: int, result_key: str) -> str:
            response = responses[index]
            item = response.get(result_key) if isinstance(response, dict) else None
            resource_name = item.get("resourceName") if isinstance(item, dict) else None
            if not isinstance(resource_name, str) or not resource_name:
                raise ProviderDispatchError(
                    "Google Ads did not return all created resource names."
                )
            return resource_name

        budget_name = result_resource(0, "campaignBudgetResult")
        campaign_name_resource = result_resource(1, "campaignResult")
        ad_group_name = result_resource(3, "adGroupResult")
        ad_operation_start = 4 + min(20, len(keywords))
        ad_names = [
            result_resource(index, "adGroupAdResult")
            for index in range(ad_operation_start, len(responses))
        ]
        campaign_match = re.search(r"/campaigns/(\d+)$", campaign_name_resource)
        if not campaign_match or not ad_names:
            raise ProviderDispatchError("Google Ads returned invalid campaign or ad IDs.")
        resources = {
            "platform": "google",
            "budget_resource_name": budget_name,
            "campaign_resource_name": campaign_name_resource,
            "ad_group_resource_name": ad_group_name,
            "ad_group_ad_resource_names": ad_names,
            "complete": True,
        }
        return ProviderLaunchResult(
            channel="google_ads",
            provider_name="Google Ads API",
            mode="paused_draft",
            external_campaign_id=campaign_match.group(1),
            status="paused_draft_ready",
            message="Complete Search campaign, budget, country targeting, keywords, and paused RSAs are prepared.",
            provider_resources=resources,
        )

    def _find_existing_campaign(
        self,
        campaign_name: str,
        *,
        expected_ads: int,
    ) -> dict[str, Any] | None:
        escaped_name = campaign_name.replace("\\", "\\\\").replace("'", "\\'")
        campaigns = self._search(
            "SELECT campaign.id, campaign.resource_name, campaign.status "
            f"FROM campaign WHERE campaign.name = '{escaped_name}' LIMIT 2"
        )
        if not campaigns:
            return None
        if len(campaigns) != 1:
            raise ProviderDispatchError(
                "Multiple Google Ads campaigns match this draft ID; resolve them in Google Ads before retrying."
            )
        campaign = campaigns[0].get("campaign")
        if not isinstance(campaign, dict) or campaign.get("status") != "PAUSED":
            raise ProviderDispatchError(
                "A matching Google Ads campaign exists but is not paused. Verify it in Google Ads before retrying."
            )
        campaign_id = str(campaign.get("id") or "")
        campaign_resource = campaign.get("resourceName")
        if (
            not campaign_id.isdecimal()
            or campaign_resource
            != f"customers/{self.customer_id}/campaigns/{campaign_id}"
        ):
            raise ProviderDispatchError(
                "Google Ads returned invalid identifiers for an existing campaign."
            )
        ad_rows = self._search(
            "SELECT campaign.campaign_budget, ad_group.resource_name, "
            "ad_group_ad.resource_name FROM ad_group_ad "
            f"WHERE campaign.id = {campaign_id} "
            "AND campaign.status = 'PAUSED' "
            "AND ad_group.status = 'PAUSED' "
            "AND ad_group_ad.status = 'PAUSED'"
        )
        group_names = {
            str((row.get("adGroup") or {}).get("resourceName", ""))
            for row in ad_rows
            if isinstance(row.get("adGroup"), dict)
        }
        ad_names = [
            str((row.get("adGroupAd") or {}).get("resourceName", ""))
            for row in ad_rows
            if isinstance(row.get("adGroupAd"), dict)
        ]
        budget_names = {
            str((row.get("campaign") or {}).get("campaignBudget", ""))
            for row in ad_rows
            if isinstance(row.get("campaign"), dict)
        }
        if (
            len(group_names) != 1
            or len(ad_names) != expected_ads
            or len(budget_names) != 1
            or any(not name for name in (*group_names, *ad_names, *budget_names))
            or not next(iter(group_names), "").startswith(
                f"customers/{self.customer_id}/adGroups/"
            )
            or not next(iter(budget_names), "").startswith(
                f"customers/{self.customer_id}/campaignBudgets/"
            )
            or any(
                not name.startswith(f"customers/{self.customer_id}/adGroupAds/")
                for name in ad_names
            )
        ):
            raise ProviderDispatchError(
                "A matching Google Ads campaign exists but its paused ad structure is incomplete; review it in Google Ads."
            )
        return {
            "platform": "google",
            "budget_resource_name": next(iter(budget_names)),
            "campaign_resource_name": campaign_resource,
            "ad_group_resource_name": next(iter(group_names)),
            "ad_group_ad_resource_names": ad_names,
            "complete": True,
        }

    @staticmethod
    def _unique_ad_texts(values: object, max_length: int, limit: int) -> list[str]:
        if not isinstance(values, list):
            return []
        result: list[str] = []
        seen: set[str] = set()
        for value in values:
            text = re.sub(r"\s+", " ", str(value)).strip()[:max_length]
            if text and text.casefold() not in seen:
                result.append(text)
                seen.add(text.casefold())
            if len(result) == limit:
                break
        return result

    @staticmethod
    def _complete_rsa_headlines(headlines: list[str], fallback: str) -> list[str]:
        result = list(headlines)
        for candidate in (fallback, "Shop Official Offer", "Order Online Today"):
            text = re.sub(r"\s+", " ", candidate).strip()[:30]
            if text and text.casefold() not in {item.casefold() for item in result}:
                result.append(text)
            if len(result) >= 3:
                break
        if len(result) < 3:
            raise ProviderDispatchError(
                "Google Search ads require at least three distinct headlines."
            )
        return result[:15]

    def enable_ad_children(self, resources: dict[str, Any]) -> None:
        ad_group = resources.get("ad_group_resource_name")
        ads = resources.get("ad_group_ad_resource_names")
        if (
            not isinstance(ad_group, str)
            or not ad_group.startswith(f"customers/{self.customer_id}/adGroups/")
            or not isinstance(ads, list)
            or not ads
            or any(
                not isinstance(name, str)
                or not name.startswith(f"customers/{self.customer_id}/adGroupAds/")
                for name in ads
            )
        ):
            raise ProviderDispatchError("Google Ads draft is missing its ad group or ad IDs.")
        operations: list[dict[str, Any]] = [
            {
                "adGroupOperation": {
                    "update": {"resourceName": ad_group, "status": "ENABLED"},
                    "updateMask": "status",
                }
            }
        ]
        operations.extend(
            {
                "adGroupAdOperation": {
                    "update": {"resourceName": resource_name, "status": "ENABLED"},
                    "updateMask": "status",
                }
            }
            for resource_name in ads
        )
        self._mutate(operations, validate_only=True)
        self._mutate(operations, validate_only=False)

    def enable_campaign(self, resources: dict[str, Any]) -> None:
        campaign = resources.get("campaign_resource_name")
        if (
            not isinstance(campaign, str)
            or not campaign.startswith(f"customers/{self.customer_id}/campaigns/")
        ):
            raise ProviderDispatchError("Google Ads draft is missing its campaign resource name.")
        operations = [
            {
                "campaignOperation": {
                    "update": {"resourceName": campaign, "status": "ENABLED"},
                    "updateMask": "status",
                }
            }
        ]
        self._mutate(operations, validate_only=True)
        self._mutate(operations, validate_only=False)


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
        return bool(
            (self.sendgrid_key and self.from_email)
            or (self.smtp_host and self.smtp_user and self.smtp_pass)
        )

    def launch_campaign(self, *, campaign_name: str) -> ProviderLaunchResult:
        if self.sendgrid_key and self.from_email:
            configured = True
            provider = "SendGrid Email"
        elif self.smtp_host and self.smtp_user and self.smtp_pass:
            configured = True
            provider = f"SMTP ({self.smtp_host})"
        else:
            configured = False
            provider = "Email (SMTP / SendGrid)"
        return ProviderLaunchResult(
            channel="email",
            provider_name=provider,
            mode="provider_ready" if configured else "unavailable",
            external_campaign_id="",
            status="ready_to_send" if configured else "requires_configuration",
            message=(
                "Provider credentials are configured, but no audience was selected and no email was sent."
                if configured
                else "Email provider credentials are not configured. No email was sent."
            ),
        )

    def send_email(
        self,
        *,
        recipient_email: str,
        subject: str,
        html_body: str,
        plain_body: str,
        unsubscribe_url: str | None = None,
        custom_args: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        if self.sendgrid_key and self.from_email:
            headers = {}
            if unsubscribe_url:
                headers = {
                    "List-Unsubscribe": f"<{unsubscribe_url}>",
                    "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                }
            try:
                resp = httpx.post(
                    "https://api.sendgrid.com/v3/mail/send",
                    headers={
                        "Authorization": f"Bearer {self.sendgrid_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "personalizations": [
                            {
                                "to": [{"email": recipient_email}],
                                **({"custom_args": custom_args} if custom_args else {}),
                            }
                        ],
                        "from": {"email": self.from_email},
                        "subject": subject,
                        "headers": headers,
                        "content": [
                            {"type": "text/plain", "value": plain_body},
                            {"type": "text/html", "value": html_body},
                        ],
                    },
                    timeout=12.0,
                )
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if (
                    exc.response.status_code in {401, 403}
                    and self.smtp_host
                    and self.smtp_user
                    and self.smtp_pass
                ):
                    logger.warning(
                        "SendGrid rejected email with HTTP %s; falling back to configured SMTP.",
                        exc.response.status_code,
                    )
                else:
                    raise ProviderDispatchError(
                        f"SendGrid email delivery failed (HTTP {exc.response.status_code})."
                    ) from exc
            except httpx.HTTPError as exc:
                raise ProviderDispatchError("SendGrid email delivery failed (network error).") from exc
            else:
                return {
                    "sent": True,
                    "provider": "sendgrid",
                    "message_id": resp.headers.get("X-Message-Id", ""),
                }

        if self.smtp_host and self.smtp_user and self.smtp_pass:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = self.from_email
            msg["To"] = recipient_email
            if unsubscribe_url:
                msg["List-Unsubscribe"] = f"<{unsubscribe_url}>"
                msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
            msg.attach(MIMEText(plain_body, "plain", "utf-8"))
            msg.attach(MIMEText(html_body, "html", "utf-8"))
            try:
                with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=15) as server:
                    server.starttls()
                    server.login(self.smtp_user, self.smtp_pass)
                    server.sendmail(self.from_email, [recipient_email], msg.as_string())
            except (OSError, smtplib.SMTPException) as exc:
                raise ProviderDispatchError("SMTP email delivery failed.") from exc
            return {"sent": True, "provider": "smtp", "message_id": ""}

        raise RuntimeError(
            "No Email provider configured. Open Settings and enter free Gmail SMTP credentials or a SendGrid API key."
        )


class SmsProviderAdapter:
    """Twilio SMS REST adapter."""

    def __init__(self, cfg: dict[str, str]) -> None:
        self.sid = cfg.get("twilio_account_sid", "")
        self.token = cfg.get("twilio_auth_token", "")
        self.from_number = cfg.get("twilio_from_number", "")

    @property
    def is_live_configured(self) -> bool:
        return bool(self.sid and self.token and self.from_number)

    def launch_campaign(self, *, target_location: str) -> ProviderLaunchResult:
        if self.is_live_configured:
            return ProviderLaunchResult(
                channel="sms",
                provider_name="Twilio SMS API",
                mode="provider_ready",
                external_campaign_id="",
                status="ready_to_send",
                message=(
                    "Twilio is configured. No messages were sent; recipients still require consent "
                    "and a separate send approval."
                ),
            )
        return ProviderLaunchResult(
            channel="sms",
            provider_name="Twilio SMS API",
            mode="unavailable",
            external_campaign_id="",
            status="requires_configuration",
            message="Twilio credentials are incomplete. No message was sent.",
        )

    def send_sms(
        self,
        *,
        recipient_phone: str,
        message: str,
        status_callback: str | None = None,
    ) -> dict[str, str | bool]:
        if not self.is_live_configured:
            raise RuntimeError("Twilio is not configured.")
        data = {
            "To": recipient_phone,
            "From": self.from_number,
            "Body": message,
        }
        if status_callback:
            data["StatusCallback"] = status_callback
        try:
            response = httpx.post(
                f"https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Messages.json",
                data=data,
                auth=(self.sid, self.token),
                timeout=15.0,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ProviderDispatchError(
                f"Twilio SMS delivery failed (HTTP {exc.response.status_code})."
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderDispatchError("Twilio SMS delivery failed (network error).") from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise ProviderDispatchError("Twilio returned an invalid response.") from exc
        message_id = data.get("sid") if isinstance(data, dict) else None
        if not message_id:
            raise ProviderDispatchError("Twilio returned no message ID.")
        return {"sent": True, "provider": "twilio", "message_id": str(message_id)}


def dispatch_channel_launch(
    *,
    channel: str,
    campaign_name: str,
    allocated_budget: float,
    target_location: str,
    campaign_id: str = "",
    target_country_code: str = "IN",
    target_audience_desc: str = "",
    destination_url: str = "",
    meta_image_url: str = "",
    campaign_start_date: date | None = None,
    campaign_duration_days: int = 30,
    campaign_timezone: str = "Asia/Kolkata",
    creatives: list[dict[str, Any]] | None = None,
) -> ProviderLaunchResult:
    cfg = resolve_provider_settings()
    if channel in ("meta_facebook", "meta_instagram"):
        return MetaMarketingAdapter(cfg).launch_campaign(
            channel=channel,
            campaign_name=campaign_name,
            daily_budget=allocated_budget / campaign_duration_days,
            target_location=target_location,
            campaign_id=campaign_id,
            target_country_code=target_country_code,
            target_audience_desc=target_audience_desc,
            destination_url=destination_url,
            meta_image_url=meta_image_url,
            campaign_start_date=campaign_start_date,
            campaign_duration_days=campaign_duration_days,
            campaign_timezone=campaign_timezone,
            creatives=creatives,
        )
    if channel == "google_ads":
        return GoogleAdsAdapter(cfg).launch_campaign(
            campaign_name=campaign_name,
            allocated_budget=allocated_budget,
            target_location=target_location,
            campaign_id=campaign_id,
            target_country_code=target_country_code,
            destination_url=destination_url,
            campaign_start_date=campaign_start_date,
            campaign_duration_days=campaign_duration_days,
            campaign_timezone=campaign_timezone,
            creatives=creatives,
        )
    if channel == "email":
        return EmailProviderAdapter(cfg).launch_campaign(campaign_name=campaign_name)
    if channel == "sms":
        return SmsProviderAdapter(cfg).launch_campaign(target_location=target_location)
    return ProviderLaunchResult(
        channel=channel,
        provider_name="Generic Provider",
        mode="unavailable",
        external_campaign_id="",
        status="not_implemented",
        message=f"No execution adapter is implemented for {channel}.",
    )
