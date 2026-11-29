void import('/assist.js').catch(() => {
  document.querySelector('#assist-status').textContent = '製作建議需要正確的工作室版本。';
});
void import('/workflow.js').catch(() => {
  const button = document.querySelector('#open-workflow');
  if (button) button.disabled = true;
});
let getStyleDraft = () => undefined;
void import('/styles.js').then((module) => { getStyleDraft = module.getStyleDraft; }).catch(() => {
  document.querySelector('#style-message').textContent = '風格功能需要重新啟動工作室後端。';
});
void import('/services.js').catch(() => {
  const button = document.querySelector('#open-services');
  button.textContent = '服務設定需要重啟後端';
  button.disabled = true;
});

const select = (selector) => document.querySelector(selector);
const SHOT_FORM = select('#shot-form');
const SHOT_FIELDS = select('#shot-fields');
const LOOKUP_FORM = select('#lookup-form');
const OPERATION_FIELD = select('#operation-id');
const LOOKUP_BUTTON = LOOKUP_FORM.querySelector('button');
const REFERENCE_FIELD = select('#reference');
const RETRY_BUTTON = select('#retry-save');
const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;


const PAGE_PARAMS = new URLSearchParams(location.search);
let isClassicLayout = PAGE_PARAMS.get('layout') === 'classic';
const THEME_KEY = 'ls4-studio-theme';
const THEME_BUTTONS = document.querySelectorAll('[data-theme-mode]');



const applyTheme = (requestedTheme) => {
  const theme = ['light', 'dark'].includes(requestedTheme) ? requestedTheme : 'system';
  if (theme === 'system') {
    delete document.documentElement.dataset.theme;
  } else {
    document.documentElement.dataset.theme = theme;
  }
  THEME_BUTTONS.forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.themeMode === theme));
  });
};

try {
  applyTheme(localStorage.getItem(THEME_KEY));
} catch {
  applyTheme('system');
}

THEME_BUTTONS.forEach((button) => {
  button.addEventListener('click', () => {
    applyTheme(button.dataset.themeMode);
    try {
      localStorage.setItem(THEME_KEY, button.dataset.themeMode);
    } catch {
      // The current page still honors the preference if browser storage is unavailable.
    }
  });
});

const PLAN_DIALOG = select('#plan-dialog');
const hasPrintableText = (value) => /[\p{L}\p{M}\p{N}\p{P}\p{S}]/u.test(value);

select('#open-plan').addEventListener('click', () => {
  const inputs = ['#story', '#shot', '#prompt'].map((id) => hasPrintableText(select(id).value));
  const language = select('#language').value.trim();
  const aspect = select('#aspect').value;
  const hasVersion = Boolean(aspect) && hasPrintableText(language);
  select('#plan-inputs').textContent = inputs.filter(Boolean).length + ' / 3';
  select('#plan-image').textContent = REFERENCE_FIELD.files.length ? '已選' : '未選';
  select('#plan-version').textContent = hasVersion ? language + ' · ' + aspect : '待選';
  select('#plan-story-state').textContent = inputs[0] && inputs[1] ? '已填寫' : '待填寫';
  select('#plan-prompt-state').textContent = inputs[2] ? '已填寫' : '待填寫';
  select('#plan-save-state').textContent = inputs.every(Boolean) && hasVersion ? '欄位已齊' : '待補欄位';
  PLAN_DIALOG.showModal();
});

let previewUrl;
let pendingSave;
let isBusy = false;

const showFeedback = (selector, message) => {
  const element = select(selector);
  element.textContent = message;
  element.hidden = !message;
};

const clearPreview = () => {
  if (previewUrl) URL.revokeObjectURL(previewUrl);
  previewUrl = null;
  select('#selected-image').removeAttribute('src');
  select('#upload-preview').hidden = true;
};

REFERENCE_FIELD.addEventListener('change', () => {
  clearPreview();
  showFeedback('#image-feedback', '');
  const file = REFERENCE_FIELD.files[0];
  if (!file) return;
  if (file.size > MAX_IMAGE_BYTES || file.size === 0) {
    REFERENCE_FIELD.value = '';
    showFeedback('#image-feedback', '請選擇小於等於 5 MiB 的圖片。');
    return;
  }
  previewUrl = URL.createObjectURL(file);
  select('#selected-image').src = previewUrl;
  select('#image-name').textContent = file.name;
  select('#upload-preview').hidden = false;
});

