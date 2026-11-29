const hubBtn = document.getElementById("provider-hub-refresh");
const hubStatus = document.getElementById("provider-hub-status");
const hubList = document.getElementById("provider-hub-list");
const gemForm = document.getElementById("gemini-adapter-form");
const gemStatus = document.getElementById("gemini-adapter-status");
const ytForm = document.getElementById("youtube-publisher-form");
const ytStatus = document.getElementById("yt-pub-status");
const ytAuthStatus = document.getElementById("yt-pub-auth-status");
const msForm = document.getElementById("managed-schedule-form");
const msStatus = document.getElementById("managed-sched-status");
let cachedGeminiConfig = null;

async function loadProviderHub() {
  if (!hubStatus || !hubList) return;
  hubStatus.textContent = "檢查供應商與執行模式中...";
  try {
    const res = await fetch("/api/providers/hub");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      hubStatus.textContent = `讀取失敗：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    const providers = data.providers || [];
    const modes = Object.keys(data.execution_modes || {}).length;
    hubStatus.textContent = `已接入 ${providers.length} 個 AI / 工作流接口｜支援 ${modes} 種執行模式｜累計已知費用 \$${Number(data.usage?.known_cost_usd || 0).toFixed(2)}`;
    hubList.replaceChildren();
    for (const p of providers) {
      const li = document.createElement("li");
      li.textContent = `${p.name} [${p.tier}]${p.paid ? " (按需付費)" : " (本機/免費)"}`;
      hubList.appendChild(li);
    }
  } catch {
    hubStatus.textContent = "無法讀取 AI 供應商中樞。";
  }
}

async function loadGeminiAdapterConfig() {
  if (!gemForm || !gemStatus) return;
  try {
    const res = await fetch("/api/preproduction/gemini-adapters");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      gemStatus.textContent = `無法讀取 Gemini 轉接器設定：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    const cfg = data.config || {};
    cachedGeminiConfig = cfg;
    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el && v !== undefined) el.value = v;
    };
    const setChk = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.checked = Boolean(v);
    };
    setVal("gemini-route-mode", cfg.route_mode);
    setVal("gemini-image-model", cfg.image_model);
    setVal("gemini-music-model", cfg.music_model);
    setVal("gemini-aspect-ratio", cfg.aspect_ratio);
    setChk("gemini-music-enabled", cfg.music_enabled);
    setChk("gemini-allow-paid", cfg.allow_paid_calls);
    gemStatus.textContent = `目前路由：${cfg.route_mode}`;
  } catch {
    gemStatus.textContent = "無法連線 Gemini 轉接器設定端點。";
  }
}

if (hubBtn) {
  hubBtn.addEventListener("click", () => {
    void loadProviderHub();
    void loadGeminiAdapterConfig();
    void loadYouTubePublisherConfig();
    void loadManagedScheduleStatus();
  });
  void loadProviderHub();
  void loadGeminiAdapterConfig();
  void loadYouTubePublisherConfig();
  void loadManagedScheduleStatus();
}

async function loadManagedScheduleStatus() {
  if (!msForm || !msStatus) return;
  try {
    const res = await fetch("/api/managed-schedule/status");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      msStatus.textContent = `無法讀取排程狀態：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    const cfg = data.config || {};
    const wakeEl = document.getElementById("ms-wake-time");
    if (wakeEl && cfg.wake_time) wakeEl.value = cfg.wake_time;
    const hibEl = document.getElementById("ms-hibernate-time");
    if (hibEl && cfg.hibernate_time) hibEl.value = cfg.hibernate_time;
    const goalEl = document.getElementById("ms-daily-goal");
    if (goalEl && cfg.daily_video_goal !== undefined) goalEl.value = cfg.daily_video_goal;
    const autoEl = document.getElementById("ms-auto-enabled");
    if (autoEl) autoEl.checked = Boolean(cfg.autonomous_enabled);
    const gemEl = document.getElementById("ms-gemini-auto");
    if (gemEl) gemEl.checked = Boolean(cfg.gemini_auto_script_enabled);
    // Phase and quota are separate text nodes so each is translated as a whole sentence.
    const quota = data.quota?.remaining_web_quota;
    msStatus.replaceChildren(
      scheduleText(data.phase),
      "｜",
      `今日完成 ${data.completed_today || 0}｜今日劇本 ${data.quota?.scripts_today || 0}`,
      "｜",
      quota === undefined || quota === null || quota === "UNKNOWN" ? "剩餘額度未回報" : `剩餘額度 ${quota}`,
    );
  } catch {
    msStatus.textContent = "無法連線排程狀態端點。";
  }
}

if (msForm) {
  msForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      wake_time: document.getElementById("ms-wake-time")?.value?.trim() || "08:00",
      hibernate_time: document.getElementById("ms-hibernate-time")?.value?.trim() || "22:00",
      daily_video_goal: Number(document.getElementById("ms-daily-goal")?.value || 3),
      autonomous_enabled: Boolean(document.getElementById("ms-auto-enabled")?.checked),
      gemini_auto_script_enabled: Boolean(document.getElementById("ms-gemini-auto")?.checked),
    };
    const res = await fetch("/api/managed-schedule/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (msStatus) msStatus.textContent = `保存失敗：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    void loadManagedScheduleStatus();
  });
}

