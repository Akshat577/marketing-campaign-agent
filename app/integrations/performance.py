from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.db import db_session
from app.integrations.providers import (
    GoogleAdsAdapter,
    MetaMarketingAdapter,
    PlatformMetrics,
    ProviderMetricsError,
    resolve_provider_settings,
)
from app.orm_models import CampaignRow, ChannelExecutionRow, utc_now_dt

AD_CHANNELS = {"meta_facebook", "meta_instagram", "google_ads"}


class CampaignMetricsSyncError(RuntimeError):
    pass


def sync_campaign_platform_metrics(campaign_id: str) -> dict[str, Any]:
    cfg = resolve_provider_settings()
    with db_session() as session:
        campaign = session.get(CampaignRow, campaign_id)
        if not campaign:
            raise ValueError("Campaign not found.")
        start_date = campaign.campaign_start_date
        try:
            end_date = datetime.now(ZoneInfo(campaign.campaign_timezone)).date()
        except (KeyError, ValueError) as exc:
            raise CampaignMetricsSyncError(
                "Campaign timezone is invalid; correct it before syncing."
            ) from exc
        currency = campaign.currency
        executions = (
            session.query(ChannelExecutionRow)
            .filter(
                ChannelExecutionRow.campaign_id == campaign_id,
                ChannelExecutionRow.channel.in_(AD_CHANNELS),
            )
            .order_by(ChannelExecutionRow.id.asc())
            .all()
        )
        snapshots = [
            {
                "id": row.id,
                "channel": row.channel,
                "external_campaign_id": row.external_campaign_id,
            }
            for row in executions
            if row.external_campaign_id
        ]

    if start_date > end_date:
        raise ValueError("The campaign start date is in the future; there are no metrics to sync.")
    if not snapshots:
        raise ValueError(
            "No Meta or Google campaign IDs are linked. Prepare the approved provider drafts first."
        )

    meta = MetaMarketingAdapter(cfg)
    google = GoogleAdsAdapter(cfg)
    results: list[tuple[int, str, PlatformMetrics]] = []
    try:
        for snapshot in snapshots:
            if snapshot["channel"] == "google_ads":
                metrics = google.fetch_campaign_metrics(
                    campaign_id=str(snapshot["external_campaign_id"]),
                    start_date=start_date,
                    end_date=end_date,
                )
            else:
                metrics = meta.fetch_campaign_metrics(
                    campaign_id=str(snapshot["external_campaign_id"]),
                    start_date=start_date,
                    end_date=end_date,
                )
            if metrics.currency != currency:
                raise CampaignMetricsSyncError(
                    f"{snapshot['channel']} account currency {metrics.currency} does not match "
                    f"campaign currency {currency}; metrics were not saved."
                )
            results.append((int(snapshot["id"]), str(snapshot["channel"]), metrics))
    except ProviderMetricsError as exc:
        raise CampaignMetricsSyncError(str(exc)) from exc

    synced_at = utc_now_dt()
    with db_session() as session:
        for execution_id, channel, metrics in results:
            row = session.get(ChannelExecutionRow, execution_id)
            if not row or row.campaign_id != campaign_id or row.channel != channel:
                raise CampaignMetricsSyncError(
                    "Campaign channel configuration changed during sync; retry the operation."
                )
            row.platform_reach = metrics.reach
            row.platform_impressions = metrics.impressions
            row.platform_clicks = metrics.clicks
            row.platform_spend = metrics.spend
            row.platform_currency = metrics.currency
            row.platform_metrics_start_date = start_date
            row.platform_metrics_end_date = end_date
            row.platform_metrics_synced_at = synced_at
            row.updated_at = synced_at

    return {
        "synced_at": synced_at.isoformat(),
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "currency": currency,
        "channels": [
            {
                "channel": channel,
                "reach": metrics.reach,
                "impressions": metrics.impressions,
                "clicks": metrics.clicks,
                "spend": metrics.spend,
                "currency": metrics.currency,
                "reach_available": metrics.reach is not None,
            }
            for _, channel, metrics in results
        ],
    }
