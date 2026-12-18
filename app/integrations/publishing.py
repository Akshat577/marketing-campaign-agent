from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import and_, or_, update

from app.db import db_session, json_loads
from app.integrations.providers import (
    GoogleAdsAdapter,
    MetaMarketingAdapter,
    ProviderDispatchError,
    resolve_provider_settings,
)
from app.orm_models import AgentLogRow, CampaignRow, ChannelExecutionRow, utc_now_dt

AD_CHANNELS = {"meta_facebook", "meta_instagram", "google_ads"}


class CampaignPublishError(RuntimeError):
    pass


class CampaignPublishConflict(CampaignPublishError):
    pass


def publish_approved_ad_campaigns(campaign_id: str) -> dict[str, Any]:
    cfg = resolve_provider_settings()
    with db_session() as session:
        campaign = session.get(CampaignRow, campaign_id)
        if not campaign:
            raise ValueError("Campaign not found.")
        now = utc_now_dt()
        claim = session.execute(
            update(CampaignRow)
            .where(
                CampaignRow.id == campaign_id,
                or_(
                    CampaignRow.status.in_(
                        {"ready_to_publish", "publish_failed", "partially_published"}
                    ),
                    and_(
                        CampaignRow.status == "publishing",
                        CampaignRow.updated_at < now - timedelta(minutes=5),
                    ),
                ),
            )
            .values(
                status="publishing",
                current_stage="publishing_ad_campaigns",
                updated_at=now,
            )
        )
        if claim.rowcount != 1:
            raise CampaignPublishConflict(
                "The campaign is not ready to publish or another publish attempt is in progress."
            )
        campaign = session.get(CampaignRow, campaign_id)
        if not campaign:
            raise ValueError("Campaign not found.")
        rows = (
            session.query(ChannelExecutionRow)
            .filter(
                ChannelExecutionRow.campaign_id == campaign_id,
                ChannelExecutionRow.channel.in_(AD_CHANNELS),
            )
            .order_by(ChannelExecutionRow.id.asc())
            .all()
        )
        resources_by_row = {
            row.id: json_loads(row.provider_resources_json, {}) for row in rows
        }
        if not rows or any(
            row.status not in {"paused_draft_ready", "publish_failed", "published"}
            or not isinstance(resources_by_row[row.id], dict)
            or resources_by_row[row.id].get("complete") is not True
            for row in rows
        ):
            raise CampaignPublishConflict(
                "Every selected Meta/Google channel must have a complete paused draft before publishing."
            )
        snapshots = [
            {
                "id": row.id,
                "channel": row.channel,
                "mode": row.execution_mode,
                "resources": resources_by_row[row.id],
            }
            for row in rows
        ]
    adapters: dict[str, Any] = {
        "meta_facebook": MetaMarketingAdapter(cfg),
        "meta_instagram": MetaMarketingAdapter(cfg),
        "google_ads": GoogleAdsAdapter(cfg),
    }

    try:
        for item in snapshots:
            if item["mode"] == "live_api":
                continue
            adapters[item["channel"]].enable_ad_children(item["resources"])
    except ProviderDispatchError as exc:
        _record_publish_failure(campaign_id, str(exc))
        raise CampaignPublishError(
            f"Ad groups and ads could not all be enabled. Campaign parents remain paused. {exc}"
        ) from exc

    published_channels: list[str] = []
    failed_channels: list[dict[str, str]] = []
    for item in snapshots:
        if item["mode"] == "live_api":
            published_channels.append(item["channel"])
            continue
        try:
            adapters[item["channel"]].enable_campaign(item["resources"])
        except ProviderDispatchError as exc:
            failed_channels.append({"channel": item["channel"], "error": str(exc)})
            _update_channel_status(
                item["id"],
                execution_mode="paused_draft",
                status="publish_failed",
            )
            continue
        _update_channel_status(
            item["id"],
            execution_mode="live_api",
            status="published",
        )
        published_channels.append(item["channel"])

    partial = bool(failed_channels and published_channels)
    if failed_channels:
        campaign_status = "partially_published" if partial else "publish_failed"
        current_stage = "publishing_ad_campaigns" if partial else "publish_failed"
    else:
        campaign_status = "live"
        current_stage = "campaign_live"
    with db_session() as session:
        campaign = session.get(CampaignRow, campaign_id)
        if not campaign:
            raise ValueError("Campaign not found.")
        campaign.status = campaign_status
        campaign.current_stage = current_stage
        campaign.updated_at = utc_now_dt()
        detail = (
            "Some provider campaigns are live; others failed and remain paused. "
            + " ".join(
                f"{item['channel']}: {item['error']}"
                for item in failed_channels
            )
            if partial
            else (
                "No campaigns were published; all campaign parents remain paused. "
                + " ".join(
                    f"{item['channel']}: {item['error']}"
                    for item in failed_channels
                )
                if failed_channels
                else "All selected ad campaigns were enabled after explicit human confirmation."
            )
        )
        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="execution_agent",
                role="agent",
                content=detail,
                created_at=utc_now_dt(),
            )
        )

    return {
        "published": not failed_channels,
        "partially_published": partial,
        "published_channels": published_channels,
        "failed_channels": failed_channels,
        "message": detail,
    }


def _update_channel_status(
    execution_id: int,
    *,
    execution_mode: str,
    status: str,
) -> None:
    with db_session() as session:
        row = session.get(ChannelExecutionRow, execution_id)
        if not row:
            raise CampaignPublishError(
                "Campaign channel changed during publishing; verify provider state before retrying."
            )
        row.execution_mode = execution_mode
        row.status = status
        row.updated_at = utc_now_dt()


def _record_publish_failure(campaign_id: str, message: str) -> None:
    with db_session() as session:
        campaign = session.get(CampaignRow, campaign_id)
        if not campaign:
            return
        campaign.status = "publish_failed"
        campaign.current_stage = "publish_failed"
        campaign.updated_at = utc_now_dt()
        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="execution_agent",
                role="agent",
                content=f"Ad activation stopped before any campaign parent was enabled: {message}",
                created_at=utc_now_dt(),
            )
        )
