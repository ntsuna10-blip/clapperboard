const DIALOG = document.querySelector('#services-dialog');
const FORM = DIALOG.querySelector('#services-form');
const FIELDS = FORM.querySelector('#service-fields');
const RELOAD = FORM.querySelector('#service-reload');
const FEEDBACK = FORM.querySelector('#service-feedback');
const ROWS = [...FORM.querySelectorAll('[data-provider]')];
const GEMINI_CONFIRM = FORM.querySelector('#gemini-paid-confirmation');
let geminiEnabled = false;
let geminiHasKey = false;
let revision;
let isLoading = false;

const clearKeys = () => {
  GEMINI_CONFIRM.checked = false;
  for (const row of ROWS) {
    const keyInput = row.querySelector('[data-service-key]');
    const clearInput = row.querySelector('[data-service-clear]');
    if (keyInput) keyInput.value = '';
    if (clearInput) clearInput.checked = false;
  }
};

const showSettings = (settings) => {
  revision = settings.revision;
  geminiEnabled = !!settings.providers.gemini?.enabled;
  geminiHasKey = !!settings.providers.gemini?.key_configured;
  for (const row of ROWS) {
    const config = settings.providers[row.dataset.provider];
    row.hidden = !config;
    row.querySelector('[data-service-cost]').disabled = !config;
    if (!config) continue;
    row.querySelector('[data-service-enabled]').checked = config.enabled;
    const cost = row.querySelector('[data-service-cost]');
    cost.value = config.unit === 'POINTS' ? config.max_cost : (config.max_cost / 100).toFixed(2);
    const status = row.querySelector('[data-service-status]');
    status.textContent =
      (config.key_configured ? 'API Key 已保存' : '尚未設定 API Key') +
      (config.execution_available ? ' · 已接入執行' : ' · 執行尚未接入');
    status.dataset.state = config.key_configured && config.execution_available ? 'ready' : 'pending';
    updateCostNote(row);
  }
};

// An enabled route with a cap of 0 blocks every paid request; say so instead of showing a bare 0.
const updateCostNote = (row) => {
  const note = row.querySelector('[data-service-cost-note]');
  const zero = row.querySelector('[data-service-enabled]').checked &&
    row.querySelector('[data-service-cost]').valueAsNumber === 0;
  note.hidden = !zero;
  note.textContent = zero ? zeroCostNote() : '';
};
for (const row of ROWS) {
  row.addEventListener('input', () => updateCostNote(row));
  row.addEventListener('change', () => updateCostNote(row));
}

const setLoading = (loading) => {
  isLoading = loading;
  FIELDS.disabled = loading || revision === undefined;
  RELOAD.disabled = loading;
};

const loadSettings = async () => {
  if (isLoading) return;
  revision = undefined;
  clearKeys();
  setLoading(true);
  FEEDBACK.textContent = '讀取服務設定…';
  try {
    const response = await fetch('/api/provider-settings', { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error();
    showSettings(await response.json());
    FEEDBACK.textContent = '';
  } catch {
    FEEDBACK.textContent = '無法讀取設定，請重載後再試。';
  } finally {
    setLoading(false);
  }
};

document.querySelector('#open-services').addEventListener('click', () => {
  DIALOG.showModal();
  void loadSettings();
});
DIALOG.addEventListener('close', clearKeys);
RELOAD.addEventListener('click', () => { void loadSettings(); });

FORM.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (isLoading || revision === undefined) return;
  const providers = {};
  for (const row of ROWS) {
    if (row.hidden) continue;
    const id = row.dataset.provider;
    const cost = row.querySelector('[data-service-cost]').valueAsNumber;
    const keyInput = row.querySelector('[data-service-key]');
    const clearInput = row.querySelector('[data-service-clear]');
    const key = keyInput ? keyInput.value.trim() : '';
    const clearKey = clearInput ? clearInput.checked : false;
    if (key && clearKey) {
      FEEDBACK.textContent = '請擇一輸入新 Key 或移除已存 Key。';
      return;
    }
    const enabled = row.querySelector('[data-service-enabled]').checked;
    if (id === 'gemini' && enabled && !clearKey &&
        ((!key && !geminiHasKey) || ((key || !geminiEnabled) && !GEMINI_CONFIRM.checked))) {
      FEEDBACK.textContent = '請輸入 Gemini API Key，並確認 Google AI Studio 專案已啟用付費計費。';
      return;
    }
    providers[id] = {
      enabled,
      max_cost: Math.round(cost * (id === 'comfy' ? 1 : 100)),
      clear_key: clearKey,
      api_key: key || undefined,
      paid_project_confirmed: id === 'gemini' && GEMINI_CONFIRM.checked ? true : undefined,
    };
  }
  const body = JSON.stringify({ revision, providers });
  clearKeys();
  setLoading(true);
  try {
    const response = await fetch('/api/provider-settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body, signal: AbortSignal.timeout(10000),
    });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 409 || response.status >= 500) revision = undefined;
      FEEDBACK.textContent = result.message;
      return;
    }
    showSettings(result);
    FEEDBACK.textContent = '已保存服務偏好與上限。';
  } catch {
    revision = undefined;
    FEEDBACK.textContent = '保存結果待確認。請重載設定核對。';
  } finally {
    setLoading(false);
  }
});

// 字串放檔尾，新增鍵不重排既有 js.services 鍵序。
function zeroCostNote() {
  return '上限 0 表示不允許付費：此路線的付費請求都會被擋下。';
}
