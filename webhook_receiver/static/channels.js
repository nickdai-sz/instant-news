const THEME_KEY = 'trendradar-theme';
const SVG_NS = 'http://www.w3.org/2000/svg';
const channelApi = '/api/v1/channels';
const collectionApi = '/api/v1/collection';

const table = document.querySelector('#channels');
const tableEmpty = document.querySelector('#table-empty');
const tableEmptyTitle = document.querySelector('#table-empty-title');
const tableEmptyDesc = document.querySelector('#table-empty-desc');
const channelStatus = document.querySelector('#status');
const pageError = document.querySelector('#page-error');
const pageErrorText = document.querySelector('#page-error-text');
const refreshChannels = document.querySelector('#refresh');
const refreshIcon = document.querySelector('#refresh-icon');
const addChannel = document.querySelector('#add-channel');
const editFrequencies = document.querySelector('#edit-frequencies');

const statTotal = document.querySelector('#stat-total');
const statTotalSub = document.querySelector('#stat-total-sub');
const statEnabled = document.querySelector('#stat-enabled');
const statEnabledSub = document.querySelector('#stat-enabled-sub');
const statWebsite = document.querySelector('#stat-website');
const statWebsiteSub = document.querySelector('#stat-website-sub');
const statPending = document.querySelector('#stat-pending');

const statCardAll = document.querySelector('#stat-card-all');
const statCardEnabled = document.querySelector('#stat-card-enabled');
const statCardWebsite = document.querySelector('#stat-card-website');
const statCardPending = document.querySelector('#stat-card-pending');

const statusTabs = Array.from(document.querySelectorAll('#status-tabs .ui-tab'));
const tabCounts = {
  all: document.querySelector('#tab-count-all'),
  enabled: document.querySelector('#tab-count-enabled'),
  disabled: document.querySelector('#tab-count-disabled'),
  pending: document.querySelector('#tab-count-pending'),
};

const searchInput = document.querySelector('#channel-search');
const clearSearchBtn = document.querySelector('#clear-channel-search');
const searchKbd = document.querySelector('#channel-search-kbd');
const resetFiltersBtn = document.querySelector('#reset-filters');
const footerResetBtn = document.querySelector('#footer-reset');

const kindSelect = document.querySelector('#kind-select');
const kindTrigger = document.querySelector('#kind-select-trigger');
const kindLabel = document.querySelector('#kind-select-label');
const kindMenu = document.querySelector('#kind-select-menu');
const kindOptions = Array.from(kindMenu.querySelectorAll('.ui-select-item'));

const dialog = document.querySelector('#channel-dialog');
const form = document.querySelector('#channel-form');
const nameInput = document.querySelector('#channel-name');
const urlLabel = document.querySelector('#channel-url-label');
const urlHint = document.querySelector('#channel-url-hint');
const urlInput = document.querySelector('#channel-url');
const channelFrequencyField = document.querySelector('#channel-frequency-field');
const channelFrequency = document.querySelector('#channel-frequency');
const closeDialogBtn = document.querySelector('#close-channel-dialog');
const cancelChannel = document.querySelector('#cancel-channel');
const saveChannel = document.querySelector('#save-channel');
const formError = document.querySelector('#channel-form-error');
const formErrorText = document.querySelector('#channel-form-error-text');

const frequencyDialog = document.querySelector('#frequency-dialog');
const frequencyForm = document.querySelector('#frequency-form');
const frequencyTarget = document.querySelector('#frequency-target');
const frequencyTargetPopup = document.querySelector('#frequency-target-popup');
const frequencyTargetOptions = document.querySelector('#frequency-target-options');
const frequencyTargetEmpty = document.querySelector('#frequency-target-empty');
const frequencyValue = document.querySelector('#frequency-value');
const frequencyCustomField = document.querySelector('#frequency-custom-field');
const frequencyCustom = document.querySelector('#frequency-custom');
const frequencySearchStatus = document.querySelector('#frequency-search-status');
const frequencyHint = document.querySelector('#frequency-hint');
const frequencyError = document.querySelector('#frequency-error');
const closeFrequencyDialog = document.querySelector('#close-frequency-dialog');
const saveFrequency = document.querySelector('#save-frequency');

const deleteDialog = document.querySelector('#delete-dialog');
const deleteTitle = document.querySelector('#delete-dialog-title');
const deleteDesc = document.querySelector('#delete-dialog-desc');
const cancelDeleteBtn = document.querySelector('#cancel-delete');
const confirmDeleteBtn = document.querySelector('#confirm-delete');

