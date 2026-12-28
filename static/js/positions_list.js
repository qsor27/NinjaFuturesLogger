import { buildQuery, fetchJSON, postJSON } from "./api.js";
import { browserTz, fmtMoney, formatTime, pnlClass, setText } from "./format.js";
import { renderPresetSelect } from "./date_presets.js";
import { createMultiSelect } from "./MultiSelect.js";
import { STATS_TO_POSITIONS_PARAMS } from "./stats_filter.js";
import {
  clearAllDefaults,
  fetchDefaults,
  isUrlEmpty,
  saveDefault,
} from "./filter_defaults.js";

const form = document.getElementById("filter-form");
const listRoot = document.getElementById("list-root");
const paginationRoot = document.getElementById("pagination-root");

let currentPage = 1;
const PAGE_SIZE = 50;

const backToStats = document.getElementById("back-to-stats");

const FILTER_NAMES = [
  "instrument", "side", "entry_method", "trend_alignment", "outcome",
  "session_date_from", "session_date_to",
  "day_of_week", "hour_of_day", "hour_tz", "trades_per_day",
];

// Column registry. Each entry builds the header label and the cell node.
const COLUMNS = {
  entry: {
    label: "Entry",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, formatTime(p.entry_time));
      return td;
    },
  },
  account: {
    label: "Account",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, p.account);
      return td;
    },
  },
  instrument: {
    label: "Instrument",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, p.instrument);
      return td;
    },
  },
  side: {
    label: "Side",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, p.side);
      return td;
    },
  },
  quantity: {
    label: "Qty",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, p.quantity);
      return td;
    },
  },
  entry_price: {
    label: "Entry price",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, p.entry_price.toFixed(2));
      return td;
    },
  },
  exit_price: {
    label: "Exit price",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, p.exit_price !== null ? p.exit_price.toFixed(2) : "—");
      return td;
    },
  },
  points_pnl: {
    label: "Pts P&L",
    cell: (p) => {
      const td = document.createElement("td");
      if (p.points_pnl === null || p.points_pnl === undefined) {
        setText(td, "—");
      } else {
        setText(td, p.points_pnl.toFixed(2));
        td.className = pnlClass(p.points_pnl);
      }
      return td;
    },
  },
  dollars_pnl: {
    label: "$ P&L",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, fmtMoney(p.dollars_pnl, { decimals: 2 }));
      const cls = pnlClass(p.dollars_pnl);
      if (cls) td.className = cls;
      return td;
    },
  },
  duration: {
    label: "Duration",
    cell: (p) => {
      const td = document.createElement("td");
      setText(td, p.duration_minutes !== null ? p.duration_minutes.toFixed(1) + " m" : "—");
      return td;
    },
  },
};

const DEFAULT_ORDER = [
  "entry",
  "account",
  "instrument",
  "side",
  "quantity",
  "entry_price",
  "exit_price",
  "points_pnl",
  "dollars_pnl",
  "duration",
];
const ORDER_KEY = "positions:columnOrder:v2";

function loadColumnOrder() {
  try {
    const raw = localStorage.getItem(ORDER_KEY);
    if (!raw) return [...DEFAULT_ORDER];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [...DEFAULT_ORDER];
    const kept = parsed.filter((k) => typeof k === "string" && k in COLUMNS);
    for (const k of DEFAULT_ORDER) {
      if (!kept.includes(k)) kept.push(k);
    }
    return kept;
  } catch {
    return [...DEFAULT_ORDER];
  }
}

function saveColumnOrder(order) {
  try {
    localStorage.setItem(ORDER_KEY, JSON.stringify(order));
  } catch {
    // Ignore quota / private-mode errors; ordering just won't persist.
  }
}

const deleteBtn = document.getElementById("delete-selected");
const selectionInfo = document.getElementById("selection-info");
const selectAllBanner = document.getElementById("select-all-banner");

// Selection survives re-render (column drag, paging). `selected` holds
// hand-picked rows by key; `allMatching` (when set) means every position
// matching the filters captured at selection time, across all pages.
const selected = new Map();
let allMatching = null; // { filters, count } | null
let lastPageMeta = null;

function posKey(p) {
  return JSON.stringify([p.account, p.instrument, p.entry_execution_id]);
}

