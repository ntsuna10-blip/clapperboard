// Read-only episode status: every lookup is a fresh GET; no adopt, retry or dispatch controls exist here.
const FORM = document.querySelector('#queue-status-form');
const FIELD = document.querySelector('#queue-status-id');
const STATE = document.querySelector('#queue-status-state');
const MESSAGE = document.querySelector('#queue-status-message');
const SUMMARY = document.querySelector('#queue-status-summary');
const PARAM = 'queue';
const LABELS = {episode_id: '分集 ID', batch_id: '批次 ID', operation_ids: '批次成員'};
const HEADER = 'X-LS5-Data-Root';

const show = (state, message, rows = []) => {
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
};

const remember = (id) => {
  const params = new URLSearchParams(location.search);
  params.set(PARAM, id);
  history.replaceState(null, '', '?' + params + location.hash);
};

const lookup = async (id) => {
  show('查詢中', '');
  try {
    const runtime = await fetch('/api/ls5/runtime', {cache: 'no-store'});
    const root = (await runtime.json()).data_root_sha256;
    const reply = await fetch('/api/story-queue/status?operation=' + encodeURIComponent(id),
      {cache: 'no-store', headers: {[HEADER]: root}});
    const body = await reply.json();
    if (reply.status === 409 && body.reason === 'DATA_ROOT_MISMATCH') {
      show('資料根不符', '請核對拍板的資料根；未切換資料根。');
    } else if (reply.status === 422) {
      show('ID 無效', body.message);
    } else if (!reply.ok) {
      show('讀取失敗', body.message || '後端無法讀取狀態，請稍後重試。');
    } else if (body.status === 'UNKNOWN') {
      show('查無資料', '資料根內沒有這筆原操作 ID。');
    } else {
      const rows = [['操作 ID', body.operation_id], ['狀態', body.status]];
      const reason = body.message ? (body.shot ? '第 ' + body.shot + ' 鏡：' : '') + body.message : '';
      if (reason) rows.push(['阻擋原因', reason]);
      for (const [key, value] of Object.entries(body.summary)) {
        rows.push([LABELS[key] || key, Array.isArray(value) ? value.join('、') : value]);
      }
      show(body.status, reason ? '業務狀態：' + reason : '已從後端讀回。', rows);
    }
  } catch {
    show('讀取失敗', '無法連線到工作室後端。');
  }
};

FORM.addEventListener('submit', (event) => {
  event.preventDefault();
  const id = FIELD.value.trim();
  remember(id);
  void lookup(id);
});

const initial = new URLSearchParams(location.search).get(PARAM);
if (initial) {
  FIELD.value = initial;
  void lookup(initial);
}
