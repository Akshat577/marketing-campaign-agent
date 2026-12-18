from __future__ import annotations

import html
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from app.agent.creatives import generate_creatives_for_campaign
from app.agent.llm import generate_json_with_gemini, resolve_gemini_key
from app.agent.planner import build_campaign_strategy, format_currency
from app.agent.runner import (
    compute_campaign_analytics,
    reset_campaign_metrics,
    resolve_smtp_settings,
    run_campaign_simulation,
    send_real_email,
)
from app.db import db_session, init_db, json_loads, utc_now
from app.models import (
    ALL_CHANNELS,
    CHANNEL_LABELS,
    AgentRefineRequest,
    CampaignCreateRequest,
    LeadSubmitRequest,
    RunCampaignRequest,
    SendEmailRequest,
    SettingsUpdateRequest,
)

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    init_db()
    yield


app = FastAPI(
    title="Autonomous Marketing Campaign Agent",
    version="1.0.0",
    lifespan=lifespan,
)


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _base_url(request: Request) -> str:
    return str(request.base_url).rstrip("/")


def _tracking_url(request: Request, tracking_code: str, channel: str, campaign_id: str) -> str:
    return (
        f"{_base_url(request)}/t/{tracking_code}"
        f"?utm_source={channel}&utm_medium=campaign&utm_campaign={campaign_id[:8]}"
    )


def _save_creatives(conn: Any, campaign_id: str, creatives: list[dict[str, Any]]) -> None:
    now = utc_now()
    for item in creatives:
        creative_id = f"cr_{uuid.uuid4().hex[:10]}"
        conn.execute(
            """
            INSERT INTO creatives (
                id, campaign_id, channel, variant_name, headline, body_text,
                cta_text, metadata_json, svg_markup, tracking_code, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                creative_id,
                campaign_id,
                item["channel"],
                item["variant_name"],
                item["headline"],
                item["body_text"],
                item["cta_text"],
                json.dumps(item.get("metadata") or {}),
                item.get("svg_markup") or "",
                item["tracking_code"],
                now,
            ),
        )


def _init_channel_metrics(conn: Any, campaign_id: str, strategy: dict[str, Any]) -> None:
    now = utc_now()
    for item in strategy.get("channel_plan", []):
        conn.execute(
            """
            INSERT INTO channel_metrics (
                campaign_id, channel, targeted_audience, reached_audience,
                impressions, simulated_clicks, simulated_interested,
                simulated_conversions, spend, updated_at
            ) VALUES (?, ?, ?, 0, 0, 0, 0, 0, 0.0, ?)
            ON CONFLICT(campaign_id, channel) DO UPDATE SET
                targeted_audience = excluded.targeted_audience,
                updated_at = excluded.updated_at
            """,
            (campaign_id, item["channel"], int(item["targeted_audience"]), now),
        )


def _serialize_campaign_detail(campaign_id: str, request: Request) -> dict[str, Any]:
    with db_session() as conn:
        camp = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")

        creatives_rows = conn.execute(
            "SELECT * FROM creatives WHERE campaign_id = ? ORDER BY created_at ASC",
            (campaign_id,),
        ).fetchall()

        events_rows = conn.execute(
            """
            SELECT * FROM tracking_events
            WHERE campaign_id = ?
            ORDER BY id DESC
            LIMIT 50
            """,
            (campaign_id,),
        ).fetchall()

        messages_rows = conn.execute(
            """
            SELECT * FROM agent_messages
            WHERE campaign_id = ?
            ORDER BY id ASC
            """,
            (campaign_id,),
        ).fetchall()

    creatives = []
    for row in creatives_rows:
        t_url = _tracking_url(request, row["tracking_code"], row["channel"], campaign_id)
        meta = json_loads(row["metadata_json"], {})
        body_rendered = row["body_text"].replace("{{TRACKING_URL}}", t_url)
        if meta.get("email_html"):
            meta["email_html_rendered"] = meta["email_html"].replace("{{TRACKING_URL}}", t_url)
        creatives.append(
            {
                "id": row["id"],
                "channel": row["channel"],
                "channel_label": CHANNEL_LABELS.get(row["channel"], row["channel"]),
                "variant_name": row["variant_name"],
                "headline": row["headline"],
                "body_text": body_rendered,
                "cta_text": row["cta_text"],
                "metadata": meta,
                "has_svg": bool(row["svg_markup"]),
                "svg_markup": row["svg_markup"],
                "tracking_code": row["tracking_code"],
                "tracking_url": t_url,
                "created_at": row["created_at"],
            }
        )

    analytics = compute_campaign_analytics(campaign_id)
    return {
        "campaign": {
            "id": camp["id"],
            "name": camp["name"],
            "product_name": camp["product_name"],
            "product_description": camp["product_description"],
            "target_audience_desc": camp["target_audience_desc"],
            "target_audience_size": camp["target_audience_size"],
            "currency": camp["currency"],
            "selling_price": camp["selling_price"],
            "unit_cost": camp["unit_cost"],
            "marketing_budget": camp["marketing_budget"],
            "profit_goal": camp["profit_goal"],
            "marketing_notes": camp["marketing_notes"],
            "channels": json_loads(camp["channels_json"], list(ALL_CHANNELS)),
            "strategy": json_loads(camp["strategy_json"], {}),
            "status": camp["status"],
            "created_at": camp["created_at"],
            "updated_at": camp["updated_at"],
            "landing_url": f"{_base_url(request)}/l/{camp['id']}",
        },
        "creatives": creatives,
        "analytics": analytics,
        "tracking_events": [dict(r) for r in events_rows],
        "agent_messages": [dict(r) for r in messages_rows],
    }


@app.get("/", response_class=HTMLResponse)
def serve_home() -> HTMLResponse:
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>Marketing Agent UI missing</h1>", status_code=404)
    return HTMLResponse(index_path.read_text(encoding="utf-8"))


@app.get("/api/health")
def health_check() -> dict[str, Any]:
    smtp_cfg = resolve_smtp_settings()
    return {
        "status": "ok",
        "gemini_configured": bool(resolve_gemini_key()),
        "smtp_configured": smtp_cfg["configured"],
    }


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    smtp_cfg = resolve_smtp_settings()
    gemini_key = resolve_gemini_key()
    return {
        "gemini_configured": bool(gemini_key),
        "gemini_key_masked": f"...{gemini_key[-4:]}" if len(gemini_key) >= 4 else "",
        "smtp_host": smtp_cfg["host"],
        "smtp_port": smtp_cfg["port"],
        "smtp_username": smtp_cfg["username"],
        "smtp_from_email": smtp_cfg["from_email"],
        "smtp_configured": smtp_cfg["configured"],
    }


@app.post("/api/settings")
def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
    now = utc_now()
    updates = {
        "gemini_api_key": payload.gemini_api_key,
        "smtp_host": payload.smtp_host,
        "smtp_port": str(payload.smtp_port) if payload.smtp_port is not None else None,
        "smtp_username": payload.smtp_username,
        "smtp_password": payload.smtp_password,
        "smtp_from_email": payload.smtp_from_email,
    }
    with db_session() as conn:
        for key, val in updates.items():
            if val is not None:
                conn.execute(
                    """
                    INSERT INTO settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (key, val.strip(), now),
                )
    return get_settings()


