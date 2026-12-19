from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.fernet import Fernet
from httpx import Response
from fastapi.testclient import TestClient
from PIL import Image

import app.agent.analytics as analytics_mod
import app.agent.creatives as creatives_mod
import app.agent.llm as llm_mod
import app.agent.planner as planner_mod
import app.agent.runner as runner_mod
import app.config as cfg
import app.db as db_mod
import app.agent.campaign_intake as intake_mod
import app.integrations.messaging as messaging_mod
import app.integrations.performance as performance_mod
import app.integrations.publishing as publishing_mod
import app.main as main_mod
from app.db import db_session
from app.main import app
from app.integrations.providers import ProviderDispatchError, ProviderLaunchResult
from app.integrations.providers import PlatformMetrics
from app.orm_models import (
    CampaignContactRow,
    CampaignMessageRow,
    CampaignRow,
    ChannelExecutionRow,
    CommerceOrderEventRow,
    SettingRow,
)
from app.security import validate_security_configuration


@pytest.mark.parametrize(
    ("database_url", "expected_url"),
    [
        (
            "postgres://user:password@db.example/marketing_agent",
            "postgresql+psycopg://user:password@db.example/marketing_agent",
        ),
        (
            "postgresql://user:password@db.example/marketing_agent",
            "postgresql+psycopg://user:password@db.example/marketing_agent",
        ),
        (
            "postgresql+psycopg://user:password@db.example/marketing_agent",
            "postgresql+psycopg://user:password@db.example/marketing_agent",
        ),
    ],
)
def test_get_database_url_uses_installed_postgres_driver(
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
    expected_url: str,
) -> None:
    monkeypatch.setenv("DATABASE_URL", database_url)

    assert cfg.get_database_url() == expected_url


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    test_db = tmp_path / "test_marketing_v2.db"
    db_url = f"sqlite:///{test_db}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("COMMERCE_WEBHOOK_SECRET", "test-webhook-secret")
    for key in (
        "APP_ENV",
        "APP_AUTH_USERNAME",
        "APP_AUTH_PASSWORD",
        "SECRET_ENCRYPTION_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(cfg, "DEFAULT_SQLITE_PATH", test_db)
    for module in (analytics_mod, creatives_mod, planner_mod):
        monkeypatch.setattr(
            module,
            "generate_json_with_gemini",
            lambda *_args, **_kwargs: None,
        )
    monkeypatch.setattr(
        runner_mod,
        "dispatch_channel_launch",
        lambda *, channel, **_kwargs: ProviderLaunchResult(
            channel=channel,
            provider_name="test provider",
            mode="provider_ready" if channel == "email" else "unavailable",
            external_campaign_id="",
            status="ready_to_send" if channel == "email" else "requires_configuration",
            message="No provider calls in tests.",
        ),
    )
    db_mod._ENGINE_CACHE.clear()
    db_mod._SESSION_FACTORY_CACHE.clear()
    db_mod.init_db(db_url)
    with TestClient(app) as c:
        yield c


def _post_signed_order(
    client: TestClient,
    payload: dict[str, object],
) -> Response:
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(
        b"test-webhook-secret",
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        "/api/webhooks/commerce/orders",
        content=raw_body,
        headers={"X-Commerce-Signature": f"sha256={signature}"},
    )


def test_init_db_migrates_existing_campaign_input_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_campaigns.db"
    db_url = f"sqlite:///{db_path}"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            """
            CREATE TABLE campaigns (
                id VARCHAR(40) PRIMARY KEY,
                name VARCHAR(160),
                product_name VARCHAR(160),
                product_description TEXT,
                target_audience_desc VARCHAR(500),
                target_location VARCHAR(200),
                target_audience_size INTEGER,
                currency VARCHAR(10),
                selling_price FLOAT,
                unit_cost FLOAT,
                marketing_budget FLOAT,
                goal_type VARCHAR(20),
                goal_target FLOAT,
                marketing_notes TEXT,
                channels_json TEXT,
                strategy_json TEXT,
                status VARCHAR(40),
                current_stage VARCHAR(60),
                langgraph_thread_id VARCHAR(80),
                optimization_cycle INTEGER,
                created_at DATETIME,
                updated_at DATETIME
            )
            """
        )
        connection.execute(
            "INSERT INTO campaigns (id, name, created_at) VALUES (?, ?, ?)",
            ("legacy-campaign", "Legacy", "2024-07-12 11:22:33"),
        )

    db_mod.init_db(db_url)

    with sqlite3.connect(db_path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(campaigns)")
        }
        migrated = connection.execute(
            """
            SELECT shipping_cost_per_unit, campaign_duration_days,
                   campaign_start_date, campaign_timezone
            FROM campaigns WHERE id = ?
            """,
            ("legacy-campaign",),
        ).fetchone()

    assert {
        "shipping_cost_per_unit",
        "fulfillment_cost_per_unit",
        "payment_processing_fee_percent",
        "other_variable_cost_per_unit",
        "one_time_campaign_cost",
        "sales_target_units",
        "campaign_duration_days",
        "campaign_start_date",
        "campaign_timezone",
    }.issubset(columns)
    assert migrated == (0.0, 30, "2024-07-12", "Asia/Kolkata")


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
        "shipping_cost_per_unit": 30,
        "fulfillment_cost_per_unit": 20,
        "payment_processing_fee_percent": 2,
        "other_variable_cost_per_unit": 5,
        "one_time_campaign_cost": 2500,
        "marketing_budget": 150000,
        "goal_type": "profit",
        "goal_target": 400000,
        "sales_target_units": 750,
        "campaign_duration_days": 45,
        "campaign_start_date": "2026-03-01",
        "campaign_timezone": "Asia/Kolkata",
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
    assert camp["strategy"]["unit_economics"]["contribution_margin_per_unit"] == 1254.02
    assert camp["sales_target_units"] == 750
    assert camp["campaign_duration_days"] == 45
    assert camp["strategy"]["schedule"]["start_date"] == "2026-03-01"
    assert camp["strategy"]["schedule"]["end_date"] == "2026-04-14"
    assert sum(phase["days"] for phase in camp["strategy"]["launch_phases"]) == 45
    assert camp["strategy"]["unit_economics"]["break_even_roas"] is not None
    initial_plan = camp["strategy"]["channel_plan"]
    assert sum(item["targeted_audience"] for item in initial_plan) == 500000
    assert sum(item["allocated_budget"] for item in initial_plan) == pytest.approx(150000)
    assumptions = camp["strategy"]["projection_assumptions"]
    assert "estimates, not actual platform results" in assumptions["source"]
    assert "not person-level cross-platform deduplication" in assumptions["audience_allocation"]
    assert assumptions["channel_rates"]["meta_facebook"]["click_through_rate"] > 0

    # Verify creative briefs & UTM params exist on all channel variants.
    creatives = data["creatives"]
    assert len(creatives) == 11
    assert len([item for item in creatives if item["channel"] == "sms"]) == 3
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

    # 3. Approval prepares provider drafts but does not publish or simulate results.
    approved = client.post(
        f"/api/campaigns/{camp['id']}/approve",
        json={"approved": True, "feedback_notes": "Looks great, launch!"},
    )
    assert approved.status_code == 200
    app_data = approved.json()
    assert app_data["campaign"]["status"] == "approved_pending_publish"
    assert app_data["analytics"]["reporting"]["basis"] == "provider_setup"
    assert app_data["analytics"]["totals"]["reached_audience"] is None
    assert app_data["analytics"]["totals"]["roas"] is None
    assert all(
        channel["execution_mode"] != "live_api"
        for channel in app_data["analytics"]["channels"]
    )

    # Repeating the approval request does not re-dispatch providers.
    repeated = client.post(
        f"/api/campaigns/{camp['id']}/approve",
        json={"approved": True, "feedback_notes": "Duplicate request"},
    )
    assert repeated.status_code == 200

    # Simulation remains an explicit, separate action.
    simulated = client.post(
        f"/api/campaigns/{camp['id']}/run",
        json={"mode": "simulate_full", "reach_ratio": 0.74},
    )
    assert simulated.status_code == 200
    app_data = simulated.json()
    totals = app_data["analytics"]["totals"]
    assert totals["targeted_audience"] == 500000
    assert totals["reached_audience"] > 0
    assert totals["roas"] > 0
    assert totals["cac"] > 0
    assert len(app_data["recommendations"]) >= 1

    # 4. Trigger tracked click and interest; purchases come only from the signed order webhook.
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
    ).status_code == 422
    paid_order = _post_signed_order(
        client,
        {
            "event_id": "order-event-1",
            "order_id": "order-1",
            "event_type": "paid",
            "amount": 1999,
            "currency": "INR",
            "quantity": 1,
            "tracking_code": fb_creative["tracking_code"],
            "occurred_at": "2026-12-18T12:00:00Z",
        },
    )
    assert paid_order.status_code == 200

    # 5. Apply Optimization Feedback Loop
    opt_res = client.post(f"/api/campaigns/{camp['id']}/optimize/apply")
    assert opt_res.status_code == 200
    opt_data = opt_res.json()
    assert opt_data["campaign"]["status"] == "simulation_optimized"
    assert opt_data["campaign"]["optimization_cycle"] == 1
    assert opt_data["campaign"]["campaign_duration_days"] == 45
    assert opt_data["campaign"]["strategy"]["unit_economics"]["contribution_margin_per_unit"] == 1254.02
    assert opt_data["campaign"]["strategy"]["schedule"]["duration_days"] == 45
    assert opt_data["analytics"]["totals"]["live_clicks"] == 1
    assert opt_data["analytics"]["totals"]["live_interested"] == 1
    assert opt_data["analytics"]["totals"]["live_purchases"] == 1
    assert opt_data["analytics"]["totals"]["actual_paid_orders"] == 1
    assert opt_data["analytics"]["totals"]["actual_paid_revenue"] == 1999
    assert opt_data["analytics"]["totals"]["net_profit"] is None
    assert opt_data["analytics"]["reporting"]["basis"] == "mixed"
    optimized_plan = opt_data["campaign"]["strategy"]["channel_plan"]
    assert {item["channel"] for item in optimized_plan} == {
        item["channel"] for item in initial_plan
    }
    assert sum(item["allocated_budget"] for item in optimized_plan) == pytest.approx(150000)
    assert all(item["allocated_budget"] >= 0 for item in optimized_plan)
    channel_metrics = opt_data["analytics"]["channels"]
    facebook_metrics = next(item for item in channel_metrics if item["channel"] == "meta_facebook")
    instagram_metrics = next(item for item in channel_metrics if item["channel"] == "meta_instagram")
    assert facebook_metrics["live_clicks"] == 1
    assert facebook_metrics["live_interested"] == 1
    assert facebook_metrics["live_purchases"] == 1
    assert instagram_metrics["live_clicks"] == 0
    assert instagram_metrics["live_interested"] == 0
    assert instagram_metrics["live_purchases"] == 0

    # 6. Refine & Delete
    ref_res = client.post(
        f"/api/campaigns/{camp['id']}/refine",
        json={"instruction": "Target Pune too with 10% early-bird bonus"},
    )
    assert ref_res.status_code == 200
    assert ref_res.json()["campaign"]["status"] == "awaiting_approval"

    assert client.delete(f"/api/campaigns/{camp['id']}").status_code == 200