const toastViewport = document.querySelector('#toast-viewport');
const themeToggle = document.querySelector('#theme-toggle');
const themeMeta = document.querySelector('meta[name="theme-color"]');

const channelKinds = {
  rss: 'RSS',
  website: 'Agent Browser',
  hotlist: '财经热榜',
  dataset: '结构化数据',
};

let allItems = [];
let stateFilter = 'all';
let kindFilter = 'all';
let searchTerm = '';
let pendingDelete = null;
let busy = false;
let collectionSettings = null;
let frequencyTasks = new Map();
let selectedFrequencyTarget = '';

function applyTheme(dark) {
  document.documentElement.classList.toggle('dark', dark);
  if (themeMeta) themeMeta.content = dark ? '#09090b' : '#ffffff';
}

function initTheme() {
  try {
    applyTheme(localStorage.getItem(THEME_KEY) === 'dark');
  } catch {
    applyTheme(false);
  }
  themeToggle?.addEventListener('click', () => {
    const nextDark = !document.documentElement.classList.contains('dark');
    applyTheme(nextDark);
    try { localStorage.setItem(THEME_KEY, nextDark ? 'dark' : 'light'); } catch {}
  });
}

function svgIcon(className, ...paths) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('class', className);
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  for (const d of paths) {
    const path = document.createElementNS(SVG_NS, 'path');
    path.setAttribute('d', d);
    svg.append(path);
  }
  return svg;
}

function showToast(message, variant = 'default') {
  const toast = document.createElement('div');
  toast.className = 'ui-toast';
  toast.dataset.variant = variant;
  toast.setAttribute('role', variant === 'destructive' ? 'alert' : 'status');

  const body = document.createElement('div');
  body.className = 'ui-toast-body';
  const text = document.createElement('span');
  text.className = 'ui-toast-text';
  text.textContent = message;
  body.append(text);

  const close = document.createElement('button');
  close.type = 'button';
  close.className = 'ui-input-clear';
  close.setAttribute('aria-label', '关闭提示');
  close.append(svgIcon('ui-icon ui-icon-xs', 'M18 6 6 18', 'm6 6 12 12'));
  close.addEventListener('click', () => toast.remove());

  toast.append(body, close);
  toastViewport.append(toast);
  while (toastViewport.children.length > 3) toastViewport.firstElementChild.remove();
  window.setTimeout(() => toast.remove(), 3200);
}

function showPageError(message = '') {
  pageError.hidden = !message;
  pageErrorText.textContent = message;
}

function showFormError(message = '') {
  formError.hidden = !message;
  formErrorText.textContent = message;
}

function safeHttpUrl(raw) {
  try {
    const parsed = new URL(raw);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed : null;
  } catch {
    return null;
  }
}

function channelState(item) {
  if (item.enabled) return 'enabled';
  return item.kind === 'dataset' ? 'pending' : 'disabled';
}

function stateLabel(state) {
  if (state === 'enabled') return '已启用';
  if (state === 'pending') return '待接入';
  return '已停用';
}

async function requestJson(path = channelApi, method = 'GET', data) {
  const options = {method};
  if (data !== undefined) {
    options.headers = {'Content-Type': 'application/json'};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '渠道操作失败，请重试。');
  return result;
}

function setBusy(value, spinning = false) {
  busy = value;
  refreshChannels.disabled = value;
  addChannel.disabled = value;
  editFrequencies.disabled = value;
  saveChannel.disabled = value;
  cancelChannel.disabled = value;
  closeDialogBtn.disabled = value;
  cancelDeleteBtn.disabled = value;
  confirmDeleteBtn.disabled = value;
  closeFrequencyDialog.disabled = value;
  saveFrequency.disabled = value || !frequencyTasks.has(selectedFrequencyTarget);
  frequencyTarget.disabled = value || !frequencyTasks.size;
  frequencyValue.disabled = value || !frequencyTasks.size;
  frequencyCustom.disabled = value || frequencyValue.value !== 'custom';
  refreshIcon.classList.toggle('ui-spin', value && spinning);
  for (const control of table.querySelectorAll('button')) {
    control.disabled = value || control.hasAttribute('data-unavailable');
  }
}

