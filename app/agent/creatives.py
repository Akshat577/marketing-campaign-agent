from __future__ import annotations

import html
import secrets
import textwrap
from typing import Any

from app.agent.llm import generate_json_with_gemini
from app.agent.planner import format_currency
from app.models import CampaignCreateRequest


def generate_tracking_code(prefix: str) -> str:
    short = secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:7].lower()
    return f"{prefix}_{short}"


def _wrap_lines(text: str, width: int, max_lines: int) -> list[str]:
    lines = textwrap.wrap(text.strip(), width=width)
    if len(lines) <= max_lines:
        return lines
    clipped = lines[:max_lines]
    clipped[-1] = clipped[-1][: max(0, width - 3)].rstrip() + "..."
    return clipped


def render_ad_poster_svg(
    *,
    platform: str,
    product_name: str,
    headline: str,
    subcopy: str,
    price_label: str,
    cta_text: str,
    accent_a: str,
    accent_b: str,
) -> str:
    """Create a crisp scalable SVG creative asset suitable for Meta FB/IG previews & download."""
    is_story = "Story" in platform or "Instagram" in platform
    width, height = (720, 720)
    badge = html.escape(platform.upper())
    prod = html.escape(_wrap_lines(product_name, 48, 1)[0] if product_name.strip() else "")
    head_lines = _wrap_lines(headline, 24, 3)
    sub_lines = _wrap_lines(subcopy, 38, 3)
    price = html.escape(price_label)
    cta = html.escape(cta_text[:24])

    head_tspans = "".join(
        f'<tspan x="56" dy="{0 if i == 0 else 52}">{html.escape(line)}</tspan>'
        for i, line in enumerate(head_lines)
    )
    sub_tspans = "".join(
        f'<tspan x="56" dy="{0 if i == 0 else 30}">{html.escape(line)}</tspan>'
        for i, line in enumerate(sub_lines)
    )
    accent_ring = "#38bdf8" if not is_story else "#f472b6"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" height="100%">
  <defs>
    <linearGradient id="bgGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{accent_a}"/>
      <stop offset="100%" stop-color="{accent_b}"/>
    </linearGradient>
    <linearGradient id="btnGrad" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="100%" stop-color="#e2e8f0"/>
    </linearGradient>
  </defs>
  <rect width="{width}" height="{height}" rx="28" fill="url(#bgGrad)"/>
  <circle cx="620" cy="110" r="140" fill="{accent_ring}" opacity="0.18"/>
  <circle cx="110" cy="640" r="160" fill="#ffffff" opacity="0.08"/>
  <rect x="44" y="42" width="240" height="38" rx="19" fill="#0f172a" fill-opacity="0.45"/>
  <text x="164" y="67" text-anchor="middle" fill="#f8fafc" font-family="Inter,system-ui,sans-serif" font-size="14" font-weight="700" letter-spacing="1.4">{badge}</text>
  <rect x="510" y="40" width="166" height="44" rx="22" fill="#facc15"/>
  <text x="593" y="68" text-anchor="middle" fill="#0f172a" font-family="Inter,system-ui,sans-serif" font-size="20" font-weight="800">{price}</text>
  <text x="56" y="156" fill="#cbd5e1" font-family="Inter,system-ui,sans-serif" font-size="20" font-weight="600" letter-spacing="0.5">{prod}</text>
  <text x="56" y="236" fill="#ffffff" font-family="Inter,system-ui,sans-serif" font-size="44" font-weight="800">{head_tspans}</text>
  <text x="56" y="430" fill="#e2e8f0" font-family="Inter,system-ui,sans-serif" font-size="22" font-weight="500">{sub_tspans}</text>
  <rect x="56" y="576" width="290" height="68" rx="16" fill="url(#btnGrad)"/>
  <text x="201" y="618" text-anchor="middle" fill="#0f172a" font-family="Inter,system-ui,sans-serif" font-size="22" font-weight="800">{cta} →</text>
  <text x="664" y="620" text-anchor="end" fill="#e2e8f0" font-family="Inter,system-ui,sans-serif" font-size="15" opacity="0.85">Limited Launch Offer</text>
