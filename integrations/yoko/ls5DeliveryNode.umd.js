/*! toonflowNode:{"displayName":"LS5 自動交付","author":"LS5","version":"0.1.4","readme":"以本機工作區的已核准清單啟動 LS5 並查原操作。","configRules":[]} */
(() => {
  const { defineComponent, h, inject, ref, onMounted, onBeforeUnmount } = globalThis.toonflowNodeHost.vue;
  const paths = { production: 'ls5/production.json', plan: 'ls5/finish.json', intent: 'ls5/begin.json', status: 'ls5/status.json' };
  const digest = async raw => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', raw)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  const labels = {
    GENERATING_KEYFRAMES: '正在生成首尾幀',
    GENERATING_SHOTS: '正在生成鏡頭',
    WAITING_FOR_COMFY: '等待本機 Comfy，已保留原操作',
    FINISHING: '正在合成與驗片',
    QUEUED: '已排入佇列',
    WAITING_FOR_DAYLIGHT: '等待日間製片時段',
    DISK_SPACE_LIMIT: '等待可用磁碟空間',
    WAITING_FOR_VISION: '正在驗片',
    WAITING_FOR_PILOT_REVIEW: '試鏡已完成，等待人工核對人物、口型、道具與接鏡',
    WAITING_FOR_HUMAN_REVIEW: '預覽已完成，等待逐鏡、VLC 與手機驗收',
    WAITING_FOR_APPROVED_RETAKE: '等待已驗替代鏡頭',
    WAITING_FOR_LOCAL_INPUT: '等待原音軌或本機資源',
    PREVIEW_NEEDS_REVIEW: '已保留檢視版，仍有疑點',
    READY_FOR_DELIVERY: '交付已就緒',
    BLOCKED: '交付受阻，請查原收據',
    CONFLICT: '交付 ID 已綁定另一版',
  };

  globalThis.toonflowNodes ??= {};
  globalThis.toonflowNodes.ls5DeliveryNode = defineComponent({
    name: 'ls5DeliveryNode',
    inheritAttrs: false,
    setup() {
      const createFiles = inject('workspaceFiles', undefined);
      const files = createFiles?.();
      const planId = ref('');
      let planDigest = '';
      let manifestPath = paths.plan;
      const operation = ref('');
      const message = ref('等待讀取本機交付清單');
      const busy = ref(false);
      const needsPlan = ref(false);
      let timer;
      let mounted = false;

      async function readPlan() {
        if (!mounted || busy.value) return;
        busy.value = true;
        try {
          let raw;
          try {
            raw = await files.read(paths.production);
            manifestPath = paths.production;
          } catch {
            raw = await files.read(paths.plan);
            manifestPath = paths.plan;
          }
          const plan = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(raw));
          if (!plan.operation_id) {
            planId.value = '';
            planDigest = '';
            needsPlan.value = true;
            message.value = plan.message ?? '請先確認劇本與分鏡';
            return;
          }
          const fingerprint = await digest(raw);
          if (!mounted) return;
          if (planDigest !== fingerprint) operation.value = '';
          planId.value = plan.operation_id;
          planDigest = fingerprint;
          needsPlan.value = false;
          message.value = '可開始交付';
        } catch {
          if (mounted) {
            planId.value = '';
            planDigest = '';
            operation.value = '';
            needsPlan.value = true;
            message.value = '此工作區尚未登記 LS5 交付';
          }
        } finally {
          busy.value = false;
        }
      }

      async function refreshStatus() {
        if (!mounted || !planId.value || needsPlan.value || busy.value) return;
        const fingerprint = planDigest;
        try {
          const status = await files.readJson(paths.status);
          if (!mounted || busy.value || needsPlan.value || planDigest !== fingerprint ||
              status.requested_operation_id !== planId.value || status.plan_sha256 !== fingerprint) return;
          const receipt = status.receipt;
          operation.value = receipt.operation_id;
          message.value = (labels[receipt.status] ?? '請以原操作 ID 查詢')
            + (receipt.reason ? ' · ' + receipt.reason : '')
            + (receipt.review_gate ? ' · ' + receipt.review_gate.path : '');
        } catch {
          // The previous receipt remains visible if the local backend has not published an update.
        }
      }

      async function poll() {
        await refreshStatus();
        if (mounted) timer = setTimeout(() => void poll(), 2500);
      }

      async function begin() {
        if (!planId.value || busy.value) return;
        const id = planId.value;
        const fingerprint = planDigest;
        busy.value = true;
        try {
          if (await digest(await files.read(manifestPath)) !== fingerprint) {
            if (mounted) {
              needsPlan.value = true;
              message.value = '交付清單已變更，請重新讀取';
            }
            return;
          }
          if (!mounted) return;
          operation.value = id;
          message.value = '已送出，等待原操作回覆';
          await files.writeJson(paths.intent, { operation_id: id, plan_sha256: fingerprint });
        } catch {
          if (mounted) message.value = '啟動結果待核對，請查看原操作';
        } finally {
          busy.value = false;
        }
      }

      onMounted(() => {
        mounted = true;
        if (files) {
          void readPlan().then(poll);
        }
      });
      onBeforeUnmount(() => {
        mounted = false;
        clearTimeout(timer);
      });

      return () => h('section', { style: { minWidth: '260px', padding: '10px' } }, [
        h('strong', 'LS5 自動交付'),
        h('div', { role: 'status' }, message.value),
        operation.value ? h('div', { class: 'nodrag', style: { userSelect: 'text' } }, operation.value) : null,
        files && needsPlan.value ? h('button', { type: 'button', class: 'nodrag', disabled: busy.value,
          onClick: async () => { await readPlan(); } }, '重新讀取交付清單') :
        h('button', { type: 'button', class: 'nodrag', disabled: busy.value || !planId.value,
          onClick: begin }, '開始 LS5 製片'),
      ]);
    },
  });
})();
