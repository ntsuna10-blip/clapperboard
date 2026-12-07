/** Film Lobby View — Discover works, monitor production, check readiness & create films. */
import { api } from "../lib/api.js";
import { clear, fmtDuration, h, pill } from "../lib/dom.js";
import { openModal } from "../lib/modal.js";
import { pushToast, setPoller } from "../lib/state.js";

const STAGE_BADGES = {
  direct: ["待建分鏡", "neutral"],
  pilot: ["待試拍", "warn"],
  review: ["審閱試拍中", "warn"],
  assemble: ["待輸出成片", "active"],
  delivered: ["已出片 · 待驗收", "pass"],
  accepted: ["已驗收完成", "pass"],
};

const PROD_LABELS = {
  direct: "AI 導演規劃分鏡",
  pilot: "製作試拍",
  review: "審查試拍",
  render: "渲染畫面",
  deliver: "組片與品檢",
};

const ASPECT_PRESETS = [
  { id: "16:9", label: "16:9 橫式電影", boxClass: "r169", sizes: [["640x360", "640×360 快速試拍"], ["1280x720", "1280×720 HD"], ["1920x1080", "1920×1080 Full HD"]] },
  { id: "9:16", label: "9:16 直式短片", boxClass: "r916", sizes: [["360x640", "360×640 快速試拍"], ["720x1280", "720×1280 HD"]] },
  { id: "1:1", label: "1:1 方形畫幅", boxClass: "r11", sizes: [["480x480", "480×480 方形"]] },
];

