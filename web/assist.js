import { applyStylePreset, getStyleDraft } from '/styles.js';

const API = '/api/shot-assist';
const select = (id) => document.getElementById(id);
const TARGET = select('assist-target');
const PROVIDER = select('assist-provider');
const REVIEW = select('assist-review');
const OPERATION = select('assist-operation');
const PROVIDER_LABELS = { gemini: 'Gemini', openai: 'OpenAI', deepseek: 'DeepSeek', 'local-llama-cpp': '本機模型' };
const STATUS = select('assist-status');
const PREVIEW = select('assist-preview');
const RESULT = select('assist-result');
const RESUME = select('assist-resume');
const STORE = 'ls4-writing-operation';
let preview;
let busy = false;

const reasons = {
  LOCAL_RUNTIME_NOT_CONFIGURED: '本機模型尚未完成安全設定，目前無法使用。',
  GEMINI_DISABLED_OR_NO_KEY: '請在服務與費用啟用 Gemini 並確認已保存金鑰。',
  BILLING_REQUIRED: '供應商的 API 帳戶需啟用計費或補足餘額。',
  OPENAI_DISABLED_OR_NO_KEY: '請在服務與費用啟用 OpenAI 並確認已保存金鑰。',
  DEEPSEEK_DISABLED_OR_NO_KEY: '請先在安全憑證視窗保存 DeepSeek API Key。',
  COST_LIMIT: '本次預估費用高於設定上限。',
  KEY_UNREADABLE: '無法讀取已保存的金鑰。',
  KEY_REJECTED: '供應商拒絕這個金鑰。',
  MODEL_ACCESS_DENIED: '這個金鑰無法使用指定模型。',
  MODEL_UNAVAILABLE: '目前找不到指定模型。',
  PROVIDER_LIMIT: '供應商暫時限制請求。',
  PROVIDER_REJECTED: '供應商拒絕此請求。',
  INCOMPLETE_DRAFT: '草稿未完整生成。',
  EMPTY_OR_LONG_DRAFT: '草稿空白或超出介面可用範圍。',
};

function remember(id) {
  OPERATION.value = id;
  try { sessionStorage.setItem(STORE, id); } catch { /* The original ID remains visible. */ }
}

try {
  const prior = sessionStorage.getItem(STORE);
  if (prior) remember(prior);
} catch { /* Draft lookup in this page remains available. */ }

function show(text, message, apply) {
  RESULT.value = text;
  STATUS.textContent = message;
  preview = apply;
  PREVIEW.hidden = !apply;
}

function snapshotSettings() {
  return { story: select('story').value, shot: select('shot').value,
    language: select('language').value, aspect: select('aspect').value,
    has_reference: select('reference').files.length > 0 };
}

async function request(path, body) {
  const options = { signal: AbortSignal.timeout(body?.provider === 'local-llama-cpp' && path === API ? 4910000 : 30000) };
  if (body) Object.assign(options, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body) });
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.message ?? '無法完成這次操作。');
  return result;
}

async function run(button, work) {
  if (busy) return;
  busy = button.disabled = true;
  show('', '處理中…', null);
  try { await work(); }
  catch (error) { show('', error.message || '暫時無法取得回覆。', null); }
  finally { busy = button.disabled = false; }
}

const SETTINGS = select('assist-settings');
SETTINGS.addEventListener('click', () => run(SETTINGS, async () => {
  const before = snapshotSettings();
  const previousStyle = JSON.stringify(getStyleDraft());
  const result = await request(API + '/settings', before);
  const labels = result.preset ? `風格：${result.preset}` : '風格：保留原設定';
  show([`${result.language} · ${result.aspect_ratio} · ${labels}`, result.reason, ...result.workflow_advice].join('\n'),
    '設定建議已準備，未使用付費 API。', () => {
      if (JSON.stringify(snapshotSettings()) !== JSON.stringify(before)
          || JSON.stringify(getStyleDraft()) !== previousStyle) return false;
      if (result.preset && !applyStylePreset(result.preset)) return false;
      select('language').value = result.language;
      select('aspect').value = result.aspect_ratio;
      return true;
    });
}));

