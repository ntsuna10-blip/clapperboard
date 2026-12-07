/** ComfyUI Node-Level Workflow Editor — Catalog Lookup, Graph Ops, Preview/Validation Gate & Version History. */
import { api } from "../lib/api.js";
import { clear, copyText, fmtTime, h, pill, shortHash } from "../lib/dom.js";
import { pushToast } from "../lib/state.js";

const ALL_OPERATIONS = [
  { id: "set", label: "設定輸入 (set)" },
  { id: "add", label: "新增節點 (add)" },
  { id: "replace", label: "取代節點 (replace)" },
  { id: "connect", label: "連接節點 (connect)" },
  { id: "unset", label: "移除輸入 (unset)" },
  { id: "delete", label: "刪除節點 (delete)" },
  { id: "import", label: "匯入整份工作流 (import)" },
  { id: "batch", label: "批次操作清單 (batch)" },
];

const MAX_WORKFLOW_BYTES = 524288;
const RECIPE_NAME_RE = /^[a-z0-9]+(?:[-_][a-z0-9]+)*$/;

function validateRecipeName(raw) {
  const name = String(raw || "").trim();
  if (!name) return { valid: false, empty: true, message: "規則：小寫英數 (a-z, 0-9)、-、_，須以英數起訖且不連續符號，≤ 64 字元。" };
  if (name.length > 64) return { valid: false, empty: false, message: `名稱長度 ${name.length} 超過上限 64 字元。` };
  if (!RECIPE_NAME_RE.test(name)) {
    return { valid: false, empty: false, message: "名稱不符規則：僅限小寫英數、-、_，須以英數開頭與結尾、不可連續符號。" };
  }
  return { valid: true, empty: false, name, message: `名稱格式正確（${name.length}/64 字元）` };
}

function formatJson(val) {
  try {
    return JSON.stringify(val, null, 2);
  } catch {
    return String(val);
  }
}

function isPlainObject(v) {
  return Boolean(v) && typeof v === "object" && !Array.isArray(v);
}

function describeJsonType(v) {
  if (v === null) return "null";
  if (Array.isArray(v)) return `array (${v.length})`;
  return typeof v;
}

function summarizeInputValue(val) {
  if (Array.isArray(val) && val.length === 2 && typeof val[0] === "string" && typeof val[1] === "number") {
    return `⇐ 節點 #${val[0]}[out ${val[1]}]`;
  }
  const s = JSON.stringify(val);
  return s && s.length > 72 ? `${s.slice(0, 72)}…` : (s ?? String(val));
}

function canonicalJson(val) {
  if (val === null || typeof val !== "object") return JSON.stringify(val);
  if (Array.isArray(val)) return `[${val.map(canonicalJson).join(",")}]`;
  const keys = Object.keys(val).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(val[k])}`).join(",")}}`;
}

function diffWorkflowGraphs(beforeGraph, afterGraph) {
  const before = isPlainObject(beforeGraph) ? beforeGraph : {};
  const after = isPlainObject(afterGraph) ? afterGraph : {};
  const ids = Array.from(new Set([...Object.keys(before), ...Object.keys(after)])).sort();
  const changes = [];
  for (const id of ids) {
    if (!(id in before)) {
      changes.push({ op: "add", id, after: after[id] });
    } else if (!(id in after)) {
      changes.push({ op: "delete", id, before: before[id] });
    } else if (canonicalJson(before[id]) !== canonicalJson(after[id])) {
      changes.push({ op: "change", id, before: before[id], after: after[id] });
    }
  }
  return changes;
}

function isCatalogUnavailableError(msg) {
  if (!msg) return false;
  return /object_info|ComfyUI|無法連線|連線失敗|connect|URLError|WinError|timeout|timed out|refused|離線|目錄不可用|catalog|127\.0\.0\.1/i.test(String(msg));
}

function summarizeVersionOption(row, currentHead) {
  const diffCount = Array.isArray(row.diff) ? row.diff.length : 0;
  const opCount = Array.isArray(row.operations) ? row.operations.length : 0;
  const headTag = row.sha256 === currentHead ? "[HEAD] " : "";
  const opTag = opCount ? `${opCount} 操作` : "匯入";
  return `${headTag}${shortHash(row.sha256, 12)} · ${fmtTime(row.at)} · ${diffCount} 項變更 (${opTag})`;
}

function renderDiffRows(diffRows, emptyText) {
  if (!diffRows || !diffRows.length) {
    return h("p", { class: "muted" }, emptyText);
  }
  return h("div", { class: "diff-list" },
    ...diffRows.map((ch) => {
      const tone = ch.op === "add" ? "pass" : ch.op === "delete" ? "fail" : "warn";
      const prefix = ch.op === "add" ? "+" : ch.op === "delete" ? "−" : "~";
      return h("div", { class: `diff-row tone-${tone} stack-sm` },
        h("strong", { class: "mono" }, `${prefix} 節點 #${ch.id} (${ch.op})`),
        ch.before ? h("pre", { class: "code-well mono" }, `before:\n${formatJson(ch.before)}`) : null,
        ch.after ? h("pre", { class: "code-well mono" }, `after:\n${formatJson(ch.after)}`) : null
      );
    })
  );
}

