import { openReviewInVlc } from './vlc.js';
import {encodeFile} from './episode-assets.js';

const DIALOG = document.querySelector('#workflow-dialog');
const OPEN = document.querySelector('#open-workflow');
const TITLE = DIALOG.querySelector('#workflow-title-field');
const PALETTE = DIALOG.querySelector('#workflow-kind');
const VIEWPORT = DIALOG.querySelector('#workflow-viewport');
const LIST = DIALOG.querySelector('#workflow-nodes');
const WIRES = LIST.querySelector('#workflow-wires');
const ZOOM = DIALOG.querySelector('#workflow-zoom');
const OUTPUT = DIALOG.querySelector('#workflow-source');
const INPUT = DIALOG.querySelector('#workflow-target');
const EDGE_STATUS = DIALOG.querySelector('#workflow-edge-feedback');
const EDGE_LOCATORS = DIALOG.querySelector('#workflow-edge-locators');
const LINKS = DIALOG.querySelector('#workflow-links');
const TEMPLATES = DIALOG.querySelector('#workflow-templates');
const STYLE_SUMMARY = DIALOG.querySelector('#workflow-style-summary');
const STYLE_PREVIEW = DIALOG.querySelector('#workflow-style-preview');
const STYLE_SOURCE = STYLE_PREVIEW.querySelector('#workflow-style-preview-source');
const STYLE_STAGES = STYLE_PREVIEW.querySelector('#workflow-style-preview-stages');
const QUEUE_FIRST_EPISODE = DIALOG.querySelector('#queue-first-episode');
const QUEUE_DIALOGUE = DIALOG.querySelector('#queue-dialogue-track');
const QUEUE_COMPOSITION = DIALOG.querySelector('#queue-composition-id');
const QUEUE_RECOMPOSE = DIALOG.querySelector('#queue-recompose');
const QUEUE_EPISODE_SUPPORT = DIALOG.querySelector('#queue-episode-support');
const QUEUE_PLAN = DIALOG.querySelector('#queue-plan-preview');
const QUEUE_PLAN_STATUS = QUEUE_PLAN.querySelector('#queue-plan-status');
const QUEUE_PLAN_ENTRIES = QUEUE_PLAN.querySelector('#queue-plan-entries');
const NOTICE = DIALOG.querySelector('#workflow-feedback');
const STORY = DIALOG.querySelector('#workflow-story');
const TEMPLATE_OPERATION = DIALOG.querySelector('#workflow-operation-id');
const STORY_PRODUCTION = DIALOG.querySelector('#story-production');
const STORY_SOURCE = DIALOG.querySelector('#story-production-id');
const STORY_STATUS = DIALOG.querySelector('#story-production-status');
const STORY_YOKO = DIALOG.querySelector('#story-yoko-package');
const STORY_ISSUES = DIALOG.querySelector('#story-production-issues');
const STORY_CUT = DIALOG.querySelector('#story-cut');
const STORY_CUT_STATUS = STORY_CUT.querySelector('#story-cut-status');
const STORY_CUT_SHOTS = STORY_CUT.querySelector('#story-cut-shots');
const STORY_CUT_SAVE = STORY_CUT.querySelector('#story-cut-save');
const STORY_CUT_ID = STORY_CUT.querySelector('#story-cut-id');
const STORY_CUT_RECEIPT = STORY_CUT.querySelector('#story-cut-receipt');
const STORY_CUT_PENDING = 'ls4-pending-story-cut-v1';
const STORY_REVIEW = STORY_CUT.querySelector('#story-review');
const STORY_REVIEW_ID = STORY_REVIEW.querySelector('input');
const STORY_REVIEW_STATUS = STORY_REVIEW.querySelector('[role="status"]');
const STORY_REVIEW_VIDEO = STORY_REVIEW.querySelector('video');
const STORY_REVIEW_VLC = STORY_REVIEW.querySelector('#story-review-vlc');
const STORY_REVIEW_VLC_STATUS = STORY_REVIEW.querySelector('#story-review-vlc-status');
const STORY_REVIEW_FILES = STORY_REVIEW.querySelector('#story-review-files');
const STORY_REVIEW_FREEZES = STORY_REVIEW.querySelector('#story-review-freezes');
const STORY_HUMAN = STORY_REVIEW.querySelector('#story-human-review');
const STORY_HUMAN_STATUS = STORY_HUMAN.querySelector('[role="status"]');
const STORY_HUMAN_PENDING = 'ls4-pending-story-human-review-v1';
const STORY_HUMAN_FIELDS = {playback: '播放', continuity: '鏡頭連貫', sound: '音效與混音', subtitles: '字幕', story: '故事敘事'};
const STORY_ASSET_FORM = DIALOG.querySelector('#story-production-assets');
const STORY_ASSET_OPERATION = DIALOG.querySelector('#story-asset-operation');
const STORY_ASSET_STATUS = DIALOG.querySelector('#story-asset-status');
const STORY_ASSET_IMAGE = DIALOG.querySelector('#story-asset-image');
const QUEUE_STORY_SOURCE = DIALOG.querySelector('#queue-story-source');
const QUEUE_STORY_TRIAL = DIALOG.querySelector('#queue-story-trial');
const QUEUE_STORY_VIDEO = DIALOG.querySelector('#queue-story-video');
const QUEUE_STORY_VIDEO_PROMPT = DIALOG.querySelector('#queue-story-video-prompt');
const QUEUE_STORY_VIDEO_OPTION = DIALOG.querySelector('#queue-story-video-option');
const QUEUE_STORY_PROMPT_OPTION = DIALOG.querySelector('#queue-story-prompt-option');
const H3_SUGGESTION = DIALOG.querySelector('#queue-h3-suggestion');
const H3_SUGGESTION_STATUS = DIALOG.querySelector('#queue-h3-suggestion-status');
const H3_SUGGESTION_PREVIEW = DIALOG.querySelector('#queue-h3-suggestion-preview');
const H3_SUGGESTION_TEXT = DIALOG.querySelector('#queue-h3-suggestion-text');
const H3_APPLY = DIALOG.querySelector('#queue-h3-apply');
const H3_REFRESH = DIALOG.querySelector('#queue-h3-refresh');
const STORY_PENDING_KEY = 'ls4-pending-story-asset-v1';
let storyPreflight;
let storyRequest = 0;
let cutRequest = 0;
let cutHead;
let cutBusy = false;
let reviewRequest = 0;
let reviewChecks;
let humanReviewBusy = false;
let storyAssetBusy = false;
let storyAssetRetry;
const BUTTONS = new Map([...DIALOG.querySelectorAll('[data-workflow]')].map((button) =>
  [button.dataset.workflow, button]));
let catalog;
let storyH3Supported = false;
let documentState = { version: 1, title: '單鏡製作流程', nodes: [], edges: [] };
const PENDING_TEMPLATE_KEY = 'ls4-workflow-template-pending-v1';
let pendingSave;
let isSaving = false;
let canRetry = false;
let undo = [];
let redo = [];
let zoom = 1;
let stylePreview;
let previewRevision = 0;

function invalidateStylePreview() {
  previewRevision += 1;
  stylePreview = undefined;
  STYLE_PREVIEW.hidden = true;
}

const request = async (path, payload, timeout = 10000) => {
  const options = { signal: AbortSignal.timeout(timeout) };
  if (payload !== undefined) Object.assign(options, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
  });
  const response = await fetch(path, options);
  const value = await response.json();
  if (!response.ok) throw Object.assign(new Error(value.message), {
    status: response.status, code: value.status, currentOperationId: value.current_operation_id,
  });
  return value;
};

const label = (node, port) => node.title + ' · ' + port.label;
const edit = (update) => {
  undo.push(structuredClone(documentState));
  if (undo.length > 40) undo.shift();
  redo = [];
  update(documentState);
  render();
};

const button = (name, action) => {
  const element = document.createElement('button');
  element.textContent = name;
  element.className = 'quiet';
  element.type = 'button';
  element.addEventListener('click', action);
  return element;
};

const drawWires = () => {
  const width = LIST.offsetWidth;
  const height = LIST.offsetHeight;
  if (!width || !height) return;
  const context = WIRES.getContext('2d');
  if (!context) return;
  const density = Math.min(2, window.devicePixelRatio || 1);
  WIRES.width = Math.ceil(width * density);
  WIRES.height = Math.ceil(height * density);
  context.scale(density, density);
  context.strokeStyle = getComputedStyle(WIRES).color;
  context.lineWidth = 2;
  context.lineJoin = 'round';
  context.lineCap = 'round';
  const cards = new Map([...LIST.querySelectorAll('.workflow-node')].map((card) => [card.dataset.nodeId, card]));
  for (const edge of documentState.edges) {
    const from = cards.get(edge.source);
    const to = cards.get(edge.target);
    if (!from || !to) continue;
    const fromRight = from.offsetLeft + from.offsetWidth;
    const toRight = to.offsetLeft + to.offsetWidth;
    const fromBottom = from.offsetTop + from.offsetHeight;
    const toBottom = to.offsetTop + to.offsetHeight;
    const adjacent = from.offsetTop === to.offsetTop &&
      Math.abs(from.offsetLeft - to.offsetLeft) <= from.offsetWidth + 33;
    context.beginPath();
    if (adjacent) {
      const direction = from.offsetLeft < to.offsetLeft ? 1 : -1;
      const sourceX = direction > 0 ? fromRight : from.offsetLeft;
      const targetX = direction > 0 ? to.offsetLeft : toRight;
      const middleY = (to.offsetTop + toBottom) / 2;
      context.moveTo(sourceX, middleY);
      context.lineTo(targetX, middleY);
      context.moveTo(targetX - direction * 7, middleY - 4);
      context.lineTo(targetX, middleY);
      context.lineTo(targetX - direction * 7, middleY + 4);
    } else {
      const sourceX = (from.offsetLeft + fromRight) / 2;
      const targetX = (to.offsetLeft + toRight) / 2;
      const laneX = fromRight + 12;
      const sourceY = fromBottom + 10;
      const targetY = to.offsetTop - 10;
      context.moveTo(sourceX, fromBottom);
      context.lineTo(sourceX, sourceY);
      context.lineTo(laneX, sourceY);
      context.lineTo(laneX, targetY);
      context.lineTo(targetX, targetY);
      context.lineTo(targetX, to.offsetTop);
      context.moveTo(targetX - 4, to.offsetTop - 7);
      context.lineTo(targetX, to.offsetTop);
      context.lineTo(targetX + 4, to.offsetTop - 7);
    }
    context.stroke();
  }
};
new ResizeObserver(drawWires).observe(LIST);
new MutationObserver(drawWires).observe(document.documentElement, {
  attributes: true, attributeFilter: ['data-theme'],
});
window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', drawWires);

