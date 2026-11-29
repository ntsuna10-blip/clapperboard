// W10 首次啟動與 W11 離線教學。只讀本機 API 與 web/tutorial/ 內的檔案。
// 顯示文字全部經 t() 取自 web/tutorial/strings.zh-Hant-TW.json；教學內文取自 tutorials.json。
const SOURCE_LOCALE = 'zh-Hant-TW';
const STRING_LOCALES = ['zh-Hant-TW', 'en', 'zh-Hans', 'pt-BR', 'ja', 'id', 'de', 'ru', 'fr', 'ko'];
const TUTORIALS_PATH = '/tutorial/tutorials.json';
const STATE_API = '/api/onboarding';
const RECOMMEND_API = '/api/onboarding/recommendation';
const CONFIRM_API = '/api/onboarding/confirm';
const PROGRESS_API = '/api/onboarding/progress';
const MODE_ORDER = ['local', 'cloud', 'hybrid'];
const DEPTH_ORDER = ['quick', 'standard', 'advanced'];
const STATUS_KEYS = {
  ready: 'onboarding.rec.status.ready',
  download_required: 'onboarding.rec.status.download_required',
  setup_required: 'onboarding.rec.status.setup_required',
  hardware_unknown: 'onboarding.rec.status.hardware_unknown',
  hardware_insufficient: 'onboarding.rec.status.hardware_insufficient',
  disk_insufficient: 'onboarding.rec.status.disk_insufficient',
};
// Adaptive-plan stage ids map to catalog labels; an unknown stage falls back to its raw id.
const STAGE_KEYS = {
  pipeline: 'onboarding.rec.stage.pipeline',
  image: 'onboarding.rec.stage.image',
  video: 'onboarding.rec.stage.video',
  voice: 'onboarding.rec.stage.voice',
  llm: 'onboarding.rec.stage.llm',
  vision: 'onboarding.rec.stage.vision',
  asr: 'onboarding.rec.stage.asr',
};
const MOCKS = {
  services: () => document.querySelector('#open-services'),
  workflow: () => document.querySelector('#open-workflow'),
  episode: () => document.querySelector('#open-episode'),
  plan: () => document.querySelector('#open-plan'),
};
const HINT_TARGETS = {
  shot_form: () => document.querySelector('#shot-form'),
  services: () => document.querySelector('#services-dialog .pane-content'),
  workflow: () => document.querySelector('#workflow-dialog .pane-content'),
  episode: () => document.querySelector('#episode-dialog .pane-content'),
  queue: () => document.querySelector('section[aria-labelledby="queue-title"]'),
};

const STRINGS = new Map();
const APP = { state: null, progress: null, suggestion: null, choice: null, mode: null, recommendation: null, confirm: null };
const TUTORIAL = { depth: 'quick', step: 0, completed: false, notice: '' };
let PANEL = null;
let STATUS = null;
let DIALOG = null;
let TUTORIAL_DATA = null;

function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key in node && typeof value !== 'string') node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

function t(key, values) {
  let text = STRINGS.get(key) ?? key;
  for (const [name, value] of Object.entries(values ?? {})) text = text.split(`{${name}}`).join(String(value));
  return text;
}

function button(label, onclick, cls = 'secondary') {
  return h('button', { type: 'button', class: cls, onclick }, label);
}

async function getJson(path) {
  const response = await fetch(path, { headers: { Accept: 'application/json' }, signal: AbortSignal.timeout(8000) });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(body.message || `HTTP ${response.status}`), { status: response.status });
  return body;
}

