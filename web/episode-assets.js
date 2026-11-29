const BASE = '/api/production/first-episode/assets';
const PANEL = document.querySelector('#episode-asset-panel');
const FORM = document.querySelector('#episode-asset-form');
const FIELDS = FORM.querySelector('#episode-asset-fields');
const SLOT = FORM.querySelector('#episode-asset-slot');
const FILE = FORM.querySelector('#episode-asset-file');
const GENERATION = FORM.querySelector('#episode-image-generation');
const ENGINE = FORM.querySelector('#episode-image-engine');
const EVIDENCE = FORM.querySelector('#episode-image-evidence');
const STATUS = document.querySelector('#episode-asset-status');
const LOOKUP = document.querySelector('#episode-asset-lookup');
const ID = LOOKUP.querySelector('#episode-asset-id');
const CURRENT = document.querySelector('#episode-asset-current');
const PREVIEW = document.querySelector('#episode-asset-preview');
const RETRY = document.querySelector('#episode-asset-retry');
const LIBRARY = '/api/production/first-episode/library';
const LIBRARY_OPEN = document.querySelector('#episode-library-open');
const LIBRARY_STATUS = document.querySelector('#episode-library-status');
const LIBRARY_ITEMS = document.querySelector('#episode-library-items');
let session;
let pendingUpload;
let isSaving = false;
let libraryChoice = 0;

async function fetchResult(url, options = {}) {
  const response = await fetch(url, { ...options, signal: AbortSignal.timeout(15000) });
  const result = await response.json();
  return { response, result };
}

function showSlot(selection) {
  const saved = selection.current[SLOT.value];
  CURRENT.textContent = saved ? `已保存第 ${saved.revision} 版。再次保存會建立新版本。` : '尚未綁定。';
  const isAudio = SLOT.value.startsWith('audio-');
  FILE.accept = isAudio ? 'audio/wav,.wav' : 'image/png,image/jpeg';
  LIBRARY_OPEN.disabled = isAudio;
  GENERATION.hidden = isAudio;
  ENGINE.required = EVIDENCE.required = !isAudio;
  if (!isAudio && saved && !saved.snapshot.generation) CURRENT.textContent += ' 請替換為來源明確的生成圖。';
}

function showReceipt(receipt) {
  const snapshot = receipt.snapshot;
  STATUS.textContent = `${snapshot.slot} 第 ${receipt.revision} 版 ・ 來源 ${snapshot.source} ・ 使用權 ${snapshot.rights}`;
  const isAudio = snapshot.asset.media_type === 'audio/wav';
  const media = document.createElement(isAudio ? 'audio' : 'img');
  if (isAudio) {
    media.controls = true;
    media.preload = 'none';
    media.setAttribute('aria-label', '播放試配音');
  } else {
    media.alt = '已保存的參考素材';
    media.width = Math.min(snapshot.asset.width, 260);
  }
  media.src = `${BASE}/${receipt.operation_id}/media`;
  PREVIEW.replaceChildren(media);
}

export function encodeFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener('load', () => resolve(reader.result.split(',', 2)[1]));
    reader.addEventListener('error', reject);
    reader.readAsDataURL(file);
  });
}

export function clearEpisodeAssets() {
  session = undefined;
  clearCandidateView();
  FIELDS.disabled = true;
  PANEL.open = false;
  PANEL.hidden = true;
  FORM.reset();
  CURRENT.textContent = '';
  PREVIEW.replaceChildren();
  LIBRARY_ITEMS.replaceChildren();
  libraryChoice += 1;
  LIBRARY_STATUS.textContent = '';
  RETRY.hidden = true;
  STATUS.textContent = pendingUpload ? '保存結果待確認，請用原操作 ID 查詢。' : '';
}

