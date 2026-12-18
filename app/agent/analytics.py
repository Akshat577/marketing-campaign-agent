from __future__ import annotations

import json
import uuid
from typing import Any

from app.agent.creatives import generate_creatives_for_campaign
from app.agent.llm import generate_json_with_gemini
from app.agent.planner import (
    CHANNEL_BENCHMARKS,
    build_campaign_strategy,
    format_currency,
)
from app.db import db_session, json_loads
from app.models import ALL_CHANNELS, CHANNEL_LABELS, CampaignCreateRequest
from app.orm_models import (
    AgentLogRow,
    CampaignRow,
    ChannelExecutionRow,
    CampaignMessageRow,
    CommerceOrderEventRow,
    CreativeRow,
    OptimizationRecommendationRow,
    TrackingEventRow,
    utc_now_dt,
)


def compute_campaign_analytics(campaign_id: str) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")

        strategy = json_loads(camp.strategy_json, {})
        ue = strategy.get("unit_economics", {})
        exec_rows = (
            session.query(ChannelExecutionRow)
            .filter(ChannelExecutionRow.campaign_id == campaign_id)
            .order_by(ChannelExecutionRow.id.asc())
            .all()
        )
        events = (
            session.query(TrackingEventRow)
            .filter(TrackingEventRow.campaign_id == campaign_id)
            .all()
        )
        commerce_events = (
            session.query(CommerceOrderEventRow)
            .filter(CommerceOrderEventRow.campaign_id == campaign_id)
            .order_by(CommerceOrderEventRow.id.asc())
            .all()
        )
        message_rows = (
            session.query(CampaignMessageRow)
            .filter(CampaignMessageRow.campaign_id == campaign_id)
            .all()
        )

        live_by_channel: dict[str, dict[str, int]] = {}
        for ev in events:
            bucket = live_by_channel.setdefault(
                ev.channel, {"click": 0, "interested": 0}
            )
            if ev.event_type in bucket:
                bucket[ev.event_type] += 1

        commerce_by_channel: dict[str, dict[str, Any]] = {}
        for event in commerce_events:
            bucket = commerce_by_channel.setdefault(
                event.channel,
                {
                    "paid_orders": {},
                    "refunds": 0.0,
                    "event_count": 0,
                },
            )
            bucket["event_count"] += 1
            if event.event_type == "paid":
                bucket["paid_orders"].setdefault(
                    event.order_id,
                    {
                        "amount": float(event.amount),
                        "quantity": int(event.quantity),
                    },
                )
            else:
                bucket["refunds"] += float(event.amount)
        for bucket in commerce_by_channel.values():
            bucket["paid_order_ids"] = set(bucket["paid_orders"])
            bucket["paid_revenue"] = sum(
                order["amount"] for order in bucket["paid_orders"].values()
            )
            bucket["paid_units"] = sum(
                order["quantity"] for order in bucket["paid_orders"].values()
            )

        selling_price = float(camp.selling_price)
        unit_cost = float(camp.unit_cost)
        variable_cost_per_unit = (
            unit_cost
            + float(camp.shipping_cost_per_unit)
            + float(camp.fulfillment_cost_per_unit)
            + selling_price * float(camp.payment_processing_fee_percent) / 100
            + float(camp.other_variable_cost_per_unit)
        )
        one_time_campaign_cost = float(camp.one_time_campaign_cost)
        total_allocated_budget = sum(float(row.allocated_budget) for row in exec_rows)
        channels_breakdown: list[dict[str, Any]] = []

        tot_targeted = 0
        tot_reached = 0
        tot_impressions = 0
        tot_clicks = 0
        tot_engagements = 0
        tot_leads = 0
        tot_conversions = 0
        tot_spend = 0.0
        tot_live_clicks = 0
        tot_live_interested = 0
        tot_live_purchases = 0
        tot_actual_paid_revenue = 0.0
        tot_actual_paid_units = 0
        tot_actual_refunds = 0.0
        has_actual_commerce_events = bool(commerce_events)
        total_actual_orders: set[str] = set()

        for m in exec_rows:
            ch = m.channel
            has_platform_metrics = m.platform_metrics_synced_at is not None
            live = live_by_channel.get(ch, {"click": 0, "interested": 0, "purchase": 0})
            live_clicks = live["click"]
            live_interested = live["interested"]
            commerce = commerce_by_channel.get(
                ch,
                {
                    "paid_order_ids": set(),
                    "paid_revenue": 0.0,
                    "paid_units": 0,
                    "refunds": 0.0,
                    "event_count": 0,
                },
            )
            actual_order_ids = commerce["paid_order_ids"]
            live_purchases = len(actual_order_ids)
            actual_paid_revenue = float(commerce["paid_revenue"])
            actual_paid_units = int(commerce["paid_units"])
            actual_refunds = float(commerce["refunds"])
            total_actual_orders.update(actual_order_ids)
            tot_actual_paid_revenue += actual_paid_revenue
            tot_actual_paid_units += actual_paid_units
            tot_actual_refunds += actual_refunds

            simulated_clicks = int(m.simulated_clicks)
            simulated_engagements = int(m.simulated_engagements)
            simulated_leads = int(m.simulated_leads)
            simulated_conversions = int(m.simulated_conversions)
            has_simulated_metrics = (
                m.execution_mode == "sandbox_simulation"
                or simulated_clicks > 0
                or simulated_engagements > 0
                or simulated_leads > 0
                or simulated_conversions > 0
            )
            has_actual_channel_events = bool(
                live_clicks or live_interested or commerce["event_count"]
            )
            if has_simulated_metrics and (
                has_actual_channel_events or has_platform_metrics
            ):
                metrics_source = "mixed"
            elif has_simulated_metrics:
                metrics_source = "sandbox_simulation"
            elif has_platform_metrics:
                metrics_source = "actual_platform"
            elif m.execution_mode == "live_api" or has_actual_channel_events:
                metrics_source = "actual_events"
            else:
                metrics_source = "not_started"
            clicks = (
                int(m.platform_clicks or 0)
                if has_platform_metrics
                else simulated_clicks + live_clicks
            )
            engagements = simulated_engagements + live_clicks + live_interested + live_purchases
            leads = simulated_leads + live_interested
            conversions = simulated_conversions + live_purchases
            reached = int(m.reached_audience)
            impressions = int(m.impressions)
            targeted = int(m.targeted_audience)
            spend = float(m.spend)
            reported_reach = (
                m.platform_reach
                if has_platform_metrics
                else reached if has_simulated_metrics else None
            )
            reported_impressions = (
                m.platform_impressions
                if has_platform_metrics
                else impressions if has_simulated_metrics else None
            )
            reported_spend = (
                float(m.platform_spend or 0.0)
                if has_platform_metrics
                else spend if has_simulated_metrics else None
            )

            simulated_revenue = round(simulated_conversions * selling_price, 2)
            actual_net_revenue = round(actual_paid_revenue - actual_refunds, 2)
            ch_revenue = (
                round(simulated_revenue + actual_net_revenue, 2)
                if has_simulated_metrics or commerce["event_count"]
                else None
            )
            channel_fixed_cost = (
                one_time_campaign_cost * float(m.allocated_budget) / total_allocated_budget
                if total_allocated_budget > 0
                else 0.0
            )
            simulated_variable_costs = round(
                simulated_conversions * variable_cost_per_unit, 2
            )
            ch_profit = (
                round(
                    simulated_revenue
                    - simulated_variable_costs
                    - channel_fixed_cost
                    - spend,
                    2,
                )
                if has_simulated_metrics
                else None
            )
            ch_roas = (
                round(actual_net_revenue / float(m.platform_spend), 2)
                if (
                    has_platform_metrics
                    and not has_simulated_metrics
                    and commerce["event_count"]
                    and m.platform_spend is not None
                    and float(m.platform_spend) > 0
                )
                else (
                    round(ch_revenue / spend, 2)
                    if has_simulated_metrics and spend > 0
                    else None
                )
            )
            ch_cac = (
                round(float(m.platform_spend) / live_purchases, 2)
                if (
                    has_platform_metrics
                    and not has_simulated_metrics
                    and live_purchases > 0
                    and m.platform_spend is not None
                    and float(m.platform_spend) > 0
                )
                else (
                    round(spend / conversions, 2)
                    if has_simulated_metrics and spend > 0 and conversions > 0
                    else None
                )
            )

            ctr_pct = (
                round((clicks / reported_impressions) * 100, 2)
                if reported_impressions
                else None
            )
            eng_rate_pct = (
                round((engagements / impressions) * 100, 2)
                if has_simulated_metrics and impressions > 0
                else None
            )
            lead_rate_pct = (
                round((leads / reached) * 100, 2)
                if has_simulated_metrics and reached > 0
                else None
            )
            conv_rate_pct = round((conversions / clicks) * 100, 2) if clicks > 0 else None

            channels_breakdown.append(
                {
                    "channel": ch,
                    "label": CHANNEL_LABELS.get(ch, ch),
                    "allocated_budget": round(float(m.allocated_budget), 2),
                    "execution_mode": m.execution_mode,
                    "external_campaign_id": m.external_campaign_id,
                    "status": m.status,
                    "metrics_source": metrics_source,
                    "performance_metrics_available": (
                        has_simulated_metrics or has_platform_metrics
                    ),
                    "sandbox_metrics_available": has_simulated_metrics,
                    "targeted_audience": targeted,
                    "reached_audience": reported_reach,
                    "impressions": reported_impressions,
                    "clicks": clicks,
                    "engagements": engagements,
                    "leads_interested": leads,
                    "conversions": conversions,
                    "live_clicks": live_clicks,
                    "live_interested": live_interested,
                    "live_purchases": live_purchases,
                    "actual_paid_revenue": round(actual_paid_revenue, 2),
                    "actual_refunds": round(actual_refunds, 2),
                    "simulated_revenue": simulated_revenue,
                    "spend": (
                        round(reported_spend, 2)
                        if reported_spend is not None
                        else None
                    ),
                    "platform_metrics_synced": has_platform_metrics,
                    "platform_currency": m.platform_currency or None,
                    "platform_metrics_start_date": (
                        m.platform_metrics_start_date.isoformat()
                        if m.platform_metrics_start_date
                        else None
                    ),
                    "platform_metrics_end_date": (
                        m.platform_metrics_end_date.isoformat()
                        if m.platform_metrics_end_date
                        else None
                    ),
                    "actual_platform_reach": (
                        m.platform_reach if has_platform_metrics else None
                    ),
                    "actual_platform_impressions": (
                        m.platform_impressions if has_platform_metrics else None
                    ),
                    "actual_platform_clicks": (
                        m.platform_clicks if has_platform_metrics else None
                    ),
                    "actual_platform_spend": (
                        round(float(m.platform_spend or 0.0), 2)
                        if has_platform_metrics
                        else None
                    ),
                    "revenue": ch_revenue,
                    "actual_revenue": actual_net_revenue if commerce["event_count"] else None,
                    "profit": ch_profit if has_simulated_metrics and not live_purchases else None,
                    "roas": ch_roas,
                    "cac": ch_cac,
                    "ctr_pct": (
                        round((clicks / reported_impressions) * 100, 2)
                        if has_platform_metrics and reported_impressions
                        else ctr_pct
                    ),
                    "engagement_rate_pct": eng_rate_pct,
                    "lead_rate_pct": lead_rate_pct,
                    "conversion_rate_pct": conv_rate_pct,
                }
            )

            tot_targeted += targeted
            tot_reached += int(reported_reach or 0)
            tot_impressions += int(reported_impressions or 0)
            tot_clicks += clicks
            tot_engagements += engagements
            tot_leads += leads
            tot_conversions += conversions
            tot_spend += float(reported_spend or 0.0)
            tot_live_clicks += live_clicks
            tot_live_interested += live_interested
            tot_live_purchases += live_purchases

        has_simulated_metrics = any(
            channel["sandbox_metrics_available"]
            for channel in channels_breakdown
        )
        platform_rows = [
            row for row in exec_rows if row.platform_metrics_synced_at is not None
        ]
        expected_platform_rows = [
            row for row in exec_rows
            if row.channel in {"meta_facebook", "meta_instagram", "google_ads"}
        ]
        has_platform_metrics = bool(platform_rows)
        platform_sync_complete = len(platform_rows) == len(expected_platform_rows)
        platform_reach_values = [row.platform_reach for row in platform_rows]
        platform_reach = (
            sum(int(value) for value in platform_reach_values if value is not None)
            if platform_reach_values
            and all(value is not None for value in platform_reach_values)
            else None
        )
        platform_impressions = sum(
            int(row.platform_impressions or 0) for row in platform_rows
        )
        platform_clicks = sum(int(row.platform_clicks or 0) for row in platform_rows)
        platform_spend = round(
            sum(float(row.platform_spend or 0.0) for row in platform_rows), 2
        )
        platform_synced_at = max(
            (row.platform_metrics_synced_at for row in platform_rows),
            default=None,
        )
        has_unknown_message_costs = any(
            row.channel in {"email", "sms"}
            and row.status not in {"queued", "skipped"}
            for row in message_rows
        )
        actual_variable_costs = round(
            tot_actual_paid_units
            * (
                unit_cost
                + float(camp.shipping_cost_per_unit)
                + float(camp.fulfillment_cost_per_unit)
                + float(camp.other_variable_cost_per_unit)
            )
            + tot_actual_paid_revenue
            * float(camp.payment_processing_fee_percent)
            / 100,
            2,
        )
        has_live_provider = any(
            channel["execution_mode"] == "live_api" for channel in channels_breakdown
        )
        has_provider_activity = any(
            channel["execution_mode"] in (
                "paused_draft",
                "provider_ready",
                "unavailable",
                "failed",
            )
            for channel in channels_breakdown
        )
        has_live_events = any(
            channel["live_clicks"] or channel["live_interested"] or channel["live_purchases"]
            for channel in channels_breakdown
        )
        if has_simulated_metrics and (
            has_platform_metrics
            or has_live_provider
            or has_live_events
            or has_actual_commerce_events
        ):
            reporting_basis = "mixed"
            reporting_note = (
                "This campaign contains simulated and actual data. Use the per-channel platform metrics "
                "and verified order totals separately; blended values are not actual platform-only results."
            )
        elif has_platform_metrics:
            reporting_basis = (
                "actual_platform_and_commerce"
                if has_actual_commerce_events
                else "actual_platform"
            )
            reach_note = (
                "Reach is unavailable for one or more synced channels."
                if platform_reach is None
                else "Reported reach is summed across channels and is not deduplicated across platforms."
            )
            coverage_note = (
                "All planned ad channels are synced."
                if platform_sync_complete
                else f"Partial sync: {len(platform_rows)} of {len(expected_platform_rows)} planned ad channels have provider metrics."
            )
            reporting_note = (
                f"Ad metrics are actual provider data for {platform_rows[0].platform_metrics_start_date} "
                f"through {platform_rows[0].platform_metrics_end_date}. {coverage_note} {reach_note}"
            )
        elif has_simulated_metrics:
            reporting_basis = "simulation"
            reporting_note = (
                "Performance figures are sandbox-generated estimates, not actual platform results. "
                "Simulated profit includes entered variable costs, one-time campaign cost, and simulated spend."
            )
        elif has_actual_commerce_events:
            reporting_basis = "commerce_events"
            reporting_note = (
                "Paid orders and refunds are verified from the signed commerce webhook. Platform reach, "
                "impressions, and spend remain unavailable until ad-platform analytics are synced."
            )
        elif has_live_provider or has_live_events:
            reporting_basis = "utm_tracking_only"
            reporting_note = (
                "Only UTM-tracked clicks, leads, and purchases are available. Platform reach, impressions, "
                "spend, ROAS, CAC, and profit are unavailable because provider analytics are not synced."
            )
        elif has_provider_activity:
            reporting_basis = "provider_setup"
            reporting_note = (
                "Approval is recorded, but no campaign is live and no message was sent. Provider setup, "
                "paused drafts, and actual publishing must be completed separately."
            )
        else:
            reporting_basis = "not_started"
            reporting_note = "No post-launch performance data is available yet."

        simulated_conversions_total = sum(
            int(row.simulated_conversions) for row in exec_rows
        )
        simulated_revenue_total = round(simulated_conversions_total * selling_price, 2)
        actual_net_revenue = round(tot_actual_paid_revenue - tot_actual_refunds, 2)
        gross_revenue = (
            round(simulated_revenue_total + tot_actual_paid_revenue, 2)
            if has_simulated_metrics or has_actual_commerce_events
            else None
        )
        total_cogs = (
            round(simulated_conversions_total * unit_cost, 2)
            if (
                has_simulated_metrics
                and not has_actual_commerce_events
                and not has_platform_metrics
            )
            else None
        )
        total_variable_costs = (
            round(simulated_conversions_total * variable_cost_per_unit, 2)
            if (
                has_simulated_metrics
                and not has_actual_commerce_events
                and not has_platform_metrics
            )
            else None
        )
        modeled_one_time_cost = (
            round(one_time_campaign_cost, 2)
            if (
                has_simulated_metrics
                and not has_actual_commerce_events
                and not has_platform_metrics
            )
            else None
        )
        total_campaign_costs = (
            round(total_variable_costs + modeled_one_time_cost + tot_spend, 2)
            if (
                total_variable_costs is not None
                and modeled_one_time_cost is not None
                and not has_platform_metrics
            )
            else None
        )
        net_profit = (
            round(gross_revenue - total_variable_costs - modeled_one_time_cost - tot_spend, 2)
            if (
                has_simulated_metrics
                and not has_actual_commerce_events
                and not has_platform_metrics
                and total_variable_costs is not None
                and modeled_one_time_cost is not None
            )
            else None
        )
        actual_campaign_costs = (
            round(actual_variable_costs + one_time_campaign_cost + platform_spend, 2)
            if (
                has_actual_commerce_events
                and platform_sync_complete
                and not has_unknown_message_costs
            )
            else None
        )
        actual_net_profit = (
            round(actual_net_revenue - actual_campaign_costs, 2)
            if (
                has_actual_commerce_events
                and actual_campaign_costs is not None
                and tot_actual_refunds == 0
            )
            else None
        )
        if actual_net_profit is not None:
            net_profit = actual_net_profit
        actual_roas = (
            round(actual_net_revenue / platform_spend, 2)
            if has_actual_commerce_events and platform_sync_complete and platform_spend > 0
            else None
        )
        actual_cac = (
            round(platform_spend / len(total_actual_orders), 2)
            if has_actual_commerce_events
            and platform_sync_complete
            and platform_spend > 0
            and total_actual_orders
            else None
        )
        roas = (
            actual_roas
            if has_actual_commerce_events and not has_simulated_metrics
            else (
            round(gross_revenue / tot_spend, 2)
            if (
                has_simulated_metrics
                and not has_actual_commerce_events
                and not has_platform_metrics
                and tot_spend > 0
            )
            else None
            )
        )
        cac = (
            actual_cac
            if has_actual_commerce_events and not has_simulated_metrics
            else (
            round(tot_spend / tot_conversions, 2)
            if (
                has_simulated_metrics
                and not has_actual_commerce_events
                and not has_platform_metrics
                and tot_spend > 0
                and tot_conversions > 0
            )
            else None
            )
        )
        roi_pct = (
            round((net_profit / tot_spend) * 100, 1)
            if (
                has_simulated_metrics
                and not has_actual_commerce_events
                and not has_platform_metrics
                and tot_spend > 0
            )
            else None
        )

        targeted_total = tot_targeted or int(camp.target_audience_size)
        reported_reach_total = (
            platform_reach
            if has_platform_metrics and not has_simulated_metrics
            else tot_reached if has_simulated_metrics else None
        )
        reported_impressions_total = (
            platform_impressions
            if has_platform_metrics and not has_simulated_metrics
            else tot_impressions if has_simulated_metrics else None
        )
        reported_clicks_total = (
            platform_clicks
            if has_platform_metrics and not has_simulated_metrics
            else tot_clicks
        )
        reported_spend_total = (
            platform_spend
            if has_platform_metrics and not has_simulated_metrics
            else tot_spend if has_simulated_metrics else None
        )
        reach_pct = (
            round((reported_reach_total / targeted_total) * 100, 1)
            if reported_reach_total is not None and targeted_total > 0
            else None
        )
        ctr_total = (
            round((reported_clicks_total / reported_impressions_total) * 100, 2)
            if reported_impressions_total and reported_clicks_total is not None
            else None
        )
        eng_rate_total = (
            round((tot_engagements / tot_impressions) * 100, 2)
            if has_simulated_metrics and tot_impressions > 0
            else None
        )
        lead_rate_total = (
            round((tot_leads / tot_reached) * 100, 2)
            if has_simulated_metrics and tot_reached > 0
            else None
        )
        conv_rate_total = (
            round((tot_conversions / tot_clicks) * 100, 2)
            if tot_clicks > 0
            else None
        )

        goal_val = float(camp.goal_target)
        if has_simulated_metrics and has_actual_commerce_events:
            actual_goal_metric = None
        elif camp.goal_type == "revenue":
            actual_goal_metric = (
                actual_net_revenue if has_actual_commerce_events else gross_revenue
            )
        else:
            actual_goal_metric = net_profit
        if actual_goal_metric is None:
            goal_attainment_pct = None
        elif goal_val > 0:
            goal_attainment_pct = round((actual_goal_metric / goal_val) * 100, 1)
        else:
            goal_attainment_pct = 100.0

        return {
            "totals": {
                "targeted_audience": targeted_total,
                "reached_audience": reported_reach_total,
                "reach_pct": reach_pct,
                "impressions": reported_impressions_total,
                "clicks": reported_clicks_total,
                "ctr_pct": ctr_total,
                "engagements": tot_engagements,
                "engagement_rate_pct": eng_rate_total,
                "leads_interested": tot_leads,
                "lead_rate_pct": lead_rate_total,
                "conversions": tot_conversions,
                "conversion_rate_pct": conv_rate_total,
                "live_clicks": tot_live_clicks,
                "live_interested": tot_live_interested,
                "live_purchases": tot_live_purchases,
                "ad_spend": (
                    round(reported_spend_total, 2)
                    if reported_spend_total is not None
                    else None
                ),
                "platform_metrics_synced": has_platform_metrics,
                "platform_sync_complete": platform_sync_complete,
                "platform_synced_channels": len(platform_rows),
                "platform_expected_channels": len(expected_platform_rows),
                "platform_metrics_synced_at": (
                    platform_synced_at.isoformat() if platform_synced_at else None
                ),
                "platform_reach": platform_reach,
                "platform_impressions": platform_impressions if has_platform_metrics else None,
                "platform_clicks": platform_clicks if has_platform_metrics else None,
                "platform_spend": platform_spend if has_platform_metrics else None,
                "platform_currency": (
                    platform_rows[0].platform_currency if platform_rows else None
                ),
                "gross_revenue": gross_revenue,
                "total_cogs": total_cogs,
                "total_variable_costs": total_variable_costs,
                "one_time_campaign_cost": modeled_one_time_cost,
                "total_campaign_costs": total_campaign_costs,
                "actual_paid_orders": len(total_actual_orders) if has_actual_commerce_events else None,
                "actual_paid_revenue": round(tot_actual_paid_revenue, 2) if has_actual_commerce_events else None,
                "actual_refunds": round(tot_actual_refunds, 2) if has_actual_commerce_events else None,
                "actual_net_revenue": actual_net_revenue if has_actual_commerce_events else None,
                "actual_paid_units": tot_actual_paid_units if has_actual_commerce_events else None,
                "actual_variable_costs": (
                    actual_variable_costs if has_actual_commerce_events else None
                ),
                "actual_campaign_costs": actual_campaign_costs,
                "actual_net_profit": actual_net_profit,
                "actual_roas": actual_roas,
                "actual_cac": actual_cac,
                "simulated_conversions": simulated_conversions_total,
                "simulated_revenue": simulated_revenue_total,
                "net_profit": net_profit,
                "roas": roas,
                "cac": cac,
                "roi_pct": roi_pct,
                "goal_type": camp.goal_type,
                "goal_target": goal_val,
                "goal_attainment_pct": goal_attainment_pct,
                "break_even_roas": ue.get("break_even_roas"),
                "max_profitable_cac": ue.get("max_profitable_cac", 0.0),
                "target_cac": ue.get("target_cac", 0.0),
            },
            "reporting": {
                "basis": reporting_basis,
                "note": reporting_note,
                "platform_analytics_synced": has_platform_metrics,
                "platform_sync_complete": platform_sync_complete,
            },
            "channels": channels_breakdown,
        }


