const BASE = '/api/production/first-episode/dialogue-track';
const PANEL = document.querySelector('#episode-audio-panel');
const PREVIEW = document.querySelector('#episode-audio-preview');
const CUES = document.querySelector('#episode-audio-cues');
const GAPS = document.querySelector('#episode-audio-gaps');
const BUILD = document.querySelector('#episode-audio-build');
const STATUS = document.querySelector('#episode-audio-status');
const LOOKUP = document.querySelector('#episode-audio-lookup');
const ID = document.querySelector('#episode-audio-id');
const OUTPUT = document.querySelector('#episode-audio-output');
let episode;
let selection;
let request;
let epoch = 0;
let isBuilding = false;

function updateControls() {
  PREVIEW.disabled = isBuilding || !!request;
  GAPS.disabled = !selection || !!request;
  BUILD.disabled = isBuilding || (!request && (
    !selection?.cues.some((cue) => cue.asset) || (selection.missing_dialogue.length > 0 && !GAPS.checked)
  ));
}

export function closeEpisodeAudio() {
  episode = undefined;
  selection = undefined;
  epoch += 1;
  CUES.replaceChildren();
  OUTPUT.replaceChildren();
  GAPS.checked = false;
  STATUS.textContent = '';
  PANEL.open = false;
  PANEL.hidden = true;
  updateControls();
}

export function openEpisodeAudio(source) {
  episode = source;
  PANEL.hidden = false;
  if (request) {
    ID.value = request.operation_id;
    STATUS.textContent = '上一次保存結果待查，可用原操作 ID 查詢或重試。';
  }
  updateControls();
}

async function callAudio(path, payload) {
  const options = payload ? {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  } : {};
  const response = await fetch(BASE + path, { ...options, signal: AbortSignal.timeout(15000) });
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.message || '無法完成音軌操作。');
    error.httpStatus = response.status;
    throw error;
  }
  return result;
}

function showTrack(receipt) {
  OUTPUT.replaceChildren();
  if (!receipt.audio) {
    STATUS.textContent = '尚未查到這個音軌操作。';
    return;
  }
  const missing = receipt.selection.missing_dialogue;
  const seconds = receipt.selection.frames / receipt.selection.fps;
  STATUS.textContent = missing.length
    ? `已保存 ${seconds} 秒試聽草稿。靜音缺件鏡頭 ・ ${missing.join('、')}`
    : `已保存 ${seconds} 秒逐鏡配音試聽音軌。`;
  const audio = document.createElement('audio');
  const download = document.createElement('a');
  audio.controls = true;
  audio.preload = 'none';
  audio.setAttribute('aria-label', '播放首集試聽音軌');
  audio.src = `${BASE}/${receipt.operation_id}/media`;
  download.href = audio.src;
  download.download = `LS4-preview-${receipt.operation_id}.wav`;
  download.textContent = '下載試聽 WAV';
  OUTPUT.append(audio, download);
}

PREVIEW.addEventListener('click', async () => {
  if (!episode || request) return;
  const started = ++epoch;
  selection = undefined;
  CUES.replaceChildren();
  OUTPUT.replaceChildren();
  GAPS.checked = false;
  STATUS.textContent = '檢查逐鏡配音版本…';
  updateControls();
  try {
    const result = await callAudio('');
    if (started !== epoch) return;
    if (result.source_sha256 !== episode.source_sha256) throw new Error('首集版本已變更，請重開分鏡。');
    selection = result;
    CUES.replaceChildren(...result.cues.filter((cue) => cue.spoken).map((cue) => {
      const row = document.createElement('li');
      row.textContent = cue.asset
        ? `第 ${cue.shot} 鏡 ・ 配音第 ${cue.asset.revision} 版`
        : `第 ${cue.shot} 鏡 ・ 缺配音`;
      return row;
    }));
    STATUS.textContent = '預檢完成，音檔從各鏡第一格開始播放。';
  } catch (error) {
    if (started === epoch) STATUS.textContent = error.message;
  } finally {
    if (started === epoch) updateControls();
  }
});

GAPS.addEventListener('change', updateControls);
BUILD.addEventListener('click', async () => {
  if (BUILD.disabled || !episode) return;
  const expected = ++epoch;
  request ??= {
    operation_id: crypto.randomUUID(), selection_sha256: selection.selection_sha256, allow_gaps: GAPS.checked,
  };
  const sent = request;
  const sourceHash = episode.source_sha256;
  ID.value = sent.operation_id;
  STATUS.textContent = '正在保存試聽音軌…';
  isBuilding = true;
  updateControls();
  function isCurrentResult() {
    return expected === epoch
      || (episode?.source_sha256 === sourceHash && ID.value.trim() === sent.operation_id);
  }
  try {
    const result = await callAudio('', sent);
    request = undefined;
    if (isCurrentResult()) showTrack(result);
  } catch (error) {
    if (error.httpStatus >= 400 && error.httpStatus < 500) {
      request = undefined;
      selection = undefined;
    }
    if (isCurrentResult()) STATUS.textContent = request ? '結果待查。請保留原操作 ID 或重試保存。' : error.message;
  } finally {
    isBuilding = false;
    BUILD.textContent = request ? '用原操作 ID 重試保存' : '保存試聽音軌';
    updateControls();
  }
});

LOOKUP.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (isBuilding) return;
  const operation = ID.value.trim();
  if (!/^[0-9a-f-]{36}$/i.test(operation)) {
    STATUS.textContent = '請輸入音軌操作 ID。';
    return;
  }
  const expected = ++epoch;
  try {
    const result = await callAudio('/' + encodeURIComponent(operation));
    if (expected !== epoch) return;
    if (result.audio && request?.operation_id === operation) {
      request = undefined;
      BUILD.textContent = '保存試聽音軌';
      updateControls();
    }
    showTrack(result);
  } catch (error) {
    if (expected === epoch) STATUS.textContent = error.message;
  }
});
