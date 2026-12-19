# Marketing Campaign Agent (Prototype)

Campaign planning and creative workflow prototype built with **LangGraph**, **FastAPI**, **SQLAlchemy 2.0**, and **Gemini**. It is not yet a production ad-publishing or commerce-analytics system.

## Multi-Agent Workflow

1. **Campaign Planning Agent** — Calculates gross margins, break-even units/ROAS, target CAC, geo-targeted audience segments, and channel budget allocation across Meta Ads, Google Ads, Email, and SMS.
2. **Creative Generation Agent** — Produces ad copy, headlines, descriptions, HTML emails, SMS templates, SVG ad posters, structured **creative briefs**, and **UTM-parameterized tracking links**.
3. **Human Approval Gate** — LangGraph `interrupt()` pauses execution (`awaiting_approval`) until an operator approves or requests revisions.
4. **Draft Preparation & Consented Messaging** — Approval prepares complete paused Meta/Google ad drafts and provider readiness without publishing ads. Email and Twilio SMS can be sent only to imported, channel-opted-in contacts after a separate explicit send confirmation.
5. **Analytics & Optimization Feedback** — Uses deterministic calculations. Sandbox simulation is a separate, explicit action; actual reach and ad spend require provider analytics sync.

## Quick Start

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8010 --reload
```

To use **PostgreSQL**, start Postgres (e.g. `docker compose up -d` or local Postgres) and set `DATABASE_URL` in `.env`.

## Create a Campaign with Chat

On the new campaign page, choose **Describe it to AI** and explain the product,
selling price, unit cost, and marketing budget in plain language. The AI asks for
any required details that are missing, then runs the existing planning and
creative workflow. A Gemini API key must be configured in Platform & API
Settings; the structured campaign form remains available as an alternative.
The structured form and chat intake also accept a unit sales target, campaign
duration, planned start date and timezone, shipping and fulfillment costs,
payment-processing fees, other per-unit costs, and one-time setup costs. The
planner creates dated phases spanning the full duration and assigns each phase
a share of the campaign budget. Costs not supplied in chat use zero-valued
defaults; review the cost assumptions before approval.

For Meta campaigns, enter a public HTTPS JPG/PNG URL or upload a JPG/PNG from
the campaign form or **Creatives** tab. Uploads are validated, limited to 5 MB
each, stored in the campaign database, and served from a public HTTPS URL.
`PUBLIC_BASE_URL` should be set to the app's public HTTPS origin when running
behind a reverse proxy.

## Metrics and Reporting

Unit economics, projections, attribution ratios, and optimization budgets are
calculated in Python; Gemini is used for strategy and recommendation text, not
financial arithmetic. Contribution margin, break-even, and projected profit
include entered per-unit costs and one-time setup costs. Projections use the
built-in channel benchmarks and are labeled as estimates. Audience allocations
partition the requested total for planning, but cross-platform unique reach
cannot be deduplicated without person-level provider data.

Sandbox performance is labeled as simulated. Link clicks and interest forms are
not purchases. The landing page only records interest; a purchase is counted
only from a signed commerce order webhook. Actual ad reach, impressions, spend,
ROAS, CAC, and net profit remain unavailable until provider analytics and all
relevant costs are synced. You can run **Run Sandbox Simulation** without Meta
or Google credentials to exercise the plan and analytics; this does not call
ad or messaging providers, and simulated metrics do not replace provider
readiness states.

Administrative routes, including campaign, settings, and publishing operations,
use HTTP Basic operator authentication when both `APP_AUTH_USERNAME` and
`APP_AUTH_PASSWORD` are set. In production (`APP_ENV=production`), startup
requires `SECRET_ENCRYPTION_KEY`; operator authentication is optional. If those
credentials are unset, all administrative routes are public. The health check,
signed provider webhooks, tracking/unsubscribe links, landing pages, and lead
submission endpoint remain public for their intended integrations.

### Temporary Render test deployment

The included `render.yaml` Blueprint creates a free web service and free
PostgreSQL database for testing. Render's free PostgreSQL database expires
30 days after creation; do not use this configuration for durable campaign
data. The free web service can also sleep while idle. Choose a persistent
database plan before using the app for ongoing operations.

This Render test deployment intentionally leaves operator authentication
disabled. Anyone who can reach the public URL can access campaign, settings,
and publishing routes, so do not configure real provider credentials or
recipient data on this deployment. The Fernet encryption key remains required
and must be kept private. Provider credentials can be entered later in
**Platform & API Settings**; ad publishing and message sends still require
their separate confirmation flows.

### Actual ad metrics and message delivery status

After an approved Meta or Google campaign has a linked provider campaign ID,
open **Analytics** and select **Sync Ad Metrics**. This read-only action fetches
campaign-level reach (when supported), impressions, clicks, spend, and account
currency from the provider APIs; it does not publish or edit ads. Configure the
Meta access token/account ID or Google Ads developer token, access token, and
customer ID in **Platform & API Settings**. For Google Ads manager accounts,
also set the optional login customer ID. The account currency must match the
campaign currency; a failed provider request or mismatch is not saved. Sync is
all-or-nothing across linked ad campaigns. Google reach is unavailable for
date ranges over 91 days, and summed provider reach is not unique cross-channel
reach.

Twilio sends include an HTTPS status callback to
`/api/webhooks/twilio/status`; the server must be reachable at its public HTTPS
URL for callbacks to arrive. SendGrid delivery callbacks require its signed
Event Webhook enabled for
`https://<your-domain>/api/webhooks/sendgrid/events`. Copy the webhook public
key from SendGrid into **Platform & API Settings** (or set
`SENDGRID_EVENT_WEBHOOK_PUBLIC_KEY`). SMTP-only email has no delivery callback
integration. Delivery and bounce counts are shown separately from provider
acceptance; callbacks are signature-verified and deduplicated.