export async function loadEpisodeAssets(episode) {
  const selection = { digest: episode.source_sha256, current: {}, episode };
  session = selection;
  const options = [
    ...Object.entries(episode.plan.references).map(([id, ref]) => new Option(`${ref.name} ${id}`, id)),
    ...episode.plan.shots.map(({ number }) => new Option(
      `第 ${number} 鏡試配音／聲音`, `audio-${String(number).padStart(2, '0')}`,
    )),
  ];
  SLOT.replaceChildren(...options);
  try {
    const { response, result } = await fetchResult(BASE);
    if (session !== selection) return;
    if (!response.ok || result.source_sha256 !== selection.digest) throw new Error();
    for (const [slot, receipt] of Object.entries(result.current)) {
      if (!selection.current[slot] || selection.current[slot].revision <= receipt.revision) {
        selection.current[slot] = receipt;
      }
    }
    showSlot(selection);
    FIELDS.disabled = !!pendingUpload;
    PANEL.hidden = false;
  } catch {
    if (session === selection) {
      CURRENT.textContent = '無法載入素材版本，請重開分鏡。';
      PANEL.hidden = false;
    }
  }
}

SLOT.addEventListener('change', () => {
  libraryChoice += 1;
  FILE.value = '';
  LIBRARY_ITEMS.replaceChildren();
  LIBRARY_STATUS.textContent = '';
  if (session) showSlot(session);
});

FILE.addEventListener('change', () => { libraryChoice += 1; });

LIBRARY_OPEN.addEventListener('click', async () => {
  const selection = session;
  const slot = SLOT.value;
  if (!selection || SLOT.value.startsWith('audio-')) return;
  LIBRARY_STATUS.textContent = '讀取首集素材庫…';
  const catalogRequest = ++libraryChoice;
  LIBRARY_ITEMS.replaceChildren();
  try {
    const { response, result } = await fetchResult(LIBRARY);
    if (session !== selection || SLOT.value !== slot || catalogRequest !== libraryChoice) return;
    if (!response.ok) throw new Error();
    LIBRARY_ITEMS.replaceChildren(...result.entries.map((entry, index) => {
      const button = document.createElement('button');
      const image = document.createElement('img');
      image.src = `${LIBRARY}/${entry.id}`;
      image.alt = '';
      image.loading = 'lazy';
      button.type = 'button';
      button.title = entry.name;
      button.setAttribute('aria-label', `選用素材庫圖片 ${index + 1}`);
      button.append(image);
      button.addEventListener('click', async () => {
        const choice = ++libraryChoice;
        try {
          const response = await fetch(image.src, { signal: AbortSignal.timeout(10000) });
          if (!response.ok) throw new Error();
          const content = await response.blob();
          if (session !== selection || SLOT.value !== slot || choice !== libraryChoice
              || !button.isConnected || FIELDS.disabled) return;
          const files = new DataTransfer();
          files.items.add(new File([content], entry.name, { type: content.type }));
          FILE.files = files.files;
          FORM.querySelector('#episode-asset-source').value = `首集素材庫 ・ ${entry.name}`;
          FORM.querySelector('#episode-asset-rights').value = '';
          FORM.querySelector('#episode-asset-use').checked = false;
          LIBRARY_STATUS.textContent = `已選取圖片 ${index + 1}，請確認目前素材欄位及使用權。`;
        } catch {
          if (session === selection && SLOT.value === slot && choice === libraryChoice) {
            LIBRARY_STATUS.textContent = '圖片無法讀取，請重新查看素材庫。';
          }
        }
      });
      return button;
    }));
    LIBRARY_STATUS.textContent = result.entries.length ? `${result.entries.length} 張本機圖片` : '素材庫目前沒有可選圖片。';
  } catch {
    if (session === selection && SLOT.value === slot && catalogRequest === libraryChoice) {
      LIBRARY_STATUS.textContent = '無法讀取首集素材庫。';
    }
  }
});

document.addEventListener('episode-asset-saved', ({ detail: receipt }) => {
  if (session?.digest === receipt.snapshot.source_sha256) {
    const slot = receipt.snapshot.slot;
    const current = session.current[slot];
    if (!current || current.revision <= receipt.revision) {
      session.current[slot] = receipt;
      showSlot(session);
    }
  }
});

