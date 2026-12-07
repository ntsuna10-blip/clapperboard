/** Lightweight client state, preferences & polling manager. */

function loadPref(key, fallback = null) {
  try {
    const val = localStorage.getItem(key);
    return val === null ? fallback : val;
  } catch {
    return fallback;
  }
}

function savePref(key, val) {
  try {
    localStorage.setItem(key, val);
  } catch {
    // Ignore storage errors in restricted contexts.
  }
}

const listeners = new Set();

export const store = {
  theme: loadPref("studio.theme", "dark") === "light" ? "light" : "dark",
  reviewer: loadPref("studio.reviewer", ""),
  shortcutKeys: loadPref("studio.shortcutKeys", "on") !== "off",
  boot: null,
  toasts: [],
};

document.documentElement.dataset.theme = store.theme;

export function setTheme(next) {
  store.theme = next === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = store.theme;
  savePref("studio.theme", store.theme);
  notify();
}

export function setReviewer(name) {
  store.reviewer = String(name || "");
  savePref("studio.reviewer", store.reviewer);
  notify();
}

export function setShortcutKeys(enabled) {
  store.shortcutKeys = Boolean(enabled);
  savePref("studio.shortcutKeys", store.shortcutKeys ? "on" : "off");
  notify();
}

let toastSeq = 0;
export function pushToast(message, tone = "pass", durationMs = 3600) {
  const id = ++toastSeq;
  store.toasts = [...store.toasts, { id, message, tone }];
  notify();
  if (durationMs > 0) {
    setTimeout(() => {
      store.toasts = store.toasts.filter((t) => t.id !== id);
      notify();
    }, durationMs);
  }
}

export function dismissToast(id) {
  store.toasts = store.toasts.filter((t) => t.id !== id);
  notify();
}

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function notify() {
  for (const fn of listeners) fn(store);
}

/** Single active polling manager so view transitions cleanly stop prior timers. */
let activePoller = null;

export function setPoller(fn, intervalMs = 2000) {
  stopPoller();
  let stopped = false;
  let timer = null;
  const tick = async () => {
    if (stopped) return;
    try {
      const keepGoing = await fn();
      if (!stopped && keepGoing !== false) {
        timer = setTimeout(tick, intervalMs);
      }
    } catch {
      if (!stopped) timer = setTimeout(tick, intervalMs * 2);
    }
  };
  timer = setTimeout(tick, intervalMs);
  activePoller = () => {
    stopped = true;
    if (timer) clearTimeout(timer);
  };
  return activePoller;
}

export function stopPoller() {
  if (activePoller) {
    activePoller();
    activePoller = null;
  }
}
