import {
  fetchJSON,
  formatDollars,
  formatTime,
  patchJSON,
  postJSON,
  setText,
} from "./api.js";
import { PriceChart } from "./PriceChart.js";
import { mountCustomFields } from "./custom_fields_detail.js";

const root = document.getElementById("detail-root");
const { account, instrument, entryExecutionId } = root.dataset;
const title = document.getElementById("detail-title");
const headerDl = document.getElementById("detail-header");
const chartRoot = document.getElementById("chart-root");
const notesPanel = document.getElementById("notes-panel");
const reviewedToggle = document.getElementById("reviewed-toggle");
const executionsRoot = document.getElementById("executions-root");
const deleteBtn = document.getElementById("delete-button");

let priceChartPromise = null;

const ENTRY_KEY = `${account}/${instrument}/${entryExecutionId}`;
const DETAIL_URL = `/api/positions/${encodeURIComponent(account)}/${encodeURIComponent(instrument)}/${encodeURIComponent(entryExecutionId)}`;
const EXECUTIONS_URL = `${DETAIL_URL}/executions`;
const MFE_MAE_URL = `${DETAIL_URL}/mfe-mae`;
const VT_URL = `${DETAIL_URL}/virtual-targets`;
const VT_SETTINGS_URL = `/api/virtual-targets/settings/${encodeURIComponent("*")}/${encodeURIComponent(instrument)}`;

const COVERAGE_DISPLAY_THRESHOLD = 0.8;

function stripSuffix(eid) {
  for (const suf of ["#close", "#open"]) {
    if (eid.endsWith(suf)) return eid.slice(0, -suf.length);
  }
  return eid;
}

function renderHeader(detail) {
  const p = detail.position;
  setText(title, `${p.instrument} ${p.side} × ${p.quantity}`);
  const rows = [
    ["Account", p.account, null],
    ["Instrument", p.instrument, null],
    ["Side", p.side, null],
    ["Qty", p.quantity, null],
    ["Entry time", formatTime(p.entry_time), null],
    ["Exit time", formatTime(p.exit_time), null],
    ["Entry price", p.entry_price.toFixed(2), null],
    ["Exit price", p.exit_price !== null ? p.exit_price.toFixed(2) : "—", null],
    ["Points P&L", p.points_pnl !== null ? p.points_pnl.toFixed(2) : "—", p.points_pnl],
    ["$ P&L", formatDollars(p.dollars_pnl).text, p.dollars_pnl],
    ["Commission", `$${p.commission.toFixed(2)}`, null],
    ["Duration", p.duration_minutes !== null ? p.duration_minutes.toFixed(1) + " m" : "—", null],
  ];
  headerDl.innerHTML = "";
  for (const [label, value, pnlValue] of rows) {
    const dt = document.createElement("dt");
    const dd = document.createElement("dd");
    setText(dt, label);
    setText(dd, value);
    if (pnlValue !== null && pnlValue !== undefined) {
      if (pnlValue > 0) dd.classList.add("pnl-pos");
      else if (pnlValue < 0) dd.classList.add("pnl-neg");
    }
    headerDl.appendChild(dt);
    headerDl.appendChild(dd);
  }
}

function renderReviewedToggle(detail) {
  const reviewed = Boolean(detail.reviewed[stripSuffix(entryExecutionId)]);
  reviewedToggle.innerHTML = "";
  const checkbox = document.createElement("input");
  checkbox.type = "checkbox";
  checkbox.id = "reviewed-checkbox";
  checkbox.checked = reviewed;
  checkbox.addEventListener("change", async () => {
    await patchJSON(
      `/api/executions/${encodeURIComponent(stripSuffix(entryExecutionId))}/reviewed`,
      { reviewed: checkbox.checked },
    );
  });
  const label = document.createElement("label");
  label.htmlFor = "reviewed-checkbox";
  setText(label, "Reviewed");
  reviewedToggle.appendChild(checkbox);
  reviewedToggle.appendChild(label);
}

