import { fetchJSON } from "./api.js";

const ROOT = document.getElementById("vt-cards");
const SETTINGS_URL = "/api/virtual-targets/settings";
const INSTRUMENTS_URL = "/api/config/instruments";

async function refresh() {
  const [instruments, settingsList] = await Promise.all([
    fetchJSON(INSTRUMENTS_URL),
    fetchJSON(SETTINGS_URL),
  ]);
  const settingsBySymbol = new Map(
    settingsList.settings.map((s) => [s.instrument, s])
  );
  ROOT.replaceChildren();
  const symbols = Object.keys(instruments.instruments).sort();
  for (const sym of symbols) {
    ROOT.appendChild(renderCard(sym, settingsBySymbol.get(sym)));
  }
}

function renderCard(symbol, settings) {
  // settings may be undefined → first-time defaults
  const s = settings || defaultsFor(symbol);
  const card = document.createElement("section");
  card.className = "card";
  card.style.marginBottom = "16px";
  card.dataset.symbol = symbol;
  card.innerHTML = `
    <header class="card-header">
      <span class="card-title">${symbol}</span>
      <span class="card-summary" data-summary></span>
    </header>
    <div class="card-body" style="padding: 16px; display: grid; gap: 12px;">
      <label style="display:flex; gap:8px; align-items:center;">
        <input type="checkbox" data-field="enabled" ${s.enabled ? "checked" : ""}>
        <strong>Enabled</strong>
      </label>
      <div>
        <label style="display:block; font-size:12px; color:var(--text-secondary);">Target distances (pts) — ascending, distinct, all &gt; 0</label>
        <div data-distances style="display:flex; flex-wrap:wrap; gap:8px; align-items:center;"></div>
        <button type="button" data-add-distance style="margin-top:6px;">+ Add target</button>
      </div>
      <div style="display:grid; grid-template-columns: repeat(2, 1fr); gap:12px;">
        <label>BE offset (pts) <input type="number" step="any" data-field="be_offset_pts" value="${s.be_offset_pts}"></label>
        <label>Runner contracts <input type="number" step="any" min="0" data-field="runner_contracts" value="${s.runner_contracts}"></label>
        <label>Runner commission/side ($) <input type="number" step="any" min="0" data-field="runner_commission_per_side" value="${s.runner_commission_per_side}"></label>
      </div>
      <fieldset>
        <legend>Watch window</legend>
        <label><input type="radio" name="ww-${symbol}" data-field="watch_window_mode" value="session_end" ${s.watch_window_mode === "session_end" ? "checked" : ""}> Until end of trading session</label>
        <label style="margin-left:12px;"><input type="radio" name="ww-${symbol}" data-field="watch_window_mode" value="until_be_stop" ${s.watch_window_mode === "until_be_stop" ? "checked" : ""}> Until BE stop hits (no time limit)</label>
      </fieldset>
      <fieldset>
        <legend>Trailing</legend>
        <label><input type="radio" name="tr-${symbol}" data-field="trailing_mode" value="none" ${s.trailing_mode === "none" ? "checked" : ""}> No trail (BE stop stays fixed)</label>
        <label style="margin-left:12px;"><input type="radio" name="tr-${symbol}" data-field="trailing_mode" value="prev_tp" ${s.trailing_mode === "prev_tp" ? "checked" : ""}> Trail to previous TP</label>
      </fieldset>
      <fieldset>
        <legend>Ambiguous intrabar tie policy</legend>
        <label><input type="radio" name="ap-${symbol}" data-field="ambiguous_policy" value="conservative" ${s.ambiguous_policy === "conservative" ? "checked" : ""}> Conservative (BE wins)</label>
        <label style="margin-left:12px;"><input type="radio" name="ap-${symbol}" data-field="ambiguous_policy" value="optimistic" ${s.ambiguous_policy === "optimistic" ? "checked" : ""}> Optimistic (TP wins)</label>
        <label style="margin-left:12px;"><input type="radio" name="ap-${symbol}" data-field="ambiguous_policy" value="exclude" ${s.ambiguous_policy === "exclude" ? "checked" : ""}> Exclude (don't count in stats)</label>
      </fieldset>
      <div style="display:flex; gap:12px; align-items:center; padding-top:8px;">
        <button type="button" data-save class="btn-accent">Save</button>
        <button type="button" data-recompute>Recompute now</button>
        <span data-status aria-live="polite" style="color: var(--text-secondary); font-size: 13px;"></span>
      </div>
    </div>
  `;
  populateDistances(card, s.target_distances_pts);
  updateSummary(card, s);
  card.querySelector("[data-add-distance]").addEventListener("click", () =>
    appendDistanceRow(card, ""));
  card.querySelector("[data-save]").addEventListener("click", () =>
    saveCard(card, symbol, /* recompute */ false));
  card.querySelector("[data-recompute]").addEventListener("click", () =>
    saveCard(card, symbol, /* recompute */ true));
  return card;
}