const PORT_DRAG = 'application/x-ls4-workflow-output';
let connectionAttempt = 0;
const clearEdgeFeedback = () => {
  connectionAttempt += 1;
  EDGE_STATUS.textContent = '';
  EDGE_STATUS.removeAttribute('data-invalid');
  EDGE_LOCATORS.hidden = true;
  for (const port of LIST.querySelectorAll('[aria-invalid="true"]')) {
    port.removeAttribute('aria-invalid');
    port.removeAttribute('aria-describedby');
  }
};
const locatePort = (direction) => LIST.querySelector(`[data-workflow-${direction}][aria-invalid="true"]`);
for (const control of EDGE_LOCATORS.querySelectorAll('[data-locate-port]')) {
  control.addEventListener('click', () => {
    const port = locatePort(control.dataset.locatePort);
    port?.focus();
  });
}
const showEdgeError = (errors) => {
  const description = OUTPUT.selectedOptions[0].textContent + ' → ' + INPUT.selectedOptions[0].textContent;
  EDGE_STATUS.textContent = '接線失敗。' + description + '。' + errors.join(' ');
  EDGE_STATUS.setAttribute('data-invalid', '');
  for (const [direction, value] of [['output', OUTPUT.value], ['input', INPUT.value]]) {
    const port = LIST.querySelector(`[data-workflow-${direction}="${CSS.escape(value)}"]`);
    port?.setAttribute('aria-invalid', 'true');
    port?.setAttribute('aria-describedby', EDGE_STATUS.id);
  }
  EDGE_LOCATORS.hidden = false;
};
const syncOutput = () => {
  for (const port of LIST.querySelectorAll('[data-workflow-output]')) {
    port.setAttribute('aria-pressed', String(port.dataset.workflowOutput === OUTPUT.value));
  }
};
const makePorts = (node, spec) => {
  const ports = document.createElement('div');
  ports.className = 'workflow-ports';
  for (const [name, port] of Object.entries(spec.inputs)) {
    const value = node.id + ':' + name;
    const input = button('輸入 ' + port.label, (event) => {
      INPUT.value = value;
      void connectPorts(event.currentTarget);
    });
    input.dataset.workflowInput = value;
    input.setAttribute('aria-label', node.title + '輸入 · ' + port.label);
    input.addEventListener('dragover', (event) => {
      if (!event.dataTransfer.types.includes(PORT_DRAG)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'link';
    });
    input.addEventListener('drop', (event) => {
      const source = event.dataTransfer.getData(PORT_DRAG);
      if (![...OUTPUT.options].some((option) => source && option.value === source)) return;
      event.preventDefault();
      event.stopPropagation();
      OUTPUT.value = source;
      INPUT.value = value;
      syncOutput();
      void connectPorts();
    });
    ports.append(input);
  }
  for (const [name, port] of Object.entries(spec.outputs)) {
    const value = node.id + ':' + name;
    const output = button('輸出 ' + port.label, () => {
      clearEdgeFeedback();
      OUTPUT.value = OUTPUT.value === value ? '' : value;
      syncOutput();
      EDGE_STATUS.textContent = OUTPUT.value ? '已選擇 ' + label(node, port) + '，接著選擇輸入端。' : '';
    });
    output.dataset.workflowOutput = value;
    output.setAttribute('aria-label', node.title + '輸出 · ' + port.label);
    output.draggable = true;
    output.addEventListener('dragstart', (event) => {
      event.dataTransfer.effectAllowed = 'link';
      event.dataTransfer.setData(PORT_DRAG, value);
    });
    ports.append(output);
  }
  return ports;
};

const position = (node) => (node.y ?? 16) * 1000 + (node.x ?? 16);
const orderedNodes = () => [...documentState.nodes].sort((first, second) => position(first) - position(second));
const swapNodes = (first, second) => {
  if (!first || first === second) return;
  const order = orderedNodes();
  const firstIndex = order.indexOf(first);
  const secondIndex = order.indexOf(second);
  [order[firstIndex], order[secondIndex]] = [second, first];
  edit(() => {
    [first.x, second.x] = [second.x ?? 16, first.x ?? 16];
    [first.y, second.y] = [second.y ?? 16, first.y ?? 16];
    if (orderedNodes().some((node, index) => node !== order[index])) {
      // Imported or duplicated cards can share coordinates. Give their displayed order distinct slots.
      order.forEach((node, index) => {
        node.x = 16;
        node.y = index * 20;
      });
    }
  });
};
const moveWithKeys = (event, node) => {
  const offset = panKeys.get(event.key);
  if (!offset || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  const order = orderedNodes();
  const index = order.indexOf(node);
  const columns = Number(getComputedStyle(LIST).getPropertyValue('--workflow-columns'));
  const [x, y] = offset.map(Math.sign);
  if (index % columns + x < 0 || index % columns + x >= columns) return;
  const targetIndex = index + x + y * columns;
  const target = order[targetIndex];
  if (!target) return;
  swapNodes(node, target);
  LIST.querySelector(`[data-node-id="${node.id}"] > h3`)?.focus();
  NOTICE.textContent = node.title + '已移到第 ' + (targetIndex + 1) + ' 格。';
};

function renderStory(story) {
  STORY.hidden = !story;
  if (!story) return;
  STORY.open = true;
  STORY.querySelector('#workflow-story-meta').textContent = [
    `第 ${story.revision} 版`, story.aspect_ratio, `${story.total_frames / story.fps} 秒`,
    `${story.shots.length} 鏡`, story.prompt_target,
    ...(story.source_operation_id ? [`來源操作 ${story.source_operation_id}`] : []),
  ].join(' ・ ');
  STORY.querySelector('#workflow-story-script').textContent = story.script;
  const assets = Object.entries(story.assets).map(([id, asset]) => {
    const item = document.createElement('li');
    item.textContent = `${id} ${asset.name} ・ ${asset.identity} ・ 參考圖待核准`;
    return item;
  });
  STORY.querySelector('#workflow-story-assets').replaceChildren(...assets);
  const shots = story.shots.map((shot) => {
    const item = document.createElement('li');
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = `第 ${shot.number} 鏡 ・ ${shot.start_frame / story.fps}–${shot.end_frame / story.fps} 秒 ・ ${shot.action}`;
    details.append(summary);
    for (const [label, value] of Object.entries({
      起勢: shot.entry, 收勢: shot.exit, 鏡位: shot.camera, 視線: shot.gaze,
      光線: shot.lighting, 聲音: shot.audio, 對白: shot.dialogue || '無',
      素材: Object.keys(shot.assets).join('、'), 提示詞: shot.prompt,
    })) {
      const line = document.createElement('p');
      line.textContent = `${label} ・ ${value}`;
      details.append(line);
    }
    item.append(details);
    return item;
  });
  STORY.querySelector('#workflow-story-shots').replaceChildren(...shots);
}

function showSuspectedFreezes(receipt) {
  const intervals = receipt.technical_checks?.suspected_freeze_intervals_ms;
  if (!Array.isArray(intervals)) return;
  const limit = Math.round(1000 * receipt.video.frames / receipt.video.fps);
  const valid = intervals.filter((range) => Array.isArray(range) && range.length === 2
    && range.every(Number.isSafeInteger) && 0 <= range[0] && range[0] < range[1] && range[1] <= limit);
  if (!valid.length) return;
  STORY_REVIEW_FREEZES.querySelector('summary').textContent = `疑似停格（${valid.length} 處）`;
  STORY_REVIEW_FREEZES.querySelector('ul').replaceChildren(...valid.map(([start, end]) => {
    const row = document.createElement('li');
    const jump = document.createElement('button');
    const time = (value) => {
      const minutes = Math.floor(value / 60000);
      const seconds = (value % 60000 / 1000).toFixed(3).padStart(6, '0');
      return `${minutes}:${seconds}`;
    };
    jump.type = 'button';
    jump.textContent = `${time(start)}–${time(end)}`;
    jump.setAttribute('aria-controls', 'story-review-video');
    jump.addEventListener('click', () => {
      // A timecode can be the first interaction with a video set to preload="none".
      STORY_REVIEW_VIDEO.preload = 'metadata';
      STORY_REVIEW_VIDEO.currentTime = start / 1000;
    });
    row.append(jump);
    return row;
  }));
  STORY_REVIEW_FREEZES.hidden = false;
}

function clearStoryReview() {
  reviewRequest += 1;
  reviewChecks = undefined;
  STORY_HUMAN.hidden = true;
  STORY_HUMAN.reset();
  STORY_HUMAN_STATUS.textContent = '';
  STORY_REVIEW_VIDEO.hidden = true;
  if (STORY_REVIEW_VIDEO.hasAttribute('src')) {
    STORY_REVIEW_VIDEO.removeAttribute('src');
    STORY_REVIEW_VIDEO.preload = 'none';
    STORY_REVIEW_VIDEO.replaceChildren();
    STORY_REVIEW_VIDEO.load();
  }
  STORY_REVIEW_FILES.hidden = true;
  STORY_REVIEW_FILES.replaceChildren();
  STORY_REVIEW_FREEZES.hidden = true;
  STORY_REVIEW_FREEZES.open = false;
  STORY_REVIEW_FREEZES.querySelector('ul').replaceChildren();
  STORY_REVIEW_STATUS.textContent = '';
  STORY_REVIEW_VLC.hidden = true;
  STORY_REVIEW_VLC_STATUS.textContent = '';
}

for (const [key, name] of Object.entries(STORY_HUMAN_FIELDS)) {
  const label = document.createElement('label');
  const title = document.createElement('span');
  title.id = 'story-human-check-' + key;
  title.textContent = name;
  const choice = document.createElement('select');
  choice.name = key;
  choice.required = true;
  choice.setAttribute('aria-labelledby', title.id);
  choice.append(new Option('請選擇', ''), new Option('通過', 'PASS'), new Option('待修', 'ISSUE'));
  label.append(title, choice);
  STORY_HUMAN.querySelector('#story-human-review-checks').append(label);
}

function showHumanReviewSummary() {
  if (!reviewChecks) return;
  const status = (platform) => {
    const latest = reviewChecks.latest[platform];
    if (!latest) return '待驗收';
    return (latest.status === 'APPROVED' ? '通過' : '待修') + ' ・ ' + latest.operation_id;
  };
  STORY_HUMAN_STATUS.textContent = `電腦 ${status('desktop')} ／ 實體手機 ${status('phone')}`;
}

STORY_HUMAN.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!reviewChecks || humanReviewBusy) return;
  const token = reviewRequest;
  const fields = STORY_HUMAN.elements;
  const platform = fields.platform.value;
  const pending = savedOperation(STORY_HUMAN_PENDING);
  const payload = {operation_id: pending?.operation_id ?? crypto.randomUUID(),
    review_operation_id: reviewChecks.operation, bundle_sha256: reviewChecks.bundle_sha256,
    previous_operation_id: reviewChecks.latest[platform]?.operation_id ?? null, platform,
    watched: fields.watched.checked, device: fields.device.value.trim(), notes: fields.notes.value.trim(),
    issue_time_ms: fields.issue_time.value ? Math.round(Number(fields.issue_time.value) * 1000) : null,
    checks: Object.fromEntries(Object.keys(STORY_HUMAN_FIELDS).map((key) => [key, fields[key].value]))};
  const button = STORY_HUMAN.querySelector('button');
  humanReviewBusy = button.disabled = true;
  try {
    let receipt;
    if (pending) {
      receipt = await request('/api/story-human-reviews/' + pending.operation_id);
      const prior = {...payload, previous_operation_id: pending.previous_operation_id};
      if (receipt.status === 'UNKNOWN' && JSON.stringify(prior) !== JSON.stringify(pending)) {
        if (token === reviewRequest) STORY_HUMAN_STATUS.textContent = '上次保存尚未確認，請以原驗收內容重試。';
        return;
      }
    }
    if (!receipt || receipt.status === 'UNKNOWN') {
      const original = pending ?? payload;
      rememberOperation(STORY_HUMAN_PENDING, original);
      receipt = await request('/api/story-human-reviews', original);
    }
    rememberOperation(STORY_HUMAN_PENDING, null);
    if (token !== reviewRequest) return;
    if (receipt.review_operation_id === reviewChecks.operation && receipt.bundle_sha256 === reviewChecks.bundle_sha256
        && (reviewChecks.latest[receipt.platform]?.operation_id ?? null) === receipt.previous_operation_id) {
      reviewChecks.latest[receipt.platform] = receipt;
      showHumanReviewSummary();
    } else {
      STORY_HUMAN_STATUS.textContent = '已查回原驗收 ' + receipt.operation_id + '，請重新查詢審片包取得最新狀態。';
    }
  } catch (error) {
    if (error.status && error.status < 500) rememberOperation(STORY_HUMAN_PENDING, null);
    if (token === reviewRequest) {
      STORY_HUMAN_STATUS.textContent = error.status && error.status < 500 ? error.message
        : '保存結果待確認 ・ ' + payload.operation_id;
    }
  } finally {
    humanReviewBusy = button.disabled = false;
  }
});

STORY_REVIEW_VLC.addEventListener('click', async () => {
  const selected = reviewChecks;
  if (!selected) return;
  STORY_REVIEW_VLC.disabled = true;
  const message = await openReviewInVlc({
    source: 'story', operation_id: selected.operation, bundle_sha256: selected.bundle_sha256,
  });
  if (reviewChecks === selected) {
    STORY_REVIEW_VLC_STATUS.textContent = message;
    STORY_REVIEW_VLC.disabled = false;
  }
});

for (const section of [STORY_REVIEW, STORY_CUT, STORY_PRODUCTION]) {
  section.addEventListener('toggle', () => {
    if (!section.open) STORY_REVIEW_VIDEO.pause();
  });
}
DIALOG.addEventListener('close', () => STORY_REVIEW_VIDEO.pause());
STORY_REVIEW_ID.addEventListener('input', clearStoryReview);
STORY_REVIEW.querySelector('form').addEventListener('submit', async (event) => {
  event.preventDefault();
  clearStoryReview();
  const token = reviewRequest;
  const operation = STORY_REVIEW_ID.value.trim();
  if (!OPERATION_ID.test(operation)) {
    STORY_REVIEW_STATUS.textContent = '請輸入完整審片原操作 ID。';
    return;
  }
  const path = '/api/story-reviews/' + operation;
  try {
    const checks = await request(path + '/checks');
    if (token !== reviewRequest) return;
    const receipt = checks.receipt;
    const version = '?bundle=' + checks.bundle_sha256;
    STORY_REVIEW_STATUS.textContent = `${receipt.title ?? '故事審片'} ・ ${receipt.video.frames} 格 ・ 技術檢查通過`;
    STORY_REVIEW_VIDEO.src = path + '/story.mp4' + version;
    if (!receipt.caption_style) {
      const track = document.createElement('track');
      track.kind = 'captions';
      track.srclang = 'zh-Hant';
      track.label = '繁體中文';
      track.src = path + '/captions.vtt' + version;
      track.default = true;
      STORY_REVIEW_VIDEO.append(track);
    }
    STORY_REVIEW_VIDEO.hidden = false;
    showSuspectedFreezes(receipt);
    const links = [['story.mp4', '影片 MP4'], ['soundtrack.wav', '獨立音軌 WAV'], ['sound-captions.srt', '繁中字幕 SRT']];
    if (receipt.files['sound-captions.ass']) links.push(['sound-captions.ass', '白字幕 ASS']);
    if (receipt.files['dialogue.wav']) links.push(['dialogue.wav', '獨立對白 WAV']);
    if (checks.phone_available && !receipt.caption_style) links.push(['story-phone.mp4', '手機審片 MP4（內嵌繁中字幕）']);
    STORY_REVIEW_FILES.replaceChildren(...links.map(([file, label]) => {
      const item = document.createElement('li');
      const link = document.createElement('a');
      link.href = path + '/' + file + version + '&download=1';
      link.textContent = label;
      item.append(link);
      return item;
    }));
    const inventory = document.createElement('li');
    const manifest = document.createElement('a');
    manifest.href = path + version;
    manifest.download = operation + '-sources.json';
    manifest.textContent = '素材與版本清冊';
    inventory.append(manifest);
    STORY_REVIEW_FILES.append(inventory);
    STORY_REVIEW_FILES.hidden = false;
    reviewChecks = {...checks, operation};
    STORY_REVIEW_VLC.hidden = false;
    STORY_REVIEW_VLC.disabled = false;
    STORY_HUMAN.hidden = false;
    showHumanReviewSummary();
  } catch (error) {
    if (token === reviewRequest) STORY_REVIEW_STATUS.textContent = error.message;
  }
});

function resetStoryCut() {
  clearStoryReview();
  cutRequest += 1;
  cutHead = undefined;
  STORY_CUT.hidden = true;
  STORY_CUT.open = false;
  STORY_CUT_SAVE.disabled = true;
  STORY_CUT_ID.value = savedOperation(STORY_CUT_PENDING)?.operation_id ?? '';
  STORY_CUT_RECEIPT.textContent = '';
  STORY_CUT_STATUS.textContent = '';
  STORY_CUT_SHOTS.replaceChildren();
}