async function postJson(path, payload) {
  const response = await fetch(path, {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(8000),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(body.message || `HTTP ${response.status}`), { status: response.status });
  return body;
}

/* ---------- 狀態 ---------- */
function absorb(payload) {
  if (!payload || typeof payload !== 'object') return;
  if (payload.state && typeof payload.state === 'object') APP.state = payload.state;
  if (payload.suggestion && typeof payload.suggestion === 'object') APP.suggestion = payload.suggestion;
  if (payload.progress && typeof payload.progress === 'object') APP.progress = payload.progress;
}

function setStatus(message) {
  if (!STATUS) return;
  STATUS.textContent = message;
  STATUS.hidden = !message;
}

function statusLine() {
  STATUS = h('p', { id: 'onboarding-status', class: 'feedback', role: 'status', hidden: !STATUS?.textContent });
  return STATUS;
}

function rememberStatus() {
  const text = STATUS?.textContent ?? '';
  STATUS = null;
  return text;
}

function restoreStatus(text) {
  setStatus(text);
}

async function progressUpdate(action, extra = {}) {
  try {
    absorb(await postJson(PROGRESS_API, { action, ...extra }));
    return true;
  } catch {
    setStatus(t('onboarding.status.failed'));
    return false;
  }
}

/* ---------- 首次設定面板 ---------- */
function panelMount() {
  if (PANEL) return PANEL;
  PANEL = h('section', {
    id: 'onboarding-panel', class: 'onboarding-panel', 'aria-labelledby': 'onboarding-title',
    hidden: true, dataset: { state: 'hidden' },
  });
  const masthead = document.querySelector('.masthead');
  if (masthead) masthead.after(PANEL); else document.body.prepend(PANEL);
  return PANEL;
}

function renderPanel(state, title, sections) {
  panelMount();
  const previous = rememberStatus();
  PANEL.replaceChildren(
    h('div', { class: 'onboarding-panel-main' },
      h('p', { class: 'onboarding-kicker' }, t('onboarding.badge')),
      h('h2', { id: 'onboarding-title' }, title),
      ...sections),
    statusLine(),
  );
  restoreStatus(previous);
  PANEL.hidden = false;
  PANEL.dataset.state = state;
}

function hidePanel() {
  if (!PANEL) return;
  PANEL.hidden = true;
  PANEL.dataset.state = 'hidden';
}

function suggestionsLine() {
  const reasonKey = APP.suggestion?.reason_key;
  return reasonKey && STRINGS.has(reasonKey) ? h('p', { class: 'onboarding-suggest hint' }, t(reasonKey)) : null;
}

function renderWelcome() {
  renderPanel('welcome', t('onboarding.welcome.title'), [
    h('p', { class: 'onboarding-lead' }, t('onboarding.welcome.lead')),
    suggestionsLine(),
    h('div', { class: 'onboarding-actions' },
      button(t('onboarding.welcome.start'), () => { void beginFlow('tutorial'); }, 'primary'),
      button(t('onboarding.welcome.skip'), () => { void beginFlow('skip'); }),
      button(t('onboarding.welcome.later'), () => { void dismissWelcome(); }, 'quiet')),
  ]);
}

function renderMode() {
  const cards = MODE_ORDER.map((mode) => {
    const input = h('input', {
      type: 'radio', name: 'onboarding-mode', value: mode, id: `onboarding-mode-${mode}`,
      checked: APP.mode === mode || (!APP.mode && APP.state?.mode === mode),
      onchange: () => { APP.mode = mode; },
    });
    return h('label', { class: 'onboarding-mode-card', for: `onboarding-mode-${mode}` },
      input,
      h('span', { class: 'onboarding-mode-title' }, t(`onboarding.mode.${mode}`)),
      h('span', { class: 'hint' }, t(`onboarding.mode.${mode}.desc`)));
  });
  renderPanel('mode', t('onboarding.mode.title'), [
    h('p', { class: 'onboarding-lead' }, t('onboarding.mode.lead')),
    suggestionsLine(),
    h('div', { class: 'onboarding-modes', id: 'onboarding-modes', role: 'radiogroup',
               'aria-label': t('onboarding.mode.title') }, cards),
    h('div', { class: 'onboarding-actions' },
      button(t('onboarding.mode.next'), () => { void requestRecommendation(); }, 'primary'),
      button(t('onboarding.mode.back'), () => renderWelcome(), 'quiet')),
  ]);
}

function stageLabel(stage) {
  const key = STAGE_KEYS[stage];
  return key && STRINGS.has(key) ? t(key) : String(stage ?? '');
}

function noticeItem(key) {
  return h('p', { class: 'onboarding-notice' }, t(key));
}

function factRow(label, value) {
  return h('div', { class: 'onboarding-fact' }, h('dt', {}, label), h('dd', {}, value ?? t('onboarding.rec.unknown')));
}

function hardwareFacts(hardware) {
  const facts = h('dl', { class: 'onboarding-facts' });
  const mem = hardware?.ram_gib == null ? null : `${hardware.ram_gib} GB`;
  const disk = hardware?.disk_free_gib == null ? null : `${hardware.disk_free_gib} GB`;
  let gpu = hardware?.gpu ?? null;
  if (gpu && hardware?.vram_gib != null) gpu = `${gpu} · ${hardware.vram_gib} GB`;
  facts.append(
    factRow(t('onboarding.rec.ram'), mem),
    factRow(t('onboarding.rec.disk'), disk),
    factRow(t('onboarding.rec.gpu'), gpu),
  );
  return facts;
}

function engineHardware(plan) {
  const hardware = plan?.hardware;
  if (!hardware || typeof hardware !== 'object') return null;
  return {
    ram_gib: hardware.ram_gib ?? null,
    disk_free_gib: hardware.disk_free_gib ?? null,
    gpu: hardware.gpu_name ?? hardware.gpu ?? null,
    vram_gib: hardware.vram_gib ?? null,
  };
}

function catalogLine(summary) {
  return summary?.available
    ? h('p', { class: 'hint' }, `${t('onboarding.rec.catalog')}：`, t('onboarding.rec.catalog.count', summary))
    : null;
}

function recommendationBody(rec) {
  const nodes = [h('p', { class: 'onboarding-lead' }, t('onboarding.rec.lead'))];
  // The lead already promises nothing downloads before confirmation; do not repeat it as a banner.
  for (const key of rec.notice_keys ?? []) {
    if (key !== 'onboarding.notice.no_download_before_confirm') nodes.push(noticeItem(key));
  }
  const plan = rec.plan;
  if (rec.engine === 'adaptive_deploy' && plan && typeof plan === 'object') {
    const statusKey = STATUS_KEYS[plan.status];
    nodes.push(h('p', { class: 'onboarding-status-chip', 'data-status': plan.status }, statusKey ? t(statusKey) : (plan.status || t('onboarding.rec.status.unknown'))));
    // The blocking reasons and the status come from the same plan decision, so a
    // blocked status is always explained next to the hardware facts it refers to.
    const decision = plan.decision && typeof plan.decision === 'object' ? plan.decision : {};
    const blocked = ['hardware_insufficient', 'hardware_unknown', 'disk_insufficient'].includes(plan.status);
    for (const reason of Array.isArray(decision.blocking_reasons) ? decision.blocking_reasons : []) {
      if (reason) nodes.push(h('p', { class: 'onboarding-notice' }, String(reason)));
    }
    const hardware = engineHardware(plan);
    if (hardware) nodes.push(h('h3', {}, t('onboarding.rec.hardware')), hardwareFacts(hardware));
    const catalog = catalogLine(rec.catalog_summary);
    if (catalog) nodes.push(catalog);
    const assignments = Array.isArray(plan.minimal_effective_config) ? plan.minimal_effective_config : [];
    if (assignments.length) {
      const list = h('ul', { class: 'onboarding-plan' });
      for (const item of assignments) {
        const provider = item.provider === 'cloud' ? '雲端' : '本機';
        list.append(h('li', {},
          h('strong', {}, stageLabel(item.stage)),
          ` ${provider}`,
          item.reuse ? ` · ${t('onboarding.rec.reuse')}` : ''));
      }
      nodes.push(h('h3', {}, t('onboarding.rec.plan')), list);
    }
    const downloads = Array.isArray(rec.downloads_required) ? rec.downloads_required : [];
    if (downloads.length) {
      const list = h('ul', { class: 'onboarding-downloads' });
      for (const item of downloads) {
        const size = item.size_gib == null ? '' : ` · ${item.size_gib} GB`;
        list.append(h('li', {}, `${item.name ?? item.capability_id ?? ''}${size}`));
      }
      nodes.push(h('h3', {}, t('onboarding.rec.downloads')), list,
        h('p', { class: 'hint' }, t('onboarding.rec.downloads.note')),
        h('p', { class: 'hint' }, t('onboarding.rec.download_hint')));
    } else if (!blocked) {
      nodes.push(h('h3', {}, t('onboarding.rec.downloads')), h('p', { class: 'hint' }, t('onboarding.rec.downloads.empty')));
    }
    const setup = Array.isArray(plan.setup_steps) ? plan.setup_steps : [];
    if (setup.length) {
      const list = h('ul', { class: 'onboarding-setup' });
      for (const step of setup) list.append(h('li', {}, `${step.provider ?? ''}：${step.message ?? ''}`));
      nodes.push(h('h3', {}, t('onboarding.rec.setup')), list);
    }
    for (const warning of plan.warnings ?? []) nodes.push(h('p', { class: 'onboarding-notice' }, String(warning)));
  } else {
    nodes.push(noticeItem('onboarding.rec.degraded'));
    if (rec.hardware) nodes.push(h('h3', {}, t('onboarding.rec.hardware')), hardwareFacts(rec.hardware));
    const catalog = catalogLine(rec.catalog_summary);
    if (catalog) nodes.push(catalog);
    else nodes.push(h('p', { class: 'hint' }, t('onboarding.rec.catalog.missing')));
  }
  return nodes;
}

function renderRecommendation() {
  const rec = APP.recommendation;
  if (!rec) return;
  const sections = recommendationBody(rec);
  const allow = h('input', { type: 'checkbox', id: 'onboarding-allow-downloads' });
  const downloads = Array.isArray(rec.downloads_required) ? rec.downloads_required : [];
  if (downloads.length) {
    sections.push(h('label', { class: 'check-line', for: 'onboarding-allow-downloads' }, allow,
      t('onboarding.rec.allow_downloads')));
  }
  sections.push(h('div', { class: 'onboarding-actions' },
    button(t('onboarding.rec.confirm'), () => { void confirmFlow(downloads.length > 0 && allow.checked); }, 'primary'),
    button(t('onboarding.rec.edit'), () => renderMode(), 'quiet')));
  renderPanel('recommend', t('onboarding.rec.title'), sections);
}

function doneNotes(body) {
  const notes = [];
  const downloads = body.downloads ?? {};
  const downloadKeys = {
    started: 'onboarding.done.downloads_started',
    source_required: 'onboarding.done.downloads_source',
    unavailable: 'onboarding.done.downloads_unavailable',
    nothing_required: null,
    not_requested: null,
  };
  const downloadKey = downloadKeys[downloads.status];
  if (downloadKey) notes.push(t(downloadKey));
  for (const key of downloads.notice_keys ?? []) notes.push(t(key));
  const apply = body.apply ?? {};
  if (apply.status === 'applied') notes.push(t('onboarding.done.applied'));
  else if (apply.status === 'unavailable' || apply.status === 'failed') notes.push(t('onboarding.done.apply_unavailable'));
  return notes;
}

function renderDone() {
  const notes = doneNotes(APP.confirm ?? {});
  const actions = h('div', { class: 'onboarding-actions' });
  if ((APP.choice ?? APP.state?.choice) === 'tutorial') {
    actions.append(button(t('onboarding.done.tutorial'), () => { void openTutorial(); }, 'primary'));
  }
  actions.append(
    button(t('onboarding.done.services'), () => {
      const target = document.querySelector('#open-services');
      if (target) target.click();
    }),
    button(t('onboarding.done.close'), () => hidePanel(), 'quiet'));
  renderPanel('done', t('onboarding.done.title'), [
    h('p', { class: 'onboarding-lead' }, t('onboarding.done.lead')),
    ...notes.map((note) => h('p', { class: 'onboarding-notice' }, note)),
    actions,
  ]);
}

/* ---------- 互動 ---------- */
async function beginFlow(choice) {
  APP.choice = choice;
  await progressUpdate('welcome_started');
  renderMode();
}

async function dismissWelcome() {
  await progressUpdate('welcome_dismissed');
  hidePanel();
}

async function requestRecommendation() {
  const selected = document.querySelector('input[name="onboarding-mode"]:checked');
  const mode = selected?.value ?? APP.mode;
  if (!mode) {
    setStatus(t('onboarding.mode.required'));
    return;
  }
  APP.mode = mode;
  setStatus(t('onboarding.rec.loading'));
  try {
    APP.recommendation = await getJson(`${RECOMMEND_API}?mode=${encodeURIComponent(mode)}`);
    renderRecommendation();
    setStatus('');
  } catch {
    setStatus(t('onboarding.rec.failed'));
  }
}

async function confirmFlow(requestDownloads) {
  if (!APP.mode) return;
  setStatus(t('onboarding.status.saving'));
  try {
    const body = await postJson(CONFIRM_API, {
      mode: APP.mode,
      quality_need: 'standard',
      choice: APP.choice ?? 'skip',
      download_requested: Boolean(requestDownloads),
    });
    absorb(body);
    APP.confirm = body;
    renderDone();
    setStatus('');
    renderHints();
    if ((APP.choice ?? 'skip') === 'tutorial') {
      await openTutorial();
    } else {
      const services = document.querySelector('#open-services');
      if (services && !services.disabled) services.click();
    }
  } catch {
    setStatus(t('onboarding.status.failed'));
  }
}

/* ---------- 教學 ---------- */
async function loadTutorialsFile() {
  const locale = activeLocale();
  if (locale !== SOURCE_LOCALE) {
    try {
      return await getJson(`/tutorial/tutorials.${locale}.json`);
    } catch {
      /* 缺該語系內文時回來源語言，不阻擋教學 */
    }
  }
  return getJson(TUTORIALS_PATH);
}

async function ensureTutorialData() {
  if (TUTORIAL_DATA) return TUTORIAL_DATA;
  TUTORIAL_DATA = await loadTutorialsFile();
  return TUTORIAL_DATA;
}

function depthSteps(depth) {
  const steps = TUTORIAL_DATA?.depths?.[depth]?.steps;
  return Array.isArray(steps) ? steps : [];
}

function mockButton(mock) {
  if (!mock || !MOCKS[mock]) return null;
  return button(t('tutorial.mock.open'), () => {
    const target = MOCKS[mock]();
    if (!target || target.disabled) {
      TUTORIAL.notice = t('tutorial.mock.unavailable');
      renderTutorial();
      return;
    }
    if (DIALOG?.open) DIALOG.close();
    target.click();
  }, 'quiet');
}

function fillExample(fill) {
  if (!fill || typeof fill !== 'object') return null;
  return button(t('tutorial.fill'), () => {
    for (const [id, value] of Object.entries({ story: fill.story, shot: fill.shot, prompt: fill.prompt })) {
      const field = document.querySelector(`#${id}`);
      if (field) field.value = value;
    }
    if (DIALOG?.open) DIALOG.close();
    const story = document.querySelector('#story');
    if (story) story.focus();
  }, 'secondary');
}

function renderStepBody(step) {
  const nodes = [];
  for (const paragraph of step.body ?? []) nodes.push(h('p', {}, paragraph));
  if (Array.isArray(step.flow) && step.flow.length) {
    nodes.push(h('h4', {}, t('tutorial.flow')));
    nodes.push(h('ol', { class: 'tutorial-flow' }, step.flow.map((item) => h('li', {}, item))));
  }
  if (step.fill) {
    nodes.push(h('h4', {}, t('tutorial.example')));
    nodes.push(h('p', { class: 'tutorial-example' }, `${step.fill.story}／${step.fill.shot}／${step.fill.prompt}`));
    const fill = fillExample(step.fill);
    if (fill) nodes.push(fill);
  }
  const mock = mockButton(step.mock);
  if (mock) nodes.push(mock);
  return nodes;
}

function currentDepth() {
  const depths = TUTORIAL_DATA?.depths ?? {};
  return depths[TUTORIAL.depth] ? TUTORIAL.depth : DEPTH_ORDER.find((depth) => depths[depth]) ?? 'quick';
}

function renderTutorial() {
  if (!DIALOG) return;
  const depth = currentDepth();
  const meta = TUTORIAL_DATA?.depths?.[depth] ?? {};
  const steps = depthSteps(depth);
  const step = steps[TUTORIAL.step] ?? null;
  const recommended = APP.suggestion?.depth === depth;
  const depthButtons = DEPTH_ORDER.map((value) => {
    const item = TUTORIAL_DATA?.depths?.[value];
    if (!item) return null;
    return h('button', {
      type: 'button', class: 'onboarding-depth', 'aria-pressed': String(value === depth),
      onclick: () => { TUTORIAL.depth = value; TUTORIAL.step = 0; TUTORIAL.completed = false; TUTORIAL.notice = ''; renderTutorial(); void progressUpdate('tutorial_open', { depth: value }); },
    }, h('strong', {}, item.title ?? value),
      value === APP.suggestion?.depth ? h('em', {}, t('tutorial.recommended')) : null,
      h('span', { class: 'hint' }, item.summary ?? ''));
  }).filter(Boolean);
  const header = h('header', { class: 'pane-title' },
    h('div', {},
      h('h2', { id: 'tutorial-title' }, t('tutorial.dialog.title')),
      h('p', { class: 'hint' }, t('tutorial.dialog.lead'))),
    h('form', { method: 'dialog' }, h('button', { class: 'quiet', type: 'submit' }, t('tutorial.close'))));
  const body = h('div', { class: 'pane-content tutorial-body' },
    h('div', { class: 'onboarding-depths', role: 'group', 'aria-label': t('tutorial.dialog.title') }, depthButtons));
  if (TUTORIAL.notice) body.append(h('p', { class: 'onboarding-notice' }, TUTORIAL.notice));
  if (!step) {
    body.append(h('p', {}, TUTORIAL.completed ? t('tutorial.completed') : t('tutorial.failed')));
  } else {
    body.append(
      h('h3', {}, step.title ?? ''),
      h('p', { class: 'hint' }, meta.summary ?? ''),
      ...renderStepBody(step));
  }
  const footer = h('footer', { class: 'tutorial-footer' });
  if (step) {
    footer.append(h('p', { class: 'hint' }, t('tutorial.step.progress', { current: TUTORIAL.step + 1, total: steps.length })));
  }
  const actions = h('div', { class: 'onboarding-actions' });
  if (TUTORIAL.completed) {
    actions.append(button(t('tutorial.step.finish'), () => DIALOG.close(), 'primary'));
  } else if (step) {
    if (TUTORIAL.step > 0) {
      actions.append(button(t('tutorial.step.prev'), () => { void goStep(-1); }, 'quiet'));
    }
    if (TUTORIAL.step < steps.length - 1) {
      actions.append(button(t('tutorial.step.next'), () => { void goStep(1); }, 'primary'));
    } else {
      actions.append(button(t('tutorial.step.finish'), () => { void finishTutorial(); }, 'primary'));
    }
  }
  actions.append(
    button(t('tutorial.skip'), () => { void skipTutorial(); }, 'quiet'),
    button(t('tutorial.reset_hints'), () => { void resetHints(); }, 'quiet'),
    button(t('tutorial.restart_setup'), () => {
      if (DIALOG?.open) DIALOG.close();
      renderWelcome();
      void progressUpdate('welcome_started');
    }, 'quiet'));
  footer.append(actions);
  DIALOG.replaceChildren(header, body, footer);
}

async function goStep(delta) {
  const steps = depthSteps(currentDepth());
  const next = TUTORIAL.step + delta;
  if (next < 0 || next >= steps.length) return;
  TUTORIAL.step = next;
  TUTORIAL.notice = '';
  renderTutorial();
  await progressUpdate('tutorial_step', { depth: currentDepth(), step: next });
}

async function finishTutorial() {
  TUTORIAL.completed = true;
  TUTORIAL.notice = t('tutorial.completed');
  renderTutorial();
  await progressUpdate('tutorial_complete', { depth: currentDepth() });
}

async function skipTutorial() {
  await progressUpdate('tutorial_skip');
  if (DIALOG?.open) DIALOG.close();
}

async function resetHints() {
  await progressUpdate('guidance_reset');
  for (const node of document.querySelectorAll('[data-onboarding-hint]')) node.remove();
  renderHints();
  TUTORIAL.notice = t('tutorial.reset_hints');
  renderTutorial();
}

function ensureDialog() {
  if (DIALOG) return DIALOG;
  DIALOG = h('dialog', { id: 'tutorial-dialog', 'aria-labelledby': 'tutorial-title' });
  document.body.append(DIALOG);
  return DIALOG;
}

async function openTutorial(options = {}) {
  ensureDialog();
  try {
    await ensureTutorialData();
  } catch {
    TUTORIAL_DATA = null;
    DIALOG.replaceChildren(
      h('header', { class: 'pane-title' }, h('h2', { id: 'tutorial-title' }, t('tutorial.dialog.title')),
        h('form', { method: 'dialog' }, h('button', { class: 'quiet', type: 'submit' }, t('tutorial.close')))),
      h('div', { class: 'pane-content' }, h('p', {}, t('tutorial.failed'))),
    );
    if (!DIALOG.open) DIALOG.showModal();
    return;
  }
  const persisted = APP.state?.tutorial ?? {};
  TUTORIAL.depth = options.depth ?? persisted.depth ?? APP.suggestion?.depth ?? 'quick';
  TUTORIAL.step = options.step ?? (Number.isInteger(persisted.step) ? persisted.step : 0);
  TUTORIAL.completed = false;
  TUTORIAL.notice = '';
  renderTutorial();
  if (!DIALOG.open) DIALOG.showModal();
  await progressUpdate('tutorial_open', { depth: currentDepth() });
}

/* ---------- 功能提示 ---------- */
function hintNode(hint) {
  const dismiss = button(t('guide.dismiss'), () => {
    node.remove();
    void progressUpdate('guidance_dismiss', { hint });
  }, 'quiet');
  const open = button(t('guide.open_tutorial'), () => { void openTutorial(); }, 'quiet');
  const node = h('p', { class: 'onboarding-hint', 'data-onboarding-hint': hint, 'aria-label': t('guide.label') },
    h('span', {}, t(`guide.${hint}`)), open, dismiss);
  return node;
}

function renderHints() {
  if (!APP.state || APP.state.confirmed_at === null) return;
  const dismissed = new Set(APP.state.guidance?.dismissed ?? []);
  for (const hint of APP.suggestion?.hints ?? []) {
    if (dismissed.has(hint) || !HINT_TARGETS[hint]) continue;
    if (document.querySelector(`[data-onboarding-hint="${hint}"]`)) continue;
    const target = HINT_TARGETS[hint]();
    if (!target) continue;
    const node = hintNode(hint);
    if (hint === 'shot_form') target.prepend(node);
    else target.before(node);
  }
}

/* ---------- 啟動 ---------- */
function mountNavButton() {
  const nav = document.querySelector('.masthead-nav');
  if (!nav || document.querySelector('#open-onboarding')) return;
  const open = h('button', { id: 'open-onboarding', type: 'button' }, t('onboarding.open'));
  open.addEventListener('click', () => { void openTutorial(); });
  nav.append(open);
}

function activeLocale() {
  const bootstrap = globalThis.__LS5_I18N__;
  const candidate = (bootstrap && bootstrap.locale) || document.documentElement.lang || SOURCE_LOCALE;
  return STRING_LOCALES.includes(candidate) ? candidate : SOURCE_LOCALE;
}

async function loadStringsFile(locale) {
  const body = await getJson(`/tutorial/strings.${locale}.json`);
  for (const [key, value] of Object.entries(body.entries ?? {})) STRINGS.set(key, String(value));
}

async function loadStrings() {
  // Source locale first so a missing translation keeps readable text instead of keys.
  await loadStringsFile(SOURCE_LOCALE);
  const locale = activeLocale();
  if (locale === SOURCE_LOCALE) return;
  try {
    await loadStringsFile(locale);
  } catch {
    /* 缺該語系字串時保留來源語言，不阻擋首次啟動 */
  }
}

async function boot() {
  try {
    await loadStrings();
  } catch {
    return;
  }
  mountNavButton();
  try {
    absorb(await getJson(STATE_API));
  } catch {
    return;
  }
  const state = APP.state ?? {};
  if (state.welcome === 'new') {
    renderWelcome();
  } else if (state.confirmed_at === null && state.welcome !== 'dismissed') {
    renderMode();
  } else {
    hidePanel();
  }
  if (state.confirmed_at !== null) renderHints();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => { void boot(); }, { once: true });
} else {
  void boot();
}
