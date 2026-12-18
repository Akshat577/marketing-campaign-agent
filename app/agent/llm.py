from __future__ import annotations

import json
import re
from typing import Any

from app.config import get_gemini_api_key
from app.db import db_session


def resolve_gemini_key() -> str:
    with db_session() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'gemini_api_key'"
        ).fetchone()
        if row and row["value"].strip():
            return row["value"].strip()
    return get_gemini_api_key()


def generate_json_with_gemini(prompt: str, system_instruction: str) -> dict[str, Any] | None:
    """Call Gemini if an API key is configured; return None cleanly when unavailable."""
    api_key = resolve_gemini_key()
    if not api_key:
        return None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                response_mime_type="application/json",
                temperature=0.7,
            ),
        )
        raw = (response.text or "").strip()
        if not raw:
            return None
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        payload = match.group(0) if match else raw
        parsed = json.loads(payload)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None
