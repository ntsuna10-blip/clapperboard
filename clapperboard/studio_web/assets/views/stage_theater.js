/** Persistent Theater Index View — Snapshot, Search, Scoped Ref Detail (OK/STALE/MISSING) & Diff. */
import { api } from "../lib/api.js";
import { clear, copyText, fmtTime, h, pill, shortHash } from "../lib/dom.js";
import { pushToast } from "../lib/state.js";

const HEX64_RE = /^[0-9a-f]{64}$/;

const DETAIL_STATUS_META = {
  OK: { label: "OK · 權威一致", tone: "pass" },
  STALE: { label: "STALE · 引用已過時", tone: "warn" },
  MISSING: { label: "MISSING · 目標遺失", tone: "fail" },
};

function formatJson(val) {
  try {
    return JSON.stringify(val, null, 2);
  } catch {
    return String(val);
  }
}

function stripPinnedHash(ref) {
  const idx = String(ref || "").indexOf("@");
  return idx > 0 ? ref.slice(0, idx) : String(ref || "");
}

export function renderStageTheater(container, ctx) {
  const { data } = ctx;
  const workId = data.work_id;
  const initialParams = new URL(window.location.href).searchParams;

  const state = {
    loading: false,
    saving: false,
    diffLoading: false,
    error: null,
    payload: null,
    frameInput: initialParams.get("frame") || "",
    qInput: initialParams.get("q") || "",
    kindInput: initialParams.get("kind") || "",
    refInput: initialParams.get("ref") || "",
    entryFilter: "",
    beforeInput: initialParams.get("before") || "",
    afterInput: initialParams.get("after") || "",
    diffResult: null,
    diffError: null,
    lastSaved: null,
  };

  let alive = true;
  let activeReq = 0;

  function buildTheaterUrl({ includeDiffParams = false } = {}) {
    const p = new URLSearchParams();
    if (state.frameInput.trim() !== "") p.set("frame", state.frameInput.trim());
    if (state.qInput.trim() !== "") p.set("q", state.qInput.trim());
    if (state.kindInput.trim() !== "") p.set("kind", state.kindInput.trim());
    if (state.refInput.trim() !== "") p.set("ref", state.refInput.trim());
    if (includeDiffParams && state.beforeInput.trim() !== "") {
      p.set("before", state.beforeInput.trim());
      if (state.afterInput.trim() !== "") p.set("after", state.afterInput.trim());
    }
    const qs = p.toString();
    return `/api/works/${workId}/theater${qs ? `?${qs}` : ""}`;
  }

  async function loadTheater({ showToastOnError = false, includeDiffParams = false } = {}) {
    const frameStr = state.frameInput.trim();
    if (frameStr !== "" && !/^[0-9]{1,9}$/.test(frameStr)) {
      const msg = "幀號必須是非負整數。";
      state.error = msg;
      if (showToastOnError) pushToast(msg, "warn");
      draw();
      return;
    }
    const reqId = ++activeReq;
    state.loading = true;
    state.error = null;
    draw();
    try {
      const res = await api.get(buildTheaterUrl({ includeDiffParams }));
      if (!alive || reqId !== activeReq) return;
      state.payload = res;
      if (res.diff) state.diffResult = res.diff;
    } catch (err) {
      if (!alive || reqId !== activeReq) return;
      state.error = err.message || "無法讀取劇場索引";
      if (showToastOnError) pushToast(state.error, "fail");
    } finally {
      if (alive && reqId === activeReq) {
        state.loading = false;
        draw();
      }
    }
  }

  async function inspectRef(ref) {
    state.refInput = String(ref || "").trim();
    await loadTheater({ showToastOnError: true });
  }

  async function saveWholeSnapshot() {
    if (state.saving) return;
    state.saving = true;
    draw();
    try {
      // Backend contract: POST /theater/snapshot accepts only token (empty JSON body), always saves whole snapshot.
      const res = await api.post(`/api/works/${workId}/theater/snapshot`, {});
      if (!alive) return;
      state.lastSaved = res;
      if (!state.beforeInput && res.snapshot?.sha256) {
        state.beforeInput = res.snapshot.sha256;
      }
      pushToast(`已儲存整份劇場快照 (${shortHash(res.snapshot.sha256, 12)})`, "pass");
      await loadTheater();
    } catch (err) {
      if (!alive) return;
      pushToast(err.message || "儲存劇場快照失敗", "fail");
    } finally {
      if (alive) {
        state.saving = false;
        draw();
      }
    }
  }

  async function runDiff() {
    const before = state.beforeInput.trim();
    const after = state.afterInput.trim();
    if (!HEX64_RE.test(before)) {
      state.diffError = "基準快照 (before) 必須是 64 位元完整 SHA-256。";
      pushToast(state.diffError, "warn");
      draw();
      return;
    }
    if (after && !HEX64_RE.test(after)) {
      state.diffError = "對照快照 (after) 留空或填寫 64 位元完整 SHA-256。";
      pushToast(state.diffError, "warn");
      draw();
      return;
    }
    state.diffLoading = true;
    state.diffError = null;
    draw();
    try {
      const body = after ? { before, after } : { before };
      const res = await api.post(`/api/works/${workId}/theater/diff`, body);
      if (!alive) return;
      state.diffResult = res.diff;
      pushToast("已完成快照差異比較（未儲存新快照）", "pass");
    } catch (err) {
      if (!alive) return;
      state.diffError = err.message || "無法比較快照差異";
      pushToast(state.diffError, "fail");
    } finally {
      if (alive) {
        state.diffLoading = false;
        draw();
      }
    }
  }

  function renderDetailCard(detail) {
    if (!detail) {
      return h("div", { class: "panel stack-sm" },
        h("h3", null, "引用詳情與權威狀態"),
        h("p", { class: "muted" }, "點擊左側快照項目、搜尋結果，或在上方輸入完整引用（支援 @sha256 釘選）以檢查權威值與關聯。")
      );
    }

    const meta = DETAIL_STATUS_META[detail.status] || { label: detail.status, tone: "neutral" };
    const isStale = detail.status === "STALE";
    const isMissing = detail.status === "MISSING";
    const baseRef = stripPinnedHash(detail.ref);
    const pinnedHash = detail.ref.includes("@") ? detail.ref.slice(detail.ref.indexOf("@") + 1) : null;

    const statusBanner = isStale
      ? h("div", { class: "notice tone-warn stack-sm", role: "alert" },
          h("strong", null, "▲ 此引用已過時（STALE）"),
          h("p", null, "引用的釘選雜湊與目前權威劇場狀態不符，系統已保留不顯示過期內容，避免誤用舊事實。"),
          pinnedHash && detail.sha256
            ? h("div", { class: "mono dim" }, `請求釘選：${shortHash(pinnedHash, 16)} ≠ 權威現值：${shortHash(detail.sha256, 16)}`)
            : null,
          h("div", { class: "row-flex" },
            baseRef !== detail.ref
              ? h("button", {
                  type: "button",
                  class: "btn-secondary btn-sm",
                  onClick: () => inspectRef(baseRef),
                }, "以目前權威版本重新讀取")
              : null,
            h("button", {
              type: "button",
              class: "btn-ghost btn-sm",
              disabled: state.loading,
              onClick: () => loadTheater({ showToastOnError: true }),
            }, "重新整理快照"),
            detail.sha256
              ? h("button", {
                  type: "button",
                  class: "btn-ghost btn-sm mono",
                  onClick: (e) => copyText(detail.sha256, e.currentTarget),
                }, `複製目前權威 SHA ${shortHash(detail.sha256, 12)}`)
              : null
          )
        )
      : isMissing
        ? h("div", { class: "notice tone-fail stack-sm", role: "alert" },
            h("strong", null, "✕ 引用目標不存在（MISSING）"),
            h("p", null, "目前權威狀態中已找不到此引用項目，可能已被移除、重新命名或尚未建景。")
          )
        : null;

    const relationsBox = (detail.relations || []).length
      ? h("div", { class: "stack-sm" },
          h("strong", { class: "muted" }, `關聯引用（${detail.relations.length}）`),
          h("div", { class: "row-flex" },
            ...detail.relations.map((rel) =>
              h("button", {
                type: "button",
                class: "btn-secondary btn-sm mono",
                onClick: () => inspectRef(rel),
              }, rel)
            )
          )
        )
      : h("p", { class: "dim" }, "無其他作品內關聯引用。");

    return h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", { class: "stack-sm" },
          h("h3", null, "引用詳情與權威狀態"),
          h("code", { class: "mono ref-code" }, detail.ref)
        ),
        pill(meta.label, meta.tone)
      ),
      statusBanner,
      h("div", { class: "row-flex mono dim" },
        h("span", null, `欄位：${detail.field || "/"}`),
        detail.sha256 ? h("span", null, `權威 SHA-256：${shortHash(detail.sha256, 16)}`) : null
      ),
      detail.status === "OK" && detail.value !== null && detail.value !== undefined
        ? h("pre", { class: "code-well mono" }, formatJson(detail.value))
        : null,
      relationsBox
    );
  }

  function formatSnapshotOption(item) {
    const shaLabel = item.sha256 ? shortHash(item.sha256, 12) : "SHA 缺失";
    const scopeLabel = item.frame !== null && item.frame !== undefined ? `第 ${item.frame} 幀` : "全劇場";
    const takeLabel = item.take ? ` · ${item.take}` : "";
    const timeLabel = item.saved_at ? ` · ${fmtTime(item.saved_at)}` : "";
    const badTag = item.integrity !== "OK" ? " [FAILED · 校驗失敗]" : "";
    return `${shaLabel} · ${scopeLabel}${takeLabel}${timeLabel}${badTag}`;
  }

  function renderDiffSection() {
    const savedSnapshots = Array.isArray(state.payload?.saved_snapshots) ? state.payload.saved_snapshots : [];
    const okSnapshots = savedSnapshots.filter((s) => s.integrity === "OK" && HEX64_RE.test(s.sha256 || ""));
    const failedSnapshots = savedSnapshots.filter((s) => s.integrity !== "OK");

    const buildSnapshotSelect = ({ ariaLabel, value, emptyLabel, onChange }) => {
      const sel = h("select", {
        class: "mono theater-snap-select",
        "aria-label": ariaLabel,
        onChange: (e) => {
          onChange(e.target.value);
          state.diffError = null;
          draw();
        },
      });
      sel.appendChild(h("option", { value: "", selected: !value }, emptyLabel));
      const seen = new Set();
      for (const item of savedSnapshots) {
        const isOk = item.integrity === "OK" && HEX64_RE.test(item.sha256 || "");
        const optVal = isOk ? item.sha256 : "";
        if (isOk) seen.add(item.sha256);
        sel.appendChild(h("option", {
          value: optVal,
          disabled: !isOk,
          selected: isOk && value === item.sha256,
        }, formatSnapshotOption(item)));
      }
      if (value && !seen.has(value)) {
        sel.appendChild(h("option", { value, selected: true }, `自訂 SHA · ${shortHash(value, 16)}`));
      }
      return sel;
    };

    const beforeSel = buildSnapshotSelect({
      ariaLabel: "選擇基準快照 (before)",
      value: state.beforeInput.trim(),
      emptyLabel: okSnapshots.length ? "— 請選擇已保存基準快照 —" : "尚無有效已保存快照（請先按上方「儲存整份快照」）",
      onChange: (v) => { state.beforeInput = v; },
    });
    const afterSel = buildSnapshotSelect({
      ariaLabel: "選擇對照快照 (after)",
      value: state.afterInput.trim(),
      emptyLabel: "目前即時劇場狀態（留空）",
      onChange: (v) => { state.afterInput = v; },
    });

    const beforeIn = h("input", {
      type: "text",
      class: "mono",
      value: state.beforeInput,
      placeholder: "手動輸入基準快照 SHA-256（64 位十六進位）",
      maxlength: "64",
      onInput: (e) => { state.beforeInput = e.target.value; },
    });
    const afterIn = h("input", {
      type: "text",
      class: "mono",
      value: state.afterInput,
      placeholder: "手動輸入對照快照 SHA-256（留空則與目前狀態比較）",
      maxlength: "64",
      onInput: (e) => { state.afterInput = e.target.value; },
    });

    const failedNotice = failedSnapshots.length
      ? h("div", { class: "notice tone-fail stack-sm", role: "alert" },
          h("strong", null, `✕ 偵測到 ${failedSnapshots.length} 筆已保存快照校驗失敗（integrity: FAILED），已停用選取：`),
          h("div", { class: "row-flex mono dim" },
            ...failedSnapshots.map((f) =>
              h("span", null, `${f.sha256 ? shortHash(f.sha256, 12) : "無 SHA"}（receipt: ${shortHash(f.receipt, 12)}）`)
            )
          )
        )
      : null;

    let diffView = null;
    if (state.diffResult) {
      const d = state.diffResult;
      const totalChanges = (d.added?.length || 0) + (d.removed?.length || 0) + (d.changed?.length || 0);
      const renderGroup = (title, items, tone, prefix, clickable) => {
        if (!items || !items.length) return null;
        return h("div", { class: "stack-sm" },
          h("div", { class: "row-flex" }, pill(`${title} (${items.length})`, tone)),
          h("div", { class: "diff-list" },
            ...items.map((ref) =>
              clickable
                ? h("button", {
                    type: "button",
                    class: `diff-row tone-${tone} mono`,
                    onClick: () => inspectRef(ref),
                  }, `${prefix} ${ref}`)
                : h("div", { class: `diff-row tone-${tone} mono` }, `${prefix} ${ref}`)
            )
          )
        );
      };
      diffView = h("div", { class: "stack-sm" },
        h("div", { class: "row-between mono dim" },
          h("span", null, `from ${shortHash(d.from, 12)} → to ${shortHash(d.to, 12)}`),
          pill(totalChanges ? `共 ${totalChanges} 項變更` : "無差異", totalChanges ? "warn" : "pass")
        ),
        totalChanges === 0
          ? h("p", { class: "muted" }, "兩個快照之間沒有差異。")
          : h("div", { class: "stack-sm" },
              renderGroup("新增", d.added, "pass", "+", true),
              renderGroup("變更", d.changed, "warn", "~", true),
              renderGroup("移除", d.removed, "fail", "−", false)
            )
      );
    }

    return h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null,
          h("h3", null, "快照差異比較"),
          h("p", { class: "muted" }, "從作品已保存快照收據清單（saved_snapshots）選取兩個快照或與目前狀態比較，不會額外寫入新快照。")
        ),
        h("div", { class: "row-flex" },
          pill(`已保存 ${okSnapshots.length} 筆有效`, okSnapshots.length ? "pass" : "neutral"),
          failedSnapshots.length ? pill(`${failedSnapshots.length} 筆損毀`, "fail") : null,
          pill("唯讀比較", "neutral")
        )
      ),
      h("form", {
        class: "stack-sm",
        onSubmit: (e) => {
          e.preventDefault();
          runDiff();
        },
      },
        h("div", { class: "grid-2" },
          h("label", null, "基準快照 (before)", beforeSel),
          h("label", null, "對照快照 (after，留空＝目前即時狀態)", afterSel)
        ),
        failedNotice,
        h("details", null,
          h("summary", null, "手動輸入 64 位 SHA-256（進階）"),
          h("div", { class: "grid-2 theater-manual-sha" },
            h("label", null, "基準快照 SHA-256 (before)", beforeIn),
            h("label", null, "對照快照 SHA-256 (after，可留空)", afterIn)
          )
        ),
        state.diffError ? h("p", { class: "notice tone-fail", role: "alert" }, state.diffError) : null,
        h("div", { class: "row-flex" },
          h("button", { type: "submit", class: "btn-secondary", disabled: state.diffLoading }, state.diffLoading ? "比較中…" : "比較差異（不存檔）"),
          state.diffResult
            ? h("button", { type: "button", class: "btn-ghost btn-sm", onClick: () => { state.diffResult = null; state.diffError = null; draw(); } }, "清除結果")
            : null
        )
      ),
      diffView
    );
  }

  function draw() {
    clear(container);
    const wrap = h("div", { class: "page-wrap" });
    const payload = state.payload;
    const snap = payload?.snapshot;
    const kinds = payload?.kinds || {};
    const entries = payload?.entries || [];

    // 1. Header & Snapshot Controls
    const frameField = h("input", {
      type: "text",
      inputmode: "numeric",
      class: "mono",
      value: state.frameInput,
      placeholder: "留空＝整份全劇場",
      onInput: (e) => { state.frameInput = e.target.value; },
    });

    const headerPanel = h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null,
          h("h2", null, "持久劇場索引 (Persistent Theater)"),
          h("p", { class: "muted" }, "檢視作品的權威實體快照、語義關聯與引用狀態。此頁採按需查詢，不進行高頻輪詢。")
        ),
        h("div", { class: "row-flex" },
          h("button", {
            type: "button",
            class: "btn-secondary",
            disabled: state.loading,
            onClick: () => loadTheater({ showToastOnError: true }),
          }, state.loading ? "重新整理中…" : "重新整理快照"),
          h("button", {
            type: "button",
            class: "btn-primary",
            disabled: state.saving || state.loading,
            onClick: saveWholeSnapshot,
          }, state.saving ? "儲存中…" : "儲存整份快照")
        )
      ),
      snap
        ? h("div", { class: "row-flex" },
            pill(payload.frame === null ? "範圍：整份全劇場" : `範圍：第 ${payload.frame} 幀`, payload.frame === null ? "neutral" : "active"),
            pill(`${entries.length} 個索引項目`, "neutral"),
            h("button", {
              type: "button",
              class: "btn-ghost btn-sm mono",
              title: "點擊複製目前快照 SHA-256",
              onClick: (e) => copyText(snap.sha256, e.currentTarget),
            }, `快照 ${shortHash(snap.sha256, 12)}`),
            payload.base && payload.base !== snap.sha256
              ? h("button", {
                  type: "button",
                  class: "btn-ghost btn-sm mono",
                  title: "點擊複製整份基準 SHA-256",
                  onClick: (e) => copyText(payload.base, e.currentTarget),
                }, `全劇場基準 ${shortHash(payload.base, 12)}`)
              : null,
            payload.detail?.status === "STALE"
              ? pill("STALE · 引用已過時", "warn")
              : payload.detail?.status === "MISSING"
                ? pill("MISSING · 引用遺失", "fail")
                : null,
            snap.authority_sha256
              ? h("span", { class: "mono dim" }, `權威雜湊 ${shortHash(snap.authority_sha256, 12)}`)
              : null
          )
        : null,
      state.lastSaved
        ? h("div", { class: "notice tone-pass row-between" },
            h("span", null, `已儲存整份快照收據：${shortHash(state.lastSaved.snapshot?.sha256, 16)}（receipt: ${shortHash(state.lastSaved.receipt, 12)}）`),
            h("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              onClick: () => {
                state.beforeInput = state.lastSaved.snapshot.sha256;
                draw();
              },
            }, "填入差異基準")
          )
        : null,
      h("form", {
        class: "row-flex",
        onSubmit: (e) => {
          e.preventDefault();
          loadTheater({ showToastOnError: true });
        },
      },
        h("label", null, "檢視指定幀（非負整數，不影響儲存整份快照）", frameField),
        h("button", { type: "submit", class: "btn-secondary", disabled: state.loading }, "載入幀視圖"),
        state.frameInput !== ""
          ? h("button", {
              type: "button",
              class: "btn-ghost btn-sm",
              onClick: () => {
                state.frameInput = "";
                loadTheater({ showToastOnError: true });
              },
            }, "重設全劇場")
          : null
      ),
      state.error ? h("p", { class: "notice tone-fail", role: "alert" }, state.error) : null
    );
    wrap.appendChild(headerPanel);

    // 2. Search & Direct Ref Lookup Bar
    const qInputEl = h("input", {
      type: "search",
      value: state.qInput,
      maxlength: "160",
      placeholder: "搜尋關鍵字、角色、場景或鏡頭…",
      onInput: (e) => { state.qInput = e.target.value; },
    });
    const kindSel = h("select", {
      "aria-label": "實體類型",
      onChange: (e) => { state.kindInput = e.target.value; },
    }, h("option", { value: "" }, "全部類型"));
    for (const [k, label] of Object.entries(kinds)) {
      kindSel.appendChild(h("option", { value: k, selected: k === state.kindInput }, `${label} (${k})`));
    }
    const refInputEl = h("input", {
      type: "text",
      class: "mono",
      value: state.refInput,
      maxlength: "512",
      placeholder: `輸入作品內引用，例如 shot:${workId}/shot-01 或附加 @<sha256>`,
      onInput: (e) => { state.refInput = e.target.value; },
    });

    const queryPanel = h("section", { class: "panel stack" },
      h("form", {
        class: "grid-2",
        onSubmit: (e) => {
          e.preventDefault();
          loadTheater({ showToastOnError: true });
        },
      },
        h("div", { class: "stack-sm" },
          h("div", { class: "grid-2" },
            h("label", null, "搜尋劇場索引 (q)", qInputEl),
            h("label", null, "類型篩選 (kind)", kindSel)
          ),
          h("div", { class: "row-flex" },
            h("button", { type: "submit", class: "btn-secondary btn-sm", disabled: state.loading }, "搜尋劇場"),
            (state.qInput || state.kindInput)
              ? h("button", {
                  type: "button",
                  class: "btn-ghost btn-sm",
                  onClick: () => {
                    state.qInput = "";
                    state.kindInput = "";
                    loadTheater({ showToastOnError: true });
                  },
                }, "清除搜尋")
              : null
          )
        ),
        h("div", { class: "stack-sm" },
          h("label", null, "直接解析引用（支援 @sha256 檢查 STALE）", refInputEl),
          h("div", { class: "row-flex" },
            h("button", {
              type: "button",
              class: "btn-secondary btn-sm",
              disabled: state.loading,
              onClick: () => loadTheater({ showToastOnError: true }),
            }, "解析引用"),
            state.refInput
              ? h("button", {
                  type: "button",
                  class: "btn-ghost btn-sm",
                  onClick: () => {
                    state.refInput = "";
                    loadTheater({ showToastOnError: true });
                  },
                }, "清除引用")
              : null
          )
        )
      )
    );
    wrap.appendChild(queryPanel);

    // 3. Main Split: Entries / Search Results (Left) + Detail Inspector (Right)
    const searchRows = payload?.search || [];
    const hasSearch = Boolean(state.qInput.trim() || state.kindInput.trim());

    const leftStack = h("div", { class: "stack" });

    if (hasSearch) {
      leftStack.appendChild(h("section", { class: "panel stack-sm" },
        h("div", { class: "row-between" },
          h("h3", null, `搜尋結果（${searchRows.length}）`),
          pill(`${state.kindInput ? (kinds[state.kindInput] || state.kindInput) : "全部類型"}${state.qInput ? ` · "${state.qInput}"` : ""}`, "active")
        ),
        searchRows.length
          ? h("div", { class: "theater-list" },
              ...searchRows.map((row) =>
                h("button", {
                  type: "button",
                  class: `theater-row${state.refInput === row.ref ? " selected" : ""}`,
                  onClick: () => inspectRef(row.ref),
                },
                  h("div", { class: "row-between" },
                    h("code", { class: "mono" }, row.ref),
                    pill(kinds[row.kind] || row.kind, "neutral")
                  ),
                  h("div", { class: "row-between mono dim" },
                    h("span", null, `SHA ${shortHash(row.sha256, 12)}`),
                    h("span", null, `${(row.relations || []).length} 項關聯`)
                  )
                )
              )
            )
          : h("p", { class: "muted" }, "沒有符合條件的劇場項目。")
      ));
    }

    const entriesListHost = h("div", { class: "theater-list" });
    const entriesCountEl = h("h3", null, `目前快照項目（${entries.length}/${entries.length}）`);

    function drawEntriesList() {
      clear(entriesListHost);
      const filterTerm = state.entryFilter.trim().toLowerCase();
      const visibleEntries = entries.filter((e) => !filterTerm || e.ref.toLowerCase().includes(filterTerm));
      entriesCountEl.textContent = `目前快照項目（${visibleEntries.length}/${entries.length}）`;
      if (state.loading && !payload) {
        entriesListHost.appendChild(h("p", { class: "muted" }, "載入劇場快照中…"));
        return;
      }
      if (!visibleEntries.length) {
        entriesListHost.appendChild(h("p", { class: "muted" }, entries.length ? "沒有符合過濾條件的快照項目。" : "此作品目前尚無劇場索引項目。"));
        return;
      }
      for (const entry of visibleEntries) {
        const kindKey = entry.ref.split(":")[0];
        const depCount = (entry.semantic_dependencies || []).length;
        const relCount = (entry.relations || []).length;
        entriesListHost.appendChild(h("button", {
          type: "button",
          class: `theater-row${state.refInput === entry.ref ? " selected" : ""}`,
          onClick: () => inspectRef(entry.ref),
        },
          h("div", { class: "row-between" },
            h("code", { class: "mono" }, entry.ref),
            pill(kinds[kindKey] || kindKey, "neutral")
          ),
          h("div", { class: "row-between mono dim" },
            h("span", null, `SHA ${shortHash(entry.sha256, 12)}`),
            h("span", null, `${relCount} 關聯${depCount ? ` · ${depCount} 語義相依` : ""}`)
          )
        ));
      }
    }

    const filterInput = h("input", {
      type: "search",
      value: state.entryFilter,
      placeholder: "過濾目前快照項目…",
      onInput: (e) => {
        state.entryFilter = e.target.value;
        drawEntriesList();
      },
    });
    drawEntriesList();

    leftStack.appendChild(h("section", { class: "panel stack-sm" },
      h("div", { class: "row-between" },
        entriesCountEl,
        filterInput
      ),
      entriesListHost
    ));

    wrap.appendChild(h("div", { class: "theater-split" },
      leftStack,
      h("div", { class: "stack" }, renderDetailCard(payload?.detail))
    ));

    // 4. Snapshot Diff Panel
    wrap.appendChild(renderDiffSection());

    container.appendChild(wrap);
  }

  draw();
  loadTheater({ includeDiffParams: Boolean(state.beforeInput) });

  return () => {
    alive = false;
  };
}
