export const STATUS_LABELS = Object.freeze({
  formal: "正式",
  optional: "選用",
  experimental: "實驗",
  not_integrated: "未整合（候選）",
  retired: "已退役",
  incompatible: "不相容",
});

const NON_FORMAL_NOTICE = Object.freeze({
  experimental: "研究試作：未經端到端正式驗收，不得宣稱可用於正式交付。",
  not_integrated: "未整合／隔離候選：尚未進入正式流程，不自動下載或啟用。",
  retired: "已退役：僅供讀取歷史收據，禁止重開或作為新流程入口。",
  incompatible: "硬性不相容限制：不可於對應環境直接執行。",
});

function formatBackends(backends) {
  return Array.isArray(backends) && backends.length > 0 ? backends.join(", ") : "n/a";
}

function entrySearchText(entry) {
  const parts = [
    entry.id,
    entry.name,
    entry.category,
    entry.status,
    STATUS_LABELS[entry.status] || "",
    entry.purpose,
    ...(Array.isArray(entry.scenarios) ? entry.scenarios : []),
    ...(Array.isArray(entry.deps) ? entry.deps : []),
    entry.limits,
    entry.source,
    entry.version,
    entry.license,
  ];
  return parts.filter(Boolean).join(" ").toLowerCase();
}

export function filterCapabilities(entries, { query = "", status = "all", category = "all" } = {}) {
  const list = Array.isArray(entries) ? entries : [];
  const q = String(query || "").trim().toLowerCase();
  const st = String(status || "all").trim();
  const cat = String(category || "all").trim();
  return list.filter((entry) => {
    if (!entry || typeof entry !== "object") return false;
    if (st !== "all" && entry.status !== st) return false;
    if (cat !== "all" && entry.category !== cat) return false;
    if (q && !entrySearchText(entry).includes(q)) return false;
    return true;
  });
}

function makeField(label, value) {
  const row = document.createElement("div");
  const strong = document.createElement("strong");
  strong.textContent = `${label}：`;
  const span = document.createElement("span");
  span.textContent = value;
  row.appendChild(strong);
  row.appendChild(span);
  return row;
}

function renderList(container, entries) {
  container.replaceChildren();
  if (!entries.length) {
    const empty = document.createElement("li");
    empty.textContent = "沒有符合條件的能力條目。";
    container.appendChild(empty);
    return;
  }
  for (const entry of entries) {
    const item = document.createElement("li");
    item.dataset.capabilityId = entry.id;
    item.dataset.status = entry.status;

    const header = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = `${entry.name} `;
    const badge = document.createElement("span");
    badge.className = `wiki-badge wiki-status-${entry.status}`;
    badge.textContent = `[${STATUS_LABELS[entry.status] || entry.status}]`;
    const meta = document.createElement("span");
    meta.textContent = ` (${entry.id} · ${entry.version || "n/a"})`;
    header.appendChild(title);
    header.appendChild(badge);
    header.appendChild(meta);
    item.appendChild(header);

    const notice = NON_FORMAL_NOTICE[entry.status];
    if (notice) {
      const warn = document.createElement("div");
      warn.className = "wiki-nonformal-notice";
      warn.textContent = notice;
      item.appendChild(warn);
    }

    const hw = entry.hardware || {};
    const hwText = `RAM ${hw.ram_gib ?? 0} GiB / VRAM ${hw.vram_gib ?? 0} GiB / 磁碟 ${hw.disk_gib ?? 0} GiB / 後端 ${formatBackends(hw.backends)}`;
    item.appendChild(makeField("用途", entry.purpose || "—"));
    item.appendChild(makeField("適用情境", Array.isArray(entry.scenarios) ? entry.scenarios.join("、") : "—"));
    item.appendChild(makeField("硬體需求", hwText));
    item.appendChild(makeField("授權", entry.license || "—"));
    item.appendChild(makeField("依賴", Array.isArray(entry.deps) ? entry.deps.join("、") : "—"));
    item.appendChild(makeField("限制", entry.limits || "—"));
    item.appendChild(makeField("來源", entry.source || "—"));

    if (typeof entry.installed === "boolean") {
      const detail = entry.install_detail ? `（${entry.install_detail}）` : "";
      item.appendChild(makeField("本機狀態", `${entry.installed ? "已偵測" : "未偵測"}${detail}`));
    }
    container.appendChild(item);
  }
}

async function fetchCatalog() {
  try {
    const res = await fetch("/api/adaptive-deployment/catalog");
    if (res.ok) return await res.json();
  } catch {
    // Fallback to static catalog document when backend endpoint is unavailable.
  }
  const fallback = await fetch("/capabilities.json");
  if (!fallback.ok) throw new Error(`HTTP ${fallback.status}`);
  return await fallback.json();
}

function populateCategories(selectEl, entries) {
  if (!selectEl) return;
  const current = selectEl.value || "all";
  const cats = [...new Set(entries.map((e) => e.category).filter(Boolean))].sort();
  selectEl.replaceChildren();
  const allOpt = document.createElement("option");
  allOpt.value = "all";
  allOpt.textContent = "全部分類";
  selectEl.appendChild(allOpt);
  for (const cat of cats) {
    const opt = document.createElement("option");
    opt.value = cat;
    opt.textContent = cat;
    selectEl.appendChild(opt);
  }
  if (cats.includes(current)) selectEl.value = current;
}

export function initEncyclopedia() {
  const panel = document.getElementById("tech-encyclopedia-panel");
  if (!panel) return;
  const searchInput = document.getElementById("wiki-search-input");
  const statusFilter = document.getElementById("wiki-status-filter");
  const categoryFilter = document.getElementById("wiki-category-filter");
  const refreshBtn = document.getElementById("wiki-refresh");
  const statusEl = document.getElementById("wiki-status");
  const resultsEl = document.getElementById("wiki-results");
  if (!resultsEl) return;

  let allEntries = [];
  const apply = () => {
    const filtered = filterCapabilities(allEntries, {
      query: searchInput ? searchInput.value : "",
      status: statusFilter ? statusFilter.value : "all",
      category: categoryFilter ? categoryFilter.value : "all",
    });
    renderList(resultsEl, filtered);
    if (statusEl) statusEl.textContent = `顯示 ${filtered.length} / ${allEntries.length} 項能力`;
  };

  const load = async () => {
    if (statusEl) statusEl.textContent = "載入共用能力清冊中…";
    try {
      const doc = await fetchCatalog();
      allEntries = Array.isArray(doc.capabilities) ? doc.capabilities : [];
      populateCategories(categoryFilter, allEntries);
      apply();
    } catch (err) {
      if (statusEl) statusEl.textContent = `無法載入技術百科清冊：${err instanceof Error ? err.message : String(err)}`;
    }
  };

  if (searchInput) searchInput.addEventListener("input", apply);
  if (statusFilter) statusFilter.addEventListener("change", apply);
  if (categoryFilter) categoryFilter.addEventListener("change", apply);
  if (refreshBtn) refreshBtn.addEventListener("click", load);
  load();
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initEncyclopedia);
  } else {
    initEncyclopedia();
  }
}