function renderSkeleton() {
  const fragment = document.createDocumentFragment();
  for (let i = 0; i < 6; i++) {
    const row = document.createElement('tr');
    row.setAttribute('aria-hidden', 'true');
    const widths = ['sk-w-40', 'sk-w-20', 'sk-w-24', 'sk-w-20', 'sk-w-16', 'sk-w-16', 'sk-w-16'];
    widths.forEach((cls, idx) => {
      const cell = row.insertCell();
      if (idx === 5) cell.className = 'col-center';
      if (idx === 6) cell.className = 'col-right';
      const bar = document.createElement('div');
      bar.className = `ui-skeleton sk-h-4 ${cls}`;
      cell.append(bar);
    });
    fragment.append(row);
  }
  table.replaceChildren(fragment);
}

function updateStats() {
  const total = allItems.length;
  const enabled = allItems.filter(item => item.enabled).length;
  const disabled = allItems.filter(item => channelState(item) === 'disabled').length;
  const pending = allItems.filter(item => channelState(item) === 'pending').length;
  const rssItems = allItems.filter(item => item.kind === 'rss');
  const webItems = allItems.filter(item => item.kind === 'website');
  const rssEnabled = rssItems.filter(item => item.enabled).length;
  const webEnabled = webItems.filter(item => item.enabled).length;

  statTotal.textContent = String(total);
  statTotalSub.textContent = `RSS ${rssItems.length} · 网页 ${webItems.length}`;
  statEnabled.textContent = String(enabled);
  statEnabledSub.textContent = `RSS ${rssEnabled} · 网页 ${webEnabled}`;
  statWebsite.textContent = String(webItems.length);
  statWebsiteSub.textContent = `${webEnabled} 个正在采集`;
  statPending.textContent = String(pending);

  tabCounts.all.textContent = String(total);
  tabCounts.enabled.textContent = String(enabled);
  tabCounts.disabled.textContent = String(disabled);
  tabCounts.pending.textContent = String(pending);

  statCardAll.dataset.active = String(stateFilter === 'all' && kindFilter === 'all');
  statCardEnabled.dataset.active = String(stateFilter === 'enabled' && kindFilter === 'all');
  statCardWebsite.dataset.active = String(kindFilter === 'website' && stateFilter === 'all');
  statCardPending.dataset.active = String(stateFilter === 'pending' && kindFilter === 'all');
}

function syncFilterControls() {
  for (const tab of statusTabs) {
    tab.setAttribute('aria-selected', String(tab.dataset.state === stateFilter));
  }
  const activeOption = kindOptions.find(opt => opt.dataset.value === kindFilter) || kindOptions[0];
  kindLabel.textContent = activeOption.querySelector('span').textContent;
  for (const opt of kindOptions) {
    opt.setAttribute('aria-selected', String(opt.dataset.value === kindFilter));
  }
  const hasSearch = searchInput.value.length > 0;
  clearSearchBtn.hidden = !hasSearch;
  searchKbd.hidden = hasSearch;
  updateStats();
}

function filteredItems() {
  const needle = searchTerm.toLowerCase();
  return allItems.filter(item => {
    if (stateFilter !== 'all' && channelState(item) !== stateFilter) return false;
    if (kindFilter !== 'all' && item.kind !== kindFilter) return false;
    if (!needle) return true;
    const host = safeHttpUrl(item.homepage)?.hostname || '';
    return (
      item.name.toLowerCase().includes(needle)
      || item.category.toLowerCase().includes(needle)
      || item.id.toLowerCase().includes(needle)
      || host.toLowerCase().includes(needle)
    );
  });
}

