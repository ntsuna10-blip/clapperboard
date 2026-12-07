/** Stage 05 & Global Deliveries: MP4 Screening Theater, Technical QC, Audio Check & Acceptance. */
import { api } from "../lib/api.js";
import { clear, copyText, fmtTime, h, pill, shortHash } from "../lib/dom.js";
import { withReviewer } from "../lib/modal.js";
import { pushToast } from "../lib/state.js";

function renderDeliveryDetail(detail, onUpdated, navigate) {
  const qcPass = Boolean(detail.technical_qc?.pass);
  const accStatus = detail.acceptance?.status || "UNVERIFIED";
  const accTone = accStatus === "ACCEPTED" ? "pass" : accStatus === "REJECTED" ? "fail" : "warn";

  // Left: Screening Player + Action Dock
  const screen = h("div", { class: "theater-screen" },
    detail.video_url
      ? h("video", {
          controls: true,
          preload: "metadata",
          playsinline: true,
          src: detail.video_url,
          ...(detail.cover_url ? { poster: detail.cover_url } : {}),
          "aria-label": `${detail.work} 成片播放器`,
        })
      : h("div", { class: "frame-surface" }, h("p", { class: "notice tone-fail" }, "交付 MP4 檔案無法驗證或遺失。"))
  );

  const hashCopyBtn = h("button", {
    type: "button",
    class: "btn-ghost btn-sm mono",
    onClick: (e) => copyText(detail.id, e.currentTarget),
  }, `收據 SHA-256 ${shortHash(detail.id, 12)} (複製)`);

  const actionBar = h("div", { class: "panel row-between" },
    h("div", { class: "row-flex" },
      detail.download_url
        ? h("a", { class: "btn-primary", href: detail.download_url, download: "", style: { padding: "8px 14px", borderRadius: "7px", textDecoration: "none", fontWeight: "650" } }, "⬇ 下載 MP4")
        : null,
      detail.video_url
        ? h("button", {
            type: "button",
            class: "btn-secondary",
            onClick: async () => {
              try {
                const res = await api.post(`/api/deliveries/${detail.id}/open-folder`, {});
                pushToast(`已開啟資料夾：${res.path}`, "pass");
              } catch (err) {
                pushToast(err.message, "warn");
              }
            },
          }, "開啟成片資料夾")
        : null,
      detail.cover_url
        ? h("a", { class: "btn-secondary", href: detail.cover_url, target: "_blank", style: { padding: "7px 11px", borderRadius: "7px", textDecoration: "none", border: "1px solid var(--border-control)", color: "var(--ink-primary)" } }, "檢視封面")
        : null
    ),
    hashCopyBtn
  );

  const leftCol = h("div", { class: "stack" }, screen, actionBar);

  // Right: QC, Audio & User Acceptance Inspector
  const checks = Object.entries(detail.technical_qc?.checks || {});
  const qcCard = h("section", { class: "panel stack-sm" },
    h("div", { class: "row-between" },
      h("h3", null, "技術品檢 (Technical QC)"),
      pill(qcPass ? "PASS" : "FAIL", qcPass ? "pass" : "fail")
    ),
    detail.state !== "COMPLETED"
      ? h("p", { class: "notice tone-fail" }, `產物完整性異常：${detail.first_error || detail.state}`)
      : pill("產物完整性 · COMPLETED", "pass"),
    detail.latest_attempt
      ? h("p", { class: "notice tone-fail" }, `最近異常 (${detail.latest_attempt.state})：${detail.latest_attempt.first_error}`)
      : null,
    checks.length
      ? h("details", null,
          h("summary", null, `檢視 ${checks.length} 項檢查明細`),
          h("ul", { class: "stack-sm", style: { marginTop: "8px" } },
            ...checks.map(([k, v]) => h("li", { class: "mono" }, `${k}: ${v}`))
          )
        )
      : null
  );

  const audio = detail.audio_check;
  const audioCard = h("section", { class: "panel stack-sm" },
    h("div", { class: "row-between" },
      h("h3", null, "音訊響度檢核"),
      pill(detail.audio_check_status || "UNVERIFIED", audio ? "pass" : "missing")
    ),
    audio
      ? h("div", { class: "stack-sm" },
          h("p", { class: "mono" }, `LUFS: ${audio.integrated_lufs ?? "未量得"} · 真峰值: ${audio.true_peak_dbtp ?? "未量得"} dBTP`),
          ...(audio.warnings || []).map((w) => h("p", { class: "notice tone-warn" }, w))
        )
      : h("div", { class: "row-between" },
          h("span", { class: "muted" }, detail.audio_check_error || "尚未針對此 MP4 量測音訊響度。"),
          detail.video_url
            ? h("button", {
                type: "button",
                class: "btn-secondary btn-sm",
                onClick: async () => {
                  try {
                    const updated = await api.post(`/api/deliveries/${detail.id}/measure`, {});
                    pushToast("已完成交付成片音訊量測", "pass");
                    onUpdated(updated);
                  } catch (err) {
                    pushToast(err.message, "fail");
                  }
                },
              }, "量測此成片音訊")
            : null
        )
  );

  const noteIn = h("textarea", { rows: "2", maxlength: "2000", placeholder: "輸入使用者驗收或退修意見…" });
  const submitAccept = (decision) => {
    const note = noteIn.value.trim();
    if (!note) {
      pushToast("請填寫驗收備註", "warn");
      return;
    }
    withReviewer(async (reviewer) => {
      try {
        const updated = await api.post(`/api/deliveries/${detail.id}/review`, {
          decision,
          reviewer,
          note,
        });
        pushToast(decision === "ACCEPT" ? "已正式驗收通過成片" : "已退回成片", decision === "ACCEPT" ? "pass" : "warn");
        onUpdated(updated);
      } catch (err) {
        pushToast(err.message, "fail");
      }
    });
  };

  const accCard = h("section", { class: "panel stack" },
    h("div", { class: "row-between" },
      h("h3", null, "使用者驗收判決"),
      pill(accStatus, accTone)
    ),
    detail.history?.length
      ? h("ol", { class: "history-list" },
          ...detail.history.map((item) => h("li", { class: "history-item" },
            h("div", { class: "row-between" },
              h("strong", null, `${item.status} · ${item.by}`),
              h("span", { class: "mono dim" }, fmtTime(item.at))
            ),
            h("p", null, item.note)
          ))
        )
      : h("p", { class: "muted" }, "尚無使用者驗收紀錄。"),
    (accStatus !== "UNVERIFIED" && detail.can_review)
      ? h("div", { class: "stack-sm" },
          h("label", null, "驗收備註", noteIn),
          h("div", { class: "row-flex" },
            h("button", { type: "button", class: "btn-primary", onClick: () => submitAccept("ACCEPT") }, "● 接受成片"),
            h("button", { type: "button", class: "btn-danger", onClick: () => submitAccept("REJECT") }, "✕ 退回成片")
          )
        )
      : null
  );

  return h("div", { class: "theater-grid" }, leftCol, h("div", { class: "stack" }, qcCard, audioCard, accCard));
}

