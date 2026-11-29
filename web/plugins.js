// 插件中心：資料型與執行型插件的安裝、設定、啟停、回滾與移除。
// 只呼叫核心 API；插件程式碼不在核心執行。
import { initI18n, t } from './locales/index.js';

const PLUGINS_API = '/api/plugins';
const ACTION_API = '/api/plugins/action';
// 設定表單的已知 schema key 對應到 i18n 鍵；未知 key 一律回退原始 key。
const SETTING_LABEL_KEYS = Object.freeze({
  quality: 'plugin.setting.quality',
  engine_path: 'plugin.setting.engine_path',
  model_path: 'plugin.setting.model_path',
  root_path: 'plugin.setting.root_path',
  python_path: 'plugin.setting.python_path',
  claude_path: 'plugin.setting.claude_path',
  agy_path: 'plugin.setting.agy_path',
  codex_path: 'plugin.setting.codex_path',
  timeout_s: 'plugin.setting.timeout_s',
  max_stdout_chars: 'plugin.setting.max_stdout_chars',
  language: 'plugin.setting.language',
  n_ctx: 'plugin.setting.n_ctx',
  n_gpu_layers: 'plugin.setting.n_gpu_layers',
  threads: 'plugin.setting.threads',
  port: 'plugin.setting.port',
  idle_seconds: 'plugin.setting.idle_seconds',
  engine: 'plugin.setting.engine',
  resolution: 'plugin.setting.resolution',
  samples: 'plugin.setting.samples',
  model: 'plugin.setting.model',
  style: 'plugin.setting.style',
  host: 'plugin.setting.host',
  startup_timeout_s: 'plugin.setting.startup_timeout_s',
  fps: 'plugin.setting.fps',
  shots: 'plugin.setting.shots',
  device: 'plugin.setting.device',
  timesteps: 'plugin.setting.timesteps',
  steps: 'plugin.setting.steps',
  seed: 'plugin.setting.seed',
  cfg: 'plugin.setting.cfg',
});

function settingLabel(key) {
  const catalogKey = SETTING_LABEL_KEYS[key];
  if (!catalogKey) return key;
  const label = t(catalogKey);
  return label && label !== catalogKey ? label : key;
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') node.className = value;
    else node.setAttribute(key, String(value));
  }
  node.append(...children.flat().filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

async function request(path, options = {}) {
  const response = await fetch(path, {
    headers: { Accept: 'application/json', ...(options.body ? { 'Content-Type': 'application/json' } : {}) },
    ...options,
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.message || ('HTTP ' + response.status));
  return payload;
}

// Inline, non-blocking status line; replaces blocking alerts in the plugin centre.
function report(node, message) {
  const status = node?.closest('.plugin-card, .pane-content')?.querySelector(':scope > .feedback');
  if (status) status.textContent = message;
}

function settingId(plugin, key) {
  return 'plugin-setting-' + plugin.id + '-' + key;
}

function field(key, schema, value, plugin) {
  const id = settingId(plugin, key);
  let input;
  if (schema.enum) {
    input = el('select', { id });
    for (const option of schema.enum) {
      input.append(el('option', { value: option, selected: value === option }, String(option)));
    }
  } else if (schema.type === 'boolean') {
    input = el('input', { id, type: 'checkbox', checked: value === true });
  } else if (schema.type === 'integer' || schema.type === 'number') {
    input = el('input', { id, type: 'number', step: schema.type === 'integer' ? '1' : 'any', value: value === undefined ? '' : value });
  } else {
    input = el('input', { id, type: 'text', value: value === undefined ? '' : value });
  }
  const locked = (plugin.locked_settings || []).includes(key);
  if (locked) {
    if (input.tagName === 'SELECT' || input.type === 'checkbox') input.disabled = true;
    else input.readOnly = true;
  }
  const toggle = el('input', { type: 'checkbox', checked: locked, 'data-setting-lock': key });
  toggle.addEventListener('change', async () => {
    const locks = new Set(plugin.locked_settings || []);
    if (toggle.checked) locks.add(key); else locks.delete(key);
    try {
      await request(ACTION_API, { method: 'POST', body: { action: 'control', id: plugin.id, locked_settings: [...locks] } });
      await refresh();
    } catch (error) {
      toggle.checked = !toggle.checked;
      report(toggle, '操作未完成：' + error.message);
    }
  });
  return el('div', { class: 'plugin-field' }, el('label', {}, settingLabel(key), input),
    el('label', { class: 'check-line' }, toggle, '鎖定此設定'), locked ? el('span', { class: 'hint' }, '已鎖定，請先解除鎖定。') : null);
}

function settingsForm(plugin) {
  const schema = plugin.settings_schema || {};
  const properties = schema.properties || {};
  const names = Object.keys(properties);
  if (!names.length) return null;
  const form = el('form', { class: 'plugin-settings' }, names.map((name) => field(name, properties[name] || {}, (plugin.settings || {})[name], plugin)));
  form.append(el('button', { type: 'submit', class: 'quiet' }, '儲存設定'));
  const details = el('details', { class: 'plugin-settings-panel', 'data-plugin-settings': plugin.id },
    el('summary', {}, settingsSummary(names.length)), form);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const values = {};
    for (const name of names) {
      if ((plugin.locked_settings || []).includes(name)) {
        // Locked keys keep their stored value; configure replaces the whole settings object.
        if (Object.hasOwn(plugin.settings || {}, name)) values[name] = plugin.settings[name];
        continue;
      }
      const input = form.querySelector('#' + CSS.escape(settingId(plugin, name)));
      const kind = (properties[name] || {}).type;
      if (kind === 'boolean') values[name] = input.checked;
      else if (kind === 'integer') values[name] = Number.parseInt(input.value || '0', 10);
      else if (kind === 'number') values[name] = Number.parseFloat(input.value || '0');
      else values[name] = input.value;
    }
    try {
      await request(ACTION_API, { method: 'POST', body: { action: 'configure', id: plugin.id, values } });
      await refresh();
    } catch (error) {
      report(form, '設定未儲存：' + error.message);
    }
  });
  return details;
}

