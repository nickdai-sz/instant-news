import { mountPagination } from '/pagination.js';

const THEME_KEY = 'trendradar-theme';
const SVG_NS = 'http://www.w3.org/2000/svg';

const form = document.querySelector('#search-form');
const keyword = document.querySelector('#keyword');
const clearSearch = document.querySelector('#clear-search');
const searchKbd = document.querySelector('#search-kbd');
const resetSearch = document.querySelector('#reset-search');
const refresh = document.querySelector('#refresh');
const refreshIcon = document.querySelector('#refresh-icon');
const toggleAllBtn = document.querySelector('#toggle-all');
const viewButtons = document.querySelectorAll('[data-view]');
const statusEl = document.querySelector('#status');
const updatedEl = document.querySelector('#updated');
const records = document.querySelector('#records');
const empty = document.querySelector('#empty');
const emptyTitle = document.querySelector('#empty-title');
const emptyDesc = document.querySelector('#empty-desc');
const template = document.querySelector('#record-template');
const toastViewport = document.querySelector('#toast-viewport');
const themeToggle = document.querySelector('#theme-toggle');
const themeMeta = document.querySelector('meta[name="theme-color"]');

const timestampFmt = new Intl.DateTimeFormat('zh-CN', {dateStyle: 'medium', timeStyle: 'short'});
const fullTimestampFmt = new Intl.DateTimeFormat('zh-CN', {dateStyle: 'full', timeStyle: 'medium'});
const clockFmt = new Intl.DateTimeFormat('zh-CN', {timeStyle: 'medium'});

const methodLabels = new Map([
  ['rss', 'RSS'],
  ['website', 'Agent Browser'],
  ['search', '联网搜索'],
  ['hotlist', '热榜'],
  ['unknown', '未标注'],
]);

const META_LINE_RE = /^(总新闻|热榜|RSS|联网搜索|独立展示|AI 分析|类型|时间|最热话题)[：:]\s*(.+)$/;
const SECTION_LINE_RE = /^(?:📊|📰|🆕|🔍|📋)\s+(.+?)\s+\((共\s*\d+\s*条)\)$/;
const TOPIC_LINE_RE = /^(?:📌|📈|🔥)\s*(?:\[\d+\/\d+\]\s*)?(.+?)\s*[：:]\s*(\d+\s*条)$/;
const SOURCE_LINE_RE = /^(.+?)\s+\((\d+\s*条)\)[：:]$/;
const LINK_RE = /\[((?:[^[\]]|\[[^[\]]*\])+)\]\((https?:\/\/(?:[^\s()]|\([^\s()]*\))+)\)/gi;
const ARTICLE_TIME_RE = /(?:^|\s)(?:-\s+)?((?:\d{2,4}-\d{2}(?:-\d{2})?\s+)?\d{2}:\d{2}(?::\d{2})?(?:\s*[~～]\s*\d{2}:\d{2})?)(?=\s|$)/;
const articleColumns = ['序号', '标题', '渠道', '来源', '时间', '内容'];
const sectionMethods = new Map([
  ['RSS 订阅统计', 'rss'],
  ['RSS 本次新增', 'rss'],
  ['联网搜索结果', 'search'],
  ['联网搜索本次新增', 'search'],
  ['热点词汇统计', 'hotlist'],
  ['热点新闻统计', 'hotlist'],
  ['本次新增热点新闻', 'hotlist'],
]);

let query = '';
let request;
let view = new URLSearchParams(window.location.search).get('view') === 'articles' ? 'articles' : 'deliveries';
const renderPagination = mountPagination(document.querySelector('#pager'), loadResults);

function updateView() {
  const catalog = view === 'articles';
  for (const button of viewButtons) button.setAttribute('aria-pressed', String(button.dataset.view === view));
  keyword.placeholder = catalog ? '搜索文章标题、来源或正文…' : '搜索推送标题或正文关键词…';
  records.setAttribute('aria-label', catalog ? '采集文章' : '推送记录');
}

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
  close.append(svgIcon('M18 6 6 18', 'm6 6 12 12'));
  close.addEventListener('click', () => toast.remove());

  toast.append(body, close);
  toastViewport.append(toast);
  while (toastViewport.children.length > 3) toastViewport.firstElementChild.remove();
  window.setTimeout(() => toast.remove(), 3200);
}

