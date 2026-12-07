/** Accessible modal dialog & reviewer prompt helpers. */
import { clear, h } from "./dom.js";
import { setReviewer, store } from "./state.js";

let activeCleanup = null;

export function closeModal() {
  const root = document.getElementById("studio-modal-root");
  if (activeCleanup) {
    activeCleanup();
    activeCleanup = null;
  }
  if (root) clear(root);
}

export function openModal(title, bodyBuilder, { wide = false, onClose = null } = {}) {
  closeModal();
  const root = document.getElementById("studio-modal-root");
  if (!root) return;

  const closeBtn = h("button", { type: "button", class: "btn-ghost btn-sm", "aria-label": "關閉", onClick: closeModal }, "✕ 關閉");
  const header = h("div", { class: "row-between" }, h("h2", null, title), closeBtn);
  const content = typeof bodyBuilder === "function" ? bodyBuilder(closeModal) : bodyBuilder;
  const dialog = h("div", { class: `modal-dialog${wide ? " wide" : ""}`, role: "dialog", "aria-modal": "true", "aria-label": title }, header, content);
  const backdrop = h("div", {
    class: "modal-backdrop",
    onClick: (e) => {
      if (e.target === backdrop) closeModal();
    },
  }, dialog);

  const onKey = (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
      closeModal();
    }
  };
  document.addEventListener("keydown", onKey);
  activeCleanup = () => {
    document.removeEventListener("keydown", onKey);
    if (onClose) onClose();
  };

  root.appendChild(backdrop);
  const firstInput = dialog.querySelector("input, textarea, select, button.btn-primary");
  (firstInput || closeBtn).focus();
}

export function withReviewer(callback) {
  const current = (store.reviewer || "").trim();
  if (current) {
    callback(current);
    return;
  }
  let inputEl;
  openModal("輸入審閱者姓名", (close) => {
    inputEl = h("input", { type: "text", maxlength: "120", required: true, placeholder: "例如：導演或美術指導姓名", autocomplete: "name" });
    const form = h("form", {
      class: "stack",
      onSubmit: (e) => {
        e.preventDefault();
        const name = inputEl.value.trim();
        if (!name) return;
        setReviewer(name);
        close();
        callback(name);
      },
    },
    h("p", { class: "muted" }, "採納、退修與驗收紀錄會保留審閱者署名（本機記憶）。"),
    h("label", null, "審閱者姓名", inputEl),
    h("div", { class: "row-between" },
      h("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
      h("button", { type: "submit", class: "btn-primary" }, "確認並繼續")
    ));
    return form;
  });
}