function selectionCount() {
  return allMatching ? allMatching.count : selected.size;
}

function clearSelection() {
  selected.clear();
  allMatching = null;
  updateSelectionUi();
}

function filterBody(filters) {
  const out = {};
  for (const [k, v] of Object.entries(filters)) {
    if (k === "account") out.account = v;
    else if (v !== "" && v !== null && v !== undefined) out[k] = v;
  }
  return out;
}

function deleteRequestBody(extra = {}) {
  if (allMatching) {
    return { filter: filterBody(allMatching.filters), ...extra };
  }
  const positions = [...selected.values()].map((p) => ({
    account: p.account,
    instrument: p.instrument,
    entry_execution_id: p.entry_execution_id,
  }));
  return { positions, ...extra };
}

function updateSelectionUi() {
  const n = selectionCount();
  deleteBtn.disabled = n === 0;
  setText(selectionInfo, n === 0 ? "" : `${n} selected`);

  selectAllBanner.hidden = true;
  selectAllBanner.innerHTML = "";
  const meta = lastPageMeta;
  const accounts = accountMulti ? accountMulti.getSelected() : [];
  const pageAllChecked =
    lastPositions.length > 0 && lastPositions.every((p) => selected.has(posKey(p)));
  if (allMatching) {
    selectAllBanner.hidden = false;
    const span = document.createElement("span");
    setText(span, `All ${allMatching.count} positions matching filters are selected.`);
    const clear = document.createElement("button");
    clear.type = "button";
    setText(clear, "Clear selection");
    clear.addEventListener("click", clearSelection);
    selectAllBanner.append(span, clear);
  } else if (pageAllChecked && accounts.length > 0 && meta && meta.total_pages > 1) {
    selectAllBanner.hidden = false;
    const span = document.createElement("span");
    setText(span, `${lastPositions.length} positions on this page are selected.`);
    const all = document.createElement("button");
    all.type = "button";
    setText(all, `Select all ${meta.total} positions matching filters`);
    all.addEventListener("click", () => {
      allMatching = { filters: readFilters(), count: meta.total };
      updateSelectionUi();
      renderRows(lastPositions);
    });
    selectAllBanner.append(span, all);
  }

  const headBox = listRoot.querySelector("thead input.select-all-page");
  if (headBox) {
    const checked = (p) => allMatching || selected.has(posKey(p));
    headBox.checked = lastPositions.length > 0 && lastPositions.every(checked);
  }
}

function setRowSelected(p, on) {
  if (allMatching) {
    // Leaving "all matching": we don't hold the other pages' rows, so fall
    // back to the rows of this page minus the one just unchecked.
    allMatching = null;
    selected.clear();
    for (const q of lastPositions) selected.set(posKey(q), q);
  }
  if (on) selected.set(posKey(p), p);
  else selected.delete(posKey(p));
}

async function deleteSelected() {
  const n = selectionCount();
  if (n === 0) return;
  deleteBtn.disabled = true;
  try {
    const pv = await postJSON(
      "/api/positions/delete",
      deleteRequestBody({ preview: true }),
    );
    const lines = [
      `Delete ${pv.positions} position(s) (${pv.executions} execution(s)) permanently?`,
    ];
    if (pv.affected_unselected > 0) {
      lines.push(
        `${pv.affected_unselected} other position(s) that are not selected share an execution with the selection and will be changed.`,
      );
    }
    lines.push(
      "A copy of the database is kept before deleting.",
      "This cannot be undone in the app.",
    );
    if (!window.confirm(lines.join("\n\n"))) return;
    const body = deleteRequestBody();
    if (allMatching) body.expected_count = pv.positions;
    await postJSON("/api/positions/delete", body);
    clearSelection();
    await load();
  } catch (err) {
    const msg = err && err.body && err.body.error ? err.body.error : String(err);
    window.alert(`Delete failed: ${msg}`);
  } finally {
    updateSelectionUi();
  }
}
deleteBtn.addEventListener("click", deleteSelected);

let columnOrder = loadColumnOrder();
let lastPositions = [];
let dragSourceKey = null;
let accountMulti = null;

