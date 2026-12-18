from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

from app.config import get_gemini_api_key
from app.db import db_session
from app.orm_models import SettingRow
from app.security import decrypt_setting_value

GEMINI_MODEL = "gemini-3.5-flash-lite"
logger = logging.getLogger(__name__)


class AIConfigurationError(RuntimeError):
    """Raised when a required AI provider is not configured."""


class AIExecutionError(RuntimeError):
    """Raised when a configured AI provider request fails or returns invalid output."""


def resolve_gemini_key() -> str:
    with db_session() as session:
        row = session.get(SettingRow, "gemini_api_key")
        if row and row.value.strip():
            return decrypt_setting_value(row.key, row.value.strip())
    return get_gemini_api_key()


def require_gemini_key() -> str:
    api_key = resolve_gemini_key()
    if not api_key:
        raise AIConfigurationError(
            "GEMINI_API_KEY is required for this AI operation."
        )
    return api_key


def generate_json_with_gemini(
    prompt: str,
    system_instruction: str,
    *,
    raise_on_error: bool = False,
) -> dict[str, Any] | None:
    """Call Gemini when configured, optionally surfacing provider and response errors."""
    if raise_on_error:
        api_key = require_gemini_key()
    else:
        api_key = resolve_gemini_key()
        if not api_key:
            return None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        for attempt in range(3):
            try:
                response = client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        temperature=0.7,
                    ),
                )
                break
            except Exception as exc:
                if (
                    not raise_on_error
                    or getattr(exc, "code", None) != 503
                    or attempt == 2
                ):
                    raise
                time.sleep(2**attempt)
        raw = (response.text or "").strip()
        if not raw:
            if raise_on_error:
                raise AIExecutionError("Gemini returned an empty response.")
            return None
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        payload = match.group(0) if match else raw
        parsed = json.loads(payload)
        if isinstance(parsed, dict):
            return parsed
        if raise_on_error:
            raise AIExecutionError("Gemini returned JSON in an unexpected format.")
        return None
    except (AIConfigurationError, AIExecutionError):
        raise
    except Exception as exc:
        if raise_on_error:
            message = str(exc).replace(api_key, "[redacted]")
            raise AIExecutionError(
                f"Gemini request failed ({type(exc).__name__}): {message}"
            ) from exc
        logger.warning(
            "Gemini request failed (%s); using the built-in fallback.",
            type(exc).__name__,
        )
        return None