def test_sms_generation_completes_three_variants_when_ai_returns_two(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        creatives_mod,
        "generate_json_with_gemini",
        lambda *_args, **_kwargs: {
            "sms": [
                {
                    "variant_name": "SMS A",
                    "message_body": "Smart bottle launch offer. Shop:",
                },
                {
                    "variant_name": "SMS B",
                    "message_body": "Keep drinks hot or cold. View:",
                },
            ]
        },
    )
    created = client.post(
        "/api/campaigns",
        json={
            "name": "SMS Variant Count Test",
            "product_name": "Smart Bottle",
            "product_description": "A smart stainless steel water bottle.",
            "selling_price": 1499,
            "unit_cost": 550,
            "marketing_budget": 10000,
            "channels": ["sms"],
        },
    )

    assert created.status_code == 200
    sms_creatives = [
        creative
        for creative in created.json()["creatives"]
        if creative["channel"] == "sms"
    ]
    assert len(sms_creatives) == 3
    assert len({creative["tracking_code"] for creative in sms_creatives}) == 3
    assert all(creative["metadata"]["includes_tracking_link"] for creative in sms_creatives)


def test_settings_and_revenue_goal_mode(client: TestClient) -> None:
    upd = client.post(
        "/api/settings",
        json={
            "gemini_api_key": "test-key-9876",
            "meta_access_token": "eaa-test",
            "meta_ad_account_id": "act_999",
            "google_ads_login_customer_id": "111-222-3333",
            "sendgrid_event_webhook_public_key": "test-public-key",
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert body["gemini_configured"] is True
    assert body["meta_configured"] is True
    assert body["google_ads_login_customer_id"] == "111-222-3333"
    assert body["sendgrid_event_webhook_configured"] is True
    assert "test-public-key" not in upd.text
    assert client.get("/api/health").json()["sendgrid_event_webhook_configured"] is True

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


def test_operator_auth_protects_admin_routes_but_not_health(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_AUTH_USERNAME", "operator")
    monkeypatch.setenv("APP_AUTH_PASSWORD", "test-password")

    unauthorized = client.get("/api/settings")
    assert unauthorized.status_code == 401
    assert unauthorized.headers["www-authenticate"].startswith("Basic")
    assert client.get("/api/health").status_code == 200
    protected_upload = client.put(
        "/api/campaigns/example/meta-image",
        content=b"",
        headers={"Content-Type": "image/png"},
    )
    assert protected_upload.status_code == 401

    authorization = "Basic " + base64.b64encode(
        b"operator:test-password"
    ).decode("ascii")
    authorized = client.get(
        "/api/settings",
        headers={"Authorization": authorization},
    )
    assert authorized.status_code == 200


def test_meta_image_upload_is_saved_and_served_publicly_over_https(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://marketing.example")
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Image upload test",
            "product_name": "Smart Bottle",
            "product_description": "Insulated bottle with a temperature display.",
            "target_audience_desc": "Students and professionals.",
            "target_location": "India",
            "target_audience_size": 1000,
            "selling_price": 1499,
            "unit_cost": 550,
            "marketing_budget": 10000,
            "goal_target": 0,
            "channels": ["meta_facebook"],
        },
    )
    assert created.status_code == 200
    campaign_id = created.json()["campaign"]["id"]

    image_buffer = BytesIO()
    Image.new("RGB", (32, 32), color="blue").save(image_buffer, format="PNG")
    image_bytes = image_buffer.getvalue()

    invalid_type = client.put(
        f"/api/campaigns/{campaign_id}/meta-image",
        content=image_bytes,
        headers={"Content-Type": "image/jpeg"},
    )
    assert invalid_type.status_code == 422

    uploaded = client.put(
        f"/api/campaigns/{campaign_id}/meta-image",
        content=image_bytes,
        headers={"Content-Type": "image/png"},
    )
    assert uploaded.status_code == 200
    image_url = uploaded.json()["meta_image_url"]
    assert image_url == (
        f"https://marketing.example/api/campaigns/{campaign_id}/meta-image"
    )

    monkeypatch.setenv("APP_AUTH_USERNAME", "operator")
    monkeypatch.setenv("APP_AUTH_PASSWORD", "test-password")
    fetched = client.get(urlsplit(image_url).path)
    assert fetched.status_code == 200
    assert fetched.content == image_bytes
    assert fetched.headers["content-type"] == "image/png"
    assert fetched.headers["x-content-type-options"] == "nosniff"

    authorization = "Basic " + base64.b64encode(
        b"operator:test-password"
    ).decode("ascii")
    detail = client.get(
        f"/api/campaigns/{campaign_id}",
        headers={"Authorization": authorization},
    )
    assert detail.json()["campaign"]["meta_image_url"] == image_url


def test_meta_image_upload_rejects_files_over_the_size_limit(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Oversized image test",
            "product_name": "Smart Bottle",
            "product_description": "Insulated bottle with a temperature display.",
            "target_audience_size": 1000,
            "selling_price": 1499,
            "unit_cost": 550,
            "marketing_budget": 10000,
            "goal_target": 0,
            "channels": ["meta_facebook"],
        },
    )
    campaign_id = created.json()["campaign"]["id"]

    response = client.put(
        f"/api/campaigns/{campaign_id}/meta-image",
        content=b"x" * (5 * 1024 * 1024 + 1),
        headers={"Content-Type": "image/png"},
    )

    assert response.status_code == 413


def test_admin_routes_are_public_when_operator_auth_is_unset(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("APP_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("APP_AUTH_PASSWORD", raising=False)

    assert client.get("/api/settings").status_code == 200


def test_provider_settings_are_encrypted_and_legacy_secrets_migrate(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encryption_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("SECRET_ENCRYPTION_KEY", encryption_key)
    api_secret = "gemini-secret-for-test"

    saved = client.post(
        "/api/settings",
        json={"gemini_api_key": api_secret},
    )
    assert saved.status_code == 200
    with db_session() as session:
        stored = session.get(SettingRow, "gemini_api_key")
        assert stored is not None
        assert stored.value.startswith("enc:v1:")
        assert api_secret not in stored.value
    assert llm_mod.resolve_gemini_key() == api_secret

    legacy_secret = "legacy-twilio-token"
    with db_session() as session:
        session.add(SettingRow(key="twilio_auth_token", value=legacy_secret))
    db_mod.init_db()

    with db_session() as session:
        migrated = session.get(SettingRow, "twilio_auth_token")
        assert migrated is not None
        assert migrated.value.startswith("enc:v1:")
        assert legacy_secret not in migrated.value
    assert (
        main_mod.resolve_provider_settings()["twilio_auth_token"] == legacy_secret
    )


def test_production_requires_encryption_key_but_not_operator_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("APP_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("APP_AUTH_PASSWORD", raising=False)
    monkeypatch.delenv("SECRET_ENCRYPTION_KEY", raising=False)

    with pytest.raises(RuntimeError, match="SECRET_ENCRYPTION_KEY"):
        validate_security_configuration()

    monkeypatch.setenv("SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    validate_security_configuration()


def test_commerce_webhook_secret_can_be_saved_without_being_returned(
    client: TestClient,
) -> None:
    secret = "settings-webhook-secret"
    saved = client.post(
        "/api/settings",
        json={"commerce_webhook_secret": secret},
    )
    assert saved.status_code == 200
    assert saved.json()["commerce_webhook_configured"] is True
    assert secret not in saved.text

    health = client.get("/api/health")
    assert health.json()["commerce_webhook_configured"] is True

    payload = {
        "event_id": "settings-secret-event",
        "order_id": "settings-secret-order",
        "event_type": "paid",
        "amount": 80,
        "currency": "USD",
        "quantity": 1,
        "occurred_at": "2026-12-18T12:00:00Z",
    }
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    accepted = client.post(
        "/api/webhooks/commerce/orders",
        content=raw_body,
        headers={"X-Commerce-Signature": f"sha256={signature}"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["accepted"] is True

    rejected = _post_signed_order(client, payload)
    assert rejected.status_code == 401


def test_tracking_link_redirects_to_store_with_attribution_parameters(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Store Link Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "destination_url": "https://shop.example/products/lamp?variant=brass",
            "currency": "USD",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["google_ads"],
        },
    )
    assert created.status_code == 200
    data = created.json()
    campaign = data["campaign"]
    creative = data["creatives"][0]
    assert campaign["destination_url"] == "https://shop.example/products/lamp?variant=brass"

    response = client.get(
        f"/t/{creative['tracking_code']}",
        follow_redirects=False,
    )
    assert response.status_code == 302
    redirect = urlsplit(response.headers["location"])
    query = parse_qs(redirect.query)
    assert redirect.scheme == "https"
    assert redirect.netloc == "shop.example"
    assert redirect.path == "/products/lamp"
    assert query["variant"] == ["brass"]
    assert query["ref"] == [creative["tracking_code"]]
    assert query["utm_source"] == [creative["utm_params"]["utm_source"]]

    invalid_url = client.post(
        "/api/campaigns",
        json={
            "name": "Unsafe Store Link",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "destination_url": "javascript:alert(1)",
            "currency": "USD",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["google_ads"],
        },
    )
    assert invalid_url.status_code == 422


def test_campaign_chat_requests_missing_details_then_starts_workflow(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_mod, "resolve_gemini_key", lambda: "configured")
    extracted = {
        "name": "Desk Lamp Launch",
        "product_name": "Desk Lamp",
        "product_description": "Adjustable LED architect desk lamp.",
        "target_location": "United States",
        "currency": "USD",
        "selling_price": 80,
        "unit_cost": 25,
        "marketing_budget": None,
    }
    monkeypatch.setattr(
        intake_mod,
        "generate_json_with_gemini",
        lambda *_args, **_kwargs: dict(extracted),
    )

    incomplete = client.post(
        "/api/campaigns/from-brief",
        json={"brief": "Launch our adjustable LED desk lamp in the US."},
    )
    assert incomplete.status_code == 200
    assert incomplete.json()["status"] == "needs_details"
    assert "marketing budget" in incomplete.json()["message"]

    extracted["marketing_budget"] = 5000
    complete = client.post(
        "/api/campaigns/from-brief",
        json={
            "brief": "Lamp is $80, costs $25, with a $5,000 budget targeting US buyers."
        },
    )
    assert complete.status_code == 200
    data = complete.json()
    assert data["status"] == "created"
    assert data["campaign"]["status"] == "awaiting_approval"
    assert data["campaign"]["product_name"] == "Desk Lamp"


def test_campaign_chat_surfaces_gemini_provider_errors(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_mod, "resolve_gemini_key", lambda: "configured")

    def fail_with_provider_error(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Gemini request failed (ServerError): 503 UNAVAILABLE")

    monkeypatch.setattr(intake_mod, "generate_json_with_gemini", fail_with_provider_error)
    response = client.post(
        "/api/campaigns/from-brief",
        json={"brief": "Launch a stainless steel temperature bottle."},
    )

    assert response.status_code == 502
    assert "503 UNAVAILABLE" in response.json()["detail"]


def test_campaign_chat_preserves_unit_target_and_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extracted = {
        "name": "Smart Bottle Launch",
        "product_name": "Smart Bottle",
        "product_description": "Temperature display bottle for hot or cold drinks.",
        "selling_price": 1499,
        "unit_cost": 550,
        "marketing_budget": 100000,
        "goal_type": None,
        "goal_target": None,
        "sales_target_units": 500,
        "campaign_duration_days": 30,
        "campaign_start_date": "2026-03-01",
        "campaign_timezone": "Asia/Kolkata",
        "shipping_cost_per_unit": 50,
        "fulfillment_cost_per_unit": 20,
        "payment_processing_fee_percent": 2,
        "other_variable_cost_per_unit": 10,
        "one_time_campaign_cost": 5000,
    }
    monkeypatch.setattr(
        intake_mod,
        "generate_json_with_gemini",
        lambda *_args, **_kwargs: dict(extracted),
    )

    request, missing = intake_mod.extract_campaign_request(
        "Launch the smart bottle for ₹1,499 with a 500-unit sales goal over 30 days."
    )

    assert not missing
    assert request is not None
    assert request.goal_type == "revenue"
    assert request.goal_target == 749500
    assert request.sales_target_units == 500
    assert request.campaign_duration_days == 30
    assert request.campaign_start_date.isoformat() == "2026-03-01"
    assert request.campaign_timezone == "Asia/Kolkata"
    assert request.shipping_cost_per_unit == 50
    assert request.fulfillment_cost_per_unit == 20
    assert request.payment_processing_fee_percent == 2
    assert request.other_variable_cost_per_unit == 10
    assert request.one_time_campaign_cost == 5000
    assert "Sales target:" not in request.marketing_notes
    assert "Campaign duration:" not in request.marketing_notes


def test_campaign_chat_defaults_unstated_duration_and_costs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extracted = {
        "name": "Bottle Launch",
        "product_name": "Smart Bottle",
        "product_description": "Temperature display bottle for hot or cold drinks.",
        "selling_price": 1499,
        "unit_cost": 550,
        "marketing_budget": 100000,
        "goal_type": None,
        "goal_target": None,
        "campaign_duration_days": None,
        "campaign_start_date": None,
        "campaign_timezone": None,
        "shipping_cost_per_unit": None,
        "fulfillment_cost_per_unit": None,
        "payment_processing_fee_percent": None,
        "other_variable_cost_per_unit": None,
        "one_time_campaign_cost": None,
    }
    monkeypatch.setattr(
        intake_mod,
        "generate_json_with_gemini",
        lambda *_args, **_kwargs: dict(extracted),
    )

    request, missing = intake_mod.extract_campaign_request("Launch our smart bottle.")

    assert not missing
    assert request is not None
    assert request.campaign_duration_days == 30
    assert request.campaign_timezone == "Asia/Kolkata"
    assert request.shipping_cost_per_unit == 0
    assert request.fulfillment_cost_per_unit == 0
    assert request.payment_processing_fee_percent == 0
    assert request.other_variable_cost_per_unit == 0
    assert request.one_time_campaign_cost == 0


def test_live_provider_report_does_not_invent_performance_metrics(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Live Reporting Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "currency": "USD",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["google_ads"],
        },
    )
    assert created.status_code == 200
    campaign_id = created.json()["campaign"]["id"]

    with db_session() as session:
        campaign = session.get(CampaignRow, campaign_id)
        assert campaign is not None
        campaign.status = "running"
        execution = (
            session.query(ChannelExecutionRow)
            .filter(ChannelExecutionRow.campaign_id == campaign_id)
            .one()
        )
        execution.execution_mode = "live_api"
        execution.status = "launched"

    creative = created.json()["creatives"][0]
    click = client.get(f"/t/{creative['tracking_code']}", follow_redirects=False)
    assert click.status_code == 302
    lead = client.post(
        f"/api/campaigns/{campaign_id}/leads",
        json={
            "tracking_code": creative["tracking_code"],
            "lead_name": "Aarav",
            "lead_contact": "aarav@example.com",
        },
    )
    assert lead.status_code == 200
    fake_purchase = client.post(
        f"/api/campaigns/{campaign_id}/leads",
        json={
            "tracking_code": creative["tracking_code"],
            "lead_name": "Priya",
            "lead_contact": "priya@example.com",
            "intent": "purchase",
        },
    )
    assert fake_purchase.status_code == 422

    response = client.post(
        f"/api/campaigns/{campaign_id}/run",
        json={"mode": "simulate_full", "reach_ratio": 0.74},
    )
    assert response.status_code == 200
    analytics = response.json()["analytics"]
    channel = analytics["channels"][0]

    assert analytics["reporting"]["basis"] == "utm_tracking_only"
    assert channel["performance_metrics_available"] is False
    assert channel["live_clicks"] == 1
    assert channel["live_interested"] == 1
    assert channel["live_purchases"] == 0
    assert channel["conversion_rate_pct"] == 0
    assert channel["reached_audience"] is None
    assert channel["impressions"] is None
    assert channel["spend"] is None
    assert channel["revenue"] is None
    assert channel["profit"] is None
    assert analytics["totals"]["actual_paid_orders"] is None
    assert analytics["totals"]["gross_revenue"] is None
    assert analytics["totals"]["ad_spend"] is None
    assert analytics["totals"]["net_profit"] is None
    assert analytics["totals"]["roas"] is None
    assert analytics["totals"]["cac"] is None

    paid = _post_signed_order(
        client,
        {
            "event_id": "lamp-paid-1",
            "order_id": "lamp-order-1",
            "event_type": "paid",
            "amount": 80,
            "currency": "USD",
            "quantity": 1,
            "tracking_code": creative["tracking_code"],
            "occurred_at": "2026-12-18T12:00:00Z",
        },
    )
    assert paid.status_code == 200, paid.text
    actual = client.get(f"/api/campaigns/{campaign_id}").json()["analytics"]
    assert actual["reporting"]["basis"] == "commerce_events"
    assert actual["totals"]["actual_paid_orders"] == 1
    assert actual["totals"]["actual_paid_revenue"] == 80
    assert actual["totals"]["actual_net_revenue"] == 80
    assert actual["totals"]["net_profit"] is None

    duplicate = _post_signed_order(
        client,
        {
            "event_id": "lamp-paid-duplicate-event",
            "order_id": "lamp-order-1",
            "event_type": "paid",
            "amount": 80,
            "currency": "USD",
            "quantity": 1,
            "tracking_code": creative["tracking_code"],
            "occurred_at": "2026-12-18T12:00:00Z",
        },
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["duplicate_order"] is True
    assert client.get(f"/api/campaigns/{campaign_id}").json()["analytics"]["totals"]["actual_paid_orders"] == 1

    refund = _post_signed_order(
        client,
        {
            "event_id": "lamp-refund-1",
            "order_id": "lamp-order-1",
            "event_type": "refund",
            "amount": 20,
            "currency": "USD",
            "quantity": 1,
            "occurred_at": "2026-12-19T12:00:00Z",
        },
    )
    assert refund.status_code == 200
    refunded = client.get(f"/api/campaigns/{campaign_id}").json()["analytics"]["totals"]
    assert refunded["actual_paid_orders"] == 1
    assert refunded["actual_paid_revenue"] == 80
    assert refunded["actual_refunds"] == 20
    assert refunded["actual_net_revenue"] == 60
    with db_session() as session:
        refund_event = (
            session.query(CommerceOrderEventRow)
            .filter(CommerceOrderEventRow.external_event_id == "lamp-refund-1")
            .one()
        )
        assert refund_event.campaign_id == campaign_id
        assert refund_event.tracking_code == creative["tracking_code"]

    over_refund = _post_signed_order(
        client,
        {
            "event_id": "lamp-refund-over",
            "order_id": "lamp-order-1",
            "event_type": "refund",
            "amount": 61,
            "currency": "USD",
            "quantity": 1,
            "occurred_at": "2026-12-20T12:00:00Z",
        },
    )
    assert over_refund.status_code == 422


def test_platform_metrics_sync_uses_actual_data_without_mixing_simulation_profit(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Metrics Sync Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "currency": "USD",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["google_ads"],
        },
    )
    assert created.status_code == 200
    campaign_id = created.json()["campaign"]["id"]
    with db_session() as session:
        execution = (
            session.query(ChannelExecutionRow)
            .filter(ChannelExecutionRow.campaign_id == campaign_id)
            .one()
        )
        execution.external_campaign_id = "123456"
        execution.execution_mode = "sandbox_simulation"
        execution.simulated_clicks = 12
        execution.simulated_conversions = 2
        execution.reached_audience = 100
        execution.impressions = 500
        execution.spend = 25

    def fake_fetch(
        _adapter: object,
        *,
        campaign_id: str,
        start_date: object,
        end_date: object,
    ) -> PlatformMetrics:
        assert campaign_id == "123456"
        return PlatformMetrics(
            reach=900,
            impressions=1200,
            clicks=45,
            spend=85.25,
            currency="USD",
        )

    monkeypatch.setattr(
        performance_mod.GoogleAdsAdapter,
        "fetch_campaign_metrics",
        fake_fetch,
    )
    response = client.post(f"/api/campaigns/{campaign_id}/analytics/sync")
    assert response.status_code == 200, response.text

    sync = response.json()["sync"]
    assert sync["channels"] == [
        {
            "channel": "google_ads",
            "reach": 900,
            "impressions": 1200,
            "clicks": 45,
            "spend": 85.25,
            "currency": "USD",
            "reach_available": True,
        }
    ]
    analytics = response.json()["campaign_detail"]["analytics"]
    totals = analytics["totals"]
    channel = analytics["channels"][0]
    assert analytics["reporting"]["basis"] == "mixed"
    assert channel["actual_platform_reach"] == 900
    assert channel["actual_platform_clicks"] == 45
    assert channel["actual_platform_spend"] == 85.25
    assert channel["ctr_pct"] == 3.75
    assert channel["sandbox_metrics_available"] is True
    assert totals["platform_sync_complete"] is True
    assert totals["platform_clicks"] == 45
    assert totals["net_profit"] is None
    assert totals["roas"] is None


def test_actual_profit_is_withheld_until_all_planned_ad_channels_are_synced(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Partial Metrics Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "currency": "USD",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["google_ads", "meta_facebook"],
        },
    )
    assert created.status_code == 200
    campaign_id = created.json()["campaign"]["id"]
    google_creative = next(
        creative for creative in created.json()["creatives"]
        if creative["channel"] == "google_ads"
    )
    with db_session() as session:
        google_execution = (
            session.query(ChannelExecutionRow)
            .filter(
                ChannelExecutionRow.campaign_id == campaign_id,
                ChannelExecutionRow.channel == "google_ads",
            )
            .one()
        )
        google_execution.external_campaign_id = "123456"

    paid = _post_signed_order(
        client,
        {
            "event_id": "partial-sync-paid",
            "order_id": "partial-sync-order",
            "event_type": "paid",
            "amount": 80,
            "currency": "USD",
            "quantity": 1,
            "tracking_code": google_creative["tracking_code"],
            "occurred_at": "2026-12-18T12:00:00Z",
        },
    )
    assert paid.status_code == 200

    monkeypatch.setattr(
        performance_mod.GoogleAdsAdapter,
        "fetch_campaign_metrics",
        lambda *_args, **_kwargs: PlatformMetrics(
            reach=900,
            impressions=1200,
            clicks=45,
            spend=85.25,
            currency="USD",
        ),
    )
    response = client.post(f"/api/campaigns/{campaign_id}/analytics/sync")
    assert response.status_code == 200, response.text
    totals = response.json()["campaign_detail"]["analytics"]["totals"]
    note = response.json()["campaign_detail"]["analytics"]["reporting"]["note"]
    assert totals["platform_expected_channels"] == 2
    assert totals["platform_synced_channels"] == 1
    assert totals["platform_sync_complete"] is False
    assert totals["actual_paid_orders"] == 1
    assert totals["actual_campaign_costs"] is None
    assert totals["actual_net_profit"] is None
    assert totals["actual_roas"] is None
    assert "Partial sync" in note


def test_provider_delivery_callbacks_are_idempotent_and_monotonic(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Delivery Callback Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "currency": "USD",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["email", "sms"],
        },
    )
    assert created.status_code == 200
    campaign_id = created.json()["campaign"]["id"]
    email_creative = next(
        creative for creative in created.json()["creatives"]
        if creative["channel"] == "email"
    )
    with db_session() as session:
        contact = CampaignContactRow(
            id="callback-contact",
            campaign_id=campaign_id,
            name="Test Contact",
            email="test@example.com",
            email_consent=True,
            sms_consent=False,
            unsubscribe_token="callback-unsubscribe-token",
        )
        session.add(contact)
        session.flush()
        email_message = CampaignMessageRow(
            id="callback-email",
            campaign_id=campaign_id,
            contact_id=contact.id,
            creative_id=email_creative["id"],
            channel="email",
            status="accepted",
            provider_message_id="",
        )
        session.add(email_message)

    events = [
        {
            "sg_event_id": "sendgrid-delivered-1",
            "event": "delivered",
            "timestamp": 1770000000,
            "custom_args": {"campaign_message_id": "callback-email"},
        },
        {
            "sg_event_id": "sendgrid-delivered-1",
            "event": "delivered",
            "timestamp": 1770000000,
            "custom_args": {"campaign_message_id": "callback-email"},
        },
        {
            "sg_event_id": "sendgrid-bounce-late",
            "event": "bounce",
            "timestamp": 1770000001,
            "custom_args": {"campaign_message_id": "callback-email"},
        },
    ]
    assert messaging_mod.ingest_sendgrid_events(events) == {"accepted": 3, "ignored": 0}
    with db_session() as session:
        email_message = session.get(CampaignMessageRow, "callback-email")
        assert email_message is not None
        assert email_message.status == "delivered"


def test_commerce_webhook_authenticates_and_rejects_conflicting_replays(
    client: TestClient,
) -> None:
    payload = {
        "event_id": "event-unique-1",
        "order_id": "order-unique-1",
        "event_type": "paid",
        "amount": 12.5,
        "currency": "USD",
        "quantity": 1,
        "occurred_at": "2026-12-18T12:00:00Z",
    }
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    invalid = client.post(
        "/api/webhooks/commerce/orders",
        content=raw_body,
        headers={"X-Commerce-Signature": "sha256=invalid"},
    )
    assert invalid.status_code == 401

    accepted = _post_signed_order(client, payload)
    assert accepted.status_code == 200
    assert accepted.json()["attributed"] is False

    conflicting_payload = {**payload, "amount": 15}
    conflict = _post_signed_order(client, conflicting_payload)
    assert conflict.status_code == 409

    with db_session() as session:
        assert session.query(CommerceOrderEventRow).count() == 1


def test_test_email_is_blocked_until_campaign_approval(client: TestClient) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Email Approval Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["email"],
        },
    )
    assert created.status_code == 200
    campaign_id = created.json()["campaign"]["id"]
    creative_id = created.json()["creatives"][0]["id"]

    response = client.post(
        f"/api/campaigns/{campaign_id}/send-email",
        json={
            "creative_id": creative_id,
            "recipient_email": "customer@example.com",
        },
    )
    assert response.status_code == 409
    assert "Approve the campaign" in response.json()["detail"]


def test_csv_audience_requires_consent_and_deduplicates_without_exposing_contacts(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Consent Import Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["email", "sms"],
        },
    )
    campaign_id = created.json()["campaign"]["id"]
    csv_text = "\n".join(
        [
            "name,email,phone,email_consent,sms_consent,consent_at,consent_source",
            "Alice,alice@example.com,+14155550101,true,true,2025-01-02T03:04:05Z,checkout",
            "Bob,bob@example.com,,true,false,2025-01-02T03:04:05Z,newsletter form",
            "Carol,,+14155550103,false,true,2025-01-02T03:04:05Z,SMS keyword",
            "No Consent,none@example.com,,false,false,,",
            "Alice Duplicate,alice@example.com,+14155550109,true,false,2025-01-02T03:04:05Z,checkout",
        ]
    )

    response = client.post(
        f"/api/campaigns/{campaign_id}/audience/import",
        json={"csv_text": csv_text},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["imported"] == 3
    assert data["duplicates"] == 1
    assert data["excluded_unconsented"] == 1
    assert data["audience"] == {
        "contacts": 3,
        "email_eligible": 2,
        "sms_eligible": 2,
        "deliveries": {},
    }
    assert "alice@example.com" not in response.text
    assert "+14155550101" not in response.text


def test_csv_import_rejects_invalid_phone_and_missing_consent_proof(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Invalid Contact Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["sms"],
        },
    )
    campaign_id = created.json()["campaign"]["id"]

    invalid_phone = client.post(
        f"/api/campaigns/{campaign_id}/audience/import",
        json={
            "csv_text": (
                "email,phone,email_consent,sms_consent,consent_at,consent_source\n"
                ",5550101,false,true,2025-01-02T03:04:05Z,signup"
            )
        },
    )
    assert invalid_phone.status_code == 422
    assert "E.164" in invalid_phone.json()["detail"]

    missing_proof = client.post(
        f"/api/campaigns/{campaign_id}/audience/import",
        json={
            "csv_text": (
                "email,phone,email_consent,sms_consent,consent_at,consent_source\n"
                ",+14155550101,false,true,,"
            )
        },
    )
    assert missing_proof.status_code == 422
    assert "consent_at" in missing_proof.json()["detail"]


def test_email_and_sms_send_only_after_approval_and_are_deduplicated(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = client.post(
        "/api/settings",
        json={
            "sendgrid_api_key": "test-sendgrid-key",
            "smtp_from_email": "offers@example.com",
            "twilio_account_sid": "ACtest",
            "twilio_auth_token": "test-auth-token",
            "twilio_from_number": "+14155550999",
        },
    )
    assert settings.status_code == 200
    assert settings.json()["email_configured"] is True
    assert settings.json()["sms_configured"] is True
    assert "test-auth-token" not in settings.text

    email_calls: list[dict[str, object]] = []
    sms_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        messaging_mod.EmailProviderAdapter,
        "send_email",
        lambda _self, **kwargs: email_calls.append(kwargs) or {"message_id": "email-provider-id"},
    )
    monkeypatch.setattr(
        messaging_mod.SmsProviderAdapter,
        "send_sms",
        lambda _self, **kwargs: sms_calls.append(kwargs)
        or {"message_id": "sms-provider-id"},
    )

    created = client.post(
        "/api/campaigns",
        json={
            "name": "Message Delivery Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["email", "sms"],
        },
    )
    data = created.json()
    campaign_id = data["campaign"]["id"]
    email_creative = next(c for c in data["creatives"] if c["channel"] == "email")
    sms_creative = next(c for c in data["creatives"] if c["channel"] == "sms")
    imported = client.post(
        f"/api/campaigns/{campaign_id}/audience/import",
        json={
            "csv_text": (
                "email,phone,email_consent,sms_consent,consent_at,consent_source\n"
                "alice@example.com,+14155550101,true,true,2025-01-02T03:04:05Z,checkout\n"
                "no-consent@example.com,,false,false,,"
            )
        },
    )
    assert imported.status_code == 200
    assert imported.json()["excluded_unconsented"] == 1

    send_before_approval = client.post(
        f"/api/campaigns/{campaign_id}/audience/send",
        json={"creative_id": email_creative["id"], "confirmed": True},
    )
    assert send_before_approval.status_code == 409
    assert not email_calls

    approved = client.post(
        f"/api/campaigns/{campaign_id}/approve",
        json={"approved": True},
    )
    assert approved.status_code == 200

    email_response = client.post(
        f"/api/campaigns/{campaign_id}/audience/send",
        json={"creative_id": email_creative["id"], "confirmed": True},
    )
    assert email_response.status_code == 200
    assert email_response.json()["queued"] == 1
    assert len(email_calls) == 1
    assert email_calls[0]["recipient_email"] == "alice@example.com"
    assert "Unsubscribe:" in email_calls[0]["plain_body"]
    assert "utm_campaign=" in email_calls[0]["plain_body"]

    duplicate_email = client.post(
        f"/api/campaigns/{campaign_id}/audience/send",
        json={"creative_id": email_creative["id"], "confirmed": True},
    )
    assert duplicate_email.status_code == 200
    assert duplicate_email.json()["queued"] == 0
    assert len(email_calls) == 1

    sms_response = client.post(
        f"/api/campaigns/{campaign_id}/audience/send",
        json={"creative_id": sms_creative["id"], "confirmed": True},
    )
    assert sms_response.status_code == 200
    assert sms_response.json()["queued"] == 1
    assert len(sms_calls) == 1
    assert sms_calls[0]["recipient_phone"] == "+14155550101"
    assert "Reply STOP to opt out." in sms_calls[0]["message"]

    detail = client.get(f"/api/campaigns/{campaign_id}").json()
    assert detail["audience"]["deliveries"] == {
        "email_accepted": 1,
        "sms_accepted": 1,
    }
    with db_session() as session:
        message_rows = (
            session.query(CampaignMessageRow)
            .filter(CampaignMessageRow.campaign_id == campaign_id)
            .all()
        )
        assert len(message_rows) == 2
        assert {row.status for row in message_rows} == {"accepted"}


def test_email_unsubscribe_and_signed_twilio_stop_suppress_contacts(
    client: TestClient,
) -> None:
    client.post(
        "/api/settings",
        json={
            "twilio_account_sid": "ACtest",
            "twilio_auth_token": "test-auth-token",
            "twilio_from_number": "+14155550999",
        },
    )
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Opt Out Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["email", "sms"],
        },
    )
    campaign_id = created.json()["campaign"]["id"]
    imported = client.post(
        f"/api/campaigns/{campaign_id}/audience/import",
        json={
            "csv_text": (
                "email,phone,email_consent,sms_consent,consent_at,consent_source\n"
                "alice@example.com,+14155550101,true,true,2025-01-02T03:04:05Z,checkout"
            )
        },
    )
    assert imported.status_code == 200

    with db_session() as session:
        contact = (
            session.query(CampaignContactRow)
            .filter(CampaignContactRow.campaign_id == campaign_id)
            .one()
        )
        unsubscribe_token = contact.unsubscribe_token

    preview = client.get(f"/unsubscribe/{unsubscribe_token}")
    assert preview.status_code == 200
    assert "Confirm unsubscribe" in preview.text
    with db_session() as session:
        contact = session.query(CampaignContactRow).filter_by(
            unsubscribe_token=unsubscribe_token
        ).one()
        assert contact.email_unsubscribed is False

    unsubscribed = client.post(f"/unsubscribe/{unsubscribe_token}")
    assert unsubscribed.status_code == 200

    url = "http://testserver/api/webhooks/twilio/inbound"
    form = [("Body", "STOP"), ("From", "+14155550101")]
    signed_content = url + "".join(key + value for key, value in sorted(form))
    signature = base64.b64encode(
        hmac.new(
            b"test-auth-token",
            signed_content.encode("utf-8"),
            hashlib.sha1,
        ).digest()
    ).decode("ascii")
    rejected = client.post(
        "/api/webhooks/twilio/inbound",
        data=dict(form),
        headers={"X-Twilio-Signature": "invalid"},
    )
    assert rejected.status_code == 401
    stopped = client.post(
        "/api/webhooks/twilio/inbound",
        data=dict(form),
        headers={"X-Twilio-Signature": signature},
    )
    assert stopped.status_code == 200

    audience = client.get(f"/api/campaigns/{campaign_id}").json()["audience"]
    assert audience["email_eligible"] == 0
    assert audience["sms_eligible"] == 0


