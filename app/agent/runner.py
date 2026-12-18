from __future__ import annotations

import json
import random
from typing import Any

from app.agent.analytics import compute_campaign_analytics, run_analytics_feedback_audit
from app.agent.planner import CHANNEL_BENCHMARKS
from app.db import db_session, json_loads
from app.integrations.providers import ProviderDispatchError, dispatch_channel_launch
from app.orm_models import (
    AgentLogRow,
    CampaignRow,
    ChannelExecutionRow,
    CreativeRow,
    utc_now_dt,
)


def launch_approved_channels(
    campaign_id: str,
    *,
    retry_unavailable_only: bool = False,
) -> list[dict[str, Any]]:
    """Prepare drafts/readiness after approval without publishing or sending."""
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")

        exec_rows = (
            session.query(ChannelExecutionRow)
            .filter(ChannelExecutionRow.campaign_id == campaign_id)
            .all()
        )
        creative_rows = (
            session.query(CreativeRow)
            .filter(
                CreativeRow.campaign_id == campaign_id,
                CreativeRow.is_active.is_(True),
            )
            .order_by(CreativeRow.id.asc())
            .all()
        )
        results: list[dict[str, Any]] = []
        now = utc_now_dt()

        for ex in exec_rows:
            if retry_unavailable_only and ex.execution_mode not in ("unavailable", "failed"):
                results.append(
                    {
                        "channel": ex.channel,
                        "provider": ex.channel,
                        "mode": ex.execution_mode,
                        "external_campaign_id": ex.external_campaign_id,
                        "status": ex.status,
                        "message": "Existing provider result was left unchanged.",
                    }
                )
                continue
            try:
                res = dispatch_channel_launch(
                    channel=ex.channel,
                    campaign_name=camp.name,
                    allocated_budget=float(ex.allocated_budget),
                    target_location=camp.target_location,
                    campaign_id=camp.id,
                    target_country_code=camp.target_country_code,
                    target_audience_desc=camp.target_audience_desc,
                    destination_url=(
                        camp.destination.destination_url if camp.destination else ""
                    ),
                    meta_image_url=camp.meta_image_url,
                    campaign_start_date=camp.campaign_start_date,
                    campaign_duration_days=camp.campaign_duration_days,
                    campaign_timezone=camp.campaign_timezone,
                    creatives=[
                        {
                            "id": creative.id,
                            "variant_name": creative.variant_name,
                            "headline": creative.headline,
                            "body_text": creative.body_text,
                            "cta_text": creative.cta_text,
                            "metadata": json_loads(creative.metadata_json, {}),
                            "tracking_code": creative.tracking_code,
                            "utm_params": json_loads(creative.utm_params_json, {}),
                        }
                        for creative in creative_rows
                        if creative.channel == ex.channel
                    ],
                )
                mode = res.mode
                external_campaign_id = res.external_campaign_id
                status = res.status
                message = res.message
                provider = res.provider_name
                ex.provider_resources_json = json.dumps(res.provider_resources)
            except ProviderDispatchError as exc:
                mode = "failed"
                external_campaign_id = ""
                status = "failed"
                message = str(exc)
                provider = ex.channel

            ex.execution_mode = mode
            ex.external_campaign_id = external_campaign_id
            ex.status = status
            ex.updated_at = now
            results.append(
                {
                    "channel": ex.channel,
                    "provider": provider,
                    "mode": mode,
                    "external_campaign_id": external_campaign_id,
                    "status": status,
                    "message": message,
                }
            )

        ad_rows = [
            row
            for row in exec_rows
            if row.channel in {"meta_facebook", "meta_instagram", "google_ads"}
        ]
        ad_drafts_complete = bool(ad_rows) and all(
            row.execution_mode == "paused_draft"
            and row.status == "paused_draft_ready"
            and json_loads(row.provider_resources_json, {}).get("complete") is True
            for row in ad_rows
        )
        if any(result["mode"] == "failed" for result in results):
            camp.status = "execution_failed"
            camp.current_stage = "provider_setup"
        elif ad_drafts_complete:
            camp.status = "ready_to_publish"
            camp.current_stage = "awaiting_publish_confirmation"
        elif ad_rows and any(row.execution_mode == "paused_draft" for row in ad_rows):
            camp.status = "draft_incomplete"
            camp.current_stage = "awaiting_publish"
        elif any(result["mode"] == "provider_ready" for result in results):
            camp.status = "approved_pending_publish"
            camp.current_stage = "awaiting_publish"
        else:
            camp.status = "approved_requires_setup"
            camp.current_stage = "provider_setup"
        camp.updated_at = now

        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="execution_agent",
                role="agent",
                content=(
                    f"Campaign approval recorded. Prepared {sum(1 for r in results if r['mode'] == 'paused_draft')} "
                    f"paused provider draft(s); {sum(1 for r in results if r['mode'] == 'provider_ready')} "
                    "provider(s) are ready but have not sent or published anything. "
                    f"{sum(1 for r in results if r['mode'] in ('unavailable', 'failed'))} channel(s) need setup or repair."
                    + (
                        " Channel details: "
                        + "; ".join(
                            f"{r['channel']}: {r['message']}"
                            for r in results
                            if r["mode"] in ("unavailable", "failed")
                        )
                        if any(r["mode"] in ("unavailable", "failed") for r in results)
                        else ""
                    )
                ),
                created_at=now,
            )
        )
        return results


