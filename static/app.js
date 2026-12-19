const state = {
  campaigns: [],
  activeId: null,
  activeDetail: null,
  creativeFilter: "all",
  activeTab: "overview",
  briefMessages: [],
};

const $ = (id) => document.getElementById(id);

function showToast(msg) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 3400);
}

function fmtCurrency(amount, currency = "INR") {
  const num = Number(amount || 0);
  const sym = currency === "INR" ? "₹" : "$";
  const locale = currency === "INR" ? "en-IN" : "en-US";
  const absFormatted = Math.abs(Math.round(num)).toLocaleString(locale);
  return num < 0 ? `-${sym}${absFormatted}` : `${sym}${absFormatted}`;
}

function fmtNum(n, currency = "INR") {
  const locale = currency === "INR" ? "en-IN" : "en-US";
  return Math.round(Number(n || 0)).toLocaleString(locale);
}

function fmtLakhs(n) {
  const val = Number(n || 0);
  if (val >= 100000) {
    return `${(val / 100000).toFixed(2).replace(/\.00$/, "")} Lakhs`;
  }
  return val.toLocaleString("en-IN");
}

function localDateInputValue(date = new Date()) {
  const localDate = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
  return localDate.toISOString().slice(0, 10);
}

function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `Request failed (${res.status})`);
  }
  return data;
}

function validateMetaImageFile(file) {
  if (!["image/jpeg", "image/png"].includes(file.type)) {
    throw new Error("Choose a JPG or PNG image.");
  }
  if (file.size === 0 || file.size > 5 * 1024 * 1024) {
    throw new Error("Image must be non-empty and no larger than 5 MB.");
  }
}

async function uploadCampaignMetaImage(campaignId, file) {
  validateMetaImageFile(file);
  return api(`/api/campaigns/${campaignId}/meta-image`, {
    method: "PUT",
    headers: { "Content-Type": file.type },
    body: file,
  });
}

async function loadHealthAndList() {
  const [health, listRes] = await Promise.all([
    api("/api/health"),
    api("/api/campaigns"),
  ]);
  const liveCount = Object.values(health.providers || {}).filter(Boolean).length;
  $("engineStatus").textContent =
    `Orchestrator: ${health.orchestrator} • DB: ${health.db_backend} • LLM: ${health.gemini_configured ? "Gemini" : "Built-in"} • Live APIs: ${liveCount}/4`;
  state.campaigns = listRes.campaigns || [];
  renderSidebar();

  if (state.activeId && state.campaigns.some((c) => c.id === state.activeId)) {
    await openCampaign(state.activeId);
  } else if (state.campaigns.length > 0 && !state.activeId) {
    await openCampaign(state.campaigns[0].id);
  } else {
    showCreateView();
  }
}

function renderSidebar() {
  const list = $("campaignList");
  if (!state.campaigns.length) {
    list.innerHTML = `<div class="muted" style="font-size:12px;">No campaigns yet. Launch your first campaign.</div>`;
    return;
  }
  list.innerHTML = state.campaigns
    .map((c) => {
      const active = c.id === state.activeId ? "active" : "";
      const roas = c.totals?.roas;
      const metaRight =
        c.status === "awaiting_approval"
          ? "needs approval"
          : roas == null
            ? "metrics unavailable"
            : `${roas}x ROAS`;
      return `<button class="campaign-item ${active}" data-id="${c.id}">
        <div class="campaign-item-name">${esc(c.name)}</div>
        <div class="campaign-item-meta">
          <span>${esc(c.target_location || c.product_name)}</span>
          <span>${metaRight}</span>
        </div>
      </button>`;
    })
    .join("");

  list.querySelectorAll(".campaign-item").forEach((btn) => {
    btn.addEventListener("click", () => openCampaign(btn.dataset.id));
  });
}

function showCreateView() {
  state.activeId = null;
  renderSidebar();
  $("createView").classList.remove("hidden");
  $("campaignView").classList.add("hidden");
}

function setCreationMode(mode) {
  const useChat = mode === "chat";
  $("briefChatPanel").classList.toggle("hidden", !useChat);
  $("createCampaignForm").classList.toggle("hidden", useChat);
  $("showBriefChatBtn").classList.toggle("hidden", useChat);
  $("showCampaignFormBtn").classList.toggle("hidden", !useChat);
  $("fillSampleBtn").classList.toggle("hidden", useChat);
}

function appendBriefMessage(role, content) {
  const message = document.createElement("div");
  message.className = `brief-chat-message ${role}`;
  message.textContent = content;
  $("briefChatLog").append(message);
  $("briefChatLog").scrollTop = $("briefChatLog").scrollHeight;
}

async function openCampaign(id) {
  const detail = await api(`/api/campaigns/${id}`);
  state.activeId = id;
  state.activeDetail = detail;
  renderSidebar();
  $("createView").classList.add("hidden");
  $("campaignView").classList.remove("hidden");
  renderCampaignDetail();
}

function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
}

function renderStepper(c) {
  const approvalComplete = !["awaiting_approval", "revision_requested", "planning"].includes(c.status);
  const executionComplete = ["running", "optimized", "simulation", "simulation_optimized"].includes(c.status);
  const steps = [
    { label: "1. Planning Agent", state: "done" },
    { label: "2. Creative Agent", state: "done" },
    { label: "3. Human Approval", state: approvalComplete ? "done" : "current" },
    { label: "4. Prepare Drafts", state: executionComplete ? "done" : approvalComplete ? "current" : "pending" },
    {
      label: "5. Analytics & Feedback",
      state: c.optimization_cycle > 0 ? "done" : executionComplete ? "current" : "pending",
    },
  ];
  $("agentStepper").innerHTML = steps
    .map(
      (st) => `<div class="step-node ${st.state}"><span class="step-dot"></span><span>${st.label}</span></div>`
    )
    .join("");
}

