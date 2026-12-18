from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.config as cfg
import app.db as db_mod
from app.main import app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    test_db = tmp_path / "test_marketing_v2.db"
    db_url = f"sqlite:///{test_db}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(cfg, "DEFAULT_SQLITE_PATH", test_db)
    db_mod._ENGINE_CACHE.clear()
    db_mod._SESSION_FACTORY_CACHE.clear()
    db_mod.init_db(db_url)
    with TestClient(app) as c:
        yield c


def test_langgraph_workflow_approval_tracking_and_feedback_loop(client: TestClient) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["orchestrator"] == "langgraph"

    payload = {
        "name": "HydroPulse Launch",
        "product_name": "HydroPulse Smart Bottle",
        "product_description": "Self-cleaning insulated water bottle with hydration glow reminder.",
        "target_audience_desc": "Urban professionals aged 22-40",
        "target_location": "Bengaluru, Mumbai & Delhi NCR",
        "target_audience_size": 500000,
        "currency": "INR",
        "selling_price": 1999,
        "unit_cost": 650,
        "marketing_budget": 150000,
        "goal_type": "profit",
        "goal_target": 400000,
        "marketing_notes": "Focus on Instagram visuals and SMS urgency.",
        "channels": ["meta_facebook", "meta_instagram", "google_ads", "email", "sms"],
    }

    # 1. Start workflow -> pauses at Human Approval Gate
    res = client.post("/api/campaigns", json=payload)
    assert res.status_code == 200
    data = res.json()
    camp = data["campaign"]
    assert camp["status"] == "awaiting_approval"
    assert camp["target_location"] == "Bengaluru, Mumbai & Delhi NCR"
    assert camp["strategy"]["unit_economics"]["gross_margin_per_unit"] == 1349.0
    assert camp["strategy"]["unit_economics"]["break_even_roas"] is not None

    # Verify creative briefs & UTM params exist on all 10 creatives
    creatives = data["creatives"]
    assert len(creatives) == 10
    fb_creative = next(cr for cr in creatives if cr["channel"] == "meta_facebook")
    assert fb_creative["creative_brief"]["angle"]
    assert fb_creative["utm_params"]["utm_source"] == "facebook"
    assert "utm_campaign=" in fb_creative["tracking_url"]

    # 2. Cannot execute before human approval
    blocked = client.post(
        f"/api/campaigns/{camp['id']}/run",
        json={"mode": "simulate_full", "reach_ratio": 0.74},
    )
    assert blocked.status_code == 409

    # 3. Approve & Launch -> resumes LangGraph Execution + Analytics Agents
    approved = client.post(
        f"/api/campaigns/{camp['id']}/approve",
        json={"approved": True, "feedback_notes": "Looks great, launch!"},
    )
    assert approved.status_code == 200
    app_data = approved.json()
    assert app_data["campaign"]["status"] == "running"
    totals = app_data["analytics"]["totals"]
    assert totals["targeted_audience"] == 500000
    assert totals["reached_audience"] > 0
    assert totals["roas"] > 0
    assert totals["cac"] > 0
    assert len(app_data["recommendations"]) >= 1

    # 4. Trigger real UTM tracking click -> landing page -> lead & purchase
    track_res = client.get(f"/t/{fb_creative['tracking_code']}", follow_redirects=False)
    assert track_res.status_code == 302
    assert "utm_source=facebook" in track_res.headers["location"]

    landing = client.get(f"/l/{camp['id']}?ref={fb_creative['tracking_code']}")
    assert landing.status_code == 200
    assert "Bengaluru, Mumbai &amp; Delhi NCR" in landing.text

    assert client.post(
        f"/api/campaigns/{camp['id']}/leads",
        json={
            "tracking_code": fb_creative["tracking_code"],
            "lead_name": "Aarav",
            "lead_contact": "aarav@example.com",
            "intent": "interested",
        },
    ).status_code == 200

    assert client.post(
        f"/api/campaigns/{camp['id']}/leads",
        json={
            "tracking_code": fb_creative["tracking_code"],
            "lead_name": "Priya",
            "lead_contact": "priya@example.com",
            "intent": "purchase",
        },
    ).status_code == 200

    # 5. Apply Optimization Feedback Loop
    opt_res = client.post(f"/api/campaigns/{camp['id']}/optimize/apply")
    assert opt_res.status_code == 200
    opt_data = opt_res.json()
    assert opt_data["campaign"]["status"] == "optimized"
    assert opt_data["campaign"]["optimization_cycle"] == 1
    assert opt_data["analytics"]["totals"]["live_clicks"] == 1
    assert opt_data["analytics"]["totals"]["live_interested"] == 1
    assert opt_data["analytics"]["totals"]["live_purchases"] == 1

    # 6. Refine & Delete
    ref_res = client.post(
        f"/api/campaigns/{camp['id']}/refine",
        json={"instruction": "Target Pune too with 10% early-bird bonus"},
    )
    assert ref_res.status_code == 200
    assert ref_res.json()["campaign"]["status"] == "awaiting_approval"

    assert client.delete(f"/api/campaigns/{camp['id']}").status_code == 200


def test_settings_and_revenue_goal_mode(client: TestClient) -> None:
    upd = client.post(
        "/api/settings",
        json={
            "gemini_api_key": "test-key-9876",
            "meta_access_token": "eaa-test",
            "meta_ad_account_id": "act_999",
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["gemini_configured"] is True
    assert body["meta_configured"] is True

    res = client.post(
        "/api/campaigns",
        json={
            "name": "Revenue Goal Test",
            "product_name": "Desk Lamp",
            "product_description": "LED architect desk lamp with dimmer.",
            "target_location": "United States",
            "target_audience_size": 100000,
            "currency": "USD",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "goal_type": "revenue",
            "goal_target": 40000,
            "channels": ["google_ads", "email"],
        },
    )
    assert res.status_code == 200
    ue = res.json()["campaign"]["strategy"]["unit_economics"]
    assert ue["goal_type"] == "revenue"
    assert ue["target_units_for_goal"] == 500
