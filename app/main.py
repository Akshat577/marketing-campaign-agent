from __future__ import annotations

import base64
import binascii
import html
import json
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError

from app.config import get_public_base_url
from app.agent.analytics import (
    apply_optimization_recommendations,
    compute_campaign_analytics,
    run_analytics_feedback_audit,
)
from app.agent.campaign_intake import extract_campaign_request
from app.agent.llm import resolve_gemini_key
from app.agent.planner import format_currency
from app.agent.runner import reset_campaign_metrics, run_campaign_simulation
from app.agent.runner import launch_approved_channels
from app.db import db_session, init_db, is_postgres_active, json_loads
from app.graph.workflow import (
    approve_and_launch_workflow,
    get_campaign_request_model,
    re_run_planning_workflow,
    start_campaign_workflow,
)
from app.integrations.providers import (
    EmailProviderAdapter,
    GoogleAdsAdapter,
    MetaMarketingAdapter,
    ProviderDispatchError,
    SmsProviderAdapter,
    resolve_provider_settings,
)
from app.integrations.performance import (
    CampaignMetricsSyncError,
    sync_campaign_platform_metrics,
)
from app.integrations.publishing import (
    CampaignPublishConflict,
    CampaignPublishError,
    publish_approved_ad_campaigns,
)
from app.integrations.messaging import (
    ContactCsvError,
    MessageWebhookError,
    deliver_campaign_messages,
    ingest_sendgrid_events,
    ingest_twilio_status,
    parse_contact_csv,
    verify_sendgrid_event_signature,
    verify_twilio_signature,
)
from app.integrations.commerce import (
    CommerceWebhookError,
    ingest_commerce_order_event,
    resolve_commerce_webhook_secret,
    verify_commerce_webhook_signature,
)
from app.images import (
    MAX_META_IMAGE_BYTES,
    MAX_STORED_META_IMAGE_BYTES,
    validate_meta_image,
)
from app.models import (
    ALL_CHANNELS,
    CHANNEL_LABELS,
    AgentRefineRequest,
    ApprovalRequest,
    CampaignBriefRequest,
    CampaignContactCsvRequest,
    CampaignCreateRequest,
    CampaignMessageSendRequest,
    CampaignPublishRequest,
    CommerceOrderEventRequest,
    LeadSubmitRequest,
    RunCampaignRequest,
    SendEmailRequest,
    SettingsUpdateRequest,
)
from app.orm_models import (
    AgentLogRow,
    CampaignRow,
    CampaignMetaImageRow,
    CampaignContactRow,
    CampaignMessageRow,
    ChannelExecutionRow,
    CommerceOrderEventRow,
    CreativeRow,
    OptimizationRecommendationRow,
    SettingRow,
    TrackingEventRow,
    utc_now_dt,
)
from app.security import (
    encrypt_setting_value,
    operator_credentials,
    validate_security_configuration,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
APPROVED_CAMPAIGN_STATUSES = {
    "approved_pending_publish",
    "approved_requires_setup",
    "draft_incomplete",
    "execution_failed",
    "ready_to_publish",
    "publish_failed",
    "partially_published",
    "live",
    "simulation",
    "simulation_optimized",
    "running",
}
MAX_MESSAGE_BATCH = 500


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    validate_security_configuration()
    init_db()
    yield


app = FastAPI(
    title="Autonomous Marketing Campaign Agent (LangGraph)",
    version="2.0.0",
    lifespan=lifespan,
)


def _is_public_route(method: str, path: str) -> bool:
    return (
        path == "/api/health"
        or path.startswith(("/api/webhooks/", "/unsubscribe/", "/t/", "/l/"))
        or (path.startswith("/api/campaigns/") and path.endswith("/leads"))
        or (
            method == "GET"
            and path.startswith("/api/campaigns/")
            and path.endswith("/meta-image")
        )
    )


@app.middleware("http")
async def require_operator_auth(request: Request, call_next: Any) -> Response:
    credentials = operator_credentials()
    if credentials is None or _is_public_route(request.method, request.url.path):
        return await call_next(request)

    authorization = request.headers.get("Authorization", "")
    scheme, _, encoded = authorization.partition(" ")
    if scheme.lower() == "basic" and encoded:
        try:
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            username, separator, password = decoded.partition(":")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            username, separator, password = "", "", ""
        if (
            separator
            and secrets.compare_digest(username, credentials[0])
            and secrets.compare_digest(password, credentials[1])
        ):
            return await call_next(request)

    return JSONResponse(
        status_code=401,
        content={"detail": "Operator authentication required."},
        headers={"WWW-Authenticate": 'Basic realm="Marketing Campaign Agent"'},
    )


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _tracking_url(
    request: Request,
    tracking_code: str,
    utm_params: dict[str, str],
) -> str:
    qs = urlencode(utm_params) if utm_params else ""
    base = f"{_base_url(request)}/t/{tracking_code}"
    return f"{base}?{qs}" if qs else base


def _serialize_campaign_detail(campaign_id: str, request: Request) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")

        creatives_rows = (
            session.query(CreativeRow)
            .filter(CreativeRow.campaign_id == campaign_id, CreativeRow.is_active.is_(True))
            .order_by(CreativeRow.created_at.asc())
            .all()
        )
        events_rows = (
            session.query(TrackingEventRow)
            .filter(TrackingEventRow.campaign_id == campaign_id)
            .order_by(TrackingEventRow.id.desc())
            .limit(50)
            .all()
        )
        commerce_rows = (
            session.query(CommerceOrderEventRow)
            .filter(CommerceOrderEventRow.campaign_id == campaign_id)
            .order_by(CommerceOrderEventRow.id.desc())
            .limit(50)
            .all()
        )
        logs_rows = (
            session.query(AgentLogRow)
            .filter(AgentLogRow.campaign_id == campaign_id)
            .order_by(AgentLogRow.id.asc())
            .all()
        )
        recs_rows = (
            session.query(OptimizationRecommendationRow)
            .filter(OptimizationRecommendationRow.campaign_id == campaign_id)
            .order_by(OptimizationRecommendationRow.id.desc())
            .limit(30)
            .all()
        )
        total_contacts = (
            session.query(func.count(CampaignContactRow.id))
            .filter(CampaignContactRow.campaign_id == campaign_id)
            .scalar()
            or 0
        )
        email_eligible = (
            session.query(func.count(CampaignContactRow.id))
            .filter(
                CampaignContactRow.campaign_id == campaign_id,
                CampaignContactRow.email.is_not(None),
                CampaignContactRow.email_consent.is_(True),
                CampaignContactRow.email_unsubscribed.is_(False),
            )
            .scalar()
            or 0
        )
        sms_eligible = (
            session.query(func.count(CampaignContactRow.id))
            .filter(
                CampaignContactRow.campaign_id == campaign_id,
                CampaignContactRow.phone.is_not(None),
                CampaignContactRow.sms_consent.is_(True),
                CampaignContactRow.sms_unsubscribed.is_(False),
            )
            .scalar()
            or 0
        )
        delivery_rows = (
            session.query(
                CampaignMessageRow.channel,
                CampaignMessageRow.status,
                func.count(CampaignMessageRow.id),
            )
            .filter(CampaignMessageRow.campaign_id == campaign_id)
            .group_by(CampaignMessageRow.channel, CampaignMessageRow.status)
            .all()
        )

        creatives = []
        for row in creatives_rows:
            utm_params = json_loads(row.utm_params_json, {})
            t_url = _tracking_url(request, row.tracking_code, utm_params)
            meta = json_loads(row.metadata_json, {})
            brief = json_loads(row.creative_brief_json, {})
            body_rendered = row.body_text.replace("{{TRACKING_URL}}", t_url)
            if meta.get("email_html"):
                meta["email_html_rendered"] = meta["email_html"].replace("{{TRACKING_URL}}", t_url)
            creatives.append(
                {
                    "id": row.id,
                    "channel": row.channel,
                    "channel_label": CHANNEL_LABELS.get(row.channel, row.channel),
                    "variant_name": row.variant_name,
                    "creative_brief": brief,
                    "headline": row.headline,
                    "body_text": body_rendered,
                    "cta_text": row.cta_text,
                    "metadata": meta,
                    "has_svg": bool(row.svg_markup),
                    "svg_markup": row.svg_markup,
                    "tracking_code": row.tracking_code,
                    "utm_params": utm_params,
                    "tracking_url": t_url,
                    "created_at": row.created_at.isoformat(),
                }
            )

        campaign_dict = {
            "id": camp.id,
            "name": camp.name,
            "product_name": camp.product_name,
            "product_description": camp.product_description,
            "target_audience_desc": camp.target_audience_desc,
            "target_location": camp.target_location,
            "target_country_code": camp.target_country_code,
            "meta_image_url": camp.meta_image_url or None,
            "target_audience_size": camp.target_audience_size,
            "destination_url": camp.destination.destination_url if camp.destination else None,
            "currency": camp.currency,
            "selling_price": camp.selling_price,
            "unit_cost": camp.unit_cost,
            "shipping_cost_per_unit": camp.shipping_cost_per_unit,
            "fulfillment_cost_per_unit": camp.fulfillment_cost_per_unit,
            "payment_processing_fee_percent": camp.payment_processing_fee_percent,
            "other_variable_cost_per_unit": camp.other_variable_cost_per_unit,
            "one_time_campaign_cost": camp.one_time_campaign_cost,
            "marketing_budget": camp.marketing_budget,
            "goal_type": camp.goal_type,
            "goal_target": camp.goal_target,
            "sales_target_units": camp.sales_target_units,
            "campaign_duration_days": camp.campaign_duration_days,
            "campaign_start_date": camp.campaign_start_date.isoformat(),
            "campaign_timezone": camp.campaign_timezone,
            "marketing_notes": camp.marketing_notes,
            "channels": json_loads(camp.channels_json, list(ALL_CHANNELS)),
            "strategy": json_loads(camp.strategy_json, {}),
            "status": camp.status,
            "current_stage": camp.current_stage,
            "optimization_cycle": camp.optimization_cycle,
            "created_at": camp.created_at.isoformat(),
            "updated_at": camp.updated_at.isoformat(),
            "landing_url": f"{_base_url(request)}/l/{camp.id}",
        }

        events_list = [
            {
                "id": r.id,
                "campaign_id": r.campaign_id,
                "creative_id": r.creative_id,
                "tracking_code": r.tracking_code,
                "channel": r.channel,
                "event_type": (
                    "unverified_purchase_attempt"
                    if r.event_type == "purchase"
                    else r.event_type
                ),
                "utm_params": json_loads(r.utm_params_json, {}),
                "lead_name": r.lead_name,
                "lead_contact": r.lead_contact,
                "notes": r.notes,
                "created_at": r.created_at.isoformat(),
            }
            for r in events_rows
        ]
        events_list.extend(
            {
                "id": f"commerce_{r.id}",
                "campaign_id": r.campaign_id,
                "creative_id": r.creative_id,
                "tracking_code": r.tracking_code,
                "channel": r.channel,
                "event_type": f"verified_{r.event_type}",
                "order_id": r.order_id,
                "amount": r.amount,
                "currency": r.currency,
                "quantity": r.quantity,
                "utm_params": {},
                "lead_name": "",
                "lead_contact": "",
                "notes": "",
                "created_at": r.occurred_at.isoformat(),
            }
            for r in commerce_rows
        )
        events_list.sort(key=lambda event: event["created_at"], reverse=True)

        logs_list = [
            {
                "id": r.id,
                "agent_name": r.agent_name,
                "role": r.role,
                "content": r.content,
                "created_at": r.created_at.isoformat(),
            }
            for r in logs_rows
        ]

        recs_list = [
            {
                "id": r.id,
                "cycle_number": r.cycle_number,
                "channel": r.channel,
                "channel_label": CHANNEL_LABELS.get(r.channel, r.channel),
                "issue_type": r.issue_type,
                "severity": r.severity,
                "diagnosis": r.diagnosis,
                "recommended_action": r.recommended_action,
                "budget_delta": r.budget_delta,
                "creative_refresh_hint": r.creative_refresh_hint,
                "status": r.status,
                "created_at": r.created_at.isoformat(),
            }
            for r in recs_rows
        ]

    analytics = compute_campaign_analytics(campaign_id)
    return {
        "campaign": campaign_dict,
        "creatives": creatives,
        "analytics": analytics,
        "tracking_events": events_list,
        "agent_messages": logs_list,
        "recommendations": recs_list,
        "audience": {
            "contacts": total_contacts,
            "email_eligible": email_eligible,
            "sms_eligible": sms_eligible,
            "deliveries": {
                f"{channel}_{status}": count
                for channel, status, count in delivery_rows
            },
        },
    }


@app.get("/", response_class=HTMLResponse)
def serve_home() -> HTMLResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>Marketing Agent UI missing</h1>", status_code=404)
    return HTMLResponse(index_path.read_text(encoding="utf-8"))


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    cfg = resolve_provider_settings()
    return {
        "status": "ok",
        "orchestrator": "langgraph",
        "db_backend": "postgresql" if is_postgres_active() else "sqlite",
        "gemini_configured": bool(resolve_gemini_key()),
        "providers": {
            "meta_ads": MetaMarketingAdapter(cfg).is_live_configured,
            "google_ads": GoogleAdsAdapter(cfg).is_live_configured,
            "email": EmailProviderAdapter(cfg).is_live_configured,
            "sms": SmsProviderAdapter(cfg).is_live_configured,
        },
        "sendgrid_event_webhook_configured": bool(
            cfg.get("sendgrid_event_webhook_public_key", "")
        ),
        "commerce_webhook_configured": bool(resolve_commerce_webhook_secret()),
    }


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    cfg = resolve_provider_settings()
    gemini_key = resolve_gemini_key()
    return {
        "db_backend": "postgresql" if is_postgres_active() else "sqlite",
        "gemini_configured": bool(gemini_key),
        "gemini_key_masked": f"...{gemini_key[-4:]}" if len(gemini_key) >= 4 else "",
        "meta_configured": MetaMarketingAdapter(cfg).is_live_configured,
        "meta_ad_account_id": cfg.get("meta_ad_account_id", ""),
        "meta_page_id": cfg.get("meta_page_id", ""),
        "meta_instagram_actor_id": cfg.get("meta_instagram_actor_id", ""),
        "meta_page_configured": bool(cfg.get("meta_page_id", "")),
        "meta_instagram_configured": bool(
            cfg.get("meta_page_id", "") and cfg.get("meta_instagram_actor_id", "")
        ),
        "google_ads_configured": GoogleAdsAdapter(cfg).is_live_configured,
        "google_ads_customer_id": cfg.get("google_ads_customer_id", ""),
        "google_ads_login_customer_id": cfg.get("google_ads_login_customer_id", ""),
        "email_configured": EmailProviderAdapter(cfg).is_live_configured,
        "sendgrid_event_webhook_configured": bool(
            cfg.get("sendgrid_event_webhook_public_key", "")
        ),
        "smtp_host": cfg.get("smtp_host", ""),
        "smtp_port": int(cfg.get("smtp_port", "587") or "587"),
        "smtp_username": cfg.get("smtp_username", ""),
        "smtp_from_email": cfg.get("smtp_from_email", ""),
        "sms_configured": SmsProviderAdapter(cfg).is_live_configured,
        "twilio_from_number": cfg.get("twilio_from_number", ""),
        "commerce_webhook_configured": bool(resolve_commerce_webhook_secret()),
    }


@app.post("/api/settings")
def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
    now = utc_now_dt()
    data = payload.model_dump()
    with db_session() as session:
        for key, val in data.items():
            if val is not None:
                val_str = str(val).strip()
                stored_value = encrypt_setting_value(key, val_str)
                row = session.get(SettingRow, key)
                if row:
                    row.value = stored_value
                    row.updated_at = now
                else:
                    session.add(SettingRow(key=key, value=stored_value, updated_at=now))
    return get_settings()


@app.get("/api/campaigns")
def list_campaigns() -> dict[str, Any]:
    with db_session() as session:
        rows = session.query(CampaignRow).order_by(CampaignRow.created_at.desc()).all()
        camp_ids = [(r.id, r.name, r.product_name, r.target_location, r.currency, r.selling_price, r.target_audience_size, r.marketing_budget, r.status, r.current_stage, r.created_at.isoformat()) for r in rows]

    items = []
    for cid, name, prod, loc, cur, price, aud, bud, status, stage, created in camp_ids:
        analytics = compute_campaign_analytics(cid)
        items.append(
            {
                "id": cid,
                "name": name,
                "product_name": prod,
                "target_location": loc,
                "currency": cur,
                "selling_price": price,
                "target_audience_size": aud,
                "marketing_budget": bud,
                "status": status,
                "current_stage": stage,
                "created_at": created,
                "totals": analytics["totals"],
            }
        )
    return {"campaigns": items}


@app.post("/api/campaigns")
def create_campaign(payload: CampaignCreateRequest, request: Request) -> dict[str, Any]:
    campaign_id = start_campaign_workflow(payload)
    return _serialize_campaign_detail(campaign_id, request)


async def _read_meta_image_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length", "")
    if content_length:
        try:
            if int(content_length) > MAX_META_IMAGE_BYTES:
                raise HTTPException(status_code=413, detail="Image must be no larger than 5 MB.")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid Content-Length header.") from exc

    image_data = bytearray()
    async for chunk in request.stream():
        image_data.extend(chunk)
        if len(image_data) > MAX_META_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Image must be no larger than 5 MB.")
    return bytes(image_data)


@app.put("/api/campaigns/{campaign_id}/meta-image")
async def upload_campaign_meta_image(campaign_id: str, request: Request) -> dict[str, Any]:
    with db_session() as session:
        if not session.get(CampaignRow, campaign_id):
            raise HTTPException(status_code=404, detail="Campaign not found.")

    image_data = await _read_meta_image_body(request)
    content_type = request.headers.get("content-type", "")
    try:
        validated_content_type = validate_meta_image(content_type, image_data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        public_base_url = get_public_base_url(_base_url(request))
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    image_url = f"{public_base_url}/api/campaigns/{campaign_id}/meta-image"
    with db_session() as session:
        campaign = session.get(CampaignRow, campaign_id)
        if not campaign:
            raise HTTPException(status_code=404, detail="Campaign not found.")

        stored_bytes = (
            session.query(func.coalesce(func.sum(func.length(CampaignMetaImageRow.image_data)), 0))
            .scalar()
            or 0
        )
        stored_image = session.get(CampaignMetaImageRow, campaign_id)
        previous_size = len(stored_image.image_data) if stored_image else 0
        if stored_bytes - previous_size + len(image_data) > MAX_STORED_META_IMAGE_BYTES:
            raise HTTPException(
                status_code=507,
                detail="Stored Meta images reached the 100 MB limit.",
            )

        if stored_image:
            stored_image.content_type = validated_content_type
            stored_image.image_data = image_data
            stored_image.updated_at = utc_now_dt()
        else:
            session.add(
                CampaignMetaImageRow(
                    campaign_id=campaign_id,
                    content_type=validated_content_type,
                    image_data=image_data,
                    updated_at=utc_now_dt(),
                )
            )
        campaign.meta_image_url = image_url
        campaign.updated_at = utc_now_dt()

    return {
        "campaign_id": campaign_id,
        "meta_image_url": image_url,
        "content_type": validated_content_type,
        "size_bytes": len(image_data),
    }


@app.get("/api/campaigns/{campaign_id}/meta-image", name="get_campaign_meta_image")
def get_campaign_meta_image(campaign_id: str) -> Response:
    with db_session() as session:
        image = session.get(CampaignMetaImageRow, campaign_id)
        if not image:
            raise HTTPException(status_code=404, detail="Campaign image not found.")
        image_data = image.image_data
        content_type = image.content_type

    return Response(
        content=image_data,
        media_type=content_type,
        headers={
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/api/campaigns/from-brief")
def create_campaign_from_brief(
    payload: CampaignBriefRequest,
    request: Request,
) -> dict[str, Any]:
    if not resolve_gemini_key():
        raise HTTPException(
            status_code=503,
            detail="Configure a Gemini API key in Platform & API Settings to use campaign chat.",
        )
    try:
        campaign_request, missing = extract_campaign_request(payload.brief)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if missing:
        fields = ", ".join(missing)
        return {
            "status": "needs_details",
            "message": f"I still need {fields}. Please add those details and send again.",
        }
    if campaign_request is None:
        raise HTTPException(status_code=422, detail="The campaign brief could not be validated.")

    campaign_id = start_campaign_workflow(campaign_request)
    return {
        "status": "created",
        "message": "Thanks, I have enough to start. Planning and creative agents are preparing your campaign for review.",
        **_serialize_campaign_detail(campaign_id, request),
    }


@app.get("/api/campaigns/{campaign_id}")
def get_campaign(campaign_id: str, request: Request) -> dict[str, Any]:
    return _serialize_campaign_detail(campaign_id, request)


@app.delete("/api/campaigns/{campaign_id}")
def delete_campaign(campaign_id: str) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
        provider_channels = (
            session.query(ChannelExecutionRow)
            .filter(
                ChannelExecutionRow.campaign_id == campaign_id,
                ChannelExecutionRow.channel.in_(
                    {"meta_facebook", "meta_instagram", "google_ads"}
                ),
                ChannelExecutionRow.execution_mode.in_(
                    {"paused_draft", "live_api", "failed"}
                ),
            )
            .count()
        )
        if (
            camp.status in {"publishing", "partially_published", "live"}
            or provider_channels
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Remove or reconcile provider ad resources in Meta/Google before deleting "
                    "this campaign; local deletion cannot remove remote ads."
                ),
            )
        session.delete(camp)
    return {"deleted": True, "campaign_id": campaign_id}


@app.post("/api/campaigns/{campaign_id}/approve")
def approve_campaign(
    campaign_id: str,
    payload: ApprovalRequest,
    request: Request,
) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
    approve_and_launch_workflow(
        campaign_id, approved=payload.approved, feedback_notes=payload.feedback_notes
    )
    return _serialize_campaign_detail(campaign_id, request)


@app.post("/api/campaigns/{campaign_id}/audience/import")
def import_campaign_audience(
    campaign_id: str,
    payload: CampaignContactCsvRequest,
    request: Request,
) -> dict[str, Any]:
    try:
        records, excluded_unconsented, duplicate_rows = parse_contact_csv(
            payload.csv_text
        )
    except ContactCsvError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    imported = 0
    duplicates = duplicate_rows
    try:
        with db_session() as session:
            if not session.get(CampaignRow, campaign_id):
                raise HTTPException(status_code=404, detail="Campaign not found")

            for record in records:
                identity_filters = []
                if record.email:
                    identity_filters.append(CampaignContactRow.email == record.email)
                if record.phone:
                    identity_filters.append(CampaignContactRow.phone == record.phone)
                existing = (
                    session.query(CampaignContactRow.id)
                    .filter(
                        CampaignContactRow.campaign_id == campaign_id,
                        or_(*identity_filters),
                    )
                    .first()
                )
                if existing:
                    duplicates += 1
                    continue
                session.add(
                    CampaignContactRow(
                        id=secrets.token_hex(16),
                        campaign_id=campaign_id,
                        name=record.name,
                        email=record.email,
                        phone=record.phone,
                        email_consent=record.email_consent,
                        sms_consent=record.sms_consent,
                        consent_at=record.consent_at,
                        consent_source=record.consent_source,
                        unsubscribe_token=secrets.token_urlsafe(32),
                        created_at=utc_now_dt(),
                    )
                )
                imported += 1
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Some contacts already exist. Re-import the file to safely skip duplicates.",
        ) from exc

    return {
        "imported": imported,
        "duplicates": duplicates,
        "excluded_unconsented": excluded_unconsented,
        "audience": _serialize_campaign_detail(campaign_id, request)["audience"],
    }


@app.post("/api/campaigns/{campaign_id}/audience/send")
def send_campaign_audience(
    campaign_id: str,
    payload: CampaignMessageSendRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> dict[str, Any]:
    if not payload.confirmed:
        raise HTTPException(
            status_code=409,
            detail="Confirm the send explicitly before contacting campaign recipients.",
        )

    cfg = resolve_provider_settings()
    try:
        with db_session() as session:
            campaign = session.get(CampaignRow, campaign_id)
            if not campaign:
                raise HTTPException(status_code=404, detail="Campaign not found")
            if campaign.status not in APPROVED_CAMPAIGN_STATUSES:
                raise HTTPException(
                    status_code=409,
                    detail="Approve this campaign before sending messages.",
                )
            creative = (
                session.query(CreativeRow)
                .filter(
                    CreativeRow.id == payload.creative_id,
                    CreativeRow.campaign_id == campaign_id,
                    CreativeRow.is_active.is_(True),
                )
                .first()
            )
            if not creative or creative.channel not in {"email", "sms"}:
                raise HTTPException(
                    status_code=404,
                    detail="An active email or SMS creative for this campaign is required.",
                )
            if creative.channel not in json_loads(campaign.channels_json, []):
                raise HTTPException(
                    status_code=409,
                    detail="This channel is not enabled for the campaign.",
                )

            if creative.channel == "email":
                adapter = EmailProviderAdapter(cfg)
                eligible_query = session.query(CampaignContactRow).filter(
                    CampaignContactRow.campaign_id == campaign_id,
                    CampaignContactRow.email.is_not(None),
                    CampaignContactRow.email_consent.is_(True),
                    CampaignContactRow.email_unsubscribed.is_(False),
                )
            else:
                adapter = SmsProviderAdapter(cfg)
                eligible_query = session.query(CampaignContactRow).filter(
                    CampaignContactRow.campaign_id == campaign_id,
                    CampaignContactRow.phone.is_not(None),
                    CampaignContactRow.sms_consent.is_(True),
                    CampaignContactRow.sms_unsubscribed.is_(False),
                )
            if not adapter.is_live_configured:
                raise HTTPException(
                    status_code=409,
                    detail=f"The {creative.channel} provider is not configured.",
                )

            eligible_contacts = eligible_query.order_by(CampaignContactRow.created_at).all()
            if not eligible_contacts:
                raise HTTPException(
                    status_code=409,
                    detail=f"No opted-in {creative.channel} contacts are eligible to receive this message.",
                )

            existing_contact_ids = {
                row[0]
                for row in session.query(CampaignMessageRow.contact_id)
                .filter(
                    CampaignMessageRow.campaign_id == campaign_id,
                    CampaignMessageRow.creative_id == creative.id,
                    CampaignMessageRow.channel == creative.channel,
                )
                .all()
            }
            new_message_ids = []
            for contact in eligible_contacts:
                if contact.id in existing_contact_ids:
                    continue
                message_id = secrets.token_hex(16)
                session.add(
                    CampaignMessageRow(
                        id=message_id,
                        campaign_id=campaign_id,
                        contact_id=contact.id,
                        creative_id=creative.id,
                        channel=creative.channel,
                        status="queued",
                        created_at=utc_now_dt(),
                        updated_at=utc_now_dt(),
                    )
                )
                new_message_ids.append(message_id)
                existing_contact_ids.add(contact.id)
                if len(new_message_ids) >= MAX_MESSAGE_BATCH:
                    break

            eligible_count = len(eligible_contacts)
            queued_count = len(new_message_ids)
            remaining_count = max(0, eligible_count - len(existing_contact_ids))
            channel = creative.channel
            base_url = _base_url(request)
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="Some recipients were queued by another send request. Check delivery status before retrying.",
        ) from exc

    if new_message_ids:
        background_tasks.add_task(
            deliver_campaign_messages,
            new_message_ids,
            base_url,
        )

    return {
        "channel": channel,
        "eligible": eligible_count,
        "queued": queued_count,
        "remaining": remaining_count,
        "message": (
            "Message batch queued. Provider acceptance is not proof of delivery."
            if queued_count
            else "All eligible recipients already have a delivery record for this creative."
        ),
    }


@app.get("/unsubscribe/{unsubscribe_token}", response_class=HTMLResponse)
def confirm_email_unsubscribe(unsubscribe_token: str) -> HTMLResponse:
    with db_session() as session:
        contact = (
            session.query(CampaignContactRow)
            .filter(CampaignContactRow.unsubscribe_token == unsubscribe_token)
            .first()
        )
        if not contact:
            raise HTTPException(status_code=404, detail="Unsubscribe link not found")
    return HTMLResponse(
        "<main><h1>Unsubscribe from campaign email?</h1>"
        '<form method="post"><button type="submit">Confirm unsubscribe</button></form></main>'
    )


@app.post("/unsubscribe/{unsubscribe_token}", response_class=HTMLResponse)
def unsubscribe_campaign_email(unsubscribe_token: str) -> HTMLResponse:
    with db_session() as session:
        contact = (
            session.query(CampaignContactRow)
            .filter(CampaignContactRow.unsubscribe_token == unsubscribe_token)
            .first()
        )
        if not contact:
            raise HTTPException(status_code=404, detail="Unsubscribe link not found")
        contact.email_consent = False
        contact.email_unsubscribed = True
    return HTMLResponse("<main><h1>You have been unsubscribed.</h1></main>")


@app.post("/api/webhooks/twilio/inbound")
async def receive_twilio_inbound(request: Request) -> Response:
    cfg = resolve_provider_settings()
    if not SmsProviderAdapter(cfg).is_live_configured:
        raise HTTPException(status_code=503, detail="Twilio is not configured.")

    signature = request.headers.get("X-Twilio-Signature", "")
    form_data = parse_qsl((await request.body()).decode("utf-8"), keep_blank_values=True)
    if not verify_twilio_signature(
        request_url=str(request.url),
        form_fields=form_data,
        signature=signature,
        auth_token=cfg["twilio_auth_token"],
    ):
        raise HTTPException(status_code=401, detail="Invalid Twilio signature.")

    form = dict(form_data)
    message_body = form.get("Body", "").strip().upper()
    sender = form.get("From", "")
    if message_body in {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT"}:
        with db_session() as session:
            session.query(CampaignContactRow).filter(
                CampaignContactRow.phone == sender
            ).update(
                {"sms_consent": False, "sms_unsubscribed": True},
                synchronize_session=False,
            )

    return Response(content="<Response/>", media_type="application/xml")


@app.post("/api/webhooks/twilio/status")
async def receive_twilio_status(request: Request) -> dict[str, bool]:
    cfg = resolve_provider_settings()
    if not SmsProviderAdapter(cfg).is_live_configured:
        raise HTTPException(status_code=503, detail="Twilio is not configured.")
    body = await request.body()
    if len(body) > 32768:
        raise HTTPException(status_code=413, detail="Twilio callback is too large.")
    try:
        form_data = parse_qsl(body.decode("utf-8"), keep_blank_values=True, strict_parsing=True)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid Twilio callback form.") from exc
    if not verify_twilio_signature(
        request_url=str(request.url),
        form_fields=form_data,
        signature=request.headers.get("X-Twilio-Signature", ""),
        auth_token=cfg["twilio_auth_token"],
    ):
        raise HTTPException(status_code=401, detail="Invalid Twilio signature.")
    form = dict(form_data)
    try:
        matched = ingest_twilio_status(
            message_sid=form.get("MessageSid", ""),
            message_status=form.get("MessageStatus", ""),
            error_code=form.get("ErrorCode", ""),
            error_message=form.get("ChannelStatusMessage", ""),
        )
    except MessageWebhookError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"accepted": True, "matched": matched}


@app.post("/api/webhooks/sendgrid/events")
async def receive_sendgrid_events(request: Request) -> dict[str, int]:
    cfg = resolve_provider_settings()
    public_key = cfg.get("sendgrid_event_webhook_public_key", "")
    if not public_key:
        raise HTTPException(
            status_code=503,
            detail="SendGrid signed Event Webhook verification is not configured.",
        )
    raw_body = await request.body()
    if len(raw_body) > 2_000_000:
        raise HTTPException(status_code=413, detail="SendGrid event batch is too large.")
    if not verify_sendgrid_event_signature(
        raw_body=raw_body,
        signature=request.headers.get("X-Twilio-Email-Event-Webhook-Signature", ""),
        timestamp=request.headers.get("X-Twilio-Email-Event-Webhook-Timestamp", ""),
        public_key_pem=public_key,
    ):
        raise HTTPException(status_code=401, detail="Invalid SendGrid webhook signature.")
    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail="Invalid SendGrid event JSON.") from exc
    if not isinstance(payload, list) or len(payload) > 1000:
        raise HTTPException(status_code=422, detail="SendGrid webhook must contain up to 1000 events.")
    if not all(isinstance(item, dict) for item in payload):
        raise HTTPException(status_code=422, detail="Invalid SendGrid event in batch.")
    try:
        return ingest_sendgrid_events(payload)
    except MessageWebhookError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/campaigns/{campaign_id}/prepare")
def retry_campaign_draft_preparation(
    campaign_id: str,
    request: Request,
) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
        if camp.status not in (
            "approved_pending_publish",
            "approved_requires_setup",
            "draft_incomplete",
            "execution_failed",
        ):
            raise HTTPException(
                status_code=409,
                detail="Approve the campaign before retrying provider preparation.",
            )
    launch_approved_channels(campaign_id, retry_unavailable_only=True)
    return _serialize_campaign_detail(campaign_id, request)


@app.post("/api/campaigns/{campaign_id}/publish")
def publish_campaign_ads(
    campaign_id: str,
    payload: CampaignPublishRequest,
    request: Request,
) -> dict[str, Any]:
    if not payload.confirmed:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirmation is required before publishing ads.",
        )
    with db_session() as session:
        campaign = session.get(CampaignRow, campaign_id)
        if not campaign:
            raise HTTPException(status_code=404, detail="Campaign not found.")
        if payload.campaign_name_confirmation != campaign.name:
            raise HTTPException(
                status_code=400,
                detail="Campaign name confirmation must exactly match the campaign name.",
            )
    try:
        publish_result = publish_approved_ad_campaigns(campaign_id)
    except CampaignPublishConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except CampaignPublishError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "publish": publish_result,
        "campaign_detail": _serialize_campaign_detail(campaign_id, request),
    }


