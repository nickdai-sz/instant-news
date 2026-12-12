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
const statusEl = document.querySelector('#status');
const updatedEl = document.querySelector('#updated');
const records = document.querySelector('#records');
const empty = document.querySelector('#empty');
const emptyTitle = document.querySelector('#empty-title');
const emptyDesc = document.querySelector('#empty-desc');
const pager = document.querySelector('#pager');
const previous = document.querySelector('#previous');
const next = document.querySelector('#next');
const pageNumbers = document.querySelector('#page-numbers');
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

const META_LINE_RE = /^\*\*([^*：:]{1,12})[：:]\*\*\s*(.+)$/;
const SECTION_LINE_RE = /^(?:📊|📰|🆕|🔍|📋|✨)\s+\*\*(.+?)\*\*(.*)$/;
const GROUP_LINE_RE = /^(?:📌\s*(?:\[\d+\/\d+\]\s*)?)?\*\*(.+?)\*\*\s*(?:[：:]\s*(.+)|(\(\d+\s*条\)[：:]?))$/;
const LINK_RE = /\[((?:[^[\]]|\[[^[\]]*\])+)\]\((https?:\/\/[^\s)]+(?:\([^\s)]*\)[^\s)]*)*)\)/g;

let query = '';
let page = 1;
let totalPages = 1;
let request;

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

function appendInlineMarkdown(container, text) {
  let cursor = 0;
  LINK_RE.lastIndex = 0;
  let match;
  while ((match = LINK_RE.exec(text)) !== null) {
    if (match.index > cursor) {
      appendStyledSpan(container, text.slice(cursor, match.index));
    }
    const href = safeHttpUrl(match[2]);
    if (href) {
      const link = document.createElement('a');
      link.className = 'body-article-link';
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      link.textContent = match[1];
      container.append(link);
    } else {
      container.append(match[0]);
    }
    cursor = match.index + match[0].length;
  }
  if (cursor < text.length) {
    appendStyledSpan(container, text.slice(cursor));
  }
}

function appendStyledSpan(container, text) {
  const cleaned = text.replace(/\*\*([^*]+)\*\*/g, '$1');
  if (cleaned) container.append(cleaned);
}

function renderArticle(article) {
  const section = document.createElement('section');
  section.className = 'structured-article';
  const heading = document.createElement('h3');
  const url = safeHttpUrl(article.url);
  if (url) {
    const link = document.createElement('a');
    link.className = 'body-article-link';
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = article.title;
    heading.append(link);
  } else {
    heading.textContent = article.title;
  }
  section.append(heading);
  const metadata = document.createElement('dl');
  for (const [label, value] of [['URL', article.url], ['来源', article.source], ['作者', article.author], ['摘要', article.summary]]) {
    if (!value) continue;
    const term = document.createElement('dt');
    term.textContent = label;
    const detail = document.createElement('dd');
    detail.textContent = value;
    metadata.append(term, detail);
  }
  section.append(metadata);
  if (article.content) {
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = article.content_truncated ? '正文（已截断）' : '全文';
    const text = document.createElement('p');
    text.textContent = article.content;
    details.append(summary, text);
    section.append(details);
  }
  return section;
}