def run_analytics_feedback_audit(campaign_id: str) -> list[dict[str, Any]]:
    """Analytics Agent feedback loop: diagnose underperformers & emit concrete recommendations."""
    analytics = compute_campaign_analytics(campaign_id)
    channels = analytics["channels"]
    totals = analytics["totals"]
    measurable_channels = [
        channel
        for channel in channels
        if channel["performance_metrics_available"] and channel["spend"] is not None
    ]
    if not measurable_channels:
        return []

    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")

        cycle_num = int(camp.optimization_cycle) + 1
        cur = camp.currency
        break_even_roas = float(totals.get("break_even_roas") or 1.5)
        target_cac = float(totals.get("target_cac") or 1.0)
        max_cac = float(totals.get("max_profitable_cac") or 1.0)

        channels_with_roas = [channel for channel in measurable_channels if channel["roas"] is not None]
        sorted_by_roas = sorted(channels_with_roas, key=lambda c: c["roas"], reverse=True)
        winner = sorted_by_roas[0] if sorted_by_roas else None

        recs: list[dict[str, Any]] = []
        for ch_data in measurable_channels:
            ch = ch_data["channel"]
            label = ch_data["label"]
            bench_ctr_pct = CHANNEL_BENCHMARKS.get(ch, {}).get("ctr", 0.025) * 100
            spend = float(ch_data["spend"])
            cac = ch_data["cac"]
            roas = ch_data["roas"]

            if spend > 0 and (
                (roas is not None and roas < max(1.6, break_even_roas))
                or (max_cac > 0 and cac is not None and cac > max_cac)
            ):
                shift_amt = round(ch_data["allocated_budget"] * 0.22, 2)
                target_winner = winner["label"] if winner and winner["channel"] != ch else "top-converting channels"
                recs.append(
                    {
                        "channel": ch,
                        "issue_type": "low_roas_high_cac",
                        "severity": "high",
                        "diagnosis": (
                            f"{label} ROAS is {roas if roas is not None else 'N/A'}x "
                            f"(break-even {break_even_roas}x) and CAC is "
                            f"{format_currency(cac, cur) if cac is not None else 'N/A'} "
                            f"vs target {format_currency(target_cac, cur)}."
                        ),
                        "recommended_action": (
                            f"Shift {format_currency(shift_amt, cur)} (22% budget) from {label} to {target_winner} "
                            f"and tighten audience targeting in {camp.target_location}."
                        ),
                        "budget_delta": -shift_amt,
                        "creative_refresh_hint": f"Tighten value-for-money hook and price anchor for {camp.product_name}",
                    }
                )
            elif (
                ch_data["impressions"] is not None
                and ch_data["impressions"] > 0
                and ch_data["ctr_pct"] is not None
                and ch_data["ctr_pct"] < bench_ctr_pct * 0.92
            ):
                recs.append(
                    {
                        "channel": ch,
                        "issue_type": "low_ctr",
                        "severity": "medium",
                        "diagnosis": (
                            f"{label} CTR is {ch_data['ctr_pct']}% (below {bench_ctr_pct:.2f}% benchmark), "
                            "indicating weak creative hook or ad fatigue."
                        ),
                        "recommended_action": (
                            f"Refresh {label} creative headlines and primary hook with sharper urgency and clearer launch offer."
                        ),
                        "budget_delta": 0.0,
                        "creative_refresh_hint": (
                            f"Rewrite {label} copy with stronger outcome-first headline & urgency offer for {camp.target_location}"
                        ),
                    }
                )

        # Always check if a winning channel can be scaled when under goal or shifting budget
        negative_shifts = sum(abs(r["budget_delta"]) for r in recs if r["budget_delta"] < 0)
        goal_attainment = totals["goal_attainment_pct"]
        if winner and (
            negative_shifts > 0
            or (goal_attainment is not None and goal_attainment < 100.0)
        ):
            boost = negative_shifts if negative_shifts > 0 else round(winner["allocated_budget"] * 0.15, 2)
            recs.append(
                {
                    "channel": winner["channel"],
                    "issue_type": "scale_winner",
                    "severity": "info",
                    "diagnosis": (
                        f"{winner['label']} leads performance with {winner['roas']}x ROAS and "
                        f"{format_currency(winner['cac'], cur) if winner['cac'] is not None else 'N/A'} CAC."
                    ),
                    "recommended_action": (
                        f"Reallocate +{format_currency(boost, cur)} into {winner['label']} to accelerate "
                        f"{camp.goal_type} target ({totals['goal_attainment_pct']}% achieved)."
                    ),
                    "budget_delta": round(boost, 2),
                    "creative_refresh_hint": "",
                }
            )

        # Fallback audit entry if everything already beats benchmarks
        if not recs and winner:
            recs.append(
                {
                    "channel": winner["channel"],
                    "issue_type": "healthy_optimization",
                    "severity": "info",
                    "diagnosis": (
                        f"All active channels are profitable (blended ROAS "
                        f"{totals['roas'] if totals['roas'] is not None else 'N/A'}x, "
                        f"CAC {format_currency(totals['cac'], cur) if totals['cac'] is not None else 'N/A'})."
                    ),
                    "recommended_action": (
                        f"Test fresh creative angle on {winner['label']} while scaling budget by 10%."
                    ),
                    "budget_delta": round(winner["allocated_budget"] * 0.1, 2),
                    "creative_refresh_hint": f"Add fresh social proof variant for {winner['label']}",
                }
            )

        # Optionally enrich diagnosis via Gemini if available
        ai_summary = generate_json_with_gemini(
            f"Given campaign metrics ROAS={totals['roas']}x, CAC={totals['cac']}, Net Profit={totals['net_profit']}, Goal Attainment={totals['goal_attainment_pct']}%, write a 1-sentence executive audit summary in JSON {{\"summary\": \"...\"}}.",
            "You are a performance marketing analytics agent.",
        )

        # Clear older pending recs before inserting fresh audit
        session.query(OptimizationRecommendationRow).filter(
            OptimizationRecommendationRow.campaign_id == campaign_id,
            OptimizationRecommendationRow.status == "pending",
        ).update({"status": "superseded"})

        now = utc_now_dt()
        saved: list[dict[str, Any]] = []
        for r in recs:
            row = OptimizationRecommendationRow(
                campaign_id=campaign_id,
                cycle_number=cycle_num,
                channel=r["channel"],
                issue_type=r["issue_type"],
                severity=r["severity"],
                diagnosis=r["diagnosis"],
                recommended_action=r["recommended_action"],
                budget_delta=r["budget_delta"],
                creative_refresh_hint=r["creative_refresh_hint"],
                status="pending",
                created_at=now,
            )
            session.add(row)
            session.flush()
            saved.append(
                {
                    "id": row.id,
                    "cycle_number": row.cycle_number,
                    "channel": row.channel,
                    "channel_label": CHANNEL_LABELS.get(row.channel, row.channel),
                    "issue_type": row.issue_type,
                    "severity": row.severity,
                    "diagnosis": row.diagnosis,
                    "recommended_action": row.recommended_action,
                    "budget_delta": row.budget_delta,
                    "creative_refresh_hint": row.creative_refresh_hint,
                    "status": row.status,
                }
            )

        audit_msg = (
            str(ai_summary.get("summary"))
            if ai_summary and ai_summary.get("summary")
            else (
                f"Analytics Agent audit complete: ROAS "
                f"{totals['roas'] if totals['roas'] is not None else 'N/A'}x, CAC "
                f"{format_currency(totals['cac'], cur) if totals['cac'] is not None else 'N/A'}, "
                f"Net Profit "
                f"{format_currency(totals['net_profit'], cur) if totals['net_profit'] is not None else 'N/A'}. "
                f"Generated {len(saved)} optimization recommendations."
            )
        )
        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="analytics_agent",
                role="agent",
                content=audit_msg,
                created_at=now,
            )
        )
        return saved


