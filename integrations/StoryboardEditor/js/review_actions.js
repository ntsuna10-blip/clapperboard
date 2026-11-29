const API = '/storyboard_editor';

export function cellUrl(review, cell) {
  return `${API}/cell/${encodeURIComponent(review)}/${encodeURIComponent(cell)}`;
}

function postJson(payload) {
  return {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)};
}

async function fetchReview(route, options) {
  const response = await fetch(`${API}/${route}`, options);
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.error ?? `ComfyUI 回覆 ${response.status}。`);
  }
  return response;
}

function chooseFile(accept) {
  return new Promise((resolve) => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = accept;
    input.onchange = () => resolve(input.files?.[0]);
    input.oncancel = () => resolve();
    input.click();
  });
}

export function attachReviewActions(node) {
  let revision = -1;
  let loading = 0;

  function apply(state, open = false) {
    if (open && state.review_id !== node._reviewId) {
      revision = -1;
      node._reviewId = state.review_id;
      node._selectedIdx = 0;
      node._viewMode = 'grid';
    }
    if (state.review_id !== node._reviewId || state.revision < revision) return;
    revision = state.revision;
    node._gridPlusImages = state.grid_images;
    node._selectedIdx = Math.min(node._selectedIdx, Math.max(0, state.grid_images.length - 1));
    if (!state.grid_images.length) node._viewMode = 'grid';
    node._applyAutoExpand(state.grid_images.length);
    node._renderGridPreview();
  }

  async function update(route, options) {
    try {
      const response = await fetchReview(route, options);
      apply(await response.json());
    } catch (error) {
      alert(error.message);
    }
  }

  async function open(route, options, ticket) {
    try {
      const response = await fetchReview(route, options);
      const state = await response.json();
      if (ticket === loading) apply(state, true);
    } catch (error) {
      if (ticket === loading) alert(error.message);
    }
  }

  node.onExecuted = (message) => {
    const review = message?.review_id?.[0];
    if (!review) return;
    const ticket = ++loading;
    void open(`list_images?${new URLSearchParams({review_id: review})}`, undefined, ticket);
  };

  node.addWidget('button', '匯入 LS4 審片包', null, async () => {
    const ticket = ++loading;
    const file = await chooseFile('.zip');
    if (!file || ticket !== loading) return;
    await open('import_bundle', {method: 'POST', body: file}, ticket);
  });

  node.addWidget('button', '開啟本機審片', null, () => {
    const review = prompt('輸入審片 ID。可複製目前 ID 供下次開啟。', node._reviewId ?? '')?.trim();
    if (!review) return;
    const ticket = ++loading;
    void open(`list_images?${new URLSearchParams({review_id: review})}`, undefined, ticket);
  });

  node._deleteImage = (info) => {
    const review = node._reviewId;
    if (review) void update('delete_image', postJson({review_id: review, cell_id: info.cell_id}));
  };

  async function upload(info, mode) {
    const review = node._reviewId;
    if (!review) return;
    const file = await chooseFile('image/*');
    if (!file || review !== node._reviewId) return;
    const query = new URLSearchParams({review_id: review, mode, target: info.cell_id});
    await update(`upload_image?${query}`, {method: 'POST', body: file});
  }

  node._replaceImage = (info) => upload(info, 'replace');
  node._insertImage = (info, direction) => upload(info, direction === 'before' ? 'insert_before' : 'insert_after');

  node.addWidget('button', '清空這份分鏡', null, () => {
    const review = node._reviewId;
    if (review && confirm('確定清空這份分鏡審片？')) {
      void update('clear_all', postJson({review_id: review, revision}));
    }
  });

  node.addWidget('button', '下載分鏡圖', null, async () => {
    const review = node._reviewId;
    if (!review) return;
    const prefix = node.widgets?.find((widget) => widget.name === 'filename_prefix')?.value;
    const cfg = node._getGridConfig();
    try {
      const response = await fetchReview('save_grid', postJson({
        review_id: review,
        filename_prefix: prefix,
        params: {columns: cfg.cols, border_width: cfg.borderWidth, border_color: cfg.color,
          cell_size: cfg.cellSize, center_crop: cfg.centerCrop, show_label: cfg.showLabel},
      }));
      const encodedName = response.headers.get('Content-Disposition')?.split("filename*=UTF-8''")[1];
      const download = document.createElement('a');
      download.download = encodedName ? decodeURIComponent(encodedName) : 'storyboard.png';
      const url = URL.createObjectURL(await response.blob());
      download.href = url;
      download.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      alert(error.message);
    }
  });
}
