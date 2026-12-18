from __future__ import annotations

from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utc_now_dt() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class SettingRow(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class CampaignRow(Base):
    __tablename__ = "campaigns"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    product_name: Mapped[str] = mapped_column(String(160), nullable=False)
    product_description: Mapped[str] = mapped_column(Text, nullable=False)
    target_audience_desc: Mapped[str] = mapped_column(String(500), nullable=False)
    target_location: Mapped[str] = mapped_column(String(200), nullable=False, default="India")
    target_audience_size: Mapped[int] = mapped_column(Integer, nullable=False, default=500000)
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="INR")
    selling_price: Mapped[float] = mapped_column(Float, nullable=False)
    unit_cost: Mapped[float] = mapped_column(Float, nullable=False)
    marketing_budget: Mapped[float] = mapped_column(Float, nullable=False)
    goal_type: Mapped[str] = mapped_column(String(20), nullable=False, default="profit")
    goal_target: Mapped[float] = mapped_column(Float, nullable=False, default=250000.0)
    marketing_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    channels_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    strategy_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="awaiting_approval")
    current_stage: Mapped[str] = mapped_column(String(60), nullable=False, default="approval_gate")
    langgraph_thread_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    optimization_cycle: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class CreativeRow(Base):
    __tablename__ = "creatives"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    variant_name: Mapped[str] = mapped_column(String(160), nullable=False)
    creative_brief_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    headline: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    cta_text: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    svg_markup: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tracking_code: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    utm_params_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class ChannelExecutionRow(Base):
    __tablename__ = "channel_executions"
    __table_args__ = (UniqueConstraint("campaign_id", "channel", name="uq_camp_channel"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    allocated_budget: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    targeted_audience: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    execution_mode: Mapped[str] = mapped_column(String(40), nullable=False, default="pending")
    external_campaign_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="pending_approval")
    reached_audience: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    impressions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    simulated_clicks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    simulated_engagements: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    simulated_leads: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    simulated_conversions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    spend: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class TrackingEventRow(Base):
    __tablename__ = "tracking_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    creative_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("creatives.id", ondelete="CASCADE")
    )
    tracking_code: Mapped[str] = mapped_column(String(40), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)
    utm_params_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    lead_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    lead_contact: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    user_agent: Mapped[str] = mapped_column(String(260), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class OptimizationRecommendationRow(Base):
    __tablename__ = "optimization_recommendations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    cycle_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    issue_type: Mapped[str] = mapped_column(String(60), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False, default="medium")
    diagnosis: Mapped[str] = mapped_column(Text, nullable=False)
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False)
    budget_delta: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    creative_refresh_hint: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class AgentLogRow(Base):
    __tablename__ = "agent_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    campaign_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    agent_name: Mapped[str] = mapped_column(String(60), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="agent")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)