for (const [btnId, act] of [["ms-skip-hibernate-btn", "skip_hibernate"], ["ms-pre-hibernate-btn", "pre_hibernate"]]) {
  const btn = document.getElementById(btnId);
  if (btn) {
    btn.addEventListener("click", async () => {
      const res = await fetch("/api/managed-schedule/action", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action: act }),
      });
      if (res.ok) void loadManagedScheduleStatus();
    });
  }
}

async function loadYouTubePublisherConfig() {
  if (!ytForm || !ytStatus) return;
  try {
    const res = await fetch("/api/youtube-publisher/config");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      ytStatus.textContent = `無法讀取 YouTube 設定：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    const cfg = data.config || {};
    if (ytAuthStatus) {
      ytAuthStatus.textContent = cfg.channel_id
        ? `授權頻道：${cfg.channel_title || cfg.channel_id} (${cfg.auth_status})`
        : `授權頻道：尚未授權 (${cfg.auth_status || "UNCONFIGURED"})`;
    }
    const limitEl = document.getElementById("yt-pub-daily-limit");
    if (limitEl && cfg.daily_limit !== undefined) limitEl.value = cfg.daily_limit;
    const timesEl = document.getElementById("yt-pub-times");
    if (timesEl && Array.isArray(cfg.publish_times)) timesEl.value = cfg.publish_times.join(",");
    const plEl = document.getElementById("yt-pub-playlists");
    if (plEl && cfg.series_playlists) plEl.value = JSON.stringify(cfg.series_playlists);
    const kidsEl = document.getElementById("yt-pub-kids");
    if (kidsEl) kidsEl.checked = Boolean(cfg.default_made_for_kids);
    const synEl = document.getElementById("yt-pub-synthetic");
    if (synEl) synEl.checked = Boolean(cfg.default_synthetic_media);
    const enEl = document.getElementById("yt-pub-enabled");
    if (enEl) enEl.checked = Boolean(cfg.enabled);
    ytStatus.textContent = `自動發布狀態：${cfg.enabled ? "已啟用" : "已暫停"}`;
  } catch {
    ytStatus.textContent = "無法連線 YouTube 發布設定端點。";
  }
}

if (ytForm) {
  ytForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const timesRaw = document.getElementById("yt-pub-times")?.value || "07:30,12:30,19:30";
    const publish_times = timesRaw.split(",").map((s) => s.trim()).filter(Boolean);
    let series_playlists = {};
    try {
      series_playlists = JSON.parse(document.getElementById("yt-pub-playlists")?.value || "{}");
    } catch {
      if (ytStatus) ytStatus.textContent = "保存失敗：播放清單 JSON 格式錯誤。";
      return;
    }
    const payload = {
      enabled: Boolean(document.getElementById("yt-pub-enabled")?.checked),
      daily_limit: Number(document.getElementById("yt-pub-daily-limit")?.value || 3),
      publish_times,
      series_playlists,
      default_made_for_kids: Boolean(document.getElementById("yt-pub-kids")?.checked),
      default_synthetic_media: Boolean(document.getElementById("yt-pub-synthetic")?.checked),
    };
    const res = await fetch("/api/youtube-publisher/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (ytStatus) ytStatus.textContent = `保存失敗：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    if (ytStatus) ytStatus.textContent = `已保存（狀態=${data.config?.enabled ? "已啟用" : "已暫停"}，每日上限=${data.config?.daily_limit}）`;
  });
}