def test_provider_failure_is_reported_as_failed_not_accepted(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client.post(
        "/api/settings",
        json={
            "sendgrid_api_key": "test-sendgrid-key",
            "smtp_from_email": "offers@example.com",
        },
    )
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Failed Delivery Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["email"],
        },
    )
    data = created.json()
    campaign_id = data["campaign"]["id"]
    email_creative = next(c for c in data["creatives"] if c["channel"] == "email")
    client.post(
        f"/api/campaigns/{campaign_id}/approve",
        json={"approved": True},
    )
    client.post(
        f"/api/campaigns/{campaign_id}/audience/import",
        json={
            "csv_text": (
                "email,phone,email_consent,sms_consent,consent_at,consent_source\n"
                "alice@example.com,,true,false,2025-01-02T03:04:05Z,newsletter"
            )
        },
    )

    def fail_send(*_args: object, **_kwargs: object) -> None:
        raise ProviderDispatchError("Email provider unavailable.")

    monkeypatch.setattr(messaging_mod.EmailProviderAdapter, "send_email", fail_send)
    response = client.post(
        f"/api/campaigns/{campaign_id}/audience/send",
        json={"creative_id": email_creative["id"], "confirmed": True},
    )

    assert response.status_code == 200
    details = client.get(f"/api/campaigns/{campaign_id}").json()
    assert details["audience"]["deliveries"] == {"email_failed": 1}
    with db_session() as session:
        delivery = (
            session.query(CampaignMessageRow)
            .filter(CampaignMessageRow.campaign_id == campaign_id)
            .one()
        )
        assert delivery.status == "failed"
        assert delivery.error_message == "Email provider unavailable."


