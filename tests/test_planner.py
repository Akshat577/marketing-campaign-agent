from __future__ import annotations

import pytest

import app.agent.planner as planner
from app.models import CampaignCreateRequest


def _request(**overrides: object) -> CampaignCreateRequest:
    data: dict[str, object] = {
        "name": "Smart Bottle Launch",
        "product_name": "Smart Temperature Bottle",
        "product_description": "Stainless steel temperature display bottle.",
        "target_audience_size": 500000,
        "currency": "INR",
        "selling_price": 1499,
        "unit_cost": 550,
        "marketing_budget": 100000,
        "goal_type": "revenue",
        "goal_target": 749500,
        "channels": ["meta_facebook", "meta_instagram", "google_ads", "email", "sms"],
    }
    data.update(overrides)
    return CampaignCreateRequest.model_validate(data)


def test_unit_economics_are_calculated_deterministically() -> None:
    economics = planner.compute_unit_economics(_request())

    assert economics["gross_margin_per_unit"] == 949
    assert economics["gross_margin_pct"] == 63.3
    assert economics["break_even_units"] == 106
    assert economics["break_even_roas"] == 1.58
    assert economics["target_units_for_goal"] == 500
    assert economics["max_profitable_cac"] == 949
    assert economics["target_cac"] == 521.95


def test_unit_economics_include_entered_variable_and_fixed_costs() -> None:
    economics = planner.compute_unit_economics(
        _request(
            shipping_cost_per_unit=50,
            fulfillment_cost_per_unit=20,
            payment_processing_fee_percent=2,
            other_variable_cost_per_unit=10,
            one_time_campaign_cost=5000,
            sales_target_units=500,
        )
    )

    assert economics["payment_processing_fee_per_unit"] == 29.98
    assert economics["variable_cost_per_unit"] == 659.98
    assert economics["contribution_margin_per_unit"] == 839.02
    assert economics["break_even_units"] == 126
    assert economics["sales_target_units"] == 500
    assert economics["profit_at_sales_target"] == 314510


@pytest.mark.parametrize("duration", [1, 2, 30, 3650])
def test_schedule_spans_duration_and_conserves_budget(duration: int) -> None:
    request = _request(
        marketing_budget=100000.01,
        campaign_duration_days=duration,
        campaign_start_date="2026-03-01",
    )

    schedule = planner.build_campaign_schedule(request)
    phases = schedule["phases"]

    assert schedule["duration_days"] == duration
    assert schedule["start_date"] == "2026-03-01"
    assert phases[0]["start_day"] == 1
    assert phases[-1]["end_day"] == duration
    assert sum(phase["days"] for phase in phases) == duration
    assert all(
        phases[index]["end_day"] + 1 == phases[index + 1]["start_day"]
        for index in range(len(phases) - 1)
    )
    assert sum(phase["budget"] for phase in phases) == pytest.approx(100000.01)


def test_channel_allocations_deduplicate_channels_and_conserve_totals() -> None:
    request = _request(
        target_audience_size=123457,
        marketing_budget=100000.01,
        channels=[
            "meta_facebook",
            "meta_instagram",
            "google_ads",
            "email",
            "sms",
            "google_ads",
        ],
    )

    allocation = planner.allocate_channels(request)

    assert len(allocation) == 5
    assert len({item["channel"] for item in allocation}) == 5
    assert sum(item["targeted_audience"] for item in allocation) == 123457
    assert sum(item["allocated_budget"] for item in allocation) == pytest.approx(100000.01)


def test_custom_budget_weights_reallocate_without_changing_total() -> None:
    request = _request(channels=["meta_facebook", "google_ads", "email"])

    allocation = planner.allocate_channels(
        request,
        custom_budget_weights={"meta_facebook": 0.1, "google_ads": 0.7, "email": 0.2},
    )
    budget_by_channel = {item["channel"]: item["allocated_budget"] for item in allocation}

    assert sum(budget_by_channel.values()) == pytest.approx(request.marketing_budget)
    assert budget_by_channel["google_ads"] == pytest.approx(70000)
    assert budget_by_channel["meta_facebook"] == pytest.approx(10000)
    assert budget_by_channel["email"] == pytest.approx(20000)


def test_ai_budget_weights_are_normalized_into_deterministic_channel_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        planner,
        "generate_json_with_gemini",
        lambda *_args, **_kwargs: {
            "positioning": "Everyday temperature control.",
            "core_offer": "Smart hydration for every day.",
            "recommended_budget_weights": {
                "meta_facebook": 1,
                "google_ads": 4,
            },
        },
    )

    request = _request(channels=["meta_facebook", "google_ads"])
    strategy = planner.build_campaign_strategy(request)
    budget_by_channel = {
        item["channel"]: item["allocated_budget"]
        for item in strategy["channel_plan"]
    }

    assert budget_by_channel["meta_facebook"] == pytest.approx(20000)
    assert budget_by_channel["google_ads"] == pytest.approx(80000)
    assert sum(budget_by_channel.values()) == pytest.approx(request.marketing_budget)
    assert strategy["planner_source"] == planner.GEMINI_MODEL


def test_invalid_ai_budget_weights_use_built_in_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        planner,
        "generate_json_with_gemini",
        lambda *_args, **_kwargs: {
            "positioning": "Everyday temperature control.",
            "core_offer": "Smart hydration for every day.",
            "recommended_budget_weights": {
                "meta_facebook": float("inf"),
                "google_ads": -1,
            },
        },
    )

    request = _request(channels=["meta_facebook", "google_ads"])
    strategy = planner.build_campaign_strategy(request)
    budget_by_channel = {
        item["channel"]: item["allocated_budget"]
        for item in strategy["channel_plan"]
    }
    default_weights = {
        channel: planner.CHANNEL_BENCHMARKS[channel]["budget_weight"]
        for channel in request.channels
    }
    expected_google_share = default_weights["google_ads"] / sum(default_weights.values())

    assert budget_by_channel["google_ads"] == pytest.approx(
        request.marketing_budget * expected_google_share
    )
