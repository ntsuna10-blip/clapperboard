/** Stage 02: Screening Room — Side-by-Side, Interactive A/B Wipe, SVG Region Annotation & 1:1 Lightbox. */
import { api } from "../lib/api.js";
import { clear, commandBlock, fmtDuration, fmtTime, h, pill, shortHash, svgEl } from "../lib/dom.js";
import { openModal, withReviewer } from "../lib/modal.js";
import { pushToast, store } from "../lib/state.js";

const VIEW_MODES = [
  { id: "side", label: "並排對照" },
  { id: "single", label: "單圖專注" },
  { id: "wipe", label: "A/B 拉桿" },
];

const ASSET_STATE_TONES = {
  USER_ACCEPTED: "pass",
  DIRECTOR_ADOPTED: "active",
  CANDIDATE: "warn",
  REJECTED: "fail",
  FAILED: "fail",
};

function makeVerifiedAssetImage(url, alt) {
  const wrap = h("div", { class: "asset-well" });
  const img = h("img", {
    src: url,
    alt,
    loading: "lazy",
    onError: () => {
      clear(wrap);
      wrap.appendChild(h("span", { class: "asset-well-fallback muted" }, "預覽圖驗證失敗或已失效"));
    },
  });
  wrap.appendChild(img);
  return wrap;
}

function openAssetCompareModal(asset) {
  const title = asset.source_preview_url
    ? `衍生網格對照 · ${asset.id} ← ${asset.source_id}`
    : `3D 資產預覽 · ${asset.id}`;
  openModal(title, () => {
    const tone = ASSET_STATE_TONES[asset.state] || "neutral";
    const metaRow = h("div", { class: "row-flex" },
      pill(asset.state_label || asset.state, tone),
      asset.source_id ? h("span", { class: "mono muted" }, `來源資產：${asset.source_id}`) : null
    );
    if (asset.source_preview_url && asset.preview_url) {
      return h("div", { class: "stack" },
        metaRow,
        h("div", { class: "stage-frames mode-side" },
          h("figure", { class: "frame-card" },
            h("div", { class: "frame-surface" }, makeVerifiedAssetImage(asset.source_preview_url, `來源預覽 ${asset.source_id}`)),
            h("figcaption", { class: "frame-caption mono" },
              h("strong", null, `來源 · ${asset.source_id}`),
              h("span", null, "已驗證來源預覽")
            )
          ),
          h("figure", { class: "frame-card is-current" },
            h("div", { class: "frame-surface" }, makeVerifiedAssetImage(asset.preview_url, `衍生網格 ${asset.id}`)),
            h("figcaption", { class: "frame-caption mono" },
              h("strong", null, `衍生 · ${asset.id}`),
              h("span", null, asset.state_label || asset.state)
            )
          )
        )
      );
    }
    return h("div", { class: "stack" },
      metaRow,
      h("div", { class: "frame-card is-current" },
        h("div", { class: "frame-surface" }, makeVerifiedAssetImage(asset.preview_url, asset.id)),
        h("figcaption", { class: "frame-caption mono" },
          h("strong", null, asset.id),
          h("span", null, asset.state_label || asset.state)
        )
      )
    );
  }, { wide: true });
}

function renderAssetsList(assets) {
  const list = h("div", { class: "stack-sm" });
  for (const asset of assets) {
    const tone = ASSET_STATE_TONES[asset.state] || "neutral";
    const card = h("article", { class: "history-item stack-sm asset-card" },
      h("div", { class: "row-between" },
        h("strong", { class: "mono" }, asset.id),
        pill(asset.state_label || asset.state, tone)
      ),
      asset.source_id
        ? h("span", { class: "mono dim" }, `衍生來源：${asset.source_id}`)
        : null
    );

    if (asset.preview_url && asset.source_preview_url) {
      card.appendChild(h("div", { class: "asset-compare-grid" },
        h("figure", { class: "asset-thumb-figure" },
          makeVerifiedAssetImage(asset.source_preview_url, `來源預覽 ${asset.source_id}`),
          h("figcaption", { class: "mono dim" }, `來源 · ${asset.source_id}`)
        ),
        h("figure", { class: "asset-thumb-figure is-derived" },
          makeVerifiedAssetImage(asset.preview_url, `衍生網格 ${asset.id}`),
          h("figcaption", { class: "mono" }, `衍生 · ${asset.id}`)
        )
      ));
      card.appendChild(h("div", { class: "row-flex" },
        h("button", {
          type: "button",
          class: "btn-secondary btn-sm",
          onClick: () => openAssetCompareModal(asset),
        }, "並排放大對照")
      ));
    } else if (asset.preview_url) {
      card.appendChild(makeVerifiedAssetImage(asset.preview_url, asset.id));
      if (asset.source_id) {
        card.appendChild(h("p", { class: "notice tone-warn" }, `來源資產「${asset.source_id}」目前無已驗證預覽圖，僅顯示衍生預覽。`));
      }
      card.appendChild(h("div", { class: "row-flex" },
        h("button", {
          type: "button",
          class: "btn-ghost btn-sm",
          onClick: () => openAssetCompareModal(asset),
        }, "放大預覽")
      ));
    } else {
      card.appendChild(h("span", { class: "dim" }, "尚未產生已驗證預覽圖"));
    }
    list.appendChild(card);
  }
  return list;
}