function renderNotesPanel(detail) {
  const noteText = detail.notes[stripSuffix(entryExecutionId)] || "";
  notesPanel.innerHTML = "";
  const h = document.createElement("h3");
  setText(h, "Notes on entry execution");
  const ta = document.createElement("textarea");
  ta.value = noteText;
  const btn = document.createElement("button");
  setText(btn, "Save note");
  btn.addEventListener("click", async () => {
    await patchJSON(
      `/api/executions/${encodeURIComponent(stripSuffix(entryExecutionId))}/note`,
      { note: ta.value },
    );
    btn.textContent = "Saved";
    setTimeout(() => (btn.textContent = "Save note"), 1000);
  });
  notesPanel.appendChild(h);
  notesPanel.appendChild(ta);
  notesPanel.appendChild(btn);
}

function renderExecutions(executions, detail) {
  executionsRoot.innerHTML = "";
  const table = document.createElement("table");
  const thead = document.createElement("thead");
  thead.innerHTML = `
    <tr><th>ID</th><th>Time</th><th>Side</th><th>Qty</th><th>Price</th><th>Avg Entry</th><th>Pts P&L</th><th>$ P&L (net)</th><th>Commission</th><th>Action</th></tr>`;
  table.appendChild(thead);
  const tbody = document.createElement("tbody");
  for (const e of executions) {
    const tr = document.createElement("tr");
    tr.dataset.executionId = e.nt_execution_id;
    tr.style.cursor = "pointer";
    tr.addEventListener("click", () => {
      document.dispatchEvent(
        new CustomEvent("executions-table:row-clicked", {
          detail: { executionId: e.nt_execution_id },
        }),
      );
    });
    const td = (text, cssClass) => {
      const c = document.createElement("td");
      setText(c, text);
      if (cssClass) c.className = cssClass;
      return c;
    };
    const pnlClass = (val) => {
      if (val === null || val === undefined) return null;
      if (val > 0) return "pnl-pos";
      if (val < 0) return "pnl-neg";
      return null;
    };
    tr.appendChild(td(e.nt_execution_id));
    tr.appendChild(td(formatTime(e.timestamp)));
    tr.appendChild(td(e.side));
    tr.appendChild(td(e.quantity));
    tr.appendChild(td(e.price.toFixed(2)));
    tr.appendChild(td(e.avg_entry_price !== null ? e.avg_entry_price.toFixed(2) : "—"));
    tr.appendChild(td(e.pnl_points !== null ? e.pnl_points.toFixed(2) : "—", pnlClass(e.pnl_points)));
    tr.appendChild(td(e.pnl_dollars_net !== null ? `$${e.pnl_dollars_net.toFixed(2)}` : "—", pnlClass(e.pnl_dollars_net)));
    tr.appendChild(td(`$${e.commission.toFixed(2)}`));
    tr.appendChild(td(e.original_action));
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  executionsRoot.appendChild(table);
}

function formatSignedDollars(v) {
  const sign = v >= 0 ? "+" : "−";
  return `${sign}$${Math.abs(v).toFixed(2)}`;
}

function formatTimeOfDay(unixSec) {
  const d = new Date(unixSec * 1000);
  const tz = document.body?.dataset?.displayTz || undefined;
  return d.toLocaleTimeString(undefined, {
    timeZone: tz,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

const excursionCardEl = document.getElementById("excursion-card");

function renderExcursionCard(result, position) {
  excursionCardEl.innerHTML = "";
  const title = document.createElement("h2");
  setText(title, "Excursion");
  excursionCardEl.appendChild(title);

  if (result === null) {
    // Position still open.
    const p = document.createElement("p");
    setText(p, "Position still open — excursion data available after close.");
    excursionCardEl.appendChild(p);
    if (priceChartPromise) {
      priceChartPromise.then((chart) => chart.setExcursionLines([])).catch(() => {});
    }
    return;
  }
  if (result.coverage < COVERAGE_DISPLAY_THRESHOLD) {
    const status = document.createElement("p");
    setText(status, `Incomplete bar data (${Math.round(result.coverage * 100)}% coverage).`);
    excursionCardEl.appendChild(status);
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "coverage-cta";
    setText(btn, "Fetch bars");
    btn.addEventListener("click", () => triggerFetchBars(btn, position));
    excursionCardEl.appendChild(btn);
    if (priceChartPromise) {
      priceChartPromise.then((chart) => chart.setExcursionLines([])).catch(() => {});
    }
    return;
  }

  const grid = document.createElement("div");
  grid.className = "excursion-grid";
  let effLabel = "—";
  let effValue = "—";
  if (result.capture_efficiency !== null) {
    effLabel = "Capture";
    effValue = `${Math.round(result.capture_efficiency * 100)}%`;
  } else if (result.risk_efficiency !== null) {
    effLabel = "Risk exit";
    effValue = `${Math.round(result.risk_efficiency * 100)}%`;
  }
  const entries = [
    ["MFE", formatSignedDollars(result.mfe_dollars), formatTimeOfDay(result.mfe_time)],
    ["MAE", formatSignedDollars(result.mae_dollars), formatTimeOfDay(result.mae_time)],
    ["Efficiency", effValue, effLabel],
  ];
  for (const [label, value, sub] of entries) {
    const col = document.createElement("div");
    col.className = "excursion-col";
    const lab = document.createElement("div");
    lab.className = "excursion-label";
    setText(lab, label);
    const val = document.createElement("div");
    val.className = "excursion-value";
    setText(val, value);
    const subEl = document.createElement("div");
    subEl.className = "excursion-sub";
    setText(subEl, sub);
    col.appendChild(lab);
    col.appendChild(val);
    col.appendChild(subEl);
    grid.appendChild(col);
  }
  excursionCardEl.appendChild(grid);

  const cov = document.createElement("div");
  cov.className = "excursion-coverage";
  setText(cov, `Coverage: ${Math.round(result.coverage * 100)}%`);
  excursionCardEl.appendChild(cov);

  if (priceChartPromise) {
    const cs = getComputedStyle(document.documentElement);
    const posColor = cs.getPropertyValue("--pos").trim() || "#22c55e";
    const negColor = cs.getPropertyValue("--neg").trim() || "#ef4444";
    priceChartPromise
      .then((chart) => {
        chart.setExcursionLines([
          {
            price: result.mfe_price,
            color: posColor,
            title: `MFE ${formatSignedDollars(result.mfe_dollars)}`,
            lineStyle: 2,
            lineWidth: 1,
          },
          {
            price: result.mae_price,
            color: negColor,
            title: `MAE ${formatSignedDollars(result.mae_dollars)}`,
            lineStyle: 2,
            lineWidth: 1,
          },
        ]);
      })
      .catch(() => {
        // chart didn't init; line drawing is a best-effort side effect
      });
  }
}

async function triggerFetchBars(btn, position) {
  btn.disabled = true;
  setText(btn, "Queuing...");
  try {
    // The fetch endpoint needs the exact window; use the position's
    // entry/exit seconds (pad by 60s on each side for safety).
    const start = Math.max(0, position.entry_time - 60);
    const end = (position.exit_time ?? position.entry_time) + 60;
    const resp = await postJSON(
      `/api/chart/${encodeURIComponent(position.instrument)}/fetch`,
      { timeframe: "1m", start, end },
    );
    setText(btn, "Fetching...");
    const jobId = resp.job_id;
    const deadline = Date.now() + 120_000;
    while (Date.now() < deadline) {
      await new Promise((res) => setTimeout(res, 2000));
      const poll = await fetchJSON(`/api/ohlc/jobs/${jobId}`);
      if (poll.state === "done" || poll.state === "failed") break;
    }
    const refreshed = await fetchJSON(MFE_MAE_URL);
    renderExcursionCard(refreshed.result, position);
  } catch (e) {
    btn.disabled = false;
    setText(btn, "Fetch bars");
    console.error("fetch bars failed", e);
  }
}

function flashRow(executionId) {
  const tr = executionsRoot.querySelector(`tr[data-execution-id="${CSS.escape(executionId)}"]`);
  if (!tr) return;
  tr.scrollIntoView({ behavior: "smooth", block: "center" });
  const prev = tr.style.background;
  tr.style.background = "#FFD700";
  setTimeout(() => {
    tr.style.background = prev;
  }, 1500);
}

document.addEventListener("chart:execution-clicked", (ev) => {
  const id = ev?.detail?.executionId;
  if (id) flashRow(id);
});

async function loadVirtualTargets(chart) {
  const root = document.getElementById("virtual-targets-panel");
  if (!root) return;
  try {
    // Fetch outcomes + settings in parallel. The settings call gives us
    // be_offset_pts so we can draw the BE price line; if it 404s (feature
    // disabled / no settings), we skip the BE line.
    const [outcomesRes, settingsRes] = await Promise.all([
      fetch(VT_URL),
      fetch(VT_SETTINGS_URL),
    ]);
    if (outcomesRes.status === 404) {
      root.style.display = "none";
      return;
    }
    if (!outcomesRes.ok) {
      root.innerHTML = `<div class="card-body" style="padding:12px;color:var(--text-secondary);">Virtual targets unavailable.</div>`;
      return;
    }
    const body = await outcomesRes.json();
    let settings = null;
    if (settingsRes.ok) {
      const sj = await settingsRes.json();
      settings = sj.settings || null;
    }
    renderVirtualTargetsPanel(root, body, settings, chart);
  } catch (e) {
    root.innerHTML = `<div class="card-body" style="padding:12px;color:var(--text-secondary);">Virtual targets error: ${e.message}</div>`;
  }
}

function renderVirtualTargetsPanel(root, body, settings, chart) {
  const { position, outcomes } = body;
  // Restore display in case a previous render hid the panel.
  root.style.display = "";
  // Build chart overlay payload
  const entry = position.entry_price;
  const targets = outcomes.map((o) => ({
    target_n: o.target_n,
    target_price: o.target_price,
  }));
  const hits = outcomes
    .filter((o) => o.applied_status === "hit" && o.hit_time)
    .map((o) => ({
      target_n: o.target_n,
      hit_time_unix: Math.floor(new Date(o.hit_time).getTime() / 1000),
      phase: o.hit_phase,
    }));

  // Compute BE level from settings.be_offset_pts when available. Long
  // positions move BE above entry by the offset; Short positions below.
  // Without settings, we fall back to entry (effectively hiding the BE line
  // visually since it overlaps "Entry"); pass null to omit it entirely.
  let beLevel = null;
  if (settings && typeof settings.be_offset_pts === "number") {
    const offset = settings.be_offset_pts;
    beLevel = position.side === "Long" ? entry + offset : entry - offset;
  }

  if (chart && typeof chart.setVirtualTargetOverlay === "function") {
    chart.setVirtualTargetOverlay({
      entry_price: entry,
      be_level: beLevel,
      targets,
      hits,
    });
  }

  // Render the panel
  root.innerHTML = `
    <header class="card-header" style="padding:8px 12px;font-weight:600;"><span class="card-title">Virtual Targets</span></header>
    <div class="card-body" style="padding: 12px;">
      <table style="width:100%;">
        <thead><tr><th style="text-align:left;">n</th><th style="text-align:left;">Distance</th><th style="text-align:left;">Status</th><th style="text-align:left;">Runner $</th><th></th></tr></thead>
        <tbody data-vt-tbody></tbody>
      </table>
    </div>
  `;
  const tbody = root.querySelector("[data-vt-tbody]");
  for (const o of outcomes) {
    tbody.appendChild(renderVtRow(position, o));
  }
}

function renderVtRow(position, o) {
  const tr = document.createElement("tr");
  const dist = Math.abs(o.target_price - position.entry_price);
  const rawDollars = o.applied_status === "hit" ? o.runner_pnl_if_hit : o.runner_pnl_if_miss;
  const dollars = typeof rawDollars === "number" ? rawDollars : 0;
  const chipColor =
    {
      hit: "#10b981",
      miss: "#fda4af",
      ambiguous: "#fbbf24",
      pending: "#94a3b8",
      incomplete: "#94a3b8",
      skipped: "#475569",
    }[o.applied_status] || "#94a3b8";
  tr.innerHTML = `
    <td>${o.target_n}</td>
    <td>+${dist.toFixed(1)} pt</td>
    <td><span style="display:inline-block;padding:2px 8px;border-radius:10px;font-size:12px;color:#fff;background:${chipColor};">${o.applied_status}</span></td>
    <td class="${dollars >= 0 ? "pnl-pos" : "pnl-neg"}">$${dollars.toFixed(2)}</td>
    <td data-actions></td>
  `;
  const actions = tr.querySelector("[data-actions]");
  if (o.status === "ambiguous") {
    if (o.override) {
      const span = document.createElement("span");
      span.style.fontSize = "12px";
      span.style.color = "var(--text-secondary)";
      span.textContent = `Resolved: ${o.override.resolved_as}`;
      const clear = document.createElement("button");
      clear.textContent = "Clear";
      clear.style.marginLeft = "8px";
      clear.addEventListener("click", () => clearVtOverride(position, o.target_n));
      actions.appendChild(span);
      actions.appendChild(clear);
    } else {
      const hitBtn = document.createElement("button");
      hitBtn.textContent = "Resolve as hit";
      hitBtn.addEventListener("click", () => setVtOverride(position, o.target_n, "hit"));
      const missBtn = document.createElement("button");
      missBtn.textContent = "Resolve as miss";
      missBtn.style.marginLeft = "6px";
      missBtn.addEventListener("click", () => setVtOverride(position, o.target_n, "miss"));
      actions.appendChild(hitBtn);
      actions.appendChild(missBtn);
    }
  }
  return tr;
}

async function setVtOverride(position, target_n, resolved_as) {
  const url = `/api/positions/${encodeURIComponent(position.account)}/${encodeURIComponent(position.instrument)}/${encodeURIComponent(position.entry_execution_id)}/virtual-targets/${target_n}/override`;
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ resolved_as }),
  });
  if (res.ok) location.reload();
  else alert("Override failed: " + res.status);
}

