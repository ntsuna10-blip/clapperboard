/** Clapperboard Studio SPA Router, Global Shell, Theme & Shortcuts. */
import { api, startBrowserHeartbeat } from "./lib/api.js";
import { clapperMarkSvg, clear, h } from "./lib/dom.js";
import { closeModal, openModal } from "./lib/modal.js";
import { dismissToast, setReviewer, setShortcutKeys, setTheme, stopPoller, store, subscribe } from "./lib/state.js";
import { renderLobby } from "./views/lobby.js";
import { renderSettings } from "./views/settings.js";
import { renderDeliveriesLibrary } from "./views/stage_deliver.js";
import { renderWorkspace } from "./views/workspace.js";

startBrowserHeartbeat();

const topbarEl = document.getElementById("studio-topbar");
const mainEl = document.getElementById("studio-main");
const toastsEl = document.getElementById("studio-toasts");

let activeCleanup = null;
let currentWorkTitle = null;
let currentWorkId = null;

function openShortcutsModal() {
  openModal("鍵盤快捷鍵速查", () => {
    const chk = h("input", {
      type: "checkbox",
      checked: store.shortcutKeys,
      onChange: () => setShortcutKeys(chk.checked),
    });
    return h("div", { class: "stack" },
      h("div", { class: "key-grid" },
        h("kbd", { class: "key-kbd" }, "1 – 5"), h("span", null, "切換五階段工作台（分鏡 / 審閱 / 渲染 / 組片 / 成片）"),
        h("kbd", { class: "key-kbd" }, "6"), h("span", null, "切換持久劇場索引 (Theater)"),
        h("kbd", { class: "key-kbd" }, "7"), h("span", null, "切換 ComfyUI 工作流編輯器 (Workflow)"),
        h("kbd", { class: "key-kbd" }, "J / K"), h("span", null, "審閱室：下一鏡 / 上一鏡"),
        h("kbd", { class: "key-kbd" }, "C"), h("span", null, "審閱室：切換並排對照 / A-B 拉桿"),
        h("kbd", { class: "key-kbd" }, "A"), h("span", null, "審閱室：快速採納目前鏡頭"),
        h("kbd", { class: "key-kbd" }, "L"), h("span", null, "審閱室：鎖定 / 解鎖目前鏡頭"),
        h("kbd", { class: "key-kbd" }, "Space"), h("span", null, "審閱室：開啟 1:1 像素燈箱"),
        h("kbd", { class: "key-kbd" }, "[ / ]"), h("span", null, "1:1 燈箱：切換目前 Take / 前版 Take"),
        h("kbd", { class: "key-kbd" }, "Esc"), h("span", null, "關閉燈箱或視窗")
      ),
      h("label", { class: "inline-check" }, chk, "啟用單鍵快捷鍵（輸入文字時自動停用）")
    );
  });
}

function drawTopbar(path) {
  clear(topbarEl);
  const scopedId = store.boot?.scoped_work_id;
  const reviewerInput = h("input", {
    type: "text",
    value: store.reviewer,
    maxlength: "120",
    placeholder: "輸入署名…",
    "aria-label": "全局審閱者姓名",
    autocomplete: "name",
    onInput: (e) => setReviewer(e.target.value),
  });

  const navLink = (href, label, matchFn) => h("a", {
    href,
    class: `nav-link${matchFn(path) ? " active" : ""}`,
    onClick: (e) => { e.preventDefault(); navigate(href); },
  }, label);

  const left = h("div", { class: "topbar-left" },
    h("a", {
      href: scopedId ? `/work/${scopedId}` : "/",
      class: "brand-link",
      onClick: (e) => { e.preventDefault(); navigate(scopedId ? `/work/${scopedId}` : "/"); },
    }, clapperMarkSvg(), h("span", null, "拍板 Studio")),
    currentWorkId
      ? [h("span", { class: "crumb-sep" }, "/"), h("span", { class: "crumb-work" }, currentWorkTitle || currentWorkId)]
      : null,
    h("nav", { class: "topbar-nav", "aria-label": "主導覽" },
      !scopedId ? navLink("/", "作品大廳", (p) => p === "/" || p === "/works") : null,
      navLink("/deliveries", "正式交付", (p) => p.startsWith("/deliveries")),
      navLink("/settings/deps", "模型／依賴", (p) => p === "/settings" || p === "/settings/deps"),
      navLink("/settings/maintain", "本地維護", (p) => p === "/settings/maintain")
    )
  );

  const right = h("div", { class: "topbar-right" },
    h("div", { class: "reviewer-chip" }, h("span", null, "審閱者"), reviewerInput),
    h("button", {
      id: "studio-theme-btn",
      type: "button",
      class: "btn-ghost btn-sm",
      onClick: () => setTheme(store.theme === "light" ? "dark" : "light"),
    }, store.theme === "light" ? "暗房模式" : "通告單淺色"),
    h("button", {
      type: "button",
      class: "btn-ghost btn-sm mono",
      "aria-label": "快捷鍵速查",
      onClick: openShortcutsModal,
    }, "?")
  );

  topbarEl.appendChild(left);
  topbarEl.appendChild(right);
}

