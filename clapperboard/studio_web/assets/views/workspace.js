/** 5-Stage Filmmaker Workspace Shell (Direct -> Review -> Render -> Assemble -> Deliver). */
import { api } from "../lib/api.js";
import { clear, copyText, fmtDuration, h, pill, shortHash } from "../lib/dom.js";
import { pushToast, setPoller, stopPoller } from "../lib/state.js";
import { renderStageAssemble } from "./stage_assemble.js";
import { renderStageDeliver } from "./stage_deliver.js";
import { renderStageDirect } from "./stage_direct.js";
import { renderStageRender } from "./stage_render.js";
import { renderStageReview } from "./stage_review.js";
import { renderStageTheater } from "./stage_theater.js";
import { renderStageWorkflow } from "./stage_workflow.js";

const STAGE_RENDERERS = {
  direct: renderStageDirect,
  review: renderStageReview,
  render: renderStageRender,
  assemble: renderStageAssemble,
  deliver: renderStageDeliver,
  theater: renderStageTheater,
  workflow: renderStageWorkflow,
};

const WORKSPACE_TOOLS = [
  { id: "theater", label: "劇場索引" },
  { id: "workflow", label: "ComfyUI 工作流" },
];

function chooseSmartStage(data) {
  const job = data.job;
  if (job && job.state === "running") {
    if (job.stage === "pilot") return "review";
    if (job.stage === "deliver") return "deliver";
    if (STAGE_RENDERERS[job.stage]) return job.stage;
  }
  const hasPendingAcceptance = (data.deliveries || []).some(
    (d) => d.state === "COMPLETED" && d.acceptance?.status === "PENDING"
  );
  if (hasPendingAcceptance) return "deliver";
  if (data.render_status && ["RUNNING", "QUEUED"].includes(data.render_status.state)) return "render";
  if (data.assembly?.ready) return "assemble";
  if ((data.shots || []).length > 0 || (data.takes || []).length > 0) return "review";
  return "direct";
}