async function clearVtOverride(position, target_n) {
  const url = `/api/positions/${encodeURIComponent(position.account)}/${encodeURIComponent(position.instrument)}/${encodeURIComponent(position.entry_execution_id)}/virtual-targets/${target_n}/override`;
  const res = await fetch(url, { method: "DELETE" });
  if (res.ok) location.reload();
  else alert("Clear failed: " + res.status);
}

deleteBtn.addEventListener("click", async () => {
  const detail = await fetchJSON(DETAIL_URL);
  const realIds = [...new Set(detail.position.execution_ids.map(stripSuffix))];
  if (!confirm(`This will delete ${realIds.length} executions and cannot be undone. Continue?`)) return;
  await postJSON("/api/executions/rollback", { execution_ids: realIds });
  window.location.href = "/positions";
});

(async () => {
  try {
    const [detail, execs, mfeMae] = await Promise.all([
      fetchJSON(DETAIL_URL),
      fetchJSON(EXECUTIONS_URL),
      fetchJSON(MFE_MAE_URL),
    ]);
    renderHeader(detail);
    renderReviewedToggle(detail);
    renderNotesPanel(detail);
    const cfContainer = document.getElementById("custom-fields-block");
    if (cfContainer) {
      mountCustomFields(cfContainer, detail, detail.position.entry_execution_id);
    }
    renderExecutions(execs.executions, detail);
    renderExcursionCard(mfeMae.result, detail.position);

    // Mount the chart. PriceChart.init does its own fetches for markers,
    // bars, available timeframes, and source snapshots. It is fire-and-forget
    // from this script's perspective — the page renders fully even if the
    // chart errors out.
    priceChartPromise = PriceChart.init({
      container: chartRoot,
      account,
      instrument,
      entryExecutionId,
    });
    priceChartPromise.catch((e) => {
      console.error("PriceChart failed to init", e);
    });

    // Load the virtual-targets overlay + outcomes panel once the chart is
    // mounted. We pass the resolved chart instance so the overlay can draw
    // its price lines and hit markers on the candlestick series. If the
    // chart fails to init we still render the panel (no overlay).
    priceChartPromise
      .then((chart) => loadVirtualTargets(chart))
      .catch(() => loadVirtualTargets(null));
  } catch (e) {
    setText(title, `Error loading ${ENTRY_KEY}: ${e.message}`);
  }
})();
