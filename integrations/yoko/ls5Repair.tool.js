/*! toonflowTool:{"name":"ls5Repair","version":"0.2.1","displayName":"LS5 修復與自動交付","description":"依原審片 ID 查詢本機 LS5 的停格疑點與已確認的替換候選。","prompt":"只有使用者指定原審片 ID 才查詢。沿用原 ID，回報狀態和受影響鏡號。","readme":"","author":"LS5","github":"https://github.com/ntsuna10-blip/clapperboard","configRules":[]} */
const uuid4 = '^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$';
const matchesId = new RegExp(uuid4);
const result = (value) => ({ content: [{ type: 'text', text: JSON.stringify(value) }] });

async function finishReceipt(path, operationId, request, signal) {
  const origin = 'http://127.0.0.1:18656';
  const timeout = AbortSignal.timeout(4000);
  const options = {
    redirect: 'error',
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  };
  if (request) {
    options.method = 'POST';
    options.headers = { 'Content-Type': 'application/json', Origin: origin };
    options.body = JSON.stringify(request);
  }
  try {
    const response = await fetch(origin + path, options);
    const value = await response.json();
    return result(response.ok ? value : {
      ...value, operation_id: operationId, http_status: response.status,
    });
  } catch {
    return result({ status: 'LS5_UNAVAILABLE', operation_id: operationId });
  }
}

export default {
  validateConfig() {
    return {};
  },
  createTools({ sdk }) {
    return [sdk.defineTool({
      name: 'ls5_repair_preview',
      label: '查 LS5 單鏡修復',
      description: '讀取本機 LS5 的已驗審片疑點或原兩階段識圖決定。',
      parameters: {
        type: 'object',
        properties: {
          review_operation_id: { type: 'string', pattern: uuid4 },
          vision_operation_id: { type: 'string', pattern: uuid4 },
        },
        required: ['review_operation_id'],
        additionalProperties: false,
      },
      async execute(_toolCallId, args, signal) {
        const { review_operation_id: review, vision_operation_id: vision } = args;
        if (!matchesId.test(review) || (vision !== undefined && !matchesId.test(vision))) {
          return result({ status: 'INVALID_ID' });
        }
        const url = new URL('/api/story-reviews/' + review + '/repair', 'http://127.0.0.1:18656');
        if (vision) url.searchParams.set('vision', vision);
        const timeout = AbortSignal.timeout(4000);
        try {
          const response = await fetch(url, {
            redirect: 'error',
            signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
          });
          if (!response.ok) return result({ status: 'REVIEW_UNAVAILABLE', http_status: response.status });
          return result(await response.json());
        } catch {
          return result({ status: 'LS5_UNAVAILABLE', review_operation_id: review });
        }
      },
    }), sdk.defineTool({
      name: 'ls5_finish_approved_cut',
      label: '啟動 LS5 自動交付',
      description: '依明選的已核准選片與音軌清單啟動。操作 ID 用於重開後續查。',
      parameters: {
        type: 'object',
        properties: {
          operation_id: { type: 'string', pattern: uuid4 },
          cut_operation_id: { type: 'string', pattern: uuid4 },
          audio_dir: { type: 'string', minLength: 1, maxLength: 320 },
          audio_receipt_sha256: { type: 'string', pattern: '^[0-9a-f]{64}$' },
          checks: {
            type: 'array', minItems: 1, maxItems: 12,
            items: {
              type: 'object',
              properties: {
                frame: { type: 'integer', minimum: 0 },
                check: { type: 'string', minLength: 1, maxLength: 240 },
                expect: { enum: ['yes', 'no'] },
              },
              required: ['frame', 'check', 'expect'],
              additionalProperties: false,
            },
          },
        },
        required: ['operation_id', 'cut_operation_id', 'audio_dir', 'audio_receipt_sha256', 'checks'],
        additionalProperties: false,
      },
      async execute(_toolCallId, request, signal) {
        return finishReceipt('/api/story-finishes', request.operation_id, request, signal);
      },
    }), sdk.defineTool({
      name: 'ls5_finish_status',
      label: '查 LS5 交付進度',
      description: '以交付原操作 ID 查詢同一筆進度與產物雜湊。',
      parameters: {
        type: 'object', required: ['operation_id'], additionalProperties: false,
        properties: { operation_id: { type: 'string', pattern: uuid4 } },
      },
      async execute(_toolCallId, { operation_id: id }, signal) {
        if (!matchesId.test(id)) return result({ status: 'INVALID_ID' });
        return finishReceipt('/api/story-finishes/' + id, id, null, signal);
      },
    })];
  },
};
