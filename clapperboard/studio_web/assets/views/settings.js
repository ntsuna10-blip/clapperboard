/** Settings View — Engines, Models, Capabilities & Local Qwen4 Maintenance. */
import { api } from "../lib/api.js";
import { clear, h, pill, shortHash } from "../lib/dom.js";
import { pushToast, setPoller, stopPoller } from "../lib/state.js";

const MAINTAIN_STATES = {
  created: "已建立",
  planning: "規劃中",
  planned: "待核准",
  executing: "執行中",
  patching: "修補中",
  awaiting_approval: "待核准",
  approved: "已核准",
  done: "完成",
  failed: "失敗",
  rejected: "已拒絕",
};

export async function renderSettings(container, { tab = "deps", navigate, query }) {
  let activeTab = tab === "maintain" ? "maintain" : "deps";
  let setup = null;
  let setupErr = null;
  let maintainStatus = null;
  let selectedSessionId = query.get("maintain") || null;
  let selectedSession = null;

  async function postDep(payload) {
    try {
      const res = await api.post("/api/dependencies", payload);
      pushToast(res.message || "已更新設定", "pass");
      setup = res.setup;
      draw();
      checkSetupPolling();
    } catch (err) {
      pushToast(err.message, "fail");
    }
  }

  function checkSetupPolling() {
    if (activeTab === "deps" && setup?.any_job_running) {
      setPoller(async () => {
        setup = await api.get("/api/setup");
        draw();
        return Boolean(setup.any_job_running);
      }, 2500);
    } else if (activeTab === "maintain" && selectedSession && !["done", "failed", "rejected"].includes(selectedSession.state)) {
      setPoller(async () => {
        maintainStatus = await api.get("/api/maintain/status");
        selectedSession = await api.get(`/api/maintain/sessions/${selectedSession.id}`);
        draw();
        return !["done", "failed", "rejected"].includes(selectedSession.state);
      }, 2500);
    } else {
      stopPoller();
    }
  }

  async function loadDeps() {
    try {
      setup = await api.get("/api/setup");
      setupErr = null;
    } catch (err) {
      setupErr = err.message;
    }
  }

  async function loadMaintain() {
    maintainStatus = await api.get("/api/maintain/status");
    if (!selectedSessionId && maintainStatus.sessions?.length) {
      selectedSessionId = maintainStatus.sessions[0].id;
    }
    if (selectedSessionId) {
      try {
        selectedSession = await api.get(`/api/maintain/sessions/${selectedSessionId}`);
      } catch {
        selectedSession = null;
      }
    }
  }

  function renderDepsTab() {
    if (setupErr) {
      return h("section", { class: "panel stack" },
        h("h2", null, "無法讀取環境檢查"),
        h("p", { class: "notice tone-fail" }, setupErr),
        h("p", { class: "muted" }, "提示：若從唯讀工作區測試，請先設定 CLAPPERBOARD_MODELS 環境變數或於下方指定有效模型資料夾。")
      );
    }
    if (!setup) return h("p", { class: "muted" }, "正在讀取環境與模型狀態…");

    const blocks = [];
    const hw = setup.hardware || {};
    const gpuLabel = hw.gpu ? `${hw.gpu} · CUDA ${hw.cuda}` : "未偵測到 NVIDIA GPU，將以 CPU 模式運行";

    // Tools & Jobs Overview
    const jobItems = [];
    for (const [key, label] of [["comfyui", "ComfyUI"], ["models", "模型權重下載"], ["ffmpeg", "FFmpeg"], ["blender", "Blender"]]) {
      const job = setup.jobs?.[key];
      if (!job || job.state === "idle") continue;
      if (job.state === "running") {
        jobItems.push(h("p", { class: "notice tone-warn" }, `${label} 執行中…（系統自動更新狀態）`));
      } else if (job.error) {
        jobItems.push(h("p", { class: "notice tone-fail" }, `${label} 失敗：${job.error}`));
      }
    }

    const blenderConsent = h("input", { type: "checkbox", required: true });
    blocks.push(h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null, h("h2", null, "核心製片工具"), h("p", { class: "muted" }, `顯示卡：${gpuLabel}`)),
        pill(setup.ready_for_first_film ? "已達首部作品就緒條件" : "尚缺必要元件", setup.ready_for_first_film ? "pass" : "warn")
      ),
      ...jobItems,
      h("div", { class: "grid-3" },
        h("div", { class: "history-item stack-sm" },
          h("div", { class: "row-between" }, h("strong", null, "Blender"), pill(setup.tools.blender.available ? "已就緒" : "未安裝", setup.tools.blender.available ? "pass" : "warn")),
          h("span", { class: "mono dim" }, setup.tools.blender.path),
          !setup.tools.blender.available
            ? h("form", {
                class: "stack-sm",
                onSubmit: (e) => { e.preventDefault(); postDep({ action: "install-blender", consent: blenderConsent.checked ? "yes" : "" }); },
              },
              h("label", { class: "inline-check" }, blenderConsent, "同意以 winget 安裝 Blender (GPL)"),
              h("button", { type: "submit", class: "btn-primary btn-sm" }, "一鍵安裝 Blender"))
            : null
        ),
        h("div", { class: "history-item stack-sm" },
          h("div", { class: "row-between" }, h("strong", null, "FFmpeg"), pill(setup.tools.ffmpeg.available ? "已就緒" : "未安裝", setup.tools.ffmpeg.available ? "pass" : "warn")),
          h("span", { class: "mono dim" }, setup.tools.ffmpeg.path),
          !setup.tools.ffmpeg.available
            ? h("button", { type: "button", class: "btn-primary btn-sm", onClick: () => postDep({ action: "install-ffmpeg" }) }, "下載 FFmpeg (GPL)")
            : null
        ),
        h("div", { class: "history-item stack-sm" },
          h("div", { class: "row-between" }, h("strong", null, "影像分析元件"), pill(setup.tools.image_analysis.available ? "已就緒" : "缺少 NumPy/Pillow", setup.tools.image_analysis.available ? "pass" : "warn")),
          h("span", { class: "dim" }, setup.tools.image_analysis.available ? "試拍審查可用" : '需 pip install -e ".[analysis]"')
        )
      )
    ));

    // ComfyUI & Tela
    const comfy = setup.comfyui;
    const comfyPathIn = h("input", { type: "text", required: true, placeholder: "ComfyUI 資料夾路徑" });
    const comfyPyIn = h("input", { type: "text", placeholder: "python.exe 路徑（選填）" });
    const comfyConsent = h("input", { type: "checkbox", required: true });
    const tela = setup.tela || {};
    const telaConsent = h("input", { type: "checkbox", required: true });

    blocks.push(h("div", { class: "grid-2" },
      h("section", { class: "panel stack" },
        h("div", { class: "row-between" },
          h("h2", null, "ComfyUI 引擎"),
          pill(comfy.available ? "可用" : "未設定", comfy.available ? "pass" : "warn")
        ),
        h("p", { class: "mono dim" }, `目前路徑：${comfy.path || "未設定"}`),
        ...(comfy.found || []).map((item) =>
          h("div", { class: "history-item row-between" },
            h("code", null, item.comfyui),
            item.usable
              ? h("button", { type: "button", class: "btn-secondary btn-sm", onClick: () => postDep({ action: "use", path: item.comfyui, python: item.python }) }, "使用此 ComfyUI")
              : pill("缺 Python", "warn")
          )
        ),
        h("form", {
          class: "stack-sm",
          onSubmit: (e) => { e.preventDefault(); postDep({ action: "use", path: comfyPathIn.value.trim(), python: comfyPyIn.value.trim() }); },
        },
        h("label", null, "手動指定 ComfyUI 目錄", comfyPathIn),
        h("label", null, "Python（選填）", comfyPyIn),
        h("button", { type: "submit", class: "btn-secondary btn-sm" }, "儲存 ComfyUI 設定")),
        !comfy.available
          ? h("form", {
              class: "stack-sm",
              onSubmit: (e) => { e.preventDefault(); postDep({ action: "install", consent: comfyConsent.checked ? "yes" : "" }); },
            },
            h("label", { class: "inline-check" }, comfyConsent, "同意下載 ComfyUI (GPL-3.0) 與相容 PyTorch (3–6 GB)"),
            h("button", { type: "submit", class: "btn-primary btn-sm" }, "一鍵安裝 ComfyUI"))
          : null
      ),
      h("section", { class: "panel stack" },
        h("div", { class: "row-between" },
          h("h2", null, "Tela 引擎 (MiniMax-H3)"),
          pill(tela.installed ? "已安裝" : "未安裝", tela.installed ? "pass" : "neutral")
        ),
        h("p", { class: "mono dim" }, `${tela.version || ""} · ${tela.binary || ""}`),
        h("ul", { class: "stack-sm" },
          ...Object.entries(tela.modes || {}).map(([name, m]) =>
            h("li", null, `${name} · ${m.available ? "可用" : (m.missing?.length ? `缺少 ${m.missing.join("、")}` : "未安裝")}`)
          )
        ),
        !tela.installed
          ? h("form", {
              class: "stack-sm",
              onSubmit: (e) => { e.preventDefault(); postDep({ action: "install-tela", consent: telaConsent.checked ? "yes" : "" }); },
            },
            h("label", { class: "inline-check" }, telaConsent, "已閱讀並同意 Tela 與 MiniMax-H3 授權"),
            h("button", { type: "submit", class: "btn-secondary btn-sm" }, "安裝 Tela"))
          : null
      )
    ));

    // Capabilities & Model Folder & Downloads
    const modelFolderIn = h("input", { type: "text", list: "studio-model-choices", value: setup.models_root, required: true });
    const modelDatalist = h("datalist", { id: "studio-model-choices" },
      ...(setup.model_folder_choices || []).map((p) => h("option", { value: p }))
    );

    blocks.push(h("section", { class: "panel stack" },
      h("h2", null, "模型資料夾與能力解析"),
      h("form", {
        class: "row-flex",
        onSubmit: (e) => { e.preventDefault(); postDep({ action: "models", path: modelFolderIn.value.trim() }); },
      },
      h("label", { style: { flex: "1", minWidth: "260px" } }, "模型根目錄", modelFolderIn),
      modelDatalist,
      h("button", { type: "submit", class: "btn-secondary" }, "設定模型資料夾")),
      h("div", { class: "grid-2" },
        ...Object.entries(setup.capabilities || {}).map(([capKey, cap]) => {
          const dlConsent = h("input", { type: "checkbox", required: true });
          const pins = cap.setup_downloads || [];
          return h("div", { class: "history-item stack-sm" },
            h("div", { class: "row-between" },
              h("strong", null, `${cap.label} (${capKey})`),
              pill(cap.status_label, cap.ready ? "pass" : "warn")
            ),
            h("span", { class: "mono dim" }, cap.id),
            ...(cap.steps || []).map((st) => h("p", { class: "muted" }, st)),
            pins.length
              ? h("form", {
                  class: "stack-sm",
                  onSubmit: (e) => {
                    e.preventDefault();
                    postDep({
                      action: "resolve-models",
                      capability: capKey,
                      candidate: cap.id,
                      selection: cap.download_selection,
                      consent: dlConsent.checked ? "yes" : "",
                    });
                  },
                },
                h("ul", null, ...pins.map((pin) => h("li", null, `${pin.name} · ${pin.size_gib} GiB · `, h("a", { href: pin.license_url, target: "_blank" }, pin.license)))),
                h("label", { class: "inline-check" }, dlConsent, "我同意上述授權與下載"),
                h("button", { type: "submit", class: "btn-primary btn-sm" }, "下載缺少的權重"))
              : null
          );
        })
      ),
      h("details", null,
        h("summary", null, `檢視所有模型設定檔 (${Object.keys(setup.profiles || {}).length}) 與可直接下載權重`),
        h("div", { class: "stack", style: { marginTop: "10px" } },
          h("ul", { class: "stack-sm" },
            ...Object.entries(setup.profiles || {}).map(([name, p]) =>
              h("li", { class: "mono" }, `${name} · ${p.status_label}`)
            )
          ),
          h("div", { class: "grid-2" },
            ...Object.entries(setup.downloads || {}).map(([name, m]) => {
              const chk = h("input", { type: "checkbox", required: true });
              return h("div", { class: "history-item stack-sm" },
                h("div", { class: "row-between" }, h("strong", null, name), pill(m.installed ? "已安裝" : m.license, m.installed ? "pass" : "neutral")),
                !m.installed
                  ? h("form", {
                      class: "row-flex",
                      onSubmit: (e) => { e.preventDefault(); postDep({ action: "download", model: name, consent: chk.checked ? "yes" : "" }); },
                    },
                    h("label", { class: "inline-check" }, chk, "同意授權"),
                    h("button", { type: "submit", class: "btn-secondary btn-sm" }, "下載"))
                  : null
              );
            })
          )
        )
      )
    ));

    return h("div", { class: "stack" }, ...blocks);
  }

  function renderMaintainTab() {
    if (!maintainStatus) return h("p", { class: "muted" }, "正在讀取本機維護服務狀態…");
    const m = maintainStatus;
    const gpuInfo = m.gpu || {};
    const gpuText = gpuInfo.holder?.engine ? `${gpuInfo.state} · ${gpuInfo.holder.engine}` : (gpuInfo.state || "unknown");

    const layerSel = h("select", null,
      h("option", { value: "A" }, "層 A · 作業診斷與安全修復"),
      h("option", { value: "B" }, "層 B · 程式修補與全套測試")
    );
    const problemIn = h("textarea", { rows: "3", maxlength: "4000", required: true, placeholder: "描述遇到的作業失敗、日誌異常或待修補的系統問題…" });

    const createPanel = h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null,
          h("h2", null, "本機 Qwen4 系統維護"),
          m.available
            ? h("p", { class: "muted" }, `模型就緒：${m.model} (${m.endpoint})`)
            : h("p", { class: "notice tone-warn" }, `本地模型未啟動 (${m.detail})；請執行：${m.start_command}`)
        ),
        pill(`GPU: ${gpuText} · 佇列 ${m.queue?.active_sessions || 0}`, m.available ? "pass" : "warn")
      ),
      h("form", {
        class: "stack-sm",
        onSubmit: async (e) => {
          e.preventDefault();
          try {
            const created = await api.post("/api/maintain/sessions", { layer: layerSel.value, problem: problemIn.value.trim() });
            problemIn.value = "";
            selectedSessionId = created.id;
            selectedSession = created;
            maintainStatus = await api.get("/api/maintain/status");
            pushToast(`已建立維護工作 ${created.id}`, "pass");
            draw();
            checkSetupPolling();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        },
      },
      h("div", { class: "grid-2" }, h("label", null, "維護層級", layerSel)),
      h("label", null, "問題描述", problemIn),
      h("button", { type: "submit", class: "btn-primary" }, "建立維護工作"))
    );

    const sessionsList = h("section", { class: "panel stack-sm" },
      h("h3", null, "最近維護工作"),
      ...(m.sessions?.length
        ? m.sessions.map((row) =>
            h("button", {
              type: "button",
              class: `history-item ${selectedSessionId === row.id ? "selected" : ""}`,
              style: { width: "100%", textAlign: "left", borderColor: selectedSessionId === row.id ? "var(--accent)" : "" },
              onClick: async () => {
                selectedSessionId = row.id;
                selectedSession = await api.get(`/api/maintain/sessions/${row.id}`);
                draw();
                checkSetupPolling();
              },
            },
            h("div", { class: "row-between" },
              h("strong", { class: "mono" }, `${row.id} · 層 ${row.layer}`),
              pill(MAINTAIN_STATES[row.state] || row.state, row.state === "done" ? "pass" : row.state === "failed" ? "fail" : "warn")
            ),
            h("p", { class: "muted" }, row.problem))
          )
        : [h("p", { class: "muted" }, "尚無維護工作紀錄。")])
    );

    let detailPanel = null;
    if (selectedSession) {
      const s = selectedSession;
      const plan = s.plan;
      const tests = s.tests;
      detailPanel = h("section", { class: "panel stack" },
        h("div", { class: "row-between" },
          h("h3", { class: "mono" }, `${s.id} · 層 ${s.layer}`),
          pill(MAINTAIN_STATES[s.state] || s.state, s.state === "done" ? "pass" : s.state === "failed" ? "fail" : "warn")
        ),
        h("p", null, s.problem),
        s.error ? h("p", { class: "notice tone-fail" }, s.error) : null,
        plan
          ? h("div", { class: "stack-sm" },
              h("p", null, h("strong", null, "診斷與計畫："), plan.summary, " — ", plan.diagnosis),
              h("table", { class: "data-table" },
                h("thead", null, h("tr", null, h("th", null, "指令"), h("th", null, "參數"), h("th", null, "理由"))),
                h("tbody", null, ...(plan.steps || []).map((st) =>
                  h("tr", null, h("td", { class: "mono" }, st.command), h("td", { class: "mono" }, (st.args || []).join(" ")), h("td", null, st.reason))
                ))
              )
            )
          : null,
        tests
          ? h("div", { class: "stack-sm" },
              pill(`全套測試 ${tests.passed ? "通過" : "失敗"} · ${tests.tests ?? "?"} 項 (${tests.seconds}s)`, tests.passed ? "pass" : "warn"),
              h("details", null, h("summary", null, "查看測試日誌"), h("pre", { class: "mono" }, tests.output_tail || ""))
            )
          : null,
        s.diff ? h("p", { class: "mono muted" }, `變更檔案 (${(s.diff.files || []).length})：${(s.diff.files || []).join(", ")}`) : null,
        s.commit ? h("p", { class: "notice tone-pass" }, `已建立提交 ${s.commit}`) : null,
        s.receipt ? h("p", { class: "mono dim" }, `收據 SHA-256 ${shortHash(s.receipt.sha256, 16)}`) : null,
        ["planned", "awaiting_approval"].includes(s.state)
          ? h("div", { class: "row-flex" },
              h("button", {
                type: "button",
                class: "btn-primary",
                onClick: async () => {
                  try {
                    selectedSession = await api.post(`/api/maintain/sessions/${s.id}/approve`, {});
                    pushToast("已核准並開始執行維護", "pass");
                    draw();
                    checkSetupPolling();
                  } catch (err) {
                    pushToast(err.message, "fail");
                  }
                },
              }, "● 核准執行"),
              h("button", {
                type: "button",
                class: "btn-danger",
                onClick: async () => {
                  try {
                    selectedSession = await api.post(`/api/maintain/sessions/${s.id}/reject`, {});
                    pushToast("已拒絕此維護方案", "warn");
                    draw();
                  } catch (err) {
                    pushToast(err.message, "fail");
                  }
                },
              }, "✕ 拒絕")
            )
          : null
      );
    }

    return h("div", { class: "stack" }, createPanel, h("div", { class: "grid-2" }, sessionsList, detailPanel || h("div", { class: "panel" }, h("p", { class: "muted" }, "選取左側工作檢視計畫、程式差異與測試收據。"))));
  }

  function draw() {
    clear(container);
    const wrap = h("div", { class: "page-wrap" });
    wrap.appendChild(h("div", { class: "lobby-hero" },
      h("div", null, h("h1", null, "系統環境與模型管理"), h("p", { class: "muted" }, "選配引擎與模型只在明確同意後下載，既有本機安裝優先沿用。")),
      h("div", { class: "seg-group" },
        h("button", {
          type: "button",
          class: `seg-btn${activeTab === "deps" ? " active" : ""}`,
          onClick: async () => { activeTab = "deps"; navigate("/settings/deps"); },
        }, "引擎與模型"),
        h("button", {
          type: "button",
          class: `seg-btn${activeTab === "maintain" ? " active" : ""}`,
          onClick: async () => { activeTab = "maintain"; navigate("/settings/maintain"); },
        }, "本地維護 (Qwen4)")
      )
    ));
    wrap.appendChild(activeTab === "maintain" ? renderMaintainTab() : renderDepsTab());
    container.appendChild(wrap);
  }

  if (activeTab === "maintain") await loadMaintain();
  else await loadDeps();
  draw();
  checkSetupPolling();
}
