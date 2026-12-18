from __future__ import annotations

from datetime import timedelta
from math import ceil, isfinite
from typing import Any

from app.agent.llm import (
    AIConfigurationError,
    AIExecutionError,
    GEMINI_MODEL,
    generate_json_with_gemini,
)
from app.models import CHANNEL_LABELS, CampaignCreateRequest

CHANNEL_BENCHMARKS: dict[str, dict[str, float]] = {
    "meta_facebook": {
        "budget_weight": 0.28,
        "audience_weight": 0.32,
        "reach_rate": 0.74,
        "freq": 2.4,
        "ctr": 0.022,
        "engagement_multiplier": 1.85,
        "interest_rate_from_click": 0.36,
        "conv_rate_from_interest": 0.14,
    },
    "meta_instagram": {
        "budget_weight": 0.28,
        "audience_weight": 0.30,
        "reach_rate": 0.78,
        "freq": 2.6,
        "ctr": 0.027,
        "engagement_multiplier": 2.35,
        "interest_rate_from_click": 0.39,
        "conv_rate_from_interest": 0.15,
    },
    "google_ads": {
        "budget_weight": 0.26,
        "audience_weight": 0.18,
        "reach_rate": 0.65,
        "freq": 1.6,
        "ctr": 0.048,
        "engagement_multiplier": 1.25,
        "interest_rate_from_click": 0.45,
        "conv_rate_from_interest": 0.21,
    },
    "email": {
        "budget_weight": 0.09,
        "audience_weight": 0.12,
        "reach_rate": 0.86,
        "freq": 1.8,
        "ctr": 0.036,
        "engagement_multiplier": 3.1,
        "interest_rate_from_click": 0.42,
        "conv_rate_from_interest": 0.17,
    },
    "sms": {
        "budget_weight": 0.09,
        "audience_weight": 0.08,
        "reach_rate": 0.94,
        "freq": 1.2,
        "ctr": 0.062,
        "engagement_multiplier": 1.35,
        "interest_rate_from_click": 0.38,
        "conv_rate_from_interest": 0.16,
    },
}


def format_currency(amount: float, currency: str) -> str:
    symbol = "₹" if currency == "INR" else "$"
    if currency == "INR":
        abs_val = abs(round(amount))
        s = str(abs_val)
        if len(s) > 3:
            last3 = s[-3:]
            rest = s[:-3]
            parts = []
            while len(rest) > 2:
                parts.append(rest[-2:])
                rest = rest[:-2]
            if rest:
                parts.append(rest)
            formatted = ",".join(reversed(parts)) + "," + last3
        else:
            formatted = s
        return f"-{symbol}{formatted}" if amount < 0 else f"{symbol}{formatted}"
    return f"-{symbol}{abs(amount):,.0f}" if amount < 0 else f"{symbol}{amount:,.0f}"


