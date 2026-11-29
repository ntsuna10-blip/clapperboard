import { openReviewInVlc } from './vlc.js';

const OPEN_BUTTON = document.querySelector('#open-episode');
const DIALOG = document.querySelector('#episode-dialog');
const TITLE = document.querySelector('#episode-title');
const STATUS = document.querySelector('#episode-status');
const ANIMATIC = document.querySelector('#episode-animatic-link');
const VIDEO_REVIEW = document.querySelector('#episode-video-review');
const REVIEW_PLAY = document.querySelector('#episode-review-play');
const REVIEW_VLC = document.querySelector('#episode-review-vlc');
const REVIEW_VLC_STATUS = document.querySelector('#episode-review-vlc-status');
const REVIEW_PLAYER = document.querySelector('#episode-review-player');
const REVIEW_VIDEO = document.querySelector('#episode-review-video');
const REVIEW_CHAPTER = document.querySelector('#episode-review-chapter');
const REVIEW_MESSAGE = document.querySelector('#episode-review-message');
const REVIEW_MEDIA_PATH = '/first-episode/video-review/';
const REVIEW_VIDEO_NAME = 'ep01-animatic-review.mp4';
const REVIEW_VIDEO_PATH = REVIEW_MEDIA_PATH + REVIEW_VIDEO_NAME;
const REVIEW_DOWNLOADS = VIDEO_REVIEW.querySelectorAll('[data-review-download]');
const REVIEW_FOLEY = document.querySelector('#episode-review-foley');
const REVIEW_SOURCES = document.querySelector('#episode-review-sources');
const REVIEW_DELIVERY = document.querySelector('#episode-review-delivery');
const REVIEW_ARCHIVE = document.querySelector('#episode-review-archive');
const HUMAN_PANEL = document.querySelector('#episode-human-review');
const HUMAN_FORM = document.querySelector('#episode-human-form');
const HUMAN_FIELDS = document.querySelector('#episode-human-fields');
const HUMAN_RETRY = document.querySelector('#episode-human-retry');
const HUMAN_STATUS = document.querySelector('#episode-human-status');
const HUMAN_DOWNLOAD = document.querySelector('#episode-human-download');
const HUMAN_VERSION = document.querySelector('#episode-human-version');
const HUMAN_ISSUE_TIME = document.querySelector('#episode-human-issue-time');
const HUMAN_LOOKUP = document.querySelector('#episode-human-lookup');
const HUMAN_LOOKUP_RESULT = document.querySelector('#episode-human-lookup-result');
const HUMAN_API = '/api/production/first-episode/human-review';
const HUMAN_PENDING_KEY = 'ls4-first-episode-human-review-pending';
const HUMAN_CHECKS = ['playback', 'continuity', 'voice', 'subtitles', 'story'];
const EXPORT_REFRESH = document.querySelector('#episode-export-refresh');
const EXPORT_STATUS = document.querySelector('#episode-export-status');
const EXPORT_API = '/api/production/first-episode/exports';
const EXPORT_KEY = 'ls4-first-episode-export-id';
const OPERATION_UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const REFERENCES = document.querySelector('#episode-references');
const SHOTS = document.querySelector('#episode-shots');
let requestId = 0;
let assets;
let audio;
let exportPending;
let exportRead = 0;
let reviewRead = 0;
let reviewBundle;
let reviewVlcPending = false;
let humanRead = 0;
let humanLookupRead = 0;
let humanCurrent;
let humanPending;
let humanSaving = false;

try {
  const pending = JSON.parse(sessionStorage.getItem(HUMAN_PENDING_KEY));
  if (OPERATION_UUID.test(pending?.operation_id ?? '') && /^[a-f0-9]{64}$/.test(pending.bundle_sha256)) {
    humanPending = pending;
  }
} catch {
  // Only the active tab can keep the unsent form when browser storage is unavailable.
}

try {
  const saved = localStorage.getItem(EXPORT_KEY);
  if (OPERATION_UUID.test(saved ?? '')) exportPending = saved;
} catch {
  // The workbench can still read the latest stored operation from the backend.
}
let episodeModules;

function loadEpisodeModules() {
  episodeModules ??= {
    assets: import('/episode-assets.js').then((module) => {
      assets = module;
      return module;
    }).catch(() => null),
    audio: import('/episode-audio.js').then((module) => {
      audio = module;
      return module;
    }).catch(() => null),
  };
  return episodeModules;
}

function formatTime(frame, fps) {
  const seconds = Math.floor(frame / fps);
  const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
  const remainder = String(seconds % 60).padStart(2, '0');
  const subframe = String(frame % fps).padStart(2, '0');
  return `${minutes}:${remainder}:${subframe}`;
}

function createText(tag, value) {
  const element = document.createElement(tag);
  element.textContent = value;
  return element;
}