@app.get("/api/campaigns")
def list_campaigns() -> dict[str, Any]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM campaigns ORDER BY created_at DESC"
        ).fetchall()

    items = []
    for row in rows:
        analytics = compute_campaign_analytics(row["id"])
        items.append(
            {
                "id": row["id"],
                "name": row["name"],
                "product_name": row["product_name"],
                "currency": row["currency"],
                "selling_price": row["selling_price"],
                "target_audience_size": row["target_audience_size"],
                "marketing_budget": row["marketing_budget"],
                "status": row["status"],
                "created_at": row["created_at"],
                "totals": analytics["totals"],
            }
        )
    return {"campaigns": items}


@app.post("/api/campaigns")
def create_campaign(payload: CampaignCreateRequest, request: Request) -> dict[str, Any]:
    campaign_id = f"cmp_{uuid.uuid4().hex[:10]}"
    strategy = build_campaign_strategy(payload)
    creatives = generate_creatives_for_campaign(payload, strategy)
    now = utc_now()

    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO campaigns (
                id, name, product_name, product_description, target_audience_desc,
                target_audience_size, currency, selling_price, unit_cost,
                marketing_budget, profit_goal, marketing_notes, channels_json,
                strategy_json, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'planned', ?, ?)
            """,
            (
                campaign_id,
                payload.name,
                payload.product_name,
                payload.product_description,
                payload.target_audience_desc,
                payload.target_audience_size,
                payload.currency,
                payload.selling_price,
                payload.unit_cost,
                payload.marketing_budget,
                payload.profit_goal,
                payload.marketing_notes,
                json.dumps(payload.channels),
                json.dumps(strategy),
                now,
                now,
            ),
        )
        _save_creatives(conn, campaign_id, creatives)
        _init_channel_metrics(conn, campaign_id, strategy)

        proj = strategy["projections"]
        intro_msg = (
            f"Campaign plan ready for **{payload.product_name}** targeting **{payload.target_audience_size:,}** people "
            f"across {len(payload.channels)} channels. Generated {len(creatives)} creatives with live tracking links. "
            f"Projected reach: **{proj['projected_reached']:,}**, projected interested leads: **{proj['projected_interested']:,}**, "
            f"projected net profit: **{format_currency(proj['projected_net_profit'], payload.currency)}**."
        )
        conn.execute(
            "INSERT INTO agent_messages (campaign_id, role, content, created_at) VALUES (?, 'agent', ?, ?)",
            (campaign_id, intro_msg, now),
        )

    return _serialize_campaign_detail(campaign_id, request)


@app.get("/api/campaigns/{campaign_id}")
def get_campaign(campaign_id: str, request: Request) -> dict[str, Any]:
    return _serialize_campaign_detail(campaign_id, request)


@app.delete("/api/campaigns/{campaign_id}")
def delete_campaign(campaign_id: str) -> dict[str, Any]:
    with db_session() as conn:
        cur = conn.execute("DELETE FROM campaigns WHERE id = ?", (campaign_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Campaign not found")
    return {"deleted": True, "campaign_id": campaign_id}


@app.post("/api/campaigns/{campaign_id}/refine")
def refine_campaign(
    campaign_id: str,
    payload: AgentRefineRequest,
    request: Request,
) -> dict[str, Any]:
    with db_session() as conn:
        camp = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")

    merged_notes = (
        f"{camp['marketing_notes']}\nRefinement request: {payload.instruction}".strip()
    )
    req_model = CampaignCreateRequest(
        name=camp["name"],
        product_name=camp["product_name"],
        product_description=camp["product_description"],
        target_audience_desc=camp["target_audience_desc"],
        target_audience_size=camp["target_audience_size"],
        currency=camp["currency"],
        selling_price=camp["selling_price"],
        unit_cost=camp["unit_cost"],
        marketing_budget=camp["marketing_budget"],
        profit_goal=camp["profit_goal"],
        marketing_notes=merged_notes,
        channels=json_loads(camp["channels_json"], list(ALL_CHANNELS)),
    )

    new_strategy = build_campaign_strategy(req_model)
    new_creatives = generate_creatives_for_campaign(req_model, new_strategy)
    now = utc_now()

    ai_reply = generate_json_with_gemini(
        f"Summarize in 2 concise sentences how you updated the campaign strategy and creatives for {camp['product_name']} based on: '{payload.instruction}'. Return JSON {{\"reply\": \"...\"}}.",
        "You are a concise AI Marketing Agent.",
    )
    reply_text = (
        str(ai_reply.get("reply"))
        if ai_reply and ai_reply.get("reply")
        else (
            f"Updated strategy & regenerated {len(new_creatives)} channel creatives incorporating: "
            f"\"{payload.instruction}\". All tracking links have been refreshed."
        )
    )

    with db_session() as conn:
        conn.execute(
            """
            UPDATE campaigns
            SET marketing_notes = ?, strategy_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (merged_notes, json.dumps(new_strategy), now, campaign_id),
        )
        conn.execute("DELETE FROM creatives WHERE campaign_id = ?", (campaign_id,))
        _save_creatives(conn, campaign_id, new_creatives)
        _init_channel_metrics(conn, campaign_id, new_strategy)
        conn.execute(
            "INSERT INTO agent_messages (campaign_id, role, content, created_at) VALUES (?, 'user', ?, ?)",
            (campaign_id, payload.instruction, now),
        )
        conn.execute(
            "INSERT INTO agent_messages (campaign_id, role, content, created_at) VALUES (?, 'agent', ?, ?)",
            (campaign_id, reply_text, now),
        )

    return _serialize_campaign_detail(campaign_id, request)


