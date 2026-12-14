import { mountCombobox, mountSelect } from '/channel-controls.min.js';
import { mountPagination } from '/pagination.js';

const THEME_KEY = 'trendradar-theme';
const SVG_NS = 'http://www.w3.org/2000/svg';
const channelApi = '/api/v1/channels';
const collectionApi = '/api/v1/collection';
const runApi = `${collectionApi}/run`;
const CHANNELS_PER_PAGE = 20;

const table = document.querySelector('#channels');
const tableEmpty = document.querySelector('#table-empty');
const tableEmptyTitle = document.querySelector('#table-empty-title');
const tableEmptyDesc = document.querySelector('#table-empty-desc');
const channelStatus = document.querySelector('#status');
const pageError = document.querySelector('#page-error');
const pageErrorText = document.querySelector('#page-error-text');
const addChannel = document.querySelector('#add-channel');
const editFrequencies = document.querySelector('#edit-frequencies');
const collectAll = document.querySelector('#collect-all');
const collectStartIcon = document.querySelector('#collect-start-icon');
const collectStopIcon = document.querySelector('#collect-stop-icon');
const collectActionLabel = document.querySelector('#collect-action-label');
const collectionRunStatus = document.querySelector('#collection-run-status');
const collectionRunSummary = document.querySelector('#collection-run-summary');
const collectionProgressDialog = document.querySelector('#collection-progress-dialog');
const openCollectionProgress = document.querySelector('#open-collection-progress');
const closeCollectionProgress = document.querySelector('#close-collection-progress');
const drawerStopCollection = document.querySelector('#drawer-stop-collection');
const collectionRunMessage = document.querySelector('#collection-run-message');
const collectionRunCounts = document.querySelector('#collection-run-counts');
const collectionRunFeedback = document.querySelector('#collection-run-feedback');
const collectionRunResults = document.querySelector('#collection-run-results');
const collectionRunTasks = document.querySelector('#collection-run-tasks');
const collectionRunTaskList = document.querySelector('#collection-run-task-list');
const collectionRunPending = document.querySelector('#collection-run-pending');
const collectionRunPendingSummary = document.querySelector('#collection-run-pending-summary');
const collectionRunPendingList = document.querySelector('#collection-run-pending-list');
const collectionRunSkipped = document.querySelector('#collection-run-skipped');
const collectionRunSkippedSummary = document.querySelector('#collection-run-skipped-summary');
const collectionRunSkippedList = document.querySelector('#collection-run-skipped-list');

const statTotal = document.querySelector('#stat-total');
const statTotalSub = document.querySelector('#stat-total-sub');
const statRss = document.querySelector('#stat-rss');
const statRssSub = document.querySelector('#stat-rss-sub');
const statWebsite = document.querySelector('#stat-website');
const statWebsiteSub = document.querySelector('#stat-website-sub');
const statSearch = document.querySelector('#stat-search');
const statSearchSub = document.querySelector('#stat-search-sub');

const modeCards = {
  all: document.querySelector('#stat-card-all'),
  rss: document.querySelector('#stat-card-rss'),
  website: document.querySelector('#stat-card-website'),
  search: document.querySelector('#stat-card-search'),
};

const statusTabs = Array.from(document.querySelectorAll('#status-tabs .ui-tab'));
const tabCounts = {
  all: document.querySelector('#tab-count-all'),
  enabled: document.querySelector('#tab-count-enabled'),
  disabled: document.querySelector('#tab-count-disabled'),
};

const searchInput = document.querySelector('#channel-search');
const clearSearchBtn = document.querySelector('#clear-channel-search');
const searchKbd = document.querySelector('#channel-search-kbd');
const resetFiltersBtn = document.querySelector('#reset-filters');
const footerResetBtn = document.querySelector('#footer-reset');

const dialog = document.querySelector('#channel-dialog');
const form = document.querySelector('#channel-form');
const nameInput = document.querySelector('#channel-name');
const rssUrlInput = document.querySelector('#channel-rss-url');
const rssMaxInput = document.querySelector('#channel-rss-max');
const urlInput = document.querySelector('#channel-url');
const channelQueries = document.querySelector('#channel-queries');
const channelMaxVisits = document.querySelector('#channel-max-visits');
const channelLookbackDays = document.querySelector('#channel-lookback-days');
const closeDialogBtn = document.querySelector('#close-channel-dialog');
const cancelChannel = document.querySelector('#cancel-channel');
const saveChannel = document.querySelector('#save-channel');
const formError = document.querySelector('#channel-form-error');
const formErrorText = document.querySelector('#channel-form-error-text');

const frequencyDialog = document.querySelector('#frequency-dialog');
const frequencyForm = document.querySelector('#frequency-form');
const frequencyField = document.querySelector('#frequency-field');
const frequencyCustomField = document.querySelector('#frequency-custom-field');
const frequencyCustom = document.querySelector('#frequency-custom');
const frequencyLookbackField = document.querySelector('#frequency-lookback-field');
const frequencyLookbackDays = document.querySelector('#frequency-lookback-days');
const frequencyLookbackHint = document.querySelector('#frequency-lookback-hint');
const frequencySearchStatus = document.querySelector('#frequency-search-status');
const frequencyError = document.querySelector('#frequency-error');
const closeFrequencyDialog = document.querySelector('#close-frequency-dialog');
const saveFrequency = document.querySelector('#save-frequency');

const visitLimitDialog = document.querySelector('#visit-limit-dialog');
const visitLimitForm = document.querySelector('#visit-limit-form');
const visitLimitInput = document.querySelector('#visit-limit-input');
const visitLimitChannel = document.querySelector('#visit-limit-channel');
const visitLimitError = document.querySelector('#visit-limit-error');
const cancelVisitLimit = document.querySelector('#cancel-visit-limit');
const saveVisitLimit = document.querySelector('#save-visit-limit');

