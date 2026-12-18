from __future__ import annotations

import random
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from app.agent.planner import CHANNEL_BENCHMARKS
from app.config import get_smtp_config
from app.db import db_session, json_loads, utc_now
from app.models import CHANNEL_LABELS


def run_campaign_simulation(
    campaign_id: str,
    mode: str = "simulate_full",
    reach_ratio: float = 0.72,
) -> dict[str, Any]:
    with db_session() as conn:
        camp = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not camp:
            raise ValueError("Campaign not found")

        strategy = json_loads(camp["strategy_json"], {})
        channel_plan = strategy.get("channel_plan", [])
        now = utc_now()

        rng = random.Random()
        for item in channel_plan:
            ch = item["channel"]
            bench = CHANNEL_BENCHMARKS.get(ch, CHANNEL_BENCHMARKS["meta_facebook"])
            targeted = int(item.get("targeted_audience", 0))
            allocated_budget = float(item.get("allocated_budget", 0.0))

            existing = conn.execute(
                "SELECT * FROM channel_metrics WHERE campaign_id = ? AND channel = ?",
                (campaign_id, ch),
            ).fetchone()

            if mode == "simulate_pulse" and existing:
                wave_share = rng.uniform(0.14, 0.24)
                add_reached = min(
                    max(0, targeted - existing["reached_audience"]),
                    max(1, int(targeted * wave_share * bench["reach_rate"])),
                )
                add_impr = int(add_reached * bench["freq"] * rng.uniform(0.92, 1.12))
                add_clicks = int(add_impr * bench["ctr"] * rng.uniform(0.88, 1.18))
                add_interested = int(
                    add_clicks * bench["interest_rate_from_click"] * rng.uniform(0.9, 1.15)
                )
                add_conv = int(
                    add_interested * bench["conv_rate_from_interest"] * rng.uniform(0.85, 1.2)
                )
                add_spend = min(
                    max(0.0, allocated_budget - existing["spend"]),
                    round(allocated_budget * wave_share, 2),
                )
                conn.execute(
                    """
                    UPDATE channel_metrics
                    SET reached_audience = reached_audience + ?,
                        impressions = impressions + ?,
                        simulated_clicks = simulated_clicks + ?,
                        simulated_interested = simulated_interested + ?,
                        simulated_conversions = simulated_conversions + ?,
                        spend = ROUND(spend + ?, 2),
                        updated_at = ?
                    WHERE campaign_id = ? AND channel = ?
                    """,
                    (
                        add_reached,
                        add_impr,
                        add_clicks,
                        add_interested,
                        add_conv,
                        add_spend,
                        now,
                        campaign_id,
                        ch,
                    ),
                )
            else:
                eff_ratio = min(1.0, max(0.05, reach_ratio * rng.uniform(0.93, 1.05)))
                reached = int(targeted * bench["reach_rate"] * eff_ratio)
                impr = int(reached * bench["freq"] * rng.uniform(0.94, 1.08))
                clicks = int(impr * bench["ctr"] * rng.uniform(0.90, 1.16))
                interested = int(
                    clicks * bench["interest_rate_from_click"] * rng.uniform(0.90, 1.15)
                )
                conv = int(
                    interested * bench["conv_rate_from_interest"] * rng.uniform(0.88, 1.18)
                )
                spend = round(allocated_budget * min(1.0, eff_ratio / max(reach_ratio, 0.1)), 2)

                conn.execute(
                    """
                    INSERT INTO channel_metrics (
                        campaign_id, channel, targeted_audience, reached_audience,
                        impressions, simulated_clicks, simulated_interested,
                        simulated_conversions, spend, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(campaign_id, channel) DO UPDATE SET
                        targeted_audience = excluded.targeted_audience,
                        reached_audience = excluded.reached_audience,
                        impressions = excluded.impressions,
                        simulated_clicks = excluded.simulated_clicks,
                        simulated_interested = excluded.simulated_interested,
                        simulated_conversions = excluded.simulated_conversions,
                        spend = excluded.spend,
                        updated_at = excluded.updated_at
                    """,
                    (
                        campaign_id,
                        ch,
                        targeted,
                        reached,
                        impr,
                        clicks,
                        interested,
                        conv,
                        spend,
                        now,
                    ),
                )

        conn.execute(
            "UPDATE campaigns SET status = 'running', updated_at = ? WHERE id = ?",
            (now, campaign_id),
        )

    return compute_campaign_analytics(campaign_id)


def reset_campaign_metrics(campaign_id: str) -> dict[str, Any]:
    with db_session() as conn:
        now = utc_now()
        conn.execute(
            """
            UPDATE channel_metrics
            SET reached_audience = 0,
                impressions = 0,
                simulated_clicks = 0,
                simulated_interested = 0,
                simulated_conversions = 0,
                spend = 0.0,
                updated_at = ?
            WHERE campaign_id = ?
            """,
            (now, campaign_id),
        )
        conn.execute(
            "UPDATE campaigns SET status = 'planned', updated_at = ? WHERE id = ?",
            (now, campaign_id),
        )
    return compute_campaign_analytics(campaign_id)