FORM.addEventListener('submit', async (event) => {
  event.preventDefault();
  const selection = session;
  const file = FILE.files[0];
  if (FIELDS.disabled || pendingUpload || !selection || !file) return;
  if (file.size > 5 * 1024 * 1024) {
    STATUS.textContent = '素材上限為 5 MiB。';
    return;
  }
  const slot = SLOT.value;
  const upload = {
    operation_id: crypto.randomUUID(), source_sha256: selection.digest, slot,
    replaces: selection.current[slot]?.operation_id ?? null,
    source: FORM.querySelector('#episode-asset-source').value,
    rights: FORM.querySelector('#episode-asset-rights').value,
    local_use_confirmed: FORM.querySelector('#episode-asset-use').checked,
  };
  if (!slot.startsWith('audio-')) upload.generation = { engine: ENGINE.value, evidence: EVIDENCE.value };
  FIELDS.disabled = true;
  try {
    upload.content = await encodeFile(file);
    if (session !== selection) return;
  } catch {
    if (session === selection) {
      STATUS.textContent = '無法讀取所選檔案。';
      FIELDS.disabled = false;
    }
    return;
  }
  pendingUpload = upload;
  await persistUpload(selection, upload);
});

async function persistUpload(selection, upload) {
  isSaving = true;
  RETRY.hidden = true;
  ID.value = upload.operation_id;
  STATUS.textContent = '保存素材中…';
  try {
    const { response, result } = await fetchResult(BASE, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(upload),
    });
    if (response.status >= 500) throw new Error();
    if (pendingUpload === upload) pendingUpload = undefined;
    if (session !== selection) {
      if (session) void loadEpisodeAssets(session.episode);
      return;
    }
    if (!response.ok) {
      STATUS.textContent = result.message;
      FIELDS.disabled = response.status === 409;
      return;
    }
    selection.current[upload.slot] = result;
    FILE.value = '';
    showSlot(selection);
    showReceipt(result);
    FIELDS.disabled = false;
  } catch {
    if (session === selection) STATUS.textContent = '保存結果待確認，請用原操作 ID 查詢。';
  } finally {
    isSaving = false;
  }
}

RETRY.addEventListener('click', () => {
  if (session && pendingUpload && !isSaving) void persistUpload(session, pendingUpload);
});

LOOKUP.addEventListener('submit', async (event) => {
  event.preventDefault();
  const operation = ID.value.trim();
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(operation)) {
    STATUS.textContent = '請輸入素材原操作 ID。';
    return;
  }
  const selection = session;
  try {
    const { response, result } = await fetchResult(`${BASE}/${encodeURIComponent(operation)}`);
    if (session !== selection || ID.value.trim() !== operation) return;
    if (!response.ok) throw new Error();
    if (result.status !== 'SAVED') {
      PREVIEW.replaceChildren();
      STATUS.textContent = result.message;
      RETRY.hidden = !(operation === pendingUpload?.operation_id && !isSaving);
      return;
    }
    RETRY.hidden = true;
    if (operation === pendingUpload?.operation_id && !isSaving) {
      pendingUpload = undefined;
      if (selection) void loadEpisodeAssets(selection.episode);
    }
    showReceipt(result);
  } catch {
    if (session === selection) STATUS.textContent = '無法查詢素材，請保留原操作 ID。';
  }
});