const deleteDialog = document.querySelector('#delete-dialog');
const deleteTitle = document.querySelector('#delete-dialog-title');
const deleteDesc = document.querySelector('#delete-dialog-desc');
const deleteError = document.querySelector('#delete-error');
const cancelDeleteBtn = document.querySelector('#cancel-delete');
const confirmDeleteBtn = document.querySelector('#confirm-delete');

const toastViewport = document.querySelector('#toast-viewport');
const themeToggle = document.querySelector('#theme-toggle');
const themeMeta = document.querySelector('meta[name="theme-color"]');

const channelKinds = {
  rss: 'RSS',
  website: 'Agent Browser',
  search: '联网搜索',
};

const taskStates = {
  pending: '等待执行',
  running: '采集中',
  finished: '已完成',
  partial: '部分完成',
  failed: '失败',
  skipped: '已跳过',
  stopped: '已停止',
};
const taskPhases = {
  opening: '正在打开网页',
  listing: '正在读取文章列表',
  detail: '正在核对文章详情',
  rss: '正在读取 RSS',
  search: '正在执行搜索',
  filtering: '正在按发布时间筛选',
  saving: '正在保存结果',
};
const taskTimeFormat = new Intl.DateTimeFormat('zh-CN', {
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});
const taskDateTimeFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
});

let allItems = [];
let channelPage = 1;
let searchCatalogReady = false;
let stateFilter = 'all';
let kindFilter = 'all';
let searchTerm = '';
let pendingDelete = null;
let busy = false;
let collectionSettings = null;
let defaultFrequencies = {};
let frequencyTasks = new Map();
let selectedFrequencyTarget = '';
let defaultMaxVisits = 100;
let defaultLookbackDays = 1;
let visitStats = {};
let visitTarget = null;
let manualJob = null;
let manualQueue = [];
let manualStopPending = false;
const manualSubmitting = new Set();
let manualSubmission = Promise.resolve();
let manualPoll = 0;
let manualPollVersion = 0;
const manualTaskSnapshots = new WeakMap();
const renderChannelPagination = mountPagination(document.querySelector('#channel-pager'), page => {
  if (busy) return;
  channelPage = page;
  renderTable();
});

const kindChoices = Object.entries(channelKinds).map(([value, label]) => ({value, label}));
const frequencyPresets = [
  {value: 'daily', label: '每天一次（自然日）'},
  {value: 'always', label: '每次触发都采集'},
  {value: '1h', label: '每 1 小时'},
  {value: '6h', label: '每 6 小时'},
  {value: '12h', label: '每 12 小时'},
  {value: '2d', label: '每 2 天'},
];
const frequencyChoices = [...frequencyPresets, {value: 'custom', label: '自定义间隔'}];
const frequencyTargetPlaceholder = '搜索默认设置、渠道或搜索主题';

const kindSelect = mountSelect(document.querySelector('#kind-select'), {
  id: 'kind-select-trigger',
  label: '按接入方式筛选',
  options: [{value: 'all', label: '全部方式'}, ...kindChoices],
  value: kindFilter,
  onValueChange(value) {
    kindFilter = value;
    refreshFilteredTable();
  },
});
const channelKind = mountSelect(document.querySelector('#channel-kind-control'), {
  id: 'channel-kind',
  options: kindChoices,
  value: 'website',
  onValueChange: updateChannelForm,
});
const channelFrequency = mountCombobox(document.querySelector('#channel-frequency-control'), {
  id: 'channel-frequency',
  options: frequencyPresets.map(({label, value}) => ({value, label: `${label} · ${value}`})),
  value: '',
  freeText: true,
  placeholder: '继承默认频率',
  descriptionId: 'channel-frequency-hint',
  emptyMessage: '可直接填写自定义间隔。',
});
const frequencyTarget = mountCombobox(document.querySelector('#frequency-target-control'), {
  id: 'frequency-target',
  options: [],
  value: '',
  disabled: true,
  placeholder: frequencyTargetPlaceholder,
  emptyMessage: '没有匹配的设置范围。',
  onValueChange: selectFrequencyTarget,
});
const frequencyValue = mountSelect(document.querySelector('#frequency-value-control'), {
  id: 'frequency-value',
  options: frequencyChoices,
  value: 'daily',
  disabled: true,
  descriptionId: 'frequency-hint',
  onValueChange: updateFrequencyInput,
});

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
  return item.enabled ? 'enabled' : 'disabled';
}

function stateLabel(state) {
  if (state === 'enabled') return '已启用';
  return '已停用';
}