function renderTable() {
  const visible = filteredItems();
  const isFiltered = stateFilter !== 'all' || kindFilter !== 'all' || searchTerm.length > 0;
  const rows = document.createDocumentFragment();

  for (const item of visible) {
    const row = document.createElement('tr');
    const state = channelState(item);
    const parsedHome = safeHttpUrl(item.homepage);

    // 来源
    const sourceWrap = document.createElement('div');
    sourceWrap.className = 'channel-source';
    if (parsedHome) {
      const link = document.createElement('a');
      link.className = 'channel-link';
      link.href = parsedHome.href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      const linkText = document.createElement('span');
      linkText.textContent = item.name;
      link.append(
        linkText,
        svgIcon('ui-icon ui-icon-xs', 'M15 3h6v6', 'M10 14 21 3', 'M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6'),
      );
      sourceWrap.append(link);
    } else {
      const span = document.createElement('span');
      span.className = 'channel-link';
      span.textContent = item.name;
      sourceWrap.append(span);
    }
    const hostEl = document.createElement('span');
    hostEl.className = 'channel-host';
    hostEl.textContent = parsedHome ? parsedHome.hostname : item.id;
    hostEl.title = item.id;
    sourceWrap.append(hostEl);
    row.insertCell().append(sourceWrap);

    // 分类
    const catBadge = document.createElement('span');
    catBadge.className = 'ui-badge';
    catBadge.dataset.variant = 'secondary';
    catBadge.textContent = item.category;
    row.insertCell().append(catBadge);

    // 接入方式
    const kindBadge = document.createElement('span');
    kindBadge.className = 'ui-badge';
    kindBadge.dataset.method = item.kind;
    kindBadge.textContent = channelKinds[item.kind] || item.kind;
    row.insertCell().append(kindBadge);

    const frequencyCell = row.insertCell();
    if (item.kind === 'website') {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'ui-btn';
      button.dataset.variant = 'outline';
      button.dataset.size = 'xs';
      button.textContent = item.frequency ? frequencyLabel(item.frequency) : '继承默认';
      button.setAttribute('aria-label', `修改 ${item.name} 的采集频率`);
      button.addEventListener('click', () => openFrequencyDialog(`website:${item.id}`));
      frequencyCell.append(button);
    } else {
      frequencyCell.textContent = '—';
    }

    // 状态
    const statusBadge = document.createElement('span');
    statusBadge.className = 'ui-badge';
    statusBadge.dataset.status = state;
    const dot = document.createElement('span');
    dot.className = 'ui-dot';
    dot.setAttribute('aria-hidden', 'true');
    statusBadge.append(dot, stateLabel(state));
    row.insertCell().append(statusBadge);

    // 启用 Switch
    const switchCell = row.insertCell();
    switchCell.className = 'col-center';
    const path = `${channelApi}/${encodeURIComponent(item.id)}`;
    const nextLabel = item.enabled ? '停用' : '启用';
    const toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'ui-switch';
    toggle.setAttribute('role', 'switch');
    toggle.setAttribute('aria-checked', String(item.enabled));
    toggle.setAttribute('aria-label', `${nextLabel} ${item.name}`);
    const thumb = document.createElement('span');
    thumb.className = 'ui-switch-thumb';
    thumb.setAttribute('aria-hidden', 'true');
    toggle.append(thumb);
    if (item.kind === 'dataset' && !item.enabled) {
      toggle.setAttribute('data-unavailable', '');
      toggle.disabled = true;
      toggle.title = '该结构化数据源尚未接入适配器';
    } else {
      toggle.title = nextLabel;
      toggle.addEventListener('click', () => {
        editChannel(path, 'PATCH', {enabled: !item.enabled}, `已${nextLabel}「${item.name}」`);
      });
    }
    switchCell.append(toggle);

    // 操作 Delete
    const actionCell = row.insertCell();
    actionCell.className = 'col-right';
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'ui-btn';
    remove.dataset.variant = 'destructive-ghost';
    remove.dataset.size = 'icon';
    remove.setAttribute('aria-label', `删除 ${item.name}`);
    remove.title = '删除渠道';
    remove.append(svgIcon(
      'ui-icon ui-icon-sm',
      'M3 6h18',
      'M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6',
      'M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2',
    ));
    remove.addEventListener('click', () => openDeleteDialog(item));
    actionCell.append(remove);

    rows.append(row);
  }

  table.replaceChildren(rows);

  const showEmpty = visible.length === 0;
  tableEmpty.hidden = !showEmpty;
  if (showEmpty) {
    tableEmptyTitle.textContent = allItems.length === 0 ? '暂无采集渠道' : '没有匹配的渠道';
    tableEmptyDesc.textContent = allItems.length === 0
      ? '点击右上角「新增渠道」添加第一个 RSS 或 Agent Browser 来源。'
      : '尝试调整状态标签、接入方式或搜索关键词。';
    resetFiltersBtn.hidden = !isFiltered;
  }

  const enabledCount = allItems.filter(item => item.enabled).length;
  channelStatus.textContent = isFiltered
    ? `显示 ${visible.length} / ${allItems.length} 个渠道（${enabledCount} 个已启用）`
    : `共 ${allItems.length} 个渠道，${enabledCount} 个已启用`;
  channelStatus.removeAttribute('data-error');
  footerResetBtn.hidden = !isFiltered;
}

async function fetchCatalog() {
  const {items} = await requestJson();
  allItems = items;
  syncFilterControls();
  renderTable();
}