const CANDIDATE_API = '/api/production/first-episode/comfy-references';
const CANDIDATE_LOOKUP = document.querySelector('#episode-comfy-lookup');
const CANDIDATE_ID = document.querySelector('#episode-comfy-id');
const CANDIDATE_PANEL = document.querySelector('#episode-comfy-panel');
const CANDIDATE_RECENT = document.querySelector('#episode-comfy-recent');
const CANDIDATE_REFRESH = document.querySelector('#episode-comfy-refresh');
const CANDIDATE_STATES = {
  NOT_FOUND: '暫時查不到候選。', UNKNOWN: '結果待對帳。', PROVIDER_QUEUED: '等待 Comfy。',
  RUNNING: 'Comfy 正在生成。', PROVIDER_COMPLETED: '生成完成，等待核對圖片。', FAILED: '生成失敗。',
  CANCELLED: '已取消。', READY_FOR_REVIEW: '可預覽。',
};
const CANDIDATE_STATUS = document.querySelector('#episode-comfy-image-status');
const CANDIDATE_PREVIEW = document.querySelector('#episode-comfy-image-preview');
const CANDIDATE_ADOPT = document.querySelector('#episode-comfy-adopt');
const CANDIDATE_RIGHTS = document.querySelector('#episode-comfy-rights');
const CANDIDATE_CONFIRM = document.querySelector('#episode-comfy-reviewed');
const CANDIDATE_BUTTON = CANDIDATE_ADOPT.querySelector('button');
const CANDIDATE_PENDING_KEY = 'ls4-comfy-reference-adoption';
let shownCandidate;
let candidateRead = 0;
let candidateSaving = false;
let pendingCandidate;
let candidateListLoaded = false;
const VISION_API = '/api/vision-batches';
const VISION_PANEL = document.querySelector('#episode-vision-panel');
const VISION_FORM = document.querySelector('#episode-vision-batch');
const VISION_CANDIDATES = document.querySelector('#episode-vision-candidates');
const VISION_ID = document.querySelector('#episode-vision-id');
const VISION_STATUS = document.querySelector('#episode-vision-status');
const VISION_ITEMS = document.querySelector('#episode-vision-items');
const VISION_RETRY = document.querySelector('#episode-vision-retry');
const VISION_STATES = {
  QUEUED: '等待本機驗收', RUNNING: '正在驗收', REVIEW_READY: '驗收初步結果',
  UNKNOWN: '查無收據，請核對原 ID', INTERRUPTED: '驗收中斷，請查看原收據',
  PENDING_RECONCILIATION: '驗收逾時，正等待原程序對帳',
  BUSY: '已有本機批次在執行', CONFLICT: '原 ID 已用於不同驗收條件',
  NO_FLAG: '未標出疑點', REVIEW_REQUIRED: '待複核', INCONCLUSIVE: '無法判定',
  UNVERIFIED: '原圖無法核對', PARENT_OPERATION_REQUIRED: '缺少拼圖原操作 ID',
  WAITING_INITIAL: '等待初驗資源', WAITING_REFINEMENT: '等待精查', REFINING: 'Qwen 精查中', CONFIRMED_ISSUE: '疑點已確認',
};
const REFINEMENT_REASONS = {MANUAL: '手動標記疑難鏡頭', UNCLEAR: '初驗無法判定', MISMATCH: '初驗與預期不符'};
const VISION_ANSWERS = {yes: '是', no: '否', unclear: '無法判定'};
let readingVision = 0;
let visionPoll;
let pendingVision;
let pendingVisionItems;
try {
  pendingVision = sessionStorage.getItem('ls4-pending-vision');
  VISION_ID.value = pendingVision ?? sessionStorage.getItem('ls4-last-vision') ?? '';
  pendingVisionItems = JSON.parse(sessionStorage.getItem('ls4-pending-vision-items'));
} catch { /* ID remains visible. */ }

function settleVision(operation) {
  if (operation !== pendingVision) return;
  pendingVision = undefined;
  pendingVisionItems = undefined;
  try {
    sessionStorage.removeItem('ls4-pending-vision');
    sessionStorage.removeItem('ls4-pending-vision-items');
  } catch { /* Best effort. */ }
}

