const ROOT = document.documentElement;
const ACTIONS = document.querySelector('.desktop-actions');
const TOGGLE = document.querySelector('#desktop-shell-toggle');
const WINDOW = document.querySelector('#studio-window');
const BAR = document.querySelector('.desktop-window-bar');
const WORKSPACE = document.querySelector('#desktop-open-workspace');
const LAUNCH = document.querySelector('#desktop-launcher-open');
const LAUNCHER = document.querySelector('#desktop-launcher');
const SEARCH = document.querySelector('#desktop-search');
const RESULTS = document.querySelector('#desktop-search-results');
const EMPTY = document.querySelector('#desktop-search-empty');
const RIBBON = document.querySelector('.masthead-nav');
const RIBBON_GROUPS = [...RIBBON.querySelectorAll('.ribbon-group')];
const RIBBON_SUMMARIES = RIBBON_GROUPS.map((group) => group.querySelector('summary'));
const NARROW_RIBBON = matchMedia('(max-width: 680px)');
const EPISODE = document.querySelector('#open-episode');
const DELIVERY = document.querySelector('#ribbon-delivery');
const SHELL_KEY = 'ls4-frontend-shell';
const TOOLS = [
  [WORKSPACE, '單鏡工作室', '提示詞 參考圖 編輯 草稿'],
  [document.querySelector('#open-plan'), '編排預覽', '驗證 順序'],
  [document.querySelector('#open-workflow'), '拼圖流程', '工作流 製作佇列 模板'],
  [EPISODE, '首集分鏡', '素材庫 配音 有聲分鏡'],
  [document.querySelector('#open-services'), '服務與費用', 'API Key 費用 點數 上限 設定'],
];

function isCollapsedRibbon() {
  return ROOT.dataset.shell === 'standard' && NARROW_RIBBON.matches;
}

function updateRibbon() {
  const collapsed = isCollapsedRibbon();
  const active = document.activeElement;
  for (const [index, group] of RIBBON_GROUPS.entries()) {
    if (collapsed && group.contains(active)) RIBBON_SUMMARIES[index].focus();
    group.open = !collapsed;
  }
  if (active?.closest('.ribbon-only') && active.getClientRects().length === 0) WORKSPACE.focus();
}

RIBBON.addEventListener('keydown', (event) => {
  if (!isCollapsedRibbon() || event.isComposing || event.ctrlKey || event.altKey || event.metaKey) return;
  const group = event.target.closest('.ribbon-group');
  if (!group) return;
  const index = RIBBON_GROUPS.indexOf(group);
  const summary = RIBBON_SUMMARIES[index];
  if (group.open && event.key === 'Escape') {
    event.preventDefault();
    group.open = false;
    summary.focus();
    return;
  }
  if (event.target !== summary) return;
  if (event.key === 'ArrowDown') {
    event.preventDefault();
    group.open = true;
    [...group.querySelectorAll('a, button:not(:disabled)')]
      .find((command) => command.getClientRects().length > 0)?.focus();
    return;
  }
  const count = RIBBON_SUMMARIES.length;
  const neighbor = {
    ArrowLeft: (index - 1 + count) % count,
    ArrowRight: (index + 1) % count,
    Home: 0,
    End: count - 1,
  }[event.key];
  if (neighbor === undefined) return;
  event.preventDefault();
  RIBBON_SUMMARIES[neighbor].focus();
});
NARROW_RIBBON.addEventListener('change', updateRibbon);
document.querySelector('#ribbon-reference')?.addEventListener('click', () => { WINDOW.hidden = false; });
if (DELIVERY) {
  const syncDelivery = () => { DELIVERY.disabled = EPISODE.disabled; };
  new MutationObserver(syncDelivery).observe(EPISODE, { attributes: true, attributeFilter: ['disabled'] });
  syncDelivery();
  DELIVERY.addEventListener('click', () => {
    EPISODE.click();
    if (!document.querySelector('#episode-dialog').open) return;
    const panel = document.querySelector('#episode-human-review');
    panel.open = true;
    panel.querySelector('summary').focus();
  });
}

function setShell(shell) {
  ROOT.dataset.shell = shell;
  const isDesktop = shell === 'desktop';
  TOGGLE.textContent = isDesktop ? '標準介面' : '極光桌面';
  BAR.hidden = !isDesktop;
  LAUNCH.hidden = !isDesktop;
  if (!isDesktop) WINDOW.hidden = false;
  updateRibbon();
}

function renderTools() {
  const query = SEARCH.value.trim().toLocaleLowerCase('zh-TW');
  const available = TOOLS.filter(([target, label, keywords]) =>
    !target.disabled && target.getClientRects().length > 0
    && (label + ' ' + keywords).toLocaleLowerCase('zh-TW').includes(query));
  RESULTS.replaceChildren(...available.map(([target, label]) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.addEventListener('click', () => {
      LAUNCHER.close();
      requestAnimationFrame(() => target.click());
    });
    return button;
  }));
  EMPTY.hidden = available.length > 0;
}

function openLauncher() {
  if (LAUNCH.hidden || document.querySelector('dialog[open]')) return;
  SEARCH.value = '';
  renderTools();
  LAUNCHER.showModal();
  SEARCH.focus();
}

let preference;
try {
  preference = localStorage.getItem(SHELL_KEY);
} catch {
  preference = null;
}
// Standard is the default; the aurora desktop shell is opt-in only.
setShell(preference === 'desktop' ? 'desktop' : 'standard');
ACTIONS.hidden = false;

TOGGLE.addEventListener('click', () => {
  const shell = ROOT.dataset.shell === 'desktop' ? 'standard' : 'desktop';
  setShell(shell);
  try {
    localStorage.setItem(SHELL_KEY, shell);
  } catch {
    // The current page can still switch shells without durable browser storage.
  }
});
document.querySelector('#desktop-minimize').addEventListener('click', () => {
  WINDOW.hidden = true;
  WORKSPACE.focus();
});
WORKSPACE.addEventListener('click', () => { WINDOW.hidden = false; });
LAUNCH.addEventListener('click', openLauncher);
SEARCH.addEventListener('input', renderTools);
SEARCH.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.isComposing) {
    event.preventDefault();
    RESULTS.querySelector('button')?.click();
  }
});
document.addEventListener('keydown', (event) => {
  if (event.ctrlKey && !event.altKey && !event.isComposing && event.code === 'Space'
      && !event.target.closest('input, textarea, select, [contenteditable]') && !LAUNCH.hidden
      && !document.querySelector('dialog[open]')) {
    event.preventDefault();
    openLauncher();
  }
});