function controlRow(plugin) {
  const lock = el('input', { id: 'plugin-lock-' + plugin.id, type: 'checkbox', checked: plugin.locked === true });
  const priority = el('input', { id: 'plugin-priority-' + plugin.id, type: 'number', min: '0', max: '1000', step: '10', value: plugin.priority || 0 });
  const mode = el('select', { id: 'plugin-mode-' + plugin.id },
    el('option', { value: 'auto', selected: (plugin.mode || 'auto') === 'auto' }, '自主模式'),
    el('option', { value: 'manual', selected: plugin.mode === 'manual' }, '手動模式'));
  const apply = async () => {
    try {
      await request(ACTION_API, { method: 'POST', body: { action: 'control', id: plugin.id,
        locked: lock.checked, priority: Number.parseInt(priority.value || '0', 10), mode: mode.value } });
      await refresh();
    } catch (error) {
      report(lock, '操作未完成：' + error.message);
    }
  };
  lock.addEventListener('change', apply);
  priority.addEventListener('change', apply);
  mode.addEventListener('change', apply);
  return el('div', { class: 'plugin-controls' },
    el('label', { class: 'check-line' }, lock, '鎖定版本'),
    el('label', {}, '優先順序', priority),
    el('label', {}, '模式', mode));
}

function pluginCard(plugin) {
  const actions = el('div', { class: 'plugin-actions' },
    el('button', { type: 'button', class: 'quiet', 'data-action': plugin.enabled ? 'disable' : 'enable' },
      plugin.enabled ? '停用' : '啟用'),
    plugin.previous ? el('button', { type: 'button', class: 'quiet', 'data-action': 'rollback' }, '回滾') : null,
    el('button', { type: 'button', class: 'quiet', 'data-action': 'remove' }, '移除'),
  );
  actions.addEventListener('click', async (event) => {
    const button = event.target.closest('button[data-action]');
    if (!button) return;
    try {
      await request(ACTION_API, { method: 'POST', body: { action: button.dataset.action, id: plugin.id } });
      await refresh();
    } catch (error) {
      report(button, '操作未完成：' + error.message);
    }
  });
  return el('li', { class: 'plugin-card', 'data-plugin': plugin.id },
    el('header', {},
      el('h4', {}, plugin.name || plugin.id),
      el('span', { class: 'plugin-version' }, 'v' + plugin.version),
      el('span', { class: 'plugin-state' }, plugin.enabled ? '已啟用' : '已停用')),
    el('p', { class: 'hint' }, (plugin.kind || 'plugin') + ' · ' + (plugin.license || 'unknown') + ' · ' + (plugin.author || 'unknown')),
    plugin.capabilities && plugin.capabilities.length ? el('p', { class: 'hint' }, plugin.capabilities.join('、')) : null,
    controlRow(plugin),
    settingsForm(plugin),
    actions,
    el('p', { class: 'feedback', role: 'status' }));
}

let dialog = null;
let list = null;
let indexList = null;
let resourcesList = null;
let resourcesPanel = null;