function renderCampaignDetail() {
  const d = state.activeDetail;
  if (!d) return;
  const c = d.campaign;
  const s = c.strategy || {};
  const cur = c.currency || "INR";
  const awaiting = c.status === "awaiting_approval" || c.status === "revision_requested";
  const executionStatuses = [
    "approved_pending_publish",
    "approved_requires_setup",
    "draft_incomplete",
    "execution_failed",
    "ready_to_publish",
    "publish_failed",
    "partially_published",
    "publishing",
    "live",
  ];
  const linkedAdCampaign = (d.analytics?.channels || []).some(
    (channel) =>
      ["meta_facebook", "meta_instagram", "google_ads"].includes(channel.channel) &&
      channel.external_campaign_id
  );
  const syncButton = $("syncPlatformMetricsBtn");
  syncButton.disabled = !linkedAdCampaign;
  syncButton.title = linkedAdCampaign
    ? "Fetch actual reach, impressions, clicks, and spend from linked ad accounts."
    : "Prepare an approved Meta or Google campaign draft before syncing platform metrics.";

  $("campTitle").textContent = c.name;
  $("campSubtitle").textContent = `${c.product_name} • ${c.target_location} • Price ${fmtCurrency(c.selling_price, cur)} • Product cost ${fmtCurrency(c.unit_cost, cur)} • ${c.campaign_duration_days}-day plan`;
  $("campStatusBadge").textContent = c.status.replaceAll("_", " ");
  $("campStatusBadge").className = `status-badge ${c.status}`;
  $("campSourceBadge").textContent = `LangGraph • ${s.planner_source || "built-in"}`;
  $("campCycleBadge").textContent = `Opt Cycle #${c.optimization_cycle || 0}`;
  $("openLandingLink").href = c.landing_url;

  const usesMeta = (c.channels || []).some((channel) =>
    ["meta_facebook", "meta_instagram"].includes(channel)
  );
  const hasMetaImage = Boolean(c.meta_image_url);
  $("campaignMetaImageCard").classList.toggle("hidden", !usesMeta);
  $("campaignMetaImageStatus").textContent = hasMetaImage
    ? `Image URL ready for Meta: ${c.meta_image_url}`
    : "Upload a JPG/PNG or add a public HTTPS image URL before approving Meta drafts.";
  $("campaignMetaImagePreview").classList.toggle("hidden", !hasMetaImage);
  $("campaignMetaImagePreview").src = c.meta_image_url || "";
  $("approveLaunchBtn").disabled = !awaiting || (usesMeta && !hasMetaImage);

  $("approvalBanner").classList.toggle("hidden", !awaiting);
  $("executionStatusBanner").classList.toggle("hidden", !executionStatuses.includes(c.status));
  const hasRetryableChannel = (d.analytics?.channels || []).some(
    (channel) => ["unavailable", "failed"].includes(channel.execution_mode)
  );
  $("retryDraftSetupBtn").classList.toggle("hidden", !hasRetryableChannel);
  const canPublish =
    ["ready_to_publish", "publish_failed", "partially_published", "publishing"].includes(c.status) &&
    (d.analytics?.channels || []).some(
      (channel) =>
        ["meta_facebook", "meta_instagram", "google_ads"].includes(channel.channel) &&
        channel.execution_mode === "paused_draft"
    );
  $("publishAdsBtn").classList.toggle("hidden", !canPublish);
  const executionMessages = {
    approved_pending_publish: "Approval is recorded, but no ads or messages are live. Selected ad channels still need complete paused drafts; check channel setup in Agent Logs. Run Sandbox Simulation to test planning and analytics—those results are estimates, not actual platform data.",
    approved_requires_setup: "Approval is recorded, but selected channels need provider setup. Nothing has been published or sent. Run Sandbox Simulation to test the plan; its results are estimates.",
    draft_incomplete: "One or more ad drafts are incomplete. Nothing can spend. Fix setup and retry before publishing. Sandbox results remain estimates, not actual platform data.",
    execution_failed: "Draft preparation failed for one or more channels. Review channel statuses and fix setup before retrying.",
    ready_to_publish: "Complete ad drafts are paused and cannot spend. Publishing will enable the configured Meta/Google campaigns and may incur ad charges.",
    publish_failed: "Publishing failed before every campaign was enabled. Review provider status, then retry with a fresh confirmation.",
    partially_published: "Some provider campaigns are live and may spend. Review channel statuses before retrying the remaining campaigns.",
    publishing: "Publishing is in progress. Wait for the request to finish; if it remains stuck, retrying requires a fresh confirmation.",
    live: "All selected Meta/Google ad campaigns are enabled. Sync actual platform metrics to verify delivery and spend.",
  };
  $("executionStatusText").textContent = executionMessages[c.status] || "";
  $("runPulseBtn").disabled = awaiting;
  $("runFullBtn").disabled = awaiting;

  renderStepper(c);
  renderOverviewTab(d);
  renderStrategyTab(d);
  renderCreativesTab(d);
  renderAnalyticsTab(d);
}

