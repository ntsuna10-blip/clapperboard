/** Stage 04: NLE Proportional Timeline, Audio Loudness Meter, Subtitles & Deliver MP4. */
import { api } from "../lib/api.js";
import { clear, commandBlock, h, pill, shortHash } from "../lib/dom.js";
import { pushToast } from "../lib/state.js";

const STATUS_TONES = {
  APPROVED: "pass",
  PENDING_REVIEW: "warn",
  PENDING_RENDER: "missing",
  PENDING_SOURCE: "fail",
  RENDERING: "warn",
  NO_TAKE: "missing",
};

export function renderStageAssemble(container, ctx) {
  const { data, refresh, navigate, setQueryState } = ctx;
  const { work_id, takes, active_take, audio_tracks, sound_runs, audio_catalog, audio_targets, subtitles, job } = data;
  const running = job && job.state === "running";

  let assembly = data.assembly;
  let shotTakes = { ...(assembly?.selected_takes || {}) };
  let musicTrack = "";
  let soundRun = "";
  let dialogueTrack = "";
  let duckEnabled = false;
  let subtitleSrc = subtitles?.detected ? subtitles.filename : "";
  let subtitleSoft = false;
  let subtitleBurn = false;
  let audioChoice = audio_catalog?.[0]?.key || "";
  let audioResult = null;
  let lufsMin = String(audio_targets?.lufs_min ?? -16);
  let lufsMax = String(audio_targets?.lufs_max ?? -14);
  let peakMax = String(audio_targets?.peak_max ?? -1);

  async function refreshPreview() {
    try {
      assembly = await api.post(`/api/works/${work_id}/assemble/preview`, {
        take: active_take,
        shot_takes: shotTakes,
        music: musicTrack,
        sound_run: soundRun,
        dialogue: dialogueTrack,
        duck: duckEnabled,
        subtitles: subtitleSrc,
        subtitle_soft: subtitleSoft,
        subtitle_burn: subtitleBurn,
      });
      draw();
    } catch (err) {
      pushToast(err.message, "fail");
    }
  }

  async function measureAudio() {
    if (!audioChoice) {
      pushToast("請先選擇要量測的剪輯表或預覽音訊", "warn");
      return;
    }
    try {
      audioResult = await api.post(`/api/works/${work_id}/audio/measure`, {
        audio: audioChoice,
        lufs_min: lufsMin,
        lufs_max: lufsMax,
        peak_max: peakMax,
      });
      pushToast("音訊響度量測完成", "pass");
      draw();
    } catch (err) {
      pushToast(err.message, "fail");
    }
  }

  async function deliverMp4() {
    if (!active_take) {
      pushToast("請先選擇組片基準 take", "warn");
      return;
    }
    try {
      await api.post(`/api/works/${work_id}/assemble/deliver`, {
        take: active_take,
        shot_takes: shotTakes,
        music: musicTrack,
        sound_run: soundRun,
        dialogue: dialogueTrack,
        duck: duckEnabled,
        subtitles: subtitleSrc,
        subtitle_soft: subtitleSoft,
        subtitle_burn: subtitleBurn,
      });
      pushToast("已開始組片與編碼輸出正式 MP4", "pass");
      await refresh();
    } catch (err) {
      pushToast(err.message, "fail");
    }
  }

  function draw() {
    clear(container);
    const wrap = h("div", { class: "page-wrap" });

    // 1. NLE Proportional Timeline Panel
    const takeSel = h("select");
    if (!takes.length) takeSel.appendChild(h("option", { value: "" }, "尚無 take"));
    for (const t of takes) takeSel.appendChild(h("option", { value: t.name, selected: t.name === active_take }, t.name));
    takeSel.addEventListener("change", () => {
      setQueryState({ take: takeSel.value });
      refresh();
    });

    const timelineBox = h("div", { class: "nle-timeline" });
    const timedShots = (assembly?.shots || []).filter((s) => s.range && s.range.out > s.range.in);
    const total = assembly?.total_frames || (timedShots.length ? Math.max(...timedShots.map((s) => s.range.out)) : 0);

    if (timedShots.length && total > 0) {
      const vTrack = h("div", { class: "nle-track", "aria-label": "影片時間軸軌道" });
      for (const s of timedShots) {
        const leftPct = (s.range.in / total) * 100;
        const widthPct = ((s.range.out - s.range.in) / total) * 100;
        const tone = STATUS_TONES[s.status] || "missing";
        const clip = h("button", {
          type: "button",
          class: `nle-clip tone-${tone}`,
          style: { left: `${leftPct.toFixed(6)}%`, width: `${widthPct.toFixed(6)}%` },
          title: `${s.id} · ${s.take} · [${s.range.in}, ${s.range.out}) · ${s.status_label}`,
          onClick: () => {
            if (s.status === "APPROVED") {
              const sel = overrideSelects.get(s.id);
              if (sel) {
                sel.scrollIntoView({ behavior: "smooth", block: "center" });
                sel.focus();
                pushToast(`已定位 ${s.id}，可直接切換採納 Take`, "neutral", 2200);
              }
            } else if (s.status === "PENDING_RENDER") {
              navigate(`/work/${work_id}/render`);
            } else {
              setQueryState({ selectedShot: s.id });
              navigate(`/work/${work_id}/review`);
            }
          },
        },
        h("strong", { class: "mono" }, s.id),
        h("span", { class: "mono" }, `${s.take || "—"} [${s.range.in},${s.range.out})`));
        vTrack.appendChild(clip);
      }
      timelineBox.appendChild(h("div", { class: "row-between" },
        h("strong", null, "視覺剪輯時間軸"),
        h("span", { class: "mono dim" }, `0 – ${total} 幀`)
      ));
      timelineBox.appendChild(vTrack);
    } else {
      timelineBox.appendChild(h("p", { class: "muted" }, "尚無可顯示的組片幀段。請先在 Stage 01–02 建立分鏡與試拍。"));
    }

    const audioCount = (assembly?.audio_tracks || []).length;
    const subMeta = assembly?.subtitles;
    timelineBox.appendChild(h("div", { class: "nle-lane" },
      h("span", null, "A1 / A2 音訊軌"),
      h("span", { class: "mono" }, audioCount ? `${audioCount} 軌已掛載` : "未掛載音軌（預設靜音 AAC 立體聲）")
    ));
    timelineBox.appendChild(h("div", { class: "nle-lane" },
      h("span", null, "S1 字幕軌"),
      h("span", { class: "mono" }, subMeta ? `${subMeta.cue_count} 句已掛載` : "未掛載字幕")
    ));
    if (assembly?.motion_graphic) {
      const mg = assembly.motion_graphic;
      timelineBox.appendChild(h("div", { class: "nle-lane" },
        h("span", null, "G1 動態圖形"),
        h("span", { class: "mono" }, mg.status === "CONFIGURED" ? `已設定 · [${mg.start}, ${mg.end}) 幀` : "等待可核對的圖版")
      ));
    }

    // Per-shot take override selectors (mapped by shotId so NLE clips can focus them)
    const choices = assembly?.adopted_choices || {};
    const overrideGrid = h("div", { class: "row-flex" });
    const overrideSelects = new Map();
    for (const [shotId, availTakes] of Object.entries(choices)) {
      const sel = h("select", { "aria-label": `${shotId} take 選擇` });
      const baseLabel = `基準 · ${active_take}` + (availTakes.includes(active_take) ? "" : "（待採納）");
      sel.appendChild(h("option", { value: "" }, baseLabel));
      for (const tName of availTakes) {
        if (tName !== active_take) {
          sel.appendChild(h("option", { value: tName, selected: shotTakes[shotId] === tName }, tName));
        }
      }
      sel.addEventListener("change", () => {
        if (sel.value) shotTakes[shotId] = sel.value;
        else delete shotTakes[shotId];
        refreshPreview();
      });
      overrideSelects.set(shotId, sel);
      overrideGrid.appendChild(h("label", null, shotId, sel));
    }

    // Gap Checklist
    const gapRows = (assembly?.shots || []).map((row) => {
      const tone = STATUS_TONES[row.status] || "missing";
      const issueText = (row.issues || []).join("、") || (row.status === "APPROVED" ? "已就緒" : "");
      return h("div", { class: "row-between", style: { padding: "6px 0", borderTop: "1px solid var(--border-subtle)" } },
        h("div", { class: "row-flex" },
          h("strong", { class: "mono" }, row.id || "未命名"),
          h("span", { class: "mono dim" }, row.take || "—"),
          pill(row.status_label, tone),
          h("span", { class: "muted" }, issueText)
        ),
        row.status !== "APPROVED" && row.id
          ? h("button", {
              type: "button",
              class: "btn-ghost btn-sm",
              onClick: () => {
                if (row.status === "PENDING_RENDER") navigate(`/work/${work_id}/render`);
                else {
                  setQueryState({ selectedShot: row.id });
                  navigate(`/work/${work_id}/review`);
                }
              },
            }, row.status === "PENDING_RENDER" ? "前往渲染 →" : "前往審閱 →")
          : null
      );
    });

    wrap.appendChild(h("section", { class: "panel stack" },
      h("div", { class: "row-between" },
        h("div", null,
          h("h2", null, assembly?.ready ? "組片就緒 · 可輸出成片 MP4" : "組片缺口與混合 Take 時間軸"),
          h("p", { class: "muted" }, "支持逐鏡切換不同已採納 Take 進行混合剪輯。")
        ),
        h("label", null, "基準 Take", takeSel)
      ),
      timelineBox,
      Object.keys(choices).length ? h("div", { class: "stack-sm" }, h("strong", null, "逐鏡採納版本覆寫"), overrideGrid) : null,
      gapRows.length ? h("div", null, ...gapRows) : null,
      assembly?.error ? h("p", { class: "notice tone-fail" }, assembly.error) : null
    ));

    // 2. Audio Mixing & Loudness Desk + Subtitle Desk
    const musicSel = h("select", null, h("option", { value: "" }, "不使用外部音樂 WAV"));
    for (const tr of audio_tracks || []) musicSel.appendChild(h("option", { value: tr, selected: tr === musicTrack }, tr));
    musicSel.addEventListener("change", () => { musicTrack = musicSel.value; soundRun = ""; refreshPreview(); });

    const soundSel = h("select", null, h("option", { value: "" }, "不使用本機生成音效"));
    for (const sr of sound_runs || []) {
      if (sr.status === "OUTPUT_PRODUCED") {
        soundSel.appendChild(h("option", { value: sr.run, selected: sr.run === soundRun }, `${sr.run} (${sr.output.duration_seconds}s)`));
      }
    }
    soundSel.addEventListener("change", () => { soundRun = soundSel.value; musicTrack = ""; refreshPreview(); });

    const dialSel = h("select", null, h("option", { value: "" }, "無對白 WAV"));
    for (const tr of audio_tracks || []) dialSel.appendChild(h("option", { value: tr, selected: tr === dialogueTrack }, tr));
    dialSel.addEventListener("change", () => { dialogueTrack = dialSel.value; refreshPreview(); });

    const duckChk = h("input", { type: "checkbox", checked: duckEnabled });
    duckChk.addEventListener("change", () => { duckEnabled = duckChk.checked; refreshPreview(); });

    // Loudness measurement controls
    const catSel = h("select", null, h("option", { value: "" }, "選擇既有版本進行量測"));
    for (const item of audio_catalog || []) {
      catSel.appendChild(h("option", { value: item.key, selected: item.key === audioChoice }, item.label));
    }
    catSel.addEventListener("change", () => { audioChoice = catSel.value; });
    const lufsMinIn = h("input", { type: "number", step: "0.1", value: lufsMin, onInput: (e) => { lufsMin = e.target.value; } });
    const lufsMaxIn = h("input", { type: "number", step: "0.1", value: lufsMax, onInput: (e) => { lufsMax = e.target.value; } });
    const peakMaxIn = h("input", { type: "number", step: "0.1", value: peakMax, onInput: (e) => { peakMax = e.target.value; } });

    const rep = audioResult?.report || {};
    const lufsVal = rep.integrated_lufs;
    const peakVal = rep.true_peak_dbtp;
    const duckVal = rep.ducking?.relative_attenuation_db;

    const meterGrid = h("div", { class: "meter-grid" },
      h("div", { class: "meter-card" },
        h("span", { class: "muted" }, "整體響度 LUFS"),
        h("div", { class: "row-between" },
          h("span", { class: "meter-value" }, lufsVal != null ? lufsVal.toFixed(2) : "—"),
          lufsVal == null ? pill("未量測", "missing") : pill(audioResult.lufs_pass ? "合格" : "超出門檻", audioResult.lufs_pass ? "pass" : "fail")
        ),
        h("span", { class: "dim mono" }, `${lufsMin} 至 ${lufsMax} LUFS`)
      ),
      h("div", { class: "meter-card" },
        h("span", { class: "muted" }, "真峰值 dBTP"),
        h("div", { class: "row-between" },
          h("span", { class: "meter-value" }, peakVal != null ? peakVal.toFixed(2) : "—"),
          peakVal == null ? pill("未量測", "missing") : pill(audioResult.peak_pass ? "合格" : "超出門檻", audioResult.peak_pass ? "pass" : "fail")
        ),
        h("span", { class: "dim mono" }, `≤ ${peakMax} dBTP`)
      ),
      h("div", { class: "meter-card" },
        h("span", { class: "muted" }, "對白壓低 dB"),
        h("div", { class: "row-between" },
          h("span", { class: "meter-value" }, duckVal != null ? duckVal.toFixed(2) : "—"),
          duckVal == null ? pill("未量測", "missing") : pill("已量測", "pass")
        ),
        h("span", { class: "dim" }, "依可對齊的音樂／對白計算")
      )
    );

    const audioPanel = h("section", { class: "panel stack" },
      h("h2", null, "音訊混音與響度儀表"),
      h("div", { class: "grid-2" },
        h("label", null, "配樂底軌 (WAV)", musicSel),
        h("label", null, "本機聲音生成 (Sound)", soundSel),
        h("label", null, "對白音軌 (WAV)", dialSel),
        h("div", { style: { alignSelf: "end" } }, h("label", { class: "inline-check" }, duckChk, "啟用對白自動壓低音樂 (Ducking)"))
      ),
      h("div", { class: "row-flex", style: { borderTop: "1px solid var(--border-subtle)", paddingTop: "12px" } },
        h("label", null, "量測來源", catSel),
        h("label", null, "最低 LUFS", lufsMinIn),
        h("label", null, "最高 LUFS", lufsMaxIn),
        h("label", null, "真峰值上限", peakMaxIn),
        h("button", { type: "button", class: "btn-secondary", onClick: measureAudio }, "量測音訊")
      ),
      audioResult?.preview_url ? h("div", { class: "audio-well" }, h("audio", { controls: true, preload: "none", src: audioResult.preview_url })) : null,
      meterGrid,
      ...(rep.warnings || []).map((w) => h("p", { class: "notice tone-warn" }, w))
    );

    // Subtitles Panel
    const subPanel = h("section", { class: "panel stack" }, h("h2", null, "字幕軌與嵌入設定"));
    if (subtitles?.error) {
      subPanel.appendChild(h("p", { class: "notice tone-warn" }, subtitles.error));
    } else if (!subtitles?.detected) {
      subPanel.appendChild(h("p", { class: "muted" }, "尚未在作品資料夾偵測到 .srt 或 .vtt 字幕檔案。將字幕檔存為 subtitles.srt 後即可直接掛載。"));
    } else {
      const useSubChk = h("input", { type: "checkbox", checked: Boolean(subtitleSrc) });
      useSubChk.addEventListener("change", () => { subtitleSrc = useSubChk.checked ? subtitles.filename : ""; refreshPreview(); });
      const softChk = h("input", { type: "checkbox", checked: subtitleSoft });
      softChk.addEventListener("change", () => { subtitleSoft = softChk.checked; refreshPreview(); });
      const burnChk = h("input", { type: "checkbox", checked: subtitleBurn });
      burnChk.addEventListener("change", () => { subtitleBurn = burnChk.checked; refreshPreview(); });

      subPanel.appendChild(h("div", { class: "row-between" },
        h("strong", { class: "mono" }, `${subtitles.filename} · ${subtitles.cues.length} 句`),
        pill(`SHA-256 ${shortHash(subtitles.sha256)}`, "neutral")
      ));
      subPanel.appendChild(h("div", { class: "row-flex" },
        h("label", { class: "inline-check" }, useSubChk, "掛載此字幕"),
        h("label", { class: "inline-check" }, softChk, "封裝軟字幕 (mov_text)"),
        h("label", { class: "inline-check" }, burnChk, "畫面燒錄硬字幕")
      ));
      subPanel.appendChild(h("div", { class: "cue-scroll" },
        h("table", { class: "data-table" },
          h("thead", null, h("tr", null, h("th", null, "開始"), h("th", null, "結束"), h("th", null, "字幕內容"))),
          h("tbody", null, ...subtitles.cues.map((c) =>
            h("tr", null, h("td", { class: "mono" }, c.start_tc), h("td", { class: "mono" }, c.end_tc), h("td", null, c.text))
          ))
        )
      ));
    }

    wrap.appendChild(h("div", { class: "grid-2" }, audioPanel, subPanel));

    if (assembly?.cli_command) {
      wrap.appendChild(h("details", { class: "panel" },
        h("summary", null, "檢視等效 CLI 組片命令"),
        h("div", { style: { marginTop: "10px" } }, commandBlock(assembly.cli_command))
      ));
    }

    // 3. Sticky Deliver MP4 Dock
    const deliverDock = h("div", { class: "deliver-dock" },
      h("div", { class: "row-flex" },
        pill(assembly?.ready ? "所有鏡頭與素材已就緒" : "尚有未就緒項目", assembly?.ready ? "pass" : "warn"),
        h("span", { class: "muted" }, "產出 h264 yuv420p MP4、JPEG 封面、技術 QC 與 SHA-256 交付收據")
      ),
      h("div", { class: "row-flex" },
        h("button", {
          type: "button",
          class: "btn-primary btn-lg",
          disabled: !assembly?.ready || running,
          onClick: deliverMp4,
        }, running ? "正在組片與編碼輸出…" : "▶ 組片並輸出正式 MP4")
      )
    );
    wrap.appendChild(deliverDock);
    container.appendChild(wrap);
  }

  draw();
}
