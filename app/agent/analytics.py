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

        live_by_channel: dict[str, dict[str, int]] = {}
        for ev in events:
            bucket = live_by_channel.setdefault(
                ev.channel, {"click": 0, "interested": 0, "purchase": 0}
            )
            if ev.event_type in bucket:
                bucket[ev.event_type] += 1

        selling_price = float(camp.selling_price)
        unit_cost = float(camp.unit_cost)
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

        for m in exec_rows:
            ch = m.channel
            live = live_by_channel.get(ch, {"click": 0, "interested": 0, "purchase": 0})
            live_clicks = live["click"]
            live_interested = live["interested"]
            live_purchases = live["purchase"]

            clicks = int(m.simulated_clicks) + live_clicks
            engagements = int(m.simulated_engagements) + live_clicks + live_interested + live_purchases
            leads = int(m.simulated_leads) + live_interested
            conversions = int(m.simulated_conversions) + live_purchases
            reached = int(m.reached_audience)
            impressions = int(m.impressions)
            targeted = int(m.targeted_audience)
            spend = float(m.spend)

            ch_revenue = round(conversions * selling_price, 2)
            ch_cogs = round(conversions * unit_cost, 2)
            ch_profit = round(ch_revenue - ch_cogs - spend, 2)
            ch_roas = round(ch_revenue / spend, 2) if spend > 0 else 0.0
            ch_cac = round(spend / conversions, 2) if conversions > 0 else 0.0

            ctr_pct = round((clicks / impressions) * 100, 2) if impressions > 0 else 0.0
            eng_rate_pct = round((engagements / impressions) * 100, 2) if impressions > 0 else 0.0
            lead_rate_pct = round((leads / reached) * 100, 2) if reached > 0 else 0.0
            conv_rate_pct = round((conversions / clicks) * 100, 2) if clicks > 0 else 0.0

            channels_breakdown.append(
                {
                    "channel": ch,
                    "label": CHANNEL_LABELS.get(ch, ch),
                    "allocated_budget": round(float(m.allocated_budget), 2),
                    "execution_mode": m.execution_mode,
                    "external_campaign_id": m.external_campaign_id,
                    "status": m.status,
                    "targeted_audience": targeted,
                    "reached_audience": reached,
                    "impressions": impressions,
                    "clicks": clicks,
                    "engagements": engagements,
                    "leads_interested": leads,
                    "conversions": conversions,
                    "live_clicks": live_clicks,
                    "live_interested": live_interested,
                    "live_purchases": live_purchases,
                    "spend": round(spend, 2),
                    "revenue": ch_revenue,
                    "profit": ch_profit,
                    "roas": ch_roas,
                    "cac": ch_cac,
                    "ctr_pct": ctr_pct,
                    "engagement_rate_pct": eng_rate_pct,
                    "lead_rate_pct": lead_rate_pct,
                    "conversion_rate_pct": conv_rate_pct,
                }
            )

            tot_targeted += targeted
            tot_reached += reached
            tot_impressions += impressions
            tot_clicks += clicks
            tot_engagements += engagements
            tot_leads += leads
            tot_conversions += conversions
            tot_spend += spend
            tot_live_clicks += live_clicks
            tot_live_interested += live_interested
            tot_live_purchases += live_purchases

        gross_revenue = round(tot_conversions * selling_price, 2)
        total_cogs = round(tot_conversions * unit_cost, 2)
        net_profit = round(gross_revenue - total_cogs - tot_spend, 2)
        roas = round(gross_revenue / tot_spend, 2) if tot_spend > 0 else 0.0
        cac = round(tot_spend / tot_conversions, 2) if tot_conversions > 0 else 0.0
        roi_pct = round((net_profit / tot_spend) * 100, 1) if tot_spend > 0 else 0.0

        targeted_total = tot_targeted or int(camp.target_audience_size)
        reach_pct = round((tot_reached / targeted_total) * 100, 1) if targeted_total > 0 else 0.0
        ctr_total = round((tot_clicks / tot_impressions) * 100, 2) if tot_impressions > 0 else 0.0
        eng_rate_total = (
            round((tot_engagements / tot_impressions) * 100, 2) if tot_impressions > 0 else 0.0
        )
        lead_rate_total = round((tot_leads / tot_reached) * 100, 2) if tot_reached > 0 else 0.0
        conv_rate_total = round((tot_conversions / tot_clicks) * 100, 2) if tot_clicks > 0 else 0.0

        goal_val = float(camp.goal_target)
        actual_goal_metric = gross_revenue if camp.goal_type == "revenue" else net_profit
        goal_attainment_pct = (
            round((actual_goal_metric / goal_val) * 100, 1) if goal_val > 0 else 100.0
        )

        return {
            "totals": {
                "targeted_audience": targeted_total,
                "reached_audience": tot_reached,
                "reach_pct": reach_pct,
                "impressions": tot_impressions,
                "clicks": tot_clicks,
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
                "ad_spend": round(tot_spend, 2),
                "gross_revenue": gross_revenue,
                "total_cogs": total_cogs,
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
            "channels": channels_breakdown,
        }


def run_analytics_feedback_audit(campaign_id: str) -> list[dict[str, Any]]:
    """Analytics Agent feedback loop: diagnose underperformers & emit concrete recommendations."""
    analytics = compute_campaign_analytics(campaign_id)
    channels = analytics["channels"]
    totals = analytics["totals"]

    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")

        if totals["reached_audience"] == 0 and totals["ad_spend"] == 0:
            return []

        cycle_num = int(camp.optimization_cycle) + 1
        cur = camp.currency
        break_even_roas = float(totals.get("break_even_roas") or 1.5)
        target_cac = float(totals.get("target_cac") or 1.0)
        max_cac = float(totals.get("max_profitable_cac") or 1.0)

        sorted_by_roas = sorted(channels, key=lambda c: c["roas"], reverse=True)
        winner = sorted_by_roas[0] if sorted_by_roas else None

        recs: list[dict[str, Any]] = []
        for ch_data in channels:
            ch = ch_data["channel"]
            label = ch_data["label"]
            bench_ctr_pct = CHANNEL_BENCHMARKS.get(ch, {}).get("ctr", 0.025) * 100
            spend = float(ch_data["spend"])

            if spend > 0 and (ch_data["roas"] < max(1.6, break_even_roas) or (max_cac > 0 and ch_data["cac"] > max_cac)):
                shift_amt = round(ch_data["allocated_budget"] * 0.22, 2)
                target_winner = winner["label"] if winner and winner["channel"] != ch else "top-converting channels"
                recs.append(
                    {
                        "channel": ch,
                        "issue_type": "low_roas_high_cac",
                        "severity": "high",
                        "diagnosis": (
                            f"{label} ROAS is {ch_data['roas']}x (break-even {break_even_roas}x) and CAC is "
                            f"{format_currency(ch_data['cac'], cur)} vs target {format_currency(target_cac, cur)}."
                        ),
                        "recommended_action": (
                            f"Shift {format_currency(shift_amt, cur)} (22% budget) from {label} to {target_winner} "
                            f"and tighten audience targeting in {camp.target_location}."
                        ),
                        "budget_delta": -shift_amt,
                        "creative_refresh_hint": f"Tighten value-for-money hook and price anchor for {camp.product_name}",
                    }
                )
            elif ch_data["impressions"] > 0 and ch_data["ctr_pct"] < bench_ctr_pct * 0.92:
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
        if winner and (negative_shifts > 0 or totals["goal_attainment_pct"] < 100.0):
            boost = negative_shifts if negative_shifts > 0 else round(winner["allocated_budget"] * 0.15, 2)
            recs.append(
                {
                    "channel": winner["channel"],
                    "issue_type": "scale_winner",
                    "severity": "info",
                    "diagnosis": (
                        f"{winner['label']} leads performance with {winner['roas']}x ROAS and "
                        f"{format_currency(winner['cac'], cur)} CAC."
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
                        f"All active channels are profitable (blended ROAS {totals['roas']}x, "
                        f"CAC {format_currency(totals['cac'], cur)})."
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
                f"Analytics Agent audit complete: ROAS {totals['roas']}x, CAC {format_currency(totals['cac'], cur)}, "
                f"Net Profit {format_currency(totals['net_profit'], cur)}. Generated {len(saved)} optimization recommendations."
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
            marketing_budget=camp.marketing_budget,
            goal_type=camp.goal_type,
            goal_target=camp.goal_target,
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
        camp.status = "optimized"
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