function renderOverviewTab(d) {
  const c = d.campaign;
  const s = c.strategy || {};
  const ue = s.unit_economics || {};
  const proj = s.projections || {};
  const schedule = s.schedule || {};
  const t = d.analytics?.totals || {};
  const reporting = d.analytics?.reporting || {};
  const cur = c.currency || "INR";
  const launched =
    ["running", "optimized", "simulation", "simulation_optimized"].includes(c.status)
    || ["simulation", "mixed"].includes(reporting.basis);
  const simulation = reporting.basis === "simulation";
  const mixed = reporting.basis === "mixed";
  const awaiting = ["awaiting_approval", "revision_requested"].includes(c.status);
  const metricsUnavailable = launched && reporting.basis === "utm_tracking_only";
  const performanceLabel = simulation
    ? "Simulated"
    : mixed
      ? "Blended (includes simulation)"
      : metricsUnavailable
        ? "Unavailable"
        : "Actual";
  const reachLabel = metricsUnavailable ? "Reach (not synced)" : `${performanceLabel} Reach`;
  const reachValue = metricsUnavailable
    ? "—"
    : fmtNum(launched ? t.reached_audience : proj.projected_reached, cur);
  const roasValue = metricsUnavailable
    ? "—"
    : launched
      ? (t.roas == null ? "—" : `${t.roas}x`)
      : `${proj.projected_roas}x`;
  const profitValue = metricsUnavailable
    ? "—"
    : launched
      ? (t.net_profit == null ? "—" : fmtCurrency(t.net_profit, cur))
      : fmtCurrency(proj.projected_net_profit, cur);

  $("overviewKpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Targeted Audience (${esc(c.target_location)})</div>
      <div class="kpi-value">${fmtNum(c.target_audience_size, cur)}</div>
      <div class="kpi-sub">${fmtLakhs(c.target_audience_size)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${launched ? reachLabel : "Expected Reach"}</div>
      <div class="kpi-value">${reachValue}</div>
      <div class="kpi-sub">${launched ? (t.reach_pct == null ? "Provider reach data unavailable" : `${t.reach_pct}% of target`) : "After approval"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${launched ? `${performanceLabel} ROAS & CAC` : "Projected ROAS & CAC"}</div>
      <div class="kpi-value">${roasValue}</div>
      <div class="kpi-sub">${metricsUnavailable ? "Spend data unavailable" : `CAC: ${launched ? (t.cac == null ? "—" : fmtCurrency(t.cac, cur)) : fmtCurrency(proj.projected_cac, cur)} (Max: ${fmtCurrency(ue.max_profitable_cac, cur)})`}</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">${launched ? `${performanceLabel} Net Profit` : "Projected Net Profit"}</div>
      <div class="kpi-value">${profitValue}</div>
      <div class="kpi-sub">Contribution/unit: ${fmtCurrency(ue.contribution_margin_per_unit, cur)} (${ue.contribution_margin_pct}%)</div>
    </div>
  `;

  $("overviewSummary").innerHTML = `
    <p><strong>Product:</strong> ${esc(c.product_name)} — ${esc(c.product_description)}</p>
    <p><strong>Target Location &amp; Profile:</strong> ${esc(c.target_location)} • ${esc(c.target_audience_desc)}</p>
    <p><strong>Core Offer:</strong> ${esc(s.core_offer || "")}</p>
    <p><strong>Schedule:</strong> ${esc(schedule.start_date || c.campaign_start_date)}–${esc(schedule.end_date || "")} • ${esc(c.campaign_duration_days)} days • ${esc(c.campaign_timezone)}. Planned average budget: ${fmtCurrency(schedule.average_daily_budget, cur)}/day.</p>
    <p><strong>Sales target:</strong> ${c.sales_target_units == null ? "Not specified" : `${fmtNum(c.sales_target_units)} units`}; estimated plan: ${fmtNum(proj.projected_conversions)} conversions (${proj.sales_target_attainment_pct == null ? "no target comparison" : `${proj.sales_target_attainment_pct}% of target`}).</p>
    <p><strong>Goal (${esc(c.goal_type)}):</strong> ${fmtCurrency(c.goal_target, cur)} (${ue.target_units_for_goal ?? "N/A"} units needed after entered variable and fixed costs).</p>
    <p class="muted" style="margin-bottom:0;"><strong>Workflow:</strong> Planning Agent &amp; Creative Agent have completed. ${launched ? "Review Analytics and confirm the data source before making decisions." : awaiting ? "Review briefs &amp; UTM links, then approve to prepare drafts; this does not publish ads or send messages." : "Approval is recorded, but the campaign is not live. Review execution status and channel setup."}</p>
  `;

  const msgs = d.agent_messages || [];
  const log = $("agentChatLog");
  log.innerHTML = msgs
    .map((m) => `<div class="chat-msg ${m.role}">${esc(m.content)}</div>`)
    .join("");
  log.scrollTop = log.scrollHeight;
}

function renderStrategyTab(d) {
  const c = d.campaign;
  const s = c.strategy || {};
  const ue = s.unit_economics || {};
  const proj = s.projections || {};
  const cur = c.currency || "INR";

  $("unitEconGrid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Gross Margin / Unit</div>
      <div class="kpi-value">${fmtCurrency(ue.gross_margin_per_unit, cur)}</div>
      <div class="kpi-sub">${ue.gross_margin_pct}% margin</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Break-even Units &amp; ROAS</div>
      <div class="kpi-value">${ue.break_even_units ?? "N/A"}</div>
      <div class="kpi-sub">Break-even ROAS: ${ue.break_even_roas ? `${ue.break_even_roas}x` : "N/A"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Target Units (${esc(ue.goal_type || "profit")})</div>
      <div class="kpi-value">${ue.target_units_for_goal ?? "N/A"}</div>
      <div class="kpi-sub">Goal: ${fmtCurrency(ue.goal_target, cur)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Declared Sales Target</div>
      <div class="kpi-value">${c.sales_target_units == null ? "Not set" : fmtNum(c.sales_target_units)}</div>
      <div class="kpi-sub">${proj.sales_target_attainment_pct == null ? "Enter a target for comparison" : `${proj.sales_target_attainment_pct}% of target projected`}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Contribution Margin / Unit</div>
      <div class="kpi-value">${fmtCurrency(ue.contribution_margin_per_unit, cur)}</div>
      <div class="kpi-sub">After entered variable costs; before marketing</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Max Profitable / Target CAC</div>
      <div class="kpi-value">${fmtCurrency(ue.target_cac, cur)}</div>
      <div class="kpi-sub">Hard ceiling: ${fmtCurrency(ue.max_profitable_cac, cur)}</div>
    </div>
  `;

  $("costBreakdown").innerHTML = `
    <table>
      <tbody>
        <tr><th>Product manufacturing / unit</th><td>${fmtCurrency(ue.unit_cost, cur)}</td></tr>
        <tr><th>Shipping / unit</th><td>${fmtCurrency(ue.shipping_cost_per_unit, cur)}</td></tr>
        <tr><th>Fulfillment / unit</th><td>${fmtCurrency(ue.fulfillment_cost_per_unit, cur)}</td></tr>
        <tr><th>Payment processing / unit</th><td>${fmtCurrency(ue.payment_processing_fee_per_unit, cur)} (${ue.payment_processing_fee_percent}%)</td></tr>
        <tr><th>Other variable cost / unit</th><td>${fmtCurrency(ue.other_variable_cost_per_unit, cur)}</td></tr>
        <tr><th>Total variable cost / unit</th><td>${fmtCurrency(ue.variable_cost_per_unit, cur)}</td></tr>
        <tr><th>Contribution margin / unit</th><td>${fmtCurrency(ue.contribution_margin_per_unit, cur)}</td></tr>
        <tr><th>One-time campaign / setup cost</th><td>${fmtCurrency(ue.one_time_campaign_cost, cur)}</td></tr>
      </tbody>
    </table>
    <p class="muted">${(s.financial_assumptions || []).map(esc).join(" ")}</p>
  `;

  const plan = s.channel_plan || [];
  $("allocationTableWrap").innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Channel</th>
          <th>Budget Allocation</th>
          <th>Targeted Audience</th>
          <th>Expected Reach</th>
          <th>Expected Leads</th>
          <th>Expected Conversions</th>
        </tr>
      </thead>
      <tbody>
        ${plan
          .map(
            (p) => `<tr>
              <td><strong>${esc(p.label)}</strong></td>
              <td>${fmtCurrency(p.allocated_budget, cur)} (${p.budget_pct}%)</td>
              <td>${fmtNum(p.targeted_audience, cur)}</td>
              <td>${fmtNum(p.projected_reached, cur)}</td>
              <td>${fmtNum(p.projected_interested, cur)}</td>
              <td>${fmtNum(p.projected_conversions, cur)}</td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>
  `;

  const assumptions = s.projection_assumptions || {};
  const assumedRates = Object.entries(assumptions.channel_rates || {})
    .map(
      ([channel, rates]) => `<li><strong>${esc(channel)}:</strong>
        budget weight ${Number(rates.budget_weight * 100).toFixed(0)}%,
        audience weight ${Number(rates.audience_weight * 100).toFixed(0)}%,
        reach ${Number(rates.reach_rate * 100).toFixed(0)}%,
        frequency ${Number(rates.frequency).toFixed(1)},
        CTR ${Number(rates.click_through_rate * 100).toFixed(1)}%,
        click-to-lead ${Number(rates.click_to_lead_rate * 100).toFixed(0)}%,
        lead-to-conversion ${Number(rates.lead_to_conversion_rate * 100).toFixed(0)}%</li>`
    )
    .join("");
  $("projectionAssumptions").innerHTML = `
    <details class="projection-assumptions">
      <summary>Projection assumptions &amp; data source</summary>
      <p>${esc(assumptions.source || "Projected metrics are estimates, not actual results.")}</p>
      <p>${esc(assumptions.audience_allocation || "")}</p>
      <ul>${assumedRates}</ul>
    </details>
  `;

  const segs = (s.audience_segments || []).map((x) => `<li>${esc(x)}</li>`).join("");
  const rationale = Object.entries(s.channel_rationale || {})
    .map(([k, v]) => `<li><strong>${esc(k)}:</strong> ${esc(v)}</li>`)
    .join("");
  $("positioningBlock").innerHTML = `
    <p><strong>Location:</strong> ${esc(c.target_location)}</p>
    <p><strong>Positioning:</strong> ${esc(s.positioning || "")}</p>
    <p><strong>Target Segments:</strong></p><ul>${segs}</ul>
    <p><strong>Channel Playbook:</strong></p><ul>${rationale}</ul>
  `;

  const phases = (s.launch_phases || [])
    .map((ph) => `<li><strong>${esc(ph.phase)} (${esc(ph.window)}):</strong> ${esc(ph.focus)} <span class="muted">Planned budget: ${fmtCurrency(ph.budget, cur)}</span></li>`)
    .join("");
  const levers = (s.profit_levers || []).map((l) => `<li>${esc(l)}</li>`).join("");
  $("phasesBlock").innerHTML = `
    <p><strong>Rollout Timeline:</strong></p><ul>${phases}</ul>
    <p><strong>Profit &amp; ROAS Levers:</strong></p><ul>${levers}</ul>
  `;
}

function renderCreativesTab(d) {
  const creatives = d.creatives || [];
  const audience = d.audience || {};
  const messagingCreatives = creatives.filter(
    (creative) => creative.channel === "email" || creative.channel === "sms"
  );
  const audienceSelect = $("audienceCreativeSelect");
  const previousCreativeId = audienceSelect.value;
  audienceSelect.innerHTML = [
    '<option value="">Select an email or SMS creative</option>',
    ...messagingCreatives.map(
      (creative) =>
        `<option value="${esc(creative.id)}">${esc(creative.channel_label)} — ${esc(creative.variant_name)}</option>`
    ),
  ].join("");
  if (messagingCreatives.some((creative) => creative.id === previousCreativeId)) {
    audienceSelect.value = previousCreativeId;
  }
  $("audienceSendConfirm").checked = false;
  const deliverySummary = Object.entries(audience.deliveries || {})
    .map(([status, count]) => `${status.replaceAll("_", " ")}: ${fmtNum(count)}`)
    .join(" • ");
  $("campaignAudienceStatus").textContent =
    `Audience: ${fmtNum(audience.contacts || 0)} imported • ` +
    `${fmtNum(audience.email_eligible || 0)} eligible for email • ` +
    `${fmtNum(audience.sms_eligible || 0)} eligible for SMS.` +
    (deliverySummary ? ` Delivery records: ${deliverySummary}.` : "") +
    " Provider callback statuses reflect delivery/bounce events when configured; provider acceptance alone is not proof of delivery.";

  $("importAudienceBtn").onclick = async () => {
    const file = $("audienceCsvFile").files?.[0];
    if (!file) {
      showToast("Choose a CSV file first.");
      return;
    }
    if (file.size > 2_000_000) {
      showToast("CSV files must be 2 MB or smaller.");
      return;
    }
    const button = $("importAudienceBtn");
    button.disabled = true;
    try {
      const result = await api(`/api/campaigns/${d.campaign.id}/audience/import`, {
        method: "POST",
        body: JSON.stringify({ csv_text: await file.text() }),
      });
      $("audienceCsvFile").value = "";
      state.activeDetail = await api(`/api/campaigns/${d.campaign.id}`);
      renderCampaignDetail();
      showToast(
        `Imported ${result.imported}; skipped ${result.duplicates} duplicates and ${result.excluded_unconsented} without consent.`
      );
    } catch (err) {
      showToast(err.message);
    } finally {
      button.disabled = false;
    }
  };

  $("sendAudienceBtn").onclick = async () => {
    const creativeId = audienceSelect.value;
    const creative = messagingCreatives.find((item) => item.id === creativeId);
    if (!creative) {
      showToast("Select an email or SMS creative first.");
      return;
    }
    if (!$("audienceSendConfirm").checked) {
      showToast("Confirm that you have permission to contact these recipients.");
      return;
    }
    const eligible =
      creative.channel === "email"
        ? audience.email_eligible || 0
        : audience.sms_eligible || 0;
    if (!eligible) {
      showToast(`There are no opted-in ${creative.channel} recipients to send to.`);
      return;
    }
    if (
      !window.confirm(
        `Send the selected ${creative.channel.toUpperCase()} creative to up to ${Math.min(eligible, 500)} opted-in contacts? Provider charges may apply.`
      )
    ) {
      return;
    }

    const button = $("sendAudienceBtn");
    button.disabled = true;
    try {
      const result = await api(`/api/campaigns/${d.campaign.id}/audience/send`, {
        method: "POST",
        body: JSON.stringify({ creative_id: creativeId, confirmed: true }),
      });
      $("audienceSendConfirm").checked = false;
      state.activeDetail = await api(`/api/campaigns/${d.campaign.id}`);
      renderCampaignDetail();
      showToast(
        `Queued ${result.queued} ${result.channel.toUpperCase()} messages; ${result.remaining} eligible contacts remain.`
      );
    } catch (err) {
      showToast(err.message);
    } finally {
      button.disabled = false;
    }
  };

  const channels = ["all", ...new Set(creatives.map((x) => x.channel))];
  const labels = {
    all: "All Channels",
    meta_facebook: "Meta Facebook",
    meta_instagram: "Meta Instagram",
    google_ads: "Google Ads",
    email: "Email",
    sms: "SMS",
  };

  $("creativeFilters").innerHTML = channels
    .map(
      (ch) => `<button class="filter-pill ${state.creativeFilter === ch ? "active" : ""}" data-ch="${ch}">${labels[ch] || ch}</button>`
    )
    .join("");

  $("creativeFilters").querySelectorAll(".filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.creativeFilter = btn.dataset.ch;
      renderCreativesTab(state.activeDetail);
    });
  });

  const filtered =
    state.creativeFilter === "all"
      ? creatives
      : creatives.filter((x) => x.channel === state.creativeFilter);

  $("creativesGrid").innerHTML = filtered
    .map((cr) => {
      const brief = cr.creative_brief || {};
      const briefHtml = `
        <div class="brief-box">
          <div><strong>Creative Brief • Angle:</strong> ${esc(brief.angle || "")}</div>
          <div><strong>Tone:</strong> ${esc(brief.tone || "")} • <strong>KPI:</strong> ${esc(brief.kpi_focus || "")}</div>
          <div><strong>Visual / Format:</strong> ${esc(brief.visual_direction || "")}</div>
        </div>
      `;

      let bodyPreview = "";
      if (cr.channel === "meta_facebook" || cr.channel === "meta_instagram") {
        bodyPreview = `
          ${cr.svg_markup ? `<div class="svg-preview">${cr.svg_markup}</div>` : ""}
          <div><strong>${esc(cr.headline)}</strong></div>
          <div class="muted" style="color:#e2e8f0;">${esc(cr.body_text)}</div>
          <div class="muted" style="font-size:12px;">CTA: <strong>${esc(cr.cta_text)}</strong> • ${esc(cr.metadata?.hashtags || "")}</div>
        `;
      } else if (cr.channel === "google_ads") {
        const kws = (cr.metadata?.keywords || [])
          .map((k) => `<span class="kw-chip">${esc(k)}</span>`)
          .join("");
        bodyPreview = `
          <div class="serp-box">
            <div class="serp-url">Sponsored • ${esc(cr.tracking_url.split("?")[0])}</div>
            <div class="serp-title">${esc((cr.metadata?.headlines || [cr.headline]).join(" | "))}</div>
            <div class="serp-desc">${esc((cr.metadata?.descriptions || [cr.body_text]).join(" "))}</div>
          </div>
          <div class="kw-chips">${kws}</div>
        `;
      } else if (cr.channel === "email") {
        bodyPreview = `
          <div style="font-size:13px;"><strong>Subject:</strong> ${esc(cr.metadata?.subject || cr.headline)}</div>
          <div class="email-preview">${cr.metadata?.email_html_rendered || esc(cr.body_text)}</div>
          <div class="email-send-row">
            <input type="email" placeholder="Send real test email (SMTP / SendGrid)..." data-email-input="${cr.id}" />
            <button class="btn btn-secondary" data-send-email="${cr.id}">Send Email</button>
          </div>
        `;
      } else if (cr.channel === "sms") {
        bodyPreview = `
          <div class="sms-phone">
            <div class="sms-bubble">${esc(cr.body_text)}</div>
            <div class="muted" style="font-size:11px;margin-top:8px;">Rendered length: ${cr.body_text.length} chars (includes UTM tracking URL)</div>
          </div>
        `;
      }

      const utmChips = Object.entries(cr.utm_params || {})
        .map(([k, v]) => `<span class="utm-chip">${esc(k)}=${esc(v)}</span>`)
        .join("");

      return `<div class="creative-card">
        <div class="creative-top">
          <span class="channel-tag">${esc(cr.channel_label)}</span>
          <span class="muted" style="font-size:12px;">${esc(cr.variant_name)}</span>
        </div>
        ${briefHtml}
        ${bodyPreview}
        <div class="tracking-box">
          <div class="utm-chips">${utmChips}</div>
          <div class="tracking-url">${esc(cr.tracking_url)}</div>
          <div class="tracking-actions">
            <button class="btn btn-ghost copy-link-btn" data-url="${esc(cr.tracking_url)}">Copy UTM Link</button>
            <a class="btn btn-secondary" href="${esc(cr.tracking_url)}" target="_blank">↗ Test Tracking Link</a>
            ${cr.has_svg ? `<a class="btn btn-ghost" href="/api/creatives/${cr.id}/svg" target="_blank">Download Poster</a>` : ""}
          </div>
        </div>
      </div>`;
    })
    .join("");

  $("creativesGrid").querySelectorAll(".copy-link-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await navigator.clipboard.writeText(btn.dataset.url);
      showToast("UTM tracking link copied to clipboard!");
    });
  });

  $("creativesGrid").querySelectorAll("[data-send-email]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.sendEmail;
      const input = document.querySelector(`[data-email-input="${id}"]`);
      const recipient = input?.value.trim();
      if (!recipient) {
        showToast("Enter a recipient email address first.");
        return;
      }
      try {
        btn.disabled = true;
        await api(`/api/campaigns/${d.campaign.id}/send-email`, {
          method: "POST",
          body: JSON.stringify({ creative_id: id, recipient_email: recipient }),
        });
        showToast(`Email dispatched to ${recipient}!`);
      } catch (err) {
        showToast(err.message);
      } finally {
        btn.disabled = false;
      }
    });
  });
}