if (gemForm) {
  gemForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const imageModel = document.getElementById("gemini-image-model")?.value || "gemini-3.1-flash-image-preview";
    const baseCfg = cachedGeminiConfig || {
      schema_version: 1,
      image_edit_model: imageModel,
      image_size: "2K",
      max_reference_images: 5,
      estimated_image_cost_cents: 4,
      estimated_music_cost_cents: 10,
    };
    const payload = {
      ...baseCfg,
      route_mode: document.getElementById("gemini-route-mode")?.value || "comfyui",
      allow_paid_calls: Boolean(document.getElementById("gemini-allow-paid")?.checked),
      image_model: imageModel,
      image_edit_model: cachedGeminiConfig?.image_edit_model || imageModel,
      music_model: document.getElementById("gemini-music-model")?.value || "lyria-3-clip-preview",
      aspect_ratio: document.getElementById("gemini-aspect-ratio")?.value || "9:16",
      music_enabled: Boolean(document.getElementById("gemini-music-enabled")?.checked),
    };
    const res = await fetch("/api/preproduction/gemini-adapters", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (gemStatus) gemStatus.textContent = `保存失敗：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    cachedGeminiConfig = data.config || payload;
    if (gemStatus) gemStatus.textContent = `已保存（路由=${data.config?.route_mode}，付費開關=${data.config?.allow_paid_calls}）`;
  });
}

const arForm = document.getElementById("adaptive-router-form");
const arStatus = document.getElementById("adaptive-router-status");
const arSummary = document.getElementById("adaptive-router-summary");

async function loadAdaptiveRouterSummary() {
  if (!arForm || !arStatus) return;
  try {
    const res = await fetch("/api/adaptive-router/summary");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      arStatus.textContent = `無法讀取智慧路由摘要：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    const q = data.quotas || {};
    const ge = q.gemini || {};
    const elGe = document.getElementById("ar-limit-gemini");
    if (elGe) elGe.value = String(ge.daily_limit ?? 0);
    const elAuto = document.getElementById("ar-auto-cloud");
    if (elAuto) elAuto.checked = ge.auto_cloud_enabled !== false;
    const stats = data.experience_stats || {};
    arStatus.textContent = `今日剩餘額度：Gemini ${ge.remaining ?? 0}/${ge.daily_limit ?? 0} ${ge.unit || "cents"}`;
    if (arSummary) {
      arSummary.textContent = `本機 ${stats.local_count ?? 0} 次 / 雲端 ${stats.cloud_count ?? 0} 次｜已登記 LoRA ${data.lora_count ?? 0} 個｜QC 通過 ${stats.qc_pass_count ?? 0}/${stats.total ?? 0}`;
    }
  } catch {
    arStatus.textContent = "無法連線智慧路由摘要端點。";
  }
}

if (arForm) {
  arForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const autoCloud = Boolean(document.getElementById("ar-auto-cloud")?.checked);
    const payload = {
      platforms: {
        gemini: {
          daily_limit: Number(document.getElementById("ar-limit-gemini")?.value || 0),
          auto_cloud_enabled: autoCloud,
        },
      },
    };
    const res = await fetch("/api/adaptive-router/quotas", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (arStatus) arStatus.textContent = `保存失敗：${data.message || `HTTP ${res.status}`}`;
      return;
    }
    await loadAdaptiveRouterSummary();
  });
}

if (hubBtn) {
  hubBtn.addEventListener("click", () => {
    loadAdaptiveRouterSummary();
  });
}
loadAdaptiveRouterSummary();

function scheduleText(phase) {
  if (phase === "PRODUCTION_WINDOW") return "生產時段";
  if (phase === "PRE_HIBERNATE") return "即將休眠";
  if (phase === "QUIET_HIBERNATE") return "休眠時段";
  return "時段未回報";
}