select('#selected-image').addEventListener('error', () => {
  REFERENCE_FIELD.value = '';
  clearPreview();
  showFeedback('#image-feedback', '無法預覽這張圖片，請改選 PNG 或 JPEG。');
});

select('#remove-image').addEventListener('click', () => {
  REFERENCE_FIELD.value = '';
  clearPreview();
  showFeedback('#image-feedback', '已移除本次參考圖。');
  REFERENCE_FIELD.focus();
});

const readImage = (file) => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(reader.result.slice(reader.result.indexOf(',') + 1));
  reader.onerror = () => reject(reader.error);
  reader.readAsDataURL(file);
});
let getPromptAdoption = () => undefined;
void import('/prompt-format.js').then(({ bindPromptFormat }) => {
  getPromptAdoption = bindPromptFormat(readImage);
  select('#prompt-format-panel').hidden = false;
}).catch(() => {
  // The single-shot form remains available with older local servers.
});

const workspacePath = (id, useClassicLayout) => {
  const params = new URLSearchParams();
  if (id) params.set('operation', id);
  if (useClassicLayout) params.set('layout', 'classic');
  else if (!id) params.set('layout', 'studio');
  return '/?' + params + (!id && !useClassicLayout ? '#workspace-title' : '');
};
const receiptPath = (id) => workspacePath(id, isClassicLayout);
const LAYOUT_SWITCH = select('#layout-switch');
const applyLayout = (operation) => {
  document.documentElement.dataset.layout = isClassicLayout ? 'classic' : 'studio';
  LAYOUT_SWITCH.textContent = isClassicLayout ? '開啟新版工作室' : '切回精簡版';
  LAYOUT_SWITCH.href = workspacePath(operation, !isClassicLayout);
};

applyLayout(PAGE_PARAMS.get('operation'));
LAYOUT_SWITCH.addEventListener('click', (event) => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const operation = new URLSearchParams(location.search).get('operation');
  isClassicLayout = !isClassicLayout;
  applyLayout(operation);
  history.replaceState(null, '', receiptPath(operation));
});
const apiPath = (id) => '/api/operations/' + encodeURIComponent(id);

const rememberOperation = (id) => {
  OPERATION_FIELD.value = id;
  LAYOUT_SWITCH.href = workspacePath(id, !isClassicLayout);
  history.replaceState(null, '', receiptPath(id));
};

const renderReceipt = (receipt) => {
  const snapshot = receipt.snapshot;
  const image = select('#saved-image');
  image.removeAttribute('src');
  select('#saved-reference').hidden = true;
  select('#receipt').hidden = !snapshot;
  select('#output-state').textContent = ({
    BLOCKED: '已保存 · 等待工作流',
    UNKNOWN: '尚未查到收據',
    CHECKING: '查詢中',
    NOT_SAVED: '本次未保存',
  })[receipt.status] ?? '無法確認輸出';
  showFeedback('#output-message', receipt.message);

  if (!snapshot) return;
  select('#saved-operation').textContent = receipt.operation_id;
  select('#saved-story').textContent = snapshot.story;
  select('#saved-shot').textContent = snapshot.shot;
  select('#saved-prompt').textContent = snapshot.prompt ?? '這筆收據沒有提示詞';
  const format = snapshot.prompt_format;
  select('#saved-prompt-format-label').hidden = !format;
  const formatText = select('#saved-prompt-format');
  formatText.hidden = !format;
  if (format) formatText.textContent = [format.format_id, format.model, format.workflow,
    ...format.references.map(({ slot, sha256 }) => `${slot ?? '首圖'} ${sha256.slice(0, 12)}`)].join(' · ');
  select('#saved-style').textContent = snapshot.style ?
    [snapshot.style.medium, snapshot.style.genre, snapshot.style.mood].join(' · ') : '未選';
  select('#saved-variant').textContent = snapshot.variant.language + ' · ' + snapshot.variant.aspect_ratio;
  select('#receipt-link').href = receiptPath(receipt.operation_id);
  const reference = snapshot.reference_image;
  if (reference) {
    image.src = apiPath(receipt.operation_id) + '/reference';
    select('#saved-image-caption').textContent =
      '已保存的參考圖 · ' + reference.width + ' × ' + reference.height;
    select('#saved-reference').hidden = false;
  }
};