function renderAnalyticsTab(d) {
  const c = d.campaign;
  const cur = c.currency || "INR";
  const t = d.analytics?.totals || {};
  const chs = d.analytics?.channels || [];
  const recs = d.recommendations || [];
  const reporting = d.analytics?.reporting || {};
  const reportingBasis = reporting.basis || "not_started";
  const syncedAt = t.platform_metrics_synced_at
    ? ` Last ad-metrics sync: ${new Date(t.platform_metrics_synced_at).toLocaleString()}.`
    : "";
  const deliveryStatuses = Object.entries(d.audience?.deliveries || {})
    .map(([status, count]) => `${status.replaceAll("_", " ")} ${fmtNum(count)}`)
    .join(" • ");
  const deliveryNote = deliveryStatuses
    ? ` Message callback totals: ${deliveryStatuses}.`
    : "";
  $("analyticsReportingNote").textContent =
    (reporting.note || "Projection and reporting source details are unavailable.") +
    syncedAt +
    deliveryNote;
  const performanceLabel =
    reportingBasis === "simulation"
      ? "Simulated"
      : reportingBasis === "mixed"
        ? "Blended (includes simulation)"
        : reportingBasis === "utm_tracking_only"
          ? "UTM-tracked"
            : reportingBasis === "commerce_events"
              ? "Commerce-reported"
          : "Reported";
  const reachLabel =
    ["utm_tracking_only", "commerce_events", "provider_setup"].includes(reportingBasis)
      ? "Reach (not synced)"
      : `${performanceLabel} Reach`;
  const metricValue = (value, formatter) =>
    value == null ? "—" : formatter(value);

  $("analyticsKpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Targeted vs. ${reachLabel}</div>
      <div class="kpi-value">${metricValue(t.reached_audience, (value) => fmtNum(value, cur))} / ${fmtNum(t.targeted_audience, cur)}</div>
      <div class="kpi-sub">${metricValue(t.reach_pct, (value) => `${value}%`)} reach (${fmtLakhs(t.targeted_audience)} target) • ${metricValue(t.impressions, (value) => `${fmtNum(value, cur)} impr.`)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Clicks &amp; Engagement</div>
      <div class="kpi-value">${fmtNum(t.clicks, cur)} • ${fmtNum(t.engagements, cur)}</div>
      <div class="kpi-sub">CTR: ${metricValue(t.ctr_pct, (value) => `${value}%`)} • Eng. Rate: ${metricValue(t.engagement_rate_pct, (value) => `${value}%`)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Leads &amp; Interested Customers</div>
      <div class="kpi-value">${fmtNum(t.leads_interested, cur)}</div>
      <div class="kpi-sub">${metricValue(t.lead_rate_pct, (value) => `${value}%`)} of reached • ${t.live_interested || 0} UTM leads / ${t.live_clicks || 0} UTM clicks</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Verified Paid Orders</div>
      <div class="kpi-value">${metricValue(t.actual_paid_orders, (value) => fmtNum(value, cur))}</div>
      <div class="kpi-sub">${t.actual_net_revenue == null ? "Order webhook data unavailable" : `Net order revenue: ${fmtCurrency(t.actual_net_revenue, cur)} • Refunds: ${fmtCurrency(t.actual_refunds, cur)}`}</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">Revenue, Spend &amp; Profit</div>
      <div class="kpi-value">${metricValue(t.net_profit, (value) => fmtCurrency(value, cur))}</div>
      <div class="kpi-sub">Revenue ${metricValue(t.gross_revenue, (value) => fmtCurrency(value, cur))} • Spend ${metricValue(t.ad_spend, (value) => fmtCurrency(value, cur))} • Variable costs ${metricValue(t.total_variable_costs, (value) => fmtCurrency(value, cur))} • Setup ${metricValue(t.one_time_campaign_cost, (value) => fmtCurrency(value, cur))} • Goal ${metricValue(t.goal_attainment_pct, (value) => `${value}%`)}</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">ROAS &amp; CAC</div>
      <div class="kpi-value">${metricValue(t.roas, (value) => `${value}x`)} • ${metricValue(t.cac, (value) => fmtCurrency(value, cur))}</div>
      <div class="kpi-sub">Break-even ROAS: ${t.break_even_roas || "N/A"}x • Max CAC: ${fmtCurrency(t.max_profitable_cac, cur)}</div>
    </div>
  `;

  $("optCycleLabel").textContent = `Optimization Cycle #${c.optimization_cycle || 0}`;
  const pendingCount = recs.filter((r) => r.status === "pending").length;
  $("applyOptBtn").disabled = pendingCount === 0;

  $("recommendationsList").innerHTML = recs.length
    ? recs
        .map(
          (r) => `<div class="rec-row sev-${esc(r.severity)}">
            <div>
              <div style="display:flex;gap:8px;align-items:center;margin-bottom:4px;">
                <span class="sev-pill ${esc(r.severity)}">${esc(r.severity)}</span>
                <strong>${esc(r.channel_label)}</strong>
                <span class="muted" style="font-size:12px;">(${esc(r.issue_type)})</span>
              </div>
              <div style="font-size:13px;">${esc(r.diagnosis)}</div>
              <div class="muted" style="font-size:12.5px;color:#cbd5e1;margin-top:3px;"><strong>Action:</strong> ${esc(r.recommended_action)}</div>
            </div>
            <div class="rec-status">${esc(r.status)}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">Approve &amp; launch the campaign or click <em>Run Analytics Audit</em> to generate optimization recommendations.</div>`;

  const maxTarget = Math.max(1, t.targeted_audience || 1);
  const stages = [
    { label: "Targeted Audience", val: t.targeted_audience || 0 },
    {
      label: reachLabel,
      val: t.reached_audience || 0,
      display: t.reached_audience == null ? "—" : fmtNum(t.reached_audience, cur),
    },
    { label: "Total Engagements", val: t.engagements || 0 },
    { label: "Clicks", val: t.clicks || 0 },
    { label: "Leads / Interested", val: t.leads_interested || 0 },
    {
      label: reportingBasis === "simulation" ? "Simulated Conversions" : "Verified Paid Orders",
      val: reportingBasis === "simulation" ? (t.simulated_conversions || 0) : (t.actual_paid_orders || 0),
    },
  ];
  $("funnelViz").innerHTML = stages
    .map((st) => {
      const pct = st.val > 0 ? Math.max(3, Math.round((st.val / maxTarget) * 100)) : 0;
      return `<div class="funnel-row">
        <div class="funnel-head">
          <span>${st.label}</span>
          <strong>${st.display || fmtNum(st.val, cur)}</strong>
        </div>
        <div class="funnel-bar-bg"><div class="funnel-bar-fill" style="width:${pct}%"></div></div>
      </div>`;
    })
    .join("");

  const events = d.tracking_events || [];
  $("liveEventsList").innerHTML = events.length
    ? events
        .map(
          (ev) => `<div class="event-row">
            <div>
              <strong>${esc(ev.event_type.toUpperCase())}</strong> • ${esc(ev.channel)}
              ${ev.order_id ? `<div class="muted">Order ${esc(ev.order_id)} • ${fmtCurrency(ev.amount, ev.currency)} • ${ev.quantity} unit(s)</div>` : ev.lead_name ? `<div class="muted">${esc(ev.lead_name)} (${esc(ev.lead_contact)})</div>` : `<div class="muted">UTM: ${esc(ev.utm_params?.utm_source || "")} / ${esc(ev.tracking_code)}</div>`}
            </div>
            <div class="muted">${new Date(ev.created_at).toLocaleTimeString()}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">No tracked clicks, leads, or verified paid orders yet. Order counts require signed commerce webhook events.</div>`;

  $("channelOutputTable").innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Channel</th>
          <th>Source / Provider ID</th>
          <th>Reach</th>
          <th>Clicks (CTR)</th>
          <th>Leads</th>
          <th>Sales</th>
          <th>Spend</th>
          <th>Revenue</th>
          <th>ROAS</th>
          <th>CAC</th>
        </tr>
      </thead>
      <tbody>
        ${chs
          .map(
            (ch) => `<tr>
              <td><strong>${esc(ch.label)}</strong></td>
              <td><span class="muted">${esc(ch.metrics_source || ch.execution_mode)}</span><br/><span style="font-size:11px;color:#60a5fa;">${esc(ch.external_campaign_id || "-")}</span></td>
              <td>${metricValue(ch.actual_platform_reach ?? ch.reached_audience, (value) => fmtNum(value, cur))}</td>
              <td>${fmtNum(ch.clicks, cur)} (${metricValue(ch.ctr_pct, (value) => `${value}%`)})</td>
              <td>${fmtNum(ch.leads_interested, cur)}</td>
              <td>${fmtNum(ch.conversions, cur)}</td>
              <td>${metricValue(ch.actual_platform_spend ?? ch.spend, (value) => fmtCurrency(value, cur))}</td>
              <td>${fmtCurrency(ch.revenue, cur)}</td>
              <td><strong>${metricValue(ch.roas, (value) => `${value}x`)}</strong></td>
              <td>${metricValue(ch.cac, (value) => fmtCurrency(value, cur))}</td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>
  `;
}

// Event bindings
$("newCampaignBtn").addEventListener("click", () => {
  state.briefMessages = [];
  $("briefChatLog").innerHTML = `<div class="brief-chat-message agent">Hi! Tell me about the campaign you want to run. For example: “Launch our insulated coffee mug for ₹1,499, it costs ₹500 to make, and we have ₹1 lakh for ads targeting office workers in Mumbai.”</div>`;
  $("briefChatInput").value = "";
  setCreationMode("chat");
  showCreateView();
});
$("showBriefChatBtn").addEventListener("click", () => setCreationMode("chat"));
$("showCampaignFormBtn").addEventListener("click", () => setCreationMode("form"));

$("briefChatForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = $("briefChatInput").value.trim();
  if (!message) return;

  state.briefMessages.push(message);
  appendBriefMessage("user", message);
  $("briefChatInput").value = "";
  const btn = $("briefChatSubmitBtn");
  btn.disabled = true;
  btn.textContent = "Thinking...";

  try {
    const result = await api("/api/campaigns/from-brief", {
      method: "POST",
      body: JSON.stringify({ brief: state.briefMessages.join("\n") }),
    });
    appendBriefMessage("agent", result.message);
    if (result.status !== "created") return;

    state.activeId = result.campaign.id;
    state.activeDetail = result;
    const listRes = await api("/api/campaigns");
    state.campaigns = listRes.campaigns || [];
    renderSidebar();
    $("createView").classList.add("hidden");
    $("campaignView").classList.remove("hidden");
    renderCampaignDetail();
    switchTab("creatives");
    showToast("Plan & creatives ready! Review and approve to launch.");
  } catch (err) {
    appendBriefMessage("agent", err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Send to AI";
  }
});

document.querySelectorAll(".pill-btn[data-aud]").forEach((btn) => {
  btn.addEventListener("click", () => {
    $("audienceSize").value = btn.dataset.aud;
  });
});

$("fillSampleBtn").addEventListener("click", () => {
  $("campName").value = "HydroPulse Smart Bottle Launch";
  $("productName").value = "HydroPulse Insulated Smart Bottle";
  $("currency").value = "INR";
  $("targetLocation").value = "Bengaluru, Mumbai & Delhi NCR";
  $("productDesc").value =
    "Self-cleaning stainless steel water bottle with hydration reminder glow ring and 24-hour temperature lock.";
  $("sellingPrice").value = "1999";
  $("unitCost").value = "650";
  $("marketingBudget").value = "150000";
  $("goalType").value = "profit";
  $("goalTarget").value = "400000";
  $("salesTargetUnits").value = "500";
  $("campaignDurationDays").value = "30";
  $("campaignStartDate").value = localDateInputValue();
  $("campaignTimezone").value = "Asia/Kolkata";
  $("metaImageUrl").value = "";
  $("metaImageFile").value = "";
  $("audienceSize").value = "500000";
  $("audienceDesc").value = "Urban fitness enthusiasts, office professionals & college students aged 21-38";
  $("marketingNotes").value =
    "Highlight daily hydration health benefits, launch pricing at ₹1,999, and strong visual urgency on Instagram + SMS.";
  showToast("Loaded sample product targeting 5 Lakhs audience!");
});

$("createCampaignForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const channels = Array.from(
    document.querySelectorAll('input[name="channels"]:checked')
  ).map((el) => el.value);
  if (!channels.length) {
    showToast("Select at least one marketing channel.");
    return;
  }
  const metaImageFile = $("metaImageFile").files[0] || null;
  const metaImageUrl = $("metaImageUrl").value.trim();
  if (metaImageFile && metaImageUrl) {
    showToast("Choose either an image URL or an upload, not both.");
    return;
  }
  if (metaImageFile) {
    try {
      validateMetaImageFile(metaImageFile);
    } catch (err) {
      showToast(err.message);
      return;
    }
  }
  const btn = $("createSubmitBtn");
  btn.disabled = true;
  btn.textContent = "Running LangGraph Planning & Creative Agents...";
  try {
    const detail = await api("/api/campaigns", {
      method: "POST",
      body: JSON.stringify({
        name: $("campName").value.trim(),
        product_name: $("productName").value.trim(),
        product_description: $("productDesc").value.trim(),
        destination_url: $("destinationUrl").value.trim() || null,
        target_audience_desc: $("audienceDesc").value.trim(),
        target_location: $("targetLocation").value.trim(),
        target_country_code: $("targetCountryCode").value,
        target_audience_size: Number($("audienceSize").value),
        currency: $("currency").value,
        meta_image_url: metaImageUrl || null,
        selling_price: Number($("sellingPrice").value),
        unit_cost: Number($("unitCost").value),
        shipping_cost_per_unit: Number($("shippingCostPerUnit").value || 0),
        fulfillment_cost_per_unit: Number($("fulfillmentCostPerUnit").value || 0),
        payment_processing_fee_percent: Number($("paymentProcessingFeePercent").value || 0),
        other_variable_cost_per_unit: Number($("otherVariableCostPerUnit").value || 0),
        one_time_campaign_cost: Number($("oneTimeCampaignCost").value || 0),
        marketing_budget: Number($("marketingBudget").value),
        goal_type: $("goalType").value,
        goal_target: Number($("goalTarget").value),
        sales_target_units: $("salesTargetUnits").value
          ? Number($("salesTargetUnits").value)
          : null,
        campaign_duration_days: Number($("campaignDurationDays").value),
        campaign_start_date: $("campaignStartDate").value,
        campaign_timezone: $("campaignTimezone").value.trim(),
        marketing_notes: $("marketingNotes").value.trim(),
        channels,
      }),
    });
    state.activeId = detail.campaign.id;
    let imageUploadError = "";
    if (metaImageFile) {
      try {
        const uploaded = await uploadCampaignMetaImage(
          detail.campaign.id,
          metaImageFile
        );
        detail.campaign.meta_image_url = uploaded.meta_image_url;
      } catch (err) {
        imageUploadError = err.message;
      }
    }
    state.activeDetail = detail;
    const listRes = await api("/api/campaigns");
    state.campaigns = listRes.campaigns || [];
    renderSidebar();
    $("createView").classList.add("hidden");
    $("campaignView").classList.remove("hidden");
    renderCampaignDetail();
    switchTab("creatives");
    showToast(
      imageUploadError
        ? `Campaign ready, but image upload failed: ${imageUploadError}. Retry in the Creatives tab.`
        : "Plan & creatives ready! Review and approve to launch."
    );
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Run Planning & Creative Agents";
  }
});

$("uploadCampaignMetaImageBtn").addEventListener("click", async () => {
  if (!state.activeId || !state.activeDetail) return;
  const file = $("campaignMetaImageFile").files[0];
  if (!file) {
    showToast("Choose a JPG or PNG image first.");
    return;
  }
  const button = $("uploadCampaignMetaImageBtn");
  button.disabled = true;
  try {
    const uploaded = await uploadCampaignMetaImage(state.activeId, file);
    state.activeDetail.campaign.meta_image_url = uploaded.meta_image_url;
    $("campaignMetaImageFile").value = "";
    renderCampaignDetail();
    showToast("Meta image uploaded and available at its public HTTPS URL.");
  } catch (err) {
    showToast(err.message);
  } finally {
    button.disabled = false;
  }
});

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

$("approveLaunchBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  const btn = $("approveLaunchBtn");
  btn.disabled = true;
  btn.textContent = "Preparing Paused Drafts...";
  try {
    const detail = await api(`/api/campaigns/${state.activeId}/approve`, {
      method: "POST",
      body: JSON.stringify({ approved: true, feedback_notes: "Approved by operator" }),
    });
    state.activeDetail = detail;
    const listRes = await api("/api/campaigns");
    state.campaigns = listRes.campaigns || [];
    renderSidebar();
    renderCampaignDetail();
    switchTab("analytics");
    showToast("Approval recorded. No ads were published and no messages were sent.");
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "✓ Approve & Prepare Drafts";
  }
});

$("retryDraftSetupBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  const btn = $("retryDraftSetupBtn");
  btn.disabled = true;
  try {
    state.activeDetail = await api(`/api/campaigns/${state.activeId}/prepare`, {
      method: "POST",
    });
    renderCampaignDetail();
    showToast("Retried only unavailable channels; existing drafts were left unchanged.");
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
  }
});

$("publishAdsBtn").addEventListener("click", async () => {
  if (!state.activeId || !state.activeDetail?.campaign) return;
  const campaignName = state.activeDetail.campaign.name;
  if (
    !window.confirm(
      "Publishing enables the paused Meta/Google ads. They may begin spending immediately. Continue?"
    )
  ) {
    return;
  }
  const confirmation = window.prompt(
    `Type the exact campaign name to confirm publishing:\n${campaignName}`
  );
  if (confirmation === null) return;

  const button = $("publishAdsBtn");
  button.disabled = true;
  try {
    const result = await api(`/api/campaigns/${state.activeId}/publish`, {
      method: "POST",
      body: JSON.stringify({
        confirmed: true,
        campaign_name_confirmation: confirmation,
      }),
    });
    state.activeDetail = result.campaign_detail;
    renderCampaignDetail();
    showToast(
      result.publish.partially_published
        ? "Some ad channels are live. Check each channel’s status and spend."
        : result.publish.published
          ? "Ads published. Monitor actual spend and delivery in the platform reports."
          : "No ads were published. Review provider errors before retrying."
    );
  } catch (err) {
    state.activeDetail = await api(`/api/campaigns/${state.activeId}`).catch(
      () => state.activeDetail
    );
    renderCampaignDetail();
    showToast(err.message);
  } finally {
    button.disabled = false;
  }
});

$("requestChangesBtn").addEventListener("click", () => {
  switchTab("overview");
  $("refineInput").focus();
  showToast("Enter your revision instructions in the Agent refinement box.");
});

$("refineForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.activeId) return;
  const instruction = $("refineInput").value.trim();
  if (!instruction) return;
  $("refineInput").value = "";
  try {
    const detail = await api(`/api/campaigns/${state.activeId}/refine`, {
      method: "POST",
      body: JSON.stringify({ instruction }),
    });
    state.activeDetail = detail;
    renderCampaignDetail();
    showToast("Agents re-planned strategy & regenerated creatives for review.");
  } catch (err) {
    showToast(err.message);
  }
});

async function executeRun(mode) {
  if (!state.activeId) return;
  try {
    const detail = await api(`/api/campaigns/${state.activeId}/run`, {
      method: "POST",
      body: JSON.stringify({ mode, reach_ratio: 0.74 }),
    });
    state.activeDetail = detail;
    const listRes = await api("/api/campaigns");
    state.campaigns = listRes.campaigns || [];
    renderSidebar();
    renderCampaignDetail();
    switchTab("analytics");
    showToast("Metrics updated & Analytics Agent audit refreshed.");
  } catch (err) {
    showToast(err.message);
  }
}

$("runFullBtn").addEventListener("click", () => executeRun("simulate_full"));
$("runPulseBtn").addEventListener("click", () => executeRun("simulate_pulse"));

$("runAuditBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  state.activeDetail = await api(`/api/campaigns/${state.activeId}/optimize/audit`, {
    method: "POST",
  });
  renderCampaignDetail();
  showToast("Analytics Feedback Agent completed channel & creative audit.");
});

