from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now_dt() -> datetime:
    return datetime.now(timezone.utc)


def campaign_start_date_today() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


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
    target_country_code: Mapped[str] = mapped_column(String(2), nullable=False, default="IN")
    meta_image_url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    target_audience_size: Mapped[int] = mapped_column(Integer, nullable=False, default=500000)
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="INR")
    selling_price: Mapped[float] = mapped_column(Float, nullable=False)
    unit_cost: Mapped[float] = mapped_column(Float, nullable=False)
    shipping_cost_per_unit: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    fulfillment_cost_per_unit: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    payment_processing_fee_percent: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    other_variable_cost_per_unit: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    one_time_campaign_cost: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    marketing_budget: Mapped[float] = mapped_column(Float, nullable=False)
    goal_type: Mapped[str] = mapped_column(String(20), nullable=False, default="profit")
    goal_target: Mapped[float] = mapped_column(Float, nullable=False, default=250000.0)
    sales_target_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    campaign_duration_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    campaign_start_date: Mapped[date] = mapped_column(
        Date, nullable=False, default=campaign_start_date_today
    )
    campaign_timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Kolkata")
    marketing_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    channels_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    strategy_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="awaiting_approval")
    current_stage: Mapped[str] = mapped_column(String(60), nullable=False, default="approval_gate")
    langgraph_thread_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    optimization_cycle: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)
    destination: Mapped[CampaignDestinationRow | None] = relationship(
        back_populates="campaign",
        cascade="all, delete-orphan",
        uselist=False,
    )


class CampaignMetaImageRow(Base):
    __tablename__ = "campaign_meta_images"

    campaign_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        primary_key=True,
    )
    content_type: Mapped[str] = mapped_column(String(24), nullable=False)
    image_data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class CampaignDestinationRow(Base):
    __tablename__ = "campaign_destinations"

    campaign_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey("campaigns.id", ondelete="CASCADE"),
        primary_key=True,
    )
    destination_url: Mapped[str] = mapped_column(Text, nullable=False)
    campaign: Mapped[CampaignRow] = relationship(back_populates="destination")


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


class CampaignContactRow(Base):
    __tablename__ = "campaign_contacts"
    __table_args__ = (
        UniqueConstraint("campaign_id", "email", name="uq_campaign_contact_email"),
        UniqueConstraint("campaign_id", "phone", name="uq_campaign_contact_phone"),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email_consent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sms_consent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consent_source: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    email_unsubscribed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sms_unsubscribed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    unsubscribe_token: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class CampaignMessageRow(Base):
    __tablename__ = "campaign_messages"
    __table_args__ = (
        UniqueConstraint(
            "campaign_id",
            "contact_id",
            "creative_id",
            "channel",
            name="uq_campaign_contact_creative_channel",
        ),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    campaign_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaigns.id", ondelete="CASCADE"), index=True
    )
    contact_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaign_contacts.id", ondelete="CASCADE"), index=True
    )
    creative_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("creatives.id", ondelete="CASCADE"), index=True
    )
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="queued")
    provider_message_id: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    provider_status_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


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
    provider_resources_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    reached_audience: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    impressions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    simulated_clicks: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    simulated_engagements: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    simulated_leads: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    simulated_conversions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    spend: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    platform_reach: Mapped[int | None] = mapped_column(Integer, nullable=True)
    platform_impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    platform_clicks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    platform_spend: Mapped[float | None] = mapped_column(Float, nullable=True)
    platform_currency: Mapped[str] = mapped_column(String(10), nullable=False, default="")
    platform_metrics_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    platform_metrics_end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    platform_metrics_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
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


class CommerceOrderEventRow(Base):
    __tablename__ = "commerce_order_events"
    __table_args__ = (
        UniqueConstraint(
            "source_name",
            "external_event_id",
            name="uq_commerce_source_event",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_name: Mapped[str] = mapped_column(String(40), nullable=False, default="custom_webhook")
    external_event_id: Mapped[str] = mapped_column(String(160), nullable=False)
    order_id: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(20), nullable=False)
    campaign_id: Mapped[str | None] = mapped_column(
        String(40), ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True, index=True
    )
    creative_id: Mapped[str | None] = mapped_column(
        String(40), ForeignKey("creatives.id", ondelete="SET NULL"), nullable=True
    )
    tracking_code: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    channel: Mapped[str] = mapped_column(String(40), nullable=False, default="unattributed")
    amount: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(10), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


class ProviderMessageEventRow(Base):
    __tablename__ = "provider_message_events"
    __table_args__ = (
        UniqueConstraint("provider_name", "provider_event_id", name="uq_provider_event"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_name: Mapped[str] = mapped_column(String(20), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    message_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("campaign_messages.id", ondelete="CASCADE"), index=True
    )
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now_dt)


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
