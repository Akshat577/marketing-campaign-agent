from __future__ import annotations

import json
import uuid
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.agent.analytics import compute_campaign_analytics, run_analytics_feedback_audit
from app.agent.creatives import generate_creatives_for_campaign
from app.agent.planner import build_campaign_strategy, format_currency
from app.agent.runner import launch_approved_channels
from app.db import db_session, json_loads
from app.graph.state import CampaignGraphState
from app.models import ALL_CHANNELS, CampaignCreateRequest
from app.orm_models import (
    AgentLogRow,
    CampaignRow,
    CampaignDestinationRow,
    ChannelExecutionRow,
    CreativeRow,
    utc_now_dt,
)

_CHECKPOINTER = MemorySaver()


def _planning_agent_node(state: CampaignGraphState) -> CampaignGraphState:
    campaign_id = state["campaign_id"]
    req = CampaignCreateRequest(**state["request_payload"])
    strategy = build_campaign_strategy(req)
    now = utc_now_dt()

    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if camp:
            camp.strategy_json = json.dumps(strategy)
            camp.target_country_code = req.target_country_code
            camp.meta_image_url = req.meta_image_url or ""
            camp.current_stage = "creative_agent"
            camp.updated_at = now
        else:
            camp = CampaignRow(
                id=campaign_id,
                name=req.name,
                product_name=req.product_name,
                product_description=req.product_description,
                target_audience_desc=req.target_audience_desc,
                target_location=req.target_location,
                target_country_code=req.target_country_code,
                meta_image_url=req.meta_image_url or "",
                target_audience_size=req.target_audience_size,
                currency=req.currency,
                selling_price=req.selling_price,
                unit_cost=req.unit_cost,
                shipping_cost_per_unit=req.shipping_cost_per_unit,
                fulfillment_cost_per_unit=req.fulfillment_cost_per_unit,
                payment_processing_fee_percent=req.payment_processing_fee_percent,
                other_variable_cost_per_unit=req.other_variable_cost_per_unit,
                one_time_campaign_cost=req.one_time_campaign_cost,
                marketing_budget=req.marketing_budget,
                goal_type=req.goal_type,
                goal_target=req.goal_target,
                sales_target_units=req.sales_target_units,
                campaign_duration_days=req.campaign_duration_days,
                campaign_start_date=req.campaign_start_date,
                campaign_timezone=req.campaign_timezone,
                marketing_notes=req.marketing_notes,
                channels_json=json.dumps(req.channels),
                strategy_json=json.dumps(strategy),
                status="planning",
                current_stage="creative_agent",
                langgraph_thread_id=campaign_id,
                optimization_cycle=0,
                created_at=now,
                updated_at=now,
            )
            session.add(camp)
            session.flush()

        if req.destination_url:
            if camp.destination:
                camp.destination.destination_url = req.destination_url
            else:
                camp.destination = CampaignDestinationRow(
                    destination_url=req.destination_url,
                )
        elif camp.destination:
            camp.destination = None

        for item in strategy.get("channel_plan", []):
            ex = (
                session.query(ChannelExecutionRow)
                .filter(
                    ChannelExecutionRow.campaign_id == campaign_id,
                    ChannelExecutionRow.channel == item["channel"],
                )
                .first()
            )
            if ex:
                ex.allocated_budget = float(item["allocated_budget"])
                ex.targeted_audience = int(item["targeted_audience"])
                ex.updated_at = now
            else:
                session.add(
                    ChannelExecutionRow(
                        campaign_id=campaign_id,
                        channel=item["channel"],
                        allocated_budget=float(item["allocated_budget"]),
                        targeted_audience=int(item["targeted_audience"]),
                        execution_mode="pending",
                        status="pending_approval",
                        updated_at=now,
                    )
                )

        ue = strategy["unit_economics"]
        proj = strategy["projections"]
        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="planning_agent",
                role="agent",
                content=(
                    f"[Planning Agent] Computed unit margin {format_currency(ue['gross_margin_per_unit'], req.currency)} "
                    f"({ue['gross_margin_pct']}%), break-even {ue['break_even_units']} units (ROAS {ue['break_even_roas']}x). "
                    f"Planned {req.campaign_duration_days} days from {req.campaign_start_date.isoformat()} "
                    f"({req.campaign_timezone}) with a sales target of {req.sales_target_units or 'not specified'} units. "
                    f"Allocated {format_currency(req.marketing_budget, req.currency)} across {len(req.channels)} channels in "
                    f"{req.target_location} for {req.target_audience_size:,} audience. "
                    f"Projected conversions: {proj['projected_conversions']:,}."
                ),
                created_at=now,
            )
        )

    return {"strategy": strategy, "stage": "creative_agent"}


def _creative_agent_node(state: CampaignGraphState) -> CampaignGraphState:
    campaign_id = state["campaign_id"]
    req = CampaignCreateRequest(**state["request_payload"])
    strategy = state["strategy"]
    creatives = generate_creatives_for_campaign(req, strategy)
    now = utc_now_dt()

    with db_session() as session:
        session.query(CreativeRow).filter(CreativeRow.campaign_id == campaign_id).update(
            {"is_active": False}
        )
        for item in creatives:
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

        camp = session.get(CampaignRow, campaign_id)
        if camp:
            camp.status = "awaiting_approval"
            camp.current_stage = "approval_gate"
            camp.updated_at = now

        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="creative_agent",
                role="agent",
                content=(
                    f"[Creative Generation Agent] Created {len(creatives)} creatives with briefs, "
                    "SVG ad posters, HTML emails, SMS copy, and UTM-parameterized tracking links. "
                    "Paused at Human Approval Gate before live launch."
                ),
                created_at=now,
            )
        )

    return {"creatives": creatives, "stage": "approval_gate"}