$("applyOptBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  const btn = $("applyOptBtn");
  btn.disabled = true;
  try {
    const detail = await api(`/api/campaigns/${state.activeId}/optimize/apply`, {
      method: "POST",
    });
    state.activeDetail = detail;
    const listRes = await api("/api/campaigns");
    state.campaigns = listRes.campaigns || [];
    renderSidebar();
    renderCampaignDetail();
    showToast("Applied recommendations to the sandbox plan; no live budgets were changed.");
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
  }
});

$("refreshAnalyticsBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  await openCampaign(state.activeId);
  switchTab("analytics");
  showToast("Refreshed live UTM tracking & analytics.");
});

$("syncPlatformMetricsBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  const button = $("syncPlatformMetricsBtn");
  button.disabled = true;
  try {
    const result = await api(
      `/api/campaigns/${state.activeId}/analytics/sync`,
      { method: "POST" }
    );
    state.activeDetail = result.campaign_detail;
    renderCampaignDetail();
    switchTab("analytics");
    const count = result.sync.channels.length;
    showToast(
      `Synced actual ad metrics for ${count} campaign${count === 1 ? "" : "s"} (${result.sync.start_date}–${result.sync.end_date}).`
    );
  } catch (err) {
    showToast(err.message);
  } finally {
    button.disabled = false;
    if (state.activeDetail) renderCampaignDetail();
  }
});