export function renderStageDeliver(container, ctx) {
  const { data, navigate, queryState } = ctx;
  const deliveries = data.deliveries || [];
  let selectedId = queryState.deliveryId || deliveries[0]?.id || null;
  let activeDetail = deliveries.find((d) => d.id === selectedId) || deliveries[0] || null;

  async function selectDelivery(id) {
    selectedId = id;
    queryState.deliveryId = id;
    try {
      activeDetail = await api.get(`/api/deliveries/${id}`);
      draw();
    } catch (err) {
      pushToast(err.message, "fail");
    }
  }

  function draw() {
    clear(container);
    const wrap = h("div", { class: "page-wrap" });

    if (!deliveries.length) {
      wrap.appendChild(h("section", { class: "panel stack" },
        h("h2", null, "尚無正式交付成片"),
        h("p", { class: "muted" }, "請先於「04 組片與混音」完成逐鏡採納檢查，並點擊「組片並輸出正式 MP4」。"),
        h("div", { class: "row-flex" },
          h("button", { type: "button", class: "btn-primary", onClick: () => navigate(`/work/${data.work_id}/assemble`) }, "前往組片輸出 MP4 →")
        )
      ));
      container.appendChild(wrap);
      return;
    }

    const versionBar = h("div", { class: "panel stack-sm" },
      h("div", { class: "row-between" },
        h("h2", null, `已交付版本（${deliveries.length}）`),
        h("span", { class: "dim" }, "點選版本切換放映與驗收")
      ),
      h("div", { class: "row-flex" },
        ...deliveries.map((d) => {
          const isSelected = activeDetail && d.id === activeDetail.id;
          return h("button", {
            type: "button",
            class: isSelected ? "btn-primary btn-sm" : "btn-secondary btn-sm",
            onClick: () => selectDelivery(d.id),
          }, `${d.job_id} · ${d.acceptance.status}`);
        })
      )
    );
    wrap.appendChild(versionBar);

    if (activeDetail) {
      wrap.appendChild(renderDeliveryDetail(activeDetail, (updated) => {
        activeDetail = updated;
        const idx = deliveries.findIndex((x) => x.id === updated.id);
        if (idx >= 0) deliveries[idx] = updated;
        draw();
      }, navigate));
    }
    container.appendChild(wrap);
  }

  draw();
}