@app.post("/api/campaigns/{campaign_id}/run")
def run_campaign(
    campaign_id: str,
    payload: RunCampaignRequest,
    request: Request,
) -> dict[str, Any]:
    try:
        analytics = run_campaign_simulation(
            campaign_id, mode=payload.mode, reach_ratio=payload.reach_ratio
        )
    except ValueError:
        raise HTTPException(status_code=404, detail="Campaign not found")

    totals = analytics["totals"]
    now = utc_now()
    with db_session() as conn:
        camp = conn.execute(
            "SELECT currency FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        currency = camp["currency"] if camp else "INR"
        summary = (
            f"Campaign execution update ({payload.mode}): Targeted **{totals['targeted_audience']:,}** audience, "
            f"reached **{totals['reached_audience']:,}** ({totals['reach_pct']}%), "
            f"**{totals['interested_audience']:,}** showed interest, "
            f"generating **{totals['conversions']:,}** conversions and "
            f"**{format_currency(totals['net_profit'], currency)}** net profit."
        )
        conn.execute(
            "INSERT INTO agent_messages (campaign_id, role, content, created_at) VALUES (?, 'agent', ?, ?)",
            (campaign_id, summary, now),
        )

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
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM creatives WHERE id = ? AND campaign_id = ? AND channel = 'email'",
            (payload.creative_id, campaign_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Email creative not found")

    t_url = _tracking_url(request, row["tracking_code"], "email", campaign_id)
    meta = json_loads(row["metadata_json"], {})
    html_body = (meta.get("email_html") or row["body_text"]).replace("{{TRACKING_URL}}", t_url)
    plain_body = row["body_text"].replace("{{TRACKING_URL}}", t_url) + f"\n\nOpen link: {t_url}"
    subject = meta.get("subject") or row["headline"]

    try:
        result = send_real_email(
            recipient_email=payload.recipient_email,
            subject=subject,
            html_body=html_body,
            plain_body=plain_body,
        )
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to send email: {exc}")


@app.get("/api/creatives/{creative_id}/svg")
def download_creative_svg(creative_id: str) -> Response:
    with db_session() as conn:
        row = conn.execute(
            "SELECT svg_markup, variant_name FROM creatives WHERE id = ?",
            (creative_id,),
        ).fetchone()
        if not row or not row["svg_markup"]:
            raise HTTPException(status_code=404, detail="SVG creative not found")
    return Response(
        content=row["svg_markup"],
        media_type="image/svg+xml",
        headers={"Content-Disposition": f'inline; filename="{creative_id}.svg"'},
    )


@app.get("/t/{tracking_code}")
def track_link_click(tracking_code: str, request: Request) -> RedirectResponse:
    with db_session() as conn:
        creative = conn.execute(
            "SELECT id, campaign_id, channel FROM creatives WHERE tracking_code = ?",
            (tracking_code,),
        ).fetchone()
        if not creative:
            raise HTTPException(status_code=404, detail="Tracking link not found")

        conn.execute(
            """
            INSERT INTO tracking_events (
                campaign_id, creative_id, tracking_code, channel, event_type,
                user_agent, created_at
            ) VALUES (?, ?, ?, ?, 'click', ?, ?)
            """,
            (
                creative["campaign_id"],
                creative["id"],
                tracking_code,
                creative["channel"],
                request.headers.get("user-agent", "")[:240],
                utc_now(),
            ),
        )
        dest = f"/l/{creative['campaign_id']}?ref={tracking_code}"
    return RedirectResponse(url=dest, status_code=302)


@app.post("/api/campaigns/{campaign_id}/leads")
def submit_lead(campaign_id: str, payload: LeadSubmitRequest, request: Request) -> dict[str, Any]:
    with db_session() as conn:
        camp = conn.execute(
            "SELECT id FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not camp:
            raise HTTPException(status_code=404, detail="Campaign not found")

        creative = None
        if payload.tracking_code:
            creative = conn.execute(
                "SELECT id, channel, tracking_code FROM creatives WHERE tracking_code = ? AND campaign_id = ?",
                (payload.tracking_code, campaign_id),
            ).fetchone()
        if not creative:
            creative = conn.execute(
                "SELECT id, channel, tracking_code FROM creatives WHERE campaign_id = ? LIMIT 1",
                (campaign_id,),
            ).fetchone()

        if not creative:
            raise HTTPException(status_code=400, detail="No creatives found for campaign")

        conn.execute(
            """
            INSERT INTO tracking_events (
                campaign_id, creative_id, tracking_code, channel, event_type,
                lead_name, lead_contact, notes, user_agent, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                campaign_id,
                creative["id"],
                creative["tracking_code"],
                creative["channel"],
                payload.intent,
                payload.lead_name.strip(),
                payload.lead_contact.strip(),
                payload.notes.strip(),
                request.headers.get("user-agent", "")[:240],
                utc_now(),
            ),
        )

    return {"recorded": True, "intent": payload.intent, "channel": creative["channel"]}


@app.get("/l/{campaign_id}", response_class=HTMLResponse)
def render_landing_page(campaign_id: str, ref: str = "") -> HTMLResponse:
    with db_session() as conn:
        camp = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not camp:
            return HTMLResponse("<h1>Campaign Offer Not Found</h1>", status_code=404)

    strategy = json_loads(camp["strategy_json"], {})
    core_offer = strategy.get("core_offer") or f"Launch Offer: {camp['product_name']}"
    price_str = format_currency(camp["selling_price"], camp["currency"])
    ref_safe = html.escape(ref)
    prod_safe = html.escape(camp["product_name"])
    desc_safe = html.escape(camp["product_description"])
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
    <span class="badge">Official Campaign Landing Page</span>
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
          ? 'Purchase conversion logged! Check the Campaign Analytics tab to see live ROI update.'
          : 'Interest recorded! Check the Campaign Analytics tab to see this live lead.';
      }} else {{
        alert('Could not submit right now.');
      }}
    }}
  </script>
</body>
</html>"""
    return HTMLResponse(page)
