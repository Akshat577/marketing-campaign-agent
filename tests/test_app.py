from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.config as cfg
import app.db as db_mod
from app.main import app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    test_db = tmp_path / "test_marketing.db"
    monkeypatch.setattr(cfg, "DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "DB_PATH", test_db)
    db_mod.init_db(test_db)
    with TestClient(app) as c:
        yield c


def test_full_campaign_lifecycle_and_real_tracking(client: TestClient) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    payload = {
        "name": "HydroPulse Launch",
        "product_name": "HydroPulse Smart Bottle",
        "product_description": "Self-cleaning insulated water bottle with hydration glow reminder.",
        "target_audience_desc": "Urban professionals aged 22-40",
        "target_audience_size": 500000,
        "currency": "INR",
        "selling_price": 1999,
        "unit_cost": 650,
        "marketing_budget": 150000,
        "profit_goal": 400000,
        "marketing_notes": "Focus on Instagram visuals and SMS urgency.",
        "channels": ["meta_facebook", "meta_instagram", "google_ads", "email", "sms"],
    }
    res = client.post("/api/campaigns", json=payload)
    assert res.status_code == 200
    data = res.json()

    camp = data["campaign"]
    assert camp["target_audience_size"] == 500000
    assert camp["strategy"]["unit_economics"]["gross_margin_per_unit"] == 1349.0

    creatives = data["creatives"]
    channels_seen = {cr["channel"] for cr in creatives}
    assert channels_seen == {"meta_facebook", "meta_instagram", "google_ads", "email", "sms"}
    assert len(creatives) == 10

    fb_creative = next(cr for cr in creatives if cr["channel"] == "meta_facebook")
    svg_res = client.get(f"/api/creatives/{fb_creative['id']}/svg")
    assert svg_res.status_code == 200
    assert "<svg" in svg_res.text

    # Trigger a real tracking link click (no redirect follow to check 302)
    track_res = client.get(f"/t/{fb_creative['tracking_code']}", follow_redirects=False)
    assert track_res.status_code == 302
    assert f"/l/{camp['id']}" in track_res.headers["location"]

    # Visit landing page
    landing = client.get(f"/l/{camp['id']}?ref={fb_creative['tracking_code']}")
    assert landing.status_code == 200
    assert "HydroPulse Smart Bottle" in landing.text

    # Submit real interested lead and purchase
    lead_res = client.post(
        f"/api/campaigns/{camp['id']}/leads",
        json={
            "tracking_code": fb_creative["tracking_code"],
            "lead_name": "Aarav",
            "lead_contact": "aarav@example.com",
            "intent": "interested",
        },
    )
    assert lead_res.status_code == 200

    buy_res = client.post(
        f"/api/campaigns/{camp['id']}/leads",
        json={
            "tracking_code": fb_creative["tracking_code"],
            "lead_name": "Priya",
            "lead_contact": "priya@example.com",
            "intent": "purchase",
        },
    )
    assert buy_res.status_code == 200

    # Run campaign simulation
    run_res = client.post(
        f"/api/campaigns/{camp['id']}/run",
        json={"mode": "simulate_full", "reach_ratio": 0.74},
    )
    assert run_res.status_code == 200
    totals = run_res.json()["analytics"]["totals"]
    assert totals["targeted_audience"] == 500000
    assert totals["reached_audience"] > 0
    assert totals["interested_audience"] > 0
    assert totals["live_clicks"] == 1
    assert totals["live_interested"] == 1
    assert totals["live_purchases"] == 1

    # Refine campaign with agent
    refine_res = client.post(
        f"/api/campaigns/{camp['id']}/refine",
        json={"instruction": "Offer 15% launch discount for early buyers"},
    )
    assert refine_res.status_code == 200
    assert len(refine_res.json()["agent_messages"]) >= 2

    # Reset and delete
    reset_res = client.post(f"/api/campaigns/{camp['id']}/reset")
    assert reset_res.status_code == 200
    assert reset_res.json()["analytics"]["totals"]["reached_audience"] == 0

    del_res = client.delete(f"/api/campaigns/{camp['id']}")
    assert del_res.status_code == 200


def test_settings_and_zero_margin_guard(client: TestClient) -> None:
    upd = client.post(
        "/api/settings",
        json={
            "gemini_api_key": "test-key-1234",
            "smtp_host": "smtp.gmail.com",
            "smtp_port": 587,
            "smtp_username": "demo@gmail.com",
            "smtp_password": "app-password",
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["gemini_configured"] is True
    assert body["gemini_key_masked"] == "...1234"
    assert body["smtp_configured"] is True

    res = client.post(
        "/api/campaigns",
        json={
            "name": "Break-even Guard Test",
            "product_name": "Sample Kit",
            "product_description": "Testing non-positive margin handling.",
            "target_audience_size": 10000,
            "currency": "USD",
            "selling_price": 20,
            "unit_cost": 25,
            "marketing_budget": 1000,
            "profit_goal": 500,
            "channels": ["email", "sms"],
        },
    )
    assert res.status_code == 200
    ue = res.json()["campaign"]["strategy"]["unit_economics"]
    assert ue["is_unit_viable"] is False
    assert ue["break_even_units"] is None
    assert ue["target_units_for_profit_goal"] is None

