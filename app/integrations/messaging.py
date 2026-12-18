from __future__ import annotations

import csv
import base64
import hashlib
import hmac
import html
import io
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from sqlalchemy.exc import IntegrityError

from app.db import db_session, json_loads
from app.integrations.providers import (
    EmailProviderAdapter,
    ProviderDispatchError,
    SmsProviderAdapter,
    resolve_provider_settings,
)
from app.orm_models import (
    CampaignContactRow,
    CampaignMessageRow,
    CreativeRow,
    ProviderMessageEventRow,
    utc_now_dt,
)

MAX_CONTACT_ROWS = 10000
REQUIRED_CSV_COLUMNS = {
    "email",
    "phone",
    "email_consent",
    "sms_consent",
    "consent_at",
    "consent_source",
}


class ContactCsvError(ValueError):
    pass


class MessageWebhookError(ValueError):
    pass


@dataclass
class ContactImportRecord:
    name: str
    email: str | None
    phone: str | None
    email_consent: bool
    sms_consent: bool
    consent_at: datetime | None
    consent_source: str


def _parse_consent(value: str, *, row_number: int, column: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"true", "yes", "1"}:
        return True
    if normalized in {"false", "no", "0"}:
        return False
    raise ContactCsvError(
        f"CSV row {row_number}: {column} must be true or false."
    )


