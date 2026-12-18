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
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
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
  $("engineStatus").textContent =
    `Planner: ${health.gemini_configured ? "Gemini LLM + Built-in" : "Built-in Strategist"} • Email: ${health.smtp_configured ? "SMTP Ready" : "Simulated"}`;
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
    list.innerHTML = `<div class="muted" style="font-size:12px;">No campaigns yet. Create your first launch campaign.</div>`;
    return;
  }
  list.innerHTML = state.campaigns
    .map((c) => {
      const active = c.id === state.activeId ? "active" : "";
      const reached = c.totals?.reached_audience || 0;
      return `<button class="campaign-item ${active}" data-id="${c.id}">
        <div class="campaign-item-name">${esc(c.name)}</div>
        <div class="campaign-item-meta">
          <span>${esc(c.product_name)}</span>
          <span>${c.status === "running" ? `${fmtNum(reached, c.currency)} reached` : "planned"}</span>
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

function renderCampaignDetail() {
  const d = state.activeDetail;
  if (!d) return;
  const c = d.campaign;
  const s = c.strategy || {};
  const ue = s.unit_economics || {};
  const totals = d.analytics?.totals || {};
  const cur = c.currency || "INR";

  $("campTitle").textContent = c.name;
  $("campSubtitle").textContent = `${c.product_name} • Price ${fmtCurrency(c.selling_price, cur)} • Cost ${fmtCurrency(c.unit_cost, cur)} • Target ${fmtNum(c.target_audience_size, cur)} (${fmtLakhs(c.target_audience_size)})`;
  $("campStatusBadge").textContent = c.status;
  $("campStatusBadge").className = `status-badge ${c.status}`;
  $("campSourceBadge").textContent = s.planner_source || "built-in-strategist";
  $("openLandingLink").href = c.landing_url;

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
  const isRunning = c.status === "running" || (t.live_clicks > 0);

  $("overviewKpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Target Audience</div>
      <div class="kpi-value">${fmtNum(c.target_audience_size, cur)}</div>
      <div class="kpi-sub">${fmtLakhs(c.target_audience_size)} potential buyers</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${isRunning ? "Reached So Far" : "Projected Reach"}</div>
      <div class="kpi-value">${fmtNum(isRunning ? t.reached_audience : proj.projected_reached, cur)}</div>
      <div class="kpi-sub">${isRunning ? `${t.reach_pct}% of target` : "Across selected channels"}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${isRunning ? "Showed Interest" : "Projected Interested"}</div>
      <div class="kpi-value">${fmtNum(isRunning ? t.interested_audience : proj.projected_interested, cur)}</div>
      <div class="kpi-sub">${isRunning ? `${t.live_interested} live leads + ${t.clicks} clicks` : "Estimated engaged leads"}</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">${isRunning ? "Net Profit (Actual + Sim)" : "Projected Net Profit"}</div>
      <div class="kpi-value">${fmtCurrency(isRunning ? t.net_profit : proj.projected_net_profit, cur)}</div>
      <div class="kpi-sub">Margin/unit: ${fmtCurrency(ue.gross_margin_per_unit, cur)} (${ue.gross_margin_pct}%)</div>
    </div>
  `;

  $("overviewSummary").innerHTML = `
    <p><strong>Product:</strong> ${esc(c.product_name)} — ${esc(c.product_description)}</p>
    <p><strong>Core Offer:</strong> ${esc(s.core_offer || "")}</p>
    <p><strong>Audience:</strong> ${esc(c.target_audience_desc)}</p>
    <p><strong>Budget vs Profit Goal:</strong> ${fmtCurrency(c.marketing_budget, cur)} budget aiming for ${fmtCurrency(c.profit_goal, cur)} profit (${ue.target_units_for_profit_goal ?? "N/A"} units needed).</p>
    <p class="muted" style="margin-bottom:0;"><strong>Tip:</strong> Click <em>Run Campaign</em> above to simulate full multi-channel reach &amp; ROI, or open any tracking link in <em>Creatives &amp; Links</em> to trigger real clicks and leads.</p>
  `;

  const msgs = d.agent_messages || [];
  const log = $("agentChatLog");
  log.innerHTML = msgs
    .map((m) => `<div class="chat-msg ${m.role}">${esc(m.content).replaceAll("**", "")}</div>`)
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
      <div class="kpi-sub">${ue.gross_margin_pct}% gross margin</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Break-even Units</div>
      <div class="kpi-value">${ue.break_even_units ?? "N/A"}</div>
      <div class="kpi-sub">Units to recover ${fmtCurrency(c.marketing_budget, cur)} spend</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Target Units for Profit Goal</div>
      <div class="kpi-value">${ue.target_units_for_profit_goal ?? "N/A"}</div>
      <div class="kpi-sub">To earn ${fmtCurrency(c.profit_goal, cur)} net profit</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Break-even ROAS</div>
      <div class="kpi-value">${ue.break_even_roas ? `${ue.break_even_roas}x` : "N/A"}</div>
      <div class="kpi-sub">Minimum return on ad spend</div>
    </div>
  `;

  const plan = s.channel_plan || [];
  $("allocationTableWrap").innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Channel</th>
          <th>Budget Share</th>
          <th>Target Audience</th>
          <th>Proj. Reached</th>
          <th>Proj. Interested</th>
          <th>Proj. Sales</th>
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
    <p><strong>Positioning:</strong> ${esc(s.positioning || "")}</p>
    <p><strong>Audience Segments:</strong></p><ul>${segs}</ul>
    <p><strong>Channel Playbook:</strong></p><ul>${rationale}</ul>
  `;

  const phases = (s.launch_phases || [])
    .map((ph) => `<li><strong>${esc(ph.phase)} (${esc(ph.window)}):</strong> ${esc(ph.focus)}</li>`)
    .join("");
  const levers = (s.profit_levers || []).map((l) => `<li>${esc(l)}</li>`).join("");
  $("phasesBlock").innerHTML = `
    <p><strong>Rollout Timeline:</strong></p><ul>${phases}</ul>
    <p><strong>Profit Optimization Levers:</strong></p><ul>${levers}</ul>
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
            <input type="email" placeholder="Send test email via free SMTP..." data-email-input="${cr.id}" />
            <button class="btn btn-secondary" data-send-email="${cr.id}">Send Email</button>
          </div>
        `;
      } else if (cr.channel === "sms") {
        bodyPreview = `
          <div class="sms-phone">
            <div class="sms-bubble">${esc(cr.body_text)}</div>
            <div class="muted" style="font-size:11px;margin-top:8px;">Rendered length: ${cr.body_text.length} chars (includes live tracking URL)</div>
          </div>
        `;
      }

      return `<div class="creative-card">
        <div class="creative-top">
          <span class="channel-tag">${esc(cr.channel_label)}</span>
          <span class="muted" style="font-size:12px;">${esc(cr.variant_name)}</span>
        </div>
        ${bodyPreview}
        <div class="tracking-box">
          <div class="tracking-url">${esc(cr.tracking_url)}</div>
          <div class="tracking-actions">
            <button class="btn btn-ghost copy-link-btn" data-url="${esc(cr.tracking_url)}">Copy Link</button>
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
      showToast("Tracking link copied to clipboard!");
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

  $("analyticsKpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">Total Audience Targeted</div>
      <div class="kpi-value">${fmtNum(t.targeted_audience, cur)}</div>
      <div class="kpi-sub">${fmtLakhs(t.targeted_audience)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Total Audience Reached</div>
      <div class="kpi-value">${fmtNum(t.reached_audience, cur)}</div>
      <div class="kpi-sub">${t.reach_pct || 0}% reach • ${fmtNum(t.impressions, cur)} impressions</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Audience Showed Interest</div>
      <div class="kpi-value">${fmtNum(t.interested_audience, cur)}</div>
      <div class="kpi-sub">${t.interest_rate_pct || 0}% of reached • ${t.live_interested || 0} live leads / ${t.live_clicks || 0} live clicks</div>
    </div>
    <div class="kpi-card highlight">
      <div class="kpi-label">Net Profit &amp; ROI</div>
      <div class="kpi-value">${fmtCurrency(t.net_profit, cur)}</div>
      <div class="kpi-sub">Revenue ${fmtCurrency(t.gross_revenue, cur)} • ROI ${t.roi_pct || 0}%</div>
    </div>
  `;

  const maxTarget = Math.max(1, t.targeted_audience || 1);
  const stages = [
    { label: "Targeted Audience", val: t.targeted_audience || 0 },
    { label: "Reached Audience", val: t.reached_audience || 0 },
    { label: "Link Clicks", val: t.clicks || 0 },
    { label: "Showed Interest (Leads)", val: t.interested_audience || 0 },
    { label: "Conversions (Sales)", val: t.conversions || 0 },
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
              ${ev.lead_name ? `<div class="muted">${esc(ev.lead_name)} (${esc(ev.lead_contact)})</div>` : `<div class="muted">Code: ${esc(ev.tracking_code)}</div>`}
            </div>
            <div class="muted">${new Date(ev.created_at).toLocaleTimeString()}</div>
          </div>`
        )
        .join("")
    : `<div class="muted">No live clicks or leads yet. Open any creative's tracking link and submit interest to see real-time tracking here.</div>`;

  $("channelOutputTable").innerHTML = `
    <table>
      <thead>
        <tr>
          <th>Channel</th>
          <th>Targeted</th>
          <th>Reached</th>
          <th>Clicks (Live)</th>
          <th>Showed Interest (Live)</th>
          <th>Conversions</th>
          <th>Spend</th>
        </tr>
      </thead>
      <tbody>
        ${chs
          .map(
            (ch) => `<tr>
              <td><strong>${esc(ch.label)}</strong></td>
              <td>${fmtNum(ch.targeted_audience, cur)}</td>
              <td>${fmtNum(ch.reached_audience, cur)}</td>
              <td>${fmtNum(ch.clicks, cur)} <span class="muted">(${ch.live_clicks})</span></td>
              <td>${fmtNum(ch.interested, cur)} <span class="muted">(${ch.live_interested})</span></td>
              <td>${fmtNum(ch.conversions, cur)}</td>
              <td>${fmtCurrency(ch.spend, cur)}</td>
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
  $("productDesc").value =
    "Self-cleaning stainless steel water bottle with hydration reminder glow ring and 24-hour temperature lock.";
  $("sellingPrice").value = "1999";
  $("unitCost").value = "650";
  $("marketingBudget").value = "150000";
  $("profitGoal").value = "400000";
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
  btn.textContent = "Planning Campaign & Generating Creatives...";
  try {
    const detail = await api("/api/campaigns", {
      method: "POST",
      body: JSON.stringify({
        name: $("campName").value.trim(),
        product_name: $("productName").value.trim(),
        product_description: $("productDesc").value.trim(),
        target_audience_desc: $("audienceDesc").value.trim(),
        target_audience_size: Number($("audienceSize").value),
        currency: $("currency").value,
        selling_price: Number($("sellingPrice").value),
        unit_cost: Number($("unitCost").value),
        marketing_budget: Number($("marketingBudget").value),
        profit_goal: Number($("profitGoal").value),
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
    showToast("Campaign planned & creatives generated!");
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Plan Campaign & Generate Creatives";
  }
});

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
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
    showToast("Agent updated strategy & creatives!");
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
    showToast("Campaign executed! Check reach, interest & profit output.");
  } catch (err) {
    showToast(err.message);
  }
}

$("runFullBtn").addEventListener("click", () => executeRun("simulate_full"));
$("runPulseBtn").addEventListener("click", () => executeRun("simulate_pulse"));

$("refreshAnalyticsBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  await openCampaign(state.activeId);
  switchTab("analytics");
  showToast("Refreshed live tracking metrics.");
});

$("resetMetricsBtn").addEventListener("click", async () => {
  if (!state.activeId) return;
  state.activeDetail = await api(`/api/campaigns/${state.activeId}/reset`, {
    method: "POST",
  });
  renderCampaignDetail();
  showToast("Simulated metrics reset.");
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
  $("setSmtpHost").value = s.smtp_host || "";
  $("setSmtpPort").value = s.smtp_port || 587;
  $("setSmtpUser").value = s.smtp_username || "";
  $("setSmtpFrom").value = s.smtp_from_email || "";
  $("settingsModal").classList.remove("hidden");
});

$("closeSettingsBtn").addEventListener("click", () => {
  $("settingsModal").classList.add("hidden");
});

$("settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    smtp_host: $("setSmtpHost").value.trim(),
    smtp_port: Number($("setSmtpPort").value || 587),
    smtp_username: $("setSmtpUser").value.trim(),
    smtp_from_email: $("setSmtpFrom").value.trim(),
  };
  if ($("setGeminiKey").value.trim()) {
    payload.gemini_api_key = $("setGeminiKey").value.trim();
  }
  if ($("setSmtpPass").value.trim()) {
    payload.smtp_password = $("setSmtpPass").value.trim();
  }
  await api("/api/settings", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  $("setGeminiKey").value = "";
  $("setSmtpPass").value = "";
  $("settingsModal").classList.add("hidden");
  await loadHealthAndList();
  showToast("Settings saved!");
});

loadHealthAndList();
