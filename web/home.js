// LS4 首頁（方向 A：故事與續作）。
// 只讀後端：GET /api/operations?recent、/api/operations/{id}、/api/production/first-episode、
// /api/jobs、/api/jobs/{id}、/api/shot-search。不保存、不排入、不生成；保存仍由單鏡表單按鈕完成。

const PARAMS = new URLSearchParams(location.search);
const DEEP_PARAMS = ['operation', 'queue', 'preflight', 'preflight_operation'];
const STUDIO = document.querySelector('#studio-window');
const NAV = document.querySelector('.masthead-nav');
const WORKSPACE_LINK = document.querySelector('#desktop-open-workspace');
const LAST_KEY = 'ls4-home-last-operation';
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const IN_FLIGHT = new Set(['QUEUED', 'PAUSED', 'CANCELLING', 'DISPATCHING', 'RUNNING', 'UNKNOWN', 'PROVIDER_QUEUED']);
const QUEUE_LABEL = {
  QUEUED: '已排入 · 等待執行閘門', PAUSED: '已暫停', CANCELLING: '取消中', CANCELLED: '已取消',
  COMPLETED: '已完成', ARCHIVED: '已歸檔', UNKNOWN: '結果未知', FAILED: '失敗',
};

/* ---------- 小工具 ---------- */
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
const chip = (text, tone) => h('span', { class: 'home-chip', dataset: tone ? { tone } : {} }, text);
const button = (label, onclick, cls) => h('button', { type: 'button', class: cls, onclick }, label);

async function getJson(path) {
  const response = await fetch(path, { headers: { Accept: 'application/json' }, signal: AbortSignal.timeout(10000) });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(body.message || `HTTP ${response.status}`), { status: response.status });
  return body;
}