function svgIcon(...paths) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('class', 'ui-icon ui-icon-xs');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  for (const d of paths) {
    const path = document.createElementNS(SVG_NS, 'path');
    path.setAttribute('d', d);
    svg.append(path);
  }
  return svg;
}

function safeHttpUrl(raw) {
  try {
    const parsed = new URL(raw);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.href : null;
  } catch {
    return null;
  }
}

function sourceBadge(method) {
  const badge = document.createElement('span');
  badge.className = 'ui-badge';
  badge.dataset.method = method;
  badge.textContent = methodLabels.get(method) || method;
  return badge;
}

function articleLink(title, url) {
  const href = safeHttpUrl(url);
  if (!href) return document.createTextNode(title);
  const link = document.createElement('a');
  link.className = 'body-article-link';
  link.href = href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.textContent = title;
  return link;
}

function stripBold(text) {
  return text.replace(/\*\*([^*]+)\*\*/g, '$1');
}

function appendInlineMarkdown(container, text) {
  let cursor = 0;
  for (const match of text.matchAll(LINK_RE)) {
    container.append(stripBold(text.slice(cursor, match.index)), articleLink(match[1], match[2]));
    cursor = match.index + match[0].length;
  }
  container.append(stripBold(text.slice(cursor)));
}

function readArticleLine(numbered, link, method, sourceGroup, platformGroup) {
  const [, number, line] = numbered;
  const prefix = link ? line.slice(0, link.index).trim() : line;
  const source = /^\[([^\]]+)\](?:\s+|$)/.exec(prefix);
  const titleStart = prefix.slice(source?.[0].length ?? 0).trim();
  const isNew = titleStart.startsWith('🆕');
  const title = link ? link[1] : titleStart.replace(/^🆕\s*/, '');
  const tail = link ? stripBold(line.slice(link.index + link[0].length)).replace(/`/g, '').trim() : '';
  const timestamp = ARTICLE_TIME_RE.exec(tail);
  const metadata = timestamp
    ? [tail.slice(0, timestamp.index).trim(), tail.slice(timestamp.index + timestamp[0].length).trim()]
    : [tail];
  if (platformGroup && source) metadata.unshift('话题 ' + source[1]);

  return {
    number, method, title, isNew, url: link?.[2],
    source: platformGroup || source?.[1] || sourceGroup,
    time: timestamp?.[1], metadata: metadata.filter(Boolean).join(' · '), details: [],
  };
}

function parseReport(content, methodsByLine, defaultMethod) {
  const overview = [];
  const blocks = [];
  let articles;
  let article;
  let notes;
  let section = '';
  let sourceGroup = '';
  let platformGroup = '';
  let inAnalysis = false;
  let inHeader = true;

  content.split('\n').forEach((rawLine, index) => {
    const line = rawLine.trim();
    if (!line) {
      if (notes) notes.lines.push('');
      return;
    }

    const plain = stripBold(line);
    if (inHeader) {
      const batch = /^\[第\s+(\d+\/\d+)\s+批次\]$/.exec(plain);
      const dedup = /^本批次去重后收录\s+(\d+\s*条)$/.exec(plain);
      const field = META_LINE_RE.exec(plain);
      if (batch || dedup || field) {
        overview.push(batch ? ['批次', batch[1]] : dedup ? ['去重后收录', dedup[1]] : [field[1], field[2]]);
        return;
      }
      if (/^---+$/.test(plain)) return;
      inHeader = false;
    }

    const heading = SECTION_LINE_RE.exec(plain);
    const topic = !inAnalysis && TOPIC_LINE_RE.exec(plain);
    const group = !inAnalysis && section && SOURCE_LINE_RE.exec(plain);
    if (heading || topic || group) {
      if (!articles) {
        articles = {rows: []};
        blocks.push(articles);
      }
      if (heading) {
        section = heading[1];
        inAnalysis = false;
      }
      sourceGroup = group ? group[1] : '';
      platformGroup = topic && section === '热点新闻统计' ? topic[1] : '';
      const [, label, count] = heading || topic || group;
      articles.rows.push({heading: label + ' · ' + count, section: Boolean(heading)});
      article = notes = null;
      return;
    }

    const detail = /^(作者|摘要)[：:]\s*(.*)$/.exec(line);
    if (article && (detail || /^\s{3,}/.test(rawLine))) {
      article.details.push(detail ? [detail[1], detail[2]] : ['', line.replace(/^#+\s+/, '')]);
      return;
    }

    const numbered = !inAnalysis && /^(\d+)\.\s+(.+)$/.exec(line);
    const method = methodsByLine.get(index);
    const link = numbered ? numbered[2].matchAll(LINK_RE).next().value : null;
    const articleLink = link && /^(?:\[[^\]]+\]\s*)?(?:🆕\s*)?$/.test(numbered[2].slice(0, link.index).trim()) ? link : null;
    if (numbered && (method || section || articleLink)) {
      if (!articles) {
        articles = {rows: []};
        blocks.push(articles);
      }
      article = readArticleLine(numbered, articleLink, method || sectionMethods.get(section) || defaultMethod, sourceGroup, platformGroup);
      articles.rows.push(article);
      notes = null;
      return;
    }

    const analysis = /^✨\s+(AI .+)$/.exec(plain);
    const footer = /^>\s*更新时间[：:]/.test(plain);
    if (!notes || analysis || (inAnalysis && footer)) {
      notes = {heading: analysis?.[1] || '推送内容', lines: []};
      blocks.push(notes);
    }
    if (!analysis) notes.lines.push(line.replace(/^>\s*/, ''));
    if (analysis || footer) {
      inAnalysis = Boolean(analysis);
      section = sourceGroup = platformGroup = '';
    }
    article = articles = null;
  });

  return {overview, blocks};
}

function createRecordTable(columns, kind, label) {
  const wrapper = document.createElement('div');
  wrapper.className = 'record-table-scroll record-table-' + kind;
  if (kind !== 'text') wrapper.tabIndex = 0;
  const table = document.createElement('table');
  table.className = 'record-table';
  if (label) table.setAttribute('aria-label', label);
  const headings = table.createTHead().insertRow();
  for (const column of columns) {
    const heading = document.createElement('th');
    heading.scope = 'col';
    heading.textContent = column;
    headings.append(heading);
  }
  const tbody = table.createTBody();
  wrapper.append(table);
  return {wrapper, tbody};
}

function appendArticleRow(tbody, article) {
  const row = tbody.insertRow();
  row.insertCell().textContent = article.number;
  const title = row.insertCell();
  title.className = 'record-article-title';
  title.append(articleLink(article.title, article.url));
  if (article.isNew || article.metadata) {
    const metadata = document.createElement('div');
    metadata.className = 'record-article-meta';
    metadata.textContent = [article.isNew ? '新增' : '', article.metadata].filter(Boolean).join(' · ');
    title.append(metadata);
  }
  row.insertCell().append(sourceBadge(article.method || 'unknown'));
  row.insertCell().textContent = article.source || '—';
  const time = row.insertCell();
  time.className = 'record-article-time';
  time.textContent = article.time || '—';

  const content = row.insertCell();
  content.className = 'record-article-content';
  for (const [label, value] of article.details) {
    const paragraph = document.createElement('p');
    if (label) {
      const field = document.createElement('strong');
      field.textContent = label + ' ';
      paragraph.append(field);
    }
    paragraph.append(value);
    content.append(paragraph);
  }
  if (article.content) {
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = article.content_truncated ? '正文（已截断）' : '全文';
    const text = document.createElement('p');
    text.textContent = article.content;
    details.append(summary, text);
    content.append(details);
  }
  if (!content.hasChildNodes()) content.textContent = '—';
}

function renderContent(record, item) {
  const annotations = (item.article_badges ?? []).filter(({method}) => methodLabels.has(method));
  const methods = new Set(annotations.map(({method}) => method));
  const defaultMethod = annotations.find(({line}) => line === null)?.method || 'unknown';
  const methodsByLine = new Map(annotations.map(({line, method}) => [line, method]));
  const {overview, blocks} = item.article ? {
    overview: [],
    blocks: [{rows: [{
      ...item.article,
      number: '1',
      time: item.article.published_at,
      details: [['作者', item.article.author], ['摘要', item.article.summary]].filter(([, value]) => value),
    }]}],
  } : parseReport(item.content, methodsByLine, defaultMethod);

  const fragment = document.createDocumentFragment();
  if (overview.length) {
    const {wrapper, tbody} = createRecordTable(overview.map(([label]) => label), 'overview', '报告概览');
    const row = tbody.insertRow();
    for (const [, value] of overview) row.insertCell().textContent = value;
    fragment.append(wrapper);
  }

  let articleCount = 0;
  for (const block of blocks) {
    if (!block.rows) {
      const {wrapper, tbody} = createRecordTable([block.heading], 'text');
      const cell = tbody.insertRow().insertCell();
      cell.className = 'record-table-note';
      appendInlineMarkdown(cell, block.lines.join('\n').trim().replace(/\n{3,}/g, '\n\n'));
      fragment.append(wrapper);
      continue;
    }

    const {wrapper, tbody} = createRecordTable(articleColumns, 'articles', '推送资讯');
    for (const entry of block.rows) {
      if (entry.heading) {
        const row = tbody.insertRow();
        row.className = entry.section ? 'record-table-section' : 'record-table-group';
        const heading = document.createElement('th');
        heading.colSpan = articleColumns.length;
        heading.textContent = entry.heading;
        row.append(heading);
      } else {
        appendArticleRow(tbody, entry);
        methods.add(entry.method);
        articleCount++;
      }
    }
    fragment.append(wrapper);
  }

  const summaryBadges = record.querySelector('.record-badges');
  for (const method of methods) summaryBadges.append(sourceBadge(method));
  if (item.sources) {
    const deliveryBadge = document.createElement('span');
    deliveryBadge.className = 'ui-badge';
    deliveryBadge.dataset.variant = 'secondary';
    deliveryBadge.textContent = item.delivered ? '已入收件箱' : '暂无入箱记录';
    summaryBadges.append(deliveryBadge);
  }

  const countBadge = record.querySelector('.record-count');
  if (articleCount > 0) {
    countBadge.textContent = articleCount + ' 条资讯';
    countBadge.hidden = false;
  }

  const body = record.querySelector('.record-body');
  const rawPre = record.querySelector('.record-raw');
  if (item.sources) {
    const sources = document.createElement('p');
    sources.textContent = '来源：' + item.sources.map(({method, source}) => `${methodLabels.get(method) || '未标注'} · ${source}`).join('、');
    fragment.prepend(sources);
  }
  body.replaceChildren(fragment);
  rawPre.textContent = item.content;

  const modeBtn = record.querySelector('.record-mode-btn');
  modeBtn.addEventListener('click', () => {
    const showingRaw = !rawPre.hidden;
    rawPre.hidden = showingRaw;
    body.hidden = !showingRaw;
    modeBtn.textContent = showingRaw ? '查看原文' : '表格视图';
  });

  const copyBtn = record.querySelector('.record-copy-btn');
  copyBtn.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(item.content);
      copyBtn.textContent = '已复制';
      showToast('已复制正文到剪贴板');
      window.setTimeout(() => { copyBtn.textContent = '复制'; }, 1600);
    } catch {
      showToast('无法访问剪贴板，请切换原文后手动复制', 'destructive');
    }
  });
}

function updateToggleAllLabel() {
  const items = Array.from(records.querySelectorAll('details.record-card'));
  toggleAllBtn.hidden = items.length === 0;
  if (!items.length) return;
  const allOpen = items.every(item => item.open);
  toggleAllBtn.textContent = allOpen ? '全部折叠' : '全部展开';
}

function renderSkeleton() {
  const fragment = document.createDocumentFragment();
  for (let i = 0; i < 4; i++) {
    const card = document.createElement('div');
    card.className = 'skeleton-card';
    card.setAttribute('aria-hidden', 'true');
    const left = document.createElement('div');
    left.className = 'ui-skeleton sk-h-4 sk-w-56';
    const right = document.createElement('div');
    right.className = 'ui-skeleton sk-h-4 sk-w-24';
    card.append(left, right);
    fragment.append(card);
  }
  records.replaceChildren(fragment);
}

function syncSearchDecorations() {
  const hasValue = keyword.value.length > 0;
  clearSearch.hidden = !hasValue;
  searchKbd.hidden = hasValue;
}

function renderResults(data, term) {
  const catalog = view === 'articles';
  const openIds = new Set(Array.from(records.querySelectorAll('details.record-card[open]'), item => item.dataset.id));
  const fragment = document.createDocumentFragment();

  data.items.forEach(item => {
    const record = template.content.firstElementChild.cloneNode(true);
    record.dataset.id = String(item.id);
    record.open = openIds.has(String(item.id));
    record.querySelector('.record-title').textContent = item.title;
    renderContent(record, item);
    const date = new Date(item.received_at);
    const time = record.querySelector('time');
    time.dateTime = item.received_at;
    time.textContent = timestampFmt.format(date);
    time.title = fullTimestampFmt.format(date);
    record.addEventListener('toggle', updateToggleAllLabel);
    fragment.append(record);
  });
  records.replaceChildren(fragment);

  statusEl.textContent = term
    ? `关键词「${term}」命中 ${data.total} 条记录`
    : `共 ${data.total} 条${catalog ? '采集文章' : '推送记录'}`;
  updatedEl.textContent = `刷新于 ${clockFmt.format(new Date())}`;

  empty.hidden = data.total !== 0;
  if (data.total === 0) {
    const label = catalog ? '采集文章' : '推送记录';
    emptyTitle.textContent = term ? `没有匹配的${label}` : `暂无${label}`;
    emptyDesc.textContent = term
      ? `未找到包含「${term}」的标题或正文，请尝试其他关键词。`
      : catalog ? '采集完成后，文章和来源会显示在这里。' : '收到新的 Webhook 推送后会自动显示在这里。';
    resetSearch.hidden = !term;
  }

  renderPagination(data.page, data.pages, data.total > 0);
  updateToggleAllLabel();
}

async function loadResults(targetPage) {
  request?.abort();
  const controller = new AbortController();
  request = controller;
  const term = query;
  const params = new URLSearchParams({q: term, page: targetPage});
  statusEl.textContent = '正在读取记录…';
  statusEl.removeAttribute('data-error');
  records.setAttribute('aria-busy', 'true');
  refresh.disabled = true;
  refreshIcon.classList.add('ui-spin');
  if (!records.querySelector('details.record-card')) {
    empty.hidden = true;
    renderSkeleton();
  }

  try {
    const endpoint = view === 'articles' ? '/api/v1/articles' : '/api/deliveries';
    const response = await fetch(`${endpoint}?${params}`, {signal: controller.signal});
    if (response.status === 401) {
      window.location.replace('/login');
      return;
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (request === controller) renderResults(data, term);
  } catch (error) {
    if (request !== controller || error.name === 'AbortError') return;
    records.replaceChildren();
    statusEl.textContent = '读取失败，请点击「刷新记录」重试。';
    statusEl.setAttribute('data-error', '');
    showToast('记录读取失败', 'destructive');
    renderPagination(1, 1, false);
    updateToggleAllLabel();
  } finally {
    if (request === controller) {
      records.removeAttribute('aria-busy');
      refresh.disabled = false;
      refreshIcon.classList.remove('ui-spin');
    }
  }
}

for (const button of viewButtons) {
  button.addEventListener('click', () => {
    if (view === button.dataset.view) return;
    view = button.dataset.view;
    const url = new URL(window.location.href);
    if (view === 'articles') url.searchParams.set('view', view);
    else url.searchParams.delete('view');
    window.history.replaceState(null, '', url);
    records.replaceChildren();
    updateView();
    loadResults(1);
  });
}
updateView();

form.addEventListener('submit', event => {
  event.preventDefault();
  query = keyword.value.trim();
  loadResults(1);
});

keyword.addEventListener('input', syncSearchDecorations);

clearSearch.addEventListener('click', () => {
  keyword.value = '';
  syncSearchDecorations();
  if (query) {
    query = '';
    loadResults(1);
  }
  keyword.focus();
});

resetSearch.addEventListener('click', () => {
  keyword.value = '';
  query = '';
  syncSearchDecorations();
  loadResults(1);
});

toggleAllBtn.addEventListener('click', () => {
  const items = Array.from(records.querySelectorAll('details.record-card'));
  const shouldOpen = !items.every(item => item.open);
  for (const item of items) item.open = shouldOpen;
  updateToggleAllLabel();
});

refresh.addEventListener('click', () => loadResults(1));

document.addEventListener('keydown', event => {
  const tag = document.activeElement?.tagName;
  if (event.key === '/' && !event.metaKey && !event.ctrlKey && !event.altKey && tag !== 'INPUT' && tag !== 'TEXTAREA') {
    event.preventDefault();
    keyword.focus();
    keyword.select();
  } else if (event.key === 'Escape' && document.activeElement === keyword) {
    if (keyword.value) {
      keyword.value = '';
      syncSearchDecorations();
      if (query) {
        query = '';
        loadResults(1);
      }
    } else {
      keyword.blur();
    }
  }
});

initTheme();
syncSearchDecorations();
loadResults(1);
