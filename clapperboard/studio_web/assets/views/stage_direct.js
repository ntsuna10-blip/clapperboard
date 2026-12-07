/** Stage 01: Script, Storyboard, AI Shot Revision & Director/External Settings. */
import { api } from "../lib/api.js";
import { clear, copyText, fmtDuration, fmtTime, h, pill, shortHash } from "../lib/dom.js";
import { pushToast } from "../lib/state.js";

export function renderStageDirect(container, ctx) {
  const { data, refresh, navigate } = ctx;
  const { work_id, spec, shots, director, external } = data;
  const locked = spec.locked;
  const running = data.job && data.job.state === "running";
  const isFallback = Boolean(
    director?.result === "FALLBACK" ||
    (data.job?.stage === "direct" && data.job?.state === "done" && data.job?.result?.status === "FALLBACK")
  );

  const wrap = h("div", { class: "page-wrap" });

  // 0. Explicit Director Fallback Alert (never look like normal success)
  if (isFallback) {
    const fb = director?.fallback || data.job?.result?.fallback || null;
    const receipt = director?.receipt || null;
    wrap.appendChild(h("section", { class: "panel fallback-panel stack", role: "alert" },
      h("div", { class: "row-between" },
        h("div", { class: "row-flex" },
          pill("FALLBACK · 導演降級警示", "fail"),
          h("h2", null, "目前分鏡由內建幾何模板降級產出（非正常 AI 導演成功）")
        ),
        h("button", {
          type: "button",
          class: "btn-secondary btn-sm",
          onClick: () => navigate("/settings/deps"),
        }, "檢查導演模型與端點")
      ),
      fb?.error
        ? h("p", { class: "notice tone-fail" }, `降級錯誤：${fb.error}`)
        : h("p", { class: "notice tone-fail" }, "導演結果標記為 FALLBACK，但收據未通過 SHA-256 驗證或未提供錯誤明細，請勿視為正常成功。"),
      fb?.endpoint
        ? h("p", { class: "mono muted" }, `失敗端點：${fb.endpoint}`)
        : null,
      receipt
        ? h("div", { class: "history-item stack-sm" },
            h("div", { class: "row-between" },
              h("strong", null, "導演降級收據證據"),
              receipt.sha256 ? h("span", { class: "mono dim" }, `SHA-256 ${shortHash(receipt.sha256, 16)}`) : null
            ),
            h("code", { class: "mono ref-code" }, receipt.path),
            h("div", { class: "row-flex" },
              h("button", {
                type: "button",
                class: "btn-ghost btn-sm",
                onClick: (e) => copyText(receipt.path, e.currentTarget),
              }, "複製收據路徑"),
              receipt.sha256
                ? h("button", {
                    type: "button",
                    class: "btn-ghost btn-sm",
                    onClick: (e) => copyText(receipt.sha256, e.currentTarget),
                  }, "複製 SHA-256")
                : null,
              h("a", {
                class: "btn-secondary btn-sm link-btn",
                href: `/api/works/${work_id}`,
                target: "_blank",
                rel: "noopener",
              }, "檢視作品與收據 JSON"),
              h("a", {
                class: "btn-secondary btn-sm link-btn",
                href: `/work/${work_id}?view=theater`,
                onClick: (e) => { e.preventDefault(); navigate(`/work/${work_id}?view=theater`); },
              }, "前往劇場檢視計畫狀態")
            )
          )
        : h("div", { class: "row-flex" },
            h("a", {
              class: "btn-secondary btn-sm link-btn",
              href: `/api/works/${work_id}`,
              target: "_blank",
              rel: "noopener",
            }, "檢視作品 API 狀態")
          )
    ));
  }

  // 1. Film Brief & Primary Director Action
  const premiseInput = h("textarea", { rows: "2", maxlength: "600", value: spec.premise || "", placeholder: "一句話題材或核心敘事…" });
  const fallbackCheck = h("input", { type: "checkbox" });
  const directBtn = h("button", {
    type: "button",
    class: "btn-primary",
    disabled: running,
    onClick: async () => {
      try {
        await api.post(`/api/works/${work_id}/stage/direct`, {
          premise: premiseInput.value.trim(),
          allow_fallback: fallbackCheck.checked,
        });
        pushToast("已送出 AI 導演分鏡建景工作", "pass");
        await refresh();
      } catch (err) {
        pushToast(err.message, "fail");
      }
    },
  }, spec.has_storyboard ? "重新規劃分鏡與場景" : "由 AI 導演生成分鏡與場景");

  const autoBtn = h("button", {
    type: "button",
    class: "btn-secondary",
    disabled: running,
    onClick: async () => {
      try {
        await api.post(`/api/works/${work_id}/production/start`, {});
        pushToast("已啟動全自動製片至 MP4 交付", "pass");
        await refresh();
      } catch (err) {
        pushToast(err.message, "fail");
      }
    },
  }, "一鍵全自動產片至 MP4");

  const briefPanel = h("section", { class: "panel stack" },
    h("div", { class: "row-between" },
      h("div", null,
        h("h2", null, "劇本與鎖定規格"),
        h("p", { class: "muted" }, "鎖定片長、解析度與影格率會在全片流程維持一致，不隨重拍漂移。")
      ),
      h("div", { class: "row-flex" },
        pill(`${locked.width} × ${locked.height}`, "neutral"),
        pill(`${locked.fps} fps`, "neutral"),
        pill(`${fmtDuration(spec.duration_seconds)} (${locked.frames} 幀)`, "neutral"),
        isFallback
          ? pill("降級模板分鏡 · FALLBACK", "fail")
          : pill(spec.has_storyboard ? "分鏡已建立" : "尚未建立分鏡", spec.has_storyboard ? "pass" : "warn")
      )
    ),
    h("label", null, "核心題材", premiseInput),
    h("div", { class: "row-between" },
      h("label", { class: "inline-check" }, fallbackCheck, "端點離線時允許使用內建幾何分鏡模板"),
      h("div", { class: "row-flex" },
        shots.length ? h("button", { type: "button", class: "btn-ghost", onClick: () => navigate(`/work/${work_id}/review`) }, "前往試拍與審閱 →") : null,
        autoBtn,
        directBtn
      )
    )
  );
  wrap.appendChild(briefPanel);

  // 2. Shot Breakdown Cards
  const shotsPanel = h("section", { class: "panel stack" },
    h("div", { class: "panel-head" },
      h("h2", null, `分鏡表（${shots.length} 鏡）`),
      director.basalt_status ? pill(director.basalt_status.label, director.basalt_status.state === "pending" ? "warn" : "neutral") : null
    )
  );
  if (!shots.length) {
    shotsPanel.appendChild(h("p", { class: "muted" }, "目前尚無分鏡鏡頭。請先點擊上方「由 AI 導演生成分鏡與場景」。"));
  } else {
    const grid = h("div", { class: "grid-2" });
    for (const shot of shots) {
      const noteInput = h("input", {
        type: "text",
        maxlength: "600",
        disabled: shot.locked,
        placeholder: shot.locked ? "此鏡已鎖定，請先至審閱室解鎖後再修訂" : "輸入此鏡構圖或動作修訂指示…",
      });
      const reviseBtn = h("button", {
        type: "button",
        class: "btn-secondary btn-sm",
        disabled: running || shot.locked,
        onClick: async () => {
          const note = noteInput.value.trim();
          if (!note) {
            pushToast("請輸入單鏡修改指示", "warn");
            return;
          }
          try {
            await api.post(`/api/works/${work_id}/stage/direct`, { shot: shot.id, note });
            pushToast(`已送出 ${shot.id} 的 AI 分鏡修訂`, "pass");
            await refresh();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        },
      }, shot.locked ? "已鎖定" : "單鏡修訂");
      const span = (typeof shot.start_frame === "number" && typeof shot.end_frame === "number")
        ? `[${shot.start_frame}, ${shot.end_frame + 1}) · ${fmtDuration(shot.duration_seconds)}`
        : "時間未定";
      grid.appendChild(h("article", { class: `history-item stack-sm${shot.locked ? " locked-card" : ""}` },
        h("div", { class: "row-between" },
          h("strong", { class: "mono" }, shot.id),
          h("div", { class: "row-flex" },
            h("span", { class: "mono muted" }, span),
            shot.locked ? pill("已鎖定", "lock") : null
          )
        ),
        h("p", null, shot.description || "無鏡頭描述"),
        shot.locked
          ? h("div", { class: "row-between notice tone-lock" },
              h("span", null, "◆ 此鏡已鎖定，單鏡 AI 修訂已保護停用。"),
              h("button", {
                type: "button",
                class: "btn-ghost btn-sm",
                onClick: () => navigate(`/work/${work_id}/review`),
              }, "前往審閱室解鎖")
            )
          : null,
        h("div", { class: "row-flex" }, noteInput, reviseBtn)
      ));
    }
    shotsPanel.appendChild(grid);
  }
  wrap.appendChild(shotsPanel);

  // 3. AI Director Consultation
  const taskSelect = h("select", { name: "task" });
  for (const [key, label] of Object.entries(director.consult_tasks || {})) {
    taskSelect.appendChild(h("option", { value: key }, label));
  }
  const stillSelect = h("select", { name: "still" }, h("option", { value: "" }, "不附加畫面"));
  for (const shot of shots) {
    if (shot.current_still) {
      stillSelect.appendChild(h("option", { value: shot.id }, `${shot.id} (${data.active_take})`));
    }
  }
  const consultPrompt = h("textarea", { rows: "2", maxlength: "4000", placeholder: "詢問劇本節奏、鏡頭調度、光影配色或局部修復建議…" });
  const consultForm = h("form", {
    class: "stack",
    onSubmit: async (e) => {
      e.preventDefault();
      if (!consultPrompt.value.trim()) return;
      try {
        await api.post(`/api/works/${work_id}/director/consult`, {
          task: taskSelect.value,
          still: stillSelect.value,
          take: data.active_take || "",
          prompt: consultPrompt.value.trim(),
        });
        consultPrompt.value = "";
        pushToast("AI 導演已回覆並留存收據", "pass");
        await refresh();
      } catch (err) {
        pushToast(err.message, "fail");
      }
    },
  },
  h("div", { class: "grid-2" },
    h("label", null, "諮詢任務", taskSelect),
    h("label", null, "附加代表幀（選填）", stillSelect)
  ),
  h("label", null, "提問內容", consultPrompt),
  h("div", { class: "row-between" },
    h("span", { class: "dim" }, `目前主導演：${director.provider || "未設定"}`),
    h("button", { type: "submit", class: "btn-secondary" }, "送出導演諮詢")
  ));

  const consultHistory = (director.recent_consults || []).length
    ? h("div", { class: "stack-sm" },
        ...(director.recent_consults || []).map((c) =>
          h("div", { class: "history-item" },
            h("div", { class: "row-between" },
              h("strong", null, c.task_label),
              h("span", { class: "mono dim" }, fmtTime(c.updated_at))
            ),
            h("p", null, c.answer)
          )
        )
      )
    : null;

  wrap.appendChild(h("section", { class: "panel stack" },
    h("h2", null, "AI 導演諮詢室"),
    consultForm,
    consultHistory
  ));

  // 4. Collapsible Director Routing & External Quotas
  const settingsDrawer = h("details", { class: "panel" },
    h("summary", null, `導演路由與外部服務額度 · 主導演 ${director.provider || "未知"} · 視覺後端 ${external.backend}`)
  );
  const drawerBody = h("div", { class: "stack", style: { marginTop: "14px" } });

  if (!director.editable) {
    drawerBody.appendChild(h("p", { class: "notice tone-warn" }, `導演設定目前無法編輯：${director.error}`));
  } else {
    const dirSelect = h("select");
    for (const name of director.available_providers || []) {
      dirSelect.appendChild(h("option", { value: name, selected: name === director.provider }, name));
    }
    drawerBody.appendChild(h("div", { class: "row-flex" },
      h("label", null, "主導演供應者", dirSelect),
      h("button", {
        type: "button",
        class: "btn-secondary",
        onClick: async () => {
          try {
            const res = await api.post(`/api/works/${work_id}/director`, { provider: dirSelect.value });
            pushToast(res.message, "pass");
            await refresh();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        },
      }, "切換主導演")
    ));

    const delGrid = h("div", { class: "grid-2" });
    for (const [task, currentProv] of Object.entries(director.delegates || {})) {
      const sel = h("select", null, h("option", { value: "" }, "採用預設路由"));
      const isBasaltTask = (director.basalt_delegatable || []).includes(task);
      for (const name of director.auxiliary_providers || []) {
        if (isBasaltTask === (name === "local-qwen4-basalt")) {
          sel.appendChild(h("option", { value: name, selected: name === currentProv }, name));
        }
      }
      delGrid.appendChild(h("div", { class: "history-item" },
        h("div", { class: "row-between" },
          h("strong", { class: "mono" }, task),
          h("span", { class: "dim" }, director.delegate_labels?.[task] || "")
        ),
        h("div", { class: "row-flex" },
          sel,
          h("button", {
            type: "button",
            class: "btn-secondary btn-sm",
            onClick: async () => {
              try {
                const res = await api.post(`/api/works/${work_id}/director/delegate`, { task, provider: sel.value });
                pushToast(res.message, "pass");
                await refresh();
              } catch (err) {
                pushToast(err.message, "fail");
              }
            },
          }, "儲存委派")
        )
      ));
    }
    drawerBody.appendChild(delGrid);
  }

  if (external.available) {
    const backendSel = h("select", null,
      h("option", { value: "local", selected: external.backend === "local" }, "本機 (local)"),
      h("option", { value: "comfy-cloud", selected: external.backend === "comfy-cloud" }, "Comfy Cloud")
    );
    drawerBody.appendChild(h("div", { class: "row-flex" },
      h("label", null, "視覺後端", backendSel),
      h("button", {
        type: "button",
        class: "btn-secondary",
        onClick: async () => {
          try {
            const res = await api.post(`/api/works/${work_id}/external/backend`, { backend: backendSel.value });
            pushToast(res.message, "pass");
            await refresh();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        },
      }, "儲存視覺後端")
    ));

    const extGrid = h("div", { class: "grid-2" });
    for (const [key, entry] of Object.entries(external.providers || {})) {
      const workLim = h("input", { type: "number", min: "0", step: "any", value: entry.work_limit });
      const dayLim = h("input", { type: "number", min: "0", step: "any", value: entry.day_limit });
      const jobLim = key === "comfy-cloud" ? h("input", { type: "number", min: "0", step: "any", value: entry.max_job_credits }) : null;
      const enCheck = h("input", { type: "checkbox", checked: entry.enabled });
      const trCheck = h("input", { type: "checkbox", checked: entry.allow_transfer });

      extGrid.appendChild(h("div", { class: "history-item stack-sm" },
        h("div", { class: "row-between" },
          h("strong", null, entry.label),
          pill(entry.available ? "金鑰已設定" : "尚未設定金鑰", entry.available ? "pass" : "missing")
        ),
        h("p", { class: "dim" }, entry.note),
        h("p", { class: "mono" }, `作品已用 ${entry.work_used} ${entry.currency} · 今日已用 ${entry.day_used} ${entry.currency}`),
        h("div", { class: "grid-2" },
          h("label", null, `作品額度 (${entry.currency})`, workLim),
          h("label", null, `每日額度 (${entry.currency})`, dayLim),
          jobLim ? h("label", null, `單次上限 (${entry.currency})`, jobLim) : null
        ),
        h("label", { class: "inline-check" }, enCheck, `啟用 ${entry.label}`),
        h("label", { class: "inline-check" }, trCheck, `允許傳送${entry.data_description}`),
        h("button", {
          type: "button",
          class: "btn-secondary btn-sm",
          onClick: async () => {
            try {
              const payload = {
                provider: key,
                enabled: enCheck.checked,
                allow_transfer: trCheck.checked,
                work_limit: workLim.value,
                day_limit: dayLim.value,
              };
              if (jobLim) payload.max_job_credits = jobLim.value;
              const res = await api.post(`/api/works/${work_id}/external/provider`, payload);
              pushToast(res.message, "pass");
              await refresh();
            } catch (err) {
              pushToast(err.message, "fail");
            }
          },
        }, `儲存 ${entry.label} 設定`)
      ));
    }
    drawerBody.appendChild(extGrid);
  }

  settingsDrawer.appendChild(drawerBody);
  wrap.appendChild(settingsDrawer);
  container.appendChild(wrap);
}