@app.post("/api/campaigns/{campaign_id}/refine")
def refine_campaign(
    campaign_id: str,
    payload: AgentRefineRequest,
    request: Request,
) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
        prepared_ad_channels = (
            session.query(ChannelExecutionRow)
            .filter(
                ChannelExecutionRow.campaign_id == campaign_id,
                ChannelExecutionRow.channel.in_(
                    {"meta_facebook", "meta_instagram", "google_ads"}
                ),
                ChannelExecutionRow.execution_mode.in_(
                    {"paused_draft", "live_api", "failed"}
                ),
            )
            .count()
        )
        if prepared_ad_channels or camp.status in {
            "publishing",
            "partially_published",
            "live",
        }:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This campaign has provider ad resources. Pause or reconcile them in Meta/Google "
                    "and create a new campaign to change the approved ad plan."
                ),
            )
        camp.marketing_notes = f"{camp.marketing_notes}\nRefinement: {payload.instruction}".strip()
        camp.updated_at = utc_now_dt()
        session.add(
            AgentLogRow(
                campaign_id=campaign_id,
                agent_name="human_operator",
                role="user",
                content=payload.instruction,
                created_at=utc_now_dt(),
            )
        )
        req_model = get_campaign_request_model(camp)

    re_run_planning_workflow(campaign_id, req_model)
    return _serialize_campaign_detail(campaign_id, request)