def compute_unit_economics(req: CampaignCreateRequest) -> dict[str, Any]:
    gross_margin = req.selling_price - req.unit_cost
    margin_pct = (gross_margin / req.selling_price) * 100 if req.selling_price > 0 else 0.0
    payment_fee_per_unit = req.selling_price * req.payment_processing_fee_percent / 100
    variable_cost_per_unit = (
        req.unit_cost
        + req.shipping_cost_per_unit
        + req.fulfillment_cost_per_unit
        + payment_fee_per_unit
        + req.other_variable_cost_per_unit
    )
    contribution_margin = req.selling_price - variable_cost_per_unit
    profitable_unit = contribution_margin > 0
    fixed_campaign_outlay = req.marketing_budget + req.one_time_campaign_cost
    break_even_units = (
        ceil(fixed_campaign_outlay / contribution_margin) if profitable_unit else None
    )
    if req.goal_type == "revenue":
        target_units = ceil(req.goal_target / req.selling_price)
    else:
        target_units = (
            ceil((fixed_campaign_outlay + req.goal_target) / contribution_margin)
            if profitable_unit
            else None
        )
    break_even_roas = (
        req.selling_price / contribution_margin if profitable_unit else None
    )
    max_profitable_cac = round(contribution_margin, 2) if profitable_unit else 0.0
    target_cac = round(contribution_margin * 0.55, 2) if profitable_unit else 0.0
    sales_target_profit = (
        round(req.sales_target_units * contribution_margin - fixed_campaign_outlay, 2)
        if req.sales_target_units is not None
        else None
    )

    return {
        "currency": req.currency,
        "selling_price": round(req.selling_price, 2),
        "unit_cost": round(req.unit_cost, 2),
        "gross_margin_per_unit": round(gross_margin, 2),
        "gross_margin_pct": round(margin_pct, 1),
        "shipping_cost_per_unit": round(req.shipping_cost_per_unit, 2),
        "fulfillment_cost_per_unit": round(req.fulfillment_cost_per_unit, 2),
        "payment_processing_fee_percent": round(req.payment_processing_fee_percent, 2),
        "payment_processing_fee_per_unit": round(payment_fee_per_unit, 2),
        "other_variable_cost_per_unit": round(req.other_variable_cost_per_unit, 2),
        "variable_cost_per_unit": round(variable_cost_per_unit, 2),
        "contribution_margin_per_unit": round(contribution_margin, 2),
        "contribution_margin_pct": (
            round(contribution_margin / req.selling_price * 100, 1)
            if req.selling_price > 0
            else 0.0
        ),
        "one_time_campaign_cost": round(req.one_time_campaign_cost, 2),
        "marketing_budget": round(req.marketing_budget, 2),
        "goal_type": req.goal_type,
        "goal_target": round(req.goal_target, 2),
        "sales_target_units": req.sales_target_units,
        "sales_target_revenue": (
            round(req.sales_target_units * req.selling_price, 2)
            if req.sales_target_units is not None
            else None
        ),
        "profit_at_sales_target": sales_target_profit,
        "break_even_units": break_even_units,
        "target_units_for_goal": target_units,
        "break_even_roas": round(break_even_roas, 2) if break_even_roas else None,
        "max_profitable_cac": max_profitable_cac,
        "target_cac": target_cac,
        "is_unit_viable": profitable_unit,
    }


def build_campaign_schedule(
    req: CampaignCreateRequest,
    ai_phases: list[Any] | None = None,
) -> dict[str, Any]:
    duration = req.campaign_duration_days
    phase_templates = [
        (
            "Launch & test",
            0.20,
            "Launch approved activity, validate audience response, and establish an early baseline.",
        ),
        (
            "Optimize",
            0.65,
            "Review available results, refine underperforming creative, and adjust channel allocations.",
        ),
        (
            "Scale & close",
            1.0,
            "Scale verified performers carefully, manage frequency, and close out the campaign.",
        ),
    ]
    phase_count = min(len(phase_templates), duration)
    phases: list[dict[str, Any]] = []
    previous_end_day = 0
    remaining_budget = req.marketing_budget
    if not isinstance(ai_phases, list):
        ai_phases = []

    for index, (phase_name, end_fraction, default_focus) in enumerate(
        phase_templates[:phase_count]
    ):
        end_day = min(
            duration,
            max(previous_end_day + 1, ceil(duration * end_fraction)),
        )
        start_day = previous_end_day + 1
        phase_days = end_day - start_day + 1
        if index == phase_count - 1:
            phase_budget = round(remaining_budget, 2)
        else:
            phase_budget = round(req.marketing_budget * phase_days / duration, 2)
            remaining_budget -= phase_budget

        phase_start = req.campaign_start_date + timedelta(days=start_day - 1)
        phase_end = req.campaign_start_date + timedelta(days=end_day - 1)
        ai_focus = (
            ai_phases[index].get("focus")
            if index < len(ai_phases) and isinstance(ai_phases[index], dict)
            else None
        )
        phases.append(
            {
                "phase": f"Phase {index + 1}: {phase_name}",
                "start_day": start_day,
                "end_day": end_day,
                "days": phase_days,
                "window": (
                    f"Days {start_day}-{end_day} "
                    f"({phase_start.isoformat()} to {phase_end.isoformat()})"
                ),
                "budget": phase_budget,
                "focus": str(ai_focus or default_focus),
            }
        )
        previous_end_day = end_day

    campaign_end_date = req.campaign_start_date + timedelta(days=duration - 1)
    return {
        "start_date": req.campaign_start_date.isoformat(),
        "end_date": campaign_end_date.isoformat(),
        "duration_days": duration,
        "timezone": req.campaign_timezone,
        "total_marketing_budget": round(req.marketing_budget, 2),
        "average_daily_budget": round(req.marketing_budget / duration, 2),
        "phases": phases,
    }