STORY_CUT.querySelector('#story-cut-refresh').addEventListener('click', async () => {
  const operation = storyPreflight?.story_operation_id;
  if (!operation || cutBusy) return;
  const revision = ++cutRequest;
  STORY_CUT_STATUS.textContent = '讀取影片候選…';
  STORY_CUT_SHOTS.replaceChildren();
  STORY_CUT_SAVE.disabled = true;
  try {
    const result = await request('/api/story-production/' + operation + '/cut');
    if (revision !== cutRequest) return;
    cutHead = result.current_cut?.operation_id ?? null;
    if (!savedOperation(STORY_CUT_PENDING)) STORY_CUT_ID.value = cutHead ?? '';
    STORY_CUT_STATUS.textContent = `規格相符 ${result.shots_matching_spec}／${result.shots_total} 鏡。每鏡列出最近 ${result.candidate_limit_per_shot} 筆，合成前會核對原影片。`;
    const labels = {
      SPEC_MATCH: '規格相符',
      STALE_ASSET_SELECTION: '素材選版過期',
      CLIP_TOO_SHORT: '不足正片長度',
      VIDEO_SPEC_MISMATCH: '畫幅或影格率不符',
    };
    STORY_CUT_SHOTS.replaceChildren(...result.shots.map((shot) => {
      const row = document.createElement('li');
      const heading = document.createElement('p');
      heading.textContent = `第 ${shot.shot} 鏡 ・ ${shot.required_frames} 格`;
      row.append(heading);
      if (shot.candidates.length === 0) {
        const empty = document.createElement('p');
        empty.textContent = '沒有影片候選';
        row.append(empty);
      }
      const list = document.createElement('ul');
      for (const candidate of shot.candidates) {
        const item = document.createElement('li');
        const link = document.createElement('a');
        link.href = `/api/jobs/${candidate.operation_id}/artifact/${candidate.provider_job_id}`;
        link.target = '_blank';
        link.rel = 'noopener';
        link.textContent = candidate.operation_id;
        const frames = candidate.source_frames ?? candidate.source_spec?.frames;
        const label = labels[candidate.status] ?? '需核對原收據';
        item.append(`${label}${frames ? ` ・ ${frames} 格` : ''} ・ `, link);
        list.append(item);
      }
      if (list.childElementCount) row.append(list);
      const choices = shot.candidates.filter((item) => item.status === 'SPEC_MATCH');
      const saved = result.current_cut?.selected.find((item) => item.shot === shot.shot);
      if (choices.length || saved) {
        const field = document.createElement('select');
        field.dataset.shot = String(shot.shot);
        field.setAttribute('aria-label', `第 ${shot.shot} 鏡選片`);
        const value = (item) => `${item.operation_id}|${item.provider_job_id}`;
        field.append(new Option('待選', ''), ...choices.map((item) => new Option(item.operation_id, value(item))));
        if (saved) {
          if (!choices.some((item) => value(item) === value(saved))) {
            field.append(new Option('先前選片不在目前清單，請核對原片', value(saved)));
          }
          field.value = value(saved);
        }
        row.append(field);
      }
      return row;
    }));
    STORY_CUT_SAVE.disabled = false;
  } catch (error) {
    if (revision === cutRequest) STORY_CUT_STATUS.textContent = error.message;
  }
});

function showCutReceipt(receipt) {
  if (receipt.status === 'SAVED') {
    STORY_CUT_RECEIPT.textContent = `第 ${receipt.revision} 版 ・ 已核對 ${receipt.preflight.shots_ready}／${receipt.preflight.shots.length} 鏡 ・ ${receipt.operation_id}`;
  } else {
    STORY_CUT_RECEIPT.textContent = '查無此選片收據。若剛才保存未收到回覆，可用原內容重試。';
  }
}

STORY_CUT.querySelector('#story-cut-lookup').addEventListener('submit', async (event) => {
  event.preventDefault();
  const operation = STORY_CUT_ID.value.trim();
  if (!OPERATION_ID.test(operation)) {
    STORY_CUT_RECEIPT.textContent = '請輸入完整選片原操作 ID。';
    return;
  }
  const revision = cutRequest;
  try {
    const receipt = await request('/api/story-cuts/' + operation);
    if (receipt.status === 'SAVED' && savedOperation(STORY_CUT_PENDING)?.operation_id === operation) {
      rememberOperation(STORY_CUT_PENDING, null);
      if (revision === cutRequest && receipt.story_operation_id === storyPreflight?.story_operation_id
          && receipt.replaces === cutHead) cutHead = receipt.operation_id;
    }
    if (revision === cutRequest && STORY_CUT_ID.value.trim() === operation) showCutReceipt(receipt);
  } catch (error) {
    if (revision === cutRequest) STORY_CUT_RECEIPT.textContent = error.message;
  }
});

STORY_CUT_SAVE.addEventListener('click', async () => {
  const operation = storyPreflight?.story_operation_id;
  if (cutBusy || !operation || cutHead === undefined) return;
  const revision = cutRequest;
  const selected = [...STORY_CUT_SHOTS.querySelectorAll('select[data-shot]')].filter(({value}) => value).map((field) => {
    const [operation_id, provider_job_id] = field.value.split('|');
    return {shot: Number(field.dataset.shot), operation_id, provider_job_id};
  });
  const pending = savedOperation(STORY_CUT_PENDING);
  const payload = {operation_id: pending?.operation_id ?? crypto.randomUUID(),
    story_operation_id: operation, replaces: cutHead, selected};
  cutBusy = true;
  STORY_CUT_SAVE.disabled = true;
  STORY_CUT_ID.value = payload.operation_id;
  try {
    let receipt;
    if (pending) {
      receipt = await request('/api/story-cuts/' + pending.operation_id);
      if (receipt.status !== 'SAVED' && (pending.story_operation_id !== operation
          || JSON.stringify(pending.selected) !== JSON.stringify(selected))) {
        STORY_CUT_RECEIPT.textContent = '上次保存結果待確認。請先用原故事及原選片內容重試。';
        return;
      }
    }
    if (receipt?.status !== 'SAVED') {
      const original = pending ?? payload;
      rememberOperation(STORY_CUT_PENDING, original);
      receipt = await request('/api/story-cuts', original);
    }
    rememberOperation(STORY_CUT_PENDING, null);
    if (revision !== cutRequest) return;
    if (receipt.story_operation_id === operation && receipt.replaces === cutHead) cutHead = receipt.operation_id;
    showCutReceipt(receipt);
  } catch (error) {
    if (error.status && error.status < 500) rememberOperation(STORY_CUT_PENDING, null);
    if (revision === cutRequest) {
      STORY_CUT_RECEIPT.textContent = error.status && error.status < 500 ? error.message : '保存結果待確認，請查詢原操作 ID。';
    }
  } finally {
    cutBusy = false;
    if (revision === cutRequest) STORY_CUT_SAVE.disabled = false;
  }
});

async function previewStory() {
  STORY_YOKO.hidden = true;
  const id = STORY_SOURCE.value.trim();
  const revision = ++storyRequest;
  resetStoryCut();
  STORY_ASSET_FORM.hidden = true;
  STORY_ISSUES.replaceChildren();
  storyPreflight = undefined;
  QUEUE_STORY_SOURCE.checked = false;
  QUEUE_STORY_SOURCE.disabled = true;
  QUEUE_STORY_TRIAL.disabled = true;
  updateStoryVideoControls();
  clearAdmissionPreview();
  if (!OPERATION_ID.test(id)) {
    STORY_STATUS.textContent = '請輸入已採用的故事原操作 ID。';
    return;
  }
  STORY_STATUS.textContent = '正在批次核對素材…';
  try {
    const result = await request('/api/story-production/' + id);
    if (revision !== storyRequest) return;
    storyPreflight = result;
    STORY_YOKO.href = '/api/story-production/' + id + '/yoko-package';
    STORY_YOKO.hidden = false;
    STORY_CUT.hidden = false;
    QUEUE_STORY_SOURCE.disabled = false;
    const selectedShot = QUEUE_STORY_TRIAL.value;
    QUEUE_STORY_TRIAL.replaceChildren(new Option('整集', ''), ...result.shots.map(({number}) => (
      new Option('第 ' + number + ' 鏡', String(number))
    )));
    if ([...QUEUE_STORY_TRIAL.options].some((option) => option.value === selectedShot)) {
      QUEUE_STORY_TRIAL.value = selectedShot;
    }
    STORY_STATUS.textContent = `${result.title} ・ 第 ${result.revision} 版 ・ 素材齊備 ${result.shots_ready}／${result.shots_total} 鏡`;
    if (result.shots_ready < result.shots_total) {
      const details = document.createElement('details');
      const title = document.createElement('summary');
      title.textContent = '檢視缺件與損毀';
      const shots = document.createElement('ul');
      for (const shot of result.shots.filter(({missing, damaged, stale}) => missing.length || damaged.length || stale?.length)) {
        const row = document.createElement('li');
        row.textContent = [`第 ${shot.number} 鏡`,
          shot.missing.length ? '缺少 ' + shot.missing.join('、') : '',
          shot.damaged.length ? '損毀 ' + shot.damaged.join('、') : '',
          shot.stale?.length ? '依賴過期 ' + shot.stale.join('、') : ''].filter(Boolean).join(' ・ ');
        shots.append(row);
      }
      details.append(title, shots);
      const item = document.createElement('li');
      item.append(details);
      STORY_ISSUES.append(item);
    }
    const slots = STORY_ASSET_FORM.elements.slot;
    const currentSlot = slots.value;
    slots.replaceChildren(...result.slots.map((slot) => {
      const saved = result.assets[slot];
      const unavailable = result.stale_assets?.[slot] ? '依賴過期' : result.damaged_assets[slot] ? '損毀' : '待補';
      const suffix = saved ? ` ・ 第 ${saved.revision} 版` : ' ・ ' + unavailable;
      return new Option(slot + suffix, slot);
    }));
    if (result.slots.includes(currentSlot)) slots.value = currentSlot;
    refreshStoryCandidates();
    STORY_ASSET_FORM.hidden = false;
  } catch (error) {
    if (revision === storyRequest) STORY_STATUS.textContent = error.message;
  }
}

STORY_SOURCE.addEventListener('input', () => {
  STORY_YOKO.hidden = true;
  storyRequest += 1;
  resetStoryCut();
  storyPreflight = undefined;
  STORY_ASSET_FORM.hidden = true;
  STORY_STATUS.textContent = '';
  STORY_ISSUES.replaceChildren();
  QUEUE_STORY_SOURCE.checked = false;
  QUEUE_STORY_SOURCE.disabled = true;
  QUEUE_STORY_TRIAL.disabled = true;
  updateStoryVideoControls();
  clearAdmissionPreview();
});
DIALOG.querySelector('#story-production-check').addEventListener('click', previewStory);

function refreshStoryCandidates() {
  const fields = STORY_ASSET_FORM.elements;
  const selected = fields.candidate.value;
  const options = (storyPreflight?.candidates ?? []).filter((item) => item.slot === fields.slot.value);
  fields.candidate.replaceChildren(new Option('從檔案匯入', ''), ...options.map(
    ({operation_id}) => new Option(operation_id, operation_id),
  ));
  if (options.some((item) => item.operation_id === selected)) fields.candidate.value = selected;
  updateStoryCandidate();
}

function updateStoryCandidate() {
  const fields = STORY_ASSET_FORM.elements;
  const id = fields.candidate.value;
  const useFile = !id;
  for (const field of [fields.file, fields.engine, fields.evidence]) {
    field.disabled = !useFile;
    field.required = useFile;
  }
  if (id) {
    STORY_ASSET_IMAGE.src = '/api/production/first-episode/comfy-references/' + id + '/media';
    STORY_ASSET_IMAGE.hidden = false;
  }
}

STORY_ASSET_FORM.elements.slot.addEventListener('change', refreshStoryCandidates);
STORY_ASSET_FORM.elements.candidate.addEventListener('change', updateStoryCandidate);

async function lookupStoryAsset(id) {
  const result = await request('/api/story-assets/' + id);
  const pending = savedOperation(STORY_PENDING_KEY)?.operation_id === id;
  if (result.status === 'UNKNOWN') {
    STORY_ASSET_IMAGE.hidden = true;
    if (pending) storyAssetRetry = id;
    STORY_ASSET_STATUS.textContent = pending
      ? '查無原收據。可用同一張圖與相同欄位重試原 ID ・ ' + id : '查無素材收據 ・ ' + id;
    return false;
  }
  if (pending) rememberOperation(STORY_PENDING_KEY, undefined);
  STORY_ASSET_STATUS.textContent = `${result.slot} ・ 第 ${result.revision} 版 ・ ${result.operation_id}`;
  showStoryAssetImage(result.operation_id);
  return true;
}

function showStoryAssetImage(id) {
  STORY_ASSET_IMAGE.src = '/api/story-assets/' + id + '/media';
  STORY_ASSET_IMAGE.hidden = false;
}

STORY_ASSET_IMAGE.addEventListener('error', () => { STORY_ASSET_IMAGE.hidden = true; });

DIALOG.querySelector('#story-asset-lookup').addEventListener('click', async () => {
  const id = STORY_ASSET_OPERATION.value.trim();
  if (storyAssetBusy) return;
  if (!OPERATION_ID.test(id)) {
    STORY_ASSET_STATUS.textContent = '請輸入素材原操作 ID。';
    return;
  }
  try { await lookupStoryAsset(id); } catch (error) { STORY_ASSET_STATUS.textContent = error.message; }
});