def test_retry_provider_setup_only_retries_unavailable_channels(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def dispatch(*, channel: str, **_kwargs: object) -> ProviderLaunchResult:
        calls.append(channel)
        if len(calls) == 1:
            return ProviderLaunchResult(
                channel=channel,
                provider_name="test provider",
                mode="unavailable",
                external_campaign_id="",
                status="requires_configuration",
                message="Configure provider.",
            )
        return ProviderLaunchResult(
            channel=channel,
            provider_name="test provider",
            mode="paused_draft",
            external_campaign_id="draft-123",
            status="incomplete_draft",
            message="Paused draft shell.",
        )

    monkeypatch.setattr(runner_mod, "dispatch_channel_launch", dispatch)
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Retry Setup Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "selling_price": 80,
            "unit_cost": 25,
            "marketing_budget": 5000,
            "channels": ["google_ads"],
        },
    )
    campaign_id = created.json()["campaign"]["id"]

    approved = client.post(
        f"/api/campaigns/{campaign_id}/approve",
        json={"approved": True},
    )
    assert approved.status_code == 200
    assert calls == ["google_ads"]

    retried = client.post(f"/api/campaigns/{campaign_id}/prepare")
    assert retried.status_code == 200
    assert retried.json()["campaign"]["status"] == "draft_incomplete"
    assert calls == ["google_ads", "google_ads"]

    repeated = client.post(f"/api/campaigns/{campaign_id}/prepare")
    assert repeated.status_code == 200
    assert calls == ["google_ads", "google_ads"]