The analytics page reports the latest sync date and per-channel data source.
Mixed sandbox and provider data is explicitly labeled and is not used to claim
actual profit or ROAS. Actual net profit is withheld until paid orders, ad
spend, and relevant costs are sufficiently reconciled.

### Custom commerce order webhook

Set the signing secret in **Platform & API Settings** or as
`COMMERCE_WEBHOOK_SECRET` in the server environment. The secret is write-only
in the settings UI and is never returned by the settings API. Generate one
locally with `openssl rand -hex 32`; this is a shared secret, not a paid API key.
The endpoint
`POST /api/webhooks/commerce/orders` accepts JSON signed as
`X-Commerce-Signature: sha256=<hex HMAC-SHA256 of the exact request body>`.
Example payload:

```json
{
  "event_id": "evt_123",
  "order_id": "order_456",
  "event_type": "paid",
  "amount": 1499,
  "currency": "INR",
  "quantity": 1,
  "tracking_code": "fb_abc1234",
  "occurred_at": "2026-12-18T12:00:00Z"
}
```

Send a stable `event_id` when retrying delivery. Repeated identical events are
idempotent; reusing an event ID with changed content is rejected. Refunds use
`event_type: "refund"` and a distinct event ID. Include the campaign's
`tracking_code` at checkout to attribute the event. When creating a campaign,
set its optional HTTPS product/checkout URL; generated tracking links forward
shoppers to it with `ref` and UTM query parameters. Preserve the `ref` value
through checkout and send it as `tracking_code` in the signed order event.
Valid but untracked orders are accepted as unattributed and are excluded from
campaign totals. A second paid event for the same order is deduplicated even if
the provider event ID differs; conflicting paid amounts/currency/quantity and
refunds without a paid order or exceeding its remaining balance are rejected.
Refund attribution is inherited from the paid order. The payload must not
contain customer PII.

Approval prepares the complete selected Meta/Google campaign structures in a
paused state: campaign, targeting/ad set, creatives, ads, and (for Google)
budget, ad group, keywords, and responsive search ads. It does not publish ads
or send messages. Publishing ads is a separate action requiring a browser
confirmation and exact campaign-name confirmation. Ad groups/ads are enabled
before the parent campaign; partial provider failures are recorded so the
operator can review state before retrying. Publishing can incur advertising
charges. Email and SMS remain separate, consent-gated sends.