export async function renderWorkspace(container, { workId, stage, navigate, onWorkLoaded }) {
  const initialSearch = new URL(window.location.href).searchParams;
  const queryState = {
    take: initialSearch.has("take") ? initialSearch.get("take") : null,
    compare: initialSearch.has("compare") ? initialSearch.get("compare") : null,
    selectedShot: null,
    viewMode: null,
    inspectorTab: "decision",
    deliveryId: null,
  };

  let data = null;
  let activeStage = stage && STAGE_RENDERERS[stage] ? stage : null;
  let stageKeyHandler = null;
  let stageCleanup = null;
  let recoveredTakeNotice = null;

  function stageUrl(id) {
    return id === "theater" || id === "workflow"
      ? `/work/${workId}?view=${id}`
      : `/work/${workId}/${id}`;
  }

  function cleanupStage() {
    if (typeof stageCleanup === "function") {
      stageCleanup();
      stageCleanup = null;
    }
  }

  function setQueryState(patch) {
    Object.assign(queryState, patch);
    if ("take" in patch || "compare" in patch) {
      recoveredTakeNotice = null;
    }
  }

  function clearTakeParamsFromUrl() {
    const u = new URL(window.location.href);
    let changed = false;
    for (const key of ["take", "compare"]) {
      if (u.searchParams.has(key)) {
        u.searchParams.delete(key);
        changed = true;
      }
    }
    if (changed) {
      const qs = u.searchParams.toString();
      window.history.replaceState(null, "", u.pathname + (qs ? `?${qs}` : ""));
    }
  }

  function buildQuery() {
    const p = new URLSearchParams();
    if (queryState.take !== null && queryState.take !== "") p.set("take", queryState.take);
    if (queryState.compare !== null && queryState.compare !== "") p.set("compare", queryState.compare);
    const qs = p.toString();
    return qs ? `?${qs}` : "";
  }

  async function fetchWorkspace() {
    const hadTakeQuery = Boolean(
      (queryState.take !== null && queryState.take !== "") ||
      (queryState.compare !== null && queryState.compare !== "")
    );
    try {
      data = await api.get(`/api/works/${workId}${buildQuery()}`);
    } catch (err) {
      if (err?.status === 400 && hadTakeQuery) {
        const badTake = queryState.take || queryState.compare;
        recoveredTakeNotice = `指定的 take 參數無效（${badTake}：${err.message}），已自動清除參數並重新載入目前有效版本。`;
        queryState.take = null;
        queryState.compare = null;
        clearTakeParamsFromUrl();
        data = await api.get(`/api/works/${workId}`);
        pushToast("偵測到無效 take 參數，已清除並重取有效版本", "warn", 6000);
      } else {
        throw err;
      }
    }
    if (!activeStage) {
      activeStage = chooseSmartStage(data);
    }
    onWorkLoaded(data);
  }

  function shouldPoll() {
    const jobRunning = data?.job?.state === "running";
    const renderRunning = data?.render_status && ["RUNNING", "QUEUED"].includes(data.render_status.state);
    return Boolean(jobRunning || renderRunning);
  }

  function syncPolling() {
    if (!shouldPoll()) {
      stopPoller();
      return;
    }
    setPoller(async () => {
      const status = await api.get(`/api/works/${workId}/status${queryState.take ? `?take=${encodeURIComponent(queryState.take)}` : ""}`);
      const wasRunning = data?.job?.state === "running" || ["RUNNING", "QUEUED"].includes(data?.render_status?.state);
      const nowJobRunning = status.job?.state === "running";
      const nowRenderRunning = status.render_status && ["RUNNING", "QUEUED"].includes(status.render_status.state);
      if (wasRunning && !nowJobRunning && !nowRenderRunning) {
        await fetchWorkspace();
        if (status.job?.state === "done" && status.job?.receipt_id && status.job?.stage === "deliver") {
          activeStage = "deliver";
          queryState.deliveryId = status.job.receipt_id;
          pushToast("成片 MP4 與收據已交付！", "pass");
        } else if (status.job?.state === "done" && (status.job?.result?.status === "FALLBACK" || (status.job?.stage === "direct" && data?.director?.result === "FALLBACK"))) {
          const fbErr = status.job?.result?.fallback?.error || data?.director?.fallback?.error || "請檢查導演收據";
          pushToast(`AI 導演已降級至模板（FALLBACK）：${fbErr}`, "fail", 8000);
        } else if (status.job?.state === "error") {
          pushToast(status.job.error || "製片步驟發生錯誤", "fail");
        } else {
          pushToast("背景作業已完成", "pass");
        }
        draw();
        return false;
      }
      data.job = status.job;
      data.render_status = status.render_status;
      drawJobBanner();
      return true;
    }, 2000);
  }

  let bannerHost = null;

  function drawJobBanner() {
    if (!bannerHost) return;
    clear(bannerHost);
    const job = data?.job;
    const rs = data?.render_status;
    if (job && job.state === "running") {
      const frames = job.frames || rs?.progress?.frames;
      const frameTxt = frames ? ` · ${frames[0]} / ${frames[1]} 幀` : "";
      bannerHost.appendChild(h("div", { class: "job-banner", role: "status" },
        h("span", null, `● 執行中：${job.stage}${job.take ? ` (${job.take})` : ""}${frameTxt}${job.queued ? " · 等待共用 GPU 佇列" : ""}`),
        h("span", { class: "mono dim" }, "自動同步狀態中…")
      ));
    } else if (rs && ["RUNNING", "QUEUED"].includes(rs.state)) {
      const frames = rs.progress?.frames;
      bannerHost.appendChild(h("div", { class: "job-banner", role: "status" },
        h("span", null, `● ${rs.state === "QUEUED" ? "GPU 佇列排隊中" : "Blender 渲染中"}${frames ? ` · ${frames[0]} / ${frames[1]} 幀` : ""}`),
        h("button", { type: "button", class: "btn-secondary btn-sm", onClick: () => navigate(`/work/${workId}/render`) }, "檢視渲染控制台")
      ));
    } else if (job && job.state === "error") {
      bannerHost.appendChild(h("div", { class: "job-banner", style: { background: "var(--status-fail-bg)", borderColor: "var(--status-fail)" } },
        h("span", null, `✕ 上次作業錯誤 (${job.stage})：${job.error}`),
        h("button", { type: "button", class: "btn-ghost btn-sm", onClick: () => navigate("/settings/deps") }, "檢查環境")
      ));
    }
  }

  const onWorkspaceKey = (e) => {
    if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.altKey || e.metaKey) return;
    if (e.target.closest("input,textarea,select,[contenteditable],audio,video")) return;
    if (document.getElementById("studio-modal-root")?.childElementCount) return;
    if (["1", "2", "3", "4", "5", "6", "7"].includes(e.key)) {
      const idx = Number(e.key) - 1;
      const stageIds = ["direct", "review", "render", "assemble", "deliver", "theater", "workflow"];
      if (stageIds[idx]) {
        e.preventDefault();
        activeStage = stageIds[idx];
        window.history.replaceState(null, "", stageUrl(activeStage));
        draw();
      }
      return;
    }
    if (stageKeyHandler) stageKeyHandler(e);
  };

  function draw() {
    cleanupStage();
    clear(container);
    stageKeyHandler = null;
    if (!data) return;

    const locked = data.spec.locked;
    const isDirectorFallback = Boolean(
      data.director?.result === "FALLBACK" ||
      (data.job?.stage === "direct" && data.job?.state === "done" && data.job?.result?.status === "FALLBACK")
    );
    const toolsNav = h("nav", { class: "tool-tabs", "aria-label": "進階工作視圖" },
      ...WORKSPACE_TOOLS.map((tool) => h("button", {
        type: "button",
        class: `tool-tab-btn${activeStage === tool.id ? " active" : ""}`,
        onClick: () => {
          activeStage = tool.id;
          window.history.replaceState(null, "", stageUrl(tool.id));
          draw();
        },
      }, tool.label))
    );
    const pipeBar = h("div", { class: "pipeline-bar" },
      h("nav", { class: "stepper", "aria-label": "製片五階段" },
        ...(data.pipeline || []).map((st) => {
          const fallbackStage = st.id === "direct" && isDirectorFallback;
          return h("button", {
            type: "button",
            class: `step-btn${activeStage === st.id ? " active" : ""}${fallbackStage ? " is-fallback" : ""}`,
            onClick: () => {
              activeStage = st.id;
              window.history.replaceState(null, "", stageUrl(st.id));
              draw();
            },
          },
          h("span", { class: `step-dot ${fallbackStage ? "fail" : st.status}` }),
          h("span", { class: "step-num" }, st.index),
          h("strong", null, st.label),
          h("span", { class: fallbackStage ? "tone-fail-text" : "dim" }, fallbackStage ? "降級模板 · FALLBACK" : st.summary));
        })
      ),
      h("div", { class: "row-flex" },
        toolsNav,
        pill(`${locked.width}×${locked.height}`, "neutral"),
        pill(`${locked.fps} fps`, "neutral"),
        pill(fmtDuration(data.spec.duration_seconds), "neutral")
      )
    );

    bannerHost = h("div");
    drawJobBanner();

    let fallbackBanner = null;
    if (isDirectorFallback) {
      const fb = data.director?.fallback || data.job?.result?.fallback || null;
      const receipt = data.director?.receipt || null;
      const errText = fb?.error
        ? `降級原因：${fb.error}${fb.endpoint ? `（端點：${fb.endpoint}）` : ""}`
        : "導演收據未通過 SHA-256 驗證或未提供降級細節，請查核收據，勿視為正常成功。";
      fallbackBanner = h("div", { class: "fallback-banner", role: "alert" },
        h("div", { class: "stack-sm" },
          h("div", { class: "row-flex" },
            pill("FALLBACK · 導演已降級", "fail"),
            h("strong", null, "AI 導演已降級至內建幾何分鏡模板（非正常 AI 導演成果）")
          ),
          h("span", null, errText),
          receipt
            ? h("div", { class: "row-flex mono dim" },
                h("span", null, `收據：${receipt.path}`),
                receipt.sha256 ? h("span", null, `SHA-256 ${shortHash(receipt.sha256, 12)}`) : null
              )
            : null
        ),
        h("div", { class: "row-flex" },
          receipt?.path
            ? h("button", {
                type: "button",
                class: "btn-ghost btn-sm",
                onClick: (e) => copyText(receipt.path, e.currentTarget),
              }, "複製收據路徑")
            : null,
          h("a", {
            class: "btn-secondary btn-sm link-btn",
            href: `/api/works/${workId}`,
            target: "_blank",
            rel: "noopener",
          }, "檢視收據資料"),
          activeStage !== "theater"
            ? h("button", {
                type: "button",
                class: "btn-secondary btn-sm",
                onClick: () => {
                  activeStage = "theater";
                  window.history.replaceState(null, "", stageUrl("theater"));
                  draw();
                },
              }, "劇場查證")
            : null,
          activeStage !== "direct"
            ? h("button", {
                type: "button",
                class: "btn-danger btn-sm",
                onClick: () => {
                  activeStage = "direct";
                  window.history.replaceState(null, "", `/work/${workId}/direct`);
                  draw();
                },
              }, "前往 01 處理")
            : null
        )
      );
    }

    const recoveryEl = recoveredTakeNotice
      ? h("div", { class: "page-wrap notice-wrap" },
          h("div", { class: "notice tone-warn row-between", role: "status" },
            h("span", null, recoveredTakeNotice),
            h("button", {
              type: "button",
              class: "btn-ghost btn-sm",
              onClick: () => { recoveredTakeNotice = null; draw(); },
            }, "關閉提示")
          )
        )
      : null;

    const warningEl = data.warning
      ? h("div", { class: "page-wrap notice-wrap" }, h("p", { class: "notice tone-warn" }, data.warning))
      : null;

    const stageHost = h("div");
    container.appendChild(pipeBar);
    container.appendChild(bannerHost);
    if (fallbackBanner) container.appendChild(fallbackBanner);
    if (recoveryEl) container.appendChild(recoveryEl);
    if (warningEl) container.appendChild(warningEl);
    container.appendChild(stageHost);

    const renderer = STAGE_RENDERERS[activeStage] || renderStageDirect;
    const maybeCleanup = renderer(stageHost, {
      data,
      navigate,
      queryState,
      setQueryState,
      setStageKeyHandler: (fn) => { stageKeyHandler = fn; },
      refresh: async () => {
        await fetchWorkspace();
        draw();
        syncPolling();
      },
    });
    if (typeof maybeCleanup === "function") stageCleanup = maybeCleanup;
  }

  await fetchWorkspace();
  draw();
  syncPolling();

  document.addEventListener("keydown", onWorkspaceKey);
  return () => {
    cleanupStage();
    document.removeEventListener("keydown", onWorkspaceKey);
    stopPoller();
  };
}