def test_sandbox_simulation_preserves_provider_setup_and_retry_state(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def dispatch(*, channel: str, **_kwargs: object) -> ProviderLaunchResult:
        calls.append(channel)
        if channel == "email":
            return ProviderLaunchResult(
                channel=channel,
                provider_name="test provider",
                mode="provider_ready",
                external_campaign_id="",
                status="ready_to_send",
                message="Ready, not sent.",
            )
        return ProviderLaunchResult(
            channel=channel,
            provider_name="test provider",
            mode="unavailable",
            external_campaign_id="",
            status="requires_configuration",
            message="Configure provider.",
        )

    monkeypatch.setattr(runner_mod, "dispatch_channel_launch", dispatch)
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Sandbox End-to-End Test",
            "product_name": "Smart Bottle",
            "product_description": "A smart stainless steel water bottle.",
            "selling_price": 1499,
            "unit_cost": 550,
            "marketing_budget": 100000,
            "sales_target_units": 500,
            "campaign_duration_days": 30,
            "channels": ["google_ads", "email"],
        },
    )
    campaign_id = created.json()["campaign"]["id"]
    approved = client.post(
        f"/api/campaigns/{campaign_id}/approve",
        json={"approved": True},
    )
    assert approved.status_code == 200
    assert approved.json()["campaign"]["status"] == "approved_pending_publish"

    simulated = client.post(
        f"/api/campaigns/{campaign_id}/run",
        json={"mode": "simulate_full", "reach_ratio": 0.72},
    )
    assert simulated.status_code == 200
    assert simulated.json()["analytics"]["reporting"]["basis"] == "simulation"
    assert "not actual platform results" in simulated.json()["analytics"]["reporting"]["note"]
    assert simulated.json()["campaign"]["status"] == "approved_pending_publish"
    modes = {
        row["channel"]: row["execution_mode"]
        for row in simulated.json()["analytics"]["channels"]
    }
    assert modes == {"google_ads": "unavailable", "email": "provider_ready"}

    reset = client.post(f"/api/campaigns/{campaign_id}/reset")
    assert reset.status_code == 200
    assert reset.json()["campaign"]["status"] == "approved_pending_publish"
    assert reset.json()["analytics"]["reporting"]["basis"] == "provider_setup"

    retried = client.post(f"/api/campaigns/{campaign_id}/prepare")
    assert retried.status_code == 200
    assert calls == ["google_ads", "email", "google_ads"]
    assert retried.json()["campaign"]["status"] == "approved_pending_publish"