Meta drafts require a Facebook Page ID, an Instagram professional account ID
for Instagram placements, a public HTTPS destination URL, and a public HTTPS
image URL supplied with or uploaded to the campaign. Google Search drafts
require a supported country target, a destination URL, generated keyword/ad
copy, and Google Ads API access. Configure `META_PAGE_ID`,
`META_INSTAGRAM_ACTOR_ID`, and
`GOOGLE_ADS_LOGIN_CUSTOMER_ID` in `.env` as needed, or use **Platform & API
Settings**. Platform authorization, account eligibility, billing, and policy
approval are controlled by Meta/Google; validate drafts in those accounts
before publishing. No live platform calls are made by the test suite.
Once a provider ad draft exists, the app blocks creative replanning and local
campaign deletion to avoid stale drafts or orphaning remotely managed ads.
Pausing/deleting provider resources must be done in the Meta/Google account;
the app currently does not offer a stop/pause operation.

### Consent-based email and SMS

Configure email in **Platform & API Settings** with either SMTP host, username,
app password, and sender address, or a SendGrid API key and verified sender
address. Configure SMS with the Twilio Account SID, Auth Token, and an SMS-capable
sender number in E.164 format. The same values can be supplied through
`SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`,
`SENDGRID_API_KEY`, `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, and
`TWILIO_FROM_NUMBER` in the server environment. Credentials are write-only in
the settings API. Secret settings saved in the database are encrypted with the
Fernet key in `SECRET_ENCRYPTION_KEY`; existing plaintext secret settings are
encrypted on startup when that key is configured. Back up the key securely:
encrypted settings cannot be recovered if it is lost. For local development,
encryption is optional; production startup requires it.

Generate a Fernet key locally and enter it directly in the hosting provider's
secret environment-variable form; do not commit it:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

In the campaign's **Creative Briefs & UTM Links** tab, import a CSV with the
following headers (an optional `name` column is also accepted):

```csv
name,email,phone,email_consent,sms_consent,consent_at,consent_source
Example,person@example.com,+14155550101,true,true,2025-01-02T03:04:05Z,checkout
```

Consent values must be `true`/`false`, `yes`/`no`, or `1`/`0`. A channel with
consent enabled requires its corresponding email/phone. SMS numbers must be
E.164 formatted, and consent timestamps must be timezone-aware ISO-8601 values.
Rows with neither channel consent are excluded. Contacts and consent proof are
stored per campaign; API responses expose aggregate counts, not contact details.
Imports are limited to 10,000 rows and 2 MB per CSV.

After campaign approval, select an email or SMS creative, confirm permission
and send explicitly. Each request queues at most 500 new recipients; repeat the
explicit action for further batches. A unique campaign/contact/creative/channel
record prevents duplicate sends. Email messages include a tracked link and an
unsubscribe link; the recipient must confirm the unsubscribe action. SMS
messages include `Reply STOP to opt out.` Configure the Twilio number's inbound
message webhook to the public HTTPS URL
`/api/webhooks/twilio/inbound` so signed STOP/UNSUBSCRIBE replies suppress that
number across campaigns. The app marks messages `accepted` when the provider
accepts the request; this is not proof of delivery. Twilio and SendGrid status
callbacks are reconciled when the relevant public HTTPS endpoint is configured
and reachable.

Twilio charges per message, and email delivery may have provider/domain costs;
credentials do not make those services free. The local test suite mocks provider
requests and does not send messages.

This prototype is **not yet production-ready**: it uses in-process FastAPI
background tasks rather than a durable queue, and delivery reconciliation and
operational controls still need production validation. Configure operator
credentials and the encryption key before any public deployment. Provider
acceptance, actual message delivery, and campaign performance are distinct
states. Live ad publishing must be validated against each provider account.
Protect and retain imported recipient data according to applicable consent
and privacy requirements.

## Run Tests

```bash
python3 -m pytest -v
```