async function refresh(showFeedback = false) {
  setBusy(true, true);
  showPageError();
  channelStatus.textContent = '正在读取渠道…';
  if (!allItems.length) {
    tableEmpty.hidden = true;
    renderSkeleton();
  }
  try {
    await fetchCatalog();
    if (showFeedback) showToast('渠道清单已刷新');
  } catch {
    if (!allItems.length) table.replaceChildren();
    channelStatus.textContent = '渠道清单加载失败';
    channelStatus.setAttribute('data-error', '');
    showPageError('无法读取渠道清单，请检查本地服务状态或 config/channels.json 格式后重试。');
    showToast('渠道清单加载失败', 'destructive');
  } finally {
    setBusy(false);
  }
}

async function editChannel(path, method, data, message) {
  if (busy) return;
  setBusy(true);
  showFormError();
  showPageError();
  try {
    await requestJson(path, method, data);
  } catch (error) {
    if (method === 'POST') {
      showFormError(error.message);
    } else {
      showPageError(error.message);
      showToast(error.message, 'destructive');
    }
    setBusy(false);
    return;
  }
  if (method === 'POST') dialog.close();
  if (method === 'DELETE') {
    pendingDelete = null;
    deleteDialog.close();
  }
  showToast(message);
  try {
    await fetchCatalog();
  } catch {
    showPageError(`${message}，但刷新清单失败，请点击「刷新清单」重试。`);
  } finally {
    setBusy(false);
  }
}

function selectedKind() {
  return form.querySelector('input[name="kind"]:checked')?.value || 'rss';
}

function updateForm() {
  const website = selectedKind() === 'website';
  channelFrequencyField.hidden = !website;
  channelFrequency.disabled = !website;
  urlLabel.textContent = website ? '发布列表地址' : 'RSS 订阅地址';
  urlInput.placeholder = website ? 'https://example.com/news/' : 'https://example.com/feed.xml';
  urlHint.textContent = website
    ? '填写能看到文章列表的 HTTPS 页面，系统会自动识别本站文章链接。'
    : '支持公开可访问的 RSS 2.0、Atom 或 JSON Feed 地址。';
}

function frequencyLabel(value) {
  if (value === 'daily') return '每天一次';
  if (value === 'always') return '每次触发';
  const units = {m: '分钟', h: '小时', d: '天'};
  return `每 ${value.slice(0, -1)} ${units[value.at(-1)]}`;
}

function showFrequencyError(message = '') {
  frequencyError.textContent = message;
  frequencyError.hidden = !message;
}

function updateFrequencyInput() {
  const custom = frequencyValue.value === 'custom';
  frequencyCustomField.hidden = !custom;
  frequencyCustom.disabled = busy || !custom;
  frequencyCustom.required = custom;
}

function closeFrequencyOptions() {
  frequencyTargetPopup.hidden = true;
  frequencyTarget.setAttribute('aria-expanded', 'false');
  frequencyTarget.removeAttribute('aria-activedescendant');
  frequencyTarget.value = frequencyTasks.get(selectedFrequencyTarget)?.label ?? '';
}

function selectFrequencyTarget(key) {
  const task = frequencyTasks.get(key);
  if (!task) return;
  selectedFrequencyTarget = key;
  closeFrequencyOptions();
  const isDefault = task.kind === 'default';
  const inherited = frequencyValue.options[0];
  inherited.disabled = isDefault;
  inherited.hidden = isDefault;
  if (collectionSettings) {
    inherited.textContent = `继承默认频率（${frequencyLabel(collectionSettings.default_frequency)}）`;
  } else {
    inherited.textContent = '继承默认频率';
  }
  const value = task.frequency ?? '';
  const preset = Array.from(frequencyValue.options).some(option => option.value === value);
  frequencyValue.value = preset ? value : 'custom';
  frequencyCustom.value = preset ? '' : value;
  updateFrequencyInput();
  showFrequencyError();
  frequencyHint.textContent = '任务到期后，在采集程序下一次触发时执行。';
}