def test_publish_requires_exact_confirmation_and_enables_parent_last(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def dispatch(*, channel: str, **_kwargs: object) -> ProviderLaunchResult:
        return ProviderLaunchResult(
            channel=channel,
            provider_name="test provider",
            mode="paused_draft",
            external_campaign_id="123",
            status="paused_draft_ready",
            message="Complete paused draft.",
            provider_resources={
                "platform": "google",
                "campaign_resource_name": "customers/123/campaigns/123",
                "ad_group_resource_name": "customers/123/adGroups/456",
                "ad_group_ad_resource_names": ["customers/123/adGroupAds/789"],
                "complete": True,
            },
        )

    class FakeAdapter:
        def __init__(self, _cfg: dict[str, str]) -> None:
            pass

        def enable_ad_children(self, _resources: dict[str, object]) -> None:
            calls.append("children")

        def enable_campaign(self, _resources: dict[str, object]) -> None:
            calls.append("campaign")

    monkeypatch.setattr(runner_mod, "dispatch_channel_launch", dispatch)
    monkeypatch.setattr(publishing_mod, "resolve_provider_settings", lambda: {})
    monkeypatch.setattr(publishing_mod, "GoogleAdsAdapter", FakeAdapter)
    monkeypatch.setattr(publishing_mod, "MetaMarketingAdapter", FakeAdapter)
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Confirmed Bottle Launch",
            "product_name": "Smart Bottle",
            "product_description": "A smart stainless steel water bottle.",
            "selling_price": 1499,
            "unit_cost": 550,
            "marketing_budget": 30000,
            "destination_url": "https://shop.example/bottle",
            "channels": ["google_ads"],
        },
    )
    assert created.status_code == 200
    campaign_id = created.json()["campaign"]["id"]
    approved = client.post(
        f"/api/campaigns/{campaign_id}/approve",
        json={"approved": True},
    )
    assert approved.status_code == 200
    assert approved.json()["campaign"]["status"] == "ready_to_publish"
    refined = client.post(
        f"/api/campaigns/{campaign_id}/refine",
        json={"instruction": "Change the approved ad copy."},
    )
    deleted = client.delete(f"/api/campaigns/{campaign_id}")
    assert refined.status_code == 409
    assert deleted.status_code == 409

    missing_confirmation = client.post(
        f"/api/campaigns/{campaign_id}/publish",
        json={
            "confirmed": False,
            "campaign_name_confirmation": "Confirmed Bottle Launch",
        },
    )
    wrong_name = client.post(
        f"/api/campaigns/{campaign_id}/publish",
        json={
            "confirmed": True,
            "campaign_name_confirmation": "Wrong campaign",
        },
    )
    assert missing_confirmation.status_code == 400
    assert wrong_name.status_code == 400
    assert not calls

    published = client.post(
        f"/api/campaigns/{campaign_id}/publish",
        json={
            "confirmed": True,
            "campaign_name_confirmation": "Confirmed Bottle Launch",
        },
    )
    assert published.status_code == 200
    assert calls == ["children", "campaign"]
    assert published.json()["publish"]["published"] is True
    assert published.json()["campaign_detail"]["campaign"]["status"] == "live"
    channel = published.json()["campaign_detail"]["analytics"]["channels"][0]
    assert channel["execution_mode"] == "live_api"
    assert channel["status"] == "published"
    repeated = client.post(
        f"/api/campaigns/{campaign_id}/publish",
        json={
            "confirmed": True,
            "campaign_name_confirmation": "Confirmed Bottle Launch",
        },
    )
    assert repeated.status_code == 409
    assert calls == ["children", "campaign"]