function defaultsFor(symbol) {
  return {
    account: "*",
    instrument: symbol,
    enabled: false,
    target_distances_pts: [],
    be_offset_pts: 0.0,
    watch_window_mode: "session_end",
    trailing_mode: "none",
    ambiguous_policy: "conservative",
    runner_contracts: 1.0,
    runner_commission_per_side: 0.0,
    settings_revision: 0,
  };
}

function populateDistances(card, values) {
  const wrap = card.querySelector("[data-distances]");
  wrap.replaceChildren();
  for (const v of values) appendDistanceRow(card, v);
  if (values.length === 0) appendDistanceRow(card, "");
}

function appendDistanceRow(card, value) {
  const wrap = card.querySelector("[data-distances]");
  const div = document.createElement("span");
  div.style.display = "inline-flex";
  div.style.gap = "4px";
  div.style.alignItems = "center";
  div.innerHTML = `<input type="number" step="any" min="0" style="width:80px;" value="${value}"> <button type="button" data-remove>×</button>`;
  div.querySelector("[data-remove]").addEventListener("click", () => div.remove());
  wrap.appendChild(div);
}

function readDistances(card) {
  const inputs = card.querySelectorAll("[data-distances] input");
  return [...inputs]
    .map((i) => parseFloat(i.value))
    .filter((v) => Number.isFinite(v) && v > 0)
    .sort((a, b) => a - b);
}

function readPayload(card, symbol) {
  const get = (sel) => card.querySelector(sel);
  const radio = (field) =>
    card.querySelector(`input[data-field="${field}"]:checked`).value;
  return {
    account: "*",
    instrument: symbol,
    enabled: get('input[data-field="enabled"]').checked,
    target_distances_pts: readDistances(card),
    be_offset_pts: parseFloat(get('input[data-field="be_offset_pts"]').value) || 0.0,
    watch_window_mode: radio("watch_window_mode"),
    trailing_mode: radio("trailing_mode"),
    ambiguous_policy: radio("ambiguous_policy"),
    runner_contracts: parseFloat(get('input[data-field="runner_contracts"]').value),
    runner_commission_per_side: parseFloat(
      get('input[data-field="runner_commission_per_side"]').value
    ) || 0.0,
    settings_revision: 1,
  };
}

async function saveCard(card, symbol, _recompute) {
  const status = card.querySelector("[data-status]");
  status.textContent = "Saving…";
  const payload = readPayload(card, symbol);
  if (payload.enabled && payload.target_distances_pts.length === 0) {
    status.textContent = "Need at least one target distance";
    return;
  }
  try {
    const url = `/api/virtual-targets/settings/%2A/${encodeURIComponent(symbol)}`;
    const res = await fetch(url, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      status.textContent = `Failed (${res.status}): ${body.error || "unknown"}`;
      return;
    }
    const body = await res.json();
    updateSummary(card, body.settings);
    status.textContent = `Saved. Re-queued ${body.requeued_positions} positions.`;
  } catch (e) {
    status.textContent = `Error: ${e.message}`;
  }
}

function updateSummary(card, s) {
  const summary = card.querySelector("[data-summary]");
  if (!s || !s.enabled) {
    summary.textContent = "disabled";
    return;
  }
  const dists = s.target_distances_pts.map((d) => `+${d}`).join(", ");
  summary.textContent = `${dists}; BE+${s.be_offset_pts}; ${s.watch_window_mode}; trail: ${s.trailing_mode}`;
}

refresh().catch((e) => {
  ROOT.textContent = `Failed to load: ${e.message}`;
});