function renderPlan(plan) {
  const { fps, frames } = plan.video;
  TITLE.textContent = `《${plan.title}》〈${plan.episode_title}〉`;
  STATUS.textContent = `V${plan.story_version} ・ ${plan.shots.length} 鏡 ・ ${frames / fps} 秒`;
  REFERENCES.replaceChildren(
    createText('p', plan.style),
    ...Object.values(plan.references).map((ref) => createText('p', `${ref.name} ・ ${ref.brief}`)),
    ...plan.continuity.map((note) => createText('p', note)),
  );
  const rows = plan.shots.map((shot) => {
    const row = document.createElement('li');
    const details = document.createElement('details');
    const start = formatTime(shot.start_frame, fps);
    const end = formatTime(shot.end_frame, fps);
    const trial = plan.trial_shots.includes(shot.number) ? ' ・ 優先試作' : '';
    details.append(
      createText('summary', `第 ${shot.number} 鏡 ・ ${start}–${end}${trial}`),
      createText('p', shot.picture),
      createText('p', shot.sound),
      createText('p', `素材 ・ ${shot.references.map((id) => `${plan.references[id].name} ${id}`).join('、')}`),
    );
    for (const line of shot.dialogue) {
      details.append(createText('p', `${plan.references[line.speaker].name}：「${line.text}」`));
    }
    if (shot.end_frame === frames) {
      const card = document.createElement('blockquote');
      card.append(...plan.end_card.map((line) => createText('p', line)));
      details.append(card);
    }
    row.append(details);
    return row;
  });
  SHOTS.replaceChildren(...rows);
  REVIEW_CHAPTER.replaceChildren(...plan.shots.map((shot) => new Option(
    `第 ${shot.number} 鏡 ・ ${formatTime(shot.start_frame, fps)}`, String(shot.start_frame / fps),
  )));
}

function renderEmptyPlan() {
  TITLE.textContent = '首集分鏡';
  STATUS.textContent = '尚無首集分鏡。請先前往 Comfy 製作流程建立分鏡，或載入本機首集計畫後再開啟。';
  REFERENCES.replaceChildren(createText('p', '這個資料目錄還沒有首集分鏡計畫。'));
  SHOTS.replaceChildren();
  REVIEW_CHAPTER.replaceChildren();
}

function resetReviewPlayer() {
  REVIEW_VIDEO.querySelector('track')?.remove();
  if (REVIEW_VIDEO.hasAttribute('src')) {
    REVIEW_VIDEO.pause();
    REVIEW_VIDEO.removeAttribute('src');
    REVIEW_VIDEO.load();
  }
  REVIEW_PLAYER.hidden = true;
  REVIEW_CHAPTER.disabled = true;
  REVIEW_CHAPTER.selectedIndex = 0;
  REVIEW_MESSAGE.textContent = '';
}

function seekReviewChapter() {
  const start = Number(REVIEW_CHAPTER.value);
  if (Number.isFinite(start) && start >= 0 && start < REVIEW_VIDEO.duration) {
    REVIEW_VIDEO.currentTime = start;
  }
}