STORY_ASSET_FORM.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (storyAssetBusy || !storyPreflight) return;
  const previous = savedOperation(STORY_PENDING_KEY);
  if (previous && storyAssetRetry !== previous.operation_id) {
    STORY_ASSET_OPERATION.value = previous.operation_id;
    STORY_ASSET_STATUS.textContent = '請先查詢前次素材保存。';
    return;
  }
  const source = storyPreflight;
  const fields = STORY_ASSET_FORM.elements;
  const slot = fields.slot.value;
  const candidate = fields.candidate.value;
  const file = fields.file.files[0];
  if (!candidate && (!file || file.size > 5 * 1024 * 1024)) {
    STORY_ASSET_STATUS.textContent = '請選擇 5 MiB 以內的 PNG 或 JPEG。';
    return;
  }
  const operation = previous?.operation_id ?? crypto.randomUUID();
  const replaces = previous ? previous.replaces
    : source.assets[slot]?.operation_id ?? source.damaged_assets[slot] ?? source.stale_assets?.[slot] ?? null;
  const payload = {operation_id: operation, story_operation_id: source.story_operation_id, replaces,
    rights: fields.rights.value, local_use_confirmed: fields.confirmed.checked};
  if (candidate) payload.candidate_id = candidate;
  else Object.assign(payload, {slot, generation: {engine: fields.engine.value, evidence: fields.evidence.value}});
  storyAssetBusy = true;
  try {
    const digest = candidate ? undefined : await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
    const metadata = new TextEncoder().encode(JSON.stringify({...payload,
      sha256: digest ? Array.from(new Uint8Array(digest)) : undefined}));
    const fingerprint = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', metadata))).join(',');
    if (previous && previous.fingerprint !== fingerprint) {
      STORY_ASSET_STATUS.textContent = '重試須使用同一張圖與原素材欄位。';
      return;
    }
    if (!candidate) payload.content = await encodeFile(file);
    if (storyPreflight !== source) return;
    rememberOperation(STORY_PENDING_KEY, {operation_id: operation, fingerprint, replaces});
    storyAssetRetry = undefined;
    STORY_ASSET_OPERATION.value = operation;
    const result = await request(candidate ? '/api/story-assets/adopt' : '/api/story-assets', payload, 15000);
    rememberOperation(STORY_PENDING_KEY, undefined);
    STORY_ASSET_STATUS.textContent = `已保存 ${result.slot} 第 ${result.revision} 版 ・ ${result.operation_id}`;
    showStoryAssetImage(result.operation_id);
    if (storyPreflight === source) {
      if (fields.file.files[0] === file && fields.slot.value === slot) {
        fields.file.value = '';
        fields.confirmed.checked = false;
      }
      await previewStory();
    }
  } catch (error) {
    if ([404, 409, 413, 422].includes(error.status)) rememberOperation(STORY_PENDING_KEY, undefined);
    STORY_ASSET_STATUS.textContent = savedOperation(STORY_PENDING_KEY)
      ? '保存結果待確認 ・ ' + operation : error.message || '無法讀取素材。';
  } finally { storyAssetBusy = false; }
});

const render = () => {
  clearEdgeFeedback();
  const oldOutput = OUTPUT.value;
  const oldInput = INPUT.value;
  TITLE.value = documentState.title;
  renderStory(documentState.story_draft);
  BUTTONS.get('save').textContent = documentState.story_draft ? '採用文字草稿' : '保存模板';
  if (stylePreview && stylePreview.draft !== JSON.stringify(documentState)) {
    invalidateStylePreview();
  }
  const style = documentState.style;
  STYLE_SUMMARY.textContent = style
    ? [style.medium, style.genre, style.mood, style.secondary_mood, style.world, style.camera].filter(Boolean).join(' ・ ')
    : '流程尚未套用風格配方。';
  BUTTONS.get('clear-style').disabled = !style;
  LIST.replaceChildren(WIRES);
  LINKS.replaceChildren();
  OUTPUT.replaceChildren(new Option('選擇輸出端', ''));
  INPUT.replaceChildren(new Option('選擇輸入端', ''));
  for (const node of orderedNodes()) {
    const spec = catalog[node.kind];
    const card = document.createElement('article');
    card.className = 'workflow-node';
    card.dataset.nodeId = node.id;
    const heading = document.createElement('h3');
    heading.textContent = spec.label;
    heading.draggable = true;
    heading.tabIndex = 0;
    heading.setAttribute('aria-keyshortcuts', 'ArrowUp ArrowDown ArrowLeft ArrowRight');
    heading.setAttribute('aria-describedby', 'workflow-move-help');
    heading.addEventListener('dragstart', (event) => event.dataTransfer.setData('text/plain', node.id));
    heading.addEventListener('keydown', (event) => moveWithKeys(event, node));
    card.addEventListener('dragover', (event) => event.preventDefault());
    card.addEventListener('drop', (event) => {
      event.preventDefault();
      const source = documentState.nodes.find((item) => item.id === event.dataTransfer.getData('text/plain'));
      swapNodes(source, node);
    });
    const title = document.createElement('input');
    title.setAttribute('aria-label', spec.label + '名稱');
    title.maxLength = 100;
    title.value = node.title;
    title.addEventListener('input', invalidateStylePreview);
    title.addEventListener('change', () => {
      if (!title.value.trim()) title.value = node.title;
      else if (title.value !== node.title) edit(() => { node.title = title.value; });
    });
    const prompt = document.createElement('textarea');
    const imagePrompt = node.kind === 'image' || node.kind === 'edit';
    prompt.setAttribute('aria-label', spec.label + '提示詞');
    prompt.value = node.prompt ?? '';
    prompt.maxLength = 4000;
    prompt.rows = imagePrompt ? 5 : 2;
    let promptLength;
    if (imagePrompt) {
      promptLength = document.createElement('small');
      promptLength.className = 'hint';
      promptLength.id = 'image-prompt-length-' + node.id;
      prompt.setAttribute('aria-describedby', promptLength.id);
      const updateLength = () => {
        const length = [...prompt.value.trim()].length;
        const inputMode = node.apply_image_style ? '原文加配方指引' : '使用原文';
        promptLength.textContent = `${length} 字元 ・ 首尾幀畫質版建議 501 字元以上 ・ ${inputMode}`;
      };
      updateLength();
      prompt.addEventListener('input', updateLength);
    }
    prompt.addEventListener('input', invalidateStylePreview);
    prompt.addEventListener('change', () => {
      if (prompt.value !== (node.prompt ?? '')) edit(() => { node.prompt = prompt.value; });
    });
    card.append(heading, makePorts(node, spec), title, prompt,
      button('複製', () => {
        if (documentState.nodes.length >= 30) return;
        edit((state) => state.nodes.push({ ...node, id: crypto.randomUUID() }));
      }),
      button('移除', () => edit((state) => {
        state.nodes = state.nodes.filter((item) => item.id !== node.id);
        state.edges = state.edges.filter((edge) => edge.source !== node.id && edge.target !== node.id);
      })));
    if (imagePrompt) {
      const label = document.createElement('label');
      label.textContent = '使用已生成的 Comfy 圖片 ID';
      const input = document.createElement('input');
      input.maxLength = 36;
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.value = node.comfy_image_operation_id ?? '';
      input.addEventListener('input', invalidateStylePreview);
      input.addEventListener('change', () => {
        const value = input.value.trim();
        if (value === (node.comfy_image_operation_id ?? '')) return;
        edit(() => {
          if (value) {
            node.comfy_image_operation_id = value;
            delete node.apply_image_style;
          }
          else delete node.comfy_image_operation_id;
        });
      });
      label.append(input);
      const styleChoice = document.createElement('label');
      styleChoice.className = 'check-line';
      const applyStyle = document.createElement('input');
      applyStyle.type = 'checkbox';
      applyStyle.checked = node.apply_image_style === true;
      applyStyle.disabled = !documentState.style || Boolean(node.comfy_image_operation_id);
      applyStyle.addEventListener('change', () => edit(() => {
        if (applyStyle.checked) node.apply_image_style = true;
        else delete node.apply_image_style;
      }));
      styleChoice.append(applyStyle, '套用配方到新圖片候選（需首集定稿）');
      prompt.after(promptLength);
      card.append(label, styleChoice);
    }
    LIST.append(card);
    for (const [name, port] of Object.entries(spec.outputs)) OUTPUT.add(new Option(label(node, port), node.id + ':' + name));
    for (const [name, port] of Object.entries(spec.inputs)) INPUT.add(new Option(label(node, port), node.id + ':' + name));
  }
  if ([...OUTPUT.options].some((item) => item.value === oldOutput)) OUTPUT.value = oldOutput;
  if ([...INPUT.options].some((item) => item.value === oldInput)) INPUT.value = oldInput;
  syncOutput();
  for (const [index, edge] of documentState.edges.entries()) {
    const source = documentState.nodes.find((node) => node.id === edge.source);
    const target = documentState.nodes.find((node) => node.id === edge.target);
    const row = document.createElement('li');
    row.append(document.createTextNode(label(source, catalog[source.kind].outputs[edge.output]) + ' → ' +
      label(target, catalog[target.kind].inputs[edge.input]) + ' '),
    button('斷開', () => edit((state) => state.edges.splice(index, 1))));
    LINKS.append(row);
  }
  BUTTONS.get('undo').disabled = !undo.length;
  BUTTONS.get('redo').disabled = !redo.length;
  drawWires();
};

const showCheck = (result) => {
  NOTICE.textContent = [
    ...result.errors, ...result.blockers,
    ...(result.errors.length || result.blockers.length ? [] : ['拼圖與依賴檢查通過。']),
    result.authorization,
  ].join('\n');
};

const validate = (state = documentState) => request('/api/workflow/validate', state);
TITLE.addEventListener('input', invalidateStylePreview);
TITLE.addEventListener('change', () => edit((state) => { state.title = TITLE.value; }));

BUTTONS.get('add').addEventListener('click', () => {
  if (documentState.nodes.length >= 30) {
    NOTICE.textContent = '每份模板最多 30 個拼圖。';
    return;
  }
  edit((state) => state.nodes.push({
    id: crypto.randomUUID(), kind: PALETTE.value, title: catalog[PALETTE.value].label,
    x: 16, y: state.nodes.length * 20,
  }));
});
const connectPorts = async (origin) => {
  clearEdgeFeedback();
  if (!OUTPUT.value || !INPUT.value) {
    EDGE_STATUS.textContent = '接線前請先選擇輸出端和輸入端。';
    return;
  }
  const attempt = connectionAttempt;
  const [source, output] = OUTPUT.value.split(':');
  const [target, input] = INPUT.value.split(':');
  const original = JSON.stringify(documentState);
  const edge = { source, output, target, input };
  const isCurrent = () => DIALOG.open && attempt === connectionAttempt && original === JSON.stringify(documentState);
  try {
    const result = await validate({ ...documentState, edges: [...documentState.edges, edge] });
    if (!isCurrent()) return;
    if (result.errors.length) {
      showEdgeError(result.errors);
      return;
    }
    const focusedInput = origin && document.activeElement === origin;
    edit((state) => state.edges.push(edge));
    EDGE_STATUS.textContent = '已接線。';
    if (focusedInput) LIST.querySelector(`[data-workflow-input="${target}:${input}"]`)?.focus();
  } catch (error) {
    if (isCurrent()) EDGE_STATUS.textContent = error.message;
  }
};
OUTPUT.addEventListener('change', () => {
  clearEdgeFeedback();
  syncOutput();
});
INPUT.addEventListener('change', clearEdgeFeedback);
BUTTONS.get('connect').addEventListener('click', () => { void connectPorts(); });
DIALOG.addEventListener('close', clearEdgeFeedback);
for (const key of ['undo', 'redo']) {
  BUTTONS.get(key).addEventListener('click', () => {
    const source = key === 'undo' ? undo : redo;
    const target = key === 'undo' ? redo : undo;
    if (!source.length) return;
    target.push(documentState);
    documentState = source.pop();
    render();
  });
}
const setZoom = (scale) => {
  zoom = scale;
  LIST.style.zoom = scale;
  ZOOM.textContent = Math.round(scale * 100) + '%';
  drawWires();
};
for (const [key, delta] of [['smaller', -.1], ['larger', .1]]) {
  BUTTONS.get(key).addEventListener('click', () => {
    setZoom(Math.min(1.3, Math.max(Math.min(.25, zoom), zoom + delta)));
  });
}
BUTTONS.get('fit').addEventListener('click', () => {
  const availableWidth = VIEWPORT.offsetWidth - VIEWPORT.clientLeft * 2;
  const availableHeight = parseFloat(getComputedStyle(VIEWPORT).maxHeight) - VIEWPORT.clientTop * 2;
  setZoom(Math.min(1, availableWidth / LIST.offsetWidth, availableHeight / LIST.offsetHeight));
  VIEWPORT.scrollTo(0, 0);
});
const panKeys = new Map([
  ['ArrowLeft', [-48, 0]], ['ArrowRight', [48, 0]],
  ['ArrowUp', [0, -48]], ['ArrowDown', [0, 48]],
]);
VIEWPORT.addEventListener('keydown', (event) => {
  const offset = panKeys.get(event.key);
  if (event.target !== VIEWPORT || !offset || event.altKey || event.ctrlKey || event.metaKey) return;
  event.preventDefault();
  VIEWPORT.scrollBy(...offset);
});
let pan;
VIEWPORT.addEventListener('pointerdown', (event) => {
  if (event.pointerType !== 'mouse' || event.button !== 0 || pan ||
      (event.target !== LIST && event.target !== VIEWPORT)) return;
  VIEWPORT.focus({ preventScroll: true });
  VIEWPORT.setPointerCapture(event.pointerId);
  VIEWPORT.classList.add('is-panning');
  pan = { id: event.pointerId, x: event.clientX, y: event.clientY,
    left: VIEWPORT.scrollLeft, top: VIEWPORT.scrollTop };
});
VIEWPORT.addEventListener('pointermove', (event) => {
  if (pan?.id !== event.pointerId) return;
  VIEWPORT.scrollTo(pan.left + pan.x - event.clientX, pan.top + pan.y - event.clientY);
});
VIEWPORT.addEventListener('lostpointercapture', (event) => {
  if (pan?.id !== event.pointerId) return;
  pan = undefined;
  VIEWPORT.classList.remove('is-panning');
});
BUTTONS.get('apply-style').addEventListener('click', async () => {
  try {
    const {getStyleDraft} = await import('/styles.js');
    if (!DIALOG.open) return;
    const profile = getStyleDraft();
    if (!profile) {
      NOTICE.textContent = '請先在單鏡工作室啟用並選擇風格配方。';
      return;
    }
    edit((draft) => { draft.style = profile; });
    NOTICE.textContent = '已套用草稿配方，保存模板後可排入。';
  } catch {
    NOTICE.textContent = '無法讀取單鏡草稿配方。';
  }
});
BUTTONS.get('clear-style').addEventListener('click', () => edit((draft) => {
  delete draft.style;
  for (const node of draft.nodes) delete node.apply_image_style;
}));

function renderStylePreview() {
  STYLE_STAGES.replaceChildren();
  const stages = stylePreview?.plans[STYLE_SOURCE.value]?.nodes;
  if (!stages || !documentState.nodes.length) {
    STYLE_PREVIEW.hidden = true;
    return;
  }
  for (const node of documentState.nodes) {
    const stage = stages[node.id];
    if (!stage) continue;
    const row = document.createElement('li');
    const title = document.createElement('strong');
    title.textContent = node.title;
    const preview = document.createElement('p');
    preview.className = 'stage-guidance';
    const lines = [stage.blocked_reason, stage.prompt_suffix ?? stage.prompt_guidance];
    if (stage.prompt_suffix) lines.push('模型數值可在核准工作流登記後查詢。');
    preview.textContent = lines.join('\n');
    row.append(title, preview);
    STYLE_STAGES.append(row);
  }
  STYLE_PREVIEW.hidden = false;
}
STYLE_SOURCE.addEventListener('change', renderStylePreview);