function ensureDialog() {
  if (dialog) return dialog;
  list = el('ul', { class: 'plugin-list', 'aria-live': 'polite' });
  const pathInput = el('input', { id: 'plugin-source', type: 'text', placeholder: '插件資料夾或 ZIP 的完整本機路徑', autocomplete: 'off' });
  const form = el('form', { class: 'plugin-install' },
    el('label', { for: 'plugin-source' }, '安裝來源'), pathInput,
    el('button', { type: 'submit' }, '安裝'));
  const fileInput = el('input', { id: 'plugin-file', type: 'file', accept: '.zip' });
  const drop = el('label', { class: 'plugin-drop', for: 'plugin-file' }, '拖放或選擇 ZIP 安裝', fileInput);
  const handleFile = async (file) => {
    if (!file) return;
    try {
      await uploadZip(file);
      await refresh();
    } catch (error) {
      report(drop, '安裝未完成：' + error.message);
    }
  };
  fileInput.addEventListener('change', () => { void handleFile(fileInput.files[0]); });
  drop.addEventListener('dragover', (event) => { event.preventDefault(); drop.classList.add('active'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('active'));
  drop.addEventListener('drop', async (event) => {
    event.preventDefault();
    drop.classList.remove('active');
    await handleFile(event.dataTransfer.files[0]);
  });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const source = pathInput.value.trim();
    if (!source) return;
    try {
      await request(ACTION_API, { method: 'POST', body: { action: 'install', source } });
      pathInput.value = '';
      await refresh();
    } catch (error) {
      report(form, '安裝未完成：' + error.message);
    }
  });
  indexList = el('ul', { class: 'plugin-index', 'aria-live': 'polite' });
  const installAll = el('button', { type: 'button', class: 'quiet plugin-index-all', hidden: true }, '全部安裝');
  installAll.addEventListener('click', async () => {
    try {
      const payload = await request(PLUGINS_API + '/index');
      const ids = (payload.entries || []).map((entry) => entry.id);
      if (ids.length) await request('/api/plugins/deploy', { method: 'POST', body: { ids } });
      await refresh();
    } catch (error) {
      report(installAll, '安裝未完成：' + error.message);
    }
  });
  resourcesList = el('ul', { class: 'resource-list', 'aria-live': 'polite' });
  dialog = el('dialog', { id: 'plugin-centre', 'aria-labelledby': 'plugin-centre-title' },
    el('header', { class: 'pane-title' },
      el('h2', { id: 'plugin-centre-title' }, '插件中心'),
      el('form', { method: 'dialog' }, el('button', { class: 'quiet', type: 'submit' }, '關閉'))),
    el('div', { class: 'pane-content' },
      el('p', { class: 'feedback', role: 'status' }),
      el('h3', {}, installedHeading()),
      list,
      el('details', { class: 'plugin-advanced' },
        el('p', { class: 'hint' }, '只接受本機路徑；安裝前會驗證 manifest、授權與來源。插件程式碼不在核心執行。'),
        form,
        drop,
        el('summary', {}, '安裝插件'),
        el('h4', {}, '可信索引'),
        indexList,
        installAll),
      resourcesPanel = el('details', { class: 'plugin-resources' },
        el('summary', {}, '共用資源'),
        resourcesList)));
  // <summary> must be the first child; it is built after the hint so catalog keys keep their order.
  const advanced = dialog.querySelector('.plugin-advanced');
  advanced.prepend(advanced.querySelector(':scope > summary'));
  resourcesPanel.addEventListener('toggle', () => {
    if (resourcesPanel.open && !resources.loaded) void refreshResources();
  });
  document.body.append(dialog);
  return dialog;
}

function indexRow(entry) {
  const button = el('button', { type: 'button', class: 'quiet' }, '從索引安裝');
  button.addEventListener('click', async () => {
    try {
      await request(ACTION_API, { method: 'POST', body: { action: 'install-index', id: entry.id } });
      await refresh();
    } catch (error) {
      report(button, '安裝未完成：' + error.message);
    }
  });
  return el('li', { class: 'plugin-index-row', 'data-index': entry.id },
    el('strong', {}, entry.name || entry.id),
    el('span', { class: 'plugin-version' }, 'v' + entry.version),
    el('span', { class: 'hint' }, entry.kind + ' · ' + entry.license),
    button);
}

