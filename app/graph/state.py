from __future__ import annotations

from typing import Any, TypedDict


class CampaignGraphState(TypedDict, total=False):
    campaign_id: str
    request_payload: dict[str, Any]
    strategy: dict[str, Any]
    creatives: list[dict[str, Any]]
    approved: bool
    approval_notes: str
    launch_results: list[dict[str, Any]]
    analytics: dict[str, Any]
    recommendations: list[dict[str, Any]]
    stage: str
