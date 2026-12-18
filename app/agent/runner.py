from __future__ import annotations

import random
from typing import Any

from app.agent.analytics import compute_campaign_analytics, run_analytics_feedback_audit
from app.agent.planner import CHANNEL_BENCHMARKS
from app.db import db_session, json_loads
from app.integrations.providers import dispatch_channel_launch
from app.orm_models import AgentLogRow, CampaignRow, ChannelExecutionRow, utc_now_dt


def launch_approved_channels(campaign_id: str) -> list[dict[str, Any]]:
    """Invoke Execution Agent adapters for every channel after human approval."""
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")

        exec_rows = (
            session.query(ChannelExecutionRow)
            .filter(ChannelExecutionRow.campaign_id == campaign_id)
            .all()
        )
        results: list[dict[str, Any]] = []
        now = utc_now_dt()

        for ex in exec_rows:
            res = dispatch_channel_launch(
                channel=ex.channel,
                campaign_name=camp.name,
                allocated_budget=float(ex.allocated_budget),
                target_location=camp.target_location,
            )
            ex.execution_mode = res.mode
            ex.external_campaign_id = res.external_campaign_id
            ex.status = res.status
            ex.updated_at = now
            results.append(
                {
                    "channel": ex.channel,
                    "provider": res.provider_name,
                    "mode": res.mode,
                    "external_campaign_id": res.external_campaign_id,
                    "message": res.message,
                }
            )

        camp.status = "running"
        camp.current_stage = "analytics_agent"
        camp.updated_at = now

        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="execution_agent",
                role="agent",
                content=(
                    f"Campaign approved and launched across {len(results)} channels "
                    f"({sum(1 for r in results if r['mode'] == 'live_api')} live API, "
                    f"{sum(1 for r in results if r['mode'] == 'sandbox_simulation')} sandbox simulation)."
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
                existing.status = "launched"
                existing.updated_at = now

        if camp.status not in ("optimized",):
            camp.status = "running"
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
        camp.status = "running"
        camp.updated_at = now

    return compute_campaign_analytics(campaign_id)
