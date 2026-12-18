from __future__ import annotations

from typing import Any

from app.agent.llm import generate_json_with_gemini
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
    profitable_unit = gross_margin > 0
    break_even_units = (
        int((req.marketing_budget / gross_margin) + 0.9999) if profitable_unit else None
    )
    if req.goal_type == "revenue":
        target_units = int((req.goal_target / req.selling_price) + 0.9999) if req.selling_price > 0 else None
    else:
        target_units = (
            int(((req.marketing_budget + req.goal_target) / gross_margin) + 0.9999)
            if profitable_unit
            else None
        )
    break_even_roas = (req.selling_price / gross_margin) if profitable_unit else None
    max_profitable_cac = round(gross_margin, 2) if profitable_unit else 0.0
    target_cac = round(gross_margin * 0.55, 2) if profitable_unit else 0.0

    return {
        "currency": req.currency,
        "selling_price": round(req.selling_price, 2),
        "unit_cost": round(req.unit_cost, 2),
        "gross_margin_per_unit": round(gross_margin, 2),
        "gross_margin_pct": round(margin_pct, 1),
        "marketing_budget": round(req.marketing_budget, 2),
        "goal_type": req.goal_type,
        "goal_target": round(req.goal_target, 2),
        "break_even_units": break_even_units,
        "target_units_for_goal": target_units,
        "break_even_roas": round(break_even_roas, 2) if break_even_roas else None,
        "max_profitable_cac": max_profitable_cac,
        "target_cac": target_cac,
        "is_unit_viable": profitable_unit,
    }


def allocate_channels(
    req: CampaignCreateRequest,
    custom_budget_weights: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    channels = list(dict.fromkeys(req.channels)) or ["meta_facebook"]
    weights = {
        c: (custom_budget_weights.get(c, CHANNEL_BENCHMARKS[c]["budget_weight"]) if custom_budget_weights else CHANNEL_BENCHMARKS[c]["budget_weight"])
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
    channel_plan = allocate_channels(req, custom_budget_weights=custom_budget_weights)

    total_reached = sum(c["projected_reached"] for c in channel_plan)
    total_impressions = sum(c["projected_impressions"] for c in channel_plan)
    total_clicks = sum(c["projected_clicks"] for c in channel_plan)
    total_engagements = sum(c["projected_engagements"] for c in channel_plan)
    total_interested = sum(c["projected_interested"] for c in channel_plan)
    total_conversions = sum(c["projected_conversions"] for c in channel_plan)

    projected_revenue = round(total_conversions * req.selling_price, 2)
    projected_cogs = round(total_conversions * req.unit_cost, 2)
    projected_net_profit = round(projected_revenue - projected_cogs - req.marketing_budget, 2)
    projected_roas = round(projected_revenue / req.marketing_budget, 2) if req.marketing_budget > 0 else 0.0
    projected_cac = round(req.marketing_budget / total_conversions, 2) if total_conversions > 0 else 0.0

    goal_label = "Revenue Target" if req.goal_type == "revenue" else "Net Profit Target"
    llm_prompt = f"""
Create a production performance marketing strategy JSON for:
- Product: {req.product_name}
- Description: {req.product_description}
- Target Audience: {req.target_audience_desc} ({req.target_audience_size:,} people)
- Target Location: {req.target_location}
- Selling Price: {format_currency(req.selling_price, req.currency)}
- Unit Cost: {format_currency(req.unit_cost, req.currency)}
- Gross Margin/Unit: {format_currency(unit_economics['gross_margin_per_unit'], req.currency)} ({unit_economics['gross_margin_pct']}%)
- Marketing Budget: {format_currency(req.marketing_budget, req.currency)}
- {goal_label}: {format_currency(req.goal_target, req.currency)}
- Channels: {', '.join(CHANNEL_LABELS[c] for c in req.channels)}
- Notes: {req.marketing_notes or 'Maximize ROAS and keep CAC below gross margin.'}

Return JSON with keys:
- "positioning": string (1-2 sentences)
- "core_offer": string (short compelling launch hook)
- "audience_segments": list of 3 geo-aware segment strings for {req.target_location}
- "launch_phases": list of 3 objects {{ "phase", "window", "focus" }}
- "channel_rationale": object mapping channel keys ({', '.join(req.channels)}) to 1-sentence tactical playbooks
- "profit_levers": list of 3 concrete optimization levers
"""
    ai_plan = generate_json_with_gemini(
        llm_prompt,
        "You are a principal growth & performance marketing architect focused on ROAS, CAC, and profitable unit economics.",
    )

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
        audience_segments = ai_plan.get("audience_segments") or []
        launch_phases = ai_plan.get("launch_phases") or []
        channel_rationale = ai_plan.get("channel_rationale") or {}
        profit_levers = ai_plan.get("profit_levers") or []
        planner_source = "gemini-2.5-flash"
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
        launch_phases = [
            {
                "phase": "Phase 1: Geo-Targeted Launch & Creative Testing",
                "window": "Days 1-4",
                "focus": f"Deploy Meta FB/IG and Google Search ads in {req.target_location} to establish baseline CTR and CPC.",
            },
            {
                "phase": "Phase 2: Lead Capture & Multi-Touch Nurture",
                "window": "Days 5-10",
                "focus": "Trigger Email & SMS follow-ups for link clickers and interested leads while pruning low-CTR variants.",
            },
            {
                "phase": "Phase 3: Feedback Optimization & ROAS Scaling",
                "window": "Days 11-14",
                "focus": "Shift budget from high-CAC channels to top-ROAS winners to hit target profit/revenue.",
            },
        ]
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

    return {
        "planner_source": planner_source,
        "target_location": req.target_location,
        "positioning": positioning,
        "core_offer": core_offer,
        "audience_segments": audience_segments,
        "launch_phases": launch_phases,
        "channel_rationale": channel_rationale,
        "profit_levers": profit_levers,
        "unit_economics": unit_economics,
        "channel_plan": channel_plan,
        "projections": {
            "targeted_audience": req.target_audience_size,
            "projected_reached": total_reached,
            "projected_impressions": total_impressions,
            "projected_clicks": total_clicks,
            "projected_engagements": total_engagements,
            "projected_interested": total_interested,
            "projected_conversions": total_conversions,
            "projected_revenue": projected_revenue,
            "projected_cogs": projected_cogs,
            "projected_net_profit": projected_net_profit,
            "projected_roas": projected_roas,
            "projected_cac": projected_cac,
        },
    }
