// 產片預檢: read-only. Every run is a fresh GET that re-checks the server-bound episode; no adopt/queue/dispatch here.
const FORM = document.querySelector('#preflight-form');
const SELECT = document.querySelector('#preflight-binding');
const STATE = document.querySelector('#preflight-state');
const MESSAGE = document.querySelector('#preflight-message');
const SUMMARY = document.querySelector('#preflight-summary');
const STAGES = document.querySelector('#preflight-stages');
const HEADER = 'X-LS5-Data-Root';
const PATH = '/api/story-queue/preflight';
const LABELS = {BLOCKED: '缺件／阻擋', READY_TO_ADMIT: '可採用', ALREADY_ADMITTED: '已入列'};

const show = (state, message, rows = [], stages = []) => {
  STATE.textContent = state;
  MESSAGE.textContent = message;
  SUMMARY.replaceChildren(...rows.flatMap(([name, value]) => {
    const term = document.createElement('dt');
    const detail = document.createElement('dd');
    term.textContent = name;
    detail.textContent = value;
    return [term, detail];
  }));
  SUMMARY.hidden = rows.length === 0;
  STAGES.replaceChildren(...stages.map((stage) => {
    const item = document.createElement('li');
    item.textContent = stage.stage + '：' + stage.status + (stage.reason ? '（' + stage.reason + '）' : '');
    return item;
  }));
};

const remember = (name, value) => {
  const params = new URLSearchParams(location.search);
  for (const key of ['preflight', 'preflight_operation']) params.delete(key);
  params.set(name, value);
  history.replaceState(null, '', '?' + params + location.hash);
};

const get = async (query) => {
  const runtime = await fetch('/api/ls5/runtime', {cache: 'no-store'});
  const root = (await runtime.json()).data_root_sha256;
  const reply = await fetch(PATH + query, {cache: 'no-store', headers: {[HEADER]: root}});
  return [reply, await reply.json()];
};

const render = (body) => {
  const rows = [['分集', body.label], ['操作 ID', body.operation_id || '尚無操作 ID（缺件，無法算出）']];
  if (body.queue_status) rows.push(['佇列狀態', body.queue_status]);
  rows.push(['結果來源', '重新檢查（非歷史結果）']);
  show(LABELS[body.status] || body.status, body.next, rows, body.stages);
};

const run = async (query) => {
  show('檢查中', '');
  try {
    const [reply, body] = await get(query);
    if (reply.status === 409 && body.reason === 'DATA_ROOT_MISMATCH') show('資料根不符', '請核對拍板的資料根；未切換資料根。');
    else if (reply.status === 404) show('查無對應分集', body.message);
    else if (reply.status === 422) show('請求無效', body.message);
    else if (!reply.ok) show('讀取失敗', body.message || '後端無法完成預檢，請稍後重試。');
    else {
      render(body);
      if (body.operation_id) remember('preflight_operation', body.operation_id);
      else remember('preflight', body.binding);
    }
  } catch {
    show('讀取失敗', '無法連線到工作室後端。');
  }
};

FORM.addEventListener('submit', (event) => {
  event.preventDefault();
  void run('?binding=' + encodeURIComponent(SELECT.value));
});

const start = async () => {
  try {
    const [, body] = await get('');
    SELECT.replaceChildren(...(body.bindings || []).map((item) => new Option(item.label, item.binding)));
    if (!body.bindings?.length) show('未綁定分集', '工作室啟動時沒有綁定任何洋子分集。');
  } catch {
    show('讀取失敗', '無法連線到工作室後端。');
    return;
  }
  const params = new URLSearchParams(location.search);
  if (params.get('preflight_operation')) void run('?operation=' + encodeURIComponent(params.get('preflight_operation')));
  else if (params.get('preflight')) {
    SELECT.value = params.get('preflight');
    void run('?binding=' + encodeURIComponent(params.get('preflight')));
  }
};
void start();