BUTTONS.get('check').addEventListener('click', async () => {
  const original = JSON.stringify(documentState);
  const revision = ++previewRevision;
  const isCurrent = () => revision === previewRevision &&
    original === JSON.stringify(documentState) && DIALOG.open;
  try {
    const result = await validate();
    if (isCurrent()) {
      showCheck(result);
      stylePreview = result.style_preview ? {draft: original, plans: result.style_preview} : undefined;
      renderStylePreview();
      STYLE_PREVIEW.open = !STYLE_PREVIEW.hidden;
    }
  } catch (error) {
    if (isCurrent()) NOTICE.textContent = error.message;
  }
});

function rememberOperation(key, value) {
  try {
    if (value) sessionStorage.setItem(key, JSON.stringify(value));
    else sessionStorage.removeItem(key);
  } catch { /* Original ID remains available in the current page. */ }
}

function savedOperation(key) {
  try {
    const value = JSON.parse(sessionStorage.getItem(key));
    return OPERATION_ID.test(value?.operation_id) ? value : undefined;
  } catch {
    return undefined;
  }
}

function rememberTemplateSave(value) {
  pendingSave = value;
  rememberOperation(PENDING_TEMPLATE_KEY, value);
}

function restoreTemplateSave() {
  try {
    const value = savedOperation(PENDING_TEMPLATE_KEY);
    if (value?.workflow?.version === 1 && Array.isArray(value.workflow.nodes) && Array.isArray(value.workflow.edges)) {
      pendingSave = value;
      documentState = structuredClone(value.workflow);
      NOTICE.textContent = '前次保存待確認。請按「查詢原保存」 · ' + value.operation_id;
    }
  } catch { /* An unreadable entry does not overwrite the in-memory draft. */ }
}

function replaceWorkflow(workflow) {
  edit(() => { documentState = structuredClone(workflow); });
}

const FAVORITE_TEMPLATE_KEY = 'ls4-favorite-workflow-template-v1';
const PIN_TEMPLATE = BUTTONS.get('pin-template');
let templateListRevision = 0;

function favoriteTemplate() {
  try {
    const id = localStorage.getItem(FAVORITE_TEMPLATE_KEY);
    return OPERATION_ID.test(id) ? id : '';
  } catch {
    return '';
  }
}

function updatePinButton() {
  PIN_TEMPLATE.disabled = !OPERATION_ID.test(TEMPLATES.value);
  PIN_TEMPLATE.textContent = TEMPLATES.value && TEMPLATES.value === favoriteTemplate()
    ? '取消常用模板' : '設為常用模板';
}

const reloadTemplates = async () => {
  const revision = ++templateListRevision;
  const {templates} = await request('/api/workflows');
  const pinnedId = favoriteTemplate();
  let pinned = templates.find((item) => item.operation_id === pinnedId);
  if (pinnedId && !pinned) {
    // Saved history may be older than the recent-template list.
    const saved = await request('/api/workflows/' + pinnedId).catch(() => null);
    if (saved?.status === 'SAVED' && saved.operation_id === pinnedId) {
      pinned = {title: saved.workflow.title, operation_id: pinnedId};
    }
  }
  if (revision !== templateListRevision) return;
  const selected = TEMPLATES.value;
  TEMPLATES.replaceChildren(new Option('選擇模板', ''));
  if (pinned) TEMPLATES.add(new Option('常用 · ' + pinned.title, pinnedId));
  for (const item of templates) {
    if (item.operation_id !== pinned?.operation_id) TEMPLATES.add(new Option(item.title, item.operation_id));
  }
  if ([...TEMPLATES.options].some((option) => option.value === selected)) TEMPLATES.value = selected;
  if (TEMPLATES.value !== selected) clearAdmissionPreview();
  updatePinButton();
};

TEMPLATES.addEventListener('change', updatePinButton);
window.addEventListener('storage', (event) => {
  if (event.key === FAVORITE_TEMPLATE_KEY && DIALOG.open) void reloadTemplates().catch(updatePinButton);
});
PIN_TEMPLATE.addEventListener('click', async () => {
  const id = TEMPLATES.value;
  if (!OPERATION_ID.test(id)) return;
  const remove = id === favoriteTemplate();
  try {
    if (remove) localStorage.removeItem(FAVORITE_TEMPLATE_KEY);
    else localStorage.setItem(FAVORITE_TEMPLATE_KEY, id);
  } catch {
    NOTICE.textContent = '此瀏覽器無法記住常用模板。';
    return;
  }
  updatePinButton();
  NOTICE.textContent = remove ? '已取消此常用模板。' : '此瀏覽器已記住常用模板。';
  await reloadTemplates().catch(() => { NOTICE.textContent += ' 暫時無法更新清單。'; });
});

