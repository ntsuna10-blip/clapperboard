/** Stage 03: Formal Render Deck — Trigger, Monitor Progress, Cancel & Frame-Patch. */
import { api } from "../lib/api.js";
import { commandBlock, h, pill } from "../lib/dom.js";
import { pushToast } from "../lib/state.js";

export function renderStageRender(container, ctx) {
  const { data, refresh, navigate, queryState, setQueryState } = ctx;
  const { work_id, takes, active_take, render_status, shots, job } = data;
  const runningJob = job && job.state === "running";
  const rs = render_status || {};
  const isRendering = rs.state === "RUNNING" || rs.state === "QUEUED";
  const isDone = rs.state === "REVIEW_REQUIRED";
  const frames = rs.progress?.frames;
  const pct = frames && frames[1] ? Math.round((frames[0] / frames[1]) * 100) : (isDone ? 100 : 0);

  const wrap = h("div", { class: "page-wrap" });

  const takeSel = h("select");
  if (!takes.length) takeSel.appendChild(h("option", { value: "" }, "尚無試拍 take"));
  for (const t of takes) takeSel.appendChild(h("option", { value: t.name, selected: t.name === active_take }, t.name));
  takeSel.addEventListener("change", () => {
    setQueryState({ take: takeSel.value });
    refresh();
  });

  const adoptedCount = shots.filter((s) => s.accepted).length;
  const statusPill = isDone
    ? pill("渲染完成 · 可組片", "pass")
    : rs.state === "QUEUED"
      ? pill("等待共用 GPU 佇列", "warn")
      : rs.state === "RUNNING"
        ? pill("Blender / 生成引擎渲染中", "active")
        : rs.state === "ERROR" || rs.first_error
          ? pill("渲染發生錯誤", "fail")
          : pill(rs.state || "尚未啟動渲染", "neutral");

  const startBtn = h("button", {
    type: "button",
    class: "btn-primary",
    disabled: !active_take || runningJob || isRendering,
    onClick: async () => {
      try {
        await api.post(`/api/works/${work_id}/stage/render`, { take: active_take });
        pushToast(`已啟動 ${active_take} 正式渲染`, "pass");
        await refresh();
      } catch (err) {
        pushToast(err.message, "fail");
      }
    },
  }, isDone ? "重新檢查或接續渲染" : "開始正式渲染");

  const cancelBtn = isRendering
    ? h("button", {
        type: "button",
        class: "btn-danger",
        onClick: async () => {
          try {
            await api.post(`/api/works/${work_id}/stage/cancel`, { take: active_take });
            pushToast("已送出取消渲染請求", "warn");
            await refresh();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        },
      }, "停止渲染")
    : null;

  const autoChainBtn = h("button", {
    type: "button",
    class: "btn-secondary",
    disabled: !active_take || runningJob || isRendering,
    onClick: async () => {
      try {
        await api.post(`/api/works/${work_id}/production/start`, { take: active_take });
        pushToast("已接續執行渲染直到輸出成片 MP4", "pass");
        await refresh();
      } catch (err) {
        pushToast(err.message, "fail");
      }
    },
  }, "一鍵接續至 MP4 交付");

  const monitorPanel = h("section", { class: "panel stack" },
    h("div", { class: "row-between" },
      h("div", null,
        h("h2", null, "正式影格渲染控制台"),
        h("p", { class: "muted" }, "背景獨立程序執行，可隨時安全停止並從已完成影格接續。")
      ),
      statusPill
    ),
    h("div", { class: "row-flex" },
      h("label", null, "渲染目標 Take", takeSel),
      pill(`分鏡採納 ${adoptedCount}/${shots.length}`, adoptedCount === shots.length && shots.length ? "pass" : "warn"),
      rs.pid ? pill(`PID ${rs.pid}`, "neutral") : null
    ),
    (frames || isDone)
      ? h("div", { class: "stack-sm" },
          h("div", { class: "row-between" },
            h("span", { class: "muted" }, "影格進度"),
            h("span", { class: "mono" }, frames ? `${frames[0]} / ${frames[1]} 幀 (${pct}%)` : "100%")
          ),
          h("div", { class: "progress-track" }, h("div", { class: "progress-fill", style: { width: `${pct}%` } }))
        )
      : null,
    rs.first_error ? h("p", { class: "notice tone-fail" }, rs.first_error) : null,
    isDone
      ? h("div", { class: "notice tone-pass row-between" },
          h("span", null, `${active_take} 影格已全數就緒，可前往下一階段進行組片與輸出 MP4。`),
          h("button", { type: "button", class: "btn-primary btn-sm", onClick: () => navigate(`/work/${work_id}/assemble`) }, "前往組片與混音 →")
        )
      : null,
    h("div", { class: "row-flex" }, startBtn, cancelBtn, autoChainBtn)
  );
  wrap.appendChild(monitorPanel);

  // Partial Frame-Patch Drawer
  const baseSel = h("select", null, h("option", { value: "" }, "選擇基準 take"));
  for (const t of takes) baseSel.appendChild(h("option", { value: t.name }, t.name));
  const frameRangeIn = h("input", { type: "text", placeholder: "例如 12-36" });
  const patchPanel = h("details", { class: "panel" },
    h("summary", null, "局部影格重算（沿用基準 Take 並只渲染指定幀區間）"),
    h("div", { class: "stack", style: { marginTop: "12px" } },
      h("div", { class: "grid-2" },
        h("label", null, "基準 Take", baseSel),
        h("label", null, "重算影格範圍（含首尾）", frameRangeIn)
      ),
      h("div", { class: "row-flex" },
        h("button", {
          type: "button",
          class: "btn-secondary",
          disabled: !active_take || runningJob,
          onClick: async () => {
            if (!baseSel.value || !frameRangeIn.value.trim()) {
              pushToast("請同時指定基準 Take 與影格範圍", "warn");
              return;
            }
            try {
              await api.post(`/api/works/${work_id}/stage/render`, {
                take: active_take,
                base_take: baseSel.value,
                frames: frameRangeIn.value.trim(),
              });
              pushToast("已啟動局部影格補算", "pass");
              await refresh();
            } catch (err) {
              pushToast(err.message, "fail");
            }
          },
        }, "啟動局部重算")
      ),
      active_take ? commandBlock(`python -m clapperboard render ${work_id} --take ${active_take}`) : null
    )
  );
  wrap.appendChild(patchPanel);
  container.appendChild(wrap);
}
