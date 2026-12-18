const state = {
  campaigns: [],
  activeId: null,
  activeDetail: null,
  creativeFilter: "all",
  activeTab: "overview",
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
      const roas = c.totals?.roas || 0;
      const metaRight = c.status === "awaiting_approval" ? "needs approval" : `${roas}x ROAS`;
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
  const isApproved = !["awaiting_approval", "revision_requested", "planning"].includes(c.status);
  const steps = [
    { label: "1. Planning Agent", state: "done" },
    { label: "2. Creative Agent", state: "done" },
    { label: "3. Human Approval", state: isApproved ? "done" : "current" },
    { label: "4. Execution Agent", state: isApproved ? "done" : "pending" },
    {
      label: "5. Analytics & Feedback",
      state: c.optimization_cycle > 0 ? "done" : isApproved ? "current" : "pending",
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

  $("campTitle").textContent = c.name;
  $("campSubtitle").textContent = `${c.product_name} • ${c.target_location} • Price ${fmtCurrency(c.selling_price, cur)} • Cost ${fmtCurrency(c.unit_cost, cur)} • Target ${fmtNum(c.target_audience_size, cur)} (${fmtLakhs(c.target_audience_size)})`;
  $("campStatusBadge").textContent = c.status.replaceAll("_", " ");
  $("campStatusBadge").className = `status-badge ${c.status}`;
  $("campSourceBadge").textContent = `LangGraph • ${s.planner_source || "built-in"}`;
  $("campCycleBadge").textContent = `Opt Cycle #${c.optimization_cycle || 0}`;
  $("openLandingLink").href = c.landing_url;

  $("approvalBanner").classList.toggle("hidden", !awaiting);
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
  const t = d.analytics?.totals || {};
  const cur = c.currency || "INR";
  const launched = !["awaiting_approval", "revision_requested"].includes(c.status);

  $("overviewKpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Targeted Audience (${esc(c.target_location)})</div>
      <div class="kpi-value">${fmtNum(c.target_audience_size, cur)}</div>
      <div class="kpi-sub">${fmtLakhs(c.target_audience_size)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${launched ? "Actual Reach" : "Expected Reach"}</div>
      <div class="kpi-value">${fmtNum(launched ? t.reached_audience : proj.projected_reached, cur)}</div>
      <div class="kpi-sub">${launched ? `${t.reach_pct}% of target` : "After approval"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${launched ? "ROAS & CAC" : "Projected ROAS & CAC"}</div>
      <div class="kpi-value">${launched ? `${t.roas}x` : `${proj.projected_roas}x`}</div>
      <div class="kpi-sub">CAC: ${fmtCurrency(launched ? t.cac : proj.projected_cac, cur)} (Max: ${fmtCurrency(ue.max_profitable_cac, cur)})</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">${launched ? "Net Profit" : "Projected Net Profit"}</div>
      <div class="kpi-value">${fmtCurrency(launched ? t.net_profit : proj.projected_net_profit, cur)}</div>
      <div class="kpi-sub">Margin/unit: ${fmtCurrency(ue.gross_margin_per_unit, cur)} (${ue.gross_margin_pct}%)</div>
    </div>
  `;

  $("overviewSummary").innerHTML = `
    <p><strong>Product:</strong> ${esc(c.product_name)} — ${esc(c.product_description)}</p>
    <p><strong>Target Location &amp; Profile:</strong> ${esc(c.target_location)} • ${esc(c.target_audience_desc)}</p>
    <p><strong>Core Offer:</strong> ${esc(s.core_offer || "")}</p>
    <p><strong>Goal (${esc(c.goal_type)}):</strong> ${fmtCurrency(c.goal_target, cur)} (${ue.target_units_for_goal ?? "N/A"} units needed on ${fmtCurrency(c.marketing_budget, cur)} budget).</p>
    <p class="muted" style="margin-bottom:0;"><strong>Workflow:</strong> Planning Agent &amp; Creative Agent have completed. ${launched ? "Campaign is launched; check Analytics &amp; Feedback Loop for ROAS/CAC optimization." : "Review briefs &amp; UTM links, then click Approve &amp; Launch Campaign."}</p>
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
      <div class="kpi-label">Max Profitable / Target CAC</div>
      <div class="kpi-value">${fmtCurrency(ue.target_cac, cur)}</div>
      <div class="kpi-sub">Hard ceiling: ${fmtCurrency(ue.max_profitable_cac, cur)}</div>
    </div>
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
    .map((ph) => `<li><strong>${esc(ph.phase)} (${esc(ph.window)}):</strong> ${esc(ph.focus)}</li>`)
    .join("");
  const levers = (s.profit_levers || []).map((l) => `<li>${esc(l)}</li>`).join("");
  $("phasesBlock").innerHTML = `
    <p><strong>Rollout Timeline:</strong></p><ul>${phases}</ul>
    <p><strong>Profit &amp; ROAS Levers:</strong></p><ul>${levers}</ul>
  `;
}

function renderCreativesTab(d) {
  const creatives = d.creatives || [];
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

  $("analyticsKpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Targeted vs. Actual Reach</div>
      <div class="kpi-value">${fmtNum(t.reached_audience, cur)} / ${fmtNum(t.targeted_audience, cur)}</div>
      <div class="kpi-sub">${t.reach_pct || 0}% reach (${fmtLakhs(t.targeted_audience)} target) • ${fmtNum(t.impressions, cur)} impr.</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Clicks &amp; Engagement</div>
      <div class="kpi-value">${fmtNum(t.clicks, cur)} • ${fmtNum(t.engagements, cur)}</div>
      <div class="kpi-sub">CTR: ${t.ctr_pct || 0}% • Eng. Rate: ${t.engagement_rate_pct || 0}%</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Leads &amp; Interested Customers</div>
      <div class="kpi-value">${fmtNum(t.leads_interested, cur)}</div>
      <div class="kpi-sub">${t.lead_rate_pct || 0}% of reached • ${t.live_interested || 0} live leads / ${t.live_clicks || 0} live clicks</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Purchases &amp; Conversions</div>
      <div class="kpi-value">${fmtNum(t.conversions, cur)}</div>
      <div class="kpi-sub">Conv Rate: ${t.conversion_rate_pct || 0}% • ${t.live_purchases || 0} live orders</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">Revenue, Spend &amp; Profit</div>
      <div class="kpi-value">${fmtCurrency(t.net_profit, cur)}</div>
      <div class="kpi-sub">Rev ${fmtCurrency(t.gross_revenue, cur)} • Spend ${fmtCurrency(t.ad_spend, cur)} • Goal ${t.goal_attainment_pct || 0}%</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">ROAS &amp; CAC</div>
      <div class="kpi-value">${t.roas || 0}x • ${fmtCurrency(t.cac, cur)}</div>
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
    { label: "Actual Reach", val: t.reached_audience || 0 },
    { label: "Total Engagements", val: t.engagements || 0 },
    { label: "Clicks", val: t.clicks || 0 },
    { label: "Leads / Interested", val: t.leads_interested || 0 },
    { label: "Purchases / Conversions", val: t.conversions || 0 },
  ];
  $("funnelViz").innerHTML = stages
    .map((st) => {
      const pct = st.val > 0 ? Math.max(3, Math.round((st.val / maxTarget) * 100)) : 0;
      return `<div class="funnel-row">
        <div class="funnel-head">
          <span>${st.label}</span>
          <strong>${fmtNum(st.val, cur)}</strong>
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
              ${ev.lead_name ? `<div class="muted">${esc(ev.lead_name)} (${esc(ev.lead_contact)})</div>` : `<div class="muted">UTM: ${esc(ev.utm_params?.utm_source || "")} / ${esc(ev.tracking_code)}</div>`}
            </div>
            <div class="muted">${new Date(ev.created_at).toLocaleTimeString()}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">No live clicks, leads, or purchases yet. Open any creative's UTM link to test real attribution.</div>`;

  $("channelOutputTable").innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Channel</th>
          <th>Mode / Provider ID</th>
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
              <td><span class="muted">${esc(ch.execution_mode)}</span><br/><span style="font-size:11px;color:#60a5fa;">${esc(ch.external_campaign_id || "-")}</span></td>
              <td>${fmtNum(ch.reached_audience, cur)}</td>
              <td>${fmtNum(ch.clicks, cur)} (${ch.ctr_pct}%)</td>
              <td>${fmtNum(ch.leads_interested, cur)}</td>
              <td>${fmtNum(ch.conversions, cur)}</td>
              <td>${fmtCurrency(ch.spend, cur)}</td>
              <td>${fmtCurrency(ch.revenue, cur)}</td>
              <td><strong>${ch.roas}x</strong></td>
              <td>${fmtCurrency(ch.cac, cur)}</td>
            </tr>`
          )
          .join("")}
      </tbody>
    </table>
  `;
}

// Event bindings
$("newCampaignBtn").addEventListener("click", showCreateView);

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
        target_audience_desc: $("audienceDesc").value.trim(),
        target_location: $("targetLocation").value.trim(),
        target_audience_size: Number($("audienceSize").value),
        currency: $("currency").value,
        selling_price: Number($("sellingPrice").value),
        unit_cost: Number($("unitCost").value),
        marketing_budget: Number($("marketingBudget").value),
        goal_type: $("goalType").value,
        goal_target: Number($("goalTarget").value),
        marketing_notes: $("marketingNotes").value.trim(),
        channels,
      }),
    });
    state.activeId = detail.campaign.id;
    state.activeDetail = detail;
    const listRes = await api("/api/campaigns");
    state.campaigns = listRes.campaigns || [];
    renderSidebar();
    $("createView").classList.add("hidden");
    $("campaignView").classList.remove("hidden");
    renderCampaignDetail();
    switchTab("creatives");
    showToast("Plan & creatives ready! Review and approve to launch.");
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Run Planning & Creative Agents";
  }
});

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