def test_publish_failure_is_reported_without_claiming_ads_are_live(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def dispatch(*, channel: str, **_kwargs: object) -> ProviderLaunchResult:
        return ProviderLaunchResult(
            channel=channel,
            provider_name="test provider",
            mode="paused_draft",
            external_campaign_id="123",
            status="paused_draft_ready",
            message="Complete paused draft.",
            provider_resources={
                "platform": "google",
                "campaign_resource_name": "customers/123/campaigns/123",
                "ad_group_resource_name": "customers/123/adGroups/456",
                "ad_group_ad_resource_names": ["customers/123/adGroupAds/789"],
                "complete": True,
            },
        )

    class FakeAdapter:
        def __init__(self, _cfg: dict[str, str]) -> None:
            pass

        def enable_ad_children(self, _resources: dict[str, object]) -> None:
            return None

        def enable_campaign(self, _resources: dict[str, object]) -> None:
            raise ProviderDispatchError("Google Ads activation failed (HTTP 403).")

    monkeypatch.setattr(runner_mod, "dispatch_channel_launch", dispatch)
    monkeypatch.setattr(publishing_mod, "resolve_provider_settings", lambda: {})
    monkeypatch.setattr(publishing_mod, "GoogleAdsAdapter", FakeAdapter)
    monkeypatch.setattr(publishing_mod, "MetaMarketingAdapter", FakeAdapter)
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Failed Publish Test",
            "product_name": "Smart Bottle",
            "product_description": "A smart stainless steel water bottle.",
            "selling_price": 1499,
            "unit_cost": 550,
            "marketing_budget": 30000,
            "channels": ["google_ads"],
        },
    )
    campaign_id = created.json()["campaign"]["id"]
    approved = client.post(
        f"/api/campaigns/{campaign_id}/approve",
        json={"approved": True},
    )
    assert approved.json()["campaign"]["status"] == "ready_to_publish"

    response = client.post(
        f"/api/campaigns/{campaign_id}/publish",
        json={"confirmed": True, "campaign_name_confirmation": "Failed Publish Test"},
    )

    assert response.status_code == 200
    assert response.json()["publish"]["published"] is False
    assert response.json()["publish"]["failed_channels"] == [
        {
            "channel": "google_ads",
            "error": "Google Ads activation failed (HTTP 403).",
        }
    ]
    assert response.json()["campaign_detail"]["campaign"]["status"] == "publish_failed"
    channel = response.json()["campaign_detail"]["analytics"]["channels"][0]
    assert channel["execution_mode"] == "paused_draft"
    assert channel["status"] == "publish_failed"


