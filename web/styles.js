const PANEL = document.querySelector('#style-panel');
const PRESET = PANEL.querySelector('#style-preset');
const ENABLED = PANEL.querySelector('#style-enabled');
const FIELDS = [...PANEL.querySelectorAll('[data-style-field]')];
const PREVIEW = PANEL.querySelector('#style-preview');
const MESSAGE = PANEL.querySelector('#style-message');
const DIALOG = document.querySelector('#style-dialog');
let catalog;

export const getStyleDraft = () => {
  if (!ENABLED.checked || !catalog) return undefined;
  const profile = { version: catalog.version };
  for (const field of FIELDS) {
    const name = field.dataset.styleField;
    profile[name] = name === 'strength' ? field.valueAsNumber :
      name === 'secondary_mood' && !field.value ? null : field.value;
  }
  return profile;
};

const applyProfile = (profile) => {
  for (const field of FIELDS) field.value = profile[field.dataset.styleField] ?? '';
};

export const applyStylePreset = (name) => {
  if (!catalog || !catalog.presets[name]) return false;
  PRESET.value = name;
  applyProfile(catalog.presets[name]);
  ENABLED.checked = true;
  ENABLED.dispatchEvent(new Event('change'));
  return true;
};

const loadCatalog = async () => {
  try {
    const response = await fetch('/api/styles', { signal: AbortSignal.timeout(10000) });
    if (!response.ok) throw new Error();
    catalog = await response.json();
    for (const field of FIELDS) {
      for (const option of catalog.choices[field.dataset.styleField] ?? []) {
        field.add(new Option(option, option));
      }
    }
    for (const label of Object.keys(catalog.presets)) PRESET.add(new Option(label, label));
    PRESET.value = '2D 喜劇';
    applyProfile(catalog.presets[PRESET.value]);
    ENABLED.disabled = false;
    PREVIEW.disabled = false;
  } catch {
    MESSAGE.textContent = '無法讀取風格配方，請重新整理。';
  }
};

PRESET.addEventListener('change', () => {
  if (PRESET.value) applyProfile(catalog.presets[PRESET.value]);
});
for (const field of FIELDS) field.addEventListener('input', () => { PRESET.value = ''; });
ENABLED.addEventListener('change', () => {
  const fields = PANEL.querySelector('#style-fields');
  fields.hidden = !ENABLED.checked;
  fields.disabled = !ENABLED.checked;
});

PREVIEW.addEventListener('click', async () => {
  PREVIEW.disabled = true;
  MESSAGE.textContent = '';
  const request = JSON.stringify(getStyleDraft());
  try {
    const response = await fetch('/api/style-preview', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: request, signal: AbortSignal.timeout(10000),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.message);
    if (request !== JSON.stringify(getStyleDraft())) {
      MESSAGE.textContent = '風格已變更，請重新預覽。';
      return;
    }
    DIALOG.querySelector('p').textContent = result.notice;
    const list = DIALOG.querySelector('#style-stages');
    list.replaceChildren();
    for (const stage of result.stages) {
      const item = document.createElement('section');
      const title = document.createElement('h3');
      title.textContent = stage.capability;
      const guidance = document.createElement('p');
      guidance.textContent = stage.prompt_guidance;
      guidance.className = 'stage-guidance';
      const status = document.createElement('p');
      status.className = 'hint';
      status.textContent = stage.blocked_reason;
      item.append(title, guidance, status);
      list.append(item);
    }
    DIALOG.showModal();
  } catch (error) {
    MESSAGE.textContent = error.message || '無法取得風格預覽。';
  } finally {
    PREVIEW.disabled = false;
  }
});

void loadCatalog();