$("approveLaunchBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  const btn = $("approveLaunchBtn");
  btn.disabled = true;
  btn.textContent = "Launching via Execution Agent...";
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
    showToast("Approved! Campaign launched & Analytics Agent audit completed.");
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "✓ Approve & Launch Campaign";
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
    showToast("Applied optimization recommendations & re-ran campaign cycle!");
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
  $("setGoogleCust").value = s.google_ads_customer_id || "";
  $("setSmtpHost").value = s.smtp_host || "";
  $("setSmtpPort").value = s.smtp_port || 587;
  $("setSmtpUser").value = s.smtp_username || "";
  $("setTwilioFrom").value = s.twilio_from_number || "";
  $("settingsModal").classList.remove("hidden");
});

$("closeSettingsBtn").addEventListener("click", () => {
  $("settingsModal").classList.add("hidden");
});

$("settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    meta_ad_account_id: $("setMetaAccount").value.trim(),
    google_ads_customer_id: $("setGoogleCust").value.trim(),
    smtp_host: $("setSmtpHost").value.trim(),
    smtp_port: Number($("setSmtpPort").value || 587),
    smtp_username: $("setSmtpUser").value.trim(),
    twilio_from_number: $("setTwilioFrom").value.trim(),
  };
  if ($("setGeminiKey").value.trim()) payload.gemini_api_key = $("setGeminiKey").value.trim();
  if ($("setMetaToken").value.trim()) payload.meta_access_token = $("setMetaToken").value.trim();
  if ($("setGoogleDev").value.trim()) payload.google_ads_developer_token = $("setGoogleDev").value.trim();
  if ($("setGoogleToken").value.trim()) payload.google_ads_access_token = $("setGoogleToken").value.trim();
  if ($("setSmtpPass").value.trim()) payload.smtp_password = $("setSmtpPass").value.trim();
  if ($("setSendgridKey").value.trim()) payload.sendgrid_api_key = $("setSendgridKey").value.trim();

  await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
  $("setGeminiKey").value = "";
  $("setMetaToken").value = "";
  $("setGoogleDev").value = "";
  $("setGoogleToken").value = "";
  $("setSmtpPass").value = "";
  $("setSendgridKey").value = "";
  $("settingsModal").classList.add("hidden");
  await loadHealthAndList();
  showToast("Platform & API settings saved!");
});

loadHealthAndList();