function renderFrequencyTargets(target) {
  frequencyTasks = new Map();
  if (collectionSettings) {
    frequencyTasks.set('default', {
      kind: 'default',
      label: '默认频率（适用于继承默认的任务）',
      frequency: collectionSettings.default_frequency,
    });
  }
  const groups = [
    ['Agent Browser', allItems.filter(item => item.kind === 'website'), 'website'],
    ['联网搜索', collectionSettings?.search_topics ?? [], 'search'],
  ];
  for (const [group, tasks, kind] of groups) {
    for (const task of tasks) {
      frequencyTasks.set(`${kind}:${task.id}`, {...task, kind, group, label: task.name});
    }
  }
  const key = frequencyTasks.has(target) ? target : frequencyTasks.keys().next().value;
  if (key) selectFrequencyTarget(key);
  else closeFrequencyOptions();
}

function renderFrequencyOptions() {
  const query = frequencyTarget.value.normalize('NFKC').trim().toLowerCase();
  const terms = query.split(/\s+/u);
  const fragment = document.createDocumentFragment();
  const groups = new Map();
  let index = 0;
  for (const [key, task] of frequencyTasks) {
    const host = safeHttpUrl(task.homepage)?.hostname;
    const searchable = [task.label, task.group, task.category, host, task.id].filter(Boolean).join(' ')
      .normalize('NFKC').toLowerCase();
    if (!terms.every(term => searchable.includes(term))) continue;
    const option = document.createElement('div');
    option.id = `frequency-target-option-${index++}`;
    option.className = 'ui-select-item';
    option.dataset.key = key;
    option.setAttribute('role', 'option');
    option.setAttribute('aria-selected', String(key === selectedFrequencyTarget));
    option.append(task.label, svgIcon('ui-icon ui-icon-xs ui-select-check', 'M20 6 9 17l-5-5'));
    if (!task.group) {
      fragment.append(option);
      continue;
    }
    if (!groups.has(task.group)) {
      const group = document.createElement('div');
      group.setAttribute('role', 'group');
      group.setAttribute('aria-label', task.group);
      const heading = document.createElement('div');
      heading.className = 'frequency-target-group-label';
      heading.textContent = task.group;
      heading.setAttribute('aria-hidden', 'true');
      group.append(heading);
      fragment.append(group);
      groups.set(task.group, group);
    }
    groups.get(task.group).append(option);
  }
  frequencyTargetOptions.replaceChildren(fragment);
  frequencyTargetEmpty.hidden = index > 0;
  frequencyTargetPopup.scrollTop = 0;
  activateFrequencyOption(query ? frequencyTargetOptions.querySelector('[role="option"]') : null);
}

function activateFrequencyOption(option, scroll = false) {
  frequencyTargetOptions.querySelector('[data-active]')?.removeAttribute('data-active');
  if (option) {
    option.dataset.active = '';
    frequencyTarget.setAttribute('aria-activedescendant', option.id);
    if (scroll) option.scrollIntoView({block: 'nearest'});
  } else {
    frequencyTarget.removeAttribute('aria-activedescendant');
  }
}

function openFrequencyOptions(clearQuery = false) {
  if (busy || !frequencyTasks.size) return;
  if (clearQuery) frequencyTarget.value = '';
  frequencyTargetPopup.hidden = false;
  frequencyTarget.setAttribute('aria-expanded', 'true');
  renderFrequencyOptions();
}

function navigateFrequencyOptions(event) {
  if (busy || event.isComposing || event.keyCode === 229) return;
  const isOpen = !frequencyTargetPopup.hidden;
  if (event.key === 'Escape' && isOpen) {
    event.preventDefault();
    closeFrequencyOptions();
  } else if (event.key === 'Enter') {
    event.preventDefault();
    if (!isOpen) openFrequencyOptions(true);
    else {
      const active = frequencyTargetOptions.querySelector('[data-active]');
      if (active) selectFrequencyTarget(active.dataset.key);
    }
  } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault();
    if (!isOpen) openFrequencyOptions(true);
    const options = [...frequencyTargetOptions.querySelectorAll('[role="option"]')];
    if (!options.length) return;
    const index = options.findIndex(option => option.hasAttribute('data-active'));
    const next = event.key === 'ArrowDown' ? index + 1 : (index === -1 ? options.length - 1 : index - 1);
    activateFrequencyOption(options[Math.max(0, Math.min(options.length - 1, next))], true);
  }
}