def compute_campaign_analytics(campaign_id: str) -> dict[str, Any]:
    with db_session() as conn:
        camp = conn.execute(
            "SELECT * FROM campaigns WHERE id = ?", (campaign_id,)
        ).fetchone()
        if not camp:
            raise ValueError("Campaign not found")

        metrics_rows = conn.execute(
            "SELECT * FROM channel_metrics WHERE campaign_id = ? ORDER BY id ASC",
            (campaign_id,),
        ).fetchall()

        live_rows = conn.execute(
            """
            SELECT channel, event_type, COUNT(*) AS cnt
            FROM tracking_events
            WHERE campaign_id = ?
            GROUP BY channel, event_type
            """,
            (campaign_id,),
        ).fetchall()

        live_by_channel: dict[str, dict[str, int]] = {}
        for row in live_rows:
            ch = row["channel"]
            live_by_channel.setdefault(ch, {"click": 0, "interested": 0, "purchase": 0})
            live_by_channel[ch][row["event_type"]] = int(row["cnt"])

        channels_breakdown: list[dict[str, Any]] = []
        tot_targeted = 0
        tot_reached = 0
        tot_impressions = 0
        tot_clicks = 0
        tot_interested = 0
        tot_conversions = 0
        tot_spend = 0.0
        tot_live_clicks = 0
        tot_live_interested = 0
        tot_live_purchases = 0

        for m in metrics_rows:
            ch = m["channel"]
            live = live_by_channel.get(ch, {"click": 0, "interested": 0, "purchase": 0})
            live_clicks = live.get("click", 0)
            live_interested = live.get("interested", 0)
            live_purchases = live.get("purchase", 0)

            clicks = int(m["simulated_clicks"]) + live_clicks
            interested = int(m["simulated_interested"]) + live_interested
            conversions = int(m["simulated_conversions"]) + live_purchases
            reached = int(m["reached_audience"])
            impressions = int(m["impressions"])
            targeted = int(m["targeted_audience"])
            spend = float(m["spend"])

            ctr_pct = round((clicks / impressions) * 100, 2) if impressions > 0 else 0.0
            interest_rate_pct = round((interested / reached) * 100, 2) if reached > 0 else 0.0

            channels_breakdown.append(
                {
                    "channel": ch,
                    "label": CHANNEL_LABELS.get(ch, ch),
                    "targeted_audience": targeted,
                    "reached_audience": reached,
                    "impressions": impressions,
                    "clicks": clicks,
                    "interested": interested,
                    "conversions": conversions,
                    "live_clicks": live_clicks,
                    "live_interested": live_interested,
                    "live_purchases": live_purchases,
                    "spend": round(spend, 2),
                    "ctr_pct": ctr_pct,
                    "interest_rate_pct": interest_rate_pct,
                }
            )

            tot_targeted += targeted
            tot_reached += reached
            tot_impressions += impressions
            tot_clicks += clicks
            tot_interested += interested
            tot_conversions += conversions
            tot_spend += spend
            tot_live_clicks += live_clicks
            tot_live_interested += live_interested
            tot_live_purchases += live_purchases

        selling_price = float(camp["selling_price"])
        unit_cost = float(camp["unit_cost"])
        gross_revenue = round(tot_conversions * selling_price, 2)
        total_cogs = round(tot_conversions * unit_cost, 2)
        net_profit = round(gross_revenue - total_cogs - tot_spend, 2)
        roi_pct = round((net_profit / tot_spend) * 100, 1) if tot_spend > 0 else 0.0
        reach_pct = round((tot_reached / tot_targeted) * 100, 1) if tot_targeted > 0 else 0.0
        interest_pct_of_reached = (
            round((tot_interested / tot_reached) * 100, 2) if tot_reached > 0 else 0.0
        )

        return {
            "totals": {
                "targeted_audience": tot_targeted or int(camp["target_audience_size"]),
                "reached_audience": tot_reached,
                "reach_pct": reach_pct,
                "impressions": tot_impressions,
                "clicks": tot_clicks,
                "interested_audience": tot_interested,
                "interest_rate_pct": interest_pct_of_reached,
                "conversions": tot_conversions,
                "live_clicks": tot_live_clicks,
                "live_interested": tot_live_interested,
                "live_purchases": tot_live_purchases,
                "ad_spend": round(tot_spend, 2),
                "gross_revenue": gross_revenue,
                "total_cogs": total_cogs,
                "net_profit": net_profit,
                "roi_pct": roi_pct,
            },
            "channels": channels_breakdown,
        }


def resolve_smtp_settings() -> dict[str, Any]:
    env_cfg = get_smtp_config()
    with db_session() as conn:
        rows = conn.execute(
            "SELECT key, value FROM settings WHERE key LIKE 'smtp_%'"
        ).fetchall()
        db_cfg = {r["key"]: r["value"] for r in rows}

    host = (db_cfg.get("smtp_host") or env_cfg["host"]).strip()
    port_raw = db_cfg.get("smtp_port") or str(env_cfg["port"])
    username = (db_cfg.get("smtp_username") or env_cfg["username"]).strip()
    password = (db_cfg.get("smtp_password") or env_cfg["password"]).strip()
    from_email = (db_cfg.get("smtp_from_email") or env_cfg["from_email"] or username).strip()

    return {
        "host": host,
        "port": int(port_raw) if str(port_raw).isdigit() else 587,
        "username": username,
        "password": password,
        "from_email": from_email,
        "configured": bool(host and username and password),
    }


def send_real_email(
    *,
    recipient_email: str,
    subject: str,
    html_body: str,
    plain_body: str,
) -> dict[str, Any]:
    cfg = resolve_smtp_settings()
    if not cfg["configured"]:
        raise RuntimeError(
            "SMTP is not configured yet. Open Settings and add your free Gmail/SMTP host, username, and App Password."
        )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = cfg["from_email"]
    msg["To"] = recipient_email
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    with smtplib.SMTP(cfg["host"], cfg["port"], timeout=15) as server:
        server.starttls()
        server.login(cfg["username"], cfg["password"])
        server.sendmail(cfg["from_email"], [recipient_email], msg.as_string())

    return {"sent": True, "recipient": recipient_email, "from": cfg["from_email"]}
