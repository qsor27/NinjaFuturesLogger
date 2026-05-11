import { fetchJSON } from "./api.js";

const STATS_URL = "/api/virtual-targets/stats";
const SETTINGS_URL = "/api/virtual-targets/settings";
const INSTRUMENTS_URL = "/api/config/instruments";
const NEEDS_REVIEW_URL = "/api/virtual-targets/needs-review";

const instrumentSel = document.getElementById("ta-instrument");
const sideSel = document.getElementById("ta-side");
const fromInput = document.getElementById("ta-from");
const toInput = document.getElementById("ta-to");
const applyBtn = document.getElementById("ta-apply");
const cardsRoot = document.getElementById("ta-cards");
const summaryEl = document.getElementById("ta-summary");
const staleBanner = document.getElementById("ta-stale-banner");

async function init() {
  const instruments = await fetchJSON(INSTRUMENTS_URL);
  for (const sym of Object.keys(instruments.instruments).sort()) {
    const opt = document.createElement("option");
    opt.value = sym;
    opt.textContent = sym;
    instrumentSel.appendChild(opt);
  }
  applyBtn.addEventListener("click", refresh);
  await refresh();
  setInterval(refresh, 30000); // gentle auto-refresh
}

async function refresh() {
  const instrument = instrumentSel.value;
  const side = sideSel.value;
  const fromDate = fromInput.value;
  const toDate = toInput.value;

  // Determine which instruments to query. Empty filter → enumerate all settings.
  let instruments;
  if (instrument) {
    instruments = [instrument];
  } else {
    const all = await fetchJSON(SETTINGS_URL);
    instruments = all.settings.map((s) => s.instrument);
  }

  cardsRoot.replaceChildren();
  let totalDollars = 0.0;
  let totalStale = 0;

  for (const sym of instruments) {
    const params = new URLSearchParams({
      account: "*",
      instrument: sym,
    });
    if (side) params.set("side", side);
    if (fromDate) params.set("from", `${fromDate}T00:00:00`);
    if (toDate) params.set("to", `${toDate}T23:59:59`);
    const stats = await fetchJSON(`${STATS_URL}?${params}`);
    cardsRoot.appendChild(renderInstrumentCard(sym, stats));
    totalDollars += sumDollars(stats);
    totalStale += stats.stale_count || 0;
  }

  summaryEl.textContent =
    `Total hypothetical runner $ in range: ${formatDollars(totalDollars)}. ` +
    `Counts what you would have made (or lost) on a hypothetical runner contract held past your real exit, with a break-even stop after the exit.`;

  if (totalStale > 0) {
    staleBanner.style.display = "block";
    staleBanner.textContent = `Re-simulating ${totalStale} outcomes after a recent settings change…`;
  } else {
    staleBanner.style.display = "none";
  }
}

function sumDollars(stats) {
  return (stats.by_target || []).reduce((acc, bt) => acc + (bt.total_runner_pnl_dollars || 0), 0);
}

function renderInstrumentCard(symbol, stats) {
  const card = document.createElement("section");
  card.className = "card";
  card.style.marginBottom = "16px";
  card.innerHTML = `
    <header class="card-header">
      <span class="card-title">${symbol}</span>
      <span class="card-summary" style="color:var(--text-secondary); font-size:13px;">${stats.n_positions} positions · policy: ${stats.policy_in_effect}</span>
    </header>
    <div class="card-body" style="padding: 12px;">
      <table>
        <thead><tr><th>n</th><th>Distance (pt)</th><th>Hits</th><th>Misses</th><th>Ambiguous</th><th>Hit rate</th><th>Runner $</th><th>Avg $/trade</th></tr></thead>
        <tbody data-tbody></tbody>
      </table>
      <div data-review-link style="margin-top: 8px; font-size: 13px;"></div>
    </div>
  `;
  const tbody = card.querySelector("[data-tbody]");
  for (const bt of stats.by_target || []) {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${bt.target_n}</td>
      <td>+${bt.target_price_distance_pts.toFixed(1)}</td>
      <td>${bt.hit}</td>
      <td>${bt.miss}</td>
      <td>${bt.ambiguous}</td>
      <td>${(bt.hit_rate * 100).toFixed(1)}%</td>
      <td class="${bt.total_runner_pnl_dollars >= 0 ? "pnl-pos" : "pnl-neg"}">${formatDollars(bt.total_runner_pnl_dollars)}</td>
      <td class="${bt.avg_runner_pnl_per_trade >= 0 ? "pnl-pos" : "pnl-neg"}">${formatDollars(bt.avg_runner_pnl_per_trade)}</td>
    `;
    tbody.appendChild(tr);
  }

  // Review link
  fetch(`${NEEDS_REVIEW_URL}?instrument=${encodeURIComponent(symbol)}`)
    .then((r) => r.json())
    .then((b) => {
      const n = (b.items || []).length;
      const link = card.querySelector("[data-review-link]");
      if (n > 0) {
        link.innerHTML = `<a href="#" data-open-review>Review queue (${n} ambiguous trades)</a>`;
        link.querySelector("[data-open-review]").addEventListener("click", (e) => {
          e.preventDefault();
          openReviewModal(symbol, b.items);
        });
      }
    });

  return card;
}

function openReviewModal(symbol, items) {
  let modal = document.getElementById("ta-review-modal");
  if (modal) modal.remove();
  modal = document.createElement("dialog");
  modal.id = "ta-review-modal";
  modal.innerHTML = `
    <h2>${symbol} — Ambiguous trades to review</h2>
    <p style="color:var(--text-secondary);">Click a row to open its position detail and resolve the override.</p>
    <table>
      <thead><tr><th>Entry execution</th><th>Target</th><th>Hit time</th></tr></thead>
      <tbody></tbody>
    </table>
    <div style="text-align:right; margin-top:12px;"><button type="button" data-close>Close</button></div>
  `;
  const tbody = modal.querySelector("tbody");
  for (const it of items) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${it.entry_execution_id}</td><td>TP${it.target_n}</td><td>${it.hit_time || ""}</td>`;
    tr.style.cursor = "pointer";
    tr.addEventListener("click", () => {
      const url = `/positions/${encodeURIComponent(it.account)}/${encodeURIComponent(it.instrument)}/${encodeURIComponent(it.entry_execution_id)}`;
      window.location.href = url;
    });
    tbody.appendChild(tr);
  }
  modal.querySelector("[data-close]").addEventListener("click", () => modal.close());
  document.body.appendChild(modal);
  modal.showModal();
}

function formatDollars(v) {
  if (v == null) return "—";
  const sign = v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toFixed(2)}`;
}

init().catch((e) => {
  cardsRoot.innerHTML = `<div class="card" style="padding:12px;color:var(--text-secondary);">Failed to load: ${e.message}</div>`;
});