export function renderStageReview(container, ctx) {
  const { data, refresh, navigate, queryState, setQueryState } = ctx;
  const { work_id, shots, takes, active_take, compare_take, art_review, assets } = data;
  const running = data.job && data.job.state === "running";

  if (!queryState.selectedShot && shots.length) {
    queryState.selectedShot = shots[0].id;
  }
  let activeShot = shots.find((s) => s.id === queryState.selectedShot) || shots[0] || null;
  let viewMode = queryState.viewMode || (activeShot?.compare_still && activeShot?.current_still ? "side" : "single");
  let wipePct = 50;
  let drawEnabled = false;
  let draftRegion = null; // [x, y, w, h]
  let draftNote = "";
  let draftIn = "";
  let draftOut = "";
  let hoveredEventIdx = null;
  let inspectorTab = queryState.inspectorTab || "decision";

  function openLightbox(initialSide = "current") {
    if (!activeShot) return;
    let side = initialSide;
    openModal(`1:1 檢視 · ${activeShot.id}`, (close) => {
      const stage = h("div", { class: "lightbox-stage" });
      const infoBar = h("div", { class: "row-between" });
      const sideSelect = h("div", { class: "seg-group" });

      function drawLight() {
        clear(stage);
        clear(sideSelect);
        const still = side === "compare" ? (activeShot.compare_still || activeShot.current_still) : (activeShot.current_still || activeShot.compare_still);
        if (activeShot.compare_still) {
          sideSelect.appendChild(h("button", {
            type: "button",
            class: `seg-btn${side === "compare" ? " active" : ""}`,
            onClick: () => { side = "compare"; drawLight(); },
          }, `前版 · ${compare_take}`));
        }
        if (activeShot.current_still) {
          sideSelect.appendChild(h("button", {
            type: "button",
            class: `seg-btn${side === "current" ? " active" : ""}`,
            onClick: () => { side = "current"; drawLight(); },
          }, `目前 · ${active_take}`));
        }
        if (still) {
          stage.appendChild(h("img", { src: still.url, alt: `${activeShot.id} 1:1 原圖` }));
          clear(infoBar);
          infoBar.appendChild(sideSelect);
          infoBar.appendChild(h("span", { class: "mono muted" }, `幀 ${still.frame} · SHA-256 ${shortHash(still.sha256, 12)}`));
        }
      }

      const onFlip = (e) => {
        if (e.key === "[" && activeShot.current_still) { side = "current"; drawLight(); }
        if (e.key === "]" && activeShot.compare_still) { side = "compare"; drawLight(); }
      };
      document.addEventListener("keydown", onFlip);

      drawLight();
      return h("div", { class: "stack" }, infoBar, stage, h("p", { class: "dim" }, "提示：按 [ 切目前版、] 切前版、Esc 關閉。"));
    }, { wide: true, onClose: () => document.removeEventListener("keydown", onFlip) });
  }

  function openNewPilotModal() {
    const nextIdx = takes.length + 1;
    const suggested = `take-${String(nextIdx).padStart(3, "0")}`;
    openModal("啟動新試拍 (Pilot)", (close) => {
      const takeInput = h("input", { type: "text", value: suggested, required: true, pattern: "[A-Za-z0-9_-]+" });
      const assetsSel = h("select", null, h("option", { value: "" }, "不沿用（重新生成）"));
      for (const t of takes) assetsSel.appendChild(h("option", { value: t.name }, `沿用 ${t.name} 的已驗證素材`));
      const imgFirstCheck = h("input", { type: "checkbox" });
      return h("form", {
        class: "stack",
        onSubmit: async (e) => {
          e.preventDefault();
          try {
            await api.post(`/api/works/${work_id}/stage/pilot`, {
              take: takeInput.value.trim(),
              assets_from: assetsSel.value,
              image_first: imgFirstCheck.checked,
            });
            close();
            pushToast(`已開始試拍 ${takeInput.value.trim()}`, "pass");
            await refresh();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        },
      },
      h("label", null, "新 Take 名稱", takeInput),
      h("label", null, "素材沿用", assetsSel),
      h("label", { class: "inline-check" }, imgFirstCheck, "使用 Image-First 錨點定稿生成"),
      h("div", { class: "row-between" },
        h("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
        h("button", { type: "submit", class: "btn-primary" }, "啟動試拍")
      ));
    });
  }

  function draw() {
    clear(container);
    let setHoveredRect = null;
    const room = h("div", { class: "review-room" });

    // 1. Top Review Toolbar
    const takeSel = h("select", { "aria-label": "目前 Take" });
    if (!takes.length) takeSel.appendChild(h("option", { value: "" }, "尚無 take"));
    for (const t of takes) takeSel.appendChild(h("option", { value: t.name, selected: t.name === active_take }, t.name));
    takeSel.addEventListener("change", () => {
      setQueryState({ take: takeSel.value });
      refresh();
    });

    const compareSel = h("select", { "aria-label": "對照 Take" }, h("option", { value: "" }, "不比較"));
    for (const t of takes) {
      if (t.name !== active_take) {
        compareSel.appendChild(h("option", { value: t.name, selected: t.name === compare_take }, t.name));
      }
    }
    compareSel.addEventListener("change", () => {
      setQueryState({ compare: compareSel.value });
      refresh();
    });

    const modeGroup = h("div", { class: "seg-group" });
    for (const m of VIEW_MODES) {
      const disabled = m.id === "wipe" && (!activeShot?.current_still || !activeShot?.compare_still);
      modeGroup.appendChild(h("button", {
        type: "button",
        class: `seg-btn${viewMode === m.id ? " active" : ""}`,
        disabled,
        onClick: () => {
          viewMode = m.id;
          queryState.viewMode = m.id;
          draw();
        },
      }, m.label));
    }

    const adoptedCount = shots.filter((s) => s.accepted).length;
    const lockedCount = shots.filter((s) => s.locked).length;
    const toolbar = h("div", { class: "review-toolbar" },
      h("div", { class: "row-flex" },
        h("label", null, "目前 Take", takeSel),
        h("label", null, "對照 Take", compareSel),
        h("button", { type: "button", class: "btn-secondary btn-sm", disabled: running, onClick: openNewPilotModal }, "＋ 新試拍")
      ),
      h("div", { class: "row-flex" },
        modeGroup,
        h("button", {
          type: "button",
          class: `btn-sm ${drawEnabled ? "btn-primary" : "btn-secondary"}`,
          disabled: !activeShot?.current_still || activeShot?.locked,
          onClick: () => {
            drawEnabled = !drawEnabled;
            draw();
          },
        }, drawEnabled ? "正在框選區域 (拖曳)" : "框選標註區域"),
        h("button", {
          type: "button",
          class: "btn-secondary btn-sm",
          disabled: !activeShot?.current_still && !activeShot?.compare_still,
          onClick: () => openLightbox("current"),
        }, "1:1 燈箱"),
        lockedCount > 0 ? pill(`${lockedCount} 鏡已鎖定`, "lock") : null,
        pill(`${adoptedCount}/${shots.length} 鏡已採納`, adoptedCount === shots.length && shots.length ? "pass" : "warn")
      )
    );
    room.appendChild(toolbar);

    // 2. Center Optical Viewport
    const viewport = h("div", { class: "review-viewport" });
    if (!shots.length) {
      viewport.appendChild(h("div", { class: "panel stack" },
        h("h3", null, "尚無分鏡可審閱"),
        h("p", { class: "muted" }, "請先到「01 劇本與分鏡」建立分鏡與場景。"),
        h("button", { type: "button", class: "btn-primary", onClick: () => navigate(`/work/${work_id}/direct`) }, "前往建立分鏡")
      ));
    } else if (!activeShot.current_still && !activeShot.compare_still) {
      viewport.appendChild(h("div", { class: "panel stack" },
        h("h3", null, `${activeShot.id} · 尚無已驗證的代表幀`),
        h("p", { class: "muted" }, activeShot.description || "請先為此作品啟動試拍 (Pilot)，產出驗證影格後即可進行 A/B 比較與採納。"),
        h("div", { class: "row-flex" },
          h("button", { type: "button", class: "btn-primary", disabled: running, onClick: openNewPilotModal }, "立即執行試拍 (Pilot)")
        ),
        commandBlock(`python -m clapperboard pilot ${work_id} --take ${active_take || "take-001"}`)
      ));
    } else if (viewMode === "wipe" && activeShot.current_still && activeShot.compare_still) {
      const divider = h("div", { class: "wipe-divider" }, h("span", { class: "wipe-knob" }, "↔"));
      const curLayer = h("div", { class: "wipe-layer wipe-current" },
        h("img", { src: activeShot.current_still.url, alt: `目前 ${active_take}` })
      );
      const stage = h("div", { class: "wipe-stage", style: { "--wipe": `${wipePct}%` } },
        h("div", { class: "wipe-layer" }, h("img", { src: activeShot.compare_still.url, alt: `前版 ${compare_take}` })),
        curLayer,
        divider,
        h("span", { class: "wipe-tag left" }, `目前 · ${active_take}`),
        h("span", { class: "wipe-tag right" }, `前版 · ${compare_take}`)
      );
      const updateWipe = (clientX) => {
        const rect = stage.getBoundingClientRect();
        wipePct = Math.max(0, Math.min(100, ((clientX - rect.left) / rect.width) * 100));
        stage.style.setProperty("--wipe", `${wipePct.toFixed(1)}%`);
      };
      stage.addEventListener("pointerdown", (e) => {
        stage.setPointerCapture(e.pointerId);
        updateWipe(e.clientX);
        const onMove = (ev) => updateWipe(ev.clientX);
        const onUp = () => {
          stage.removeEventListener("pointermove", onMove);
          stage.removeEventListener("pointerup", onUp);
        };
        stage.addEventListener("pointermove", onMove);
        stage.addEventListener("pointerup", onUp);
      });
      viewport.appendChild(stage);
    } else {
      const showBoth = viewMode === "side" && activeShot.compare_still;
      const grid = h("div", { class: `stage-frames ${showBoth ? "mode-side" : "mode-single"}` });

      if (showBoth) {
        const prev = activeShot.compare_still;
        grid.appendChild(h("figure", { class: "frame-card" },
          h("div", { class: "frame-surface" }, h("img", { src: prev.url, alt: `${activeShot.id} 前版 ${compare_take}` })),
          h("figcaption", { class: "frame-caption mono" },
            h("strong", null, `前版 · ${compare_take}`),
            h("span", null, `幀 ${prev.frame} · ${shortHash(prev.sha256)}`)
          )
        ));
      }

      const cur = activeShot.current_still;
      const svgOverlay = svgEl("svg", {
        viewBox: "0 0 1000 1000",
        preserveAspectRatio: "none",
        class: `region-overlay${drawEnabled ? " drawing-enabled" : ""}`,
      });
      const savedRects = [];
      (activeShot.events || []).forEach((ev, idx) => {
        if (ev.scope && Array.isArray(ev.scope.region)) {
          const [rx, ry, rw, rh] = ev.scope.region;
          const rEl = svgEl("rect", {
            x: rx * 1000, y: ry * 1000, width: rw * 1000, height: rh * 1000,
            class: `region-rect-saved${hoveredEventIdx === idx ? " highlighted" : ""}`,
          });
          savedRects.push([idx, rEl]);
          svgOverlay.appendChild(rEl);
        }
      });
      setHoveredRect = (idx, active) => {
        for (const [itemIdx, rectEl] of savedRects) {
          rectEl.classList.toggle("highlighted", active && itemIdx === idx);
        }
      };
      const draftRectEl = svgEl("rect", {
        x: draftRegion ? draftRegion[0] * 1000 : 0,
        y: draftRegion ? draftRegion[1] * 1000 : 0,
        width: draftRegion ? draftRegion[2] * 1000 : 0,
        height: draftRegion ? draftRegion[3] * 1000 : 0,
        class: "region-rect-draft",
        ...(draftRegion ? {} : { hidden: "true" }),
      });
      svgOverlay.appendChild(draftRectEl);

      if (drawEnabled) {
        svgOverlay.addEventListener("pointerdown", (e) => {
          const rect = svgOverlay.getBoundingClientRect();
          const sx = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
          const sy = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
          svgOverlay.setPointerCapture(e.pointerId);
          draftRectEl.removeAttribute("hidden");
          const onMove = (ev) => {
            const cx = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
            const cy = Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height));
            const x = Math.min(sx, cx);
            const y = Math.min(sy, cy);
            const w = Math.max(0.02, Math.abs(cx - sx));
            const hgt = Math.max(0.02, Math.abs(cy - sy));
            draftRegion = [x, y, Math.min(1 - x, w), Math.min(1 - y, hgt)];
            draftRectEl.setAttribute("x", String(draftRegion[0] * 1000));
            draftRectEl.setAttribute("y", String(draftRegion[1] * 1000));
            draftRectEl.setAttribute("width", String(draftRegion[2] * 1000));
            draftRectEl.setAttribute("height", String(draftRegion[3] * 1000));
          };
          const onUp = () => {
            svgOverlay.removeEventListener("pointermove", onMove);
            svgOverlay.removeEventListener("pointerup", onUp);
            drawEnabled = false;
            draw();
          };
          svgOverlay.addEventListener("pointermove", onMove);
          svgOverlay.addEventListener("pointerup", onUp);
        });
      }

      grid.appendChild(h("figure", { class: "frame-card is-current" },
        h("div", { class: "frame-surface" },
          cur ? h("img", { src: cur.url, alt: `${activeShot.id} 目前 ${active_take}` }) : h("span", { class: "muted" }, "此鏡尚無目前代表幀"),
          cur ? svgOverlay : null
        ),
        h("figcaption", { class: "frame-caption mono" },
          h("strong", null, `目前 · ${active_take}`),
          cur ? h("span", null, `幀 ${cur.frame} · ${shortHash(cur.sha256)}`) : h("span", null, "缺幀")
        )
      ));
      viewport.appendChild(grid);
    }
    room.appendChild(viewport);

    // 3. Bottom Filmstrip Dock
    const strip = h("nav", { class: "filmstrip-dock", "aria-label": "分鏡列" });
    for (const shot of shots) {
      const span = (typeof shot.start_frame === "number" && typeof shot.end_frame === "number")
        ? `[${shot.start_frame}, ${shot.end_frame + 1}) · ${fmtDuration(shot.duration_seconds)}`
        : "時間未定";
      const statusPill = shot.locked
        ? pill("已鎖定", "lock")
        : shot.accepted
          ? pill("已採納", "pass")
          : shot.current_still
            ? pill("待採納", "warn")
            : pill("缺幀", "missing");
      strip.appendChild(h("button", {
        type: "button",
        class: `film-tile${activeShot && shot.id === activeShot.id ? " selected" : ""}`,
        onClick: () => {
          activeShot = shot;
          queryState.selectedShot = shot.id;
          draftRegion = null;
          draftNote = "";
          draftIn = "";
          draftOut = "";
          hoveredEventIdx = null;
          draw();
        },
      },
      h("div", { class: "film-thumb" },
        shot.current_still ? h("img", { src: shot.current_still.url, alt: "" }) : "缺幀"
      ),
      h("strong", { class: "mono" }, shot.id),
      h("span", { class: "mono dim" }, span),
      statusPill));
    }
    room.appendChild(strip);

    // 4. Right Inspector Dock
    const inspector = h("aside", { class: "inspector-dock", "aria-label": "鏡頭審查與決定面板" });
    if (activeShot) {
      const head = h("div", { class: "inspector-section" },
        h("div", { class: "row-between" },
          h("h2", { class: "mono" }, activeShot.id),
          h("div", { class: "row-flex" },
            activeShot.locked ? pill("已鎖定", "lock") : pill("未鎖定", "neutral"),
            activeShot.accepted ? pill("已採納", "pass") : pill("待採納", "warn")
          )
        ),
        activeShot.description ? h("p", { class: "muted" }, activeShot.description) : null
      );

      const canAct = Boolean(activeShot.current_still && active_take);
      const submitReview = (action, extra = {}) => {
        withReviewer(async (reviewer) => {
          try {
            await api.post(`/api/works/${work_id}/shots/${activeShot.id}/review`, {
              action,
              take: active_take,
              compare: compare_take,
              review_compare: activeShot.compare_still ? compare_take : "",
              reviewer,
              ...extra,
            });
            draftRegion = null;
            draftNote = "";
            draftIn = "";
            draftOut = "";
            hoveredEventIdx = null;
            pushToast(
              action === "adopt" ? `已採納 ${activeShot.id}` :
              action === "lock" ? `已鎖定 ${activeShot.id}` :
              action === "unlock" ? `已解鎖 ${activeShot.id}` : "已儲存審查紀錄",
              "pass"
            );
            await refresh();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        });
      };

      const actionBar = h("div", { class: "row-flex" },
        activeShot.locked
          ? h("button", { type: "button", class: "btn-secondary", disabled: !canAct, onClick: () => submitReview("unlock") }, "解鎖此鏡")
          : [
              h("button", {
                type: "button",
                class: activeShot.accepted ? "btn-secondary" : "btn-primary",
                disabled: !canAct,
                onClick: () => submitReview("adopt"),
              }, activeShot.accepted ? "更新採納" : "● 採納此鏡"),
              h("button", {
                type: "button",
                class: "btn-secondary",
                disabled: !canAct,
                onClick: () => submitReview("lock"),
              }, "◆ 鎖定"),
            ]
      );
      head.appendChild(actionBar);
      if (activeShot.locked) {
        head.appendChild(h("p", { class: "notice tone-lock", role: "status" }, "◆ 此鏡已鎖定：禁止覆寫採納或送出退修指示，請先解鎖後方可變更。"));
      }
      inspector.appendChild(head);

      // Tabs inside Inspector
      const tabs = h("div", { class: "inspector-section" },
        h("div", { class: "seg-group" },
          ...[
            ["decision", "修訂與註記"],
            ["history", `歷程 (${(activeShot.events || []).length})`],
            ["diagnostics", `診斷與資產${assets?.length ? ` (${assets.length})` : ""}`],
          ].map(([tid, tlabel]) => h("button", {
            type: "button",
            class: `seg-btn${inspectorTab === tid ? " active" : ""}`,
            onClick: () => {
              inspectorTab = tid;
              queryState.inspectorTab = tid;
              draw();
            },
          }, tlabel))
        )
      );
      inspector.appendChild(tabs);

      if (inspectorTab === "decision") {
        const regionStr = draftRegion ? draftRegion.map((v) => v.toFixed(3)).join(",") : "";
        const noteText = h("textarea", {
          rows: "3",
          maxlength: "4000",
          value: draftNote,
          placeholder: "輸入構圖、動作或局部區域修正建議…",
          onInput: (e) => { draftNote = e.target.value; },
        });
        const inInput = h("input", {
          type: "number",
          min: "0",
          value: draftIn,
          placeholder: "起點幀",
          onInput: (e) => { draftIn = e.target.value; syncSubmitLabel(); },
        });
        const outInput = h("input", {
          type: "number",
          min: "1",
          value: draftOut,
          placeholder: "終點幀(不含)",
          onInput: (e) => { draftOut = e.target.value; syncSubmitLabel(); },
        });
        const regInput = h("input", {
          type: "text",
          value: regionStr,
          placeholder: "X,Y,W,H (0–1)",
          onInput: () => syncSubmitLabel(),
        });

        const submitNoteBtn = h("button", {
          type: "button",
          class: "btn-secondary",
          disabled: !canAct,
          onClick: () => {
            const note = noteText.value.trim();
            if (!note) { pushToast("請填寫修改或註記內容", "warn"); return; }
            submitReview("note", {
              note,
              note_in: inInput.value,
              note_out: outInput.value,
              note_region: regInput.value.trim(),
            });
          },
        });

        function syncSubmitLabel() {
          const isScoped = Boolean(inInput.value.trim() || outInput.value.trim() || regInput.value.trim());
          submitNoteBtn.textContent = isScoped ? "記錄局部註記（保留採納）" : "退回待修（取消採納）";
        }
        syncSubmitLabel();

        const decSec = h("div", { class: "inspector-section" });
        if (activeShot.locked) {
          decSec.appendChild(h("p", { class: "notice tone-lock" }, "請先點擊上方「解鎖此鏡」後再編輯修訂指示或局部標註。"));
        } else {
          decSec.appendChild(h("label", null, "審閱指示", noteText));
          decSec.appendChild(h("details", { open: Boolean(draftRegion || draftIn || draftOut) },
            h("summary", null, draftRegion ? "已框選局部區域（保留採納）" : "指定局部註記的幀段與畫面區域"),
            h("div", { class: "stack-sm", style: { marginTop: "8px" } },
              h("div", { class: "grid-2" }, h("label", null, "起點幀", inInput), h("label", null, "終點幀", outInput)),
              h("div", { class: "row-between" },
                h("label", { style: { flex: "1" } }, "畫面範圍 X,Y,W,H", regInput),
                draftRegion
                  ? h("button", {
                      type: "button",
                      class: "btn-ghost btn-sm",
                      style: { alignSelf: "end" },
                      onClick: () => { draftRegion = null; draw(); },
                    }, "清除框選")
                  : null
              )
            )
          ));
          decSec.appendChild(h("div", { class: "row-flex" },
            submitNoteBtn,
            h("button", {
              type: "button",
              class: "btn-ghost btn-sm",
              disabled: running,
              onClick: async () => {
                const note = noteText.value.trim();
                if (!note) { pushToast("請先輸入欲交由 AI 修訂的指示", "warn"); return; }
                try {
                  await api.post(`/api/works/${work_id}/stage/direct`, { shot: activeShot.id, note });
                  pushToast(`已送出 ${activeShot.id} 給 AI 導演修訂`, "pass");
                  await refresh();
                } catch (err) {
                  pushToast(err.message, "fail");
                }
              },
            }, "交由 AI 重寫此鏡")
          ));
        }
        inspector.appendChild(decSec);
      } else if (inspectorTab === "history") {
        const histSec = h("div", { class: "inspector-section" });
        const rawEvents = activeShot.events || [];
        const events = rawEvents.map((ev, origIdx) => ({ ev, origIdx })).reverse();
        if (!events.length) {
          histSec.appendChild(h("p", { class: "muted" }, "此 take 尚無審閱紀錄。"));
        } else {
          const actionLabels = { note: "退回待修", annotation: "局部註記", adopt: "採納", lock: "鎖定", unlock: "解鎖" };
          histSec.appendChild(h("ol", { class: "history-list" },
            ...events.map(({ ev, origIdx }) => {
              let scopeText = "";
              if (ev.scope) {
                scopeText = `幀 [${ev.scope.in}, ${ev.scope.out})`;
                if (ev.scope.region) scopeText += " · 區域 " + ev.scope.region.map((v) => `${(v * 100).toFixed(0)}%`).join(", ");
              }
              const itemEl = h("li", {
                class: "history-item",
                onMouseenter: () => {
                  if (ev.scope?.region) {
                    hoveredEventIdx = origIdx;
                    if (setHoveredRect) setHoveredRect(origIdx, true);
                  }
                },
                onMouseleave: () => {
                  if (hoveredEventIdx === origIdx) {
                    hoveredEventIdx = null;
                    if (setHoveredRect) setHoveredRect(origIdx, false);
                  }
                },
              },
              h("div", { class: "row-between" },
                h("strong", null, actionLabels[ev.action] || ev.action),
                h("span", { class: "dim" }, ev.by)
              ),
              h("span", { class: "mono dim" }, fmtTime(ev.at)),
              scopeText ? h("span", { class: "mono" }, scopeText) : null,
              ev.note ? h("p", null, ev.note) : null);
              return itemEl;
            })
          ));
        }
        inspector.appendChild(histSec);
      } else {
        const diagSec = h("div", { class: "inspector-section" });
        const diag = activeShot.diagnostics || {};
        if (diag.error) diagSec.appendChild(h("p", { class: "notice tone-fail" }, diag.error));
        for (const w of diag.warnings || []) {
          diagSec.appendChild(h("p", { class: "notice tone-warn" }, `▲ 動態構圖 · 自動檢核 · ${w}`));
        }
        if (diag.reference_motion) {
          diagSec.appendChild(h("p", { class: "notice" }, `參考運動 · ${diag.reference_motion.valid_pairs} 對幀 · ${diag.reference_motion.summary}`));
        }
        for (const cr of diag.character_consistency || []) {
          diagSec.appendChild(h("div", { class: "history-item" },
            h("strong", null, `角色連戲 · ${cr.anchor}`),
            cr.status === "REVIEWED"
              ? h("ul", null, ...Object.entries(cr.facets || {}).map(([k, r]) => h("li", null, `${k} · ${r.verdict} · ${r.evidence}`)))
              : h("span", { class: "muted" }, `未審閱 · ${cr.reason}`)
          ));
        }
        if (!diag.warnings?.length && !diag.reference_motion && !diag.character_consistency?.length && !diag.error) {
          diagSec.appendChild(h("p", { class: "muted" }, "無異常動態或角色連戲警告。"));
        }

        // Art Review (plan_fit) + 3D Assets
        if (art_review?.error) {
          diagSec.appendChild(h("p", { class: "notice tone-warn", role: "status" }, `擬合覆審證據提示：${art_review.error}`));
        }
        if (art_review?.packet) {
          const pkt = art_review.packet;
          diagSec.appendChild(h("h3", null, `擬合試拍覆審 · ${pkt.take}`));
          for (const [itemKey, item] of Object.entries(pkt.images || {})) {
            const dec = pkt.decisions?.[itemKey];
            const card = h("div", { class: "history-item stack-sm" },
              h("strong", null, item.name),
              h("a", { href: item.url, target: "_blank" }, h("img", { src: item.url, alt: item.name, style: { width: "100%", borderRadius: "4px" } }))
            );
            if (dec) {
              card.appendChild(pill(`${dec.decision.decision} · ${dec.provenance.reviewer}`, dec.decision.decision === "ADOPT" ? "pass" : "warn"));
              card.appendChild(h("p", null, dec.decision.reason));
            } else {
              const decSel = h("select", null, h("option", { value: "ADOPT" }, "ADOPT · 採納"), h("option", { value: "REVISE" }, "REVISE · 退修"));
              const reasonIn = h("input", { type: "text", placeholder: "判決理由", required: true });
              const changeIn = h("input", { type: "text", placeholder: "具體修改（REVISE 必填）" });
              card.appendChild(h("div", { class: "stack-sm" },
                decSel, reasonIn, changeIn,
                h("button", {
                  type: "button",
                  class: "btn-secondary btn-sm",
                  onClick: () => withReviewer(async (reviewer) => {
                    try {
                      await api.post(`/api/works/${work_id}/art-review`, {
                        review_take: pkt.take,
                        evidence: pkt.evidence_sha256,
                        item: itemKey,
                        decision: decSel.value,
                        reviewer,
                        reason: reasonIn.value.trim(),
                        change: changeIn.value.trim(),
                      });
                      pushToast("已儲存覆審判決", "pass");
                      await refresh();
                    } catch (err) {
                      pushToast(err.message, "fail");
                    }
                  }),
                }, "儲存覆審判決")
              ));
            }
            diagSec.appendChild(card);
          }
        }
        if (assets?.length) {
          diagSec.appendChild(h("h3", null, `3D 資產與衍生對照（${assets.length}）`));
          diagSec.appendChild(renderAssetsList(assets));
        }
        inspector.appendChild(diagSec);
      }
    } else if (assets?.length) {
      inspector.appendChild(h("div", { class: "inspector-section" },
        h("h3", null, `3D 資產與衍生對照（${assets.length}）`),
        renderAssetsList(assets)
      ));
    }
    room.appendChild(inspector);

    // Keyboard Shortcuts for Screening Room (J/K, C, A, L, Space)
    const onKey = (e) => {
      if (e.defaultPrevented || e.isComposing || e.ctrlKey || e.altKey || e.metaKey) return;
      if (e.target.closest("input,textarea,select,[contenteditable],audio,video")) return;
      if (document.getElementById("studio-modal-root")?.childElementCount) return;
      if (!store.shortcutKeys && e.key !== " ") return;
      if (!shots.length || !activeShot) return;
      const idx = shots.findIndex((s) => s.id === activeShot.id);
      const k = e.key.toLowerCase();
      if (k === "j") {
        e.preventDefault();
        activeShot = shots[Math.min(idx + 1, shots.length - 1)];
        queryState.selectedShot = activeShot.id;
        draw();
      } else if (k === "k") {
        e.preventDefault();
        activeShot = shots[Math.max(idx - 1, 0)];
        queryState.selectedShot = activeShot.id;
        draw();
      } else if (k === "c" && activeShot.current_still && activeShot.compare_still) {
        e.preventDefault();
        viewMode = viewMode === "side" ? "wipe" : "side";
        queryState.viewMode = viewMode;
        draw();
      } else if (k === "a" && activeShot.current_still && active_take) {
        e.preventDefault();
        if (activeShot.locked) {
          pushToast(`${activeShot.id} 已鎖定，請先解鎖後再採納`, "warn");
          return;
        }
        withReviewer(async (reviewer) => {
          try {
            await api.post(`/api/works/${work_id}/shots/${activeShot.id}/review`, {
              action: "adopt",
              take: active_take,
              compare: compare_take,
              review_compare: activeShot.compare_still ? compare_take : "",
              reviewer,
            });
            pushToast(`已採納 ${activeShot.id}`, "pass");
            await refresh();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        });
      } else if (k === "l" && activeShot.current_still && active_take) {
        e.preventDefault();
        withReviewer(async (reviewer) => {
          try {
            await api.post(`/api/works/${work_id}/shots/${activeShot.id}/review`, {
              action: activeShot.locked ? "unlock" : "lock",
              take: active_take,
              reviewer,
            });
            pushToast(activeShot.locked ? `已解鎖 ${activeShot.id}` : `已鎖定 ${activeShot.id}`, "pass");
            await refresh();
          } catch (err) {
            pushToast(err.message, "fail");
          }
        });
      } else if (e.key === " ") {
        e.preventDefault();
        openLightbox("current");
      }
    };
    ctx.setStageKeyHandler(onKey);

    container.appendChild(room);
  }

  draw();
}