</svg>"""


def build_email_html(
    *,
    product_name: str,
    headline: str,
    body_paragraphs: list[str],
    price_label: str,
    cta_text: str,
    tracking_placeholder: str = "{{TRACKING_URL}}",
) -> str:
    paras_html = "".join(
        f'<p style="margin:0 0 14px;color:#334155;font-size:15px;line-height:1.6;">{html.escape(p)}</p>'
        for p in body_paragraphs
    )
    return f"""<div style="font-family:Inter,Arial,sans-serif;max-width:580px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;">
  <div style="background:linear-gradient(135deg,#0f172a,#1e3a8a);padding:28px 28px 24px;color:#ffffff;">
    <div style="font-size:12px;letter-spacing:1.2px;text-transform:uppercase;color:#93c5fd;font-weight:700;">Launch Spotlight • {html.escape(product_name)}</div>
    <h1 style="margin:10px 0 8px;font-size:24px;line-height:1.25;color:#ffffff;">{html.escape(headline)}</h1>
    <span style="display:inline-block;background:#facc15;color:#0f172a;font-weight:800;font-size:14px;padding:5px 12px;border-radius:999px;">Launch Price: {html.escape(price_label)}</span>
  </div>
  <div style="padding:26px 28px;">
    {paras_html}
    <div style="margin:24px 0 12px;">
      <a href="{tracking_placeholder}" style="display:inline-block;background:#2563eb;color:#ffffff;text-decoration:none;font-weight:700;font-size:15px;padding:13px 24px;border-radius:10px;">{html.escape(cta_text)}</a>
    </div>
    <p style="margin:14px 0 0;font-size:12px;color:#64748b;">Track link: <a href="{tracking_placeholder}" style="color:#2563eb;">{tracking_placeholder}</a></p>
  </div>
</div>"""


def generate_creatives_for_campaign(
    req: CampaignCreateRequest,
    strategy: dict[str, Any],
) -> list[dict[str, Any]]:
    price_str = format_currency(req.selling_price, req.currency)
    core_offer = strategy.get("core_offer") or f"Introducing {req.product_name} at {price_str}"
    channels = list(dict.fromkeys(req.channels))

    llm_prompt = f"""
Generate persuasive, platform-native marketing creatives JSON for:
- Product: {req.product_name}
- Description: {req.product_description}
- Target Audience: {req.target_audience_desc}
- Price: {price_str}
- Core Offer: {core_offer}
- Owner Notes: {req.marketing_notes or 'None'}
- Channels needed: {', '.join(channels)}