$("resetMetricsBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  state.activeDetail = await api(`/api/campaigns/${state.activeId}/reset`, {
    method: "POST",
  });
  renderCampaignDetail();
  showToast("Metrics reset.");
});

$("deleteCampBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  await api(`/api/campaigns/${state.activeId}`, { method: "DELETE" });
  state.activeId = null;
  state.activeDetail = null;
  await loadHealthAndList();
  showToast("Campaign deleted.");
});

// Settings modal
$("openSettingsBtn").addEventListener("click", async () => {
  const s = await api("/api/settings");
  $("settingsDbInfo").textContent = `Active Database Backend: ${s.db_backend.toUpperCase()} (Set DATABASE_URL=postgresql+psycopg://... in .env for PostgreSQL).`;
  $("setMetaAccount").value = s.meta_ad_account_id || "";
  $("setMetaPageId").value = s.meta_page_id || "";
  $("setMetaInstagramActorId").value = s.meta_instagram_actor_id || "";
  $("setGoogleCust").value = s.google_ads_customer_id || "";
  $("setGoogleLoginCust").value = s.google_ads_login_customer_id || "";
  $("setSendgridWebhookKey").value = "";
  $("sendgridWebhookSettingsStatus").textContent = s.sendgrid_event_webhook_configured
    ? "Signed SendGrid event callbacks are configured. Leave the key blank to keep it."
    : "Not configured. Paste the public key from SendGrid's signed Event Webhook settings.";
  $("setSmtpHost").value = s.smtp_host || "";
  $("setSmtpPort").value = s.smtp_port || 587;
  $("setSmtpUser").value = s.smtp_username || "";
  $("setFromEmail").value = s.smtp_from_email || "";
  $("setTwilioFrom").value = s.twilio_from_number || "";
  $("setTwilioSid").value = "";
  $("setTwilioAuth").value = "";
  $("twilioSettingsStatus").textContent = s.sms_configured
    ? "Twilio credentials are configured. Sending still requires opted-in contacts and explicit approval."
    : "Twilio needs an Account SID, Auth Token, and sender number.";
  $("setCommerceWebhookSecret").value = "";
  $("commerceWebhookSettingsStatus").textContent = s.commerce_webhook_configured
    ? "Secret configured. Leave this blank to keep the current secret."
    : "Not configured. Set the same secret in your store's webhook signer; no paid API is required.";
  $("settingsModal").classList.remove("hidden");
});

