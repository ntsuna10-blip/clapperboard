/** HTTP + JSON + CSRF transport client & browser-bound heartbeat. */

export class ApiError extends Error {
  constructor(message, status, payload = null) {
    super(message);
    this.status = status;
    this.payload = payload;
  }
}

function readMeta(name) {
  const el = document.querySelector(`meta[name="${name}"]`);
  return el ? el.getAttribute("content") || "" : "";
}

const TOKEN = readMeta("studio-token");
const BROWSER_BOUND = readMeta("studio-browser-bound") === "1";

// Strip ?token= from URL immediately so history/copying never leaks it.
(() => {
  const url = new URL(window.location.href);
  if (url.searchParams.has("token")) {
    url.searchParams.delete("token");
    window.history.replaceState(null, "", url.toString());
  }
})();

export function startBrowserHeartbeat() {
  if (!BROWSER_BOUND || !TOKEN) return;
  const tab = (crypto && crypto.randomUUID) ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  const send = (action) => {
    const body = new URLSearchParams({ token: TOKEN, tab, action });
    if (action === "close" && navigator.sendBeacon) {
      navigator.sendBeacon("/api/session", body);
      return;
    }
    fetch("/api/session", { method: "POST", body, keepalive: true }).catch(() => {});
  };
  send("open");
  window.addEventListener("pageshow", () => send("open"));
  window.addEventListener("pagehide", () => send("close"));
  setInterval(() => send("open"), 15000);
}

async function request(method, path, body = undefined) {
  const headers = { Accept: "application/json" };
  const init = { method, headers, credentials: "same-origin" };
  if (method !== "GET" && method !== "HEAD") {
    headers["X-Studio-Token"] = TOKEN;
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body === undefined ? {} : body);
  }
  const response = await fetch(path, init);
  const contentType = response.headers.get("Content-Type") || "";
  let data = null;
  if (contentType.includes("application/json")) {
    data = await response.json().catch(() => null);
  }
  if (!response.ok) {
    const msg = (data && data.error) || `請求失敗（HTTP ${response.status}）`;
    throw new ApiError(msg, response.status, data);
  }
  return data;
}

export const api = {
  token: TOKEN,
  get: (path) => request("GET", path),
  post: (path, body) => request("POST", path, body),
};