async function openFrequencyDialog(target = 'default') {
  if (busy) return;
  collectionSettings = null;
  frequencyTasks.clear();
  selectedFrequencyTarget = '';
  closeFrequencyOptions();
  frequencyTarget.value = '正在读取…';
  frequencyCustomField.hidden = true;
  frequencySearchStatus.textContent = '';
  showFrequencyError();
  setBusy(true);
  frequencyDialog.showModal();
  try {
    collectionSettings = await requestJson(collectionApi);
    if (collectionSettings.search_topics === null) {
      frequencySearchStatus.textContent = '无法读取联网搜索任务，请检查搜索任务文件。';
    } else if (!collectionSettings.search_enabled) {
      frequencySearchStatus.textContent = '联网搜索当前已停用，可预先设置任务频率。';
    }
    renderFrequencyTargets(target);
  } catch (error) {
    renderFrequencyTargets(target);
    showFrequencyError(error.message);
  } finally {
    setBusy(false);
    if (frequencyTasks.size) frequencyTarget.focus();
  }
}

async function submitFrequency(event) {
  event.preventDefault();
  const task = frequencyTasks.get(selectedFrequencyTarget);
  if (busy || !task) return;
  const frequency = (frequencyValue.value === 'custom' ? frequencyCustom.value.trim() : frequencyValue.value) || null;
  let path = collectionApi;
  const payload = {frequency};
  if (task.kind === 'website') path = `${channelApi}/${encodeURIComponent(task.id)}`;
  if (task.kind === 'search') payload.topic_id = task.id;
  setBusy(true);
  showFrequencyError();
  try {
    const {item} = await requestJson(path, 'PATCH', payload);
    if (item) {
      allItems = allItems.map(current => current.id === item.id ? item : current);
      renderTable();
    }
    frequencyDialog.close();
    showToast(task.name ? `已保存「${task.name}」的采集频率` : '已保存默认采集频率');
  } catch (error) {
    showFrequencyError(error.message);
  } finally {
    setBusy(false);
  }
}

function openDeleteDialog(item) {
  pendingDelete = item;
  deleteTitle.textContent = `删除「${item.name}」？`;
  deleteDesc.textContent = '删除后将从渠道清单移除该来源，下一轮采集不再抓取。此操作无法撤销。';
  deleteDialog.showModal();
  cancelDeleteBtn.focus();
}

function resetFilters() {
  stateFilter = 'all';
  kindFilter = 'all';
  searchTerm = '';
  searchInput.value = '';
  syncFilterControls();
  renderTable();
}

function setKindMenuOpen(open) {
  kindTrigger.setAttribute('aria-expanded', String(open));
  kindMenu.hidden = !open;
}

// Custom Popover Select interactions
kindTrigger.addEventListener('click', () => {
  const nextOpen = kindMenu.hidden;
  setKindMenuOpen(nextOpen);
  if (nextOpen) {
    const active = kindOptions.find(opt => opt.dataset.value === kindFilter) || kindOptions[0];
    active.focus();
  }
});

kindTrigger.addEventListener('keydown', event => {
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp' || event.key === 'Enter' || event.key === ' ') {
    event.preventDefault();
    setKindMenuOpen(true);
    const active = kindOptions.find(opt => opt.dataset.value === kindFilter) || kindOptions[0];
    active.focus();
  }
});

kindMenu.addEventListener('keydown', event => {
  const idx = kindOptions.indexOf(document.activeElement);
  if (event.key === 'Escape') {
    event.preventDefault();
    setKindMenuOpen(false);
    kindTrigger.focus();
  } else if (event.key === 'ArrowDown') {
    event.preventDefault();
    kindOptions[(idx + 1) % kindOptions.length].focus();
  } else if (event.key === 'ArrowUp') {
    event.preventDefault();
    kindOptions[(idx - 1 + kindOptions.length) % kindOptions.length].focus();
  } else if (event.key === 'Tab') {
    setKindMenuOpen(false);
  }
});

for (const opt of kindOptions) {
  opt.addEventListener('click', () => {
    kindFilter = opt.dataset.value;
    setKindMenuOpen(false);
    syncFilterControls();
    renderTable();
    kindTrigger.focus();
  });
}

document.addEventListener('click', event => {
  if (!kindMenu.hidden && !kindSelect.contains(event.target)) {
    setKindMenuOpen(false);
  }
});

// Tabs & Stat Cards
for (const tab of statusTabs) {
  tab.addEventListener('click', () => {
    stateFilter = tab.dataset.state;
    syncFilterControls();
    renderTable();
  });
}

statCardAll.addEventListener('click', () => {
  stateFilter = 'all';
  kindFilter = 'all';
  syncFilterControls();
  renderTable();
});

statCardEnabled.addEventListener('click', () => {
  stateFilter = 'enabled';
  kindFilter = 'all';
  syncFilterControls();
  renderTable();
});