@app.post("/api/campaigns/{campaign_id}/run")
def run_campaign(
    campaign_id: str,
    payload: RunCampaignRequest,
    request: Request,
) -> dict[str, Any]:
    try:
        run_campaign_simulation(
            campaign_id, mode=payload.mode, reach_ratio=payload.reach_ratio
        )
    except ValueError:
        raise HTTPException(status_code=404, detail="Campaign not found")
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    return _serialize_campaign_detail(campaign_id, request)


@app.post("/api/campaigns/{campaign_id}/optimize/audit")
def audit_campaign(campaign_id: str, request: Request) -> dict[str, Any]:
    try:
        run_analytics_feedback_audit(campaign_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return _serialize_campaign_detail(campaign_id, request)


@app.post("/api/campaigns/{campaign_id}/analytics/sync")
def sync_campaign_analytics(campaign_id: str, request: Request) -> dict[str, Any]:
    try:
        sync_result = sync_campaign_platform_metrics(campaign_id)
    except ValueError as exc:
        detail = str(exc)
        status_code = 404 if detail == "Campaign not found." else 409
        raise HTTPException(status_code=status_code, detail=detail) from exc
    except CampaignMetricsSyncError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "sync": sync_result,
        "campaign_detail": _serialize_campaign_detail(campaign_id, request),
    }