BUTTONS.get('save').addEventListener('click', async () => {
  if (isSaving) return;
  if (pendingSave && (!canRetry || JSON.stringify(pendingSave.workflow) !== JSON.stringify(documentState))) {
    NOTICE.textContent = '前次保存待確認。請先按「查詢原保存」。';
    return;
  }
  if (!pendingSave) rememberTemplateSave({ operation_id: crypto.randomUUID(), workflow: structuredClone(documentState) });
  isSaving = true;
  canRetry = false;
  BUTTONS.get('save').disabled = true;
  try {
    const result = await request('/api/workflows', pendingSave);
    const label = result.workflow.story_draft ? '已採用文字草稿' : '已保存模板';
    NOTICE.textContent = label + ' · ' + result.operation_id;
    TEMPLATE_OPERATION.value = result.operation_id;
    if (result.workflow.story_draft && !STORY_SOURCE.value) STORY_SOURCE.value = result.operation_id;
    rememberTemplateSave(undefined);
    await reloadTemplates().catch(() => { NOTICE.textContent += ' · 暫時無法更新清單。'; });
  } catch (error) {
    if (error.status === 422 || error.code === 'STALE') {
      rememberTemplateSave(undefined);
      if (error.code === 'STALE') TEMPLATE_OPERATION.value = error.currentOperationId || '';
      NOTICE.textContent = error.message;
    } else {
      NOTICE.textContent = '請查詢原保存 · ' + pendingSave?.operation_id + ' · ' + error.message;
    }
  } finally {
    isSaving = false;
    BUTTONS.get('save').disabled = false;
  }
});
BUTTONS.get('find').addEventListener('click', async () => {
  if (isSaving) return;
  const original = pendingSave;
  const id = original?.operation_id || TEMPLATE_OPERATION.value.trim();
  if (!OPERATION_ID.test(id)) {
    NOTICE.textContent = '請輸入原保存操作 ID。';
    return;
  }
  const beforeLookup = JSON.stringify(documentState);
  isSaving = true;
  try {
    const result = await request('/api/workflows/' + id);
    if (result.status === 'SAVED') {
      if (original) rememberTemplateSave(undefined);
      else if (DIALOG.open && beforeLookup === JSON.stringify(documentState)) replaceWorkflow(result.workflow);
      TEMPLATE_OPERATION.value = result.operation_id;
      if (result.workflow.story_draft && !STORY_SOURCE.value) STORY_SOURCE.value = result.operation_id;
      NOTICE.textContent = '已查回模板 · ' + result.operation_id;
      await reloadTemplates().catch(() => { NOTICE.textContent += ' · 暫時無法更新清單。'; });
    } else if (result.status === 'UNKNOWN') {
      if (original) canRetry = true;
      NOTICE.textContent = original ? '未查到模板，請用原草稿重試保存。' : '查無此模板。';
    }
  } catch (error) {
    NOTICE.textContent = '保留原操作 ID ' + id + ' · ' + error.message;
  } finally {
    isSaving = false;
  }
});
BUTTONS.get('load').addEventListener('click', async () => {
  if (!TEMPLATES.value) return;
  try {
    const result = await request('/api/workflows/' + TEMPLATES.value);
    if (result.status === 'SAVED') replaceWorkflow(result.workflow);
  } catch (error) { NOTICE.textContent = error.message; }
});
BUTTONS.get('export').addEventListener('click', () => {
  const url = URL.createObjectURL(new Blob([JSON.stringify(documentState, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'ls4-workflow.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
DIALOG.querySelector('#workflow-import').addEventListener('change', async (event) => {
  const file = event.currentTarget.files[0];
  event.currentTarget.value = '';
  if (!file) return;
  try {
    if (file.size > 900000) throw new Error('流程檔案超過上限。');
    const incoming = JSON.parse(await file.text());
    const result = await validate(incoming);
    showCheck(result);
    if (!result.errors.length) replaceWorkflow(result.workflow);
  } catch (error) { NOTICE.textContent = error.message; }
});
const QUEUE_FEEDBACK = DIALOG.querySelector('#queue-feedback');
const QUEUE_ENTRIES = DIALOG.querySelector('#queue-entries');
const QUEUE_LOOKUP = DIALOG.querySelector('#queue-lookup');
const QUEUE_LOOKUP_STATUS = DIALOG.querySelector('#queue-lookup-status');
const QUEUE_LOOKUP_ATTEMPTS = DIALOG.querySelector('#queue-lookup-attempts');
const QUEUE_TRACK = DIALOG.querySelector('#queue-track');
const QUEUE_TRACK_STATUS = DIALOG.querySelector('#queue-track-status');
const OPERATION_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const ENQUEUE = BUTTONS.get('enqueue');
const ADMISSION_PREVIEW = DIALOG.querySelector('#queue-admission-preview');
const ADMISSION_STATUS = ADMISSION_PREVIEW.querySelector('p');
const ADMISSION_NODES = ADMISSION_PREVIEW.querySelector('ul');
const EXECUTION_STATES = {OUTPUT_VERIFIED: '產物可用', OUTPUT_UNAVAILABLE: '原產物無法驗證',
    ATTEMPT_RECORDED: '已有嘗試，詳見下方', LOCAL_PENDING: '等待本機處理', PREFLIGHT_REQUIRED: '已核准，等待執行前檢查'};
const EXECUTION_REASONS = {JOB_INACTIVE: '流程未在執行佇列', JOB_ATTEMPT_IN_FLIGHT: '本組有在途任務',
    WAITING_FOR_INPUTS: '缺少可用的上游產物', VIDEO_APPROVAL_MISSING: '尚未登記核准的影片工作流',
    VIDEO_APPROVAL_UNAVAILABLE: '無法核對已登記的影片工作流',
    VIDEO_APPROVAL_INPUT_MISMATCH: '上游產物與影片核准資料不符',
    ORIGINAL_RETRY_ADAPTER_MISMATCH: '重試須沿用原執行器',
    DIALOGUE_UNAVAILABLE: '凍結的配音缺失或無法核對', CAMERA_LOCKED_SOURCE: '首集定稿的鏡頭提示須留空',
    IMAGE_INPUT_UNAVAILABLE: '尚未選擇可核對的 Comfy 圖片，或原圖片已無法驗證',
    COMPOSITION_MUSIC_BINDING_REQUIRED: '音樂可沿用已驗整片配樂，排入時須指定原合成 ID',
    COMPOSITION_BINDING_UNAVAILABLE: '原合成或檔案已無法核對',
    WORKFLOW_ADAPTER_UNAVAILABLE: '此流程尚無可用執行器'};
const RELOAD_QUEUE = BUTTONS.get('reload-queue');
const QUEUE_STATES = {
  QUEUED: '已排入 · 等待執行閘門',
  PAUSED: '已暫停',
  CANCELLING: '已停止後續派送 · 等待原任務對帳',
  CANCELLED: '已取消',
  COMPLETED: '已完成',
  ARCHIVED: '已歸檔',
};
const ATTEMPT_STATES = {
  DISPATCHING: '派送中', PROVIDER_QUEUED: '供應商已排入', RUNNING: '執行中', UNKNOWN: '結果未知',
  PROVIDER_COMPLETED: '供應商已完成 · 待驗產物',
  WAITING_SHARED: '等待共用影片完成驗片',
  SUCCEEDED: '已成功', FAILED: '已確認失敗', CANCELLED: '供應商已取消',
};
const PENDING_ADMISSION_KEY = 'ls4-workflow-admission-pending-v1';
let pendingAdmission = savedOperation(PENDING_ADMISSION_KEY);

function rememberAdmission(value) {
  pendingAdmission = value;
  rememberOperation(PENDING_ADMISSION_KEY, value);
}

if (pendingAdmission) {
  QUEUE_FEEDBACK.textContent = '前次排入待確認 · ' + pendingAdmission.operation_id + '，再次操作會先查詢。';
}
let queueRevision = 0;
let queueMutation = false;
let planRevision = 0;
let lookupRevision = 0;
let lookedUpOperation;
let tracking;
const PROGRESS_INTERVAL_MS = 3000;

function stopTracking() {
  clearTimeout(tracking?.timer);
  tracking = undefined;
  QUEUE_TRACK.textContent = '追蹤原流程進度';
}

async function followProgress(current) {
  if (current !== tracking || !DIALOG.open) return;
  if (!document.hidden) {
    let message;
    try {
      const data = await request('/api/jobs/' + current.operation + '/progress');
      if (current !== tracking || !DIALOG.open) return;
      if (data.operation_id !== current.operation || !data.latest_attempt_counts) throw new Error();
      const counts = data.latest_attempt_counts;
      const labels = {...ATTEMPT_STATES, SUCCEEDED: '已記錄成功', RETRY_QUEUED: '等待重試'};
      const total = Object.values(counts).reduce((sum, count) => sum + count, 0);
      const parts = Object.keys(labels).filter((state) => counts[state]).map((state) => labels[state] + ' ' + counts[state]);
      if (total < data.node_count) parts.push('尚無嘗試 ' + (data.node_count - total));
      message = ['最新進度', QUEUE_STATES[data.status] ?? data.status, ...parts].join(' ・ ');
    } catch {
      if (current !== tracking || !DIALOG.open) return;
      message = '暫時無法更新原流程，將繼續查詢。';
    }
    if (QUEUE_TRACK_STATUS.textContent !== message) QUEUE_TRACK_STATUS.textContent = message;
  }
  current.timer = setTimeout(() => { void followProgress(current); }, PROGRESS_INTERVAL_MS);
}

QUEUE_TRACK.addEventListener('click', () => {
  if (tracking) {
    stopTracking();
    QUEUE_TRACK_STATUS.textContent = '已停止追蹤。';
  } else if (lookedUpOperation) {
    tracking = {operation: lookedUpOperation};
    QUEUE_TRACK.textContent = '停止追蹤';
    QUEUE_TRACK_STATUS.textContent = '正在讀取最新進度…';
    void followProgress(tracking);
  }
});

async function readQueuePlan() {
  const revision = ++planRevision;
  QUEUE_PLAN_STATUS.textContent = '正在查詢可編排影片。';
  QUEUE_PLAN_ENTRIES.replaceChildren();
  try {
    const plan = await request('/api/jobs/plan-preview');
    if (revision !== planRevision || !DIALOG.open || !QUEUE_PLAN.open) return;
    const mergeCounts = plan.merge_candidates;
    QUEUE_PLAN_STATUS.textContent = `就緒 ${plan.ready.length} 組 ・ 請求合併候選 ${Object.keys(mergeCounts).length} 組`
      + ` ・ 已登記重用 ${plan.recorded_reuses} 筆 ・ 實際張量批次 ${plan.micro_batch_runs} 次 ・ GPU batch 上限 ${plan.gpu_batch_limit}`;
    for (const candidate of plan.ready) {
      const row = document.createElement('li');
      const labels = [candidate.title, candidate.node_title, candidate.operation_id.slice(0, 8)];
      if (candidate.same_model_as_previous) labels.push('與前一候選同模型');
      if (mergeCounts[candidate.request_sha256]) labels.push('可共用請求候選');
      row.textContent = labels.join(' ・ ');
      QUEUE_PLAN_ENTRIES.append(row);
    }
  } catch {
    if (revision === planRevision && DIALOG.open && QUEUE_PLAN.open) QUEUE_PLAN_STATUS.textContent = '目前無法讀取影片編排。';
  }
}

QUEUE_PLAN.addEventListener('toggle', () => {
  if (DIALOG.open && QUEUE_PLAN.open) void readQueuePlan();
});
QUEUE_PLAN.querySelector('#queue-plan-refresh').addEventListener('click', () => { void readQueuePlan(); });

function attemptPanel(operationId, reopen, initialReceipt) {
  const details = document.createElement('details');
  details.dataset.operationId = operationId;
  const summary = document.createElement('summary');
  summary.textContent = '節點與嘗試';
  const content = document.createElement('div');
  details.append(summary, content);
  let reading = 0;
  let prefetched = initialReceipt;
  const readOnly = initialReceipt !== undefined;
  details.addEventListener('toggle', async () => {
    const token = ++reading;
    if (!details.open) return;
    content.textContent = '讀取嘗試紀錄…';
    try {
      const base = '/api/jobs/' + operationId;
      const job = prefetched ?? await request(base);
      prefetched = undefined;
      if (!details.isConnected || !details.open || token !== reading) return;
      const attempts = job.node_attempts ?? [];
      const nodes = job.snapshot.workflow.nodes;
      const approvedNodes = new Set(job.dispatch_approved_nodes ?? []);
      if (job.snapshot.story_trial?.video_route?.model === 'pika-h3-flex') {
        for (const node of nodes) {
          if (node.kind === 'video') approvedNodes.add(node.id);
        }
      }
      const approvedImages = job.image_dispatch_approved_nodes ?? [];
      const styleNodes = job.snapshot.style_plan?.nodes;
      let stylePanel;
      if (styleNodes) {
        stylePanel = document.createElement('section');
        const title = document.createElement('h4');
        title.textContent = '本組風格提示';
        stylePanel.append(title);
        for (const node of nodes) {
          const stage = styleNodes[node.id];
          if (!stage) continue;
          const guidance = document.createElement('p');
          guidance.className = 'stage-guidance';
          const evidence = job.style_execution_evidence?.[node.id];
          const heading = evidence?.status === 'REGISTERED' ? '已登記的影片正向提示' :
            evidence?.status === 'UNAVAILABLE' ? '目前無法核對已登記的影片參數' : stage.blocked_reason;
          guidance.textContent = `${node.title} ・ ${heading}\n${evidence?.positive_prompt ?? stage.prompt_suffix ?? stage.prompt_guidance}`;
          stylePanel.append(guidance);
          if (evidence?.status === 'REGISTERED') {
            const spec = evidence.output_spec;
            const values = document.createElement('p');
            values.className = 'stage-guidance hint';
            const sampling = evidence.sampling_parameters.map(({ node_id, class_type, values }) =>
              `${class_type} #${node_id} ・ ${Object.entries(values).map(([name, value]) => `${name} = ${value}`).join('、')}`);
            values.textContent = [`已登記輸出 ${spec.width} × ${spec.height} ・ ${spec.fps} fps ・ ${spec.frames} 幀`,
              ...sampling, '模型數值取自核准工作流，配方強度無數值對應。'].join('\n');
            stylePanel.append(values);
          }
        }
      }
      const latest = new Map(attempts.map((attempt) => [attempt.node_id, attempt]));
      const nodeById = new Map(nodes.map((node) => [node.id, node]));
      const list = document.createElement('ul');
      if (job.execution_nodes) {
        const section = document.createElement('section');
        const heading = document.createElement('h4');
        heading.textContent = '節點執行條件';
        const readiness = document.createElement('ul');
        for (const node of nodes) {
          const check = job.execution_nodes[node.id];
          if (!check) continue;
          const row = document.createElement('li');
          const sources = Object.values(check.missing_inputs).map((id) => nodeById.get(id)?.title ?? id);
          const notes = check.reasons.map((reason) => EXECUTION_REASONS[reason] ?? reason);
          row.textContent = [node.title, EXECUTION_STATES[check.state] ?? notes.join('、'), ...sources].join(' ・ ');
          readiness.append(row);
        }
        section.append(heading, readiness);
        content.replaceChildren(section);
      } else {
        content.replaceChildren();
      }
      for (const attempt of attempts) {
        const row = document.createElement('li');
        const node = nodeById.get(attempt.node_id);
        const title = node?.title ?? attempt.node_id;
        const state = attempt.shared_source_provider_job_id && attempt.status === 'CANCELLED'
          ? '已撤回共用' : ATTEMPT_STATES[attempt.status] ?? attempt.status;
        row.append(`${title} ・ 第 ${attempt.attempt} 次 ・ ${state} `);
        const id = document.createElement('code');
        id.textContent = attempt.provider_job_id;
        row.append(id, ' ');
        if (attempt.local_plan_artifact) {
          const download = document.createElement('a');
          download.href = base + '/local-plan/' + encodeURIComponent(attempt.provider_job_id);
          download.textContent = {board: '下載分鏡 JSON', camera: '下載鏡頭指引 JSON',
            image: '下載圖片收據 JSON', edit: '下載圖片編輯收據 JSON',
            video: '下載選片收據 JSON', compose: '下載後製收據 JSON',
            voice: '下載音軌綁定 JSON', music: '下載原配樂收據 JSON'}[node?.kind] ?? '下載劇本 JSON';
          row.append(download, ' ');
          const native = attempt.native_composition;
          const composition = job.snapshot.recompose ? native : job.snapshot.composition_binding;
          if (node?.kind === 'compose' && composition && job.execution_nodes?.[attempt.node_id]?.state === 'OUTPUT_VERIFIED') {
            const files = {'ep01-animatic-review.mp4': '播放整片 MP4', 'ep01-zh-TW.srt': '下載繁中字幕',
              'ep01-dialogue.wav': '下載配音', 'ep01-effects.wav': '下載音效', 'ep01-sources.json': '下載素材清單'};
            for (const [name, title] of Object.entries(files)) {
              if (!composition.files[name]) continue;
              const media = document.createElement('a');
              media.href = '/api/production/first-episode/compositions/' + encodeURIComponent(composition.operation_id) + '/' + name;
              media.textContent = title;
              if (name.endsWith('.mp4')) {
                media.target = '_blank';
                media.rel = 'noopener';
              } else {
                media.download = name;
              }
              row.append(media, ' ');
              if (name.endsWith('.mp4')) {
                const download = document.createElement('a');
                download.href = media.href + '?download=1';
                download.textContent = '下載整片 MP4';
                download.download = name;
                row.append(download, ' ');
              }
            }
          }
          const image = attempt.generated_image ?? job.snapshot.image_bindings?.[attempt.node_id];
          if (image && job.execution_nodes?.[attempt.node_id]?.state === 'OUTPUT_VERIFIED') {
            const open = document.createElement('a');
            open.href = '/api/production/first-episode/comfy-references/' + encodeURIComponent(image.operation_id) + '/media';
            open.textContent = '開啟已使用的 Comfy 圖片';
            open.target = '_blank';
            open.rel = 'noopener';
            row.append(open, ' ');
          }
          if (node?.kind === 'voice' && job.snapshot.dialogue_track) {
            const audio = document.createElement('audio');
            audio.controls = true;
            audio.preload = 'none';
            audio.src = base + '/dialogue';
            audio.setAttribute('aria-label', '播放本組配音');
            row.append(audio);
          }
        } else if (attempt.local_plan_artifact === false) {
          row.append('本機規劃檔校驗失敗。 ');
        }
        if (attempt.native_composition && !attempt.local_plan_artifact) {
          const original = document.createElement('a');
          original.href = '/api/production/first-episode/compositions/' + encodeURIComponent(attempt.provider_job_id);
          original.textContent = '查原生合成';
          original.target = '_blank';
          original.rel = 'noopener';
          row.append(original, ' ');
        }
        if (attempt.issue_code === 'COMFY_OOM') {
          row.append('顯示記憶體不足，原任務已確認失敗。 ');
        } else if (attempt.issue_code === 'MASK_PIXELS_CHANGED') {
          row.append('遮罩外像素有改動，編輯產物已退回。 ');
        } else if (attempt.issue_code === 'MASK_NO_CHANGE') {
          row.append('遮罩內沒有變化，編輯產物已退回。 ');
        } else if (attempt.issue_code === 'MASK_SIZE_MISMATCH') {
          row.append('原圖或輸出尺寸與遮罩不符，編輯產物已退回。 ');
        } else if (attempt.issue_code === 'START_IMAGE_UNAVAILABLE') {
          row.append('首圖校驗失敗，未送出影片生成。 ');
        } else if (attempt.issue_code === 'START_IMAGE_LOCK_UNAVAILABLE') {
          row.append('首圖未鎖定，未送出影片生成。 ');
        } else if (attempt.issue_code === 'DISK_SPACE_LIMIT') {
          row.append('磁碟空間不足。保留原影片，清出空間後可驗證同一任務。 ');
        } else if (attempt.issue_code === 'SHARED_REQUEST_EXPIRED') {
          row.append('共用授權已到期，可重新核准這個節點。 ');
        } else if (attempt.issue_code === 'DIALOGUE_UNAVAILABLE') {
          row.append('無法核對原音軌。修復原版本後，可重試語音節點。 ');
        } else if (attempt.issue_code === 'IMAGE_INPUT_UNAVAILABLE') {
          row.append('無法核對原 Comfy 圖片。修復原產物後，可重試此節點。 ');
        } else if (attempt.issue_code === 'COMPOSITION_BINDING_UNAVAILABLE') {
          row.append('無法核對原合成成品。修復原成品後，可重試此節點。 ');
        }
        if (attempt.artifact?.source_provider_job_id) {
          const source = document.createElement('code');
          source.textContent = attempt.artifact.source_provider_job_id;
          row.append('已驗證影片重用 ・ 原供應商 ID ', source, ' ');
        } else if (attempt.shared_source_provider_job_id) {
          const source = document.createElement('code');
          source.textContent = attempt.shared_source_provider_job_id;
          row.append('共用來源原 ID ', source, ' ');
        }
        if (attempt.artifact_available === false) {
          row.append('影片檔目前不可用。 ');
          const originalOperation = attempt.artifact?.source_operation_id;
          if (OPERATION_ID.test(originalOperation)) {
            row.append(button('查重用來源流程', () => {
              QUEUE_LOOKUP.elements.namedItem('operation_id').value = originalOperation;
              QUEUE_LOOKUP.requestSubmit();
            }));
          }
        } else if (attempt.status === 'SUCCEEDED' && attempt.artifact_available === true
                   && attempt.artifact?.media_type === 'video/mp4') {
          const media = base + '/artifact/' + encodeURIComponent(attempt.provider_job_id);
          const play = document.createElement('a');
          play.href = media;
          play.textContent = '播放影片';
          const save = document.createElement('a');
          save.href = media + '?download=1';
          save.textContent = '下載影片';
          row.append(play, ' ', save, ' ');
        }
        const needsRestore = attempt.status === 'SUCCEEDED' && attempt.artifact_available === false;
        if (attempt.adapter === 'comfy-local-v1' &&
            (needsRestore || (!readOnly && attempt.status === 'PROVIDER_COMPLETED'))) {
          if (attempt.verification_requires_identity && !needsRestore) {
            row.append('此任務需由操作員核對本機執行套件。 ');
          } else {
            const verify = button(needsRestore ? '復原原影片' : '驗證原影片', async () => {
              verify.disabled = true;
              QUEUE_FEEDBACK.textContent = needsRestore ? '正在復原並驗證原影片。' : '正在驗證原影片。';
              try {
                await request(base + '/artifact/' + encodeURIComponent(attempt.provider_job_id) + '/verify', {}, 90000);
                QUEUE_FEEDBACK.textContent = '原影片已驗證，可播放及下載。';
              } catch (error) {
                QUEUE_FEEDBACK.textContent = error.status ? error.message : '回覆未確認，依原任務重新查詢。';
              } finally {
                if (readOnly) {
                  const lookupId = QUEUE_LOOKUP.elements.namedItem('operation_id').value.trim().toLowerCase();
                  if (details.isConnected && DIALOG.open && lookupId === operationId) QUEUE_LOOKUP.requestSubmit();
                } else {
                  await loadQueue(operationId).catch(() => {
                    QUEUE_FEEDBACK.textContent += ' 暫時無法更新清單。';
                    verify.disabled = false;
                  });
                }
              }
            });
            row.append(verify);
          }
        }
        if (latest.get(attempt.node_id) === attempt && attempt.status === 'FAILED' && job.status === 'QUEUED') {
          if (attempt.retry_requested) {
            row.append('已排入重試');
          } else if (!readOnly) {
            const retry = button('重試此節點', async () => {
              retry.disabled = true;
              try {
                await request(base + '/retry', {
                  revision: job.revision, node_id: attempt.node_id, provider_job_id: attempt.provider_job_id,
                });
                QUEUE_FEEDBACK.textContent = '此節點已排入重試。';
              } catch (error) {
                QUEUE_FEEDBACK.textContent = error.status ? error.message : '回覆未確認，依原任務重新查詢。';
              }
              await loadQueue(operationId).catch(() => {
                QUEUE_FEEDBACK.textContent += ' 暫時無法更新清單。';
              });
            });
            row.append(retry);
          }
        }
        list.append(row);
      }
      if (!readOnly && job.status === 'QUEUED') {
        for (const nodeId of [...approvedNodes, ...approvedImages]) {
          if (job.execution_nodes && job.execution_nodes[nodeId]?.state !== 'PREFLIGHT_REQUIRED') continue;
          const prior = latest.get(nodeId);
          if (prior && (prior.status !== 'FAILED' || !prior.retry_requested)) continue;
          const row = document.createElement('li');
          row.append((nodeById.get(nodeId)?.title ?? '') + ' ');
          const submitLabel = approvedImages.includes(nodeId)
            ? (nodeById.get(nodeId)?.kind === 'edit' ? '送出已核准圖片編輯' : '送出已核准圖片')
            : '送出已核准影片';
          const submit = button(submitLabel, async () => {
            submit.disabled = true;
            QUEUE_FEEDBACK.textContent = '正在檢查本機工作流與資源。';
            try {
              const result = await request(base + '/nodes/' + encodeURIComponent(nodeId) + '/dispatch', {
                revision: job.revision, attempt: (prior?.attempt ?? 0) + 1,
              }, 45000);
              QUEUE_FEEDBACK.textContent = result.status === 'UNKNOWN'
                ? '結果未知，已保留原任務 ID。' : (result.message || '已讀取原任務狀態。');
            } catch (error) {
              QUEUE_FEEDBACK.textContent = error.status ? error.message : '回覆未確認，依原任務重新查詢。';
            } finally {
              await loadQueue(operationId).catch(() => {
                QUEUE_FEEDBACK.textContent += ' 暫時無法更新清單。';
                submit.disabled = false;
              });
            }
          });
          row.append(submit);
          list.append(row);
        }
      }
      if (list.childElementCount) content.append(list);
      if (!attempts.length && !approvedNodes.size) {
        const empty = document.createElement('p');
        empty.textContent = '目前沒有節點嘗試。';
        content.append(empty);
      }
      if (stylePanel) content.prepend(stylePanel);
      if (job.image_execution_evidence) {
        const panel = document.createElement('section');
        const heading = document.createElement('h4');
        heading.textContent = '圖片工作流參數';
        panel.append(heading);
        for (const node of nodes) {
          const evidence = job.image_execution_evidence[node.id];
          if (!evidence) continue;
          const detail = document.createElement('details');
          const title = document.createElement('summary');
          const states = {EXECUTED: '已執行並核對原圖', REGISTERED: '已登記核准', UNAVAILABLE: '原參數待核對'};
          title.textContent = `${node.title} ・ ${states[evidence.status]}`;
          detail.append(title);
          if (evidence.status !== 'UNAVAILABLE') {
            const values = document.createElement('p');
            values.className = 'stage-guidance';
            values.textContent = [`圖片原 ID ${evidence.image_operation_id}`, evidence.model,
              `${evidence.width} × ${evidence.height} ・ ${evidence.sampler} ・ ${evidence.steps} 步`,
              `種子 ${evidence.seed} ・ CFG ${evidence.cfg}`, `工作流 SHA-256 ${evidence.graph_sha256}`,
              ...evidence.references.map(({slot, sha256}) => `${slot} ・ ${sha256}`),
              evidence.positive_prompt].join('\n');
            detail.append(values);
          }
          panel.append(detail);
        }
        content.prepend(panel);
      }
      if (job.snapshot.reference_bindings) {
        const section = document.createElement('section');
        const heading = document.createElement('h4');
        heading.textContent = '本組分鏡參考';
        const references = document.createElement('ul');
        for (const [slot, binding] of Object.entries(job.snapshot.reference_bindings)) {
          const row = document.createElement('li');
          const name = job.snapshot.episode.plan.references[slot].name;
          row.textContent = `${name} ${slot} ・ ${binding ? `第 ${binding.revision} 版` : '未綁定圖檔'}`;
          if (binding) {
            const link = document.createElement('a');
            link.href = base + '/references/' + encodeURIComponent(slot);
            link.target = '_blank';
            link.rel = 'noopener';
            link.textContent = `開啟 ${slot} 參考圖`;
            row.append(' ', link);
          }
          references.append(row);
        }
        section.append(heading, references);
        content.prepend(section);
      }
    } catch {
      if (details.isConnected && details.open && token === reading) content.textContent = '無法讀取節點嘗試。';
    }
  });
  if (reopen) details.open = true;
  return details;
}

QUEUE_LOOKUP.addEventListener('submit', async (event) => {
  event.preventDefault();
  const operation = new FormData(QUEUE_LOOKUP).get('operation_id').trim().toLowerCase();
  const revision = ++lookupRevision;
  stopTracking();
  lookedUpOperation = undefined;
  QUEUE_TRACK.hidden = true;
  QUEUE_TRACK_STATUS.textContent = '';
  QUEUE_LOOKUP_ATTEMPTS.replaceChildren();
  if (!OPERATION_ID.test(operation)) {
    QUEUE_LOOKUP_STATUS.textContent = '請輸入完整的製作流程原 ID。';
    return;
  }
  QUEUE_LOOKUP_STATUS.textContent = '正在查詢原流程。';
  try {
    const job = await request('/api/jobs/' + operation);
    if (revision !== lookupRevision || !DIALOG.open) return;
    if (job.status === 'UNKNOWN' || job.status === 'NOT_FOUND') {
      QUEUE_LOOKUP_STATUS.textContent = `目前查無原流程 ・ 原 ID ${operation}`;
      return;
    }
    if (job.operation_id !== operation || !job.snapshot?.workflow) throw new Error('Unexpected job receipt');
    QUEUE_LOOKUP_STATUS.textContent = `${job.snapshot.workflow.title} ・ ${QUEUE_STATES[job.status] ?? job.status} ・ 原 ID ${operation}`;
    QUEUE_LOOKUP_ATTEMPTS.append(attemptPanel(operation, true, job));
    lookedUpOperation = operation;
    QUEUE_TRACK.hidden = false;
  } catch {
    if (revision === lookupRevision && DIALOG.open) {
      QUEUE_LOOKUP_STATUS.textContent = `暫時無法查詢 ・ 原 ID ${operation}`;
    }
  }
});
DIALOG.addEventListener('close', () => {
  lookupRevision += 1;
  stopTracking();
  QUEUE_TRACK_STATUS.textContent = '';
});

function queueMutationButton(name, entry, path, body, expectedStates, successMessage) {
  const control = button(name, async () => {
    if (queueMutation) return;
    queueMutation = true;
    for (const item of QUEUE_ENTRIES.querySelectorAll('[data-queue-mutation]')) item.disabled = true;
    const original = '/api/jobs/' + entry.operation_id;
    QUEUE_FEEDBACK.textContent = `正在更新原流程 ${entry.operation_id}。`;
    try {
      const updated = await request(original + path, { ...body, revision: entry.revision });
      if (updated?.operation_id !== entry.operation_id || !expectedStates.includes(updated.status)
          || !Number.isInteger(updated.revision) || updated.revision <= entry.revision) {
        throw new Error('unconfirmed queue update');
      }
      const state = successMessage ?? QUEUE_STATES[updated.status];
      QUEUE_FEEDBACK.textContent = `${state} ・ 原 ID ${entry.operation_id}`;
    } catch (error) {
      if (error.status >= 400 && error.status < 500) {
        QUEUE_FEEDBACK.textContent = `${error.message || '操作遭拒絕'} ・ 原 ID ${entry.operation_id}`;
      } else {
        QUEUE_FEEDBACK.textContent = `送出結果待核對。正在讀取原流程 ${entry.operation_id}。`;
        const current = await request(original).catch(() => null);
        const state = current?.operation_id === entry.operation_id && QUEUE_STATES[current.status];
        QUEUE_FEEDBACK.textContent = state
          ? `送出結果待核對。原流程目前為${state} ・ 原 ID ${entry.operation_id}`
          : `暫時無法確認送出結果 ・ 原 ID ${entry.operation_id}`;
      }
    } finally {
      await loadQueue().catch(() => { QUEUE_FEEDBACK.textContent += ' 暫時無法更新清單。'; });
      queueMutation = false;
      for (const item of QUEUE_ENTRIES.querySelectorAll('[data-queue-mutation]')) item.disabled = false;
    }
  });
  control.dataset.queueMutation = '';
  control.disabled = queueMutation;
  return control;
}

const loadQueue = async (openJobId) => {
  const revision = ++queueRevision;
  const current = await request('/api/jobs');
  if (revision !== queueRevision) return;
  const before = JSON.stringify(selectedAdmission());
  const supportsEpisode = current.episode_source_available === true;
  QUEUE_FIRST_EPISODE.disabled = !supportsEpisode;
  QUEUE_DIALOGUE.disabled = !supportsEpisode || !QUEUE_FIRST_EPISODE.checked;
  DIALOG.querySelector('#queue-composition-option').hidden = current.verified_composition_available !== true;
  DIALOG.querySelector('#queue-recompose-option').hidden = current.verified_composition_available !== true;
  QUEUE_COMPOSITION.disabled = !supportsEpisode || !QUEUE_FIRST_EPISODE.checked
    || current.verified_composition_available !== true;
  QUEUE_RECOMPOSE.disabled = QUEUE_COMPOSITION.disabled || !QUEUE_COMPOSITION.value.trim();
  QUEUE_EPISODE_SUPPORT.hidden = supportsEpisode;
  if (JSON.stringify(selectedAdmission()) !== before) clearAdmissionPreview();
  if (QUEUE_PLAN.open) void readQueuePlan();
  const expanded = new Set([...QUEUE_ENTRIES.querySelectorAll('details[open][data-operation-id]')]
    .map((panel) => panel.dataset.operationId));
  if (openJobId !== undefined) expanded.add(openJobId);
  DIALOG.querySelector('#queue-capacity').textContent = current.active_count + ' / ' + current.capacity + ' 組';
  QUEUE_ENTRIES.replaceChildren();
  for (const [index, entry] of current.entries.entries()) {
    const item = document.createElement('li');
    item.textContent = entry.title + ' · ' + (QUEUE_STATES[entry.status] ?? entry.status) + ' ';
    const identity = document.createElement('code');
    identity.textContent = entry.operation_id;
    item.append(identity, ' ');
    const actions = {
      QUEUED: [['pause', '暫停', ['PAUSED']], ['cancel', '取消', ['CANCELLED', 'CANCELLING']]],
      PAUSED: [['resume', '恢復', ['QUEUED']], ['cancel', '取消', ['CANCELLED', 'CANCELLING']]],
      CANCELLED: [['archive', '歸檔', ['ARCHIVED']]],
      COMPLETED: [['archive', '歸檔', ['ARCHIVED']]],
    }[entry.status] ?? [];
    if (current.ordering_available && (entry.status === 'QUEUED' || entry.status === 'PAUSED')) {
      for (const [offset, direction, label] of [[-1, 'up', '上移'], [1, 'down', '下移']]) {
        const neighborIndex = index + offset;
        const neighbor = current.entries[neighborIndex];
        if (!neighbor || !['QUEUED', 'PAUSED'].includes(neighbor.status)) continue;
        item.append(queueMutationButton(label, entry, '/move', {
          direction, neighbor_id: neighbor.operation_id, neighbor_revision: neighbor.revision,
        }, [entry.status], '已調整製作順序'));
      }
    }
    for (const [action, name, expectedStates] of actions) {
      item.append(queueMutationButton(name, entry, '', { action }, expectedStates));
    }
    if (current.retry_available) {
      item.append(attemptPanel(entry.operation_id, expanded.has(entry.operation_id)));
    }
    QUEUE_ENTRIES.append(item);
  }
};

QUEUE_FIRST_EPISODE.addEventListener('change', () => {
  if (QUEUE_FIRST_EPISODE.checked) {
    QUEUE_STORY_SOURCE.checked = false;
    QUEUE_STORY_TRIAL.disabled = true;
  }
  QUEUE_DIALOGUE.disabled = !QUEUE_FIRST_EPISODE.checked;
  QUEUE_COMPOSITION.disabled = !QUEUE_FIRST_EPISODE.checked || QUEUE_COMPOSITION.parentElement.hidden;
  QUEUE_RECOMPOSE.disabled = QUEUE_COMPOSITION.disabled || !QUEUE_COMPOSITION.value.trim();
  updateStoryVideoControls();
});
QUEUE_STORY_SOURCE.addEventListener('change', () => {
  QUEUE_STORY_TRIAL.disabled = !QUEUE_STORY_SOURCE.checked;
  if (QUEUE_STORY_SOURCE.checked) {
    QUEUE_FIRST_EPISODE.checked = false;
    QUEUE_FIRST_EPISODE.dispatchEvent(new Event('change'));
  }
  updateStoryVideoControls();
});
QUEUE_STORY_TRIAL.addEventListener('change', updateStoryVideoControls);
QUEUE_STORY_VIDEO.addEventListener('change', updateStoryVideoControls);

function updateStoryVideoControls() {
  const singleShot = storyH3Supported && QUEUE_STORY_SOURCE.checked && Boolean(QUEUE_STORY_TRIAL.value);
  QUEUE_STORY_VIDEO_OPTION.hidden = !singleShot;
  QUEUE_STORY_PROMPT_OPTION.hidden = !singleShot || !QUEUE_STORY_VIDEO.value;
  void updateH3Suggestion(currentStoryH3Choice());
}

function currentStoryH3Choice() {
  return !QUEUE_STORY_PROMPT_OPTION.hidden && storyPreflight ? {
    story_operation_id: storyPreflight.story_operation_id,
    shot_number: Number(QUEUE_STORY_TRIAL.value),
    mode: QUEUE_STORY_VIDEO.value,
  } : null;
}

let h3SuggestionKey = '';
let h3SuggestionRevision = 0;
let h3SuggestedBinding;
let h3AdoptedBinding;
async function updateH3Suggestion(choice, refresh = false) {
  const key = choice ? JSON.stringify(choice) : '';
  if (key === h3SuggestionKey && !refresh) return;
  if (h3AdoptedBinding && key !== h3AdoptedBinding.key) {
    if (QUEUE_STORY_VIDEO_PROMPT.value === h3AdoptedBinding.text) QUEUE_STORY_VIDEO_PROMPT.value = '';
    h3AdoptedBinding = undefined;
  }
  h3SuggestionKey = key;
  const revision = ++h3SuggestionRevision;
  H3_SUGGESTION.hidden = !choice;
  H3_SUGGESTION_PREVIEW.hidden = true;
  H3_APPLY.hidden = true;
  H3_SUGGESTION_TEXT.value = '';
  h3SuggestedBinding = undefined;
  if (!choice) return;
  H3_SUGGESTION_STATUS.textContent = '正在依分鏡與參考圖產生建議…';
  try {
    const result = await request('/api/prompt-format/story-h3', choice);
    if (revision !== h3SuggestionRevision) return;
    H3_SUGGESTION_STATUS.textContent = '已核對參考圖 · ' + result.binding.format_id;
    H3_SUGGESTION_TEXT.value = result.prompt;
    h3SuggestedBinding = {key, text: result.prompt, prompt_format_id: result.binding.format_id,
      prompt_preview_sha256: result.preview_sha256};
    H3_SUGGESTION_PREVIEW.hidden = false;
    H3_APPLY.hidden = false;
  } catch (error) {
    if (revision !== h3SuggestionRevision) return;
    H3_SUGGESTION_STATUS.textContent = error.message;
  }
}
H3_APPLY.addEventListener('click', () => {
  if (!H3_APPLY.hidden && h3SuggestedBinding) {
    QUEUE_STORY_VIDEO_PROMPT.value = H3_SUGGESTION_TEXT.value;
    h3AdoptedBinding = h3SuggestedBinding;
    clearAdmissionPreview();
  }
});
H3_REFRESH.addEventListener('click', () => { void updateH3Suggestion(currentStoryH3Choice(), true); });
QUEUE_STORY_VIDEO_PROMPT.addEventListener('input', () => { h3AdoptedBinding = undefined; });
BUTTONS.get('story-trial-template').addEventListener('click', () => {
  const nodes = ['script', 'board', 'video'].map((kind, index) => ({
    id: crypto.randomUUID(), kind, title: catalog[kind].label, prompt: '', x: 30 + index * 180, y: 50,
  }));
  const edges = ['script', 'shots'].map((port, index) => (
    {source: nodes[index].id, output: port, target: nodes[index + 1].id, input: port}
  ));
  replaceWorkflow({version: 1, title: '故事試鏡', nodes, edges});
  NOTICE.textContent = '已建立試鏡模板，保存後可預檢選定鏡號。';
});
QUEUE_COMPOSITION.addEventListener('input', () => {
  QUEUE_RECOMPOSE.disabled = QUEUE_COMPOSITION.disabled || !QUEUE_COMPOSITION.value.trim();
});

async function restoreAdmissionSelection(original) {
  if (![...TEMPLATES.options].some((option) => option.value === original.template_id)) {
    const saved = await request('/api/workflows/' + original.template_id);
    if (saved.status !== 'SAVED' || saved.operation_id !== original.template_id) {
      throw new Error('找不到原模板。');
    }
    TEMPLATES.add(new Option(saved.workflow.title, saved.operation_id));
  }
  clearAdmissionPreview();
  h3AdoptedBinding = undefined;
  TEMPLATES.value = original.template_id;
  updatePinButton();
  QUEUE_FIRST_EPISODE.checked = Boolean(original.source);
  if (original.story_operation_id) {
    STORY_SOURCE.value = original.story_operation_id;
    await previewStory();
    QUEUE_STORY_SOURCE.checked = storyPreflight?.story_operation_id === original.story_operation_id;
    QUEUE_STORY_TRIAL.disabled = !QUEUE_STORY_SOURCE.checked;
    QUEUE_STORY_TRIAL.value = String(original.story_trial_shot ?? '');
    QUEUE_STORY_VIDEO.value = original.story_video_route?.mode ?? '';
    QUEUE_STORY_VIDEO_PROMPT.value = original.story_video_route?.prompt ?? '';
  } else QUEUE_STORY_SOURCE.checked = false;
  QUEUE_DIALOGUE.value = original.dialogue_track_id ?? '';
  QUEUE_COMPOSITION.value = original.verified_composition_id ?? '';
  QUEUE_RECOMPOSE.checked = original.recompose === true;
  QUEUE_FIRST_EPISODE.dispatchEvent(new Event('change'));
  updateStoryVideoControls();
  const route = original.story_video_route;
  h3AdoptedBinding = route?.prompt_preview_sha256
    ? {key: h3SuggestionKey, text: route.prompt, prompt_format_id: route.prompt_format_id,
      prompt_preview_sha256: route.prompt_preview_sha256}
    : undefined;
}

function selectedAdmission() {
  const source = QUEUE_FIRST_EPISODE.checked ? 'first-episode-v1' : undefined;
  const dialogue = source ? QUEUE_DIALOGUE.value.trim() || undefined : undefined;
  const composition = source && !QUEUE_COMPOSITION.disabled ? QUEUE_COMPOSITION.value.trim() || undefined : undefined;
  const recompose = composition && !QUEUE_RECOMPOSE.disabled && QUEUE_RECOMPOSE.checked ? true : undefined;
  const story = QUEUE_STORY_SOURCE.checked ? storyPreflight?.story_operation_id : undefined;
  const trial = story && QUEUE_STORY_TRIAL.value ? Number(QUEUE_STORY_TRIAL.value) : undefined;
  const route = storyH3Supported && trial && QUEUE_STORY_VIDEO.value
    ? {model: 'pika-h3-flex', mode: QUEUE_STORY_VIDEO.value, prompt: QUEUE_STORY_VIDEO_PROMPT.value.trim()}
    : undefined;
  if (route && h3AdoptedBinding?.key === h3SuggestionKey && h3AdoptedBinding.text === route.prompt) {
    route.prompt_format_id = h3AdoptedBinding.prompt_format_id;
    route.prompt_preview_sha256 = h3AdoptedBinding.prompt_preview_sha256;
  }
  return {template_id: TEMPLATES.value, source, story_operation_id: story, dialogue_track_id: dialogue,
    verified_composition_id: composition, recompose, story_trial_shot: trial, story_video_route: route};
}

let admissionPreviewRevision = 0;
function clearAdmissionPreview() {
  admissionPreviewRevision += 1;
  ADMISSION_PREVIEW.hidden = true;
}
for (const control of [TEMPLATES, QUEUE_STORY_SOURCE, QUEUE_STORY_TRIAL, QUEUE_FIRST_EPISODE, QUEUE_DIALOGUE,
  QUEUE_COMPOSITION, QUEUE_RECOMPOSE, QUEUE_STORY_VIDEO, QUEUE_STORY_VIDEO_PROMPT]) {
  control.addEventListener('input', clearAdmissionPreview);
}
DIALOG.addEventListener('close', clearAdmissionPreview);

BUTTONS.get('preview-admission').addEventListener('click', async () => {
  const selected = selectedAdmission();
  const revision = ++admissionPreviewRevision;
  const original = JSON.stringify(selected);
  const isCurrent = () => revision === admissionPreviewRevision && DIALOG.open &&
    original === JSON.stringify(selectedAdmission());
  ADMISSION_NODES.replaceChildren();
  ADMISSION_PREVIEW.hidden = false;
  if (!selected.template_id) {
    ADMISSION_STATUS.textContent = '請先選擇已保存的模板。';
    return;
  }
  ADMISSION_STATUS.textContent = '正在核對佇列與選用素材…';
  try {
    const result = await request('/api/jobs/preview', selected);
    if (!isCurrent()) return;
    if (result.status !== 'ADMISSION_READY') {
      const story = result.story_preflight;
      ADMISSION_STATUS.textContent = story
        ? `${result.message} ・ 素材齊備 ${story.shots_ready}／${story.shots_total} 鏡` : result.message;
      for (const issue of result.issues ?? []) {
        const row = document.createElement('li');
        row.textContent = issue;
        ADMISSION_NODES.append(row);
      }
      return;
    }
    const ready = '依目前資料可排入。實際排入時會再次核對，生成仍須通過各節點檢查。';
    const media = result.episode_inputs;
    ADMISSION_STATUS.textContent = media
      ? [ready, '已核對參考圖 ' + media.verified_references + '／' + media.reference_slots,
        '已指定 Comfy 圖 ' + media.verified_images, media.dialogue ? '已有指定音軌' : '未指定音軌',
        media.composition ? '已有指定原合成' : '未指定原合成'].join(' ・ ')
      : ready;
    const ids = new Map(result.nodes.map(({id, title}) => [id, title]));
    for (const node of result.nodes) {
      const row = document.createElement('li');
      const notes = node.reasons.map((reason) => EXECUTION_REASONS[reason] ?? reason);
      const inputs = Object.values(node.missing_inputs).map((id) => ids.get(id) ?? id);
      row.textContent = [node.title, EXECUTION_STATES[node.state] ?? notes.join('、'),
        ...(inputs.length ? ['上游 ' + inputs.join('、')] : [])].join(' ・ ');
      ADMISSION_NODES.append(row);
    }
  } catch (error) {
    if (isCurrent()) ADMISSION_STATUS.textContent = error.message;
  }
});

ENQUEUE.addEventListener('click', async () => {
  ENQUEUE.disabled = true;
  clearAdmissionPreview();
  const selected = Object.fromEntries(Object.entries(selectedAdmission()).filter(([, value]) => value !== undefined));
  const source = selected.source ?? null;
  const dialogue = selected.dialogue_track_id ?? null;
  const composition = selected.verified_composition_id ?? null;
  const recompose = selected.recompose ?? false;
  try {
    if (pendingAdmission) {
      const found = await request('/api/jobs/' + pendingAdmission.operation_id);
      if (found.status !== 'UNKNOWN') {
        rememberAdmission(undefined);
        QUEUE_FEEDBACK.textContent = '已查回原排入操作 · ' + found.operation_id;
        await loadQueue();
        return;
      }
      if (TEMPLATES.value !== pendingAdmission.template_id || source !== (pendingAdmission.source ?? null)
          || (selected.story_operation_id ?? null) !== (pendingAdmission.story_operation_id ?? null)
          || (selected.story_trial_shot ?? null) !== (pendingAdmission.story_trial_shot ?? null)
          || (selected.story_video_route?.mode ?? null) !== (pendingAdmission.story_video_route?.mode ?? null)
          || (selected.story_video_route?.prompt ?? null) !== (pendingAdmission.story_video_route?.prompt ?? null)
          || (selected.story_video_route?.prompt_preview_sha256 ?? null) !==
            (pendingAdmission.story_video_route?.prompt_preview_sha256 ?? null)
          || dialogue !== (pendingAdmission.dialogue_track_id ?? null)
          || composition !== (pendingAdmission.verified_composition_id ?? null)
          || recompose !== (pendingAdmission.recompose ?? false)) {
        await restoreAdmissionSelection(pendingAdmission);
        QUEUE_FEEDBACK.textContent = '尚未查到原排入操作。已恢復原選項，請確認後再次排入。';
        return;
      }
    } else if (TEMPLATES.value) {
      if (source && QUEUE_FIRST_EPISODE.disabled) {
        QUEUE_FEEDBACK.textContent = QUEUE_EPISODE_SUPPORT.textContent;
        return;
      }
      pendingAdmission = {operation_id: crypto.randomUUID(), ...selected};
      rememberAdmission(pendingAdmission);
    } else {
      QUEUE_FEEDBACK.textContent = '請先選擇已保存的模板。';
      return;
    }
    if (pendingAdmission.source && QUEUE_FIRST_EPISODE.disabled) {
      QUEUE_FEEDBACK.textContent = QUEUE_EPISODE_SUPPORT.textContent;
      return;
    }
    const record = await request('/api/jobs', pendingAdmission);
    rememberAdmission(undefined);
    QUEUE_FEEDBACK.textContent = '已排入 · ' + record.operation_id;
    await loadQueue().catch(() => { QUEUE_FEEDBACK.textContent += ' 暫時無法更新清單。'; });
  } catch (error) {
    if ([403, 404, 409, 422].includes(error.status)) rememberAdmission(undefined);
    QUEUE_FEEDBACK.textContent = pendingAdmission ?
      '保留原操作 ID ' + pendingAdmission.operation_id + '，再次操作會先查詢。' : error.message;
  } finally {
    ENQUEUE.disabled = false;
  }
});
RELOAD_QUEUE.addEventListener('click', () => {
  void loadQueue().catch((error) => { QUEUE_FEEDBACK.textContent = error.message; });
});

restoreTemplateSave();

async function openWorkflow() {
  if (DIALOG.open) return;
  DIALOG.showModal();
  try {
    if (!catalog) {
      TITLE.disabled = true;
      const available = await request('/api/workflow/catalog');
      catalog = available.capabilities;
      storyH3Supported = available.story_h3 === true;
      for (const [kind, spec] of Object.entries(catalog)) PALETTE.add(new Option(spec.label, kind));
    }
    render();
    TITLE.disabled = false;
    await Promise.all([reloadTemplates(), loadQueue()]);
  } catch (error) {
    TITLE.disabled = false;
    NOTICE.textContent = error.message;
  }
}

OPEN.addEventListener('click', openWorkflow);

export function openQueue(operationId) {
  void openWorkflow();
  const field = QUEUE_LOOKUP.elements.namedItem('operation_id');
  if (operationId) {
    field.value = operationId;
    QUEUE_LOOKUP.requestSubmit();
  }
  field.focus();
}