function showDraft(result, originalTarget, selectedRange) {
  if (result.status !== 'DRAFT') {
    const message = reasons[result.reason] ?? (result.status === 'NOT_FOUND' ? '查不到這筆草稿。'
      : '結果待確認，請用原操作 ID 查詢。');
    show('', message + (result.operation_id ? ` 原 ID ${result.operation_id}` : ''), null);
    return;
  }
  remember(result.operation_id);
  const field = select(result.target);
  const baseline = originalTarget;
  const provider = PROVIDER_LABELS[result.provider ?? 'openai'];
  const usage = result.usage;
  const thinking = usage?.thinking_tokens ? `（含思考 ${usage.thinking_tokens}）` : '';
  const count = usage ? ` · 輸入 ${usage.input_tokens}、輸出 ${usage.output_tokens} tokens${thinking}` : '';
  const label = `${provider} · ${result.model}${count}。原 ID ${result.operation_id}`;
  show(result.text, label, baseline === undefined ? null : () => {
    if (field.value !== baseline) return false;
    const next = selectedRange ? baseline.slice(0, selectedRange[0]) + result.text + baseline.slice(selectedRange[1]) : result.text;
    if (next.length > field.maxLength) return false;
    if (selectedRange) field.setRangeText(result.text, ...selectedRange, 'end');
    else field.value = next;
    field.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  });
}

function confirmDraft(quote, text) {
  const dollars = (cents) => `US$${(cents / 100).toFixed(2)}`;
  select('assist-review-summary').textContent =
    `${PROVIDER_LABELS[quote.provider]} · ${quote.model} · 預估 ${dollars(quote.estimated_cost_cents)} · 單次上限 ${dollars(quote.max_cost_cents)}`;
  const field = select('assist-review-text');
  field.value = text;
  REVIEW.returnValue = '';
  return new Promise((resolve) => {
    REVIEW.addEventListener('close', () => {
      field.value = '';
      resolve(REVIEW.returnValue === 'confirm');
    }, { once: true });
    REVIEW.showModal();
  });
}

const WRITE = select('assist-write');
WRITE.addEventListener('click', () => run(WRITE, async () => {
  const target = TARGET.value;
  const field = select(target);
  const before = field.value;
  const range = field.selectionStart !== field.selectionEnd ? [field.selectionStart, field.selectionEnd] : null;
  const text = (range ? before.slice(...range) : before || select('shot').value || select('story').value).trim();
  if (!text || [...text].length > 1800) {
    show('', '請輸入文字，或反白選取 1800 字以內的段落。', null);
    return;
  }
  const payload = { provider: PROVIDER.value, target, text };
  const quote = await request(API + '/quote', payload);
  if (quote.reused) {
    remember(quote.operation_id);
    showDraft(quote, before, range);
    return;
  }
  if (quote.status !== 'READY') {
    show('', reasons[quote.reason] ?? '無法取得擴寫報價。', null);
    return;
  }
  if (!await confirmDraft(quote, text)) {
    show('', '已取消擴寫。', null);
    return;
  }
  const id = crypto.randomUUID();
  remember(id);
  let result;
  try { result = await request(API, { ...payload, operation_id: id, share_text: true }); }
  catch { show('', `結果待確認。原 ID ${id}`, null); return; }
  remember(result.operation_id);
  showDraft(result, before, range);
}));

RESUME.addEventListener('click', () => run(RESUME, async () => {
  const id = OPERATION.value.trim();
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(id)) {
    show('', '請輸入有效的原操作 ID。', null);
    return;
  }
  showDraft(await request(API + '/' + encodeURIComponent(id)));
}));

select('assist-apply').addEventListener('click', () => {
  if (!preview?.()) {
    STATUS.textContent = '表單已變更或草稿超出欄位長度。請重新產生建議，或複製需要的段落。';
    return;
  }
  show('', '已套用到表單，請核對後保存。', null);
});