Return JSON containing ONLY keys for requested channels:
- "meta_facebook": list of 2 objects {{ "variant_name", "headline", "body_text", "cta_text", "poster_subcopy", "hashtags" }}
- "meta_instagram": list of 2 objects {{ "variant_name", "headline", "body_text", "cta_text", "poster_subcopy", "hashtags" }}
- "google_ads": list of 2 objects {{ "variant_name", "headlines": [3 strings <=30 chars], "descriptions": [2 strings <=90 chars], "keywords": [5 strings], "display_path", "cta_text" }}
- "email": list of 2 objects {{ "variant_name", "subject", "preview_text", "headline", "paragraphs": [2-3 strings], "cta_text" }}
- "sms": list of 2 objects {{ "variant_name", "message_body" (max 110 chars so a tracking URL fits in 160 chars), "cta_text" }}
"""
    ai_creatives = generate_json_with_gemini(
        llm_prompt,
        "You are an expert direct-response copywriter across Meta Ads, Google Search Ads, Email, and SMS.",
    ) or {}

    results: list[dict[str, Any]] = []

    if "meta_facebook" in channels:
        fb_variants = ai_creatives.get("meta_facebook") or [
            {
                "variant_name": "FB Feed • Benefit Hook",
                "headline": f"Meet {req.product_name} — Built to Deliver More",
                "body_text": (
                    f"Tired of settling for less? {req.product_name} brings {req.product_description[:140]} "
                    f"right to your daily routine. Grab yours at just {price_str} during our launch window."
                ),
                "cta_text": "Shop Launch Offer",
                "poster_subcopy": req.product_description[:105],
                "hashtags": f"#{req.product_name.replace(' ', '')} #LaunchOffer #SmartChoice",
            },
            {
                "variant_name": "FB Feed • Value & Urgency",
                "headline": f"Launch Price {price_str}: {req.product_name}",
                "body_text": (
                    f"Designed for {req.target_audience_desc}. Experience the difference from day one with "
                    f"{req.product_name}. Limited initial batch available now."
                ),
                "cta_text": "Claim Offer Now",
                "poster_subcopy": f"Engineered for {req.target_audience_desc[:80]}",
                "hashtags": "#NewLaunch #LimitedStock #BestValue",
            },
        ]
        palettes = [("#0f172a", "#1d4ed8"), ("#1e1b4b", "#0f766e")]
        for idx, item in enumerate(fb_variants[:2]):
            a, b = palettes[idx % len(palettes)]
            headline = str(item.get("headline") or f"Discover {req.product_name}")
            body_text = str(item.get("body_text") or req.product_description)
            cta_text = str(item.get("cta_text") or "Learn More")
            subcopy = str(item.get("poster_subcopy") or req.product_description[:100])
            svg = render_ad_poster_svg(
                platform="Facebook Feed Ad",
                product_name=req.product_name,
                headline=headline,
                subcopy=subcopy,
                price_label=price_str,
                cta_text=cta_text,
                accent_a=a,
                accent_b=b,
            )
            results.append(
                {
                    "channel": "meta_facebook",
                    "variant_name": str(item.get("variant_name") or f"FB Variant {idx + 1}"),
                    "headline": headline,
                    "body_text": body_text,
                    "cta_text": cta_text,
                    "metadata": {
                        "placement": "Facebook Feed & Marketplace",
                        "hashtags": item.get("hashtags", ""),
                    },
                    "svg_markup": svg,
                    "tracking_code": generate_tracking_code("fb"),
                }
            )

    if "meta_instagram" in channels:
        ig_variants = ai_creatives.get("meta_instagram") or [
            {
                "variant_name": "IG Feed • Visual Spotlight",
                "headline": f"Upgrade Today with {req.product_name}",
                "body_text": (
                    f"Everything you wanted, now at {price_str}. {req.product_description[:120]} "
                    f"Tap the link in bio / ad button to lock in launch pricing."
                ),
                "cta_text": "Get Launch Access",
                "poster_subcopy": f"Now at {price_str} • Tap to explore",
                "hashtags": "#InstagramLaunch #TrendingNow #MustHave",
            },
            {
                "variant_name": "IG Stories • Fast Hook",
                "headline": f"Stop Scrolling: {req.product_name} Is Here",
                "body_text": (
                    f"Made for {req.target_audience_desc}. Launch price {price_str} — tap below to see why "
                    f"early buyers are switching."
                ),
                "cta_text": "Tap To Explore",
                "poster_subcopy": "Fast setup • Built for everyday results",
                "hashtags": "#ReelOffer #NewDrop #ShopNow",
            },
        ]
        palettes = [("#4c1d95", "#db2777"), ("#831843", "#ea580c")]
        for idx, item in enumerate(ig_variants[:2]):
            a, b = palettes[idx % len(palettes)]
            headline = str(item.get("headline") or f"Try {req.product_name}")
            body_text = str(item.get("body_text") or req.product_description)
            cta_text = str(item.get("cta_text") or "Shop Now")
            subcopy = str(item.get("poster_subcopy") or req.product_description[:100])
            svg = render_ad_poster_svg(
                platform="Instagram Ad",
                product_name=req.product_name,
                headline=headline,
                subcopy=subcopy,
                price_label=price_str,
                cta_text=cta_text,
                accent_a=a,
                accent_b=b,
            )
            results.append(
                {
                    "channel": "meta_instagram",
                    "variant_name": str(item.get("variant_name") or f"IG Variant {idx + 1}"),
                    "headline": headline,
                    "body_text": body_text,
                    "cta_text": cta_text,
                    "metadata": {
                        "placement": "Instagram Feed & Stories",
                        "hashtags": item.get("hashtags", ""),
                    },
                    "svg_markup": svg,
                    "tracking_code": generate_tracking_code("ig"),
                }
            )

    if "google_ads" in channels:
        g_variants = ai_creatives.get("google_ads") or [
            {
                "variant_name": "Search RSA • High-Intent",
                "headlines": [
                    f"{req.product_name[:22]} Launch",
                    f"Only {price_str} Today",
                    "Official Store Offer",
                ],
                "descriptions": [
                    f"{req.product_description[:72]}. Order today at {price_str}.",
                    "Fast dispatch & launch benefits. Reserve your unit in 30 seconds.",
                ],
                "keywords": [
                    f"buy {req.product_name.lower()}",
                    f"{req.product_name.lower()} price",
                    f"best {req.product_name.lower()}",
                    f"{req.product_name.lower()} online",
                    f"{req.product_name.lower()} review",
                ],
                "display_path": "launch/offer",
                "cta_text": "Visit Official Offer",
            },
            {
                "variant_name": "Search RSA • Value & Benefit",
                "headlines": [
                    f"Best {req.product_name[:20]} Deal",
                    f"Save On {req.product_name[:18]}",
                    "Limited Launch Batch",
                ],
                "descriptions": [
                    f"Built for {req.target_audience_desc[:56]}. See full specs & launch pricing.",
                    f"Get {req.product_name} at {price_str}. Click to claim priority interest.",
                ],
                "keywords": [
                    f"{req.product_name.lower()} discount",
                    f"{req.product_name.lower()} deal",
                    f"top rated {req.product_name.lower()}",
                ],
                "display_path": "deals/now",
                "cta_text": "Check Availability",
            },
        ]
        for idx, item in enumerate(g_variants[:2]):
            headlines = [str(h)[:30] for h in (item.get("headlines") or [])][:3]
            descriptions = [str(d)[:90] for d in (item.get("descriptions") or [])][:2]
            results.append(
                {
                    "channel": "google_ads",
                    "variant_name": str(item.get("variant_name") or f"Google RSA {idx + 1}"),
                    "headline": " | ".join(headlines),
                    "body_text": " ".join(descriptions),
                    "cta_text": str(item.get("cta_text") or "Learn More"),
                    "metadata": {
                        "headlines": headlines,
                        "descriptions": descriptions,
                        "keywords": item.get("keywords") or [],
                        "display_path": item.get("display_path", "launch"),
                    },
                    "svg_markup": "",
                    "tracking_code": generate_tracking_code("ga"),
                }
            )

    if "email" in channels:
        e_variants = ai_creatives.get("email") or [
            {
                "variant_name": "Email • Launch Announcement",
                "subject": f"Introducing {req.product_name} — Special Launch Price {price_str}",
                "preview_text": f"See how {req.product_name} solves everyday friction for {price_str}.",
                "headline": f"Meet the All-New {req.product_name}",
                "paragraphs": [
                    f"Hi there — we're thrilled to introduce {req.product_name}, crafted specifically for {req.target_audience_desc}.",
                    f"{req.product_description} Today you can lock in our launch price of {price_str} before the introductory batch sells out.",
                ],
                "cta_text": f"Explore {req.product_name} Now",
            },
            {
                "variant_name": "Email • Offer Reminder",
                "subject": f"Don't miss out: {req.product_name} at {price_str}",
                "preview_text": "Priority launch access closes soon — register your interest.",
                "headline": f"Ready to Try {req.product_name}?",
                "paragraphs": [
                    f"In case you missed yesterday's launch note, {req.product_name} is available at our introductory rate of {price_str}.",
                    "Click below to inspect the offer and reserve your spot in one click.",
                ],
                "cta_text": "Claim Launch Access",
            },
        ]
        for idx, item in enumerate(e_variants[:2]):
            subject = str(item.get("subject") or f"Launch: {req.product_name}")
            headline = str(item.get("headline") or subject)
            paragraphs = [str(p) for p in (item.get("paragraphs") or [req.product_description])]
            cta_text = str(item.get("cta_text") or "View Offer")
            email_html = build_email_html(
                product_name=req.product_name,
                headline=headline,
                body_paragraphs=paragraphs,
                price_label=price_str,
                cta_text=cta_text,
            )
            results.append(
                {
                    "channel": "email",
                    "variant_name": str(item.get("variant_name") or f"Email Variant {idx + 1}"),
                    "headline": subject,
                    "body_text": "\n\n".join(paragraphs),
                    "cta_text": cta_text,
                    "metadata": {
                        "subject": subject,
                        "preview_text": str(item.get("preview_text") or ""),
                        "email_html": email_html,
                    },
                    "svg_markup": "",
                    "tracking_code": generate_tracking_code("em"),
                }
            )

    if "sms" in channels:
        s_variants = ai_creatives.get("sms") or [
            {
                "variant_name": "SMS • Launch Alert",
                "message_body": f"NEW: {req.product_name} just launched at {price_str}! Check it out:",
                "cta_text": "Tap Link",
            },
            {
                "variant_name": "SMS • Limited Offer",
                "message_body": f"Launch deal on {req.product_name} ({price_str}). Reserve yours today:",
                "cta_text": "Claim Deal",
            },
        ]
        for idx, item in enumerate(s_variants[:2]):
            msg = str(item.get("message_body") or f"{req.product_name} at {price_str}:").strip()
            results.append(
                {
                    "channel": "sms",
                    "variant_name": str(item.get("variant_name") or f"SMS Variant {idx + 1}"),
                    "headline": f"SMS Dispatch #{idx + 1}",
                    "body_text": f"{msg} {{{{TRACKING_URL}}}}",
                    "cta_text": str(item.get("cta_text") or "Open Link"),
                    "metadata": {
                        "char_count_without_url": len(msg),
                        "includes_tracking_link": True,
                    },
                    "svg_markup": "",
                    "tracking_code": generate_tracking_code("sm"),
                }
            )

    return results