export async function renderLobby(container, { navigate }) {
  let filterMode = "all";
  let searchQuery = "";
  let worksData = { works: [], scoped_work_id: null };
  let setupData = null;
  let setupError = null;
  let boot = null;

  async function loadAll() {
    const [wRes, bRes, sRes] = await Promise.allSettled([
      api.get("/api/works"),
      api.get("/api/boot"),
      api.get("/api/setup"),
    ]);
    if (wRes.status === "fulfilled") worksData = wRes.value;
    if (bRes.status === "fulfilled") boot = bRes.value;
    if (sRes.status === "fulfilled") {
      setupData = sRes.value;
      setupError = null;
    } else {
      setupError = sRes.reason?.message || "無法檢查執行環境";
    }
    draw();
    const hasActive = (worksData.works || []).some((w) => w.active);
    if (hasActive) {
      setPoller(async () => {
        const latest = await api.get("/api/works");
        worksData = latest;
        draw();
        return (latest.works || []).some((w) => w.active);
      }, 2000);
    }
  }

  function buildNewWorkForm({ onCancel = null } = {}) {
    let selectedAspect = ASPECT_PRESETS[0];
    let selectedSize = "640x360";
    let selectedDuration = "4";

    const titleInput = h("input", { type: "text", name: "title", required: true, maxlength: "100", placeholder: "例如：夜霧中的紅燈籠" });
    const premiseInput = h("textarea", { name: "premise", required: true, maxlength: "600", rows: "3", placeholder: "描述場景、角色、光影氛圍與核心動作…" });
    const fpsInput = h("input", { type: "number", name: "fps", min: "1", max: "60", value: "24" });
    const sizeSelect = h("select", { name: "size" });
    const durationInput = h("input", { type: "text", name: "duration", value: "4", required: true });

    function syncSizes() {
      clear(sizeSelect);
      for (const [val, label] of selectedAspect.sizes) {
        sizeSelect.appendChild(h("option", { value: val, selected: val === selectedSize }, label));
      }
      selectedSize = sizeSelect.value;
    }
    sizeSelect.addEventListener("change", () => { selectedSize = sizeSelect.value; });
    syncSizes();

    const aspectWrap = h("div", { class: "aspect-grid" });
    function drawAspects() {
      clear(aspectWrap);
      for (const preset of ASPECT_PRESETS) {
        const btn = h("button", {
          type: "button",
          class: `aspect-card${preset.id === selectedAspect.id ? " selected" : ""}`,
          onClick: () => {
            selectedAspect = preset;
            selectedSize = preset.sizes[0][0];
            syncSizes();
            drawAspects();
          },
        },
        h("span", { class: `aspect-box ${preset.boxClass}` }),
        h("strong", null, preset.label));
        aspectWrap.appendChild(btn);
      }
    }
    drawAspects();

    const durPills = h("div", { class: "row-flex" });
    const durations = (boot && boot.durations) || ["2", "4", "6", "8", "12"];
    function drawDurations() {
      clear(durPills);
      for (const d of durations) {
        durPills.appendChild(h("button", {
          type: "button",
          class: `seg-btn${selectedDuration === d ? " active" : ""}`,
          onClick: () => {
            selectedDuration = d;
            durationInput.value = d;
            drawDurations();
          },
        }, `${d} 秒`));
      }
    }
    drawDurations();

    async function submitCreate(autoProduce) {
      const title = titleInput.value.trim();
      const premise = premiseInput.value.trim();
      const duration = durationInput.value.trim();
      const fps = Number(fpsInput.value) || 24;
      if (!title || !premise) {
        pushToast("請填寫片名與題材說明", "warn");
        return;
      }
      try {
        const res = await api.post("/api/works", {
          title,
          premise,
          duration,
          size: sizeSelect.value,
          fps,
          auto_produce: autoProduce,
        });
        if (onCancel) onCancel();
        pushToast(autoProduce ? "已建立作品並啟動全自動製片" : "作品已建立，進入製片工作台", "pass");
        navigate(`/work/${res.work_id}`);
      } catch (err) {
        pushToast(err.message, "fail");
      }
    }

    return h("form", {
      class: "stack",
      onSubmit: (e) => {
        e.preventDefault();
        submitCreate(false);
      },
    },
    h("label", null, "作品片名", titleInput),
    h("label", null, "題材與畫面構想", premiseInput),
    h("div", { class: "stack-sm" }, h("span", { class: "muted" }, "銀幕畫幅"), aspectWrap),
    h("div", { class: "grid-2" },
      h("label", null, "解析度", sizeSelect),
      h("label", null, "影格率 (fps)", fpsInput)
    ),
    h("div", { class: "stack-sm" },
      h("span", { class: "muted" }, "片長預設（秒）"),
      durPills,
      h("label", null, "精確秒數", durationInput)
    ),
    h("div", { class: "row-between" },
      onCancel ? h("button", { type: "button", class: "btn-ghost", onClick: onCancel }, "取消") : h("span", null),
      h("div", { class: "row-flex" },
        h("button", { type: "button", class: "btn-secondary", onClick: () => submitCreate(true) }, "建立並全自動產片"),
        h("button", { type: "submit", class: "btn-primary" }, "建立並進入工作台")
      )
    ));
  }

  function openCreateModal() {
    openModal("建立新作品", (close) => buildNewWorkForm({ onCancel: close }));
  }

  function openResumeDialog(work) {
    const takes = work.resumable_takes || [];
    if (!takes.length && !work.job) return;
    openModal(`接續製片 · ${work.title}`, (close) => {
      const takeSelect = h("select", { name: "take" });
      if (work.job && work.job.state !== "done") {
        takeSelect.appendChild(h("option", { value: work.job.take }, `${work.job.take} · ${PROD_LABELS[work.job.stage] || work.job.stage}`));
      } else {
        for (const t of takes) {
          takeSelect.appendChild(h("option", { value: t.take }, `${t.take} · ${t.stage_label}`));
        }
      }
      const tracks = work.audio_tracks || [];
      const musicSelect = h("select", { name: "music" }, h("option", { value: "" }, "不加入音軌"));
      for (const tr of tracks) {
        musicSelect.appendChild(h("option", { value: tr, selected: work.job?.music === tr }, tr));
      }
      return h("form", {
        class: "stack",
        onSubmit: async (e) => {
          e.preventDefault();
          try {
            await api.post(`/api/works/${work.work_id}/production/start`, {
              take: takeSelect.value,
              music: musicSelect.value,
            });
            close();
            pushToast("已接續製片工作", "pass");
            loadAll();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        },
      },
      h("label", null, "接續的 Take", takeSelect),
      tracks.length ? h("label", null, "混音底軌 (WAV)", musicSelect) : null,
      h("div", { class: "row-between" },
        h("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
        h("button", { type: "submit", class: "btn-primary" }, "開始接續")
      ));
    });
  }

  function renderSetupNotice() {
    if (setupError) {
      return h("div", { class: "notice tone-warn row-between" },
        h("span", null, `環境檢查提醒：${setupError}`),
        h("button", { type: "button", class: "btn-secondary btn-sm", onClick: () => navigate("/settings/deps") }, "前往引擎與模型設定")
      );
    }
    if (!setupData || setupData.ready_for_first_film) return null;
    const missing = [];
    if (!setupData.tools?.blender?.available) missing.push("Blender");
    if (!setupData.tools?.ffmpeg?.available) missing.push("FFmpeg");
    for (const [k, cap] of Object.entries(setupData.capabilities || {})) {
      if (["director_llm", "keyframe_render", "video_i2v"].includes(k) && cap.status !== "READY") {
        missing.push(cap.label || k);
      }
    }
    return h("div", { class: "notice tone-warn row-between" },
      h("span", null, `環境尚缺必要元件：${missing.join("、") || "請確認本機模型與引擎"}`),
      h("button", { type: "button", class: "btn-primary btn-sm", onClick: () => navigate("/settings/deps") }, "一鍵檢查與安裝")
    );
  }

  function draw() {
    clear(container);
    const wrap = h("div", { class: "page-wrap" });

    const modelsLink = h("a", {
      href: "/settings/deps",
      class: "btn-secondary btn-lg link-btn",
      onClick: (e) => { e.preventDefault(); navigate("/settings/deps"); },
    }, "模型／依賴");

    const hero = h("div", { class: "lobby-hero" },
      h("div", null,
        h("h1", null, "拍板製片大廳"),
        h("p", { class: "muted" }, "從一句話構想開始，歷經 AI 分鏡、試拍審閱、渲染、剪輯混音直到交付驗證 MP4 成片。")
      ),
      h("div", { class: "row-flex" },
        modelsLink,
        !worksData.scoped_work_id
          ? h("button", { type: "button", class: "btn-primary btn-lg", onClick: openCreateModal }, "＋ 建立新作品")
          : null
      )
    );
    wrap.appendChild(hero);

    const setupBanner = renderSetupNotice();
    if (setupBanner) wrap.appendChild(setupBanner);

    const searchInput = h("input", {
      type: "search",
      placeholder: "搜尋片名、ID 或題材…",
      value: searchQuery,
      onInput: (e) => {
        searchQuery = e.target.value;
        renderGrid();
      },
    });
    const filterWrap = h("div", { class: "seg-group" });
    for (const [key, label] of [["all", "全部作品"], ["active", "製作中"], ["delivered", "已有成片"]]) {
      filterWrap.appendChild(h("button", {
        type: "button",
        class: `seg-btn${filterMode === key ? " active" : ""}`,
        onClick: () => {
          filterMode = key;
          draw();
        },
      }, label));
    }
    wrap.appendChild(h("div", { class: "filter-bar" }, filterWrap, searchInput));

    const grid = h("div", { class: "works-grid" });
    wrap.appendChild(grid);

    function renderGrid() {
      clear(grid);
      const q = searchQuery.trim().toLowerCase();
      const filtered = (worksData.works || []).filter((w) => {
        if (filterMode === "active" && w.latest_delivery) return false;
        if (filterMode === "delivered" && !w.latest_delivery) return false;
        if (q && !(`${w.title} ${w.work_id} ${w.premise}`.toLowerCase().includes(q))) return false;
        return true;
      });

      if (!filtered.length) {
        const hasAnyWorks = (worksData.works || []).length > 0;
        if (hasAnyWorks) {
          grid.appendChild(h("div", { class: "panel stack" },
            h("h3", null, "沒有符合篩選的作品"),
            h("p", { class: "muted" }, "可調整搜尋關鍵字或篩選條件，或點擊右上角「＋ 建立新作品」。")
          ));
        } else {
          grid.appendChild(h("section", { class: "panel stack empty-home-create" },
            h("div", { class: "row-between" },
              h("div", null,
                h("h3", null, "尚無任何製片作品 · 建立第一部作品"),
                h("p", { class: "muted" }, "直接填寫片名與題材即可開拍，或先前往模型／依賴設定檢查本機引擎與權重。")
              ),
              h("a", {
                href: "/settings/deps",
                class: "btn-secondary btn-sm link-btn",
                onClick: (e) => { e.preventDefault(); navigate("/settings/deps"); },
              }, "檢查模型／依賴")
            ),
            !worksData.scoped_work_id ? buildNewWorkForm() : null
          ));
        }
        return;
      }

      for (const w of filtered) {
        const [badgeLabel, badgeTone] = STAGE_BADGES[w.stage_summary] || ["就緒", "neutral"];
        const poster = h("a", {
          class: "work-poster",
          href: `/work/${w.work_id}`,
          style: { textDecoration: "none" },
          onClick: (e) => { e.preventDefault(); navigate(`/work/${w.work_id}`); },
        },
          w.poster_url
            ? h("img", { src: w.poster_url, alt: `${w.title} 代表海報`, loading: "lazy" })
            : h("div", { class: "poster-empty" }, h("span", { class: "mono" }, `${w.locked.width}×${w.locked.height}`), h("span", null, "尚無預覽畫面")),
          h("div", { class: "poster-overlay" },
            pill(w.active ? "製片執行中" : badgeLabel, w.active ? "active" : badgeTone),
            pill(`${w.locked.width}×${w.locked.height}`, "neutral")
          )
        );

        let progressBlock = null;
        if (w.job) {
          const job = w.job;
          const frames = job.frames;
          const pct = frames && frames[1] ? Math.round((frames[0] / frames[1]) * 100) : null;
          const stageTxt = PROD_LABELS[job.stage] || job.stage;
          const stateTxt = job.state === "running"
            ? (job.queued ? `等待 GPU 佇列 · ${stageTxt}` : `進行中 · ${stageTxt}`)
            : job.state === "error"
              ? `需要處理 · ${job.error || stageTxt}`
              : job.state === "done"
                ? "流程完成 · 可檢視交付"
                : `待接續 · ${stageTxt}`;
          progressBlock = h("div", { class: "stack-sm" },
            h("div", { class: "row-between" },
              h("span", { class: job.state === "error" ? "notice tone-fail" : "muted" }, stateTxt),
              frames ? h("span", { class: "mono dim" }, `${frames[0]} / ${frames[1]} 幀`) : null
            ),
            pct !== null ? h("div", { class: "progress-track" }, h("div", { class: "progress-fill", style: { width: `${pct}%` } })) : null
          );
        }

        const primaryCta = w.latest_delivery && w.latest_delivery.state === "COMPLETED"
          ? h("button", { type: "button", class: "btn-primary btn-sm", onClick: () => navigate(`/work/${w.work_id}/deliver`) }, "觀看成片 MP4")
          : h("button", { type: "button", class: "btn-primary btn-sm", onClick: () => navigate(`/work/${w.work_id}`) }, "進入工作台");

        const resumeBtn = !w.active && ((w.job && w.job.state !== "done") || (w.resumable_takes || []).length)
          ? h("button", { type: "button", class: "btn-secondary btn-sm", onClick: () => openResumeDialog(w) }, "接續製片")
          : null;

        grid.appendChild(h("article", { class: "work-card" },
          poster,
          h("div", { class: "work-card-body" },
            h("div", { class: "row-between" },
              h("a", {
                href: `/work/${w.work_id}`,
                style: { color: "inherit", textDecoration: "none" },
                onClick: (e) => { e.preventDefault(); navigate(`/work/${w.work_id}`); },
              }, h("h2", { class: "work-card-title" }, w.title)),
              h("span", { class: "mono dim" }, fmtDuration(w.duration_seconds))
            ),
            h("p", { class: "work-card-premise" }, w.premise || "尚未填寫題材"),
            h("div", { class: "work-card-meta mono" },
              h("span", null, w.work_id),
              h("span", null, `${w.shots_count} 鏡`),
              h("span", null, `${w.takes_count} takes`),
              h("span", null, w.director_provider)
            ),
            progressBlock,
            h("div", { class: "work-card-actions" },
              h("div", { class: "row-flex" }, primaryCta, resumeBtn),
              w.latest_take
                ? h("a", {
                    href: `/work/${w.work_id}/review`,
                    class: "btn-ghost btn-sm link-btn",
                    onClick: (e) => { e.preventDefault(); navigate(`/work/${w.work_id}/review`); },
                  }, "逐鏡審閱")
                : null
            )
          )
        ));
      }
    }

    renderGrid();
    container.appendChild(wrap);
  }

  await loadAll();
}