export function renderStageWorkflow(container, ctx) {
  const { data } = ctx;
  const workId = data.work_id;
  const initialParams = new URL(window.location.href).searchParams;

  const state = {
    loading: false,
    catalogLoading: false,
    previewLoading: false,
    saveLoading: false,
    error: null,
    catalogError: null,
    editorError: null,
    saveError: null,
    payload: null,
    target: initialParams.get("target") || "",
    version: initialParams.get("version") || "",
    // Catalog lookup
    classQuery: "",
    classesFilter: "",
    catalogFilter: "",
    catalogClass: null,
    catalogData: null,
    catalogTypes: null,
    // Editor state
    operation: "set",
    nodeId: "",
    classType: "",
    inputsText: "",
    inputName: "",
    valueText: "",
    sourceNode: "",
    outputIndex: "0",
    graphText: "",
    batchText: '[\n  {"op": "set", "id": "1", "input": "filename_prefix", "value": "studio"}\n]',
    // Preview / Save gate
    previewResult: null,
    previewPayload: null,
    previewStale: false,
    lastSaved: null,
    // Version toolbar & restore
    headGraph: null,
    headGraphSha: null,
    toolbarVersion: "",
    restorePreviewLoading: false,
    restorePreview: null,
    restorePreviewError: null,
    restoreLoading: false,
    restoringSha: null,
    restoreError: null,
    lastRestored: null,
    // Recipes panel
    recipesLoading: false,
    recipes: [],
    recipesError: null,
    recipeApplyingName: null,
    recipeApplyError: null,
    recipeName: "",
    recipeSaveLoading: false,
    recipeSaveError: null,
    lastSavedRecipe: null,
  };

  let alive = true;
  let activeReq = 0;
  let saveBtnRef = null;
  let staleHintRef = null;
  let valuePreviewRef = null;
  let recipeNameHintRef = null;

  function updateRecipeNameHint() {
    if (!recipeNameHintRef) return;
    const check = validateRecipeName(state.recipeName);
    recipeNameHintRef.textContent = check.message;
    recipeNameHintRef.className = check.empty
      ? "dim mono"
      : (check.valid ? "tone-pass-text mono" : "tone-fail-text mono");
  }

  function markPreviewStale() {
    if (state.previewResult) {
      state.previewStale = true;
      if (saveBtnRef) saveBtnRef.disabled = true;
      if (staleHintRef) staleHintRef.hidden = false;
    }
    state.saveError = null;
  }

  function updateValueTypePreview() {
    if (!valuePreviewRef) return;
    const raw = state.valueText.trim();
    if (!raw) {
      valuePreviewRef.textContent = "請輸入合法 JSON 值（字串請加雙引號，例如 \"studio\"、20、true）";
      valuePreviewRef.className = "dim mono";
      return;
    }
    try {
      const parsed = JSON.parse(raw);
      valuePreviewRef.textContent = `JSON 解析成功 · 型別：${describeJsonType(parsed)}`;
      valuePreviewRef.className = "tone-pass-text mono";
    } catch {
      valuePreviewRef.textContent = "JSON 格式無效（字串請加上雙引號，例如 \"studio\"）";
      valuePreviewRef.className = "tone-fail-text mono";
    }
  }

  async function loadWorkflow({ target = state.target, version = state.version, showToast = false } = {}) {
    const reqId = ++activeReq;
    state.loading = true;
    state.error = null;
    draw();
    try {
      const p = new URLSearchParams();
      if (target) p.set("target", target);
      if (version) p.set("version", version);
      const qs = p.toString();
      const res = await api.get(`/api/works/${workId}/workflow${qs ? `?${qs}` : ""}`);
      if (!alive || reqId !== activeReq) return;
      state.payload = res;
      state.target = res.target;
      state.version = res.version || "";
      if (res.current && res.version === res.current) {
        state.headGraph = res.graph || {};
        state.headGraphSha = res.current;
      } else if (!res.current) {
        state.headGraph = null;
        state.headGraphSha = null;
      }
      const historyList = res.history || [];
      if (!state.toolbarVersion || !historyList.some((r) => r.sha256 === state.toolbarVersion)) {
        state.toolbarVersion = res.version || res.current || (historyList[0]?.sha256 || "");
      }
      if (!state.graphText && res.graph && Object.keys(res.graph).length) {
        state.graphText = formatJson(res.graph);
      }
      state.previewResult = null;
      state.previewPayload = null;
      state.previewStale = false;
      state.saveError = null;
      state.restoreError = null;
      if (state.restorePreview && state.restorePreview.headSha !== (res.current || null)) {
        state.restorePreview = null;
        state.restorePreviewError = null;
      }
    } catch (err) {
      if (!alive || reqId !== activeReq) return;
      state.error = err.message || "無法載入工作流狀態";
      if (showToast) pushToast(state.error, "fail");
    } finally {
      if (alive && reqId === activeReq) {
        state.loading = false;
        draw();
      }
    }
  }

  async function lookupCatalog({ mode }) {
    const p = new URLSearchParams();
    if (state.target) p.set("target", state.target);
    if (state.version) p.set("version", state.version);
    if (mode === "class") {
      const cls = state.classQuery.trim();
      if (!cls) {
        state.catalogError = "請輸入要查詢的節點類型名稱（例如 SaveImage）。";
        pushToast(state.catalogError, "warn");
        draw();
        return;
      }
      if (cls.length > 128) {
        state.catalogError = "節點類型最多 128 字元。";
        pushToast(state.catalogError, "warn");
        draw();
        return;
      }
      p.set("class", cls);
    } else {
      p.set("catalog", "1");
      if (state.classesFilter.trim()) {
        p.set("classes", state.classesFilter.trim());
      }
    }
    state.catalogLoading = true;
    state.catalogError = null;
    draw();
    try {
      const res = await api.get(`/api/works/${workId}/workflow?${p.toString()}`);
      if (!alive) return;
      state.catalogClass = res.catalog_class;
      state.catalogData = res.catalog;
      state.catalogTypes = res.catalog_types;
      if (mode === "class") {
        pushToast(res.catalog ? `已讀取 ${res.catalog_class} 節點規格` : `目標目錄未找到 ${res.catalog_class}`, res.catalog ? "pass" : "warn");
      } else {
        pushToast(`已載入 ${(res.catalog_types || []).length} 項節點目錄`, "pass");
      }
    } catch (err) {
      if (!alive) return;
      state.catalogError = err.message || "無法查詢 ComfyUI 節點目錄";
      pushToast(state.catalogError, "fail");
    } finally {
      if (alive) {
        state.catalogLoading = false;
        draw();
      }
    }
  }

  function buildOperationPayload() {
    const op = state.operation;
    const base = {
      target: state.target || state.payload?.target || "local",
      operation: op,
    };
    if (state.version) base.version = state.version;

    if (op === "import") {
      const raw = state.graphText.trim();
      if (!raw) throw new Error("請貼上要匯入的工作流 JSON 物件。");
      let parsed;
      try {
        parsed = JSON.parse(raw);
      } catch {
        throw new Error("工作流 JSON 格式不正確，請檢查語法後再試。");
      }
      if (!isPlainObject(parsed)) {
        throw new Error("工作流必須是 JSON 物件（以節點 ID 為鍵）。");
      }
      base.graph = parsed;
    } else if (op === "batch") {
      const raw = state.batchText.trim();
      if (!raw) throw new Error("請填寫批次操作 JSON 陣列。");
      let parsed;
      try {
        parsed = JSON.parse(raw);
      } catch {
        throw new Error("批次操作清單的 JSON 格式不正確。");
      }
      if (!Array.isArray(parsed) || !parsed.length || parsed.some((x) => !isPlainObject(x))) {
        throw new Error("操作清單必須是包含至少一項操作物件的 JSON 陣列。");
      }
      base.operations = parsed;
    } else {
      const nodeId = state.nodeId.trim();
      if (!nodeId) throw new Error("請填寫節點 ID。");
      base.node_id = nodeId;

      if (op === "add" || op === "replace") {
        const cls = state.classType.trim();
        if (!cls) throw new Error("請填寫節點類型 (class_type)。");
        base.class_type = cls;
        if (state.inputsText.trim()) {
          let parsedInputs;
          try {
            parsedInputs = JSON.parse(state.inputsText.trim());
          } catch {
            throw new Error("節點輸入 (inputs) 的 JSON 格式不正確。");
          }
          if (!isPlainObject(parsedInputs)) {
            throw new Error("節點輸入 (inputs) 必須是 JSON 物件。");
          }
          base.inputs = parsedInputs;
        }
      }

      if (op === "set" || op === "unset" || op === "connect") {
        const inp = state.inputName.trim();
        if (!inp) throw new Error("請填寫輸入欄位名稱 (input)。");
        base.input = inp;
      }

      if (op === "set") {
        const rawVal = state.valueText.trim();
        if (!rawVal) {
          throw new Error("請輸入 value（須為合法 JSON，例如 \"studio\"、20、true）。");
        }
        let parsedVal;
        try {
          parsedVal = JSON.parse(rawVal);
        } catch {
          throw new Error("set 的 value 必須是合法 JSON 格式（字串請加雙引號，例如 \"studio\"）。");
        }
        base.value = parsedVal;
      }

      if (op === "connect") {
        const src = state.sourceNode.trim();
        if (!src) throw new Error("請填寫來源節點 ID (source)。");
        const outIdx = Number(state.outputIndex);
        if (!Number.isInteger(outIdx) || outIdx < 0) {
          throw new Error("來源輸出序號 (output) 必須是非負整數。");
        }
        base.source = src;
        base.output = outIdx;
      }
    }

    const byteLen = new TextEncoder().encode(JSON.stringify(base)).length;
    if (byteLen > MAX_WORKFLOW_BYTES) {
      throw new Error(`工作流請求大小為 ${byteLen} bytes，已超過上限 ${MAX_WORKFLOW_BYTES} bytes。`);
    }
    return base;
  }

  async function runPreview() {
    state.editorError = null;
    state.saveError = null;
    let body;
    try {
      body = buildOperationPayload();
    } catch (err) {
      state.editorError = err.message;
      pushToast(err.message, "warn");
      draw();
      return;
    }

    state.previewLoading = true;
    draw();
    try {
      const res = await api.post(`/api/works/${workId}/workflow/preview`, body);
      if (!alive) return;
      state.previewResult = res;
      state.previewPayload = body;
      state.previewStale = false;
      if (res.validation?.valid) {
        pushToast("預覽驗證通過，可儲存為新版本", "pass");
      } else {
        pushToast("預覽未通過目標相容性驗證，無法儲存", "warn");
      }
    } catch (err) {
      if (!alive) return;
      state.previewResult = null;
      state.previewPayload = null;
      state.editorError = err.message || "預覽驗證失敗";
      pushToast(state.editorError, "fail");
    } finally {
      if (alive) {
        state.previewLoading = false;
        draw();
      }
    }
  }

  async function runSave() {
    if (!state.previewResult || state.previewStale || !state.previewResult.validation?.valid || !state.previewPayload) {
      pushToast("請先執行預覽並通過相容性驗證後再儲存", "warn");
      return;
    }
    state.saveLoading = true;
    state.saveError = null;
    draw();
    try {
      const res = await api.post(`/api/works/${workId}/workflow/save`, state.previewPayload);
      if (!alive) return;
      state.lastSaved = res;
      state.lastRestored = null;
      state.version = res.sha256;
      state.toolbarVersion = res.sha256;
      state.graphText = formatJson(res.workflow);
      state.previewResult = null;
      state.previewPayload = null;
      state.previewStale = false;
      state.restorePreview = null;
      pushToast(`已儲存不可變工作流版本 ${shortHash(res.sha256, 12)}`, "pass");
      await loadWorkflow({ target: state.target, version: res.sha256 });
    } catch (err) {
      if (!alive) return;
      state.saveError = err.message || "儲存工作流失敗";
      pushToast(state.saveError, "fail");
    } finally {
      if (alive) {
        state.saveLoading = false;
        draw();
      }
    }
  }

  async function previewRestore(targetSha) {
    const sha = String(targetSha || "").trim();
    const currentHead = state.payload?.current || null;
    if (!sha) {
      pushToast("請先選擇要預覽回復的版本", "warn");
      return;
    }
    if (currentHead && sha === currentHead) {
      pushToast("此版本已是目前的 HEAD，無須回復", "warn");
      return;
    }
    state.toolbarVersion = sha;
    state.restorePreviewLoading = true;
    state.restorePreviewError = null;
    state.restoreError = null;
    draw();
    try {
      const targetUrl = new URLSearchParams();
      if (state.target) targetUrl.set("target", state.target);
      targetUrl.set("version", sha);

      const needHeadFetch = Boolean(currentHead && state.headGraphSha !== currentHead);
      const headParams = new URLSearchParams();
      if (state.target) headParams.set("target", state.target);

      const [targetRes, headRes] = await Promise.all([
        api.get(`/api/works/${workId}/workflow?${targetUrl.toString()}`),
        needHeadFetch ? api.get(`/api/works/${workId}/workflow?${headParams.toString()}`) : Promise.resolve(null),
      ]);
      if (!alive) return;
      if (headRes) {
        state.headGraph = headRes.graph || {};
        state.headGraphSha = headRes.current || null;
      }
      const headGraph = currentHead ? (state.headGraph || {}) : {};
      const targetGraph = targetRes.graph || {};
      const diff = diffWorkflowGraphs(headGraph, targetGraph);
      const historyList = targetRes.history || state.payload?.history || [];
      const targetReceipt = historyList.find((r) => r.sha256 === sha) || null;
      state.restorePreview = {
        targetSha: sha,
        headSha: currentHead,
        targetReceipt,
        diff,
        targetGraph,
      };
      pushToast(`已計算回復預覽（與目前 HEAD 共 ${diff.length} 項節點差異）`, "pass");
    } catch (err) {
      if (!alive) return;
      state.restorePreview = null;
      state.restorePreviewError = err.message || "無法載入回復預覽";
      pushToast(state.restorePreviewError, "fail");
    } finally {
      if (alive) {
        state.restorePreviewLoading = false;
        draw();
      }
    }
  }

  async function runRestore(targetSha) {
    const sha = String(targetSha || "").trim();
    const currentHead = state.payload?.current || null;
    if (!sha) {
      pushToast("請先選擇要回復的版本", "warn");
      return;
    }
    if (currentHead && sha === currentHead) {
      pushToast("此版本已是目前的 HEAD", "warn");
      return;
    }
    state.restoreLoading = true;
    state.restoringSha = sha;
    state.restoreError = null;
    draw();
    try {
      const body = { version: sha };
      const target = state.target || state.payload?.target;
      if (target) body.target = target;
      if (currentHead) body.head = currentHead;
      const res = await api.post(`/api/works/${workId}/workflow/restore`, body);
      if (!alive) return;
      const newHead = res.head || res.current || sha;
      state.lastRestored = res;
      state.lastSaved = null;
      state.restorePreview = null;
      state.restorePreviewError = null;
      state.restoreError = null;
      state.version = newHead;
      state.toolbarVersion = newHead;
      state.graphText = formatJson(res.workflow || {});
      state.headGraph = res.workflow || {};
      state.headGraphSha = newHead;
      pushToast(`已回復工作流至版本 ${shortHash(newHead, 12)}（新 HEAD）`, "pass");
      await loadWorkflow({ target: state.target, version: "" });
    } catch (err) {
      if (!alive) return;
      state.restoreError = err.message || "回復版本失敗";
      pushToast(state.restoreError, "fail");
    } finally {
      if (alive) {
        state.restoreLoading = false;
        state.restoringSha = null;
        draw();
      }
    }
  }

  async function loadRecipes({ showToastOnError = false } = {}) {
    state.recipesLoading = true;
    state.recipesError = null;
    draw();
    try {
      const res = await api.get(`/api/works/${workId}/workflow/recipes`);
      if (!alive) return;
      state.recipes = Array.isArray(res.recipes) ? res.recipes : [];
    } catch (err) {
      if (!alive) return;
      state.recipesError = err.message || "無法載入配方清單";
      if (showToastOnError) pushToast(state.recipesError, "fail");
    } finally {
      if (alive) {
        state.recipesLoading = false;
        draw();
      }
    }
  }

  function extractCurrentOperations() {
    const op = state.operation;
    if (op === "import") {
      throw new Error("整份匯入 (import) 不是節點操作清單，請改用單筆節點操作或批次操作清單 (batch) 後再另存為配方。");
    }
    const built = buildOperationPayload();
    if (op === "batch") {
      return built.operations;
    }
    const entry = { op: built.operation, id: built.node_id };
    if (op === "add" || op === "replace") {
      entry.class_type = built.class_type;
      if ("inputs" in built) entry.inputs = built.inputs;
    }
    if (op === "set" || op === "unset" || op === "connect") {
      entry.input = built.input;
    }
    if (op === "set") {
      entry.value = built.value;
    }
    if (op === "connect") {
      entry.source = built.source;
      entry.output = built.output;
    }
    return [entry];
  }

  function summarizeCurrentOperationSource() {
    const op = state.operation;
    if (op === "import") return "目前編輯器為「匯入整份工作流 (import)」，請切換至單筆操作或 batch 才可另存為配方。";
    if (op === "batch") {
      try {
        const parsed = JSON.parse(state.batchText.trim());
        if (Array.isArray(parsed)) return `目前操作來源：批次操作清單 (batch)，共 ${parsed.length} 筆操作。`;
      } catch {
        return "目前操作來源：批次操作清單 (batch)（JSON 尚待修正）。";
      }
      return "目前操作來源：批次操作清單 (batch)。";
    }
    return `目前操作來源：單筆操作 (${op})${state.nodeId.trim() ? ` · 節點 #${state.nodeId.trim()}` : ""}。`;
  }

  async function applyRecipe(recipeName) {
    const name = String(recipeName || "").trim();
    if (!name) return;
    state.recipeApplyingName = name;
    state.recipeApplyError = null;
    state.editorError = null;
    state.saveError = null;
    draw();
    try {
      const body = { name };
      const target = state.target || state.payload?.target;
      if (target) body.target = target;
      if (state.version) body.version = state.version;
      const res = await api.post(`/api/works/${workId}/workflow/recipe/apply`, body);
      if (!alive) return;
      const ops = Array.isArray(res.operations) ? res.operations : [];
      state.operation = "batch";
      state.batchText = formatJson(ops);
      state.previewResult = res;
      const saveBody = {
        target: res.target || target || "local",
        operation: "batch",
        operations: ops,
      };
      if (res.version) saveBody.version = res.version;
      state.previewPayload = saveBody;
      state.previewStale = false;
      if (res.validation?.valid) {
        pushToast(`已套用配方「${res.recipe || name}」預覽（尚未寫入），請按「儲存為不可變版本」落盤`, "pass");
      } else {
        pushToast(`配方「${res.recipe || name}」未通過目標相容性驗證，無法儲存`, "warn");
      }
    } catch (err) {
      if (!alive) return;
      state.recipeApplyError = err.message || `套用配方「${name}」預覽失敗`;
      pushToast(state.recipeApplyError, "fail");
    } finally {
      if (alive) {
        state.recipeApplyingName = null;
        draw();
      }
    }
  }

  async function saveCurrentAsRecipe() {
    state.recipeSaveError = null;
    state.lastSavedRecipe = null;
    const nameCheck = validateRecipeName(state.recipeName);
    if (!nameCheck.valid) {
      state.recipeSaveError = nameCheck.empty ? "請填寫配方名稱。" : nameCheck.message;
      pushToast(state.recipeSaveError, "warn");
      draw();
      return;
    }
    let operations;
    try {
      operations = extractCurrentOperations();
    } catch (err) {
      state.recipeSaveError = err.message || "目前操作清單無效";
      pushToast(state.recipeSaveError, "warn");
      draw();
      return;
    }
    const body = { name: nameCheck.name, operations };
    const byteLen = new TextEncoder().encode(JSON.stringify(body)).length;
    if (byteLen > MAX_WORKFLOW_BYTES) {
      state.recipeSaveError = `配方請求大小為 ${byteLen} bytes，已超過上限 ${MAX_WORKFLOW_BYTES} bytes。`;
      pushToast(state.recipeSaveError, "warn");
      draw();
      return;
    }
    state.recipeSaveLoading = true;
    draw();
    try {
      const res = await api.post(`/api/works/${workId}/workflow/recipe/save`, body);
      if (!alive) return;
      state.lastSavedRecipe = res.recipe || { name: nameCheck.name, operations };
      pushToast(`已儲存配方「${nameCheck.name}」`, "pass");
      await loadRecipes();
    } catch (err) {
      if (!alive) return;
      const rawMsg = err.message || "儲存配方失敗";
      if (/already exists with different operations|different operations/i.test(rawMsg)) {
        state.recipeSaveError = `同名配方「${nameCheck.name}」已存在但操作內容不同（不可覆蓋既有配方）。請改用新的配方名稱。（${rawMsg}）`;
      } else {
        state.recipeSaveError = rawMsg;
      }
      pushToast(state.recipeSaveError, "fail");
    } finally {
      if (alive) {
        state.recipeSaveLoading = false;
        draw();
      }
    }
  }

  function renderCatalogPanel() {
    const classIn = h("input", {
      type: "text",
      class: "mono",
      maxlength: "128",
      value: state.classQuery,
      placeholder: "輸入節點類型，例如 SaveImage / KSampler",
      onInput: (e) => { state.classQuery = e.target.value; },
    });
    const classesIn = h("input", {
      type: "text",
      class: "mono",
      value: state.classesFilter,
      placeholder: "選填：逗號分隔類型，例如 SaveImage,LoadImage",
      onInput: (e) => { state.classesFilter = e.target.value; },
    });

    let catalogBody = null;
    if (state.catalogClass) {
      if (!state.catalogData) {
        catalogBody = h("p", { class: "notice tone-warn" }, `目標目錄中找不到節點類型「${state.catalogClass}」。`);
      } else {
        const reqInputs = state.catalogData.input?.required || {};
        const optInputs = state.catalogData.input?.optional || {};
        const renderInputList = (title, obj) => {
          const rows = Object.entries(obj);
          if (!rows.length) return null;
          return h("div", { class: "stack-sm" },
            h("strong", { class: "dim" }, `${title} (${rows.length})`),
            h("div", { class: "stack-sm" },
              ...rows.map(([name, spec]) => h("div", { class: "history-item mono" },
                h("strong", null, name),
                h("span", { class: "dim" }, formatJson(spec))
              ))
            )
          );
        };
        catalogBody = h("div", { class: "stack-sm" },
          h("div", { class: "row-between" },
            h("strong", { class: "mono" }, state.catalogClass),
            h("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              onClick: () => {
                state.operation = "add";
                state.classType = state.catalogClass;
                markPreviewStale();
                draw();
              },
            }, "帶入新增節點")
          ),
          renderInputList("必填輸入 (required)", reqInputs),
          renderInputList("選填輸入 (optional)", optInputs),
          h("details", null,
            h("summary", null, "檢視完整 object_info JSON"),
            h("pre", { class: "code-well mono" }, formatJson(state.catalogData))
          )
        );
      }
    } else if (Array.isArray(state.catalogTypes)) {
      const typesHost = h("div", { class: "catalog-chips" });
      const countLabel = h("span", { class: "mono dim" }, `共 ${state.catalogTypes.length} 種節點類型`);

      function drawTypes() {
        clear(typesHost);
        const q = state.catalogFilter.trim().toLowerCase();
        const filtered = state.catalogTypes.filter((t) => !q || t.toLowerCase().includes(q));
        countLabel.textContent = `顯示 ${filtered.length} / ${state.catalogTypes.length} 種節點類型`;
        for (const name of filtered.slice(0, 120)) {
          typesHost.appendChild(h("button", {
            type: "button",
            class: "btn-secondary btn-sm mono",
            onClick: () => {
              state.classQuery = name;
              lookupCatalog({ mode: "class" });
            },
          }, name));
        }
        if (filtered.length > 120) {
          typesHost.appendChild(h("span", { class: "dim" }, `…其餘 ${filtered.length - 120} 項請以關鍵字縮小篩選`));
        }
      }
      drawTypes();

      catalogBody = h("div", { class: "stack-sm" },
        h("div", { class: "row-between" },
          countLabel,
          h("input", {
            type: "search",
            value: state.catalogFilter,
            placeholder: "篩選節點類型…",
            onInput: (e) => {
              state.catalogFilter = e.target.value;
              drawTypes();
            },
          })
        ),
        typesHost
      );
    }

    return h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null,
          h("h3", null, "ComfyUI 節點目錄查詢 (object_info)"),
          h("p", { class: "muted" }, "按需查詢目標環境支援的節點類型與輸入規格（載入工作流時不會自動探測目錄）。")
        ),
        pill(state.payload?.targets?.[state.target] || state.target || "local", "neutral")
      ),
      h("div", { class: "grid-2" },
        h("form", {
          class: "stack-sm",
          onSubmit: (e) => { e.preventDefault(); lookupCatalog({ mode: "class" }); },
        },
          h("label", null, "查詢單一節點類型 (class)", classIn),
          h("div", { class: "row-flex" },
            h("button", { type: "submit", class: "btn-secondary btn-sm", disabled: state.catalogLoading }, state.catalogLoading ? "查詢中…" : "查詢節點規格")
          )
        ),
        h("form", {
          class: "stack-sm",
          onSubmit: (e) => { e.preventDefault(); lookupCatalog({ mode: "catalog" }); },
        },
          h("label", null, "批次或完整目錄查詢 (catalog=1, classes)", classesIn),
          h("div", { class: "row-flex" },
            h("button", { type: "submit", class: "btn-secondary btn-sm", disabled: state.catalogLoading }, state.catalogLoading ? "讀取中…" : "載入目標目錄")
          )
        )
      ),
      state.catalogError ? h("p", { class: "notice tone-fail", role: "alert" }, state.catalogError) : null,
      catalogBody
    );
  }

  function renderGraphPanel(graph) {
    const nodeEntries = Object.entries(graph || {}).sort((a, b) => a[0].localeCompare(b[0], undefined, { numeric: true }));
    return h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("h3", null, `目前圖譜節點（${nodeEntries.length}）`),
        h("div", { class: "row-flex" },
          nodeEntries.length
            ? h("button", {
                type: "button",
                class: "btn-ghost btn-sm",
                onClick: () => {
                  state.operation = "import";
                  state.graphText = formatJson(graph);
                  markPreviewStale();
                  draw();
                },
              }, "載入至匯入編輯區")
            : null,
          nodeEntries.length
            ? h("button", {
                type: "button",
                class: "btn-ghost btn-sm",
                onClick: (e) => copyText(formatJson(graph), e.currentTarget),
              }, "複製工作流 JSON")
            : null
        )
      ),
      nodeEntries.length
        ? h("div", { class: "workflow-nodes" },
            ...nodeEntries.map(([nid, node]) => {
              const inputs = isPlainObject(node?.inputs) ? Object.entries(node.inputs) : [];
              return h("article", { class: "history-item stack-sm" },
                h("div", { class: "row-between" },
                  h("div", { class: "row-flex" },
                    pill(`#${nid}`, "active"),
                    h("strong", { class: "mono" }, node?.class_type || "未知類型")
                  ),
                  h("div", { class: "row-flex" },
                    h("button", {
                      type: "button",
                      class: "btn-ghost btn-sm",
                      onClick: () => {
                        state.operation = "set";
                        state.nodeId = nid;
                        if (inputs.length) {
                          state.inputName = inputs[0][0];
                          state.valueText = JSON.stringify(inputs[0][1]);
                        }
                        markPreviewStale();
                        draw();
                      },
                    }, "編輯輸入"),
                    h("button", {
                      type: "button",
                      class: "btn-ghost btn-sm",
                      onClick: () => {
                        state.operation = "replace";
                        state.nodeId = nid;
                        state.classType = node?.class_type || "";
                        state.inputsText = formatJson(node?.inputs || {});
                        markPreviewStale();
                        draw();
                      },
                    }, "取代"),
                    h("button", {
                      type: "button",
                      class: "btn-ghost btn-sm",
                      onClick: () => {
                        state.operation = "delete";
                        state.nodeId = nid;
                        markPreviewStale();
                        draw();
                      },
                    }, "刪除")
                  )
                ),
                inputs.length
                  ? h("div", { class: "wf-inputs mono" },
                      ...inputs.map(([k, v]) => h("div", { class: "row-between" },
                        h("span", { class: "dim" }, k),
                        h("code", null, summarizeInputValue(v))
                      ))
                    )
                  : h("span", { class: "dim" }, "無輸入參數")
              );
            })
          )
        : h("p", { class: "muted" }, "此作品目前尚無已儲存的 ComfyUI 工作流。請在右側使用「匯入整份工作流 (import)」或「新增節點 (add)」開始編輯。"),
      nodeEntries.length
        ? h("details", null,
            h("summary", null, "展開原始 API Workflow JSON"),
            h("pre", { class: "code-well mono" }, formatJson(graph))
          )
        : null
    );
  }

  function renderEditorPanel() {
    const opSel = h("select", {
      "aria-label": "工作流操作類型",
      onChange: (e) => {
        state.operation = e.target.value;
        state.editorError = null;
        markPreviewStale();
        draw();
      },
    });
    for (const op of ALL_OPERATIONS) {
      opSel.appendChild(h("option", { value: op.id, selected: op.id === state.operation }, op.label));
    }

    const op = state.operation;
    const fields = h("div", { class: "stack-sm" });
    valuePreviewRef = null;

    if (op === "import") {
      fields.appendChild(h("label", null, "API Workflow JSON（物件，鍵為節點 ID）",
        h("textarea", {
          rows: "10",
          class: "mono",
          value: state.graphText,
          placeholder: '{\n  "1": {\n    "class_type": "SaveImage",\n    "inputs": { "filename_prefix": "studio" }\n  }\n}',
          onInput: (e) => { state.graphText = e.target.value; markPreviewStale(); },
        })
      ));
    } else if (op === "batch") {
      fields.appendChild(h("label", null, "批次操作清單 JSON（陣列）",
        h("textarea", {
          rows: "8",
          class: "mono",
          value: state.batchText,
          onInput: (e) => { state.batchText = e.target.value; markPreviewStale(); },
        })
      ));
    } else {
      fields.appendChild(h("label", null, "節點 ID (node_id)",
        h("input", {
          type: "text",
          class: "mono",
          value: state.nodeId,
          placeholder: "例如 1",
          onInput: (e) => { state.nodeId = e.target.value; markPreviewStale(); },
        })
      ));

      if (op === "add" || op === "replace") {
        fields.appendChild(h("label", null, "節點類型 (class_type)",
          h("input", {
            type: "text",
            class: "mono",
            value: state.classType,
            placeholder: "例如 SaveImage",
            onInput: (e) => { state.classType = e.target.value; markPreviewStale(); },
          })
        ));
        fields.appendChild(h("label", null, "節點輸入 JSON 物件（選填，inputs）",
          h("textarea", {
            rows: "4",
            class: "mono",
            value: state.inputsText,
            placeholder: '{"filename_prefix": "studio"}',
            onInput: (e) => { state.inputsText = e.target.value; markPreviewStale(); },
          })
        ));
      }

      if (op === "set" || op === "unset" || op === "connect") {
        fields.appendChild(h("label", null, "輸入欄位名稱 (input)",
          h("input", {
            type: "text",
            class: "mono",
            value: state.inputName,
            placeholder: "例如 filename_prefix / steps / model",
            onInput: (e) => { state.inputName = e.target.value; markPreviewStale(); },
          })
        ));
      }

      if (op === "set") {
        valuePreviewRef = h("span", { class: "dim mono" });
        fields.appendChild(h("label", null, "JSON 型別值 (value，送出前執行 JSON.parse)",
          h("input", {
            type: "text",
            class: "mono",
            value: state.valueText,
            placeholder: '例如 "studio"、20、0.75、true 或 ["1", 0]',
            onInput: (e) => {
              state.valueText = e.target.value;
              markPreviewStale();
              updateValueTypePreview();
            },
          })
        ));
        fields.appendChild(valuePreviewRef);
        updateValueTypePreview();
      }

      if (op === "connect") {
        fields.appendChild(h("div", { class: "grid-2" },
          h("label", null, "來源節點 ID (source)",
            h("input", {
              type: "text",
              class: "mono",
              value: state.sourceNode,
              placeholder: "例如 1",
              onInput: (e) => { state.sourceNode = e.target.value; markPreviewStale(); },
            })
          ),
          h("label", null, "來源輸出序號 (output)",
            h("input", {
              type: "number",
              min: "0",
              step: "1",
              value: state.outputIndex,
              onInput: (e) => { state.outputIndex = e.target.value; markPreviewStale(); },
            })
          )
        ));
      }
    }

    const canSave = Boolean(
      state.previewResult &&
      !state.previewStale &&
      state.previewResult.validation?.valid &&
      !state.saveLoading &&
      !state.previewLoading
    );

    saveBtnRef = h("button", {
      type: "button",
      class: "btn-primary",
      disabled: !canSave,
      onClick: runSave,
    }, state.saveLoading ? "儲存中…" : "儲存為不可變版本");

    staleHintRef = h("p", { class: "notice tone-warn", hidden: !state.previewStale },
      "編輯內容已變更，請重新點擊「預覽與驗證」後才可儲存。"
    );

    // Preview validation & diff rendering
    let previewSection = null;
    if (state.previewResult) {
      const pr = state.previewResult;
      const val = pr.validation || { valid: false, unsupported: [], errors: [] };
      const diffRows = pr.diff || [];

      const validationBox = val.valid
        ? h("div", { class: "notice tone-pass" }, "● 通過目標相容性驗證（0 不支援節點、0 驗證錯誤），現在可以儲存版本。")
        : h("div", { class: "notice tone-fail stack-sm", role: "alert" },
            h("strong", null, "✕ 未通過目標相容性驗證（已停用儲存）"),
            (val.unsupported || []).length
              ? h("div", { class: "stack-sm" },
                  h("span", null, `不支援的節點類型 (${val.unsupported.length})：`),
                  h("div", { class: "row-flex" }, ...val.unsupported.map((u) => pill(`unsupported · ${u}`, "fail")))
                )
              : null,
            (val.errors || []).length
              ? h("ul", { class: "stack-sm" }, ...val.errors.map((errMsg) => h("li", { class: "mono" }, errMsg)))
              : null
          );

      const diffBox = renderDiffRows(diffRows, "此操作沒有產生節點差異。");

      previewSection = h("div", { class: "stack-sm preview-box" },
        h("div", { class: "row-between" },
          h("div", { class: "row-flex" },
            h("h4", null, "預覽驗證與節點差異"),
            pr.recipe ? pill(`配方預覽 · ${pr.recipe}`, "active") : null
          ),
          pill(val.valid ? "VALID · 可儲存" : "INVALID · 禁止儲存", val.valid ? "pass" : "fail")
        ),
        pr.recipe
          ? h("p", { class: "notice tone-lock" }, `此預覽來自配方「${pr.recipe}」（唯讀預覽，尚未寫入 HEAD）；確認差異無誤後請按上方「儲存為不可變版本」。`)
          : null,
        validationBox,
        h("strong", { class: "dim" }, `節點差異（${diffRows.length}）`),
        diffBox,
        h("details", null,
          h("summary", null, "檢視預覽後的完整工作流 JSON"),
          h("pre", { class: "code-well mono" }, formatJson(pr.workflow))
        )
      );
    }

    const headChangedError = state.saveError && state.saveError.includes("目前版本已變更");

    return h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null,
          h("h3", null, "工作流編輯與預覽驗證"),
          h("p", { class: "muted" }, "所有修改須先經 /workflow/preview 驗證相容性與節點差異，通過後才開放儲存。")
        ),
        pill("先預覽再儲存", "active")
      ),
      h("label", null, "操作類型", opSel),
      fields,
      state.editorError ? h("p", { class: "notice tone-fail", role: "alert" }, state.editorError) : null,
      state.saveError
        ? h("div", { class: "notice tone-fail stack-sm", role: "alert" },
            h("strong", null, `✕ 儲存失敗：${state.saveError}`),
            headChangedError
              ? h("div", { class: "row-flex" },
                  h("button", {
                    type: "button",
                    class: "btn-secondary btn-sm",
                    onClick: () => loadWorkflow({ target: state.target, version: "", showToast: true }),
                  }, "重新載入最新 HEAD")
                )
              : null
          )
        : null,
      staleHintRef,
      h("div", { class: "row-flex" },
        h("button", {
          type: "button",
          class: "btn-secondary",
          disabled: state.previewLoading || state.saveLoading,
          onClick: runPreview,
        }, state.previewLoading ? "預覽驗證中…" : "預覽與驗證"),
        saveBtnRef
      ),
      previewSection
    );
  }

  function renderRecipesPanel() {
    const recipes = state.recipes || [];
    const okCount = recipes.filter((r) => r.integrity === "OK").length;
    const failedCount = recipes.length - okCount;
    const applyCatalogOffline = Boolean(state.recipeApplyError && isCatalogUnavailableError(state.recipeApplyError));

    recipeNameHintRef = h("span", { class: "dim mono" });
    const nameIn = h("input", {
      type: "text",
      class: "mono",
      maxlength: "64",
      value: state.recipeName,
      placeholder: "例如 fix-sampler_seed（小寫英數、-、_，≤64）",
      onInput: (e) => {
        state.recipeName = e.target.value;
        state.recipeSaveError = null;
        updateRecipeNameHint();
      },
    });
    updateRecipeNameHint();

    const listEl = recipes.length
      ? h("div", { class: "stack-sm recipe-list" },
          ...recipes.map((rec) => {
            const isOk = rec.integrity === "OK";
            const isApplying = state.recipeApplyingName === rec.name;
            const opLabel = typeof rec.operations === "number" ? `${rec.operations} 筆操作` : "操作數無法解析";
            return h("article", { class: `recipe-item stack-sm${isOk ? "" : " is-failed"}` },
              h("div", { class: "row-between" },
                h("div", { class: "row-flex" },
                  h("strong", { class: "mono" }, rec.name),
                  isOk ? pill("OK · 完整", "pass") : pill("FAILED · 完整性失敗", "fail")
                ),
                h("div", { class: "row-flex" },
                  rec.sha256
                    ? h("button", {
                        type: "button",
                        class: "btn-ghost btn-sm mono",
                        onClick: (e) => copyText(rec.sha256, e.currentTarget),
                      }, `SHA ${shortHash(rec.sha256, 10)}`)
                    : null,
                  h("button", {
                    type: "button",
                    class: isOk ? "btn-secondary btn-sm" : "btn-danger btn-sm",
                    disabled: !isOk || Boolean(state.recipeApplyingName) || state.saveLoading || state.previewLoading,
                    onClick: () => { if (isOk) applyRecipe(rec.name); },
                  }, !isOk ? "不可套用" : (isApplying ? "套用預覽中…" : "套用"))
                )
              ),
              h("div", { class: "row-flex mono dim" },
                h("span", null, opLabel),
                rec.sha256 ? h("span", null, `sha256: ${shortHash(rec.sha256, 16)}`) : h("span", null, "sha256: 缺失")
              ),
              !isOk
                ? h("p", { class: "tone-fail-text" }, "此配方檔案損毀、SHA-256 校驗不符或名稱違規，已停用套用按鈕以防止寫入異常操作。")
                : null
            );
          })
        )
      : h("p", { class: "muted" }, state.recipesLoading ? "載入配方清單中…" : "尚無已儲存的工作流配方。可在右側將目前操作另存為可重用配方。");

    return h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null,
          h("h3", null, `配方（Recipes，${recipes.length}）`),
          h("p", { class: "muted" }, "重用已驗證的節點操作序列。「套用」僅產生預覽不寫入，確認後再按編輯器的「儲存為不可變版本」。")
        ),
        h("div", { class: "row-flex" },
          pill(`${okCount} 筆有效`, okCount ? "pass" : "neutral"),
          failedCount ? pill(`${failedCount} 筆損毀 (FAILED)`, "fail") : null,
          h("button", {
            type: "button",
            class: "btn-secondary btn-sm",
            disabled: state.recipesLoading,
            onClick: () => loadRecipes({ showToastOnError: true }),
          }, state.recipesLoading ? "重新整理中…" : "重新整理配方")
        )
      ),
      state.recipesError ? h("p", { class: "notice tone-fail", role: "alert" }, `✕ 讀取配方清單失敗：${state.recipesError}`) : null,
      state.recipeApplyError
        ? h("div", { class: "notice tone-fail stack-sm", role: "alert" },
            h("strong", null, `✕ 套用配方預覽失敗：${state.recipeApplyError}`),
            applyCatalogOffline
              ? h("p", { class: "dim" }, "提示：此錯誤為目標 ComfyUI 節點目錄不可用（非配方檔損毀）。請確認 ComfyUI 服務已啟動或切換驗證目標後重試。")
              : null
          )
        : null,
      h("div", { class: "grid-2" },
        h("div", { class: "stack-sm" },
          h("strong", { class: "dim" }, "已儲存配方清單"),
          listEl
        ),
        h("form", {
          class: "stack-sm recipe-save-box",
          onSubmit: (e) => {
            e.preventDefault();
            saveCurrentAsRecipe();
          },
        },
          h("strong", null, "另存為配方"),
          h("p", { class: "muted" }, summarizeCurrentOperationSource()),
          h("label", null, "配方名稱（小寫英數、-、_，≤64 字元）", nameIn),
          recipeNameHintRef,
          state.recipeSaveError
            ? h("p", { class: "notice tone-fail", role: "alert" }, `✕ ${state.recipeSaveError}`)
            : null,
          state.lastSavedRecipe
            ? h("p", { class: "notice tone-pass" },
                `已儲存配方「${state.lastSavedRecipe.name}」` +
                (state.lastSavedRecipe.sha256 ? `（SHA ${shortHash(state.lastSavedRecipe.sha256, 12)}）` : "")
              )
            : null,
          h("div", { class: "row-flex" },
            h("button", {
              type: "submit",
              class: "btn-secondary",
              disabled: state.recipeSaveLoading || state.operation === "import",
            }, state.recipeSaveLoading ? "儲存配方中…" : "另存為配方")
          )
        )
      )
    );
  }

  function renderRestorePreviewBox() {
    if (!state.restorePreview && !state.restorePreviewError) return null;
    if (state.restorePreviewError) {
      return h("div", { class: "notice tone-fail stack-sm", role: "alert" },
        h("strong", null, `✕ 預覽回復失敗：${state.restorePreviewError}`)
      );
    }
    const rp = state.restorePreview;
    const isRestoring = state.restoreLoading && state.restoringSha === rp.targetSha;
    return h("div", { class: "restore-preview-box stack-sm" },
      h("div", { class: "row-between" },
        h("div", { class: "row-flex" },
          h("strong", null, "預覽回復差異（與目前 HEAD 比較）"),
          pill(`${rp.diff.length} 項節點變更`, rp.diff.length ? "warn" : "pass")
        ),
        h("span", { class: "mono dim" },
          `${rp.headSha ? `HEAD ${shortHash(rp.headSha, 12)}` : "無 HEAD"} → 目標 ${shortHash(rp.targetSha, 12)}`
        )
      ),
      rp.targetReceipt
        ? h("div", { class: "row-flex mono dim" },
            h("span", null, `目標建立時間：${fmtTime(rp.targetReceipt.at)}`),
            rp.targetReceipt.parent ? h("span", null, `parent ${shortHash(rp.targetReceipt.parent, 12)}`) : h("span", null, "初始版本")
          )
        : null,
      renderDiffRows(rp.diff, "此版本與目前 HEAD 的節點內容完全相同。"),
      h("div", { class: "row-flex" },
        h("button", {
          type: "button",
          class: "btn-primary btn-sm",
          disabled: state.restoreLoading || state.loading,
          onClick: () => runRestore(rp.targetSha),
        }, isRestoring ? "回復中…" : "確認回復此版本"),
        h("button", {
          type: "button",
          class: "btn-secondary btn-sm",
          disabled: state.loading,
          onClick: () => loadWorkflow({ target: state.target, version: rp.targetSha, showToast: true }),
        }, "檢視目標版本圖譜"),
        h("button", {
          type: "button",
          class: "btn-ghost btn-sm",
          onClick: () => { state.restorePreview = null; state.restorePreviewError = null; draw(); },
        }, "關閉預覽")
      )
    );
  }

  function renderHistoryPanel(history, currentHead, activeVersion) {
    return h("section", { class: "panel stack-sm" },
      h("div", { class: "row-between" },
        h("h3", null, `版本歷史（${(history || []).length}）`),
        currentHead ? pill(`HEAD ${shortHash(currentHead, 12)}`, "pass") : pill("尚無 HEAD", "missing")
      ),
      (history || []).length
        ? h("div", { class: "stack-sm" },
            ...history.map((row) => {
              const isHead = row.sha256 === currentHead;
              const isViewing = row.sha256 === activeVersion;
              const isPreviewing = state.restorePreview?.targetSha === row.sha256;
              const isJustRestoredHead = isHead && state.lastRestored?.head === row.sha256;
              const isRestoringRow = state.restoreLoading && state.restoringSha === row.sha256;
              const diffCount = Array.isArray(row.diff) ? row.diff.length : 0;
              const opCount = Array.isArray(row.operations) ? row.operations.length : 0;
              const cardClasses = [
                "history-item",
                isViewing ? "selected-card" : "",
                isHead ? "is-head-card" : "",
                isPreviewing ? "is-restore-preview" : "",
              ].filter(Boolean).join(" ");
              return h("div", { class: cardClasses },
                h("div", { class: "row-between" },
                  h("div", { class: "row-flex" },
                    h("code", { class: "mono" }, shortHash(row.sha256, 16)),
                    isJustRestoredHead ? pill("新 HEAD · 已回復", "pass") : (isHead ? pill("HEAD", "pass") : null),
                    isViewing && !isHead ? pill("檢視中", "active") : null,
                    isPreviewing ? pill("預覽回復中", "warn") : null
                  ),
                  h("div", { class: "row-flex" },
                    h("span", { class: "mono dim" }, fmtTime(row.at)),
                    h("button", {
                      type: "button",
                      class: "btn-ghost btn-sm",
                      onClick: (e) => copyText(row.sha256, e.currentTarget),
                    }, "複製 SHA"),
                    !isViewing
                      ? h("button", {
                          type: "button",
                          class: "btn-secondary btn-sm",
                          disabled: state.loading,
                          onClick: () => loadWorkflow({ target: state.target, version: row.sha256, showToast: true }),
                        }, "檢視此版本")
                      : null,
                    !isHead
                      ? h("button", {
                          type: "button",
                          class: "btn-secondary btn-sm",
                          disabled: state.restorePreviewLoading || state.restoreLoading,
                          onClick: () => previewRestore(row.sha256),
                        }, "預覽回復")
                      : null,
                    !isHead
                      ? h("button", {
                          type: "button",
                          class: "btn-primary btn-sm",
                          disabled: state.restoreLoading || state.loading,
                          onClick: () => runRestore(row.sha256),
                        }, isRestoringRow ? "回復中…" : "回復")
                      : null
                  )
                ),
                h("div", { class: "row-flex mono dim" },
                  h("span", null, row.parent ? `parent ${shortHash(row.parent, 12)}` : "初始版本"),
                  h("span", null, `${diffCount} 項節點變更`),
                  opCount ? h("span", null, `${opCount} 筆操作紀錄`) : h("span", null, "整份匯入")
                )
              );
            })
          )
        : h("p", { class: "muted" }, "尚無已儲存的工作流版本紀錄。")
    );
  }

  function draw() {
    clear(container);
    const wrap = h("div", { class: "page-wrap" });
    const payload = state.payload;
    const targets = payload?.targets || { local: "本機 ComfyUI", "comfy-cloud": "Comfy Cloud" };
    const currentHead = payload?.current || null;
    const activeVersion = payload?.version || null;
    const viewingOlder = Boolean(activeVersion && currentHead && activeVersion !== currentHead);

    const targetSel = h("select", {
      "aria-label": "ComfyUI 驗證目標",
      onChange: (e) => {
        state.target = e.target.value;
        state.catalogClass = null;
        state.catalogData = null;
        state.catalogTypes = null;
        loadWorkflow({ target: state.target, version: state.version, showToast: true });
      },
    });
    for (const [k, label] of Object.entries(targets)) {
      targetSel.appendChild(h("option", { value: k, selected: k === (state.target || payload?.target) }, `${label} (${k})`));
    }

    const historyList = payload?.history || [];
    const selectedToolbarSha = state.toolbarVersion || activeVersion || currentHead || "";
    const toolbarCanRestore = Boolean(selectedToolbarSha && selectedToolbarSha !== currentHead);
    const versionSel = h("select", {
      class: "mono wf-version-select",
      "aria-label": "版本下拉選單",
      disabled: !historyList.length || state.loading,
      onChange: (e) => {
        state.toolbarVersion = e.target.value;
        draw();
      },
    });
    if (!historyList.length) {
      versionSel.appendChild(h("option", { value: "" }, "尚無已儲存版本"));
    } else {
      for (const row of historyList) {
        versionSel.appendChild(h("option", {
          value: row.sha256,
          selected: row.sha256 === selectedToolbarSha,
        }, summarizeVersionOption(row, currentHead)));
      }
    }

    const restoreHeadChanged = Boolean(state.restoreError && state.restoreError.includes("目前版本已變更"));
    const restoreCatalogOffline = Boolean(state.restoreError && isCatalogUnavailableError(state.restoreError));

    // 1. Header Bar & Version Toolbar
    wrap.appendChild(h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null,
          h("h2", null, "ComfyUI 節點工作流編輯器"),
          h("p", { class: "muted" }, "編輯、驗證並版本化作品的 ComfyUI API Workflow JSON，所有版本均以內容雜湊留存收據。")
        ),
        h("div", { class: "row-flex" },
          h("label", null, "驗證目標", targetSel),
          h("button", {
            type: "button",
            class: "btn-secondary",
            disabled: state.loading,
            onClick: () => loadWorkflow({ target: state.target, version: "", showToast: true }),
          }, state.loading ? "載入中…" : "重載最新 HEAD")
        )
      ),
      h("div", { class: "row-flex" },
        currentHead ? pill(`HEAD · ${shortHash(currentHead, 12)}`, "pass") : pill("尚無已儲存版本", "missing"),
        activeVersion ? pill(`檢視版本 · ${shortHash(activeVersion, 12)}`, viewingOlder ? "warn" : "neutral") : null,
        pill(`版本歷史 · ${historyList.length} 筆`, "neutral"),
        pill(`儲存上限 ${Math.round(MAX_WORKFLOW_BYTES / 1024)} KiB`, "neutral")
      ),
      h("div", { class: "wf-version-toolbar stack-sm" },
        h("div", { class: "row-between" },
          h("label", { class: "wf-version-label" }, "版本（工具列快速檢視、預覽回復與一鍵回復）", versionSel),
          h("div", { class: "row-flex" },
            h("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              disabled: !selectedToolbarSha || selectedToolbarSha === activeVersion || state.loading,
              onClick: () => loadWorkflow({ target: state.target, version: selectedToolbarSha, showToast: true }),
            }, "檢視此版本"),
            h("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              disabled: !toolbarCanRestore || state.restorePreviewLoading || state.restoreLoading,
              onClick: () => previewRestore(selectedToolbarSha),
            }, state.restorePreviewLoading ? "計算差異中…" : "預覽回復"),
            h("button", {
              type: "button",
              class: "btn-primary btn-sm",
              disabled: !toolbarCanRestore || state.restoreLoading || state.loading,
              onClick: () => runRestore(selectedToolbarSha),
            }, state.restoreLoading ? "回復中…" : "回復")
          )
        ),
        renderRestorePreviewBox()
      ),
      state.restoreError
        ? h("div", { class: "notice tone-fail stack-sm", role: "alert" },
            h("strong", null, `✕ 回復版本失敗：${state.restoreError}`),
            restoreHeadChanged
              ? h("div", { class: "row-flex" },
                  h("span", { class: "dim" }, "偵測到 HEAD 競態變更，請重新載入最新狀態後再決定是否回復。"),
                  h("button", {
                    type: "button",
                    class: "btn-secondary btn-sm",
                    onClick: () => loadWorkflow({ target: state.target, version: "", showToast: true }),
                  }, "重新載入最新 HEAD")
                )
              : null,
            restoreCatalogOffline
              ? h("p", { class: "dim" }, "提示：此錯誤為目標 ComfyUI 節點目錄不可用（非工作流圖檔損毀）。請確認本機 ComfyUI 服務已啟動，或切換驗證目標後再試。")
              : null
          )
        : null,
      state.lastRestored
        ? h("p", { class: "notice tone-pass" },
            `已將 HEAD 回復至版本 ${shortHash(state.lastRestored.head || state.lastRestored.current, 16)}` +
            (state.lastRestored.parent ? `（原 HEAD：${shortHash(state.lastRestored.parent, 12)}，既有歷史均完整保留）` : "（既有歷史均完整保留）")
          )
        : null,
      viewingOlder
        ? h("div", { class: "notice tone-warn row-between" },
            h("span", null, `目前正檢視歷史版本 ${shortHash(activeVersion, 12)}（非最新 HEAD ${shortHash(currentHead, 12)}），直接儲存會因 HEAD 不一致被拒。`),
            h("div", { class: "row-flex" },
              h("button", {
                type: "button",
                class: "btn-secondary btn-sm",
                disabled: state.restorePreviewLoading || state.restoreLoading,
                onClick: () => previewRestore(activeVersion),
              }, "預覽回復差異"),
              h("button", {
                type: "button",
                class: "btn-primary btn-sm",
                disabled: state.restoreLoading || state.loading,
                onClick: () => runRestore(activeVersion),
              }, state.restoreLoading ? "回復中…" : "回復到此版本"),
              h("button", {
                type: "button",
                class: "btn-secondary btn-sm",
                onClick: () => loadWorkflow({ target: state.target, version: "", showToast: true }),
              }, "切回最新 HEAD")
            )
          )
        : null,
      state.lastSaved
        ? h("p", { class: "notice tone-pass" }, `已儲存版本 ${shortHash(state.lastSaved.sha256, 16)} 並更新為目前 HEAD。`)
        : null,
      state.error ? h("p", { class: "notice tone-fail", role: "alert" }, state.error) : null
    ));

    // 2. Catalog Lookup
    wrap.appendChild(renderCatalogPanel());

    // 3. Graph & Editor Split
    wrap.appendChild(h("div", { class: "theater-split" },
      renderGraphPanel(payload?.graph || {}),
      renderEditorPanel()
    ));

    // 4. Recipes Panel
    wrap.appendChild(renderRecipesPanel());

    // 5. Version History
    wrap.appendChild(renderHistoryPanel(payload?.history || [], currentHead, activeVersion));

    container.appendChild(wrap);
  }

  draw();
  loadWorkflow();
  loadRecipes();

  return () => {
    alive = false;
  };
}
