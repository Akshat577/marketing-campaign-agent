from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest

from app.integrations.providers import (
    EmailProviderAdapter,
    GoogleAdsAdapter,
    MetaMarketingAdapter,
    ProviderDispatchError,
    SmsProviderAdapter,
)


def test_unconfigured_meta_is_unavailable_not_simulated() -> None:
    result = MetaMarketingAdapter({}).launch_campaign(
        channel="meta_facebook",
        campaign_name="Test",
        daily_budget=100,
        target_location="India",
    )

    assert result.mode == "unavailable"
    assert result.status == "requires_configuration"
    assert not result.external_campaign_id


def test_sendgrid_auth_failure_falls_back_to_configured_smtp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = httpx.Request("POST", "https://api.sendgrid.com/v3/mail/send")
    response = httpx.Response(401, request=request)
    monkeypatch.setattr(
        "app.integrations.providers.httpx.post",
        lambda *_args, **_kwargs: response,
    )
    sent: list[str] = []

    class FakeSMTP:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self) -> None:
            pass

        def login(self, *_args: object) -> None:
            pass

        def sendmail(self, _sender: str, recipients: list[str], _message: str) -> None:
            sent.extend(recipients)

    monkeypatch.setattr("app.integrations.providers.smtplib.SMTP", FakeSMTP)
    adapter = EmailProviderAdapter(
        {
            "sendgrid_api_key": "test-key",
            "smtp_host": "smtp.example",
            "smtp_username": "sender@example.com",
            "smtp_password": "test-password",
            "smtp_from_email": "sender@example.com",
        }
    )

    result = adapter.send_email(
        recipient_email="recipient@example.com",
        subject="Test",
        html_body="<p>Test</p>",
        plain_body="Test",
    )

    assert result["provider"] == "smtp"
    assert sent == ["recipient@example.com"]