def test_performance_financial_metrics_are_deterministic(
    client: TestClient,
) -> None:
    created = client.post(
        "/api/campaigns",
        json={
            "name": "Deterministic Metrics Test",
            "product_name": "Desk Lamp",
            "product_description": "Adjustable LED architect lamp.",
            "selling_price": 80,
            "unit_cost": 25,
            "shipping_cost_per_unit": 2,
            "fulfillment_cost_per_unit": 3,
            "payment_processing_fee_percent": 2.5,
            "other_variable_cost_per_unit": 1,
            "one_time_campaign_cost": 100,
            "marketing_budget": 5000,
            "channels": ["google_ads"],
        },
    )
    assert created.status_code == 200
    campaign_id = created.json()["campaign"]["id"]

    with db_session() as session:
        execution = (
            session.query(ChannelExecutionRow)
            .filter(ChannelExecutionRow.campaign_id == campaign_id)
            .one()
        )
        execution.execution_mode = "sandbox_simulation"
        execution.status = "launched"
        execution.targeted_audience = 1000
        execution.reached_audience = 250
        execution.impressions = 500
        execution.simulated_clicks = 100
        execution.simulated_engagements = 150
        execution.simulated_leads = 20
        execution.simulated_conversions = 10
        execution.spend = 1000

    analytics = client.get(f"/api/campaigns/{campaign_id}").json()["analytics"]
    totals = analytics["totals"]
    channel = analytics["channels"][0]

    assert analytics["reporting"]["basis"] == "simulation"
    assert totals["gross_revenue"] == 800
    assert totals["total_cogs"] == 250
    assert totals["total_variable_costs"] == 330
    assert totals["one_time_campaign_cost"] == 100
    assert totals["total_campaign_costs"] == 1430
    assert totals["net_profit"] == -630
    assert totals["roas"] == 0.8
    assert totals["cac"] == 100
    assert totals["roi_pct"] == -63
    assert channel["profit"] == -630
    assert totals["ctr_pct"] == 20
    assert totals["conversion_rate_pct"] == 10
    assert channel["lead_rate_pct"] == 8


def test_gemini_intake_retries_temporary_overload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from google import genai

    class TemporaryOverload(Exception):
        code = 503

    class FakeModels:
        attempts = 0

        def generate_content(self, **kwargs: object) -> object:
            assert kwargs["model"] == "gemini-3.5-flash-lite"
            self.attempts += 1
            if self.attempts < 3:
                raise TemporaryOverload("busy")
            return type("Response", (), {"text": '{"ready": true}'})()

    models = FakeModels()
    monkeypatch.setattr(llm_mod, "resolve_gemini_key", lambda: "test-key")
    monkeypatch.setattr(llm_mod.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        genai,
        "Client",
        lambda **_kwargs: type("Client", (), {"models": models})(),
    )

    result = llm_mod.generate_json_with_gemini(
        "prompt",
        "system",
        raise_on_error=True,
    )

    assert result == {"ready": True}
    assert models.attempts == 3
