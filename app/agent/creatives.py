from __future__ import annotations

import html
import re
import secrets
import textwrap
from typing import Any

from app.agent.llm import (
    AIConfigurationError,
    AIExecutionError,
    generate_json_with_gemini,
)
from app.agent.planner import format_currency
from app.models import CampaignCreateRequest


def generate_tracking_code(prefix: str) -> str:
    short = secrets.token_urlsafe(5).replace("-", "").replace("_", "")[:7].lower()
    return f"{prefix}_{short}"


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return cleaned[:32] or "campaign"


def build_utm_params(
    *,
    channel: str,
    campaign_name: str,
    variant_name: str,
) -> dict[str, str]:
    source_map = {
        "meta_facebook": ("facebook", "paid_social"),
        "meta_instagram": ("instagram", "paid_social"),
        "google_ads": ("google", "cpc"),
        "email": ("email", "newsletter"),
        "sms": ("sms", "messaging"),
    }
    utm_source, utm_medium = source_map.get(channel, (channel, "campaign"))
    return {
        "utm_source": utm_source,
        "utm_medium": utm_medium,
        "utm_campaign": _slugify(campaign_name),
        "utm_content": _slugify(variant_name),
    }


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


def _make_brief(
    *,
    target_persona: str,
    target_location: str,
    angle: str,
    tone: str,
    visual_direction: str,
    kpi_focus: str,
) -> dict[str, str]:
    return {
        "target_persona": target_persona,
        "location": target_location,
        "angle": angle,
        "tone": tone,
        "visual_direction": visual_direction,
        "kpi_focus": kpi_focus,
    }


