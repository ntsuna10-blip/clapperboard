/** XSS-safe DOM helpers & formatting utilities. */

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  if (props) {
    for (const [key, val] of Object.entries(props)) {
      if (val === undefined || val === null || val === false) continue;
      if (key === "class" || key === "className") {
        el.className = val;
      } else if (key === "dataset" && typeof val === "object") {
        for (const [dk, dv] of Object.entries(val)) {
          if (dv !== undefined && dv !== null) el.dataset[dk] = String(dv);
        }
      } else if (key === "style" && typeof val === "object") {
        for (const [sk, sv] of Object.entries(val)) {
          if (sv !== undefined && sv !== null) {
            if (sk.startsWith("--")) el.style.setProperty(sk, String(sv));
            else el.style[sk] = String(sv);
          }
        }
      } else if (key.startsWith("on") && typeof val === "function") {
        el.addEventListener(key.slice(2).toLowerCase(), val);
      } else if (key === "value" && ("value" in el)) {
        el.value = String(val);
      } else if (key === "checked" && ("checked" in el)) {
        el.checked = Boolean(val);
      } else if (key === "disabled") {
        el.disabled = Boolean(val);
      } else if (val === true) {
        el.setAttribute(key, "");
      } else {
        el.setAttribute(key, String(val));
      }
    }
  }
  appendChildren(el, children);
  return el;
}

function appendChildren(parent, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false || child === true) continue;
    if (Array.isArray(child)) {
      appendChildren(parent, child);
    } else if (child instanceof Node) {
      parent.appendChild(child);
    } else {
      parent.appendChild(document.createTextNode(String(child)));
    }
  }
}

export function svgEl(tag, attrs = {}, ...children) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) el.setAttribute(k, String(v));
  }
  for (const child of children) {
    if (child) el.appendChild(child);
  }
  return el;
}

export function clapperMarkSvg() {
  return svgEl(
    "svg",
    { viewBox: "0 0 24 24", width: "22", height: "22", class: "clapper-mark", "aria-hidden": "true" },
    svgEl("rect", { x: "3", y: "8", width: "18", height: "13", rx: "2", fill: "none", stroke: "currentColor", "stroke-width": "1.7" }),
    svgEl("path", { d: "M3 8 L20.5 4 L21 7 L4 11 Z", fill: "currentColor", opacity: "0.9" }),
    svgEl("path", { d: "M7 6.8 L9.5 10.2 M12.5 5.6 L15 9", stroke: "#0A0B0D", "stroke-width": "1.6", "stroke-linecap": "round" })
  );
}

export function pill(label, tone = "neutral") {
  const marks = { pass: "●", warn: "▲", fail: "✕", lock: "◆", missing: "◇", active: "●", neutral: "○" };
  return h(
    "span",
    { class: `pill tone-${tone}` },
    h("span", { class: "pill-mark", "aria-hidden": "true" }, marks[tone] || "○"),
    " ",
    label
  );
}

export function fmtDuration(sec) {
  if (typeof sec !== "number" || Number.isNaN(sec)) return "—";
  return Number.isInteger(sec) ? `${sec}s` : `${sec.toFixed(2)}s`;
}

export function fmtTime(iso) {
  if (!iso) return "";
  return String(iso).replace("T", " ").replace("+00:00", " UTC");
}

export function shortHash(sha, len = 8) {
  return sha ? String(sha).slice(0, len) : "—";
}

export async function copyText(text, triggerEl) {
  try {
    await navigator.clipboard.writeText(text);
    if (triggerEl) {
      const prev = triggerEl.textContent;
      triggerEl.textContent = "已複製";
      setTimeout(() => { triggerEl.textContent = prev; }, 1400);
    }
    return true;
  } catch {
    return false;
  }
}

export function commandBlock(cmd) {
  const copyBtn = h("button", {
    type: "button",
    class: "btn btn-ghost btn-sm",
    onClick: () => copyText(cmd, copyBtn),
  }, "複製命令");
  return h("div", { class: "command-box" }, h("code", { class: "mono" }, cmd), copyBtn);
}