function showVision(result) {
  clearTimeout(visionPoll);
  if (['REVIEW_READY', 'INTERRUPTED', 'CONFLICT', 'BUSY'].includes(result.status)) settleVision(result.operation_id);
  VISION_RETRY.hidden = !(result.status === 'UNKNOWN' && result.operation_id === pendingVision && pendingVisionItems);
  const state = result.status === 'REVIEW_READY' ? result.review?.disposition ?? result.status : result.status;
  VISION_STATUS.textContent = VISION_STATES[state] ?? result.message ?? state;
  VISION_ITEMS.replaceChildren(...(result.review?.items ?? []).map((entry) => {
    const item = document.createElement('li');
    const primary = entry.vision;
    const secondary = entry.refinement;
    const state = result.status === 'INTERRUPTED' && secondary
      ? 'REVIEW_REQUIRED' : secondary?.status ?? primary?.status ?? entry.status;
    const first = primary && `Gemma 初驗：${VISION_ANSWERS[primary.answer] ?? '判讀失敗'}`;
    const second = secondary && `Qwen 精查：${VISION_ANSWERS[secondary.answer] ??
      (result.status === 'INTERRUPTED' ? '精查中斷' :
        secondary.status === 'WAITING_REFINEMENT' ? '等待精查' : '判讀失敗')}`;
    item.textContent = [entry.shot ? `第 ${entry.shot} 鏡` : '', Number.isInteger(entry.frame) ? `第 ${entry.frame} 格` : '',
      Number.isInteger(entry.timecode_ms) ? `${(entry.timecode_ms / 1000).toFixed(3)} 秒` : '',
      entry.crop_percent ? `局部 ${entry.crop_percent.join(', ')}%` : '',
      first, second, REFINEMENT_REASONS[secondary?.reason], VISION_STATES[state] ?? state,
      entry.image_operation_id].filter(Boolean).join(' ・ ');
    return item;
  }));
  if (['QUEUED', 'RUNNING', 'WAITING_INITIAL', 'WAITING_REFINEMENT', 'REFINING', 'PENDING_RECONCILIATION'].includes(result.status)) {
    visionPoll = setTimeout(() => {
      if (VISION_ID.value.trim() === result.operation_id) {
        document.querySelector('#episode-vision-refresh').click();
      }
    }, 2000);
  }
}

document.querySelector('#episode-vision-refresh').addEventListener('click', async () => {
  const operation = VISION_ID.value.trim();
  if (!operation) return;
  const ticket = ++readingVision;
  try {
    const { result } = await fetchResult(`${VISION_API}/${encodeURIComponent(operation)}`);
    if (ticket === readingVision && VISION_ID.value.trim() === operation) showVision(result);
  } catch {
    if (ticket === readingVision) VISION_STATUS.textContent = '無法讀取，請保留原 ID。';
  }
});