const POSITIONS_URL_KEYS = [
  "account",
  "instrument",
  "side",
  "entry_method",
  "trend_alignment",
  "outcome",
  "session_date_from",
  "session_date_to",
  "day_of_week",
  "hour_of_day",
  "trades_per_day",
  "page",
];

function applyPositionsDefault(accounts, def) {
  if (accountMulti) {
    accountMulti.setSelected(Array.isArray(accounts) ? accounts : []);
  }
  if (!def) return;
  const setField = (name, value) => {
    const el = form.querySelector(`[name="${name}"]`);
    if (el) el.value = value || "";
  };
  setField("instrument", def.instrument);
  setField("side", def.side);
  setField("outcome", def.outcome);
}

async function populateFilterOptions(onAccountChange) {
  const opts = await fetchJSON("/api/positions/filters");
  const accountHost = document.getElementById("account-filter-host");
  const initialSelected = new URL(window.location.href).searchParams
    .getAll("account").filter((s) => s !== "");
  accountMulti = createMultiSelect(accountHost, {
    options: opts.accounts,
    selected: initialSelected,
    label: "Account",
    allLabel: "All accounts",
    onChange: () => { if (onAccountChange) onAccountChange(); },
  });
  const instrumentSelect = form.querySelector('select[name="instrument"]');
  for (const i of opts.instruments) {
    const o = document.createElement("option");
    o.value = i;
    o.textContent = i;
    instrumentSelect.appendChild(o);
  }
}

function readFilters() {
  const data = new FormData(form);
  const out = {};
  for (const name of FILTER_NAMES) {
    out[name] = data.get(name) || "";
  }
  out.account = accountMulti ? accountMulti.getSelected() : [];
  if (out.hour_of_day && !out.hour_tz) {
    out.hour_tz = browserTz() || "";
    const hidden = form.querySelector('input[name="hour_tz"]');
    if (hidden) hidden.value = out.hour_tz;
  }
  return out;
}

function filtersToUrl(filters, page) {
  const params = { ...filters, page, page_size: PAGE_SIZE };
  return "/api/positions" + buildQuery(params);
}

function pushState(filters, page) {
  const url = new URL(window.location.href);
  url.searchParams.delete("account");
  for (const a of filters.account || []) {
    url.searchParams.append("account", a);
  }
  for (const [k, v] of Object.entries({ ...filters, page })) {
    if (k === "account") continue;
    if (v === "" || v === null || v === undefined) {
      url.searchParams.delete(k);
    } else {
      url.searchParams.set(k, String(v));
    }
  }
  history.replaceState(null, "", url);
}

function onDragStart(e) {
  dragSourceKey = e.currentTarget.dataset.colKey;
  e.dataTransfer.effectAllowed = "move";
  try {
    e.dataTransfer.setData("text/plain", dragSourceKey);
  } catch {
    // Safari/Firefox sometimes reject this silently; the drag still works.
  }
  e.currentTarget.classList.add("col-dragging");
}

function onDragOver(e) {
  if (!dragSourceKey) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = "move";
  e.currentTarget.classList.add("col-drop-target");
}

function onDragLeave(e) {
  e.currentTarget.classList.remove("col-drop-target");
}

function onDrop(e) {
  e.preventDefault();
  e.currentTarget.classList.remove("col-drop-target");
  const targetKey = e.currentTarget.dataset.colKey;
  if (!dragSourceKey || dragSourceKey === targetKey) return;
  const fromIdx = columnOrder.indexOf(dragSourceKey);
  const toIdx = columnOrder.indexOf(targetKey);
  if (fromIdx < 0 || toIdx < 0) return;
  columnOrder.splice(fromIdx, 1);
  columnOrder.splice(toIdx, 0, dragSourceKey);
  saveColumnOrder(columnOrder);
  renderRows(lastPositions);
}

function onDragEnd(e) {
  e.currentTarget.classList.remove("col-dragging");
  document
    .querySelectorAll(".col-drop-target")
    .forEach((el) => el.classList.remove("col-drop-target"));
  dragSourceKey = null;
}