async function refreshIndex() {
  try {
    const payload = await request(PLUGINS_API + '/index');
    const entries = payload.entries || [];
    dialog.querySelector('.plugin-index-all').hidden = !entries.length;
    if (!entries.length) {
      indexList.replaceChildren(el('li', { class: 'hint' }, '索引為空或未設定。'));
      return;
    }
    indexList.replaceChildren(...entries.map(indexRow));
  } catch (error) {
    dialog.querySelector('.plugin-index-all').hidden = true;
    indexList.replaceChildren(el('li', { class: 'hint' }, '無法讀取索引：' + error.message));
  }
}

async function uploadZip(file) {
  const buffer = await file.arrayBuffer();
  const response = await fetch('/api/plugins/upload', {
    method: 'POST',
    headers: { 'Content-Type': 'application/zip', Origin: window.location.origin },
    body: buffer,
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.message || ('HTTP ' + response.status));
  return payload;
}

const RESOURCE_PAGE = 20;
const resources = { entries: [], total: 0, next: 0, truncated: false, loaded: false };

function renderResources() {
  if (!resources.total) {
    resourcesList.replaceChildren(el('li', { class: 'hint' }, '尚無資源。'));
    return;
  }
  const rows = [el('li', { class: 'hint resource-count' }, '資源數', el('strong', {}, String(resources.total)))];
  rows.push(...resources.entries.map((entry) => el('li', { class: 'resource-row' },
    el('span', { class: 'resource-name' }, entry.name || entry.path),
    el('span', { class: 'hint resource-root' }, entry.kind === 'file' && entry.size != null
      ? entry.root + ' · ' + entry.size + ' B' : entry.root))));
  if (resources.next < resources.total && !resources.truncated) {
    const more = el('button', { type: 'button', class: 'quiet' }, moreResourcesLabel());
    more.addEventListener('click', () => {
      more.disabled = true;
      void loadResourcePage(resources.next).catch((error) => {
        resourcesList.replaceChildren(el('li', { class: 'hint' }, '資源掃描失敗：' + error.message));
      });
    });
    rows.push(el('li', { class: 'resource-more' }, more));
  }
  resourcesList.replaceChildren(...rows);
}

async function loadResourcePage(offset) {
  const payload = await request('/api/resources?limit=' + RESOURCE_PAGE + '&offset=' + offset);
  const entries = payload.entries || [];
  const total = Number(payload.total ?? payload.count ?? entries.length);
  const start = Number(payload.offset ?? offset);
  resources.entries = offset === 0 ? entries : [...resources.entries, ...entries];
  resources.total = total;
  resources.next = start + entries.length;
  resources.truncated = payload.truncated === true;
  resources.loaded = true;
  renderResources();
}

async function refreshResources() {
  resources.entries = [];
  resources.total = 0;
  resources.next = 0;
  resources.truncated = false;
  try {
    await loadResourcePage(0);
  } catch (error) {
    resourcesList.replaceChildren(el('li', { class: 'hint' }, '資源掃描失敗：' + error.message));
  }
}

async function refresh() {
  await refreshIndex();
  // Shared resources load only while their panel is open (lazy; 20 per page).
  if (resourcesPanel.open) await refreshResources();
  else resources.loaded = false;
  const payload = await request(PLUGINS_API);
  const plugins = payload.plugins || [];
  if (!plugins.length) {
    list.replaceChildren(el('li', { class: 'hint' }, '尚未安裝插件。'));
    return;
  }
  // Re-rendering after an action keeps each card's settings panel as the user left it.
  const open = new Set([...list.querySelectorAll('details[data-plugin-settings][open]')]
    .map((node) => node.dataset.pluginSettings));
  list.replaceChildren(...plugins.map(pluginCard));
  for (const node of list.querySelectorAll('details[data-plugin-settings]')) {
    node.open = open.has(node.dataset.pluginSettings);
  }
}

async function openCentre() {
  ensureDialog();
  await initI18n().catch(() => null);
  try {
    await refresh();
  } catch (error) {
    list.replaceChildren(el('li', { class: 'hint' }, '無法讀取插件清單：' + error.message));
  }
  if (!dialog.open) dialog.showModal();
}

function mountButton() {
  const nav = document.querySelector('.masthead-nav');
  if (!nav || document.querySelector('#open-plugin-centre')) return;
  const button = el('button', { id: 'open-plugin-centre', type: 'button' }, '插件');
  button.addEventListener('click', () => { void openCentre(); });
  nav.append(button);
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mountButton);
else mountButton();

// 共用資源索引的分頁按鈕；字串放檔尾，新增鍵不重排既有 js.plugins 鍵序。
function moreResourcesLabel() {
  return '載入更多資源';
}

function installedHeading() {
  return '已安裝插件';
}

function settingsSummary(count) {
  return `設定（${count} 項）`;
}