VISION_FORM.addEventListener('submit', (event) => {
  event.preventDefault();
  const button = VISION_FORM.querySelector('button[type="submit"]');
  if (button.disabled) return;
  if (pendingVision) {
    VISION_ID.value = pendingVision;
    VISION_STATUS.textContent = '請先查詢上一批的原 ID。';
    return;
  }
  const check = document.querySelector('#episode-vision-check').value.trim();
  const expect = document.querySelector('#episode-vision-expect').value;
  const mode = document.querySelector('#episode-vision-refinement').value;
  const bundle = document.querySelector('#episode-vision-bundle').value.trim().toLowerCase();
  const frameText = document.querySelector('#episode-vision-frames').value.trim();
  const cropText = document.querySelector('#episode-vision-crop').value.trim();
  const cropFields = cropText.split(/[,，]/).map((value) => value.trim());
  const [left, top, right, bottom] = cropFields.map(Number);
  const invalidCrop = cropText && (cropFields.length !== 4 || cropFields.some((value) => !/^\d{1,3}$/.test(value)) ||
    left >= right || top >= bottom || right > 100 || bottom > 100);
  if (invalidCrop) {
    VISION_STATUS.textContent = '局部範圍須填入四個 0 至 100 的整數，右與下須大於左與上。';
    return;
  }
  const condition = cropText ? {check, expect, crop_percent: [left, top, right, bottom]} : {check, expect};
  const items = [...VISION_CANDIDATES.querySelectorAll('input:checked')].map((input) => ({
    image_operation_id: input.value, operation_id: input.dataset.parent || null, ...condition,
  }));
  const frames = frameText.split(/[,，]/).map((frame) => frame.trim());
  const useMedia = Boolean(bundle || frameText);
  const invalidMedia = useMedia && (items.length || !/^[a-f0-9]{64}$/.test(bundle) ||
    frames.length > 12 || frames.some((frame) => !/^\d+$/.test(frame) || !Number.isSafeInteger(Number(frame))));
  if (!check || invalidMedia || (!useMedia && (items.length < 1 || items.length > 12))) {
    VISION_STATUS.textContent = '請填寫條件，擇一提供候選圖片或審片包與影格。';
    return;
  }
  const source = useMedia ? {media: {source: {kind: 'bundle', bundle_sha256: bundle},
    checks: frames.map((frame) => ({frame: Number(frame), ...condition}))}} : {items};
  const payload = {...source, policy: 'two_stage', manual: mode !== 'auto', cpu: mode === 'cpu'};
  const operation = crypto.randomUUID();
  pendingVision = operation;
  pendingVisionItems = payload;
  VISION_ID.value = operation;
  try {
    sessionStorage.setItem('ls4-last-vision', operation);
    sessionStorage.setItem('ls4-pending-vision', operation);
    sessionStorage.setItem('ls4-pending-vision-items', JSON.stringify(payload));
  } catch { /* ID remains visible. */ }
  void sendVision(operation, payload);
});

VISION_RETRY.addEventListener('click', () => {
  if (pendingVision && pendingVisionItems) void sendVision(pendingVision, pendingVisionItems);
});

async function sendVision(operation, payload) {
  const button = VISION_FORM.querySelector('button[type="submit"]');
  VISION_RETRY.hidden = true;
  button.disabled = true;
  const ticket = ++readingVision;
  try {
    const { response, result } = await fetchResult(VISION_API, {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({operation_id: operation, ...(Array.isArray(payload) ? {items: payload} : payload)})});
    if (response.status === 422) settleVision(operation);
    if (ticket === readingVision) showVision(result);
  } catch {
    if (ticket === readingVision) VISION_STATUS.textContent = '送出結果未知，請查詢已顯示的原 ID。';
  } finally {
    button.disabled = false;
  }
}
try { pendingCandidate = JSON.parse(sessionStorage.getItem(CANDIDATE_PENDING_KEY)); } catch { /* Receipt lookup stays available. */ }

function storeCandidatePending(payload) {
  pendingCandidate = payload;
  try {
    if (payload) sessionStorage.setItem(CANDIDATE_PENDING_KEY, JSON.stringify(payload));
    else sessionStorage.removeItem(CANDIDATE_PENDING_KEY);
  } catch { /* Use the original adoption ID displayed in the workbench. */ }
}

function clearCandidateView() {
  candidateRead += 1;
  shownCandidate = undefined;
  CANDIDATE_PREVIEW.replaceChildren();
  CANDIDATE_ADOPT.reset();
  CANDIDATE_ADOPT.hidden = true;
  CANDIDATE_STATUS.textContent = '';
}

function finishCandidateAdoption(receipt) {
  storeCandidatePending(undefined);
  ID.value = receipt.operation_id;
  showReceipt(receipt);
  document.dispatchEvent(new CustomEvent('episode-asset-saved', { detail: receipt }));
  CANDIDATE_ADOPT.hidden = true;
  CANDIDATE_STATUS.textContent = `已採用 ${receipt.snapshot.slot} 第 ${receipt.revision} 版。原採用 ID ${receipt.operation_id}`;
}