function renderRows(positions) {
  lastPositions = positions;
  if (positions.length === 0) {
    listRoot.innerHTML = "<p>No positions match the current filters.</p>";
    updateSelectionUi();
    return;
  }
  const table = document.createElement("table");
  table.className = "positions-table";

  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  const selTh = document.createElement("th");
  selTh.className = "select-col";
  const headBox = document.createElement("input");
  headBox.type = "checkbox";
  headBox.className = "select-all-page";
  headBox.title = "Select all on this page";
  headBox.addEventListener("change", () => {
    if (allMatching && !headBox.checked) {
      allMatching = null;
      selected.clear();
    } else {
      for (const p of lastPositions) {
        if (headBox.checked) selected.set(posKey(p), p);
        else selected.delete(posKey(p));
      }
    }
    renderRows(lastPositions);
  });
  selTh.appendChild(headBox);
  headRow.appendChild(selTh);
  for (const key of columnOrder) {
    const th = document.createElement("th");
    setText(th, COLUMNS[key].label);
    th.draggable = true;
    th.dataset.colKey = key;
    th.title = "Drag to reorder";
    th.addEventListener("dragstart", onDragStart);
    th.addEventListener("dragover", onDragOver);
    th.addEventListener("dragleave", onDragLeave);
    th.addEventListener("drop", onDrop);
    th.addEventListener("dragend", onDragEnd);
    headRow.appendChild(th);
  }
  thead.appendChild(headRow);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  for (const p of positions) {
    const tr = document.createElement("tr");
    tr.addEventListener("click", () => {
      const url = `/positions/${encodeURIComponent(p.account)}/${encodeURIComponent(p.instrument)}/${encodeURIComponent(p.entry_execution_id)}`;
      window.location.href = url;
    });
    const selTd = document.createElement("td");
    selTd.className = "select-col";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = allMatching !== null || selected.has(posKey(p));
    box.addEventListener("change", () => {
      setRowSelected(p, box.checked);
      renderRows(lastPositions);
    });
    // Keep checkbox (and its cell) clicks from reaching the row's navigation.
    selTd.addEventListener("click", (e) => e.stopPropagation());
    selTd.appendChild(box);
    tr.appendChild(selTd);
    for (const key of columnOrder) {
      tr.appendChild(COLUMNS[key].cell(p));
    }
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  listRoot.innerHTML = "";
  listRoot.appendChild(table);
  updateSelectionUi();
}

function renderPagination(pageMeta) {
  paginationRoot.innerHTML = "";
  const info = document.createElement("span");
  setText(info, `Page ${pageMeta.page} of ${pageMeta.total_pages} (${pageMeta.total} total)`);
  paginationRoot.appendChild(info);

  const prev = document.createElement("button");
  setText(prev, "Prev");
  prev.disabled = !pageMeta.has_prev;
  prev.addEventListener("click", () => {
    currentPage = Math.max(1, currentPage - 1);
    load();
  });
  paginationRoot.appendChild(prev);

  const next = document.createElement("button");
  setText(next, "Next");
  next.disabled = !pageMeta.has_next;
  next.addEventListener("click", () => {
    currentPage += 1;
    load();
  });
  paginationRoot.appendChild(next);
}

async function load() {
  const filters = readFilters();
  pushState(filters, currentPage);
  let data = await fetchJSON(filtersToUrl(filters, currentPage));
  // After a delete the current page may no longer exist: clamp and refetch.
  if (data.positions.length === 0 && data.page.total > 0 && currentPage > data.page.total_pages) {
    currentPage = data.page.total_pages;
    pushState(filters, currentPage);
    data = await fetchJSON(filtersToUrl(filters, currentPage));
  }
  lastPageMeta = data.page;
  renderRows(data.positions);
  renderPagination(data.page);
}

function restoreFiltersFromUrl() {
  const params = new URL(window.location.href).searchParams;
  for (const name of FILTER_NAMES) {
    const value = params.get(name);
    if (value !== null) {
      const el = form.querySelector(`[name="${name}"]`);
      if (el) el.value = value;
    }
  }
  const page = parseInt(params.get("page") || "1", 10);
  currentPage = isNaN(page) ? 1 : Math.max(1, page);
}

function renderBackToStats() {
  const params = new URL(window.location.href).searchParams;
  const hasDrilldown =
    params.has("day_of_week") ||
    params.has("hour_of_day") ||
    params.has("trades_per_day");
  if (!hasDrilldown) {
    backToStats.hidden = true;
    backToStats.textContent = "";
    return;
  }
  const statsParams = new URLSearchParams();
  for (const a of params.getAll("account")) {
    if (a) statsParams.append("account", a);
  }
  for (const [statsKey, posKey] of Object.entries(STATS_TO_POSITIONS_PARAMS)) {
    const v = params.get(posKey);
    if (v) statsParams.set(statsKey, v);
  }
  const href = `/statistics${statsParams.toString() ? "?" + statsParams.toString() : ""}`;
  backToStats.hidden = false;
  backToStats.innerHTML = "";
  const a = document.createElement("a");
  a.href = href;
  a.textContent = "\u2190 Back to statistics";
  backToStats.appendChild(a);
}

// Apply-on-change: any filter edit triggers a fresh fetch. The submit handler
// is kept as a guard so pressing Enter inside a field doesn't reload the page.
let suppressAutoLoad = false;
function triggerLoad() {
  if (suppressAutoLoad) return;
  clearSelection();
  currentPage = 1;
  load();
}
form.addEventListener("submit", (e) => {
  e.preventDefault();
  triggerLoad();
});
form.addEventListener("change", (e) => {
  // Ignore changes on elements that manage their own reload path (preset
  // dropdown and the MultiSelect widget both call load directly).
  if (e.target.id === "filter-date-preset") return;
  if (e.target.closest("#account-filter-host")) return;
  triggerLoad();
});

function wirePresetDropdown() {
  const presetSelect = form.querySelector("#filter-date-preset");
  if (!presetSelect) return;
  const fromInput = form.querySelector('input[name="session_date_from"]');
  const toInput = form.querySelector('input[name="session_date_to"]');

  renderPresetSelect(presetSelect, "", (_preset, range) => {
    if (!range) return;
    fromInput.value = range.fromISO;
    toInput.value = range.toISO;
    clearSelection();
    currentPage = 1;
    load();
  });

  const resetPreset = () => {
    presetSelect.value = "";
  };
  fromInput.addEventListener("input", resetPreset);
  toInput.addEventListener("input", resetPreset);
}

function resetFilterForm() {
  suppressAutoLoad = true;
  if (accountMulti) accountMulti.setSelected([]);
  for (const el of form.querySelectorAll("select, input")) {
    if (el.type === "date" || el.type === "number" || el.tagName === "SELECT") {
      el.value = "";
    }
  }
  suppressAutoLoad = false;
  clearSelection();
  currentPage = 1;
  return load();
}

(async () => {
  suppressAutoLoad = true;
  await populateFilterOptions(() => triggerLoad());
  restoreFiltersFromUrl();
  renderBackToStats();
  wirePresetDropdown();

  const defaults = await fetchDefaults();
  const saveBtn = document.getElementById("filter-save-default");
  const clearDefaultBtn = document.getElementById("filter-clear-default");
  const resetFilterBtn = document.getElementById("filter-clear");

  const savedAccounts = Array.isArray(defaults.accounts) ? defaults.accounts : [];
  let hasDefault = savedAccounts.length > 0 || defaults.positions != null;
  clearDefaultBtn.hidden = !hasDefault;

  if (hasDefault && isUrlEmpty(window.location.href, POSITIONS_URL_KEYS)) {
    applyPositionsDefault(savedAccounts, defaults.positions);
  }

  saveBtn.addEventListener("click", async () => {
    const selected = accountMulti ? accountMulti.getSelected() : [];
    const positionsBody = {
      instrument: form.querySelector('[name="instrument"]').value || "",
      side: form.querySelector('[name="side"]').value || "",
      outcome: form.querySelector('[name="outcome"]').value || "",
    };
    const [okA, okP] = await Promise.all([
      saveDefault("accounts", { accounts: selected }),
      saveDefault("positions", positionsBody),
    ]);
    if (okA && okP) {
      hasDefault = true;
      clearDefaultBtn.hidden = false;
    }
  });

  clearDefaultBtn.addEventListener("click", async () => {
    const ok = await clearAllDefaults();
    if (ok) {
      hasDefault = false;
      clearDefaultBtn.hidden = true;
      await resetFilterForm();
    }
  });

  resetFilterBtn.addEventListener("click", () => {
    resetFilterForm();
  });

  suppressAutoLoad = false;
  await load();
})();