def _approval_gate_node(state: CampaignGraphState) -> CampaignGraphState:
    decision = interrupt(
        {
            "campaign_id": state["campaign_id"],
            "message": "Review campaign strategy, creative briefs, and UTM links before launching.",
        }
    )
    approved = bool(decision.get("approved", False)) if isinstance(decision, dict) else bool(decision)
    notes = str(decision.get("feedback_notes", "")) if isinstance(decision, dict) else ""
    return {
        "approved": approved,
        "approval_notes": notes,
        "stage": "execution_agent" if approved else "rejected",
    }


def _route_after_approval(state: CampaignGraphState) -> str:
    return "execution_agent" if state.get("approved") else END


def _execution_agent_node(state: CampaignGraphState) -> CampaignGraphState:
    campaign_id = state["campaign_id"]
    launch_results = launch_approved_channels(campaign_id)
    return {"launch_results": launch_results, "stage": "analytics_agent"}


def _analytics_agent_node(state: CampaignGraphState) -> CampaignGraphState:
    campaign_id = state["campaign_id"]
    analytics = compute_campaign_analytics(campaign_id)
    recs = run_analytics_feedback_audit(campaign_id)
    return {"analytics": analytics, "recommendations": recs, "stage": "completed"}


def build_marketing_graph():
    builder = StateGraph(CampaignGraphState)
    builder.add_node("planning_agent", _planning_agent_node)
    builder.add_node("creative_agent", _creative_agent_node)
    builder.add_node("approval_gate", _approval_gate_node)
    builder.add_node("execution_agent", _execution_agent_node)
    builder.add_node("analytics_agent", _analytics_agent_node)

    builder.add_edge(START, "planning_agent")
    builder.add_edge("planning_agent", "creative_agent")
    builder.add_edge("creative_agent", "approval_gate")
    builder.add_conditional_edges(
        "approval_gate",
        _route_after_approval,
        {"execution_agent": "execution_agent", END: END},
    )
    builder.add_edge("execution_agent", "analytics_agent")
    builder.add_edge("analytics_agent", END)

    return builder.compile(checkpointer=_CHECKPOINTER)


MARKETING_GRAPH = build_marketing_graph()


def start_campaign_workflow(req: CampaignCreateRequest) -> str:
    """Run Planning Agent -> Creative Generation Agent and pause at Human Approval Gate."""
    campaign_id = f"cmp_{uuid.uuid4().hex[:10]}"
    config = {"configurable": {"thread_id": campaign_id}}
    MARKETING_GRAPH.invoke(
        {
            "campaign_id": campaign_id,
            "request_payload": req.model_dump(),
            "stage": "planning_agent",
        },
        config=config,
    )
    return campaign_id


def approve_and_launch_workflow(campaign_id: str, approved: bool = True, feedback_notes: str = "") -> dict[str, Any]:
    """Approve draft preparation; publishing or sending requires a separate integration action."""
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise ValueError("Campaign not found")
        already_processed = camp.status != "awaiting_approval"
    if already_processed:
        return compute_campaign_analytics(campaign_id)

    config = {"configurable": {"thread_id": campaign_id}}
    snapshot = MARKETING_GRAPH.get_state(config)

    if approved and snapshot and snapshot.next:
        result = MARKETING_GRAPH.invoke(
            Command(resume={"approved": True, "feedback_notes": feedback_notes}),
            config=config,
        )
        return result.get("analytics") or compute_campaign_analytics(campaign_id)

    # DB-backed fallback if server restarted after plan creation
    if approved:
        launch_approved_channels(campaign_id)
        return compute_campaign_analytics(campaign_id)

    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if camp:
            camp.status = "revision_requested"
            camp.updated_at = utc_now_dt()
            session.add(
                AgentLogRow(
                    campaign_id=campaign_id,
                    agent_name="approval_gate",
                    role="user",
                    content=f"Human requested changes before launch: {feedback_notes or 'Needs revisions.'}",
                    created_at=utc_now_dt(),
                )
            )
    return compute_campaign_analytics(campaign_id)


def re_run_planning_workflow(campaign_id: str, req: CampaignCreateRequest) -> None:
    """Re-run Planning + Creative agents for a campaign awaiting revision/refinement."""
    config = {"configurable": {"thread_id": f"{campaign_id}_{uuid.uuid4().hex[:6]}"}}
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if camp:
            camp.langgraph_thread_id = config["configurable"]["thread_id"]
            camp.updated_at = utc_now_dt()
    MARKETING_GRAPH.invoke(
        {
            "campaign_id": campaign_id,
            "request_payload": req.model_dump(),
            "stage": "planning_agent",
        },
        config=config,
    )


def get_campaign_request_model(camp: CampaignRow) -> CampaignCreateRequest:
    return CampaignCreateRequest(
        name=camp.name,
        product_name=camp.product_name,
        product_description=camp.product_description,
        target_audience_desc=camp.target_audience_desc,
        target_location=camp.target_location,
        target_country_code=camp.target_country_code,
        target_audience_size=camp.target_audience_size,
        destination_url=camp.destination.destination_url if camp.destination else None,
        meta_image_url=camp.meta_image_url or None,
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
        channels=json_loads(camp.channels_json, list(ALL_CHANNELS)),
    )