def run_campaign_simulation(
    campaign_id: str,
    mode: str = "simulate_full",
    reach_ratio: float = 0.72,
    optimization_lift: float = 1.0,
) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")

        if camp.status == "awaiting_approval":
            raise PermissionError("Campaign requires human approval before execution.")

        strategy = json_loads(camp.strategy_json, {})
        channel_plan = strategy.get("channel_plan", [])
        now = utc_now_dt()
        rng = random.Random()

        for item in channel_plan:
            ch = item["channel"]
            bench = CHANNEL_BENCHMARKS.get(ch, CHANNEL_BENCHMARKS["meta_facebook"])
            targeted = int(item.get("targeted_audience", 0))
            allocated_budget = float(item.get("allocated_budget", 0.0))

            existing = (
                session.query(ChannelExecutionRow)
                .filter(
                    ChannelExecutionRow.campaign_id == campaign_id,
                    ChannelExecutionRow.channel == ch,
                )
                .first()
            )
            if existing and existing.execution_mode in ("live_api", "paused_draft"):
                continue
            if not existing:
                existing = ChannelExecutionRow(
                    campaign_id=campaign_id,
                    channel=ch,
                    allocated_budget=allocated_budget,
                    targeted_audience=targeted,
                    execution_mode="sandbox_simulation",
                    status="launched",
                    updated_at=now,
                )
                session.add(existing)
            preserve_provider_state = existing.execution_mode in {
                "unavailable",
                "failed",
                "provider_ready",
            }
            if not preserve_provider_state:
                existing.execution_mode = "sandbox_simulation"
                existing.external_campaign_id = ""
                existing.status = "simulated"

            # Introduce realistic channel performance variance on initial runs so the
            # Analytics Feedback Agent can meaningfully identify winners vs underperformers.
            ch_perf_factor = rng.uniform(0.68, 1.24) * optimization_lift

            if mode == "simulate_pulse" and existing.reached_audience > 0:
                wave_share = rng.uniform(0.14, 0.24)
                add_reached = min(
                    max(0, targeted - existing.reached_audience),
                    max(1, int(targeted * wave_share * bench["reach_rate"])),
                )
                add_impr = int(add_reached * bench["freq"] * rng.uniform(0.92, 1.12))
                add_clicks = int(add_impr * bench["ctr"] * ch_perf_factor)
                add_eng = int(add_clicks * bench["engagement_multiplier"])
                add_leads = int(add_clicks * bench["interest_rate_from_click"] * rng.uniform(0.9, 1.15))
                add_conv = int(add_leads * bench["conv_rate_from_interest"] * ch_perf_factor)
                add_spend = min(
                    max(0.0, allocated_budget - existing.spend),
                    round(allocated_budget * wave_share, 2),
                )

                existing.reached_audience += add_reached
                existing.impressions += add_impr
                existing.simulated_clicks += add_clicks
                existing.simulated_engagements += add_eng
                existing.simulated_leads += add_leads
                existing.simulated_conversions += add_conv
                existing.spend = round(existing.spend + add_spend, 2)
                existing.updated_at = now
            else:
                eff_ratio = min(1.0, max(0.05, reach_ratio * rng.uniform(0.90, 1.06)))
                reached = int(targeted * bench["reach_rate"] * eff_ratio)
                impr = int(reached * bench["freq"] * rng.uniform(0.94, 1.08))
                clicks = int(impr * bench["ctr"] * ch_perf_factor)
                eng = int(clicks * bench["engagement_multiplier"])
                leads = int(clicks * bench["interest_rate_from_click"] * rng.uniform(0.90, 1.15))
                conv = int(leads * bench["conv_rate_from_interest"] * ch_perf_factor)
                spend = round(allocated_budget * min(1.0, eff_ratio / max(reach_ratio, 0.1)), 2)

                existing.allocated_budget = allocated_budget
                existing.targeted_audience = targeted
                existing.reached_audience = reached
                existing.impressions = impr
                existing.simulated_clicks = clicks
                existing.simulated_engagements = eng
                existing.simulated_leads = leads
                existing.simulated_conversions = conv
                existing.spend = spend
                existing.updated_at = now

        if camp.status not in (
            "draft_incomplete",
            "approved_pending_publish",
            "approved_requires_setup",
            "execution_failed",
            "simulation_optimized",
            "ready_to_publish",
            "publish_failed",
            "partially_published",
            "publishing",
            "live",
        ):
            camp.status = "simulation"
        camp.current_stage = "analytics_agent"
        camp.updated_at = now

    run_analytics_feedback_audit(campaign_id)
    return compute_campaign_analytics(campaign_id)


def reset_campaign_metrics(campaign_id: str) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")

        now = utc_now_dt()
        session.query(ChannelExecutionRow).filter(
            ChannelExecutionRow.campaign_id == campaign_id
        ).update(
            {
                "reached_audience": 0,
                "impressions": 0,
                "simulated_clicks": 0,
                "simulated_engagements": 0,
                "simulated_leads": 0,
                "simulated_conversions": 0,
                "spend": 0.0,
                "updated_at": now,
            }
        )
        if camp.status not in {
            "approved_pending_publish",
            "approved_requires_setup",
            "draft_incomplete",
            "execution_failed",
            "ready_to_publish",
            "publish_failed",
            "partially_published",
            "publishing",
            "live",
        }:
            camp.status = "running"
        camp.updated_at = now

    return compute_campaign_analytics(campaign_id)