statCardWebsite.addEventListener('click', () => {
  stateFilter = 'all';
  kindFilter = 'website';
  syncFilterControls();
  renderTable();
});

statCardPending.addEventListener('click', () => {
  stateFilter = 'pending';
  kindFilter = 'all';
  syncFilterControls();
  renderTable();
});

// Search
searchInput.addEventListener('input', () => {
  searchTerm = searchInput.value.trim();
  syncFilterControls();
  renderTable();
});

clearSearchBtn.addEventListener('click', () => {
  searchInput.value = '';
  searchTerm = '';
  syncFilterControls();
  renderTable();
  searchInput.focus();
});

resetFiltersBtn.addEventListener('click', resetFilters);
footerResetBtn.addEventListener('click', resetFilters);

// Dialogs & Actions
refreshChannels.addEventListener('click', () => refresh(true));
editFrequencies.addEventListener('click', () => openFrequencyDialog());
frequencyTarget.addEventListener('focus', () => {
  if (frequencyTargetPopup.hidden) frequencyTarget.select();
});
frequencyTarget.addEventListener('click', () => {
  if (frequencyTargetPopup.hidden) openFrequencyOptions(true);
});
frequencyTarget.addEventListener('input', () => openFrequencyOptions());
frequencyTarget.addEventListener('keydown', navigateFrequencyOptions);
frequencyTarget.addEventListener('blur', closeFrequencyOptions);
frequencyTargetOptions.addEventListener('mousedown', event => {
  if (event.target.closest('[role="option"]')) event.preventDefault();
});
frequencyTargetOptions.addEventListener('click', event => {
  const option = event.target.closest('[role="option"]');
  if (option) selectFrequencyTarget(option.dataset.key);
});
frequencyValue.addEventListener('change', updateFrequencyInput);
frequencyForm.addEventListener('submit', submitFrequency);
closeFrequencyDialog.addEventListener('click', () => frequencyDialog.close());
frequencyDialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
frequencyDialog.addEventListener('click', event => {
  if (!busy && event.target === frequencyDialog) frequencyDialog.close();
});

addChannel.addEventListener('click', () => {
  form.reset();
  showFormError();
  updateForm();
  dialog.showModal();
  nameInput.focus();
});

cancelChannel.addEventListener('click', () => dialog.close());
closeDialogBtn.addEventListener('click', () => dialog.close());
dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
dialog.addEventListener('click', event => {
  if (!busy && event.target === dialog) dialog.close();
});

for (const radio of form.querySelectorAll('input[name="kind"]')) {
  radio.addEventListener('change', updateForm);
}

form.addEventListener('submit', event => {
  event.preventDefault();
  const data = {
    name: nameInput.value.trim(),
    kind: selectedKind(),
    url: urlInput.value.trim(),
  };
  if (data.kind === 'website' && channelFrequency.value.trim()) {
    data.frequency = channelFrequency.value.trim();
  }
  editChannel(channelApi, 'POST', data, `已新增「${data.name}」`);
});

cancelDeleteBtn.addEventListener('click', () => {
  pendingDelete = null;
  deleteDialog.close();
});
deleteDialog.addEventListener('cancel', event => {
  if (busy) event.preventDefault();
  else pendingDelete = null;
});
deleteDialog.addEventListener('click', event => {
  if (!busy && event.target === deleteDialog) {
    pendingDelete = null;
    deleteDialog.close();
  }
});
confirmDeleteBtn.addEventListener('click', () => {
  if (!pendingDelete) return;
  const item = pendingDelete;
  const path = `${channelApi}/${encodeURIComponent(item.id)}`;
  editChannel(path, 'DELETE', undefined, `已删除「${item.name}」`);
});

// Global shortcuts
document.addEventListener('keydown', event => {
  if (dialog.open || deleteDialog.open || frequencyDialog.open) return;
  const tag = document.activeElement?.tagName;
  if (event.key === '/' && !event.metaKey && !event.ctrlKey && !event.altKey && tag !== 'INPUT' && tag !== 'TEXTAREA') {
    event.preventDefault();
    searchInput.focus();
    searchInput.select();
  } else if (event.key === 'Escape' && document.activeElement === searchInput) {
    if (searchInput.value) {
      searchInput.value = '';
      searchTerm = '';
      syncFilterControls();
      renderTable();
    } else {
      searchInput.blur();
    }
  }
});

initTheme();
refresh();