function renderContent(record, item) {
  const annotations = (item.article_badges ?? []).filter(({method}) => methodLabels.has(method));
  const summaryBadges = record.querySelector('.record-badges');
  for (const method of new Set(annotations.map(({method}) => method))) {
    summaryBadges.append(sourceBadge(method));
  }

  const lineAnnotations = annotations.filter(({line}) => Number.isInteger(line));
  const countBadge = record.querySelector('.record-count');
  if (lineAnnotations.length > 0) {
    countBadge.textContent = `${lineAnnotations.length} 条资讯`;
    countBadge.hidden = false;
  }

  const methodsByLine = new Map(lineAnnotations.map(({line, method}) => [line, method]));
  const metaChips = record.querySelector('.record-meta-chips');
  const body = record.querySelector('.record-body');
  const rawPre = record.querySelector('.record-raw');
  rawPre.textContent = item.content;

  const lines = item.article ? [] : item.content.split('\n');
  const fragment = document.createDocumentFragment();
  if (item.article) fragment.append(renderArticle(item.article));
  let inHeaderMeta = true;

  lines.forEach((rawLine, index) => {
    const trimmed = rawLine.trim();
    if (!trimmed) return;

    const lineMethod = methodsByLine.get(index);
    const metaMatch = inHeaderMeta && !lineMethod ? META_LINE_RE.exec(trimmed) : null;
    if (metaMatch && metaChips.children.length < 6) {
      const chip = document.createElement('span');
      chip.className = 'meta-chip';
      const label = document.createElement('span');
      label.className = 'meta-chip-label';
      label.textContent = metaMatch[1];
      const value = document.createElement('span');
      value.className = 'meta-chip-value';
      value.textContent = metaMatch[2].trim();
      chip.append(label, value);
      metaChips.append(chip);
      return;
    }
    inHeaderMeta = false;

    const sectionMatch = !lineMethod ? SECTION_LINE_RE.exec(trimmed) : null;
    if (sectionMatch) {
      const heading = document.createElement('div');
      heading.className = 'body-section';
      heading.textContent = `${sectionMatch[1]}${sectionMatch[2] || ''}`.trim();
      fragment.append(heading);
      return;
    }

    const groupMatch = !lineMethod ? GROUP_LINE_RE.exec(trimmed) : null;
    if (groupMatch) {
      const group = document.createElement('div');
      group.className = 'body-group';
      const suffix = groupMatch[2] || groupMatch[3] || '';
      group.textContent = suffix ? `${groupMatch[1]} · ${suffix.replace(/[：:]$/, '')}` : groupMatch[1];
      fragment.append(group);
      return;
    }

    if (lineMethod || (/^\d+\.\s+/.test(trimmed) && LINK_RE.test(trimmed))) {
      LINK_RE.lastIndex = 0;
      const row = document.createElement('div');
      row.className = 'body-article';
      if (lineMethod) row.append(sourceBadge(lineMethod));
      const content = document.createElement('span');
      appendInlineMarkdown(content, trimmed.replace(/^\d+\.\s+/, ''));
      row.append(content);
      fragment.append(row);
      return;
    }

    if (/^\s{3,}/.test(rawLine) || /^(?:作者|摘要)[：:]/.test(trimmed)) {
      const detail = document.createElement('p');
      detail.className = 'body-detail';
      detail.textContent = trimmed.replace(/^#+\s*/, '');
      fragment.append(detail);
      return;
    }

    const p = document.createElement('p');
    p.className = 'body-line';
    appendInlineMarkdown(p, trimmed);
    fragment.append(p);
  });

  if (!fragment.childNodes.length) {
    const p = document.createElement('p');
    p.className = 'body-line';
    p.textContent = item.content;
    fragment.append(p);
  }
  body.replaceChildren(fragment);

  const modeBtn = record.querySelector('.record-mode-btn');
  modeBtn.addEventListener('click', () => {
    const showingRaw = !rawPre.hidden;
    rawPre.hidden = showingRaw;
    body.hidden = !showingRaw;
    modeBtn.textContent = showingRaw ? '查看原文' : '排版视图';
  });

  const copyBtn = record.querySelector('.record-copy-btn');
  copyBtn.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(item.content);
      copyBtn.textContent = '已复制';
      showToast('已复制推送正文到剪贴板');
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

function buildPageList(current, total) {
  if (total <= 7) return Array.from({length: total}, (_, i) => i + 1);
  const pages = new Set([1, total, current - 1, current, current + 1].filter(n => n >= 1 && n <= total));
  const sorted = Array.from(pages).sort((a, b) => a - b);
  const result = [];
  for (let i = 0; i < sorted.length; i++) {
    if (i > 0 && sorted[i] - sorted[i - 1] > 1) result.push('ellipsis');
    result.push(sorted[i]);
  }
  return result;
}

function renderPagination(current, total) {
  pager.hidden = total <= 1;
  previous.disabled = current <= 1;
  next.disabled = current >= total;
  const fragment = document.createDocumentFragment();
  for (const entry of buildPageList(current, total)) {
    if (entry === 'ellipsis') {
      const span = document.createElement('span');
      span.className = 'ui-page-ellipsis';
      span.textContent = '…';
      span.setAttribute('aria-hidden', 'true');
      fragment.append(span);
      continue;
    }
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'ui-btn ui-page-btn';
    button.dataset.variant = entry === current ? 'outline' : 'ghost';
    button.dataset.size = 'icon';
    button.textContent = String(entry);
    button.setAttribute('aria-label', `第 ${entry} 页`);
    if (entry === current) {
      button.setAttribute('aria-current', 'page');
    } else {
      button.addEventListener('click', () => loadResults(entry));
    }
    fragment.append(button);
  }
  pageNumbers.replaceChildren(fragment);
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
  page = data.page;
  totalPages = data.pages;
  const openIds = new Set(Array.from(records.querySelectorAll('details[open]'), item => item.dataset.id));
  const fragment = document.createDocumentFragment();

  data.items.forEach((item, index) => {
    const record = template.content.firstElementChild.cloneNode(true);
    record.dataset.id = String(item.id);
    record.open = openIds.size ? openIds.has(String(item.id)) : index === 0 && page === 1;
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
    : `共 ${data.total} 条推送记录`;
  updatedEl.textContent = `刷新于 ${clockFmt.format(new Date())}`;

  empty.hidden = data.total !== 0;
  if (data.total === 0) {
    emptyTitle.textContent = term ? '没有匹配的推送记录' : '暂无推送记录';
    emptyDesc.textContent = term
      ? `未找到包含「${term}」的标题或正文，请尝试其他关键词。`
      : '收到新的 Webhook 推送后会自动显示在这里。';
    resetSearch.hidden = !term;
  }

  renderPagination(page, totalPages);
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
    const response = await fetch(`/api/deliveries?${params}`, {signal: controller.signal});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (request === controller) renderResults(data, term);
  } catch (error) {
    if (request !== controller || error.name === 'AbortError') return;
    records.replaceChildren();
    statusEl.textContent = '读取失败，请点击「刷新记录」重试。';
    statusEl.setAttribute('data-error', '');
    showToast('推送记录读取失败', 'destructive');
    updateToggleAllLabel();
  } finally {
    if (request === controller) {
      records.removeAttribute('aria-busy');
      refresh.disabled = false;
      refreshIcon.classList.remove('ui-spin');
    }
  }
}

form.addEventListener('submit', event => {
  event.preventDefault();
  query = keyword.value.trim();
  page = 1;
  loadResults(page);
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
previous.addEventListener('click', () => loadResults(page - 1));
next.addEventListener('click', () => loadResults(page + 1));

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