def generate_creatives_for_campaign(
    req: CampaignCreateRequest,
    strategy: dict[str, Any],
    optimization_hints: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    price_str = format_currency(req.selling_price, req.currency)
    core_offer = strategy.get("core_offer") or f"Introducing {req.product_name} at {price_str}"
    channels = list(dict.fromkeys(req.channels))
    hints_text = "\n".join(f"- {ch}: {hint}" for ch, hint in (optimization_hints or {}).items())

    llm_prompt = f"""
Generate persuasive, platform-native marketing creatives AND creative briefs JSON for:
- Product: {req.product_name}
- Description: {req.product_description}
- Target Audience: {req.target_audience_desc} in {req.target_location}
- Price: {price_str}
- Core Offer: {core_offer}
- Owner Notes: {req.marketing_notes or 'None'}
{f'- Optimization Refresh Directives:{chr(10)}{hints_text}' if hints_text else ''}
- Channels needed: {', '.join(channels)}

Return strict JSON containing keys for every requested channel:
- "meta_facebook": list of 2 objects {{ "variant_name", "headline", "body_text", "cta_text", "poster_subcopy", "hashtags", "brief_angle", "brief_tone", "brief_visual" }}
- "meta_instagram": list of 2 objects {{ "variant_name", "headline", "body_text", "cta_text", "poster_subcopy", "hashtags", "brief_angle", "brief_tone", "brief_visual" }}
- "google_ads": list of 2 objects {{ "variant_name", "headlines": [3 strings <=30 chars], "descriptions": [2 strings <=90 chars], "keywords": [5 strings], "display_path", "cta_text", "brief_angle", "brief_tone" }}
- "email": list of 2 objects {{ "variant_name", "subject", "preview_text", "headline", "paragraphs": [2-3 strings], "cta_text", "brief_angle", "brief_tone" }}
- "sms": list of 3 objects {{ "variant_name", "message_body" (max 105 chars so UTM URL fits), "cta_text", "brief_angle", "brief_tone" }}
"""
    try:
        ai_creatives = generate_json_with_gemini(
            llm_prompt,
            "You are an executive creative director producing conversion-tested briefs and multi-channel ad copy.",
            raise_on_error=True,
        ) or {}
    except AIConfigurationError:
        ai_creatives = {}

    if ai_creatives:
        required_fields = {
            "meta_facebook": ("headline", "body_text"),
            "meta_instagram": ("headline", "body_text"),
            "google_ads": ("headlines", "descriptions"),
            "email": ("subject", "paragraphs"),
            "sms": ("message_body",),
        }
        for channel in channels:
            variants = ai_creatives.get(channel)
            minimum = 2
            if not isinstance(variants, list) or len(variants) < minimum:
                raise AIExecutionError(
                    f"AI Creative Agent returned too few {channel} variants."
                )
            for item in variants[:3 if channel == "sms" else 2]:
                if not isinstance(item, dict):
                    raise AIExecutionError(
                        f"AI Creative Agent returned an invalid {channel} variant."
                    )
                for field in required_fields[channel]:
                    value = item.get(field)
                    if field in {"headlines", "descriptions", "paragraphs"}:
                        if not isinstance(value, list) or not value:
                            raise AIExecutionError(
                                f"AI Creative Agent returned empty {channel} {field}."
                            )
                    elif not isinstance(value, str) or not value.strip():
                        raise AIExecutionError(
                            f"AI Creative Agent returned empty {channel} {field}."
                        )

    results: list[dict[str, Any]] = []
    hints = optimization_hints or {}

    if "meta_facebook" in channels:
        fb_hint = hints.get("meta_facebook", "")
        fb_variants = ai_creatives.get("meta_facebook") or [
            {
                "variant_name": "FB Feed • Benefit Hook" + (" (Refreshed)" if fb_hint else ""),
                "headline": f"Meet {req.product_name} — Built for {req.target_location}",
                "body_text": (
                    f"{req.product_description[:140]} Designed for {req.target_audience_desc}. "
                    f"Order at our launch price of {price_str}."
                ),
                "cta_text": "Shop Launch Offer",
                "poster_subcopy": req.product_description[:105],
                "hashtags": f"#{req.product_name.replace(' ', '')} #LaunchOffer",
                "brief_angle": fb_hint or "Problem-agitation + concrete daily benefit proof",
                "brief_visual": "High-contrast product card with price badge & crisp CTA button",
            },
            {
                "variant_name": "FB Feed • Value & Urgency" + (" (Refreshed)" if fb_hint else ""),
                "headline": f"Launch Price {price_str}: {req.product_name}",
                "body_text": (
                    f"Trusted by smart buyers across {req.target_location}. Lock in {req.product_name} "
                    f"today before introductory pricing closes."
                ),
                "cta_text": "Claim Offer Now",
                "poster_subcopy": f"Tailored for {req.target_audience_desc[:80]}",
                "hashtags": "#NewLaunch #LimitedStock #BestValue",
                "brief_angle": "Value-anchor + limited launch batch urgency",
                "brief_visual": "Deep indigo/teal gradient card emphasizing savings & CTA",
            },
        ]
        palettes = [("#0f172a", "#1d4ed8"), ("#1e1b4b", "#0f766e")]
        for idx, item in enumerate(fb_variants[:2]):
            a, b = palettes[idx % len(palettes)]
            variant_name = str(item.get("variant_name") or f"FB Variant {idx + 1}")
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
                    "variant_name": variant_name,
                    "creative_brief": _make_brief(
                        target_persona=req.target_audience_desc,
                        target_location=req.target_location,
                        angle=str(item.get("brief_angle") or "Problem-solution direct response"),
                        tone=str(item.get("brief_tone") or "Confident, benefit-first, trustworthy"),
                        visual_direction=str(item.get("brief_visual") or "Square 1:1 feed graphic with bold price pill"),
                        kpi_focus="CTR >= 2.2% & Cost per Lead",
                    ),
                    "headline": headline,
                    "body_text": body_text,
                    "cta_text": cta_text,
                    "metadata": {
                        "placement": "Facebook Feed & Marketplace",
                        "hashtags": item.get("hashtags", ""),
                    },
                    "svg_markup": svg,
                    "tracking_code": generate_tracking_code("fb"),
                    "utm_params": build_utm_params(
                        channel="meta_facebook",
                        campaign_name=req.name,
                        variant_name=variant_name,
                    ),
                }
            )

    if "meta_instagram" in channels:
        ig_hint = hints.get("meta_instagram", "")
        ig_variants = ai_creatives.get("meta_instagram") or [
            {
                "variant_name": "IG Feed • Visual Spotlight" + (" (Refreshed)" if ig_hint else ""),
                "headline": f"Upgrade Today with {req.product_name}",
                "body_text": (
                    f"Everything you wanted at {price_str}. {req.product_description[:115]} "
                    f"Tap below to lock launch access in {req.target_location}."
                ),
                "cta_text": "Get Launch Access",
                "poster_subcopy": f"Now at {price_str} • Tap to explore",
                "hashtags": "#InstagramLaunch #TrendingNow #MustHave",
                "brief_angle": ig_hint or "Aspirational visual hook + thumb-stopping headline",
                "brief_visual": "Vibrant violet-magenta editorial poster with yellow price badge",
            },
            {
                "variant_name": "IG Stories • Fast Hook" + (" (Refreshed)" if ig_hint else ""),
                "headline": f"Stop Scrolling: {req.product_name}",
                "body_text": (
                    f"Built for {req.target_audience_desc}. Launch rate {price_str} — tap the tracked link "
                    f"to reserve yours."
                ),
                "cta_text": "Tap To Explore",
                "poster_subcopy": "Fast setup • Everyday results",
                "hashtags": "#ReelOffer #NewDrop #ShopNow",
                "brief_angle": "Pattern-interrupt first 2 seconds for Stories/Reels",
                "brief_visual": "Warm coral-rose gradient card optimized for mobile tap",
            },
        ]
        palettes = [("#4c1d95", "#db2777"), ("#831843", "#ea580c")]
        for idx, item in enumerate(ig_variants[:2]):
            a, b = palettes[idx % len(palettes)]
            variant_name = str(item.get("variant_name") or f"IG Variant {idx + 1}")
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
                    "variant_name": variant_name,
                    "creative_brief": _make_brief(
                        target_persona=req.target_audience_desc,
                        target_location=req.target_location,
                        angle=str(item.get("brief_angle") or "Visual lifestyle hook + quick CTA"),
                        tone=str(item.get("brief_tone") or "Energetic, crisp, mobile-native"),
                        visual_direction=str(item.get("brief_visual") or "High-contrast Stories/Feed visual card"),
                        kpi_focus="Engagement Rate & CTR >= 2.7%",
                    ),
                    "headline": headline,
                    "body_text": body_text,
                    "cta_text": cta_text,
                    "metadata": {
                        "placement": "Instagram Feed & Stories",
                        "hashtags": item.get("hashtags", ""),
                    },
                    "svg_markup": svg,
                    "tracking_code": generate_tracking_code("ig"),
                    "utm_params": build_utm_params(
                        channel="meta_instagram",
                        campaign_name=req.name,
                        variant_name=variant_name,
                    ),
                }
            )

    if "google_ads" in channels:
        g_hint = hints.get("google_ads", "")
        g_variants = ai_creatives.get("google_ads") or [
            {
                "variant_name": "Search RSA • High-Intent" + (" (Refreshed)" if g_hint else ""),
                "headlines": [
                    f"{req.product_name[:22]} Launch",
                    f"Only {price_str} Today",
                    "Official Launch Offer",
                ],
                "descriptions": [
                    f"{req.product_description[:72]}. Order today at {price_str}.",
                    f"Available across {req.target_location[:35]}. Reserve in 30 seconds.",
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
                "brief_angle": g_hint or "High-intent commercial search capture with price transparency",
            },
            {
                "variant_name": "Search RSA • Value & Benefit" + (" (Refreshed)" if g_hint else ""),
                "headlines": [
                    f"Best {req.product_name[:20]} Deal",
                    f"Save On {req.product_name[:18]}",
                    "Limited Launch Batch",
                ],
                "descriptions": [
                    f"Built for {req.target_audience_desc[:54]}. See specs & launch pricing.",
                    f"Get {req.product_name} at {price_str}. Click to claim priority interest.",
                ],
                "keywords": [
                    f"{req.product_name.lower()} discount",
                    f"{req.product_name.lower()} deal",
                    f"top rated {req.product_name.lower()}",
                ],
                "display_path": "deals/now",
                "cta_text": "Check Availability",
                "brief_angle": "Comparison shopper angle emphasizing launch deal & reliability",
            },
        ]
        for idx, item in enumerate(g_variants[:2]):
            variant_name = str(item.get("variant_name") or f"Google RSA {idx + 1}")
            headlines = [str(h)[:30] for h in (item.get("headlines") or [])][:3]
            descriptions = [str(d)[:90] for d in (item.get("descriptions") or [])][:2]
            results.append(
                {
                    "channel": "google_ads",
                    "variant_name": variant_name,
                    "creative_brief": _make_brief(
                        target_persona=f"Active searchers in {req.target_location}",
                        target_location=req.target_location,
                        angle=str(item.get("brief_angle") or "High-intent keyword-matched RSA copy"),
                        tone=str(item.get("brief_tone") or "Direct, factual, high-clarity"),
                        visual_direction="Google Search SERP Responsive Ad (3 headlines + 2 descriptions)",
                        kpi_focus="CTR >= 4.8% & Conversion Rate",
                    ),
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
                    "utm_params": build_utm_params(
                        channel="google_ads",
                        campaign_name=req.name,
                        variant_name=variant_name,
                    ),
                }
            )

    if "email" in channels:
        e_hint = hints.get("email", "")
        e_variants = ai_creatives.get("email") or [
            {
                "variant_name": "Email • Launch Announcement" + (" (Refreshed)" if e_hint else ""),
                "subject": f"Introducing {req.product_name} — Launch Price {price_str}",
                "preview_text": f"See how {req.product_name} solves daily friction for {price_str}.",
                "headline": f"Meet the All-New {req.product_name}",
                "paragraphs": [
                    f"Hi there — we're thrilled to introduce {req.product_name}, crafted for {req.target_audience_desc} in {req.target_location}.",
                    f"{req.product_description} Today you can lock in our launch price of {price_str} before the introductory batch sells out.",
                ],
                "cta_text": f"Explore {req.product_name} Now",
                "brief_angle": e_hint or "Product launch narrative + clear pricing & single primary CTA",
            },
            {
                "variant_name": "Email • Offer Reminder" + (" (Refreshed)" if e_hint else ""),
                "subject": f"Priority access: {req.product_name} at {price_str}",
                "preview_text": "Introductory launch access closes soon — register your interest.",
                "headline": f"Ready to Try {req.product_name}?",
                "paragraphs": [
                    f"In case you missed our launch announcement, {req.product_name} is available in {req.target_location} at {price_str}.",
                    "Click below to inspect full details and claim your launch offer in one click.",
                ],
                "cta_text": "Claim Launch Access",
                "brief_angle": "Follow-up reminder with urgency & frictionless landing CTA",
            },
        ]
        for idx, item in enumerate(e_variants[:2]):
            variant_name = str(item.get("variant_name") or f"Email Variant {idx + 1}")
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
                    "variant_name": variant_name,
                    "creative_brief": _make_brief(
                        target_persona=req.target_audience_desc,
                        target_location=req.target_location,
                        angle=str(item.get("brief_angle") or "Benefit-led announcement with one-click CTA"),
                        tone=str(item.get("brief_tone") or "Warm, persuasive, clear"),
                        visual_direction="Responsive HTML newsletter card with yellow price pill & blue CTA",
                        kpi_focus="Open Rate, Click Rate >= 3.6%, Leads",
                    ),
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
                    "utm_params": build_utm_params(
                        channel="email",
                        campaign_name=req.name,
                        variant_name=variant_name,
                    ),
                }
            )

    if "sms" in channels:
        s_hint = hints.get("sms", "")
        fallback_sms_variants = [
            {
                "variant_name": "SMS • Launch Alert" + (" (Refreshed)" if s_hint else ""),
                "message_body": f"NEW: {req.product_name} launched at {price_str}! Explore:",
                "cta_text": "Tap Link",
                "brief_angle": s_hint or "Short high-urgency launch alert",
            },
            {
                "variant_name": "SMS • Limited Offer" + (" (Refreshed)" if s_hint else ""),
                "message_body": f"Launch deal on {req.product_name} ({price_str}). Claim:",
                "cta_text": "Claim Deal",
                "brief_angle": "Direct offer reminder optimized for <160-char SMS segment",
            },
            {
                "variant_name": "SMS • Smart Hydration",
                "message_body": f"See drink temperature at a glance with {req.product_name}. Shop at {price_str}:",
                "cta_text": "Shop Now",
                "brief_angle": "Feature-led reminder emphasizing the LED temperature display",
            },
        ]
        ai_sms_variants = ai_creatives.get("sms")
        s_variants = (
            [item for item in ai_sms_variants if isinstance(item, dict)]
            if isinstance(ai_sms_variants, list)
            else []
        )
        s_variants = (s_variants + fallback_sms_variants[len(s_variants) :])[:3]
        for idx, item in enumerate(s_variants):
            variant_name = str(item.get("variant_name") or f"SMS Variant {idx + 1}")
            msg = str(item.get("message_body") or f"{req.product_name} at {price_str}:").strip()
            results.append(
                {
                    "channel": "sms",
                    "variant_name": variant_name,
                    "creative_brief": _make_brief(
                        target_persona=req.target_audience_desc,
                        target_location=req.target_location,
                        angle=str(item.get("brief_angle") or "Ultra-concise direct-response SMS"),
                        tone=str(item.get("brief_tone") or "Crisp, urgent, scannable"),
                        visual_direction="Single-segment SMS with UTM tracking link",
                        kpi_focus="CTR >= 6.2% & Fast Lead Capture",
                    ),
                    "headline": f"SMS Dispatch #{idx + 1}",
                    "body_text": f"{msg} {{{{TRACKING_URL}}}}",
                    "cta_text": str(item.get("cta_text") or "Open Link"),
                    "metadata": {
                        "char_count_without_url": len(msg),
                        "includes_tracking_link": True,
                    },
                    "svg_markup": "",
                    "tracking_code": generate_tracking_code("sm"),
                    "utm_params": build_utm_params(
                        channel="sms",
                        campaign_name=req.name,
                        variant_name=variant_name,
                    ),
                }
            )

    return results
