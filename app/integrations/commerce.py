from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError

from app.config import get_commerce_webhook_secret
from app.db import db_session
from app.models import CommerceOrderEventRequest
from app.orm_models import CampaignRow, CommerceOrderEventRow, CreativeRow, SettingRow
from app.security import decrypt_setting_value


@dataclass
class CommerceWebhookError(Exception):
    status_code: int
    detail: str


def resolve_commerce_webhook_secret() -> str:
    with db_session() as session:
        row = session.get(SettingRow, "commerce_webhook_secret")
        if row and row.value.strip():
            return decrypt_setting_value(row.key, row.value.strip())
    return get_commerce_webhook_secret()


def verify_commerce_webhook_signature(raw_body: bytes, signature: str) -> None:
    secret = resolve_commerce_webhook_secret()
    if not secret:
        raise CommerceWebhookError(503, "Commerce order webhook is not configured.")
    if not _signature_matches(raw_body, signature, secret):
        raise CommerceWebhookError(401, "Invalid commerce webhook signature.")


def _signature_matches(raw_body: bytes, signature: str, secret: str) -> bool:
    provided = signature.removeprefix("sha256=").strip()
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return bool(provided) and hmac.compare_digest(provided, expected)


def ingest_commerce_order_event(
    event: CommerceOrderEventRequest,
    *,
    raw_body: bytes,
    signature: str,
) -> dict[str, object]:
    verify_commerce_webhook_signature(raw_body, signature)

    payload_hash = hashlib.sha256(raw_body).hexdigest()
    source_name = "custom_webhook"
    try:
        with db_session() as session:
            existing = (
                session.query(CommerceOrderEventRow)
                .filter(
                    CommerceOrderEventRow.source_name == source_name,
                    CommerceOrderEventRow.external_event_id == event.event_id,
                )
                .one_or_none()
            )
            if existing:
                if existing.payload_sha256 != payload_hash:
                    raise CommerceWebhookError(
                        409,
                        "This provider event ID was already used with a different payload.",
                    )
                return {"accepted": True, "duplicate": True, "attributed": bool(existing.campaign_id)}

            paid_order = None
            if event.event_type == "paid":
                paid_order = (
                    session.query(CommerceOrderEventRow)
                    .filter(
                        CommerceOrderEventRow.source_name == source_name,
                        CommerceOrderEventRow.order_id == event.order_id,
                        CommerceOrderEventRow.event_type == "paid",
                    )
                    .order_by(CommerceOrderEventRow.id.asc())
                    .first()
                )
                if paid_order:
                    same_payment = (
                        round(float(paid_order.amount), 2) == round(event.amount, 2)
                        and paid_order.currency == event.currency
                        and int(paid_order.quantity) == event.quantity
                    )
                    if not same_payment:
                        raise CommerceWebhookError(
                            409,
                            "This order already has a paid event with different amount, currency, or quantity.",
                        )
                    return {
                        "accepted": True,
                        "duplicate": True,
                        "duplicate_order": True,
                        "attributed": bool(paid_order.campaign_id),
                    }
            else:
                paid_order = (
                    session.query(CommerceOrderEventRow)
                    .filter(
                        CommerceOrderEventRow.source_name == source_name,
                        CommerceOrderEventRow.order_id == event.order_id,
                        CommerceOrderEventRow.event_type == "paid",
                    )
                    .order_by(CommerceOrderEventRow.id.asc())
                    .first()
                )
                if not paid_order:
                    raise CommerceWebhookError(
                        409,
                        "A refund cannot be reconciled until its paid order event is received.",
                    )
                if paid_order.currency != event.currency:
                    raise CommerceWebhookError(
                        422,
                        "Refund currency does not match the original paid order.",
                    )
                if (
                    event.tracking_code
                    and event.tracking_code != paid_order.tracking_code
                ):
                    raise CommerceWebhookError(
                        422,
                        "Refund tracking code does not match the original paid order.",
                    )
                prior_refunds = (
                    session.query(CommerceOrderEventRow)
                    .filter(
                        CommerceOrderEventRow.source_name == source_name,
                        CommerceOrderEventRow.order_id == event.order_id,
                        CommerceOrderEventRow.event_type == "refund",
                    )
                    .all()
                )
                refunded_amount = sum(float(refund.amount) for refund in prior_refunds)
                if round(refunded_amount + event.amount, 2) > round(
                    float(paid_order.amount), 2
                ):
                    raise CommerceWebhookError(
                        422,
                        "Refund amount exceeds the remaining paid order balance.",
                    )

            creative = None
            tracking_code = event.tracking_code or ""
            if event.event_type == "refund" and paid_order:
                tracking_code = paid_order.tracking_code
                campaign_id = paid_order.campaign_id
                creative_id = paid_order.creative_id
                channel = paid_order.channel
            elif tracking_code:
                creative = (
                    session.query(CreativeRow)
                    .filter(CreativeRow.tracking_code == tracking_code)
                    .one_or_none()
                )
                if not creative:
                    raise CommerceWebhookError(422, "Unknown campaign tracking code.")
                campaign = session.get(CampaignRow, creative.campaign_id)
                if campaign and campaign.currency != event.currency:
                    raise CommerceWebhookError(
                        422,
                        "Order currency does not match the attributed campaign currency.",
                    )
                campaign_id = creative.campaign_id
                creative_id = creative.id
                channel = creative.channel
            else:
                campaign_id = None
                creative_id = None
                channel = "unattributed"

            session.add(
                CommerceOrderEventRow(
                    source_name=source_name,
                    external_event_id=event.event_id,
                    order_id=event.order_id,
                    event_type=event.event_type,
                    campaign_id=campaign_id,
                    creative_id=creative_id,
                    tracking_code=tracking_code,
                    channel=channel,
                    amount=event.amount,
                    currency=event.currency,
                    quantity=event.quantity,
                    payload_sha256=payload_hash,
                    occurred_at=event.occurred_at,
                )
            )
            session.flush()
            return {
                "accepted": True,
                "duplicate": False,
                "attributed": bool(campaign_id),
            }
    except IntegrityError:
        with db_session() as session:
            existing = (
                session.query(CommerceOrderEventRow)
                .filter(
                    CommerceOrderEventRow.source_name == source_name,
                    CommerceOrderEventRow.external_event_id == event.event_id,
                )
                .one_or_none()
            )
            if existing and existing.payload_sha256 == payload_hash:
                return {
                    "accepted": True,
                    "duplicate": True,
                    "attributed": bool(existing.campaign_id),
                }
            if existing:
                raise CommerceWebhookError(
                    409,
                    "This provider event ID was already used with a different payload.",
                )
        raise