def _parse_consent_at(value: str, *, row_number: int) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContactCsvError(
            f"CSV row {row_number}: consent_at must be an ISO-8601 datetime."
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContactCsvError(
            f"CSV row {row_number}: consent_at must include a timezone."
        )
    return parsed.astimezone(timezone.utc)


def verify_twilio_signature(
    *,
    request_url: str,
    form_fields: list[tuple[str, str]],
    signature: str,
    auth_token: str,
) -> bool:
    if not signature or not auth_token:
        return False
    signed_content = request_url + "".join(
        key + value for key, value in sorted(form_fields)
    )
    expected_signature = base64.b64encode(
        hmac.new(
            auth_token.encode("utf-8"),
            signed_content.encode("utf-8"),
            hashlib.sha1,
        ).digest()
    ).decode("ascii")
    return hmac.compare_digest(signature, expected_signature)


def verify_sendgrid_event_signature(
    *,
    raw_body: bytes,
    signature: str,
    timestamp: str,
    public_key_pem: str,
) -> bool:
    if not signature or not timestamp or not public_key_pem.strip():
        return False
    try:
        public_key = serialization.load_pem_public_key(
            public_key_pem.encode("utf-8")
        )
        signature_bytes = base64.b64decode(signature, validate=True)
        if not isinstance(public_key, EllipticCurvePublicKey):
            return False
        public_key.verify(
            signature_bytes,
            timestamp.encode("utf-8") + raw_body,
            ec.ECDSA(hashes.SHA256()),
        )
    except (ValueError, TypeError, InvalidSignature):
        return False
    return True


def _status_rank(status: str) -> int:
    return {
        "queued": 0,
        "sending": 1,
        "accepted": 2,
        "processed": 2,
        "deferred": 2,
        "sent": 3,
        "delivered": 4,
        "undelivered": 4,
        "failed": 4,
    }.get(status, -1)


def _apply_provider_status(
    message: CampaignMessageRow,
    *,
    status: str | None,
    error_message: str = "",
    occurred_at: datetime,
) -> None:
    if not status:
        return
    if _status_rank(status) > _status_rank(message.status):
        message.status = status
        message.provider_status_updated_at = occurred_at
        if status in {"failed", "undelivered"} and error_message:
            message.error_message = error_message[:1000]
        elif status == "delivered":
            message.error_message = ""
        message.updated_at = utc_now_dt()


def ingest_twilio_status(
    *,
    message_sid: str,
    message_status: str,
    error_code: str,
    error_message: str,
) -> bool:
    if not message_sid or message_status not in {
        "accepted",
        "queued",
        "sending",
        "sent",
        "delivered",
        "undelivered",
        "failed",
        "canceled",
    }:
        raise MessageWebhookError("Twilio status callback is missing a valid message SID or status.")
    event_id = f"{message_sid}:{message_status}:{error_code}"
    occurred_at = utc_now_dt()
    try:
        with db_session() as session:
            message = (
                session.query(CampaignMessageRow)
                .filter(
                    CampaignMessageRow.channel == "sms",
                    CampaignMessageRow.provider_message_id == message_sid,
                )
                .one_or_none()
            )
            if not message:
                return False
            duplicate = (
                session.query(ProviderMessageEventRow.id)
                .filter(
                    ProviderMessageEventRow.provider_name == "twilio",
                    ProviderMessageEventRow.provider_event_id == event_id,
                )
                .first()
            )
            if duplicate:
                return True
            session.add(
                ProviderMessageEventRow(
                    provider_name="twilio",
                    provider_event_id=event_id,
                    message_id=message.id,
                    event_type=message_status,
                    occurred_at=occurred_at,
                )
            )
            normalized_status = (
                "failed" if message_status == "canceled" else message_status
            )
            detail = error_message or error_code
            _apply_provider_status(
                message,
                status=normalized_status,
                error_message=detail,
                occurred_at=occurred_at,
            )
        return True
    except IntegrityError:
        return True


def ingest_sendgrid_events(events: list[dict[str, Any]]) -> dict[str, int]:
    accepted = 0
    ignored = 0
    status_by_event = {
        "processed": "accepted",
        "deferred": "deferred",
        "delivered": "delivered",
        "bounce": "failed",
        "dropped": "failed",
    }

    for event in events:
        event_id = event.get("sg_event_id")
        event_type = event.get("event")
        if not isinstance(event_id, str) or not event_id or not isinstance(event_type, str):
            raise MessageWebhookError("SendGrid event is missing its event ID or type.")

        custom_args = event.get("custom_args") or {}
        message_id = (
            custom_args.get("campaign_message_id")
            if isinstance(custom_args, dict)
            else None
        )
        if not isinstance(message_id, str) or not message_id:
            ignored += 1
            continue

        try:
            timestamp = int(event.get("timestamp"))
            occurred_at = datetime.fromtimestamp(timestamp, timezone.utc)
        except (TypeError, ValueError, OSError) as exc:
            raise MessageWebhookError("SendGrid event has an invalid timestamp.") from exc

        try:
            with db_session() as session:
                duplicate = (
                    session.query(ProviderMessageEventRow.id)
                    .filter(
                        ProviderMessageEventRow.provider_name == "sendgrid",
                        ProviderMessageEventRow.provider_event_id == event_id,
                    )
                    .first()
                )
                if duplicate:
                    accepted += 1
                    continue
                message = session.get(CampaignMessageRow, message_id)
                if not message or message.channel != "email":
                    ignored += 1
                    continue
                session.add(
                    ProviderMessageEventRow(
                        provider_name="sendgrid",
                        provider_event_id=event_id,
                        message_id=message.id,
                        event_type=event_type[:40],
                        occurred_at=occurred_at,
                    )
                )
                error_message = str(event.get("reason") or event.get("status") or "")
                _apply_provider_status(
                    message,
                    status=status_by_event.get(event_type),
                    error_message=error_message,
                    occurred_at=occurred_at,
                )
            accepted += 1
        except IntegrityError:
            accepted += 1
    return {"accepted": accepted, "ignored": ignored}


def parse_contact_csv(csv_text: str) -> tuple[list[ContactImportRecord], int, int]:
    reader = csv.DictReader(io.StringIO(csv_text), strict=True)
    normalized_headers = [(header or "").strip().lower() for header in (reader.fieldnames or [])]
    headers = set(normalized_headers)
    if len(headers) != len(normalized_headers):
        raise ContactCsvError("CSV contains duplicate column names.")
    missing_columns = REQUIRED_CSV_COLUMNS - headers
    if missing_columns:
        raise ContactCsvError(
            "CSV is missing required columns: " + ", ".join(sorted(missing_columns))
        )

    records: list[ContactImportRecord] = []
    seen_emails: set[str] = set()
    seen_phones: set[str] = set()
    excluded_unconsented = 0
    duplicate_rows = 0

    def rows():
        try:
            yield from enumerate(reader, start=2)
        except csv.Error as exc:
            raise ContactCsvError("CSV formatting or quoting is invalid.") from exc

    for row_number, raw_row in rows():
        if row_number > MAX_CONTACT_ROWS + 1:
            raise ContactCsvError(
                f"CSV exceeds the {MAX_CONTACT_ROWS} contact import limit."
            )
        if None in raw_row:
            raise ContactCsvError(
                f"CSV row {row_number}: contains more values than the header."
            )
        row = {
            (key or "").strip().lower(): (value or "").strip()
            for key, value in raw_row.items()
        }
        if not any(row.values()):
            continue

        email = row.get("email", "").lower() or None
        if email and (
            len(email) > 320
            or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
        ):
            raise ContactCsvError(f"CSV row {row_number}: email is invalid.")

        raw_phone = row.get("phone", "")
        phone = re.sub(r"[\s().-]", "", raw_phone) or None
        if phone and not re.fullmatch(r"\+[1-9]\d{7,14}", phone):
            raise ContactCsvError(
                f"CSV row {row_number}: phone must use E.164 format, such as +14155550123."
            )
        if not email and not phone:
            raise ContactCsvError(
                f"CSV row {row_number}: provide an email address or phone number."
            )

        email_consent = _parse_consent(
            row.get("email_consent", ""), row_number=row_number, column="email_consent"
        )
        sms_consent = _parse_consent(
            row.get("sms_consent", ""), row_number=row_number, column="sms_consent"
        )
        if email_consent and not email:
            raise ContactCsvError(
                f"CSV row {row_number}: email_consent requires an email address."
            )
        if sms_consent and not phone:
            raise ContactCsvError(
                f"CSV row {row_number}: sms_consent requires a phone number."
            )

        consent_at = None
        consent_source = row.get("consent_source", "")
        if email_consent or sms_consent:
            consent_at = _parse_consent_at(
                row.get("consent_at", ""), row_number=row_number
            )
            if not consent_source or len(consent_source) > 200:
                raise ContactCsvError(
                    f"CSV row {row_number}: consent_source is required and must be 200 characters or fewer."
                )
        else:
            excluded_unconsented += 1
            continue

        if email in seen_emails and email is not None:
            duplicate_rows += 1
            continue
        if phone in seen_phones and phone is not None:
            duplicate_rows += 1
            continue
        if email:
            seen_emails.add(email)
        if phone:
            seen_phones.add(phone)

        records.append(
            ContactImportRecord(
                name=row.get("name", "")[:160],
                email=email,
                phone=phone,
                email_consent=email_consent,
                sms_consent=sms_consent,
                consent_at=consent_at,
                consent_source=consent_source,
            )
        )
    return records, excluded_unconsented, duplicate_rows


def deliver_campaign_messages(message_ids: list[str], base_url: str) -> None:
    cfg = resolve_provider_settings()
    email_adapter = EmailProviderAdapter(cfg)
    sms_adapter = SmsProviderAdapter(cfg)

    for message_id in message_ids:
        with db_session() as session:
            delivery = session.get(CampaignMessageRow, message_id)
            if not delivery or delivery.status != "queued":
                continue
            contact = session.get(CampaignContactRow, delivery.contact_id)
            creative = session.get(CreativeRow, delivery.creative_id)
            if not contact or not creative:
                delivery.status = "failed"
                delivery.error_message = "Recipient or creative no longer exists."
                delivery.updated_at = utc_now_dt()
                continue

            if delivery.channel == "email":
                if not contact.email or not contact.email_consent or contact.email_unsubscribed:
                    delivery.status = "skipped"
                    delivery.error_message = "Email consent is missing or withdrawn."
                    delivery.updated_at = utc_now_dt()
                    continue
                recipient = contact.email
            elif delivery.channel == "sms":
                if not contact.phone or not contact.sms_consent or contact.sms_unsubscribed:
                    delivery.status = "skipped"
                    delivery.error_message = "SMS consent is missing or withdrawn."
                    delivery.updated_at = utc_now_dt()
                    continue
                recipient = contact.phone
            else:
                delivery.status = "failed"
                delivery.error_message = "Unsupported message channel."
                delivery.updated_at = utc_now_dt()
                continue

            delivery.status = "sending"
            delivery.updated_at = utc_now_dt()
            tracking_url = (
                f"{base_url}/t/{creative.tracking_code}?"
                f"{urlencode(json_loads(creative.utm_params_json, {}))}"
            )
            creative_metadata: dict[str, Any] = json_loads(
                creative.metadata_json, {}
            )
            subject = creative_metadata.get("subject") or creative.headline
            email_html_template = creative_metadata.get("email_html")
            if not isinstance(email_html_template, str):
                email_html_template = creative.body_text
            email_html = email_html_template.replace(
                "{{TRACKING_URL}}", tracking_url
            )
            email_plain = creative.body_text.replace(
                "{{TRACKING_URL}}", tracking_url
            )
            sms_body = creative.body_text.replace("{{TRACKING_URL}}", tracking_url)
            unsubscribe_url = f"{base_url}/unsubscribe/{contact.unsubscribe_token}"
            channel = delivery.channel

        try:
            if channel == "email":
                footer_html = (
                    '<p style="font-size:12px;color:#666;">'
                    f'<a href="{html.escape(tracking_url, quote=True)}">Shop now</a> · '
                    f'<a href="{html.escape(unsubscribe_url, quote=True)}">Unsubscribe</a>'
                    " from campaign email.</p>"
                )
                result = email_adapter.send_email(
                    recipient_email=recipient,
                    subject=subject,
                    html_body=email_html + footer_html,
                    plain_body=(
                        email_plain
                        + f"\n\nShop now: {tracking_url}"
                        + f"\nUnsubscribe: {unsubscribe_url}"
                    ),
                    unsubscribe_url=unsubscribe_url,
                    custom_args={"campaign_message_id": message_id},
                )
                provider_message_id = str(result.get("message_id", ""))
            else:
                result = sms_adapter.send_sms(
                    recipient_phone=recipient,
                    message=f"{sms_body} Reply STOP to opt out.",
                    status_callback=f"{base_url}/api/webhooks/twilio/status",
                )
                provider_message_id = str(result["message_id"])
        except ProviderDispatchError as exc:
            status = "failed"
            error_message = str(exc)
            provider_message_id = ""
        except RuntimeError as exc:
            status = "failed"
            error_message = str(exc)
            provider_message_id = ""
        else:
            status = "accepted"
            error_message = ""

        with db_session() as session:
            delivery = session.get(CampaignMessageRow, message_id)
            if delivery:
                delivery.status = status
                delivery.provider_message_id = provider_message_id
                delivery.error_message = error_message
                delivery.updated_at = utc_now_dt()