def test_sendgrid_network_error_does_not_retry_delivery_via_smtp(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_request(*_args: object, **_kwargs: object) -> None:
        raise httpx.ConnectError("connection outcome uncertain")

    monkeypatch.setattr("app.integrations.providers.httpx.post", fail_request)
    smtp_calls: list[bool] = []

    class FakeSMTP:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            smtp_calls.append(True)

    monkeypatch.setattr("app.integrations.providers.smtplib.SMTP", FakeSMTP)
    adapter = EmailProviderAdapter(
        {
            "sendgrid_api_key": "test-key",
            "smtp_host": "smtp.example",
            "smtp_username": "sender@example.com",
            "smtp_password": "test-password",
            "smtp_from_email": "sender@example.com",
        }
    )

    with pytest.raises(ProviderDispatchError, match="network error"):
        adapter.send_email(
            recipient_email="recipient@example.com",
            subject="Test",
            html_body="<p>Test</p>",
            plain_body="Test",
        )
    assert smtp_calls == []


def test_provider_failure_does_not_fall_back_to_sandbox(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from zoneinfo import ZoneInfo

    def fail_request(*_args: object, **_kwargs: object) -> None:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr("app.integrations.providers.httpx.post", fail_request)
    adapter = MetaMarketingAdapter(
        {
            "meta_access_token": "test-token",
            "meta_ad_account_id": "act_123",
            "meta_page_id": "456",
        }
    )

    with pytest.raises(ProviderDispatchError, match="Meta campaign creation failed"):
        adapter.launch_campaign(
            channel="meta_facebook",
            campaign_name="Test",
            daily_budget=100,
            target_location="India",
            campaign_id="cmp_test",
            destination_url="https://shop.example/item",
            meta_image_url="https://shop.example/item.png",
            campaign_start_date=datetime.now(ZoneInfo("Asia/Kolkata")).date(),
            creatives=[
                {
                    "id": "creative-one",
                    "variant_name": "A",
                    "headline": "Product",
                    "body_text": "Shop now",
                }
            ],
        )


def test_meta_activation_enables_child_ads_before_adset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        calls.append((url, kwargs["data"]))
        return httpx.Response(
            200,
            json={"success": True},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr("app.integrations.providers.httpx.post", fake_post)
    adapter = MetaMarketingAdapter(
        {
            "meta_access_token": "test-token",
            "meta_ad_account_id": "act_123",
        }
    )

    adapter.enable_ad_children(
        {"adset_id": "200", "ad_ids": ["301", "302"]}
    )

    assert [url.rsplit("/", 1)[-1] for url, _ in calls] == ["301", "302", "200"]
    assert all(data == {"status": "ACTIVE"} for _, data in calls)


def test_meta_creates_complete_paused_draft_with_targeting_and_tracking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from zoneinfo import ZoneInfo

    calls: list[tuple[str, dict[str, str], dict[str, str]]] = []

    def fake_post(url: str, **kwargs: object) -> httpx.Response:
        calls.append((url, kwargs["data"], kwargs["headers"]))
        return httpx.Response(
            200,
            json={"id": str(100 + len(calls))},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr("app.integrations.providers.httpx.post", fake_post)
    adapter = MetaMarketingAdapter(
        {
            "meta_access_token": "test-token",
            "meta_ad_account_id": "act_123",
            "meta_page_id": "456",
        }
    )
    result = adapter.launch_campaign(
        channel="meta_facebook",
        campaign_name="Bottle Launch",
        daily_budget=100,
        target_location="India",
        campaign_id="cmp_test123",
        target_country_code="IN",
        target_audience_desc="Students and professionals aged 18–35",
        destination_url="https://shop.example/bottle",
        meta_image_url="https://shop.example/bottle.png",
        campaign_start_date=datetime.now(ZoneInfo("Asia/Kolkata")).date(),
        creatives=[
            {
                "id": "creative-one",
                "variant_name": "Launch Offer",
                "headline": "Smart Bottle",
                "body_text": "Check the temperature at a glance.",
                "tracking_code": "meta_a1",
                "utm_params": {"utm_source": "facebook"},
            }
        ],
    )

    assert [url.rsplit("/", 1)[-1] for url, _, _ in calls] == [
        "campaigns",
        "adsets",
        "adcreatives",
        "ads",
    ]
    assert all(
        "X-Client-Idempotent-Key" in headers for _, _, headers in calls
    )
    adset_payload = calls[1][1]
    targeting = json.loads(adset_payload["targeting"])
    assert targeting["geo_locations"]["countries"] == ["IN"]
    assert targeting["age_min"] == 18
    assert targeting["age_max"] == 35
    assert all(payload["status"] == "PAUSED" for _, payload, _ in calls if "status" in payload)
    creative_payload = calls[2][1]
    story = json.loads(creative_payload["object_story_spec"])
    assert story["page_id"] == "456"
    assert "utm_source=facebook" in story["link_data"]["link"]
    assert "ref=meta_a1" in story["link_data"]["link"]
    assert result.mode == "paused_draft"
    assert result.status == "paused_draft_ready"
    assert result.provider_resources["complete"] is True
    assert len(result.provider_resources["ad_ids"]) == 1


def test_google_search_draft_is_complete_and_paused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from zoneinfo import ZoneInfo

    adapter = GoogleAdsAdapter(
        {
            "google_ads_developer_token": "test-developer-token",
            "google_ads_customer_id": "123-456-7890",
            "google_ads_access_token": "test-access-token",
        }
    )
    calls: list[tuple[list[dict[str, Any]], bool]] = []

    def fake_mutate(
        operations: list[dict[str, Any]], *, validate_only: bool
    ) -> dict[str, Any]:
        calls.append((operations, validate_only))
        if validate_only:
            return {}
        result_keys = {
            "campaignBudgetOperation": "campaignBudgetResult",
            "campaignOperation": "campaignResult",
            "adGroupOperation": "adGroupResult",
            "adGroupAdOperation": "adGroupAdResult",
        }
        responses = []
        for index, operation in enumerate(operations):
            operation_type = next(key for key in operation if key.endswith("Operation"))
            result_key = result_keys.get(operation_type)
            if result_key:
                collection = {
                    "campaignBudgetResult": "campaignBudgets",
                    "campaignResult": "campaigns",
                    "adGroupResult": "adGroups",
                    "adGroupAdResult": "adGroupAds",
                }[result_key]
                responses.append(
                    {result_key: {"resourceName": f"customers/123/{collection}/{100 + index}"}}
                )
            else:
                responses.append({})
        return {"mutateOperationResponses": responses}

    monkeypatch.setattr(adapter, "_mutate", fake_mutate)
    monkeypatch.setattr(adapter, "_search", lambda _query: [])
    start_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    result = adapter.launch_campaign(
        campaign_name="Bottle Launch",
        allocated_budget=30000,
        target_location="India",
        campaign_id="cmp_test123",
        target_country_code="IN",
        destination_url="https://shop.example/bottle",
        campaign_start_date=start_date,
        campaign_duration_days=30,
        campaign_timezone="Asia/Kolkata",
        creatives=[
            {
                "id": "creative-one",
                "variant_name": "Search A",
                "headline": "Smart Temperature Bottle",
                "body_text": "Keeps drinks hot or cold.",
                "metadata": {
                    "keywords": ["smart water bottle"],
                    "headlines": [
                        "Smart Temperature Bottle",
                        "Hot Or Cold All Day",
                        "Shop The Bottle Today",
                    ],
                    "descriptions": [
                        "Check your drink temperature at a glance.",
                        "Shop the smart bottle online today.",
                    ],
                },
                "tracking_code": "google_a1",
                "utm_params": {"utm_source": "google"},
            }
        ],
    )

    assert len(calls) == 2
    assert calls[0][1] is True and calls[1][1] is False
    operations = calls[1][0]
    campaign = operations[1]["campaignOperation"]["create"]
    assert campaign["status"] == "PAUSED"
    assert campaign["startDate"] == start_date.strftime("%Y%m%d")
    assert campaign["endDate"] == (start_date + timedelta(days=29)).strftime("%Y%m%d")
    assert result.mode == "paused_draft"
    assert result.status == "paused_draft_ready"
    assert result.provider_resources["complete"] is True
    assert result.provider_resources["ad_group_ad_resource_names"]
    ad_operation = next(
        item["adGroupAdOperation"]["create"]
        for item in operations
        if "adGroupAdOperation" in item
    )
    assert ad_operation["status"] == "PAUSED"
    assert "utm_source=google" in ad_operation["ad"]["finalUrls"][0]


def test_google_retry_recovers_existing_complete_paused_campaign(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from zoneinfo import ZoneInfo

    adapter = GoogleAdsAdapter(
        {
            "google_ads_developer_token": "test-developer-token",
            "google_ads_customer_id": "123",
            "google_ads_access_token": "test-access-token",
        }
    )
    searches: list[str] = []

    def fake_search(query: str) -> list[dict[str, Any]]:
        searches.append(query)
        if len(searches) == 1:
            return [
                {
                    "campaign": {
                        "id": "456",
                        "resourceName": "customers/123/campaigns/456",
                        "status": "PAUSED",
                    }
                }
            ]
        return [
            {
                "campaign": {"campaignBudget": "customers/123/campaignBudgets/789"},
                "adGroup": {"resourceName": "customers/123/adGroups/654"},
                "adGroupAd": {"resourceName": "customers/123/adGroupAds/321"},
            }
        ]

    monkeypatch.setattr(adapter, "_search", fake_search)
    monkeypatch.setattr(
        adapter,
        "_mutate",
        lambda *_args, **_kwargs: pytest.fail("Retry must not create duplicate Google resources."),
    )
    start_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()

    result = adapter.launch_campaign(
        campaign_name="Bottle Launch",
        allocated_budget=30000,
        target_location="India",
        campaign_id="cmp_test123",
        destination_url="https://shop.example/bottle",
        campaign_start_date=start_date,
        creatives=[
            {
                "id": "creative-one",
                "variant_name": "Search A",
                "headline": "Smart Bottle",
                "body_text": "Shop the smart bottle.",
                "metadata": {
                    "keywords": ["smart bottle"],
                    "headlines": ["Smart Bottle", "Shop Smart Bottle", "Bottle Deals"],
                    "descriptions": ["Shop the smart bottle now.", "Track temperature today."],
                },
                "tracking_code": "google_a1",
                "utm_params": {},
            }
        ],
    )

    assert len(searches) == 2
    assert "cmp_test123" in searches[0]
    assert result.external_campaign_id == "456"
    assert result.provider_resources["complete"] is True
    assert result.provider_resources["ad_group_ad_resource_names"] == [
        "customers/123/adGroupAds/321"
    ]


def test_google_enables_children_separately_before_campaign(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = GoogleAdsAdapter(
        {
            "google_ads_developer_token": "test-developer-token",
            "google_ads_customer_id": "123",
            "google_ads_access_token": "test-access-token",
        }
    )
    calls: list[tuple[list[dict[str, Any]], bool]] = []

    def fake_mutate(
        operations: list[dict[str, Any]], *, validate_only: bool
    ) -> dict[str, Any]:
        calls.append((operations, validate_only))
        return {}

    monkeypatch.setattr(adapter, "_mutate", fake_mutate)
    resources = {
        "campaign_resource_name": "customers/123/campaigns/1",
        "ad_group_resource_name": "customers/123/adGroups/2",
        "ad_group_ad_resource_names": ["customers/123/adGroupAds/3"],
    }

    adapter.enable_ad_children(resources)
    adapter.enable_campaign(resources)

    assert [validate_only for _, validate_only in calls] == [True, False, True, False]
    assert "adGroupOperation" in calls[0][0][0]
    assert "adGroupAdOperation" in calls[0][0][1]
    assert calls[2][0][0]["campaignOperation"]["update"]["status"] == "ENABLED"


def test_email_provider_readiness_does_not_claim_a_send() -> None:
    result = EmailProviderAdapter(
        {"sendgrid_api_key": "test-key", "smtp_from_email": "offers@example.com"}
    ).launch_campaign(campaign_name="Test")

    assert result.mode == "provider_ready"
    assert result.status == "ready_to_send"
    assert not result.external_campaign_id
    assert "no email was sent" in result.message.lower()


def test_sendgrid_email_includes_one_click_unsubscribe_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_post(*_args: object, **kwargs: object) -> httpx.Response:
        captured.update(kwargs)
        return httpx.Response(
            202,
            headers={"X-Message-Id": "provider-message-id"},
            request=httpx.Request("POST", "https://api.sendgrid.com/v3/mail/send"),
        )

    monkeypatch.setattr("app.integrations.providers.httpx.post", fake_post)
    adapter = EmailProviderAdapter(
        {
            "sendgrid_api_key": "test-key",
            "smtp_from_email": "offers@example.com",
        }
    )

    result = adapter.send_email(
        recipient_email="customer@example.com",
        subject="A launch offer",
        html_body="<p>Offer</p>",
        plain_body="Offer",
        unsubscribe_url="https://campaign.example/unsubscribe/opaque-token",
    )

    request_body = captured["json"]
    assert result["message_id"] == "provider-message-id"
    assert request_body["headers"] == {
        "List-Unsubscribe": "<https://campaign.example/unsubscribe/opaque-token>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }


def test_twilio_sms_posts_message_and_returns_provider_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_post(*_args: object, **kwargs: object) -> httpx.Response:
        captured.update(kwargs)
        return httpx.Response(
            201,
            json={"sid": "SM-provider-message-id"},
            request=httpx.Request(
                "POST",
                "https://api.twilio.com/2010-04-01/Accounts/ACtest/Messages.json",
            ),
        )

    monkeypatch.setattr("app.integrations.providers.httpx.post", fake_post)
    adapter = SmsProviderAdapter(
        {
            "twilio_account_sid": "ACtest",
            "twilio_auth_token": "test-token",
            "twilio_from_number": "+14155550999",
        }
    )

    result = adapter.send_sms(
        recipient_phone="+14155550101",
        message="Launch offer. Reply STOP to opt out.",
    )

    assert result["message_id"] == "SM-provider-message-id"
    assert captured["data"] == {
        "To": "+14155550101",
        "From": "+14155550999",
        "Body": "Launch offer. Reply STOP to opt out.",
    }
    assert captured["auth"] == ("ACtest", "test-token")