@app.post("/api/campaigns/{campaign_id}/optimize/apply")
def apply_campaign_optimization(campaign_id: str, request: Request) -> dict[str, Any]:
    try:
        apply_optimization_recommendations(campaign_id)
        run_campaign_simulation(
            campaign_id, mode="simulate_full", reach_ratio=0.78, optimization_lift=1.18
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _serialize_campaign_detail(campaign_id, request)


@app.post("/api/campaigns/{campaign_id}/reset")
def reset_campaign(campaign_id: str, request: Request) -> dict[str, Any]:
    try:
        reset_campaign_metrics(campaign_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return _serialize_campaign_detail(campaign_id, request)


@app.post("/api/campaigns/{campaign_id}/send-email")
def dispatch_email_creative(
    campaign_id: str,
    payload: SendEmailRequest,
    request: Request,
) -> dict[str, Any]:
    with db_session() as session:
        campaign = session.get(CampaignRow, campaign_id)
        if not campaign:
            raise HTTPException(status_code=404, detail="Campaign not found")
        if campaign.status not in APPROVED_CAMPAIGN_STATUSES:
            raise HTTPException(
                status_code=409,
                detail="Approve the campaign before sending a test email.",
            )
        row = (
            session.query(CreativeRow)
            .filter(
                CreativeRow.id == payload.creative_id,
                CreativeRow.campaign_id == campaign_id,
                CreativeRow.channel == "email",
            )
            .first()
        )
        if not row:
            raise HTTPException(status_code=404, detail="Email creative not found")
        utm = json_loads(row.utm_params_json, {})
        meta = json_loads(row.metadata_json, {})
        t_url = _tracking_url(request, row.tracking_code, utm)
        html_body = (meta.get("email_html") or row.body_text).replace("{{TRACKING_URL}}", t_url)
        plain_body = row.body_text.replace("{{TRACKING_URL}}", t_url) + f"\n\nOpen link: {t_url}"
        subject = meta.get("subject") or row.headline

    adapter = EmailProviderAdapter(resolve_provider_settings())
    try:
        return adapter.send_email(
            recipient_email=payload.recipient_email,
            subject=subject,
            html_body=html_body,
            plain_body=plain_body,
        )
    except (RuntimeError, ProviderDispatchError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/creatives/{creative_id}/svg")
def download_creative_svg(creative_id: str) -> Response:
    with db_session() as session:
        row = session.get(CreativeRow, creative_id)
        if not row or not row.svg_markup:
            raise HTTPException(status_code=404, detail="SVG creative not found")
        svg = row.svg_markup
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={"Content-Disposition": f'inline; filename="{creative_id}.svg"'},
    )


@app.get("/t/{tracking_code}")
def track_link_click(tracking_code: str, request: Request) -> RedirectResponse:
    with db_session() as session:
        creative = (
            session.query(CreativeRow)
            .filter(CreativeRow.tracking_code == tracking_code)
            .first()
        )
        if not creative:
            raise HTTPException(status_code=404, detail="Tracking link not found")

        utm = json_loads(creative.utm_params_json, {})
        session.add(
            TrackingEventRow(
                campaign_id=creative.campaign_id,
                creative_id=creative.id,
                tracking_code=tracking_code,
                channel=creative.channel,
                event_type="click",
                utm_params_json=json.dumps(utm),
                user_agent=request.headers.get("user-agent", "")[:240],
                created_at=utc_now_dt(),
            )
        )
        campaign = session.get(CampaignRow, creative.campaign_id)
        destination_url = (
            campaign.destination.destination_url
            if campaign and campaign.destination
            else None
        )
        if destination_url:
            parts = urlsplit(destination_url)
            query = dict(parse_qsl(parts.query, keep_blank_values=True))
            query.update({"ref": tracking_code, **utm})
            dest = urlunsplit(
                (
                    parts.scheme,
                    parts.netloc,
                    parts.path,
                    urlencode(query),
                    parts.fragment,
                )
            )
        else:
            dest_qs = urlencode({"ref": tracking_code, **utm})
            dest = f"/l/{creative.campaign_id}?{dest_qs}"
    return RedirectResponse(url=dest, status_code=302)


@app.post("/api/campaigns/{campaign_id}/leads")
def submit_lead(campaign_id: str, payload: LeadSubmitRequest, request: Request) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")

        creative = None
        if payload.tracking_code:
            creative = (
                session.query(CreativeRow)
                .filter(
                    CreativeRow.tracking_code == payload.tracking_code,
                    CreativeRow.campaign_id == campaign_id,
                )
                .first()
            )
        if not creative:
            creative = (
                session.query(CreativeRow)
                .filter(CreativeRow.campaign_id == campaign_id)
                .first()
            )
        if not creative:
            raise HTTPException(status_code=400, detail="No creatives found for campaign")

        session.add(
            TrackingEventRow(
                campaign_id=campaign_id,
                creative_id=creative.id,
                tracking_code=creative.tracking_code,
                channel=creative.channel,
                event_type=payload.intent,
                utm_params_json=creative.utm_params_json,
                lead_name=payload.lead_name.strip(),
                lead_contact=payload.lead_contact.strip(),
                notes=payload.notes.strip(),
                user_agent=request.headers.get("user-agent", "")[:240],
                created_at=utc_now_dt(),
            )
        )
        channel_name = creative.channel

    return {"recorded": True, "intent": payload.intent, "channel": channel_name}


@app.post("/api/webhooks/commerce/orders")
async def receive_commerce_order_event(request: Request) -> dict[str, object]:
    raw_body = await request.body()
    if len(raw_body) > 65536:
        raise HTTPException(status_code=413, detail="Webhook payload is too large.")

    signature = request.headers.get("X-Commerce-Signature", "")
    try:
        verify_commerce_webhook_signature(raw_body, signature)
        event = CommerceOrderEventRequest.model_validate_json(raw_body)
        return ingest_commerce_order_event(
            event,
            raw_body=raw_body,
            signature=signature,
        )
    except CommerceWebhookError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid commerce order event payload.") from exc


@app.get("/l/{campaign_id}", response_class=HTMLResponse)
def render_landing_page(campaign_id: str, ref: str = "") -> HTMLResponse:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            return HTMLResponse("<h1>Campaign Offer Not Found</h1>", status_code=404)
        strategy = json_loads(camp.strategy_json, {})
        core_offer = strategy.get("core_offer") or f"Launch Offer: {camp.product_name}"
        price_str = format_currency(camp.selling_price, camp.currency)
        ref_safe = html.escape(ref)
        prod_safe = html.escape(camp.product_name)
        desc_safe = html.escape(camp.product_description)
        loc_safe = html.escape(camp.target_location)
        offer_safe = html.escape(core_offer)

    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{prod_safe} — Launch Offer</title>
  <style>
    body {{ margin:0; font-family:Inter,system-ui,-apple-system,sans-serif; background:#0b1120; color:#f8fafc; min-height:100vh; display:flex; align-items:center; justify-content:center; padding:24px; }}
    .card {{ max-width:560px; width:100%; background:#111827; border:1px solid #1e293b; border-radius:20px; padding:32px; box-shadow:0 24px 60px rgba(0,0,0,0.45); }}
    .badge {{ display:inline-block; background:#1d4ed8; color:#dbeafe; font-size:12px; font-weight:700; letter-spacing:.08em; text-transform:uppercase; padding:6px 12px; border-radius:999px; }}
    h1 {{ margin:14px 0 10px; font-size:30px; line-height:1.2; }}
    .price {{ display:inline-block; background:#facc15; color:#0f172a; font-weight:800; font-size:18px; padding:6px 14px; border-radius:10px; margin-bottom:16px; }}
    p {{ color:#cbd5e1; line-height:1.6; font-size:15px; }}
    label {{ display:block; font-size:13px; color:#94a3b8; margin:14px 0 6px; font-weight:600; }}
    input, textarea {{ width:100%; box-sizing:border-box; padding:11px 13px; border-radius:10px; border:1px solid #334155; background:#0f172a; color:#f8fafc; font-size:14px; }}
    .actions {{ display:flex; gap:10px; margin-top:18px; flex-wrap:wrap; }}
    button {{ flex:1; min-width:170px; padding:13px 18px; border:0; border-radius:10px; font-weight:700; font-size:14px; cursor:pointer; }}
    .btn-primary {{ background:#2563eb; color:#fff; }}
    .btn-buy {{ background:#10b981; color:#052e16; }}
    .status {{ margin-top:16px; padding:12px 14px; border-radius:10px; display:none; font-size:14px; }}
    .status.ok {{ display:block; background:#064e3b; color:#a7f3d0; border:1px solid #10b981; }}
    .ref {{ margin-top:14px; font-size:12px; color:#64748b; }}
  </style>
</head>
<body>
  <div class="card">
    <span class="badge">Launch Offer • {loc_safe}</span>
    <h1>{prod_safe}</h1>
    <div class="price">{price_str}</div>
    <p><strong>{offer_safe}</strong></p>
    <p>{desc_safe}</p>
    <form id="leadForm">
      <label>Your Name</label>
      <input id="leadName" required placeholder="e.g. Aarav Sharma" />
      <label>Email or Mobile</label>
      <input id="leadContact" required placeholder="e.g. aarav@example.com or +91 98..." />
      <label>Note (optional)</label>
      <textarea id="leadNotes" rows="2" placeholder="Questions or quantity needed"></textarea>
      <div class="actions">
        <button type="button" class="btn-primary" onclick="submitInterest()">I'm Interested</button>
      </div>
      <p class="ref">This form records interest only. Purchases are counted only after a verified paid-order event arrives from the commerce webhook.</p>
      <div id="statusBox" class="status"></div>
    </form>
    <div class="ref">Tracking Ref: {ref_safe or 'direct'} • <a href="/" style="color:#60a5fa;">Back to Marketing Dashboard</a></div>
  </div>
  <script>
    async function submitInterest() {{
      const name = document.getElementById('leadName').value.trim();
      const contact = document.getElementById('leadContact').value.trim();
      const notes = document.getElementById('leadNotes').value.trim();
      if (!name || !contact) {{
        alert('Please enter your name and email or phone.');
        return;
      }}
      const res = await fetch('/api/campaigns/{campaign_id}/leads', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json' }},
        body: JSON.stringify({{
          tracking_code: '{ref_safe}',
          lead_name: name,
          lead_contact: contact,
          notes: notes
        }})
      }});
      const box = document.getElementById('statusBox');
      if (res.ok) {{
        box.className = 'status ok';
        box.textContent = 'Interest recorded. This is not a purchase; verified orders arrive from the commerce webhook.';
      }} else {{
        alert('Could not submit right now.');
      }}
    }}
  </script>
</body>
</html>"""
    return HTMLResponse(page)
