from __future__ import annotations

import html
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from app.agent.analytics import (
    apply_optimization_recommendations,
    compute_campaign_analytics,
    run_analytics_feedback_audit,
)
from app.agent.llm import resolve_gemini_key
from app.agent.planner import format_currency
from app.agent.runner import reset_campaign_metrics, run_campaign_simulation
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
    SmsProviderAdapter,
    resolve_provider_settings,
)
from app.models import (
    ALL_CHANNELS,
    CHANNEL_LABELS,
    AgentRefineRequest,
    ApprovalRequest,
    CampaignCreateRequest,
    LeadSubmitRequest,
    RunCampaignRequest,
    SendEmailRequest,
    SettingsUpdateRequest,
)
from app.orm_models import (
    AgentLogRow,
    CampaignRow,
    CreativeRow,
    OptimizationRecommendationRow,
    SettingRow,
    TrackingEventRow,
    utc_now_dt,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


app = FastAPI(
    title="Autonomous Marketing Campaign Agent (LangGraph)",
    version="2.0.0",
    lifespan=lifespan,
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
            "target_audience_size": camp.target_audience_size,
            "currency": camp.currency,
            "selling_price": camp.selling_price,
            "unit_cost": camp.unit_cost,
            "marketing_budget": camp.marketing_budget,
            "goal_type": camp.goal_type,
            "goal_target": camp.goal_target,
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
                "event_type": r.event_type,
                "utm_params": json_loads(r.utm_params_json, {}),
                "lead_name": r.lead_name,
                "lead_contact": r.lead_contact,
                "notes": r.notes,
                "created_at": r.created_at.isoformat(),
            }
            for r in events_rows
        ]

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
        "google_ads_configured": GoogleAdsAdapter(cfg).is_live_configured,
        "google_ads_customer_id": cfg.get("google_ads_customer_id", ""),
        "email_configured": EmailProviderAdapter(cfg).is_live_configured,
        "smtp_host": cfg.get("smtp_host", ""),
        "smtp_port": int(cfg.get("smtp_port", "587") or "587"),
        "smtp_username": cfg.get("smtp_username", ""),
        "smtp_from_email": cfg.get("smtp_from_email", ""),
        "sms_configured": SmsProviderAdapter(cfg).is_live_configured,
        "twilio_from_number": cfg.get("twilio_from_number", ""),
    }


@app.post("/api/settings")
def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
    now = utc_now_dt()
    data = payload.model_dump()
    with db_session() as session:
        for key, val in data.items():
            if val is not None:
                val_str = str(val).strip()
                row = session.get(SettingRow, key)
                if row:
                    row.value = val_str
                    row.updated_at = now
                else:
                    session.add(SettingRow(key=key, value=val_str, updated_at=now))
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


@app.get("/api/campaigns/{campaign_id}")
def get_campaign(campaign_id: str, request: Request) -> dict[str, Any]:
    return _serialize_campaign_detail(campaign_id, request)


@app.delete("/api/campaigns/{campaign_id}")
def delete_campaign(campaign_id: str) -> dict[str, Any]:
    with db_session() as session:
        camp = session.get(CampaignRow, campaign_id)
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")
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
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to send email: {exc}")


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
        <button type="button" class="btn-primary" onclick="submitIntent('interested')">I'm Interested</button>
        <button type="button" class="btn-buy" onclick="submitIntent('purchase')">Buy Now ({price_str})</button>
      </div>
      <div id="statusBox" class="status"></div>
    </form>
    <div class="ref">Tracking Ref: {ref_safe or 'direct'} • <a href="/" style="color:#60a5fa;">Back to Marketing Dashboard</a></div>
  </div>
  <script>
    async function submitIntent(intent) {{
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
          notes: notes,
          intent: intent
        }})
      }});
      const box = document.getElementById('statusBox');
      if (res.ok) {{
        box.className = 'status ok';
        box.textContent = intent === 'purchase'
          ? 'Purchase conversion logged! Check Analytics to see live ROAS, CAC & Profit update.'
          : 'Interest recorded! Check Analytics to see this live lead.';
      }} else {{
        alert('Could not submit right now.');
      }}
    }}
  </script>
</body>
</html>"""
    return HTMLResponse(page)
