const API = '/api/prompt-format';
const select = (id) => document.getElementById(id);

const GUIDANCE = {
  'h3-flex-fl2va-v1': '使用首圖、尾圖或首尾兩圖。需用尾圖時，選已保存的故事素材並填工作流原生影格數。視覺描述建議用英文。',
  'h3-flex-ref2va-v1': '選已保存的角色、場景、道具或構圖參考圖，欄位順序須與工作流接線一致。視覺描述建議用英文。',
  'ltx25-i2v-v1': '使用一張首圖，可加一張已保存的尾圖。預覽為依時間推進的單段描述。',
  'wan22-i2v-v1': '使用一張首圖。預覽包含動作和運鏡。',
};
const ROLES = { first_frame: '首圖', last_frame: '尾圖', identity: '角色', setting: '場景', prop: '道具', composition: '構圖' };

const request = async (path, payload) => {
  const options = { signal: AbortSignal.timeout(15000) };
  if (payload) Object.assign(options, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload) });
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.message ?? '無法讀取模型提示詞。');
  return result;
};

export const bindPromptFormat = (readImage) => {
  const MODEL = select('prompt-format-select');
  const PANEL = select('prompt-format-panel');
  const SOURCE = select('prompt-reference-source');
  const STATUS = select('prompt-format-status');
  const RESULT = select('prompt-format-result');
  const PROMPT = select('prompt');
  const referenceFile = () => select('reference').files[0];
  const value = (name) => select('prompt-' + name).value;
  const usesStory = () => SOURCE.value === 'story';
  const isRef = () => MODEL.value === 'h3-flex-ref2va-v1';
  const isFl = () => MODEL.value === 'h3-flex-fl2va-v1';
  const isWan = () => MODEL.value === 'wan22-i2v-v1';
  let isLoading = false;
  let hasCatalog = false;
  let generation = 0;
  let preview;
  let adopted;

  const readInstructions = () => {
    const instructions = { format_id: MODEL.value, action: value('action'), camera: value('camera') };
    if (!isWan()) Object.assign(instructions, {
      scene: value('scene'), continuity: value('continuity'), ending: value('ending'),
      dialogue: value('dialogue'), soundscape: value('soundscape'), music: value('music'),
    });
    if (isFl() || isRef()) instructions.dialogue_language = value('dialogue-language');
    if (usesStory()) instructions.story_references = {
      operation_id: value('story-operation').trim(), shot_number: Number(value('story-shot')),
      slots: value('story-slots').split(/[,，、 ]+/).filter(Boolean),
    };
    if (isFl() && usesStory() && value('native-frames').trim()) {
      instructions.native_frames = Number(value('native-frames'));
    }
    return instructions;
  };

  const updateFields = () => {
    const format = MODEL.value;
    select('prompt-format-fields').hidden = !format;
    select('prompt-format-guidance').textContent = GUIDANCE[format] ?? '';
    select('prompt-full-description').hidden = isWan();
    select('prompt-dialogue-language-row').hidden = !(isFl() || isRef());
    if (isRef()) SOURCE.value = 'story';
    SOURCE.disabled = isRef();
    select('prompt-story-references').hidden = !usesStory();
    select('prompt-native-frames-row').hidden = !(isFl() && usesStory());
  };

  PANEL.addEventListener('toggle', async () => {
    if (!PANEL.open || hasCatalog || isLoading) return;
    isLoading = true;
    try {
      const { formats } = await request(API);
      MODEL.replaceChildren(new Option('選擇模型與工作流', ''));
      for (const format of formats) {
        MODEL.add(new Option(`${format.model} · ${format.mode} · ${format.workflow}`, format.format_id));
      }
      hasCatalog = true;
      STATUS.textContent = '';
      updateFields();
    } catch (error) {
      STATUS.textContent = error.message;
    } finally {
      isLoading = false;
    }
  });

  const invalidate = () => {
    generation += 1;
    preview = undefined;
    RESULT.hidden = true;
    if (adopted) {
      adopted = undefined;
      STATUS.textContent = '已保留編輯區文字。若要保存模型及素材版本，請重新預覽並採用。';
    } else {
      STATUS.textContent = '';
    }
  };

  PANEL.addEventListener('input', () => {
    invalidate();
    updateFields();
  });
  PROMPT.addEventListener('input', invalidate);
  select('reference').addEventListener('change', invalidate);
  select('remove-image').addEventListener('click', invalidate);

  const getFile = () => usesStory() ? undefined : referenceFile();
  const PREVIEW_BUTTON = select('prompt-format-preview');
  PREVIEW_BUTTON.addEventListener('click', async () => {
    if (usesStory() && referenceFile()) {
      STATUS.textContent = '已選工作室故事素材。請先移除下方的本機圖片。';
      return;
    }
    const instructions = readInstructions();
    const file = getFile();
    const manualText = PROMPT.value;
    const token = ++generation;
    PREVIEW_BUTTON.disabled = true;
    RESULT.hidden = true;
    STATUS.textContent = '正在核對參考圖及編排提示詞…';
    try {
      const result = await request(API + '/preview', { instructions, reference_image: file ? await readImage(file) : null });
      if (token !== generation || file !== getFile() || manualText !== PROMPT.value) return;
      const references = result.binding.references.map((item) =>
        `${ROLES[item.role]} ${item.slot ?? file?.name} · ${item.sha256.slice(0, 12)}`);
      select('prompt-format-references').textContent = references.join(' ｜ ');
      select('prompt-format-text').value = result.prompt;
      preview = { result, instructions, file, manualText };
      RESULT.hidden = false;
      STATUS.textContent = '請核對預覽，再選擇是否採用。';
    } catch (error) {
      if (token === generation) STATUS.textContent = error.message;
    } finally {
      PREVIEW_BUTTON.disabled = false;
    }
  });

  select('prompt-format-apply').addEventListener('click', () => {
    if (!preview || preview.file !== getFile() || preview.manualText !== PROMPT.value ||
        JSON.stringify(preview.instructions) !== JSON.stringify(readInstructions())) return;
    PROMPT.value = preview.result.prompt;
    adopted = preview;
    preview = undefined;
    RESULT.hidden = true;
    STATUS.textContent = '已採用。保存快照時會記錄提示詞格式和參考圖版本。';
  });

  return () => {
    if (!adopted || adopted.file !== getFile() || PROMPT.value !== adopted.result.prompt) return undefined;
    if (usesStory() && referenceFile()) {
      throw new Error('已選工作室故事素材。請移除下方的本機圖片再保存。');
    }
    return { instructions: adopted.instructions, preview_sha256: adopted.result.preview_sha256 };
  };
};