def apply_optimization_recommendations(campaign_id: str) -> dict[str, Any]:
    """Apply pending feedback-loop budget & creative recommendations and update campaign plan."""
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")

        pending = (
            session.query(OptimizationRecommendationRow)
            .filter(
                OptimizationRecommendationRow.campaign_id == campaign_id,
                OptimizationRecommendationRow.status == "pending",
            )
            .all()
        )
        if not pending:
            raise ValueError("No pending recommendations to apply. Run an Analytics Audit first.")

        exec_rows = (
            session.query(ChannelExecutionRow)
            .filter(ChannelExecutionRow.campaign_id == campaign_id)
            .all()
        )
        if not exec_rows or any(
            row.execution_mode in {"live_api", "paused_draft"}
            or (
                row.execution_mode != "sandbox_simulation"
                and row.reached_audience <= 0
                and row.impressions <= 0
                and row.simulated_clicks <= 0
            )
            for row in exec_rows
        ):
            raise ValueError(
                "Budget and creative recommendations can only be applied to an explicitly simulated campaign."
            )
        budget_by_ch = {e.channel: float(e.allocated_budget) for e in exec_rows}
        refresh_hints: dict[str, str] = {}

        for rec in pending:
            if rec.budget_delta != 0 and rec.channel in budget_by_ch:
                budget_by_ch[rec.channel] = max(
                    500.0, budget_by_ch[rec.channel] + float(rec.budget_delta)
                )
            if rec.creative_refresh_hint:
                refresh_hints[rec.channel] = rec.creative_refresh_hint
            rec.status = "applied"

        total_b = sum(budget_by_ch.values()) or 1.0
        weights = {ch: val / total_b for ch, val in budget_by_ch.items()}

        channels_list = json_loads(camp.channels_json, list(ALL_CHANNELS))
        req_model = CampaignCreateRequest(
            name=camp.name,
            product_name=camp.product_name,
            product_description=camp.product_description,
            target_audience_desc=camp.target_audience_desc,
            target_location=camp.target_location,
            target_audience_size=camp.target_audience_size,
            currency=camp.currency,
            selling_price=camp.selling_price,
            unit_cost=camp.unit_cost,
            shipping_cost_per_unit=camp.shipping_cost_per_unit,
            fulfillment_cost_per_unit=camp.fulfillment_cost_per_unit,
            payment_processing_fee_percent=camp.payment_processing_fee_percent,
            other_variable_cost_per_unit=camp.other_variable_cost_per_unit,
            one_time_campaign_cost=camp.one_time_campaign_cost,
            marketing_budget=camp.marketing_budget,
            goal_type=camp.goal_type,
            goal_target=camp.goal_target,
            sales_target_units=camp.sales_target_units,
            campaign_duration_days=camp.campaign_duration_days,
            campaign_start_date=camp.campaign_start_date,
            campaign_timezone=camp.campaign_timezone,
            marketing_notes=camp.marketing_notes,
            channels=channels_list,
        )

        new_strategy = build_campaign_strategy(req_model, custom_budget_weights=weights)
        plan_by_ch = {p["channel"]: p for p in new_strategy["channel_plan"]}
        for ex in exec_rows:
            if ex.channel in plan_by_ch:
                ex.allocated_budget = float(plan_by_ch[ex.channel]["allocated_budget"])
                ex.targeted_audience = int(plan_by_ch[ex.channel]["targeted_audience"])
                ex.updated_at = utc_now_dt()

        if refresh_hints:
            refreshed = generate_creatives_for_campaign(
                req_model, new_strategy, optimization_hints=refresh_hints
            )
            now = utc_now_dt()
            for item in refreshed:
                if item["channel"] not in refresh_hints:
                    continue
                session.query(CreativeRow).filter(
                    CreativeRow.campaign_id == campaign_id,
                    CreativeRow.channel == item["channel"],
                ).update({"is_active": False})
                session.add(
                    CreativeRow(
                        id=f"cr_{uuid.uuid4().hex[:10]}",
                        campaign_id=campaign_id,
                        channel=item["channel"],
                        variant_name=item["variant_name"],
                        creative_brief_json=json.dumps(item.get("creative_brief") or {}),
                        headline=item["headline"],
                        body_text=item["body_text"],
                        cta_text=item["cta_text"],
                        metadata_json=json.dumps(item.get("metadata") or {}),
                        svg_markup=item.get("svg_markup") or "",
                        tracking_code=item["tracking_code"],
                        utm_params_json=json.dumps(item.get("utm_params") or {}),
                        is_active=True,
                        created_at=now,
                    )
                )

        camp.strategy_json = json.dumps(new_strategy)
        camp.optimization_cycle = int(camp.optimization_cycle) + 1
        camp.status = "simulation_optimized"
        camp.updated_at = utc_now_dt()

        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="optimization_feedback_loop",
                role="agent",
                content=(
                    f"Applied optimization cycle #{camp.optimization_cycle}: rebalanced channel budgets "
                    f"and refreshed creatives for {', '.join(refresh_hints.keys()) or 'winning scale'}."
                ),
                created_at=utc_now_dt(),
            )
        )

    return compute_campaign_analytics(campaign_id)