async function loadRecentCandidates() {
  if (CANDIDATE_REFRESH.disabled) return;
  CANDIDATE_REFRESH.disabled = true;
  try {
    const { response, result } = await fetchResult(CANDIDATE_API);
    if (!response.ok || !Array.isArray(result.candidates)) throw new Error();
    const selected = CANDIDATE_ID.value.trim().toLowerCase();
    const placeholder = result.candidates.length ? '選擇候選圖' : '目前沒有候選圖';
    CANDIDATE_RECENT.replaceChildren(new Option(placeholder, ''));
    const slots = { C01: '角色一', C02: '角色二', L01: '場景', P01: '道具', S01: '光線' };
    const variants = { profile: '側臉', expression: '表情', lighting: '光線', 'photo-edit': '實物照片改作' };
    const selectedVision = new Set([...VISION_CANDIDATES.querySelectorAll('input:checked')].map((input) => input.value));
    VISION_CANDIDATES.replaceChildren();
    for (const candidate of result.candidates) {
      const name = candidate.shot_number ? `第 ${candidate.shot_number} 鏡首圖` :
        [slots[candidate.slot] ?? candidate.slot, variants[candidate.variant]].filter(Boolean).join(' ');
      const state = CANDIDATE_STATES[candidate.status] ?? candidate.status;
      CANDIDATE_RECENT.add(new Option(`${name} · ${state} · ${candidate.operation_id.slice(0, 8)}`,
        candidate.operation_id));
      if (candidate.status === 'READY_FOR_REVIEW') {
        const label = document.createElement('label');
        label.className = 'check-line';
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = candidate.operation_id;
        input.dataset.parent = candidate.parent_operation_id ?? '';
        input.checked = selectedVision.has(candidate.operation_id);
        label.append(input, `${name} ・ ${candidate.operation_id.slice(0, 8)}`);
        VISION_CANDIDATES.append(label);
      }
    }
    if (result.candidates.some((candidate) => candidate.operation_id === selected)) CANDIDATE_RECENT.value = selected;
    CANDIDATE_RECENT.disabled = result.candidates.length === 0;
    candidateListLoaded = true;
  } catch {
    if (!candidateListLoaded) CANDIDATE_RECENT.replaceChildren(new Option('無法讀取清單，可用原 ID 查詢', ''));
  } finally {
    CANDIDATE_REFRESH.disabled = false;
  }
}

CANDIDATE_PANEL.addEventListener('toggle', () => {
  if (CANDIDATE_PANEL.open && !candidateListLoaded) void loadRecentCandidates();
});
VISION_PANEL.addEventListener('toggle', () => {
  if (VISION_PANEL.open && !candidateListLoaded) void loadRecentCandidates();
});
document.querySelector('#episode-vision-current-bundle').addEventListener('click', async () => {
  try {
    const { result } = await fetchResult('/api/production/first-episode/video-review');
    if (result.available && result.status === 'COMFY_ASSEMBLY_REVIEW' && /^[a-f0-9]{64}$/.test(result.bundle_sha256)) {
      document.querySelector('#episode-vision-bundle').value = result.bundle_sha256;
      return;
    }
  } catch { /* Display the same local status for an unavailable review. */ }
  VISION_STATUS.textContent = '目前沒有可查驗的 Comfy 審片包。';
});
CANDIDATE_REFRESH.addEventListener('click', () => { void loadRecentCandidates(); });
CANDIDATE_RECENT.addEventListener('change', () => {
  if (!CANDIDATE_RECENT.value || candidateSaving) return;
  CANDIDATE_ID.value = CANDIDATE_RECENT.value;
  CANDIDATE_LOOKUP.requestSubmit();
});