async function requestJson(path = channelApi, method = 'GET', data) {
  const options = {method};
  if (data !== undefined) {
    options.headers = {'Content-Type': 'application/json'};
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  if (response.status === 401) {
    window.location.replace('/login?next=/channels');
    throw new Error('登录已过期，请重新登录。');
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '渠道操作失败，请重试。');
  return result;
}

function setBusy(value) {
  busy = value;
  addChannel.disabled = value;
  editFrequencies.disabled = value;
  saveChannel.disabled = value;
  channelKind.disabled = value;
  channelFrequency.disabled = value;
  cancelChannel.disabled = value;
  closeDialogBtn.disabled = value;
  cancelDeleteBtn.disabled = value;
  confirmDeleteBtn.disabled = value;
  closeFrequencyDialog.disabled = value;
  saveFrequency.disabled = value || !frequencyTasks.has(selectedFrequencyTarget);
  visitLimitInput.disabled = value;
  cancelVisitLimit.disabled = value;
  saveVisitLimit.disabled = value;
  frequencyTarget.disabled = value || !frequencyTasks.size;
  frequencyValue.disabled = value || frequencyField.hidden;
  updateFrequencyInput();
  frequencyLookbackDays.disabled = value || frequencyLookbackField.hidden;
  for (const control of table.querySelectorAll('button')) {
    control.disabled = value;
  }
  syncManualControls();
}

function manualRunActive(job) {
  return job?.state === 'running' || job?.state === 'stopping';
}

function manualRunStopping() {
  return manualStopPending || manualJob?.state === 'stopping';
}

function manualTargetState(target) {
  if (manualRunActive(manualJob) && `${manualJob.kind}:${manualJob.target_id}` === target) {
    return manualRunStopping() ? '正在停止' : '采集中';
  }
  if (manualQueue.some(job => `${job.kind}:${job.target_id}` === target)) return '排队中';
  if (manualSubmitting.has(target)) return '提交中';
  return '';
}

function syncManualControls() {
  const active = manualRunActive(manualJob);
  const stopping = manualRunStopping();
  const collectingAll = manualTargetState('all:');
  const showStop = active || stopping;
  collectAll.disabled = stopping || manualSubmitting.size > 0 || (!active && busy);
  collectAll.dataset.variant = showStop ? 'destructive' : 'default';
  collectStartIcon.toggleAttribute('hidden', showStop);
  collectStopIcon.toggleAttribute('hidden', !showStop);
  collectActionLabel.textContent = stopping ? '正在停止' : showStop ? '停止采集' : '立即采集全部';
  drawerStopCollection.hidden = !showStop;
  drawerStopCollection.disabled = collectAll.disabled;
  drawerStopCollection.textContent = stopping ? '正在停止' : '停止采集';
  for (const button of table.querySelectorAll('[data-collect]')) {
    const state = manualTargetState(button.dataset.collect);
    button.disabled = busy || stopping || Boolean(collectingAll || state);
    button.textContent = state || '立即采集';
    button.setAttribute('aria-label', `${button.textContent} ${button.dataset.channelName}`);
  }
}

function addTaskTime(container, label, timestamp) {
  if (!timestamp) return;
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return;
  const time = document.createElement('time');
  time.dateTime = date.toISOString();
  time.title = taskDateTimeFormat.format(date);
  const displayTime = date.toDateString() === new Date().toDateString() ? taskTimeFormat.format(date) : time.title;
  time.textContent = `${label} ${displayTime}`;
  container.append(time);
}

function createManualTaskRow(task) {
  const row = document.createElement('li');
  row.className = 'collection-task';
  row.dataset.state = task.state;
  const header = document.createElement('div');
  header.className = 'collection-task-header';
  const name = document.createElement('strong');
  name.textContent = task.label || task.id;
  const badge = document.createElement('span');
  badge.className = 'ui-badge collection-task-badge';
  badge.textContent = taskStates[task.state] || '状态未知';
  header.append(name, badge);
  row.append(header);

  const details = [];
  if (task.state === 'running' && taskPhases[task.phase]) details.push(taskPhases[task.phase]);
  if (Number.isInteger(task.pages)) details.push(`列表 ${task.pages} 页`);
  if (Number.isInteger(task.detail_pages)) details.push(`详情 ${task.detail_pages} 篇`);
  if (Number.isInteger(task.visits)) details.push(`访问 ${task.visits} 次`);
  if (Number.isInteger(task.queries)) {
    const queryCount = Number.isInteger(task.total_queries) ? `${task.queries}/${task.total_queries}` : task.queries;
    details.push(`搜索 ${queryCount} 个关键词`);
  }
  if (Number.isInteger(task.items)) details.push(`结果 ${task.items} 条`);
  if (task.stop_reason === 'window_covered_inferred') details.push('根据已读日期顺序提前停止');
  if (details.length) {
    const progress = document.createElement('p');
    progress.className = 'collection-task-detail';
    progress.textContent = details.join(' · ');
    row.append(progress);
  }

  const dates = document.createElement('div');
  dates.className = 'collection-task-times';
  addTaskTime(dates, '开始', task.started_at);
  if (task.state === 'running' && task.updated_at !== task.started_at) {
    addTaskTime(dates, '更新', task.updated_at);
  }
  if (task.state !== 'skipped' || task.started_at) addTaskTime(dates, '结束', task.finished_at);
  if (dates.childElementCount) row.append(dates);

  if (task.error && task.error !== '用户已停止采集，任务尚未启动') {
    const error = document.createElement('p');
    error.className = 'collection-task-error';
    error.textContent = task.error;
    row.append(error);
  }
  return row;
}

function renderManualTasks(list, tasks) {
  const previous = manualTaskSnapshots.get(list) || [];
  const snapshots = tasks.map(task => JSON.stringify(task));
  for (const [index, task] of tasks.entries()) {
    if (snapshots[index] === previous[index]) continue;
    const row = createManualTaskRow(task);
    const oldRow = list.children[index];
    if (oldRow) oldRow.replaceWith(row);
    else list.append(row);
  }
  while (list.childElementCount > tasks.length) list.lastElementChild.remove();
  manualTaskSnapshots.set(list, snapshots);
}

function setCollectionText(element, message) {
  if (element.textContent !== message) element.textContent = message;
}

function showManualStatus({job, queued = [], recent_jobs = []}) {
  if (job?.id !== manualJob?.id && !manualRunActive(manualJob)) {
    collectionRunPending.open = false;
    collectionRunSkipped.open = false;
  }
  manualJob = job;
  manualQueue = queued;
  syncManualControls();
  collectionRunStatus.hidden = !job;
  if (!job) {
    if (collectionProgressDialog.open) collectionProgressDialog.close();
    return;
  }
  const earlierJobs = recent_jobs.filter(run => !run.stopped_by || run.stopped_by !== job?.id);
  const stoppedQueue = recent_jobs.filter(run => run.stopped_by && run.stopped_by === job?.id);
  const tasks = [...earlierJobs, job, ...stoppedQueue, ...queued].flatMap(run => run?.tasks || []);
  const pending = tasks.filter(task => task.state === 'pending');
  const skipped = tasks.filter(task => task.state === 'skipped');
  const current = tasks.filter(task => task.state === 'running' || task.state === 'stopped');
  const completed = tasks.filter(task => ['finished', 'partial', 'failed'].includes(task.state));
  const executed = [...current, ...completed];
  const active = current.find(task => task.state === 'running');
  const counts = {};
  for (const task of tasks) counts[task.state] = (counts[task.state] || 0) + 1;
  const outcomes = [
    ['finished', '完成'], ['partial', '部分完成'], ['failed', '失败'], ['stopped', '停止'], ['skipped', '跳过'],
  ].filter(([state]) => counts[state]).map(([state, label]) => `${label} ${counts[state]} 项`);
  collectionRunTasks.hidden = !tasks.length;
  collectionRunTaskList.hidden = !executed.length;
  collectionRunPending.hidden = !pending.length;
  collectionRunSkipped.hidden = !skipped.length;
  setCollectionText(collectionRunPendingSummary, `等待执行 ${pending.length} 项`);
  setCollectionText(collectionRunSkippedSummary, `已跳过 ${skipped.length} 项`);
  renderManualTasks(collectionRunTaskList, executed);
  renderManualTasks(collectionRunPendingList, pending);
  renderManualTasks(collectionRunSkippedList, skipped);

  const labels = {
    running: '采集中',
    stopping: '正在停止',
    stopped: '已停止',
    finished: '已完成',
    busy: '已有采集运行',
    failed: '采集有失败',
  };
  const message = [labels[job.state]];
  const summary = [labels[job.state]];
  if (job.state === 'running') {
    if (tasks.length) summary.push(`${completed.length}/${tasks.length} 项已处理`);
    if (active) {
      message.push(active.label || active.id);
      if (taskPhases[active.phase]) message.push(taskPhases[active.phase]);
    }
  } else if (!manualRunActive(job)) {
    summary.push(...outcomes);
  }
  const drawerCounts = [...outcomes];
  if (pending.length) drawerCounts.push(`等待 ${pending.length} 项`);
  setCollectionText(collectionRunSummary, summary.join(' · '));
  setCollectionText(collectionRunMessage, message.join(' · '));
  setCollectionText(collectionRunCounts, drawerCounts.join(' · '));
  collectionRunCounts.hidden = !drawerCounts.length;
  collectionRunResults.hidden = !['finished', 'failed', 'stopped'].includes(job.state);
}

async function pollManualJob() {
  clearTimeout(manualPoll);
  const version = ++manualPollVersion;
  try {
    const status = await requestJson(runApi);
    if (version !== manualPollVersion || manualSubmitting.size || manualStopPending) return;
    const finished = manualRunActive(manualJob)
      && (manualJob.id !== status.job?.id || !manualRunActive(status.job));
    showManualStatus(status);
    if (finished) {
      const settings = await requestJson(collectionApi).catch(() => null);
      if (settings) {
        visitStats = settings.visit_stats ?? {};
        renderTable();
      }
    }
  } catch {
    if (version !== manualPollVersion) return;
    if (manualRunActive(manualJob)) {
      setCollectionText(collectionRunMessage, '暂时无法读取采集状态，正在重试');
    }
  }
  if (version === manualPollVersion && manualRunActive(manualJob)) {
    manualPoll = setTimeout(pollManualJob, 1500);
  }
}

function startManualCollection(kind, id = '') {
  const target = `${kind}:${id}`;
  if (busy || manualRunStopping() || manualTargetState('all:') || manualTargetState(target)
    || (kind === 'all' && (manualRunActive(manualJob) || collectAll.disabled))) return;
  manualSubmitting.add(target);
  manualPollVersion++;
  clearTimeout(manualPoll);
  syncManualControls();
  manualSubmission = manualSubmission.then(async () => {
    try {
      showManualStatus(await requestJson(runApi, 'POST', id ? {kind, id} : {kind}));
    } catch (error) {
      showToast(error.message, 'destructive');
    } finally {
      manualSubmitting.delete(target);
      syncManualControls();
      if (!manualSubmitting.size) pollManualJob();
    }
  });
}

async function stopManualCollection() {
  if (manualJob?.state !== 'running' || manualRunStopping() || manualSubmitting.size) return;
  const id = manualJob.id;
  manualStopPending = true;
  manualPollVersion++;
  clearTimeout(manualPoll);
  syncManualControls();
  collectionRunFeedback.hidden = true;
  try {
    showManualStatus(await requestJson(`${runApi}/stop`, 'POST', {id}));
  } catch (error) {
    if (collectionProgressDialog.open) {
      collectionRunFeedback.textContent = error.message;
      collectionRunFeedback.hidden = false;
    } else {
      showToast(error.message, 'destructive');
    }
  } finally {
    manualStopPending = false;
    syncManualControls();
    pollManualJob();
  }
}

function renderSkeleton() {
  const fragment = document.createDocumentFragment();
  for (let i = 0; i < 6; i++) {
    const row = document.createElement('tr');
    row.setAttribute('aria-hidden', 'true');
    const widths = ['sk-w-40', 'sk-w-20', 'sk-w-24', 'sk-w-20', 'sk-w-20', 'sk-w-16', 'sk-w-16', 'sk-w-16'];
    widths.forEach((cls, idx) => {
      const cell = row.insertCell();
      if (idx >= 6) cell.className = 'col-center';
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
  const rssItems = allItems.filter(item => item.kind === 'rss');
  const webItems = allItems.filter(item => item.kind === 'website');
  const webEnabled = webItems.filter(item => item.enabled).length;
  const rssEnabled = rssItems.filter(item => item.enabled).length;
  const searchTotal = total - webItems.length - rssItems.length;
  const searchEnabled = enabled - webEnabled - rssEnabled;

  statTotal.textContent = String(total);
  statTotalSub.textContent = `${enabled} 个已启用`;
  statRss.textContent = String(rssItems.length);
  statRssSub.textContent = `${rssEnabled} 个已启用`;
  statWebsite.textContent = String(webItems.length);
  statWebsiteSub.textContent = `${webEnabled} 个已启用`;
  statSearch.textContent = searchCatalogReady ? String(searchTotal) : '—';
  statSearchSub.textContent = searchCatalogReady ? `${searchEnabled} 个已启用` : '读取搜索主题失败';

  tabCounts.all.textContent = String(total);
  tabCounts.enabled.textContent = String(enabled);
  tabCounts.disabled.textContent = String(total - enabled);

  for (const [mode, card] of Object.entries(modeCards)) {
    card.dataset.active = String(kindFilter === mode && stateFilter === 'all');
  }
}

function syncFilterControls() {
  for (const tab of statusTabs) {
    tab.setAttribute('aria-selected', String(tab.dataset.state === stateFilter));
  }
  kindSelect.value = kindFilter;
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
  const matches = filteredItems();
  const pages = Math.max(1, Math.ceil(matches.length / CHANNELS_PER_PAGE));
  channelPage = Math.min(channelPage, pages);
  const offset = (channelPage - 1) * CHANNELS_PER_PAGE;
  const visible = matches.slice(offset, offset + CHANNELS_PER_PAGE);
  const isFiltered = stateFilter !== 'all' || kindFilter !== 'all' || searchTerm.length > 0;
  const rows = document.createDocumentFragment();

  for (const item of visible) {
    const row = document.createElement('tr');
    const state = channelState(item);
    const parsedHome = safeHttpUrl(item.homepage);
    const parsedSource = safeHttpUrl(item.source_url ?? item.homepage);

    // 来源
    const sourceWrap = document.createElement('div');
    sourceWrap.className = 'channel-source';
    if (parsedSource) {
      const link = document.createElement('a');
      link.className = 'channel-link';
      link.href = parsedSource.href;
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
    if (parsedHome) {
      const hostEl = document.createElement('span');
      hostEl.className = 'channel-host';
      hostEl.textContent = parsedHome.hostname;
      hostEl.title = item.id;
      sourceWrap.append(hostEl);
    }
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
    kindBadge.textContent = channelKinds[item.kind];
    row.insertCell().append(kindBadge);

    const timing = document.createElement('div');
    timing.className = 'channel-timing';
    const frequencyButton = document.createElement('button');
    frequencyButton.type = 'button';
    frequencyButton.className = 'ui-btn';
    frequencyButton.dataset.variant = 'outline';
    frequencyButton.dataset.size = 'xs';
    const frequency = item.frequency ?? defaultFrequencies[item.kind];
    frequencyButton.textContent = frequency ? frequencyLabel(frequency) : '继承默认频率';
    if (!item.frequency) frequencyButton.title = inheritedFrequencyLabel(item.kind);
    frequencyButton.setAttribute('aria-label', `修改 ${item.name} 的采集频率`);
    frequencyButton.addEventListener('click', () => openFrequencyDialog(`${item.kind}:${item.id}`));

    const lookbackButton = document.createElement('button');
    lookbackButton.type = 'button';
    lookbackButton.className = 'ui-btn';
    lookbackButton.dataset.variant = 'outline';
    lookbackButton.dataset.size = 'xs';
    lookbackButton.textContent = `最近 ${item.lookback_days ?? defaultLookbackDays} 天`;
    lookbackButton.setAttribute('aria-label', `修改 ${item.name} 的文章时效`);
    if (item.inherits_lookback) lookbackButton.title = '继承默认文章时效';
    lookbackButton.addEventListener('click', () => openFrequencyDialog(`${item.kind}:${item.id}`, true));
    timing.append(frequencyButton, lookbackButton);
    row.insertCell().append(timing);

    const visitWrap = document.createElement('div');
    visitWrap.className = 'channel-source';
    const lastVisit = visitStats[`${item.kind}:${item.id}`];
    const count = document.createElement('span');
    count.className = 'channel-host';
    count.textContent = lastVisit
      ? `上次 ${lastVisit.visits}/${lastVisit.limit}${lastVisit.limit_reached ? ' · 已截断' : ''}`
      : '暂无记录';
    if (lastVisit) count.title = lastVisit.collected_at;
    const visitButton = document.createElement('button');
    visitButton.type = 'button';
    visitButton.className = 'ui-btn';
    visitButton.dataset.variant = 'outline';
    visitButton.dataset.size = 'xs';
    visitButton.textContent = `上限 ${item.max_visits ?? defaultMaxVisits}`;
    visitButton.setAttribute('aria-label', `修改 ${item.name} 的访问上限`);
    visitButton.addEventListener('click', () => openVisitLimit(item));
    visitWrap.append(count, visitButton);
    row.insertCell().append(visitWrap);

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
    const actionCell = row.insertCell();
    actionCell.className = 'col-center';
    const actions = document.createElement('div');
    actions.className = 'channel-actions';
    actionCell.append(actions);
    const collect = document.createElement('button');
    collect.type = 'button';
    collect.className = 'ui-btn';
    collect.dataset.variant = 'secondary';
    collect.dataset.size = 'sm';
    collect.dataset.collect = `${item.kind}:${item.id}`;
    collect.dataset.channelName = item.name;
    collect.addEventListener('click', () => startManualCollection(item.kind, item.id));
    actions.append(collect);
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'ui-btn';
    remove.dataset.variant = 'destructive-ghost';
    remove.dataset.size = 'sm';
    remove.textContent = '删除';
    remove.setAttribute('aria-label', `删除 ${item.name}`);
    remove.addEventListener('click', () => openDeleteDialog(item));
    actions.append(remove);
    rows.append(row);
    if (item.kind === 'search') {
      const globalControl = document.createElement('span');
      globalControl.className = 'channel-host';
      globalControl.textContent = '全局控制';
      switchCell.append(globalControl);
      continue;
    }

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
    toggle.title = nextLabel;
    toggle.addEventListener('click', () => {
      editChannel(path, 'PATCH', {enabled: !item.enabled}, `已${nextLabel}「${item.name}」`);
    });
    switchCell.append(toggle);
  }

  table.replaceChildren(rows);
  syncManualControls();

  const showEmpty = matches.length === 0;
  tableEmpty.hidden = !showEmpty;
  if (showEmpty) {
    tableEmptyTitle.textContent = allItems.length === 0 ? '暂无采集渠道' : '没有匹配的渠道';
    tableEmptyDesc.textContent = allItems.length === 0
      ? '通过「新增渠道」添加 RSS 订阅、网站或搜索主题。'
      : '尝试调整状态标签、接入方式或搜索关键词。';
    resetFiltersBtn.hidden = !isFiltered;
  }

  const enabledCount = allItems.filter(item => item.enabled).length;
  if (pages > 1) {
    channelStatus.textContent = `显示第 ${offset + 1}–${offset + visible.length} 个，共 ${matches.length} 个渠道`;
  } else {
    channelStatus.textContent = isFiltered
      ? `显示 ${matches.length} / ${allItems.length} 个渠道（${enabledCount} 个已启用）`
      : `共 ${allItems.length} 个渠道，${enabledCount} 个已启用`;
  }
  channelStatus.removeAttribute('data-error');
  renderChannelPagination(channelPage, pages, !showEmpty);
  footerResetBtn.hidden = !isFiltered;
}

async function fetchCatalog(revealId) {
  const [{items}, settings] = await Promise.all([
    requestJson(),
    requestJson(collectionApi).catch(() => null),
  ]);
  searchCatalogReady = Array.isArray(settings?.search_topics);
  if (settings) updateDefaultFrequencies(settings);
  defaultMaxVisits = settings?.default_max_visits ?? defaultMaxVisits;
  defaultLookbackDays = settings?.default_lookback_days ?? defaultLookbackDays;
  visitStats = settings?.visit_stats ?? visitStats;
  allItems = [
    ...items.filter(item => item.kind === 'website' || item.kind === 'rss'),
    ...(settings?.search_topics ?? []).map(topic => ({
      ...topic, kind: 'search', category: '搜索主题', enabled: settings.search_enabled,
    })),
  ];
  if (revealId) {
    const index = filteredItems().findIndex(item => item.id === revealId);
    channelPage = index < 0 ? 1 : Math.floor(index / CHANNELS_PER_PAGE) + 1;
  }
  syncFilterControls();
  renderTable();
}

async function loadCatalog() {
  setBusy(true);
  showPageError();
  channelStatus.textContent = '正在读取渠道…';
  if (!allItems.length) {
    tableEmpty.hidden = true;
    renderSkeleton();
  }
  try {
    await fetchCatalog();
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
  if (method === 'DELETE') deleteError.hidden = true;
  let changedItem;
  try {
    changedItem = (await requestJson(path, method, data)).item;
  } catch (error) {
    if (method === 'POST') {
      showFormError(error.message);
    } else if (method === 'DELETE') {
      deleteError.textContent = error.message;
      deleteError.hidden = false;
    } else {
      showPageError(error.message);
      showToast(error.message, 'destructive');
    }
    setBusy(false);
    return;
  }
  if (method === 'POST') {
    dialog.close();
    kindFilter = data.kind;
    stateFilter = 'all';
    searchTerm = '';
    searchInput.value = '';
  }
  if (method === 'DELETE') {
    pendingDelete = null;
    deleteDialog.close();
  }
  showToast(message);
  try {
    await fetchCatalog(method === 'POST' ? changedItem?.id : undefined);
  } catch {
    showPageError(`${message}，请重新加载页面查看最新清单。`);
  } finally {
    setBusy(false);
  }
}

function updateChannelForm() {
  const kind = channelKind.value;
  channelFrequency.update({placeholder: inheritedFrequencyLabel(kind)});
  for (const [type, fieldset] of [
    ['rss', '#channel-rss-fields'], ['website', '#channel-website-fields'], ['search', '#channel-search-fields'],
  ]) {
    const group = form.querySelector(fieldset);
    group.hidden = kind !== type;
    for (const input of group.querySelectorAll('input, textarea')) {
      input.disabled = group.hidden;
    }
  }
  rssUrlInput.required = kind === 'rss';
  urlInput.required = kind === 'website';
  channelQueries.required = kind === 'search';
  nameInput.placeholder = {rss: '例如：机构公告订阅', website: '例如：国际能源署 IEA', search: '例如：储能政策'}[kind];
  showFormError();
}

function openVisitLimit(item) {
  if (busy) return;
  visitTarget = item;
  visitLimitChannel.textContent = item.name;
  visitLimitInput.value = String(item.max_visits ?? defaultMaxVisits);
  visitLimitError.hidden = true;
  visitLimitDialog.showModal();
  visitLimitInput.focus();
}

async function submitVisitLimit(event) {
  event.preventDefault();
  if (busy || !visitTarget) return;
  const item = visitTarget;
  const max_visits = visitLimitInput.valueAsNumber;
  if (!Number.isSafeInteger(max_visits) || max_visits < 1) {
    visitLimitError.textContent = '访问上限须为正整数';
    visitLimitError.hidden = false;
    return;
  }
  const path = item.kind === 'search' ? collectionApi : `${channelApi}/${encodeURIComponent(item.id)}`;
  const data = item.kind === 'search' ? {max_visits, topic_id: item.id} : {max_visits};
  setBusy(true);
  visitLimitError.hidden = true;
  try {
    await requestJson(path, 'PATCH', data);
    item.max_visits = max_visits;
    renderTable();
    visitLimitDialog.close();
    showToast(`已保存「${item.name}」的访问上限`);
  } catch (error) {
    visitLimitError.textContent = error.message;
    visitLimitError.hidden = false;
  } finally {
    setBusy(false);
  }
}

function frequencyLabel(value) {
  if (value === 'daily') return '每天一次';
  if (value === 'always') return '每次触发';
  const units = {m: '分钟', h: '小时', d: '天'};
  return `每 ${value.slice(0, -1)} ${units[value.at(-1)]}`;
}

function updateDefaultFrequencies(settings) {
  defaultFrequencies = Object.fromEntries(kindChoices.map(({value}) => [
    value, settings.default_frequencies?.[value] ?? settings.default_frequency,
  ]));
}

function inheritedFrequencyLabel(kind) {
  const value = defaultFrequencies[kind];
  return value ? `继承默认频率（${frequencyLabel(value)}）` : '继承默认频率';
}

function showFrequencyError(message = '') {
  frequencyError.textContent = message;
  frequencyError.hidden = !message;
}

function updateFrequencyInput() {
  const custom = !frequencyField.hidden && frequencyValue.value === 'custom';
  frequencyCustomField.hidden = !custom;
  frequencyCustom.disabled = busy || !custom;
  frequencyCustom.required = custom;
}

function selectFrequencyTarget(key) {
  const task = frequencyTasks.get(key);
  if (!task) return;
  selectedFrequencyTarget = key;
  frequencyTarget.value = key;
  frequencyField.hidden = task.scope === 'default-lookback';
  frequencyValue.disabled = busy || frequencyField.hidden;
  if (!frequencyField.hidden) {
    const options = task.scope === 'default-frequency'
      ? frequencyChoices
      : [{value: 'inherit', label: inheritedFrequencyLabel(task.kind)}, ...frequencyChoices];
    const value = task.frequency ?? 'inherit';
    const preset = options.some(option => option.value === value);
    frequencyValue.update({options, value: preset ? value : 'custom'});
    frequencyCustom.value = preset ? '' : value;
  }
  frequencyLookbackField.hidden = task.scope === 'default-frequency';
  frequencyLookbackDays.disabled = busy || frequencyLookbackField.hidden;
  const isDefaultLookback = task.scope === 'default-lookback';
  frequencyLookbackDays.required = isDefaultLookback;
  if (!frequencyLookbackField.hidden) {
    const inheritedDays = collectionSettings?.default_lookback_days ?? defaultLookbackDays;
    frequencyLookbackDays.value = task.inherits_lookback ? '' : String(task.lookback_days ?? inheritedDays);
    frequencyLookbackDays.placeholder = isDefaultLookback ? '' : `继承默认（${inheritedDays} 天）`;
    frequencyLookbackHint.textContent = isDefaultLookback
      ? '从采集开始时往前计算，1 天等于 24 小时。'
      : `从采集开始时往前计算，1 天等于 24 小时。留空继承默认的 ${inheritedDays} 天。`;
  }
  updateFrequencyInput();
  showFrequencyError();
}

function renderFrequencyTargets(target) {
  frequencyTasks = new Map();
  if (collectionSettings) {
    for (const {value: kind, label} of kindChoices) {
      frequencyTasks.set(`default-frequency:${kind}`, {
        scope: 'default-frequency', kind, group: '默认设置', label: `${label} 默认频率`,
        frequency: defaultFrequencies[kind],
      });
    }
    frequencyTasks.set('default-lookback', {
      scope: 'default-lookback', group: '默认设置', label: '全局文章时效',
      lookback_days: collectionSettings.default_lookback_days,
    });
  }
  const groups = [
    ['RSS', allItems.filter(item => item.kind === 'rss'), 'rss'],
    ['Agent Browser', allItems.filter(item => item.kind === 'website'), 'website'],
    ['联网搜索', collectionSettings?.search_topics ?? [], 'search'],
  ];
  for (const [group, tasks, kind] of groups) {
    for (const task of tasks) {
      frequencyTasks.set(`${kind}:${task.id}`, {...task, scope: 'channel', kind, group, label: task.name});
    }
  }
  const options = Array.from(frequencyTasks, ([value, task]) => ({
    value,
    label: task.label,
    group: task.group,
    keywords: [task.category, safeHttpUrl(task.homepage)?.hostname, task.id].filter(Boolean).join(' '),
  }));
  frequencyTarget.update({options, placeholder: frequencyTargetPlaceholder});
  const key = frequencyTasks.has(target) ? target : frequencyTasks.keys().next().value;
  if (key) selectFrequencyTarget(key);
}

async function openFrequencyDialog(target = 'default-frequency:rss', focusLookback = false) {
  if (busy) return;
  collectionSettings = null;
  frequencyTasks.clear();
  selectedFrequencyTarget = '';
  frequencyTarget.update({options: [], value: '', placeholder: '正在读取…'});
  frequencyField.hidden = true;
  frequencyLookbackField.hidden = true;
  frequencySearchStatus.textContent = '';
  frequencyLookbackDays.value = '';
  frequencyLookbackDays.placeholder = '';
  frequencyLookbackHint.textContent = '';
  showFrequencyError();
  setBusy(true);
  frequencyDialog.showModal();
  try {
    collectionSettings = await requestJson(collectionApi);
    updateDefaultFrequencies(collectionSettings);
    if (collectionSettings.search_topics === null) {
      frequencySearchStatus.textContent = '无法读取联网搜索任务，请检查搜索任务文件。';
    } else if (!collectionSettings.search_enabled) {
      frequencySearchStatus.textContent = '联网搜索当前已停用，可预先保存采集设置。';
    }
    renderFrequencyTargets(target);
  } catch (error) {
    renderFrequencyTargets(target);
    showFrequencyError(error.message);
  } finally {
    setBusy(false);
    if (frequencyTasks.size) {
      if (focusLookback && !frequencyLookbackField.hidden) frequencyLookbackDays.focus();
      else frequencyTarget.focus();
    }
  }
}

async function submitFrequency(event) {
  event.preventDefault();
  const task = frequencyTasks.get(selectedFrequencyTarget);
  if (busy || !task) return;
  let path = collectionApi;
  const payload = {};
  if (task.scope !== 'default-lookback') {
    const value = frequencyValue.value;
    payload.frequency = value === 'inherit' ? null : value === 'custom' ? frequencyCustom.value.trim() : value;
  }
  if (task.scope !== 'default-frequency') {
    const days = frequencyLookbackDays.value === '' ? null : frequencyLookbackDays.valueAsNumber;
    if (days !== null && (!Number.isSafeInteger(days) || days < 1)) {
      showFrequencyError('文章时效须为正整数天数');
      return;
    }
    payload.lookback_days = days;
  }
  if (task.scope === 'default-frequency') {
    payload.kind = task.kind;
  } else if (task.scope === 'channel') {
    if (task.kind === 'search') payload.topic_id = task.id;
    else path = `${channelApi}/${encodeURIComponent(task.id)}`;
  }
  setBusy(true);
  showFrequencyError();
  try {
    await requestJson(path, 'PATCH', payload);
    frequencyDialog.close();
    showToast(task.name ? `已保存「${task.name}」的采集设置` : '已保存默认采集设置');
    await fetchCatalog().catch(() => showPageError('采集设置已保存，请刷新页面查看最新值。'));
  } catch (error) {
    showFrequencyError(error.message);
  } finally {
    setBusy(false);
  }
}

function openDeleteDialog(item) {
  if (busy) return;
  pendingDelete = item;
  deleteTitle.textContent = `删除「${item.name}」？`;
  deleteDesc.textContent = item.kind === 'search'
    ? '删除后，后续采集将跳过此搜索主题。已采集的内容会保留。'
    : '删除后将从渠道清单移除该来源，下一轮采集不再抓取。此操作无法撤销。';
  confirmDeleteBtn.textContent = item.kind === 'search' ? '删除搜索主题' : '删除渠道';
  deleteError.hidden = true;
  deleteDialog.showModal();
  cancelDeleteBtn.focus();
}

function resetFilters() {
  stateFilter = 'all';
  kindFilter = 'all';
  searchTerm = '';
  searchInput.value = '';
  refreshFilteredTable();
}

function refreshFilteredTable() {
  channelPage = 1;
  syncFilterControls();
  renderTable();
}

// Tabs & Stat Cards
for (const tab of statusTabs) {
  tab.addEventListener('click', () => {
    stateFilter = tab.dataset.state;
    refreshFilteredTable();
  });
}

for (const [mode, card] of Object.entries(modeCards)) {
  card.addEventListener('click', () => {
    stateFilter = 'all';
    kindFilter = mode;
    refreshFilteredTable();
  });
}

// Search
searchInput.addEventListener('input', () => {
  searchTerm = searchInput.value.trim();
  refreshFilteredTable();
});

clearSearchBtn.addEventListener('click', () => {
  searchInput.value = '';
  searchTerm = '';
  refreshFilteredTable();
  searchInput.focus();
});

resetFiltersBtn.addEventListener('click', resetFilters);
footerResetBtn.addEventListener('click', resetFilters);

// Dialogs & Actions
collectAll.addEventListener('click', () => {
  if (manualRunActive(manualJob)) stopManualCollection();
  else startManualCollection('all');
});
openCollectionProgress.addEventListener('click', () => {
  collectionRunFeedback.hidden = true;
  collectionProgressDialog.showModal();
  openCollectionProgress.setAttribute('aria-expanded', 'true');
});
closeCollectionProgress.addEventListener('click', () => collectionProgressDialog.close());
collectionProgressDialog.addEventListener('close', () => {
  openCollectionProgress.setAttribute('aria-expanded', 'false');
  openCollectionProgress.focus();
});
collectionProgressDialog.addEventListener('click', event => {
  if (event.target === collectionProgressDialog) collectionProgressDialog.close();
});
drawerStopCollection.addEventListener('click', stopManualCollection);
editFrequencies.addEventListener('click', () => openFrequencyDialog());
frequencyForm.addEventListener('submit', submitFrequency);
closeFrequencyDialog.addEventListener('click', () => frequencyDialog.close());
frequencyDialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
frequencyDialog.addEventListener('click', event => {
  if (!busy && event.target === frequencyDialog) frequencyDialog.close();
});
visitLimitForm.addEventListener('submit', submitVisitLimit);
cancelVisitLimit.addEventListener('click', () => visitLimitDialog.close());
visitLimitDialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });

addChannel.addEventListener('click', () => {
  form.reset();
  channelKind.value = kindFilter === 'all' ? 'website' : kindFilter;
  channelFrequency.value = '';
  channelMaxVisits.value = String(defaultMaxVisits);
  channelLookbackDays.value = String(defaultLookbackDays);
  updateChannelForm();
  dialog.showModal();
  channelKind.focus();
});

cancelChannel.addEventListener('click', () => dialog.close());
closeDialogBtn.addEventListener('click', () => dialog.close());
dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); });
dialog.addEventListener('click', event => {
  if (!busy && event.target === dialog) dialog.close();
});

form.addEventListener('submit', event => {
  event.preventDefault();
  const data = {
    name: nameInput.value.trim(),
    kind: channelKind.value,
    max_visits: channelMaxVisits.valueAsNumber,
    lookback_days: channelLookbackDays.valueAsNumber,
  };
  if (!Number.isSafeInteger(data.max_visits) || data.max_visits < 1) {
    showFormError('访问上限须为正整数');
    return;
  }
  if (!Number.isSafeInteger(data.lookback_days) || data.lookback_days < 1) {
    showFormError('文章时效须为正整数天数');
    return;
  }
  if (data.lookback_days === defaultLookbackDays) delete data.lookback_days;
  if (data.kind === 'rss') {
    data.url = rssUrlInput.value.trim();
    if (rssMaxInput.value !== '') data.max_items = Number(rssMaxInput.value);
  } else if (data.kind === 'website') {
    data.url = urlInput.value.trim();
  } else {
    data.queries = channelQueries.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
  }
  if (channelFrequency.value.trim()) {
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
  const api = item.kind === 'search' ? `${collectionApi}/search-topics` : channelApi;
  const path = `${api}/${encodeURIComponent(item.id)}`;
  editChannel(path, 'DELETE', undefined, `已删除「${item.name}」`);
});

// Global shortcuts
document.addEventListener('keydown', event => {
  if (dialog.open || deleteDialog.open || frequencyDialog.open || visitLimitDialog.open || collectionProgressDialog.open) return;
  const tag = document.activeElement?.tagName;
  if (event.key === '/' && !event.metaKey && !event.ctrlKey && !event.altKey && tag !== 'INPUT' && tag !== 'TEXTAREA') {
    event.preventDefault();
    searchInput.focus();
    searchInput.select();
  } else if (event.key === 'Escape' && document.activeElement === searchInput) {
    if (searchInput.value) {
      searchInput.value = '';
      searchTerm = '';
      refreshFilteredTable();
    } else {
      searchInput.blur();
    }
  }
});

initTheme();
loadCatalog();
pollManualJob();