function drawToasts() {
  clear(toastsEl);
  for (const t of store.toasts) {
    toastsEl.appendChild(h("div", { class: `toast tone-${t.tone}`, role: "status" },
      h("span", null, t.message),
      h("button", { type: "button", class: "btn-ghost btn-sm", onClick: () => dismissToast(t.id) }, "✕")
    ));
  }
}

subscribe(() => {
  drawToasts();
  const themeBtn = document.getElementById("studio-theme-btn");
  if (themeBtn) themeBtn.textContent = store.theme === "light" ? "暗房模式" : "通告單淺色";
  const revIn = topbarEl.querySelector(".reviewer-chip input");
  if (revIn && revIn !== document.activeElement && revIn.value !== store.reviewer) {
    revIn.value = store.reviewer;
  }
});

function navigate(urlPath, { replace = false } = {}) {
  closeModal();
  if (replace) window.history.replaceState(null, "", urlPath);
  else window.history.pushState(null, "", urlPath);
  route();
}

async function route() {
  if (activeCleanup) {
    activeCleanup();
    activeCleanup = null;
  }
  stopPoller();
  currentWorkId = null;
  currentWorkTitle = null;

  if (!store.boot) {
    try {
      store.boot = await api.get("/api/boot");
    } catch {
      store.boot = { scoped_work_id: null };
    }
  }

  const u = new URL(window.location.href);
  let path = u.pathname;
  const scoped = store.boot?.scoped_work_id;
  if (scoped && (path === "/" || path === "/works")) {
    path = `/work/${scoped}`;
    window.history.replaceState(null, "", path + u.search);
  }

  drawTopbar(path);
  clear(mainEl);

  try {
    if (path === "/" || path === "/works") {
      await renderLobby(mainEl, { navigate });
      return;
    }
    if (path === "/deliveries") {
      await renderDeliveriesLibrary(mainEl, { navigate });
      return;
    }
    if (path === "/settings" || path === "/settings/deps" || path === "/settings/maintain") {
      const tab = path.endsWith("/maintain") ? "maintain" : "deps";
      await renderSettings(mainEl, { tab, navigate, query: u.searchParams });
      return;
    }
    const workMatch = path.match(/^\/work\/([a-z0-9]+(?:-[a-z0-9]+)*)(?:\/([a-z]+))?$/);
    if (workMatch) {
      let stage = workMatch[2] || u.searchParams.get("view") || null;
      if (workMatch[2] === "theater" || workMatch[2] === "workflow") {
        u.searchParams.set("view", workMatch[2]);
        window.history.replaceState(null, "", `/work/${workMatch[1]}?${u.searchParams.toString()}`);
      }
      currentWorkId = workMatch[1];
      drawTopbar(path);
      activeCleanup = await renderWorkspace(mainEl, {
        workId: workMatch[1],
        stage,
        navigate,
        onWorkLoaded: (wData) => {
          currentWorkTitle = wData.spec?.title || wData.work_id;
          document.title = `${currentWorkTitle} · 拍板 Studio`;
          drawTopbar(window.location.pathname);
        },
      });
      return;
    }
    renderNotFound(path);
  } catch (err) {
    renderRouteError(err.message || "無法載入頁面");
  }
}

function renderNotFound(path) {
  mainEl.appendChild(h("div", { class: "page-wrap" },
    h("section", { class: "panel stack" },
      h("h1", null, "找不到此 Studio 畫面"),
      h("p", { class: "notice tone-fail" }, `無法辨識路徑：${path}`),
      h("div", { class: "row-flex" },
        h("button", { type: "button", class: "btn-primary", onClick: () => navigate("/") }, "返回 Studio 大廳")
      )
    )
  ));
}

function renderRouteError(message) {
  mainEl.appendChild(h("div", { class: "page-wrap" },
    h("section", { class: "panel stack" },
      h("h1", null, "無法開啟此作品或頁面"),
      h("p", { class: "notice tone-fail" }, message),
      h("div", { class: "row-flex" },
        h("button", { type: "button", class: "btn-primary", onClick: () => navigate("/") }, "返回 Studio 大廳")
      )
    )
  ));
}

document.addEventListener("keydown", (e) => {
  if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.altKey || e.metaKey) return;
  if (e.target.closest("input,textarea,select,[contenteditable],audio,video")) return;
  if (e.key === "?") {
    e.preventDefault();
    openShortcutsModal();
  }
});

window.addEventListener("popstate", () => route());
route();