const when = (iso) => {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? '時間未知'
    : date.toLocaleString('zh-TW', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
};
const timecode = (frame, fps) => {
  const seconds = Math.floor(frame / fps);
  return `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
};
const receiptLabel = (item) => (item.reason_code === 'WORKFLOW_UNCONFIGURED' ? '已保存 · 等待工作流'
  : item.status === 'UNKNOWN' ? '查無收據' : item.status || '狀態未知');

function readLast() {
  try { return localStorage.getItem(LAST_KEY); } catch { return null; }
}
function rememberLast(id) {
  if (!UUID.test(id || '')) return;
  try { localStorage.setItem(LAST_KEY, id.toLowerCase()); } catch { /* 無儲存時只影響「繼續上次」 */ }
}

/* ---------- 版面 ---------- */
const VIEW = h('section', { id: 'home-view', 'aria-labelledby': 'home-title', hidden: true });
const HEADING = h('h1', { id: 'home-title', tabindex: '-1' }, '拍板');
const SEARCH = h('input', {
  id: 'home-search', type: 'search', autocomplete: 'off', spellcheck: 'false', maxlength: '100',
  placeholder: '故事、鏡頭文字或原操作 ID', 'aria-describedby': 'home-search-hint',
});
const RESULTS = h('div', { id: 'home-results', class: 'home-results', role: 'status', 'aria-live': 'polite' });
const RESUME = h('section', { id: 'home-resume', class: 'home-card home-resume', 'aria-labelledby': 'home-resume-title' });
const STORIES = h('section', { id: 'home-stories', class: 'home-card', 'aria-labelledby': 'home-stories-title' });
const ATTENTION = h('section', { id: 'home-attention', class: 'home-card', 'aria-labelledby': 'home-attention-title' });
const RECENT = h('section', { id: 'home-recent', class: 'home-card', 'aria-labelledby': 'home-recent-title' });
const OVERWRITE = h('dialog', { id: 'home-overwrite', 'aria-labelledby': 'home-overwrite-title' });
const NOTE = h('p', { id: 'home-loaded-note', class: 'home-loaded-note', role: 'status', hidden: true });
const HOME_LINK = h('a', { id: 'home-open', href: '/?layout=studio' }, h('span', { class: 'dock-icon', 'aria-hidden': 'true' }, '⌂'), '單鏡總覽');

function tool(label, targetSelector) {
  return button(label, () => {
    const target = document.querySelector(targetSelector);
    if (!target || target.disabled) {
      showResults([h('p', { class: 'hint' }, `「${label}」目前無法開啟；請稍後重試。`)]);
      return;
    }
    target.click();
  }, 'secondary');
}

function queueTool(label, operationId) {
  return button(label, async () => {
    try {
      const { openQueue } = await import('/workflow.js');
      openQueue(operationId);
    } catch {
      showResults([h('p', { class: 'hint' }, '製作佇列暫時無法開啟。')]);
    }
  }, 'secondary');
}

function buildView() {
  VIEW.append(
    h('div', { class: 'home-head' },
      h('div', {}, HEADING, h('p', { class: 'hint' }, '頻道 · 你的創作頻道（Your Creative Channel）'), h('p', { class: 'hint' }, '回到既有故事與鏡頭，或用原操作 ID 查回同一筆紀錄。')),
      h('form', { class: 'home-search', role: 'search', onsubmit: (event) => { event.preventDefault(); void runSearch(); } },
        h('label', { class: 'visually-hidden', for: 'home-search' }, '搜尋故事、鏡頭或原操作 ID'),
        SEARCH, h('button', { type: 'submit' }, '查詢')),
      h('p', { id: 'home-search-hint', class: 'visually-hidden' }, '輸入完整原操作 ID 可直接查收據；查不到時不會重新送出。')),
    RESULTS,
    h('nav', { class: 'home-tools', 'aria-label': '製作工具' },
      button('開新單鏡草稿', () => showStudio({ focus: '#story' }), 'secondary'),
      queueTool('製作佇列'),
      tool('編排預覽', '#open-plan')),
    h('div', { class: 'home-grid' },
      h('div', { class: 'home-col' }, RESUME, STORIES),
      h('div', { class: 'home-col' }, ATTENTION, RECENT)),
  );
  for (const [node, title] of [[RESUME, '繼續上次'], [STORIES, '所有故事'], [ATTENTION, '需要你處理'], [RECENT, '最近操作']]) {
    node.append(h('h2', { id: `${node.id}-title` }, title), h('p', { class: 'hint' }, '讀取中…'));
  }
  OVERWRITE.append(
    h('h2', { id: 'home-overwrite-title' }, '單鏡表單有未保存的內容'),
    h('p', { id: 'home-overwrite-text' }),
    h('div', { class: 'home-actions' },
      h('button', { type: 'button', value: 'replace' }, '改用這一鏡'),
      h('button', { type: 'button', value: 'keep', class: 'secondary', autofocus: true }, '保留目前草稿')),
  );
  STUDIO.before(VIEW);
  STUDIO.prepend(NOTE);
  document.body.append(OVERWRITE);
  NAV.prepend(HOME_LINK);
}

function fill(node, ...children) {
  const title = node.querySelector('h2');
  node.replaceChildren(...[title, ...children.flat()].filter((child) =>
    child instanceof Node || ['string', 'number'].includes(typeof child)));
}

/* ---------- 切換首頁與單鏡 ---------- */
function setCurrent(isHome) {
  if (isHome) {
    HOME_LINK.setAttribute('aria-current', 'page');
    WORKSPACE_LINK.removeAttribute('aria-current');
  } else {
    HOME_LINK.removeAttribute('aria-current');
    WORKSPACE_LINK.setAttribute('aria-current', 'page');
  }
}
function showHome({ focus = true } = {}) {
  VIEW.hidden = false;
  STUDIO.hidden = true;
  setCurrent(true);
  if (focus) HEADING.focus();
  void loadAll();
}
function showStudio({ focus = '#workspace-title' } = {}) {
  VIEW.hidden = true;
  STUDIO.hidden = false;
  setCurrent(false);
  let target = null;
  try { target = document.querySelector(focus); } catch { target = document.querySelector('#workspace-title'); }
  if (target) {
    if (!target.matches('input, textarea, select, button, a') && !target.hasAttribute('tabindex')) target.tabIndex = -1;
    target.focus();
  }
}

/* ---------- 把收據或首集鏡頭帶進單鏡表單 ---------- */
const FIELDS = ['story', 'shot', 'prompt', 'language'].map((id) => document.querySelector('#' + id));
const ASPECT = document.querySelector('#aspect');
const SHOT_FIELDS = document.querySelector('#shot-fields');
const REFERENCE = document.querySelector('#reference');
const hasReference = () => Boolean(REFERENCE?.files?.length);
const current = () => [...FIELDS.map((field) => field?.value ?? ''), ASPECT?.value ?? ''];
const sameDraft = (values) => current().every((value, i) => value === (values[i] ?? ''));
let lastLoaded = current();

function confirmReplace(label) {
  return new Promise((resolve) => {
    OVERWRITE.querySelector('#home-overwrite-text').textContent =
      `改用「${label}」會取代表單目前的故事、鏡頭與提示詞，並清除已選的參考圖。目前內容尚未保存。`;
    let settled = false;
    const finish = (replace) => {
      if (settled) return;
      settled = true;
      OVERWRITE.removeEventListener('click', onClick);
      OVERWRITE.removeEventListener('close', onClose);
      if (OVERWRITE.open) OVERWRITE.close();
      resolve(replace);
    };
    const onClick = (event) => {
      const choice = event.target.closest('button[value]');
      if (!choice) return;
      event.preventDefault();
      finish(choice.value === 'replace');
    };
    const onClose = () => finish(false); // Esc 或其他方式關閉時保留草稿
    OVERWRITE.addEventListener('click', onClick);
    OVERWRITE.addEventListener('close', onClose);
    OVERWRITE.showModal();
  });
}

async function loadIntoForm(values, label, note) {
  if (!SHOT_FIELDS?.disabled && (hasReference() || (!sameDraft(lastLoaded) && !sameDraft(values)))) {
    if (!(await confirmReplace(label))) {
      showStudio({ focus: '#story' });
      return false;
    }
  }
  if (SHOT_FIELDS?.disabled) {
    showResults([h('p', { class: 'hint' }, '單鏡表單正在保存或查詢，請等它完成後再開啟。')]);
    return false;
  }
  FIELDS.forEach((field, i) => {
    if (!field) return;
    field.value = values[i] ?? '';
    field.dispatchEvent(new Event('input', { bubbles: true }));
  });
  if (ASPECT) {
    ASPECT.value = values[4] ?? '';
    ASPECT.dispatchEvent(new Event('change', { bubbles: true }));
  }
  if (hasReference()) {
    // 不讓前一份草稿選的參考圖跟著保存到這一鏡；沿用 studio.js 的清除預覽流程。
    REFERENCE.value = '';
    REFERENCE.dispatchEvent(new Event('change', { bubbles: true }));
  }
  lastLoaded = current();
  NOTE.textContent = note;
  NOTE.hidden = false;
  showStudio({ focus: '#story' });
  return true;
}

async function continueOperation(id) {
  let receipt;
  try {
    receipt = await getJson(`/api/operations/${encodeURIComponent(id)}`);
  } catch (error) {
    showResults([h('p', { class: 'hint' }, `無法讀取收據 ${id}：${error.message}。請保留原 ID 稍後再查，不會重新送出。`)]);
    return;
  }
  const snapshot = receipt.snapshot;
  if (!snapshot) {
    showResults([h('p', { class: 'hint' }, receipt.message || `查無收據 ${id}，不會重新送出。`)]);
    return;
  }
  const extras = [];
  if (snapshot.reference_image) extras.push('參考圖');
  if (snapshot.style) extras.push('風格配方');
  const loaded = await loadIntoForm(
    [snapshot.story, snapshot.shot, snapshot.prompt ?? '', snapshot.variant?.language, snapshot.variant?.aspect_ratio],
    `收據 ${id.slice(0, 8)}`,
    `已載入原操作 ${id} 的內容作為草稿。原收據不會被修改；按「保存單鏡快照」會產生新的原操作 ID。`
      + (extras.length ? `${extras.join('與')}未自動帶入，原收據仍保留，需要時請重新選擇。` : ''),
  );
  if (!loaded) return;
  rememberLast(id);
  const lookup = document.querySelector('#lookup-form');
  const field = document.querySelector('#operation-id');
  if (lookup && field && !field.readOnly) {
    field.value = id;
    lookup.requestSubmit();
    // 查詢期間表單暫時停用會讓焦點掉出；完成後把焦點放回故事欄。
    const fields = document.querySelector('#shot-fields');
    for (let i = 0; i < 100 && fields?.disabled; i += 1) await new Promise((r) => setTimeout(r, 50));
    document.querySelector('#story')?.focus();
  }
}

function openEpisodeShot(plan, shot) {
  const dialogue = shot.dialogue
    .map((line) => `${plan.references[line.speaker]?.name ?? line.speaker}：${line.text}`).join('\n');
  void loadIntoForm(
    [`${plan.title}〈${plan.episode_title}〉V${plan.story_version}`,
      `第 ${shot.number} 鏡（${timecode(shot.start_frame, plan.video.fps)}–${timecode(shot.end_frame, plan.video.fps)}）\n${shot.picture}${dialogue ? '\n' + dialogue : ''}`,
      '', '繁體中文', plan.video.height > plan.video.width ? '9:16' : '16:9'],
    `首集第 ${shot.number} 鏡`,
    `已用首集第 ${shot.number} 鏡的畫面描述建立新草稿，尚未保存。首集定稿本身不會被修改；提示詞與參考圖請在此補上。`,
  );
}

/* ---------- 搜尋與原 ID 查詢 ---------- */
function showResults(children) {
  RESULTS.replaceChildren(...children);
}

function receiptRow(item) {
  return h('li', {},
    h('div', {}, h('strong', {}, item.shot_excerpt || '（無鏡頭描述）'), ' ', chip(receiptLabel(item))),
    h('small', { class: 'hint' }, `${item.story_excerpt || '（無故事）'} · ${when(item.created_at)}`),
    h('div', { class: 'home-actions' },
      button('繼續編輯', () => continueOperation(item.operation_id), 'home-link'),
      h('code', {}, item.operation_id)));
}

async function runSearch() {
  const query = SEARCH.value.trim();
  if (!query) { showResults([]); return; }
  showResults([h('p', { class: 'hint' }, '查詢中…')]);
  if (UUID.test(query)) {
    const id = query.toLowerCase();
    const [receipt, job] = await Promise.allSettled([
      getJson(`/api/operations/${id}`), getJson(`/api/jobs/${id}`)]);
    const found = [];
    if (receipt.status === 'fulfilled' && receipt.value.snapshot) {
      const snap = receipt.value.snapshot;
      found.push(h('div', { class: 'home-card' },
        h('h2', {}, '單鏡收據'),
        h('p', {}, h('strong', {}, String(snap.shot ?? '')), ' ', chip(receiptLabel(receipt.value))),
        h('p', { class: 'hint' }, `${String(snap.story ?? '').slice(0, 60)} · ${when(receipt.value.created_at)}`),
        h('div', { class: 'home-actions' },
          button('繼續編輯', () => continueOperation(id)),
          h('a', { class: 'secondary', href: `/?operation=${id}` }, '只看收據'))));
    }
    if (job.status === 'fulfilled' && job.value.status && job.value.status !== 'UNKNOWN') {
      found.push(h('div', { class: 'home-card' },
        h('h2', {}, '製作佇列操作'),
        h('p', {}, h('strong', {}, job.value.title || job.value.template_id || '佇列任務'), ' ',
          chip(QUEUE_LABEL[job.value.status] || job.value.status, IN_FLIGHT.has(job.value.status) ? 'warn' : undefined)),
        h('p', { class: 'hint' }, '這是後端回報的原任務狀態；查詢不會重新送出。'),
        h('div', { class: 'home-actions' }, queueTool('查看原流程', id))));
    }
    const failed = [receipt, job].some((r) => r.status === 'rejected' && r.reason.status !== 404);
    showResults(found.length ? found : [h('p', { class: 'hint' }, failed
      ? `暫時無法查詢 ${id}。請保留原 ID 稍後再查；不會重新送出。`
      : `單鏡收據與製作佇列中查無 ${id}。不會重新送出。故事製作、剪輯等其他紀錄請在對應工具用同一 ID 查詢。`)]);
    return;
  }
  try {
    const { operation_ids: ids } = await getJson(`/api/shot-search?q=${encodeURIComponent(query)}`);
    if (!ids.length) { showResults([h('p', { class: 'hint' }, `沒有符合「${query}」的單鏡紀錄。`)]); return; }
    const receipts = await Promise.allSettled(ids.slice(0, 10).map((id) => getJson(`/api/operations/${id}`)));
    const rows = receipts.map((r, i) => (r.status === 'fulfilled' && r.value.snapshot
      ? receiptRow({
        operation_id: ids[i], created_at: r.value.created_at, status: r.value.status, reason_code: r.value.reason_code,
        story_excerpt: String(r.value.snapshot.story ?? '').slice(0, 40),
        shot_excerpt: String(r.value.snapshot.shot ?? '').slice(0, 60),
      })
      : h('li', {}, h('code', {}, ids[i]), h('small', { class: 'hint' }, '暫時無法讀取這筆收據。'))));
    showResults([h('div', { class: 'home-card' }, h('h2', {}, `符合「${query}」的鏡頭`),
      h('ul', { class: 'home-list' }, rows),
      ids.length > 10 ? h('p', { class: 'hint' }, `另有 ${ids.length - 10} 筆，請縮小搜尋詞。`) : null)]);
  } catch (error) {
    showResults([h('p', { class: 'hint' }, error.status === 422 ? '請輸入 1 到 100 字的搜尋詞。' : `暫時無法搜尋：${error.message}`)]);
  }
}

/* ---------- 載入各區 ---------- */
let loading;
function loadAll() {
  loading ??= Promise.allSettled([
    getJson('/api/operations?recent=30'), getJson('/api/production/first-episode'), getJson('/api/jobs'),
  ]).then(render).finally(() => { loading = undefined; });
  return loading;
}

function render([recentResult, episodeResult, jobsResult]) {
  const recent = Array.isArray(recentResult.value?.operations) ? recentResult.value.operations : null;
  const plan = episodeResult.value?.plan ?? null;
  const jobs = Array.isArray(jobsResult.value?.entries) ? jobsResult.value.entries : null;
  renderResume(recent);
  renderStories(recent, plan);
  renderAttention(recent, jobs);
  renderRecent(recent);
}

function renderResume(recent) {
  const lastId = readLast();
  const item = lastId ? recent?.find((op) => op.operation_id === lastId) : recent?.[0];
  if (item) {
    fill(RESUME,
      h('div', {},
        h('p', { class: 'hint' }, `${item.operation_id === lastId ? '你上次開啟的鏡頭' : '最近保存的鏡頭'} · ${when(item.created_at)}`),
        h('h2', {}, item.shot_excerpt || '（無鏡頭描述）'),
        h('p', { class: 'hint' }, item.story_excerpt), chip(receiptLabel(item))),
      h('div', { class: 'home-actions' },
        button('繼續編輯', () => continueOperation(item.operation_id)),
        h('a', { class: 'secondary', href: `/?operation=${item.operation_id}` }, '只看收據')));
    return;
  }
  if (lastId) {
    fill(RESUME, h('div', {}, h('p', { class: 'hint' }, '上次開啟的原操作 ID'), h('code', {}, lastId)),
      h('div', { class: 'home-actions' }, button('繼續編輯', () => continueOperation(lastId)),
        h('a', { class: 'secondary', href: `/?operation=${lastId}` }, '只看收據')));
    return;
  }
  fill(RESUME,
    h('p', { class: 'hint' }, recent ? '還沒有保存的單鏡。' : '暫時無法讀取最近操作；手上有原操作 ID 時，可在上方查詢。'),
    h('div', { class: 'home-actions' }, button('開新單鏡草稿', () => showStudio({ focus: '#story' }))));
}

function renderStories(recent, plan) {
  const groups = [];
  if (plan) {
    groups.push(h('details', { class: 'home-story', open: true },
      h('summary', {}, h('strong', {}, `${plan.title}〈${plan.episode_title}〉`),
        h('span', { class: 'hint' }, `V${plan.story_version} · ${plan.shots.length} 鏡 · 首集定稿`)),
      h('ul', { class: 'home-shots', 'aria-label': `${plan.title} 鏡頭` },
        plan.shots.map((shot) => h('li', {}, h('button', {
          type: 'button', class: 'home-shot', onclick: () => openEpisodeShot(plan, shot),
          'aria-label': `首集第 ${shot.number} 鏡，${shot.picture.slice(0, 30)}，在單鏡開新草稿`,
        },
        h('small', {}, `第 ${shot.number} 鏡 · ${timecode(shot.start_frame, plan.video.fps)}`),
        h('span', {}, shot.picture.length > 34 ? shot.picture.slice(0, 34) + '…' : shot.picture),
        plan.trial_shots.includes(shot.number) ? chip('優先試作', 'trial') : null)))),
      h('div', { class: 'home-actions' }, tool('開啟首集分鏡與審片', '#open-episode'))));
  }
  const byStory = new Map();
  for (const item of recent ?? []) {
    if (!byStory.has(item.story_key)) byStory.set(item.story_key, []);
    byStory.get(item.story_key).push(item);
  }
  for (const items of byStory.values()) {
    groups.push(h('details', { class: 'home-story', open: groups.length < 2 },
      h('summary', {}, h('strong', {}, items[0].story_excerpt || '（無故事）'),
        h('span', { class: 'hint' }, `單鏡草稿 · ${items.length} 筆 · 最近 ${when(items[0].created_at)}`)),
      h('ul', { class: 'home-shots' }, items.map((item) => h('li', {}, h('button', {
        type: 'button', class: 'home-shot', onclick: () => continueOperation(item.operation_id),
      }, h('small', {}, when(item.created_at)), h('span', {}, item.shot_excerpt || '（無鏡頭描述）'), chip(receiptLabel(item))))))));
  }
  const notes = [];
  if (!recent) notes.push(h('p', { class: 'hint' }, '暫時無法讀取單鏡紀錄；可用原 ID 查詢。'));
  if (!plan) notes.push(h('p', { class: 'hint' }, '首集計畫目前無法讀取。'));
  fill(STORIES, groups, notes,
  recent && recent.length >= 30 ? h('p', { class: 'hint' }, '只列最近 30 筆單鏡；較舊的請用上方搜尋。') : null);
}

function renderAttention(recent, jobs) {
  const items = [];
  for (const job of jobs ?? []) {
    if (!IN_FLIGHT.has(job.status)) continue;
    items.push(h('li', {},
      h('div', {}, h('strong', {}, job.title || job.template_id), ' ', chip(QUEUE_LABEL[job.status] || job.status, 'warn')),
      h('small', { class: 'hint' }, `製作佇列 · ${when(job.created_at)}`),
      h('div', { class: 'home-actions' }, h('code', {}, job.operation_id),
        queueTool('查看原流程', job.operation_id))));
  }
  const waiting = (recent ?? []).filter((op) => op.reason_code === 'WORKFLOW_UNCONFIGURED').length;
  if (waiting) {
    items.push(h('li', {},
      h('div', {}, h('strong', {}, `${waiting} 筆單鏡等待工作流`), ' ', chip('已保存 · 等待工作流')),
      h('small', { class: 'hint' }, '下一步是核准工作流與模型；儲存設定不會觸發生成。'),
      h('div', { class: 'home-actions' }, tool('服務與費用', '#open-services'), tool('拼圖流程', '#open-workflow'))));
  }
  const notes = [];
  if (!jobs) notes.push(h('p', { class: 'hint' }, '製作佇列暫時無法讀取。'));
  if (!recent) notes.push(h('p', { class: 'hint' }, '暫時無法確認是否有單鏡等待工作流。'));
  fill(ATTENTION, items.length ? h('ul', { class: 'home-list' }, items) : null,
    notes.length ? notes : items.length ? null : h('p', { class: 'hint' }, '目前沒有待處理項目。'));
}

function renderRecent(recent) {
  if (!recent) { fill(RECENT, h('p', { class: 'hint' }, '暫時無法讀取最近操作；可在上方用原 ID 查詢。')); return; }
  fill(RECENT, recent.length ? h('ul', { class: 'home-list' }, recent.slice(0, 8).map(receiptRow))
    : h('p', { class: 'hint' }, '還沒有保存過單鏡。'));
}

/* ---------- 啟動 ---------- */
function start() {
  if (PARAMS.get('layout') === 'classic' || !STUDIO || !NAV || !WORKSPACE_LINK) return;
  buildView();
  HOME_LINK.addEventListener('click', (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
    event.preventDefault();
    if (location.search !== '?layout=studio' || location.hash) history.pushState(null, '', '/?layout=studio');
    showHome();
  });
  WORKSPACE_LINK.addEventListener('click', () => showStudio({ focus: '#workspace-title' }));
  document.querySelector('#desktop-minimize')?.addEventListener('click', () => showHome());
  // 單鏡查到或保存收據時，記為「上次開啟」。
  const saved = document.querySelector('#saved-operation');
  if (saved) new MutationObserver(() => rememberLast(saved.textContent.trim())).observe(saved, { childList: true, characterData: true, subtree: true });
  // 返回／前進：有原操作或單鏡錨點（#story 等）時留在單鏡，否則回首頁。
  window.addEventListener('popstate', () => {
    const toStudio = DEEP_PARAMS.some((name) => new URLSearchParams(location.search).has(name)) || (location.hash && location.hash !== '#home');
    if (toStudio) { if (STUDIO.hidden) showStudio({ focus: location.hash || '#workspace-title' }); }
    else if (VIEW.hidden) showHome({ focus: false });
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === '/' && !VIEW.hidden && !event.target.closest('input, textarea, select, [contenteditable]')
        && !document.querySelector('dialog[open]')) {
      event.preventDefault();
      SEARCH.focus();
    }
  });
  const deepLink = DEEP_PARAMS.some((name) => PARAMS.has(name)) || (location.hash && location.hash !== '#home');
  if (deepLink) showStudio({ focus: location.hash || '#workspace-title' });
  else showHome({ focus: false });
}

start();