def allocate_channels(
    req: CampaignCreateRequest,
    custom_budget_weights: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    channels = list(dict.fromkeys(req.channels)) or ["meta_facebook"]
    weights = {
        c: (
            float(
                custom_budget_weights.get(
                    c, CHANNEL_BENCHMARKS[c]["budget_weight"]
                )
            )
            if custom_budget_weights
            else CHANNEL_BENCHMARKS[c]["budget_weight"]
        )
        for c in channels
    }
    total_bw = sum(max(0.01, w) for w in weights.values())
    total_aw = sum(CHANNEL_BENCHMARKS[c]["audience_weight"] for c in channels)

    allocations: list[dict[str, Any]] = []
    remaining_aud = req.target_audience_size
    remaining_budget = req.marketing_budget

    for idx, ch in enumerate(channels):
        bench = CHANNEL_BENCHMARKS[ch]
        is_last = idx == len(channels) - 1
        if is_last:
            aud_share = remaining_aud
            bud_share = round(remaining_budget, 2)
        else:
            aud_share = int(round(req.target_audience_size * (bench["audience_weight"] / total_aw)))
            bud_share = round(req.marketing_budget * (max(0.01, weights[ch]) / total_bw), 2)
            remaining_aud -= aud_share
            remaining_budget -= bud_share

        reached = int(round(aud_share * bench["reach_rate"]))
        impressions = int(round(reached * bench["freq"]))
        projected_clicks = int(round(impressions * bench["ctr"]))
        projected_engagements = int(round(projected_clicks * bench["engagement_multiplier"]))
        projected_leads = int(round(projected_clicks * bench["interest_rate_from_click"]))
        projected_conversions = int(round(projected_leads * bench["conv_rate_from_interest"]))

        allocations.append(
            {
                "channel": ch,
                "label": CHANNEL_LABELS[ch],
                "budget_pct": round((bud_share / req.marketing_budget) * 100, 1) if req.marketing_budget else 0.0,
                "allocated_budget": bud_share,
                "targeted_audience": max(0, aud_share),
                "projected_reached": max(0, reached),
                "projected_impressions": max(0, impressions),
                "projected_clicks": max(0, projected_clicks),
                "projected_engagements": max(0, projected_engagements),
                "projected_interested": max(0, projected_leads),
                "projected_conversions": max(0, projected_conversions),
            }
        )
    return allocations


def build_campaign_strategy(
    req: CampaignCreateRequest,
    custom_budget_weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    unit_economics = compute_unit_economics(req)
    projection_assumptions = {
        "source": "Built-in channel benchmarks; all projected metrics are estimates, not actual platform results.",
        "audience_allocation": (
            "The requested audience is partitioned across selected channels for planning. "
            "This is not person-level cross-platform deduplication."
        ),
        "channel_rates": {
            channel: {
                "budget_weight": CHANNEL_BENCHMARKS[channel]["budget_weight"],
                "audience_weight": CHANNEL_BENCHMARKS[channel]["audience_weight"],
                "reach_rate": CHANNEL_BENCHMARKS[channel]["reach_rate"],
                "frequency": CHANNEL_BENCHMARKS[channel]["freq"],
                "click_through_rate": CHANNEL_BENCHMARKS[channel]["ctr"],
                "click_to_lead_rate": CHANNEL_BENCHMARKS[channel]["interest_rate_from_click"],
                "lead_to_conversion_rate": CHANNEL_BENCHMARKS[channel]["conv_rate_from_interest"],
            }
            for channel in dict.fromkeys(req.channels)
        },
    }

    goal_label = "Revenue Target" if req.goal_type == "revenue" else "Net Profit Target"
    llm_prompt = f"""
Create a production performance marketing strategy JSON for:
- Product: {req.product_name}
- Description: {req.product_description}
- Target Audience: {req.target_audience_desc} ({req.target_audience_size:,} people)
- Target Location: {req.target_location}
- Selling Price: {format_currency(req.selling_price, req.currency)}
- Unit Cost: {format_currency(req.unit_cost, req.currency)}
- Shipping/unit: {format_currency(req.shipping_cost_per_unit, req.currency)}
- Fulfillment/unit: {format_currency(req.fulfillment_cost_per_unit, req.currency)}
- Payment processing fee: {req.payment_processing_fee_percent}% of selling price
- Other variable cost/unit: {format_currency(req.other_variable_cost_per_unit, req.currency)}
- One-time campaign cost: {format_currency(req.one_time_campaign_cost, req.currency)}
- Contribution Margin/Unit after entered variable costs: {format_currency(unit_economics['contribution_margin_per_unit'], req.currency)}
- Marketing Budget: {format_currency(req.marketing_budget, req.currency)}
- {goal_label}: {format_currency(req.goal_target, req.currency)}
- Explicit sales target: {req.sales_target_units if req.sales_target_units is not None else 'not provided'} units
- Schedule: {req.campaign_duration_days} days starting {req.campaign_start_date.isoformat()} in {req.campaign_timezone}
- Channels: {', '.join(CHANNEL_LABELS[c] for c in req.channels)}
- Notes: {req.marketing_notes or 'Maximize ROAS and keep CAC below gross margin.'}

Return JSON with keys:
- "positioning": string (1-2 sentences)
- "core_offer": string (short compelling launch hook)
- "audience_segments": list of 3 geo-aware segment strings for {req.target_location}
- "launch_phases": list of up to 3 objects containing only "focus"; the application will assign exact date/day windows
- "channel_rationale": object mapping channel keys ({', '.join(req.channels)}) to 1-sentence tactical playbooks
- "recommended_budget_weights": object mapping channel keys ({', '.join(req.channels)}) to positive numeric weights
- "profit_levers": list of 3 concrete optimization levers
"""
    try:
        ai_plan = generate_json_with_gemini(
            llm_prompt,
            "You are a principal growth & performance marketing architect focused on ROAS, CAC, and profitable unit economics.",
            raise_on_error=True,
        )
    except AIConfigurationError:
        ai_plan = None

    default_rationale = {
        "meta_facebook": f"Run conversion-focused feed cards in {req.target_location} targeting problem-aware buyers with clear value proof.",
        "meta_instagram": f"Capture high-engagement discovery in {req.target_location} using bold visual posters and Reels/Stories urgency hooks.",
        "google_ads": f"Capture active high-intent search demand in {req.target_location} with exact/phrase match product keywords.",
        "email": "Nurture opted-in prospects with unit value storytelling, launch pricing, and UTM-tracked one-click CTAs.",
        "sms": "Trigger high-open-rate launch alerts and time-sensitive offer reminders with concise UTM-tracked short links.",
    }

    if ai_plan:
        positioning = str(ai_plan.get("positioning") or "")
        core_offer = str(ai_plan.get("core_offer") or "")
        if not positioning.strip() or not core_offer.strip():
            raise AIExecutionError(
                "AI Planning Agent returned incomplete strategy fields."
            )
        audience_segments = ai_plan.get("audience_segments") or []
        ai_launch_phases = ai_plan.get("launch_phases") or []
        channel_rationale = ai_plan.get("channel_rationale") or {}
        profit_levers = ai_plan.get("profit_levers") or []
        planner_source = GEMINI_MODEL
    else:
        price_str = format_currency(req.selling_price, req.currency)
        positioning = (
            f"Position {req.product_name} as the high-ROI everyday solution for {req.target_audience_desc} "
            f"in {req.target_location}, launched at {price_str}."
        )
        core_offer = f"Launch Exclusive in {req.target_location}: {req.product_name} at {price_str}"
        audience_segments = [
            f"High-intent buyers in {req.target_location} matching: {req.target_audience_desc}",
            "Active search & comparison shoppers looking for better value and quality",
            "Warm social engagers & email/SMS subscribers retargeted for conversion",
        ]
        ai_launch_phases = []
        channel_rationale = {
            ch: default_rationale.get(ch, "Drive targeted conversions via UTM-tracked links.")
            for ch in req.channels
        }
        profit_levers = [
            f"Keep blended CAC below {format_currency(unit_economics['target_cac'], req.currency)} (55% of unit margin) and ROAS above {unit_economics['break_even_roas'] or 1.5}x.",
            "Reallocate 15-25% of budget from any channel below benchmark CTR/ROAS into top-converting channels.",
            "Use UTM-attributed landing pages to separate clickers from high-intent leads and retarget non-converters.",
        ]
        planner_source = "built-in-strategist"

    resolved_weights = custom_budget_weights
    ai_weights = ai_plan.get("recommended_budget_weights") if ai_plan else None
    if not resolved_weights and isinstance(ai_weights, dict):
        suggested_weights: dict[str, float] = {}
        for channel in dict.fromkeys(req.channels):
            weight = ai_weights.get(channel)
            if not isinstance(weight, (int, float)) or isinstance(weight, bool):
                continue
            try:
                parsed_weight = float(weight)
            except OverflowError:
                continue
            if isfinite(parsed_weight) and parsed_weight > 0:
                suggested_weights[channel] = parsed_weight
        if len(suggested_weights) == len(set(req.channels)):
            resolved_weights = suggested_weights

    channel_plan = allocate_channels(req, custom_budget_weights=resolved_weights)
    total_reached = sum(c["projected_reached"] for c in channel_plan)
    total_impressions = sum(c["projected_impressions"] for c in channel_plan)
    total_clicks = sum(c["projected_clicks"] for c in channel_plan)
    total_engagements = sum(c["projected_engagements"] for c in channel_plan)
    total_interested = sum(c["projected_interested"] for c in channel_plan)
    total_conversions = sum(c["projected_conversions"] for c in channel_plan)

    projected_revenue = round(total_conversions * req.selling_price, 2)
    projected_variable_costs = round(
        total_conversions * unit_economics["variable_cost_per_unit"], 2
    )
    projected_total_costs = round(
        projected_variable_costs + req.one_time_campaign_cost + req.marketing_budget,
        2,
    )
    projected_net_profit = round(projected_revenue - projected_total_costs, 2)
    projected_roas = (
        round(projected_revenue / req.marketing_budget, 2)
        if req.marketing_budget > 0
        else 0.0
    )
    projected_cac = (
        round(req.marketing_budget / total_conversions, 2)
        if total_conversions > 0
        else 0.0
    )
    sales_target_attainment_pct = (
        round(total_conversions / req.sales_target_units * 100, 1)
        if req.sales_target_units
        else None
    )
    schedule = build_campaign_schedule(req, ai_launch_phases)
    launch_phases = schedule["phases"]

    return {
        "planner_source": planner_source,
        "target_location": req.target_location,
        "positioning": positioning,
        "core_offer": core_offer,
        "audience_segments": audience_segments,
        "launch_phases": launch_phases,
        "channel_rationale": channel_rationale,
        "profit_levers": profit_levers,
        "schedule": schedule,
        "financial_assumptions": [
            "Zero-valued optional cost inputs are treated as no additional cost entered.",
            "Profit projections include product, entered variable costs, one-time campaign cost, and marketing budget.",
            "Taxes, discounts, returns handling, and provider-specific per-message fees are not estimated unless included in other costs.",
        ],
        "unit_economics": unit_economics,
        "channel_plan": channel_plan,
        "projection_assumptions": projection_assumptions,
        "projections": {
            "targeted_audience": req.target_audience_size,
            "projected_reached": total_reached,
            "projected_impressions": total_impressions,
            "projected_clicks": total_clicks,
            "projected_engagements": total_engagements,
            "projected_interested": total_interested,
            "projected_conversions": total_conversions,
            "projected_revenue": projected_revenue,
            "projected_variable_costs": projected_variable_costs,
            "projected_total_costs": projected_total_costs,
            "projected_net_profit": projected_net_profit,
            "projected_roas": projected_roas,
            "projected_cac": projected_cac,
            "sales_target_units": req.sales_target_units,
            "sales_target_attainment_pct": sales_target_attainment_pct,
            "sales_target_units_shortfall": (
                max(0, req.sales_target_units - total_conversions)
                if req.sales_target_units is not None
                else None
            ),
        },
    }