export async function renderDeliveriesLibrary(container, { navigate }) {
  let list = [];
  let selected = null;
  let filterWork = "";

  async function load(workFilter = "") {
    const query = workFilter ? `?work=${encodeURIComponent(workFilter)}` : "";
    const res = await api.get(`/api/deliveries${query}`);
    list = res.deliveries || [];
    if (list.length) {
      selected = await api.get(`/api/deliveries/${list[0].id}`);
    } else {
      selected = null;
    }
    draw();
  }

  function draw() {
    clear(container);
    const wrap = h("div", { class: "page-wrap" });

    const workInput = h("input", { type: "text", value: filterWork, placeholder: "依作品 ID 篩選…" });
    const header = h("div", { class: "lobby-hero" },
      h("div", null, h("h1", null, "正式交付成片庫"), h("p", { class: "muted" }, "放映所有已交付 MP4、核對品檢與雜湊收據、完成使用者驗收。")),
      h("form", {
        class: "row-flex",
        onSubmit: (e) => {
          e.preventDefault();
          filterWork = workInput.value.trim();
          load(filterWork);
        },
      }, workInput, h("button", { type: "submit", class: "btn-secondary" }, "篩選"))
    );
    wrap.appendChild(header);

    if (!list.length) {
      wrap.appendChild(h("div", { class: "panel" }, h("p", { class: "muted" }, "尚無符合條件的正式交付記錄。")));
      container.appendChild(wrap);
      return;
    }

    const table = h("section", { class: "panel" },
      h("table", { class: "data-table" },
        h("thead", null, h("tr", null, h("th", null, "作品"), h("th", null, "交付"), h("th", null, "日期"), h("th", null, "技術 QC"), h("th", null, "產物完整性"), h("th", null, "使用者驗收"))),
        h("tbody", null, ...list.map((d) =>
          h("tr", {
            style: { cursor: "pointer", background: selected?.id === d.id ? "var(--accent-soft)" : "transparent" },
            onClick: async () => {
              selected = await api.get(`/api/deliveries/${d.id}`);
              draw();
            },
          },
          h("td", { class: "mono" }, d.work),
          h("td", { class: "mono" }, d.job_id),
          h("td", { class: "mono" }, d.created_at),
          h("td", null, pill(d.technical_qc?.pass ? "PASS" : "FAIL", d.technical_qc?.pass ? "pass" : "fail")),
          h("td", null, d.state),
          h("td", null, pill(d.acceptance?.status || "UNVERIFIED", d.acceptance?.status === "ACCEPTED" ? "pass" : "warn")))
        ))
      )
    );
    wrap.appendChild(table);

    if (selected) {
      wrap.appendChild(h("div", { class: "row-between" },
        h("h2", null, `${selected.work} · ${selected.job_id}`),
        h("button", { type: "button", class: "btn-secondary btn-sm", onClick: () => navigate(`/work/${selected.work}`) }, "開啟作品工作台 →")
      ));
      wrap.appendChild(renderDeliveryDetail(selected, (updated) => {
        selected = updated;
        draw();
      }, navigate));
    }
    container.appendChild(wrap);
  }

  await load();
}