async function openEpisode() {
  if (DIALOG.open) return;
  const currentRequest = ++requestId;
  TITLE.textContent = '首集分鏡';
  STATUS.textContent = '讀取首集分鏡…';
  ANIMATIC.hidden = true;
  VIDEO_REVIEW.hidden = true;
  VIDEO_REVIEW.open = false;
  HUMAN_PANEL.open = false;
  HUMAN_FORM.hidden = true;
  HUMAN_RETRY.hidden = true;
  humanLookupRead += 1;
  HUMAN_LOOKUP.reset();
  HUMAN_LOOKUP_RESULT.textContent = '';
  humanCurrent = undefined;
  bindReviewVersion(undefined);
  resetReviewPlayer();
  REVIEW_FOLEY.hidden = true;
  REVIEW_SOURCES.hidden = true;
  REVIEW_DELIVERY.hidden = true;
  REVIEW_ARCHIVE.hidden = true;
  REFERENCES.replaceChildren();
  SHOTS.replaceChildren();
  BATCH_PANEL.open = false;
  BATCH_ROWS.replaceChildren();
  assets?.clearEpisodeAssets();
  audio?.closeEpisodeAudio();
  DIALOG.showModal();
  const modules = loadEpisodeModules();
  void refreshVideoReview();
  void readExport({ refreshReview: false });
  try {
    const response = await fetch('/api/production/first-episode', { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error('Episode unavailable');
    const result = await response.json();
    if (currentRequest === requestId && DIALOG.open) {
      // A 200 response without a plan is the documented "no local plan yet"
      // state, not a read failure. Only transport, 5xx or malformed payloads
      // reach the retry error below.
      if (!result?.plan) {
        renderEmptyPlan();
        return;
      }
      renderPlan(result.plan);
      void fetch('/api/production/first-episode/animatic', { signal: AbortSignal.timeout(10000) })
        .then((response) => response.ok ? response.json() : null)
        .then((review) => {
          const motion = review?.path === '/first-episode/animatic/motion-v3/';
          const expanded = review?.path === '/first-episode/animatic/motion-v4/';
          const scored = review?.path === '/first-episode/animatic/motion-v6/';
          const lipSync = review?.path === '/first-episode/animatic/motion-v9/';
          const retimed = review?.path === '/first-episode/animatic/motion-v10/';
          const reaction = review?.path === '/first-episode/animatic/motion-v11/';
          if (currentRequest === requestId && DIALOG.open && review?.available
              && (reaction || retimed || lipSync || scored || expanded || motion || review.path === '/first-episode/animatic/')) {
            ANIMATIC.href = review.path;
            ANIMATIC.textContent = (reaction || retimed) ? '播放 88 秒動畫草稿（含重定時字幕）'
              : lipSync ? '播放 88 秒動畫草稿（含對白口型與配樂）'
              : scored ? '播放 88 秒動畫草稿（含音效與配樂）'
              : expanded ? '播放 88 秒有限動畫草稿（15 鏡）'
              : motion ? '播放 88 秒草稿（含四鏡動態試作）' : '播放 88 秒有聲分鏡草稿';
            ANIMATIC.hidden = false;
          }
        }).catch(() => {});
      void modules.audio.then((audioModule) => {
        if (audioModule && currentRequest === requestId && DIALOG.open) audioModule.openEpisodeAudio(result);
      });
      const module = await modules.assets;
      if (module && currentRequest === requestId && DIALOG.open) void module.loadEpisodeAssets(result);
    }
  } catch {
    if (currentRequest === requestId && DIALOG.open) {
      STATUS.textContent = '無法讀取首集分鏡。請關閉後再試一次。';
    }
  }
}

OPEN_BUTTON.addEventListener('click', openEpisode);

const BATCH_PANEL = document.querySelector('#episode-batch-panel');
const BATCH_REFRESH = document.querySelector('#episode-batch-refresh');
const BATCH_STATUS = document.querySelector('#episode-batch-status');
const BATCH_ROWS = document.querySelector('#episode-batch-rows');
const COMPOSE_API = '/api/production/first-episode/compositions';
const COMPOSE_PANEL = document.querySelector('#episode-compose');
const COMPOSE_FORM = document.querySelector('#episode-compose-form');
const COMPOSE_SHOTS = document.querySelector('#episode-compose-shots');
const COMPOSE_SUBMIT = document.querySelector('#episode-compose-submit');
const COMPOSE_LOOKUP = document.querySelector('#episode-compose-lookup');
const COMPOSE_STATUS = document.querySelector('#episode-compose-status');
const COMPOSE_DOWNLOADS = document.querySelector('#episode-compose-downloads');
const COMPOSE_PLAY = document.querySelector('#episode-compose-play');
const COMPOSE_VIDEO = document.querySelector('#episode-compose-video');
const COMPOSE_KEY = 'ls4-first-episode-composition';
const COMPOSE_PENDING_PREFIX = 'ls4-first-episode-composition-pending-';
let composeDraft;
let composePending;
let composeRead = 0;

function compositionPending(operation) {
  try {
    const data = JSON.parse(localStorage.getItem(COMPOSE_PENDING_PREFIX + operation));
    if (data?.operation_id === operation && Array.isArray(data.segments)) return data;
  } catch {
    // The current tab can still retain its original request.
  }
  return undefined;
}

function invalidateComposition() {
  composeRead += 1;
  composeDraft = undefined;
  COMPOSE_SUBMIT.disabled = !composePending;
  COMPOSE_SUBMIT.textContent = composePending ? '再次送出原合成' : '排入整片合成';
}

function compositionChoices(report) {
  COMPOSE_PANEL.hidden = report.composition_supported !== true;
  if (COMPOSE_PANEL.hidden || COMPOSE_SHOTS.children.length) return;
  if (OPERATION_UUID.test(report.composition_source_operation_id ?? '')) {
    COMPOSE_FORM.elements.source.value = report.composition_source_operation_id;
  }
  for (const shot of report.shots) {
    const row = document.createElement('li');
    const label = createText('label', '第 ' + shot.shot + ' 鏡影片任務 ID');
    const input = document.createElement('input');
    input.name = 'shot-' + shot.shot;
    input.maxLength = 36;
    input.dataset.frames = shot.end_frame - shot.start_frame;
    input.autocomplete = 'off';
    if (['FULL_CANDIDATE_RECORDED', 'SHORT_CANDIDATE_RECORDED'].includes(shot.status)) {
      input.value = shot.video_candidate.provider_job_id;
      input.dataset.recorded = input.value;
      input.dataset.availableFrames = shot.video_candidate.frames;
    }
    label.append(input);
    row.append(label);
    COMPOSE_SHOTS.append(row);
  }
  invalidateComposition();
  try {
    const pendingKey = Object.keys(localStorage).find((key) => key.startsWith(COMPOSE_PENDING_PREFIX));
    const original = composePending?.operation_id ?? pendingKey?.slice(COMPOSE_PENDING_PREFIX.length) ?? localStorage.getItem(COMPOSE_KEY);
    if (OPERATION_UUID.test(original ?? '')) {
      COMPOSE_LOOKUP.elements.operation.value = original;
      void lookupComposition(original);
    }
  } catch {
    // The lookup form remains available.
  }
}

async function composeRequest(path, body) {
  const response = await fetch(path, {
    ...(body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
    signal: AbortSignal.timeout(15000),
  });
  if (!response.ok && response.status !== 409) throw new Error();
  return response.json();
}

function renderComposition(receipt) {
  if (composePending?.operation_id === receipt.operation_id && !['UNKNOWN', 'NOT_FOUND'].includes(receipt.status)) {
    composePending = undefined;
    try { localStorage.removeItem(COMPOSE_PENDING_PREFIX + receipt.operation_id); } catch { /* The in-memory request is settled. */ }
    invalidateComposition();
  }
  COMPOSE_DOWNLOADS.hidden = receipt.status !== 'SUCCEEDED';
  COMPOSE_PLAY.hidden = COMPOSE_DOWNLOADS.hidden;
  clearCompositionPlayer();
  const messages = {
    QUEUED: '已排入，等候日間與合成資源。', RUNNING: '整片合成中。', SUCCEEDED: '合成完成並已驗證。',
    FAILED: '合成未完成。', CANCELLED: '已取消合成。', UNKNOWN: '結果待查，請保留原 ID。', NOT_FOUND: '查無原合成。',
    CONFLICT: '原操作內容已不同，請查詢原收據。',
  };
  const waiting = {
    DISK_SPACE_LIMIT: '磁碟空間不足。空間恢復後會以原 ID 繼續。',
    QUIET_HOURS: '已排入，會在日間以原 ID 繼續。',
  };
  const message = (receipt.status === 'QUEUED' ? waiting[receipt.reason] : undefined)
    ?? messages[receipt.status] ?? '合成未排入。';
  COMPOSE_STATUS.textContent = message + ' 原 ID ' + receipt.operation_id;
  if (receipt.status === 'SUCCEEDED') {
    for (const link of COMPOSE_DOWNLOADS.querySelectorAll('a')) {
      link.href = COMPOSE_API + '/' + receipt.operation_id + '/' + link.dataset.composeFile + '?download=1';
    }
  }
}

function clearCompositionPlayer() {
  COMPOSE_VIDEO.hidden = true;
  if (COMPOSE_VIDEO.hasAttribute('src')) {
    COMPOSE_VIDEO.pause();
    COMPOSE_VIDEO.removeAttribute('src');
    COMPOSE_VIDEO.querySelector('track')?.remove();
    COMPOSE_VIDEO.load();
  }
}

COMPOSE_PLAY.addEventListener('click', () => {
  const media = COMPOSE_DOWNLOADS.querySelector('[data-compose-file="ep01-animatic-review.mp4"]');
  if (COMPOSE_PLAY.hidden || !media?.href || COMPOSE_VIDEO.hasAttribute('src')) return;
  const source = new URL(media.href);
  source.search = '';
  const track = document.createElement('track');
  track.kind = 'subtitles';
  track.srclang = 'zh-TW';
  track.label = '繁體中文';
  track.default = true;
  track.src = new URL('ep01-zh-TW.vtt', source).href;
  COMPOSE_VIDEO.append(track);
  COMPOSE_VIDEO.src = source.href;
  COMPOSE_VIDEO.hidden = false;
});

async function lookupComposition(operation) {
  if (!OPERATION_UUID.test(operation)) {
    COMPOSE_STATUS.textContent = '請輸入完整的合成原操作 ID。';
    return;
  }
  composePending = composePending?.operation_id === operation ? composePending : compositionPending(operation);
  invalidateComposition();
  const request = ++composeRead;
  try {
    const result = await composeRequest(COMPOSE_API + '/' + operation);
    if (request === composeRead) renderComposition(result);
  } catch {
    if (request === composeRead) COMPOSE_STATUS.textContent = '暫時無法查詢。原 ID ' + operation;
  }
}

COMPOSE_FORM.addEventListener('input', invalidateComposition);
COMPOSE_FORM.addEventListener('submit', async (event) => {
  event.preventDefault();
  invalidateComposition();
  if (composePending) {
    COMPOSE_STATUS.textContent = '請先查詢未確認的合成，或以同一原 ID 再次送出。';
    return;
  }
  const source = COMPOSE_FORM.elements.source.value.trim().toLowerCase();
  const segments = [...COMPOSE_SHOTS.querySelectorAll('input')].filter((input) => input.value.trim()).map((input) => {
    const id = input.value.trim().toLowerCase();
    const frames = id === input.dataset.recorded
      ? Math.min(Number(input.dataset.frames), Number(input.dataset.availableFrames)) : Number(input.dataset.frames);
    return { shot: Number(input.name.slice(5)), provider_job_id: id, in_frame: 0, frames };
  });
  if (!OPERATION_UUID.test(source) || !segments.length || segments.some((clip) => !OPERATION_UUID.test(clip.provider_job_id))) {
    COMPOSE_STATUS.textContent = '請填入首集流程原 ID 與已驗影片任務 ID。';
    return;
  }
  const request = ++composeRead;
  const body = { operation_id: crypto.randomUUID(), source_operation_id: source, segments };
  try {
    const result = await composeRequest(COMPOSE_API + '/preview', body);
    if (request !== composeRead) return;
    if (result.status === 'READY_FOR_ASSEMBLY') {
      COMPOSE_STATUS.textContent = '15 鏡選片符合合成規格。';
      COMPOSE_SUBMIT.disabled = false;
      composeDraft = body;
    } else {
      const missing = Object.entries(result.missing_frames_by_shot ?? {}).map(([shot, frames]) => '第 ' + shot + ' 鏡缺 ' + frames + ' 格');
      COMPOSE_STATUS.textContent = missing.length ? missing.join('、') : '請確認參考素材、原配音與合成所需的檔案。';
    }
  } catch {
    if (request === composeRead) COMPOSE_STATUS.textContent = '找不到足長的原影片，或原流程與選片版本不符。';
  }
});
COMPOSE_SUBMIT.addEventListener('click', async () => {
  const body = composePending ?? composeDraft;
  if (!body || COMPOSE_SUBMIT.disabled) return;
  composePending = body;
  invalidateComposition();
  COMPOSE_SUBMIT.disabled = true;
  const request = composeRead;
  COMPOSE_LOOKUP.elements.operation.value = body.operation_id;
  try {
    localStorage.setItem(COMPOSE_KEY, body.operation_id);
    localStorage.setItem(COMPOSE_PENDING_PREFIX + body.operation_id, JSON.stringify(body));
  } catch {
    // The current tab can still look up its original request.
  }
  try {
    const result = await composeRequest(COMPOSE_API, body);
    if (request === composeRead) renderComposition(result);
  } catch {
    if (request === composeRead) COMPOSE_STATUS.textContent = '送出結果待查。原 ID ' + body.operation_id;
  } finally {
    if (composePending?.operation_id === body.operation_id) COMPOSE_SUBMIT.disabled = false;
  }
});
COMPOSE_LOOKUP.addEventListener('submit', (event) => {
  event.preventDefault();
  void lookupComposition(COMPOSE_LOOKUP.elements.operation.value.trim().toLowerCase());
});
const batchLabels = {
  BLOCKED_ON_REFERENCES: '等候參考圖', KEYFRAME_NEEDED: '待生成首圖', KEYFRAME_REVIEW_PENDING: '有首圖原操作，待核對',
  SHORT_CANDIDATE_RECORDED: '已有短樣片', VIDEO_IN_PROGRESS: '有影片原操作，待對帳', FULL_CANDIDATE_RECORDED: '有足長影片候選',
};

async function refreshBatchPlan() {
  if (BATCH_REFRESH.disabled) return;
  BATCH_REFRESH.disabled = true;
  const readable = requestId;
  BATCH_STATUS.textContent = '讀取整集素材清冊…';
  try {
    const response = await fetch('/api/production/first-episode/batch-plan', { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error();
    const report = await response.json();
    if (readable !== requestId || !DIALOG.open) return;
    const coverage = report.coverage;
    compositionChoices(report);
    BATCH_STATUS.textContent = `參考圖 ${coverage.adopted_references}/${coverage.total_references} · 足長影片候選 ${coverage.full_shot_candidates}/${coverage.total_shots} · 活動流程 ${report.queue.active_groups}/${report.queue.capacity}。整集依依賴準備，同一時間最多一項 GPU 生成。`;
    BATCH_ROWS.replaceChildren();
    for (const shot of report.shots) {
      const row = document.createElement('li');
      const missing = shot.missing_references.length ? `（${shot.missing_references.join('、')}）` : '';
      row.textContent = `第 ${shot.shot} 鏡 · ${batchLabels[shot.status] ?? '待核對'}${missing}`;
      BATCH_ROWS.append(row);
    }
  } catch {
    if (readable === requestId && DIALOG.open) BATCH_STATUS.textContent = '無法讀取素材清冊，可更新重試。';
  } finally {
    BATCH_REFRESH.disabled = false;
  }
}

BATCH_PANEL.addEventListener('toggle', () => {
  if (BATCH_PANEL.open) void refreshBatchPlan();
});
BATCH_REFRESH.addEventListener('click', () => { void refreshBatchPlan(); });

async function refreshVideoReview() {
  const current = ++reviewRead;
  try {
    const response = await fetch('/api/production/first-episode/video-review', { signal: AbortSignal.timeout(10000) });
    const review = response.ok ? await response.json() : null;
    if (!DIALOG.open || current !== reviewRead) return;
    const available = review?.available === true && ['ANIMATIC_REVIEW', 'COMFY_ASSEMBLY_REVIEW'].includes(review.status) && Boolean(review.bundle_sha256);
    bindReviewVersion(available ? review.bundle_sha256 : undefined);
    VIDEO_REVIEW.hidden = !available;
    if (available) VIDEO_REVIEW.querySelector('summary').textContent = review.status === 'COMFY_ASSEMBLY_REVIEW'
      ? '88 秒 Comfy 成片審片' : '88 秒歷史審片草稿';
    REVIEW_FOLEY.hidden = review?.foley !== true;
    REVIEW_SOURCES.hidden = review?.sources !== true;
    REVIEW_DELIVERY.hidden = review?.status !== 'COMFY_ASSEMBLY_REVIEW';
    REVIEW_ARCHIVE.hidden = review?.portable !== true;
  } catch {
    // Keep the last verified display while the workbench connection is unavailable.
  }
}

function reviewDownload(name, version) {
  return `${REVIEW_MEDIA_PATH}${name}?download=1&bundle=${encodeURIComponent(version)}`;
}

function bindReviewVersion(next) {
  const playing = REVIEW_VIDEO.getAttribute('src');
  if (playing && playing !== `${REVIEW_VIDEO_PATH}?bundle=${next}`) resetReviewPlayer();
  if (humanCurrent?.bundle_sha256 !== next) HUMAN_FIELDS.disabled = true;
  for (const link of REVIEW_DOWNLOADS) {
    if (next) link.href = reviewDownload(link.dataset.reviewDownload, next);
    else link.removeAttribute('href');
  }
  if (reviewBundle !== next) REVIEW_VLC_STATUS.textContent = '';
  reviewBundle = next;
  REVIEW_VLC.disabled = !next || reviewVlcPending;
}

function describeHumanReceipt(receipt) {
  const state = receipt.status === 'APPROVED' ? '人工審片通過' : '人工審片待修';
  return `${state} ・ ${receipt.device} ・ 原 ID ${receipt.operation_id}`
    + (receipt.issue_location
      ? ` ・ 第 ${receipt.issue_location.shot} 鏡，${receipt.issue_location.time_ms / 1000} 秒 ・ Comfy 任務 ${receipt.issue_location.provider_job_id}`
      : '')
    + (receipt.notes ? ` ・ ${receipt.notes}` : '');
}

function setHumanPending(pending) {
  humanPending = pending;
  try {
    if (pending) sessionStorage.setItem(HUMAN_PENDING_KEY, JSON.stringify(pending));
    else sessionStorage.removeItem(HUMAN_PENDING_KEY);
  } catch { /* Keep the operation in memory while this page remains open. */ }
}

async function readHumanReview() {
  const current = ++humanRead;
  HUMAN_FIELDS.disabled = true;
  HUMAN_RETRY.hidden = true;
  try {
    const response = await fetch(HUMAN_API, { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error('Human review unavailable');
    const record = await response.json();
    const pending = humanPending;
    let originalMissing = false;
    if (pending && !humanSaving) {
      const lookup = await fetch(`${HUMAN_API}/${pending.operation_id}`, { signal: AbortSignal.timeout(10000) });
      if (!lookup.ok) throw new Error('Original human review unavailable');
      const original = await lookup.json();
      originalMissing = original.status === 'NOT_FOUND';
      if (humanPending === pending && original.bundle_sha256 === pending.bundle_sha256) {
        setHumanPending(undefined);
        if (record.bundle_sha256 === original.bundle_sha256
            && (record.latest?.operation_id ?? null) === pending.previous_operation_id) record.latest = original;
      }
    }
    if (current !== humanRead || !DIALOG.open || !HUMAN_PANEL.open) return;
    HUMAN_FORM.hidden = !record.available;
    if (!record.available) {
      humanCurrent = undefined;
      HUMAN_STATUS.textContent = '可驗片的 MP4 匯出完成後，這裡會開放人工審片。';
      if (humanPending) HUMAN_STATUS.textContent += ' 保留原審片 ID ' + humanPending.operation_id + '。';
      return;
    }
    if (record.bundle_sha256 !== humanCurrent?.bundle_sha256) HUMAN_FORM.reset();
    reviewRead += 1;
    bindReviewVersion(record.bundle_sha256);
    humanCurrent = record;
    const previousPending = originalMissing && humanPending === pending && pending.bundle_sha256 !== record.bundle_sha256
      ? pending : undefined;
    if (previousPending) setHumanPending(undefined);
    HUMAN_VERSION.textContent = record.bundle_sha256;
    HUMAN_ISSUE_TIME.hidden = record.issue_location_available !== true;
    HUMAN_FORM.elements.issue_seconds.disabled = HUMAN_ISSUE_TIME.hidden;
    const phoneName = record.phone_subtitles_available ? 'ep01-phone-review.mp4' : REVIEW_VIDEO_NAME;
    HUMAN_DOWNLOAD.href = reviewDownload(phoneName, record.bundle_sha256);
    HUMAN_DOWNLOAD.textContent = record.phone_subtitles_available
      ? '下載手機審片 MP4（含繁中字幕軌）' : '下載這版 MP4（供手機審片）';
    HUMAN_STATUS.textContent = record.latest ? describeHumanReceipt(record.latest) : '這版 MP4 尚無人工審片收據。';
    HUMAN_FIELDS.disabled = humanSaving || humanPending !== undefined;
    HUMAN_RETRY.hidden = humanSaving || !originalMissing || humanPending?.bundle_sha256 !== record.bundle_sha256;
    if (humanPending) HUMAN_STATUS.textContent = '保留原審片 ID ' + humanPending.operation_id + '，請核對原收據。';
    if (previousPending) HUMAN_STATUS.textContent += ' 舊版原 ID ' + previousPending.operation_id + ' 目前查無收據。';
  } catch {
    if (current === humanRead && DIALOG.open) HUMAN_STATUS.textContent = '暫時無法核對本版審片，請重新查詢。';
  }
}

HUMAN_PANEL.addEventListener('toggle', () => {
  if (HUMAN_PANEL.open && DIALOG.open) void readHumanReview();
});
document.querySelector('#episode-human-refresh').addEventListener('click', () => { void readHumanReview(); });
HUMAN_LOOKUP.addEventListener('submit', async (event) => {
  event.preventDefault();
  const current = ++humanLookupRead;
  const operation = new FormData(HUMAN_LOOKUP).get('operation_id').trim().toLowerCase();
  if (!OPERATION_UUID.test(operation)) {
    HUMAN_LOOKUP_RESULT.textContent = '請輸入完整的審片原 ID。';
    return;
  }
  HUMAN_LOOKUP_RESULT.textContent = '查詢審片收據…';
  try {
    const response = await fetch(`${HUMAN_API}/${operation}`, { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error('Original human review unavailable');
    const receipt = await response.json();
    if (current !== humanLookupRead || !DIALOG.open) return;
    HUMAN_LOOKUP_RESULT.textContent = receipt.status === 'NOT_FOUND'
      ? `目前查無審片收據 ・ 原 ID ${operation}`
      : `${describeHumanReceipt(receipt)} ・ 版本 ${receipt.bundle_sha256}`;
  } catch {
    if (current === humanLookupRead && DIALOG.open) HUMAN_LOOKUP_RESULT.textContent = '暫時無法查詢原審片收據。';
  }
});
HUMAN_FORM.addEventListener('submit', (event) => {
  event.preventDefault();
  if (!humanCurrent || humanPending || humanSaving || humanCurrent.bundle_sha256 !== reviewBundle) return;
  const form = new FormData(HUMAN_FORM);
  const checks = Object.fromEntries(HUMAN_CHECKS.map((key) => [key, form.get(key)]));
  const hasIssue = Object.values(checks).includes('ISSUE');
  if ((hasIssue && !form.get('notes').trim()) || (!hasIssue && !form.has('watched_on_phone'))) {
    HUMAN_STATUS.textContent = hasIssue ? '請填寫待修項目的備註。' : '請確認已在手機完整觀看。';
    return;
  }
  const seconds = form.get('issue_seconds');
  const location = hasIssue && seconds !== null && seconds !== ''
    ? { issue_time_ms: Math.round(Number(seconds) * 1000) } : {};
  setHumanPending({
    ...location,
    operation_id: crypto.randomUUID(), previous_operation_id: humanCurrent.latest?.operation_id ?? null,
    bundle_sha256: humanCurrent.bundle_sha256, device: form.get('device'), notes: form.get('notes'), checks,
    tried_on_phone: form.has('tried_on_phone'), watched_on_phone: form.has('watched_on_phone'),
  });
  void saveHumanReview(humanPending);
});

HUMAN_RETRY.addEventListener('click', () => {
  if (humanPending && humanPending.bundle_sha256 === humanCurrent?.bundle_sha256) void saveHumanReview(humanPending);
});

async function saveHumanReview(pending) {
  if (humanSaving) return;
  humanSaving = true;
  HUMAN_FIELDS.disabled = true;
  HUMAN_RETRY.hidden = true;
  let feedback;
  try {
    const response = await fetch(HUMAN_API, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(pending), signal: AbortSignal.timeout(10000) });
    if (response.status === 409 || response.status === 422) {
      setHumanPending(undefined);
      feedback = response.status === 409
        ? '版本或審片已更新，請核對後再保存。' : '請核對手機資料與審片結果。';
    } else {
      if (!response.ok) throw new Error('Human review save unavailable');
      const saved = await response.json();
      if (saved.operation_id !== pending.operation_id || saved.bundle_sha256 !== pending.bundle_sha256) {
        throw new Error('Human review receipt differs from submitted version');
      }
      setHumanPending(undefined);
    }
  } catch {
    // The follow-up query checks the original operation before the same payload can be retried.
  } finally {
    humanSaving = false;
  }
  if (!DIALOG.open || !HUMAN_PANEL.open) return;
  await readHumanReview();
  if (feedback && DIALOG.open && HUMAN_PANEL.open) HUMAN_STATUS.textContent = feedback;
}

async function readExport({ refreshReview = true } = {}) {
  const current = ++exportRead;
  try {
    const path = exportPending ? `${EXPORT_API}/${exportPending}` : EXPORT_API;
    const response = await fetch(path, { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error('Export lookup unavailable');
    const record = await response.json();
    if (current !== exportRead || !DIALOG.open) return;
    const labels = {
      CANCELED: '舊網頁匯出已取消，影片生成請使用 Comfy。',
      SUCCEEDED: '舊審片輸出可播放及下載。', FAILED: '舊匯出未通過驗片。',
      UNKNOWN: '舊匯出結果待確認，請保留原 ID。',
      RUNNING: '舊服務仍回報執行中，請依原 ID 查核。',
      QUEUED: '舊收據顯示排隊中，請依原 ID 查核。',
    };
    EXPORT_STATUS.textContent = record.operation_id && record.status !== 'NOT_FOUND'
      ? (labels[record.status] ?? '請核對舊匯出收據。') + ' 原 ID ' + record.operation_id
      : '沒有舊匯出收據。';
    if (refreshReview && record.status === 'SUCCEEDED') void refreshVideoReview();
  } catch {
    if (current === exportRead && DIALOG.open) {
      EXPORT_STATUS.textContent = exportPending ? '暫時無法查詢舊收據。原 ID ' + exportPending : '';
    }
  }
}

document.querySelector('#episode-open-workflow').addEventListener('click', () => {
  DIALOG.close();
  document.querySelector('#open-workflow').click();
});
EXPORT_REFRESH.addEventListener('click', () => { void readExport(); });
REVIEW_VLC.addEventListener('click', async () => {
  const version = reviewBundle;
  if (!version || reviewVlcPending) return;
  reviewVlcPending = true;
  REVIEW_VLC.disabled = true;
  const message = await openReviewInVlc({ source: 'episode', bundle_sha256: version });
  reviewVlcPending = false;
  if (reviewBundle === version) REVIEW_VLC_STATUS.textContent = message;
  REVIEW_VLC.disabled = !reviewBundle;
});

REVIEW_PLAY.addEventListener('click', () => {
  if (!reviewBundle) return;
  const playbackRequest = requestId;
  REVIEW_PLAYER.hidden = false;
  const selected = `${REVIEW_VIDEO_PATH}?bundle=${reviewBundle}`;
  if (REVIEW_VIDEO.getAttribute('src') !== selected || REVIEW_VIDEO.error) {
    REVIEW_MESSAGE.textContent = '';
    REVIEW_VIDEO.src = selected;
    REVIEW_VIDEO.querySelector('track')?.remove();
    const captions = document.createElement('track');
    captions.kind = 'subtitles';
    captions.srclang = 'zh-TW';
    captions.label = '繁體中文';
    captions.src = `${REVIEW_MEDIA_PATH}ep01-zh-TW.vtt?bundle=${reviewBundle}`;
    REVIEW_VIDEO.append(captions);
    captions.track.mode = 'showing';
  }
  void REVIEW_VIDEO.play().catch((error) => {
    if (error.name !== 'AbortError' && !REVIEW_VIDEO.error && playbackRequest === requestId
        && DIALOG.open && VIDEO_REVIEW.open && REVIEW_VIDEO.paused) {
      REVIEW_MESSAGE.textContent = '請使用影片下方的播放控制項開始播放。';
    }
  });
  REVIEW_VIDEO.focus();
});
REVIEW_CHAPTER.addEventListener('change', seekReviewChapter);
REVIEW_VIDEO.addEventListener('loadedmetadata', () => {
  REVIEW_CHAPTER.disabled = REVIEW_PLAYER.hidden || !DIALOG.open;
});
REVIEW_VIDEO.addEventListener('playing', () => { REVIEW_MESSAGE.textContent = ''; });
REVIEW_VIDEO.addEventListener('timeupdate', () => {
  for (const option of REVIEW_CHAPTER.options) {
    if (Number(option.value) > REVIEW_VIDEO.currentTime) break;
    REVIEW_CHAPTER.value = option.value;
  }
});
REVIEW_VIDEO.addEventListener('error', () => {
  if (!REVIEW_VIDEO.hasAttribute('src')) return;
  REVIEW_CHAPTER.disabled = true;
  REVIEW_MESSAGE.textContent = '目前無法播放這份審片。請重新開啟首集分鏡以核對檔案。';
});
VIDEO_REVIEW.addEventListener('toggle', () => {
  if (!VIDEO_REVIEW.open) REVIEW_VIDEO.pause();
});
DIALOG.addEventListener('close', () => {
  exportRead += 1;
  reviewRead += 1;
  humanRead += 1;
  invalidateComposition();
  clearCompositionPlayer();
  resetReviewPlayer();
  assets?.clearEpisodeAssets();
  audio?.closeEpisodeAudio();
});
OPEN_BUTTON.disabled = false;