CANDIDATE_LOOKUP.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (candidateSaving) return;
  clearCandidateView();
  const current = candidateRead;
  const operation = CANDIDATE_ID.value.trim().toLowerCase();
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(operation)) {
    CANDIDATE_STATUS.textContent = '請輸入 Comfy 候選原 ID。';
    return;
  }
  try {
    if (pendingCandidate && pendingCandidate.candidate_id === operation) {
      const saved = await fetchResult(`${BASE}/${pendingCandidate.operation_id}`);
      if (current !== candidateRead) return;
      if (saved.response.ok && saved.result.status === 'SAVED' && saved.result.operation_id === pendingCandidate.operation_id &&
          saved.result.snapshot?.generation?.evidence === 'Comfy prompt ' + operation) {
        finishCandidateAdoption(saved.result);
        return;
      }
    }
    const { response, result } = await fetchResult(`${CANDIDATE_API}/${operation}`);
    if (current !== candidateRead) return;
    if (!response.ok || result.status !== 'READY_FOR_REVIEW') {
      CANDIDATE_STATUS.textContent = (CANDIDATE_STATES[result.status] ?? '暫時無法查詢。') + ' 原 ID ' + operation;
      return;
    }
    const image = document.createElement('img');
    image.width = Math.min(result.approval.width, 320);
    image.alt = `${result.approval.slot} Comfy 候選圖`;
    image.addEventListener('load', () => {
      if (current !== candidateRead) return;
      shownCandidate = result;
      const samePending = pendingCandidate?.candidate_id === operation;
      const derivative = ['profile', 'expression', 'keyframe'].includes(result.approval.variant);
      CANDIDATE_ADOPT.hidden = derivative || (!!pendingCandidate && !samePending);
      CANDIDATE_RIGHTS.readOnly = samePending;
      CANDIDATE_RIGHTS.value = samePending ? pendingCandidate.rights : '';
      CANDIDATE_CONFIRM.checked = samePending;
      CANDIDATE_BUTTON.textContent = samePending ? '使用原採用 ID 重試' : '採用為正式參考圖';
      CANDIDATE_STATUS.textContent = derivative ? '這是逐鏡素材，保留於原候選收據供鏡頭使用。'
        : pendingCandidate && !samePending ? `請先查回另一張候選圖的採用結果。候選 ID ${pendingCandidate.candidate_id}`
        : result.approval.photo ? `${result.approval.slot} 實物照片改作。請核對造型及來源再採用。${result.approval.photo.credit} · ${result.approval.photo.license}`
        : `${result.approval.slot} 候選圖已驗證。請核對人物、場景或道具再採用。`;
    }, { once: true });
    image.addEventListener('error', () => {
      if (current === candidateRead) CANDIDATE_STATUS.textContent = '候選圖無法預覽，請依原 ID 查詢。';
    }, { once: true });
    image.src = `${CANDIDATE_API}/${operation}/media`;
    CANDIDATE_PREVIEW.replaceChildren(image);
  } catch {
    if (current === candidateRead) CANDIDATE_STATUS.textContent = '無法查詢候選圖，請保留原 ID。';
  }
});

CANDIDATE_ADOPT.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!shownCandidate || candidateSaving || !CANDIDATE_CONFIRM.checked) return;
  const current = candidateRead;
  const { operation_id: candidate_id, replaces } = shownCandidate;
  const payload = pendingCandidate ?? { operation_id: crypto.randomUUID(), candidate_id, replaces,
    rights: CANDIDATE_RIGHTS.value, reviewed: true };
  if (payload.candidate_id !== candidate_id) return;
  storeCandidatePending(payload);
  candidateSaving = CANDIDATE_BUTTON.disabled = true;
  try {
    const { response, result } = await fetchResult(`${CANDIDATE_API}/adopt`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    });
    if (response.status >= 500) throw new Error();
    if (current !== candidateRead) return;
    if (response.ok && result.status === 'SAVED') finishCandidateAdoption(result);
    else {
      storeCandidatePending(undefined);
      CANDIDATE_ADOPT.hidden = true;
      CANDIDATE_STATUS.textContent = result.message ?? '請重查候選圖和目前素材版本。';
    }
  } catch {
    if (current === candidateRead) {
      CANDIDATE_RIGHTS.readOnly = true;
      CANDIDATE_BUTTON.textContent = '使用原採用 ID 重試';
      CANDIDATE_STATUS.textContent = '採用結果待確認。原採用 ID ' + payload.operation_id;
    }
  } finally {
    candidateSaving = CANDIDATE_BUTTON.disabled = false;
  }
});