$("closeSettingsBtn").addEventListener("click", () => {
  $("settingsModal").classList.add("hidden");
});

$("settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    meta_ad_account_id: $("setMetaAccount").value.trim(),
    meta_page_id: $("setMetaPageId").value.trim(),
    meta_instagram_actor_id: $("setMetaInstagramActorId").value.trim(),
    google_ads_customer_id: $("setGoogleCust").value.trim(),
    google_ads_login_customer_id: $("setGoogleLoginCust").value.trim(),
    smtp_host: $("setSmtpHost").value.trim(),
    smtp_port: Number($("setSmtpPort").value || 587),
    smtp_username: $("setSmtpUser").value.trim(),
    smtp_from_email: $("setFromEmail").value.trim(),
    twilio_from_number: $("setTwilioFrom").value.trim(),
  };
  if ($("setGeminiKey").value.trim()) payload.gemini_api_key = $("setGeminiKey").value.trim();
  if ($("setMetaToken").value.trim()) payload.meta_access_token = $("setMetaToken").value.trim();
  if ($("setGoogleDev").value.trim()) payload.google_ads_developer_token = $("setGoogleDev").value.trim();
  if ($("setGoogleToken").value.trim()) payload.google_ads_access_token = $("setGoogleToken").value.trim();
  if ($("setSendgridWebhookKey").value.trim()) {
    payload.sendgrid_event_webhook_public_key =
      $("setSendgridWebhookKey").value.trim();
  }
  if ($("setSmtpPass").value.trim()) payload.smtp_password = $("setSmtpPass").value.trim();
  if ($("setSendgridKey").value.trim()) payload.sendgrid_api_key = $("setSendgridKey").value.trim();
  if ($("setTwilioSid").value.trim()) payload.twilio_account_sid = $("setTwilioSid").value.trim();
  if ($("setTwilioAuth").value.trim()) payload.twilio_auth_token = $("setTwilioAuth").value.trim();
  if ($("setCommerceWebhookSecret").value.trim()) {
    payload.commerce_webhook_secret = $("setCommerceWebhookSecret").value.trim();
  }

  await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
  $("setGeminiKey").value = "";
  $("setMetaToken").value = "";
  $("setGoogleDev").value = "";
  $("setGoogleToken").value = "";
  $("setSmtpPass").value = "";
  $("setSendgridKey").value = "";
  $("setSendgridWebhookKey").value = "";
  $("setTwilioSid").value = "";
  $("setTwilioAuth").value = "";
  $("setCommerceWebhookSecret").value = "";
  $("settingsModal").classList.add("hidden");
  await loadHealthAndList();
  showToast("Platform & API settings saved!");
});

setCreationMode("chat");
if (!$("campaignStartDate").value) {
  $("campaignStartDate").value = localDateInputValue();
}
loadHealthAndList();