select('#saved-image').addEventListener('error', () => {
  select('#saved-image-caption').textContent = '暫時無法載入已保存的參考圖。請重新查詢。';
});

const setBusy = (busy) => {
  isBusy = busy;
  SHOT_FIELDS.disabled = busy || Boolean(pendingSave);
  LOOKUP_BUTTON.disabled = busy;
  OPERATION_FIELD.readOnly = busy || Boolean(pendingSave);
  if (busy) RETRY_BUTTON.hidden = true;
};

const lookupReceipt = async (id) => {
  if (isBusy || (pendingSave && pendingSave.operation_id !== id)) return;
  if (!UUID_V4.test(id)) {
    showFeedback('#output-message', '請輸入完整的原操作 ID。');
    return;
  }
  setBusy(true);
  rememberOperation(id);
  renderReceipt({ status: 'CHECKING', message: '正在查詢這筆操作。' });
  try {
    const response = await fetch(apiPath(id), { signal: AbortSignal.timeout(15000) });
    const result = await response.json();
    if (!response.ok) throw new Error(result.message);
    renderReceipt(result);
    if (pendingSave?.operation_id === id) {
      if (result.status === 'UNKNOWN') {
        RETRY_BUTTON.hidden = false;
      } else {
        pendingSave = null;
        showFeedback('#save-feedback', '已查回原收據。');
      }
    }
  } catch {
    renderReceipt({ message: '暫時無法查詢。請保留原操作 ID 再查一次。' });
  } finally {
    setBusy(false);
  }
};

const saveReceipt = async () => {
  const payload = pendingSave;
  setBusy(true);
  rememberOperation(payload.operation_id);
  showFeedback('#save-feedback', '正在保存快照…');
  renderReceipt({ status: 'CHECKING', message: '正在確認本次保存。' });
  try {
    const response = await fetch('/api/operations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(15000),
    });
    const result = await response.json();
    if (response.ok && result.operation_id === payload.operation_id && result.snapshot) {
      pendingSave = null;
      renderReceipt(result);
      showFeedback('#save-feedback', '已保存。可用原操作 ID 查回快照。');
    } else if (response.status === 409) {
      showFeedback('#save-feedback', result.message);
      setBusy(false);
      await lookupReceipt(payload.operation_id);
    } else if ([400, 403, 404, 413, 415, 422].includes(response.status)) {
      pendingSave = null;
      renderReceipt({ status: 'NOT_SAVED', message: result.message });
      showFeedback('#save-feedback', result.message);
    } else {
      throw new Error(result.message);
    }
  } catch {
    renderReceipt({ message: '本次保存結果待確認。請查詢原操作 ID。' });
    showFeedback('#save-feedback', '尚未確認是否保存。請先用原操作 ID 查詢，再重試原保存。');
  } finally {
    setBusy(false);
  }
};

SHOT_FORM.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (isBusy || pendingSave) return;
  const fields = new FormData(SHOT_FORM);
  const file = REFERENCE_FIELD.files[0];
  let promptAdoption;
  try {
    promptAdoption = getPromptAdoption();
  } catch (error) {
    showFeedback('#save-feedback', error.message);
    return;
  }
  setBusy(true);
  try {
    pendingSave = {
      operation_id: crypto.randomUUID(),
      snapshot: {
        story: fields.get('story'),
        shot: fields.get('shot'),
        prompt: fields.get('prompt'),
        variant: { language: fields.get('language'), aspect_ratio: fields.get('aspect') },
        style: getStyleDraft(),
      },
      reference_image: file ? await readImage(file) : null,
      prompt_adoption: promptAdoption,
    };
    await saveReceipt();
  } catch {
    showFeedback('#save-feedback', '無法讀取參考圖。請重新選取檔案。');
    setBusy(false);
  }
});

RETRY_BUTTON.addEventListener('click', () => {
  if (pendingSave && !isBusy) void saveReceipt();
});

LOOKUP_FORM.addEventListener('submit', (event) => {
  event.preventDefault();
  void lookupReceipt(OPERATION_FIELD.value.trim().toLowerCase());
});

const INITIAL_OPERATION = PAGE_PARAMS.get('operation');
if (INITIAL_OPERATION) {
  OPERATION_FIELD.value = INITIAL_OPERATION;
  void lookupReceipt(INITIAL_OPERATION.toLowerCase());
}
