"""Browser snapshots with stable references for structured model decisions."""


_DOM = """
const text = node => (node.innerText ?? node.textContent ?? '').trim();
const visible = node => node.getClientRects().length > 0 && getComputedStyle(node).visibility === 'visible';
const selector = element => {
    const path = [];
    for (let node = element; node; node = node.parentElement) {
        const index = node.parentElement ? [...node.parentElement.children].indexOf(node) + 1 : 1;
        path.unshift(`${node.localName}:nth-child(${index})`);
    }
    return path.join(' > ');
};
const markup = node => [node.localName, node.id, typeof node.className === 'string' ? node.className : '']
    .filter(Boolean).join(' ').slice(0, 140);
const sample = value => value.length <= 260 ? value : value.slice(0, 200) + '\\n…\\n' + value.slice(-55);
const page = () => ({
    url: location.href,
    title: document.title,
    status: performance.getEntriesByType('navigation')[0]?.responseStatus || 0
});
"""


LISTING_VIEW = """(scopeSelector, nextSelector) => {
""" + _DOM + r"""
    const scopes = scopeSelector ? [...document.querySelectorAll(scopeSelector)].filter(visible) : [document.body];
    const bySelector = nextSelector ? [...document.querySelectorAll(nextSelector)].filter(visible) : [];
    const controls = [...document.querySelectorAll('a[href], button, [role="button"], [role="link"], input, [onclick], [aria-current], span')];
    const headLinks = [...document.querySelectorAll('head link[rel~="next"][href]')];
    const entries = [];
    const groups = [];
    const groupIds = new Map();
    for (const node of new Set([...controls, ...headLinks, ...bySelector])) {
        const headLink = headLinks.includes(node);
        if (!headLink && !visible(node)) continue;
        const selected = bySelector.includes(node);
        const href = typeof node.href === 'string' ? node.href : '';
        const input = node.localName === 'input' && ['text', 'number', 'search'].includes(node.type);
        const besideControls = node.localName === 'span' &&
            node.parentElement?.querySelector(':scope > a[href], :scope > button, :scope > input, :scope > [role="button"]');
        const marker = node.hasAttribute('aria-current') || besideControls ||
            (node.localName === 'span' && /^\s*\p{Decimal_Number}+\s*$/u.test(text(node)));
        const interactive = selected || node.matches('a[href], button, [role="button"], [role="link"], [onclick], input[type="submit"], input[type="button"]') ||
            (node.localName === 'span' && !node.querySelector('a,button,input,[role="button"]') && getComputedStyle(node).cursor === 'pointer');
        if (!headLink && !input && !marker && !interactive) continue;
        const form = node.closest('form');
        const available = !node.closest('[disabled], [aria-disabled="true"]') && !node.readOnly &&
            (!form || (form.method === 'get' && new URL(form.action).origin === location.origin));
        const group = [];
        for (let parent = node.parentElement; parent && parent !== document.body && group.length < 3; parent = parent.parentElement) {
            if (!groupIds.has(parent)) {
                const id = groups.length + 1;
                groupIds.set(parent, id);
                groups.push({id, markup: markup(parent), text: sample(text(parent))});
            }
            group.push(groupIds.get(parent));
        }
        const caption = text(node);
        const accessibleName = node.getAttribute('aria-label') || node.title || '';
        entries.push({
            id: entries.length + 1, selector: headLink ? '' : selector(node), href, kind: input ? 'input' : 'element',
            enabled: Boolean(available && (headLink || input || interactive)), selected,
            in_scope: !headLink && scopes.some(scope => scope.contains(node)), group,
            label: sample((/[\p{L}\p{N}]/u.test(caption) ? caption : accessibleName || caption) || (interactive && !input ? node.value : '') || ''),
            markup: markup(node), landmark: node.closest('main, article, nav, header, footer, aside')?.localName || '',
            rel: node.getAttribute('rel') || '', current: node.getAttribute('aria-current') || ''
        });
    }
    return JSON.stringify({...page(), entries, groups, scope_found: scopes.length > 0});
}"""


LISTING_SNAPSHOT = """(itemSelector, dateSelector, scopeSelector, nextSelector) => {
""" + _DOM + r"""
    const valid = query => {
        if (!query) return true;
        try { document.querySelector(query); return true; } catch (_) { return false; }
    };
    const selectors = {itemSelector, dateSelector, scopeSelector, nextSelector};
    const invalid = Object.keys(selectors).find(key => !valid(selectors[key]))
        || (dateSelector && !itemSelector ? 'dateSelector' : '');
    const listing = JSON.parse((""" + LISTING_VIEW + r""")(
        valid(scopeSelector) ? scopeSelector : '', valid(nextSelector) ? nextSelector : ''
    ));
    const empty = {
        ...listing, html: document.documentElement.outerHTML.slice(0, 8000000),
        articles: [], articles_scoped: false, article_scope: 'unscoped',
        publication_descending: false
    };
    if (invalid) return JSON.stringify({...empty, article_scope: 'invalid', article_scope_error: invalid});

    const chrome = 'nav, footer, aside, [role="navigation"], [role="complementary"]';
    const visibleList = query => [...document.querySelectorAll(query)].filter(visible);
    const scopes = scopeSelector ? visibleList(scopeSelector) : [document.body];
    const inScope = node => scopes.some(scope => scope.contains(node));
    const publicationNodes = [
        '[itemprop~="datePublished"]', 'time.published',
        '[data-published-at]', '[data-date-published]', '[data-published]'
    ].join(',');
    const editingNodes = '[itemprop~="dateModified"], [itemprop~="dateUpdated"], .updated, .modified';
    const dateValue = node => [
        node.getAttribute('datetime'), node.getAttribute('content'),
        node.getAttribute('data-published-at'), node.getAttribute('data-date-published'),
        node.getAttribute('data-published'), text(node)
    ].find(value => value && value.trim())?.trim() || '';
    const articleType = 'article, [role="article"], [itemtype$="/Article"], [itemtype$="/NewsArticle"], [itemtype$="/BlogPosting"]';
    const heading = 'h1, h2, h3, h4, h5, h6, [itemprop~="headline"]';
    const articleLink = row => {
        const anchors = row.matches('a[href]') ? [row] : [...row.querySelectorAll('a[href]')];
        const links = new Map();
        for (const anchor of anchors) {
            const href = anchor.getAttribute('href')?.trim();
            if (!href || href.startsWith('#') || !visible(anchor) || anchor.closest(chrome)) continue;
            let url;
            try { url = new URL(anchor.href); } catch (_) { continue; }
            if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) continue;
            if (url.href === location.href || url.href.split('#')[0] === location.href.split('#')[0]) continue;
            if (anchor.matches('[rel~="next"], [rel~="prev"]')) continue;
            const title = text(anchor) || anchor.getAttribute('title')?.trim() || anchor.getAttribute('aria-label')?.trim();
            if (!title) continue;
            const semantic = anchor.matches('[rel~="bookmark"], [itemprop~="url"], [itemprop~="mainEntityOfPage"]');
            const headingAncestor = anchor.closest(heading);
            const inHeading = (headingAncestor && row.contains(headingAncestor)) || anchor.querySelector(heading);
            const score = Number(semantic) * 2 + Number(Boolean(inHeading)) * 3;
            const previous = links.get(url.href);
            if (!previous || score > previous.score) links.set(url.href, {url: url.href, title, score});
        }
        const ordered = [...links.values()].sort((left, right) => right.score - left.score);
        if (ordered.length > 1 && ordered[0].score === ordered[1].score) return null;
        return ordered[0] || null;
    };
    const marker = row => {
        const marked = ['data-pinned', 'data-sticky'].some(name => {
            const value = row.getAttribute(name);
            return value !== null && !/^(?:0|false|no)$/i.test(value.trim());
        });
        return marked || row.matches('.pinned, .sticky, .is-pinned, .is-sticky');
    };

    const normalizeLabel = value => value.normalize('NFKC').trim().replace(/\s+/g, ' ').replace(/:$/, '').trim().toLowerCase();
    const publicationLabels = new Set([
        '发布日期', '发布时间', '公开日期', '公开时间', '披露日期', '披露时间', '公布日期', '公布时间',
        '发佈日期', '發佈日期', '發佈時間', '發布日期', '發布時間', '公開日期', '公開時間',
        'publication date', 'publication time', 'published date', 'published on', 'date published',
        'first published', 'published', 'release date', 'disclosure date',
    ]);
    const weakerDateLabels = new Set(['发文日期', '發文日期', '日期', 'date']);
    const titleLabels = new Set([
        '标题', '標題', '文章标题', '新闻标题', '公告标题', '公告名称', '文件名', '文件名称', '文件名稱', '文件标题',
        'title', 'headline', 'article title', 'document title', 'document name', 'file name', 'filename',
    ]);
    const datePattern = /^(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}日)(?:(?:[\sT]+|-)\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/i;
    const isDate = value => datePattern.test(value);
    const monthNumber = '(?:0?[1-9]|1[0-2])';
    const dayOfMonth = '(?:0?[1-9]|[12][0-9]|3[01])';
    const partialDatePattern = new RegExp(
        `^(?:${monthNumber}月${dayOfMonth}日|(?:--)?${monthNumber}[-/]${dayOfMonth})(?:[\\sT]+(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?)?$`
    );
    const isPartialDate = value => partialDatePattern.test(value);
    const months = [
        ['jan', 'january'], ['feb', 'february'], ['mar', 'march'], ['apr', 'april'], ['may'], ['jun', 'june'],
        ['jul', 'july'], ['aug', 'august'], ['sep', 'sept', 'september'], ['oct', 'october'], ['nov', 'november'],
        ['dec', 'december'],
    ];
    const normalizedVisibleDate = value => {
        if (isDate(value)) return value;
        const text = value.toLowerCase();
        const monthFirst = /^([a-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})$/.exec(text);
        const parts = monthFirst || /^(\d{1,2})\s+([a-z]+)\.?\s+(\d{4})$/.exec(text);
        if (!parts) return '';
        const [, first, second, year] = parts;
        const name = monthFirst ? first : second;
        const day = monthFirst ? second : first;
        const month = months.findIndex(names => names.includes(name)) + 1;
        return month ? year + '-' + String(month).padStart(2, '0') + '-' + day.padStart(2, '0') : '';
    };
    const emptyDate = {node: null, value: ''};
    const datesOf = (row, evidence) => {
        const nodes = row.matches(evidence) ? [row] : [...row.querySelectorAll(evidence)];
        const fields = new Map();
        for (const node of nodes) {
            const machineReadable = node.matches('meta[content], [data-published-at], [data-date-published], [data-published]');
            if (node.closest(chrome) || node.closest(editingNodes) || !(visible(node) || machineReadable)) continue;
            const value = dateValue(node);
            if (value) fields.set(value, node);
        }
        return fields;
    };
    const singleDate = fields => fields.size === 1
        ? {node: fields.values().next().value, value: fields.keys().next().value} : emptyDate;
    const elementDate = row => {
        const declared = datesOf(row, publicationNodes);
        if (declared.size) return singleDate(declared);
        const times = datesOf(row, 'time[datetime], time');
        for (const [value, node] of times) {
            const label = normalizeLabel(node.getAttribute('aria-label') || node.title || '');
            if (!(isDate(value) || isPartialDate(value)) ||
                label && !publicationLabels.has(label) && !weakerDateLabels.has(label)) times.delete(value);
        }
        return singleDate(times);
    };

    const datedCell = (cell, acceptPartial = false) => {
        if (!cell || !visible(cell) || cell.closest(editingNodes)) return emptyDate;
        const declared = datesOf(cell, publicationNodes);
        if (declared.size) return singleDate(declared);
        const raw = dateValue(cell);
        const value = normalizedVisibleDate(raw) || (acceptPartial && isPartialDate(raw) ? raw : '');
        if (value) return {node: cell, value};
        const date = elementDate(cell);
        return isDate(date.value) ? date : emptyDate;
    };
    const getTableHeader = table => {
        if (table.tHead) return table.tHead.rows.length === 1 ? table.tHead.rows[0] : null;
        const first = table.rows[0];
        return first?.cells.length && [...first.cells].every(cell => cell.localName === 'th') ? first : null;
    };
    const simpleRow = row => [...row.cells].every(cell => cell.colSpan === 1 && cell.rowSpan === 1);
    const matchingColumn = (labels, accepted) => {
        const matches = labels.map((label, index) => accepted.has(label) ? index : -1).filter(index => index >= 0);
        return matches.length === 1 ? matches[0] : -1;
    };
    const emptyTables = new Set();
    const emptyMessage = node => {
        if (!node || !visible(node)) return false;
        const message = normalizeLabel(text(node));
        return /^(?:抱歉[, ]*)?(?:暂无(?:数据|结果|记录|公告)|(?:未|没|没有)找到(?:相关)?(?:结果|记录|公告))(?:[。.!]|$)/.test(message)
            || /^no (?:matching )?(?:records|results|entries|items|publications|articles)(?: found| available| to display)?[.!]?$/.test(message);
    };
    const explicitEmptyTable = (table, rows, width) => rows.some(row =>
        [...row.cells].some(cell => cell.colSpan >= width && emptyMessage(cell))
    ) || [table.previousElementSibling, table.nextElementSibling].some(node =>
        node?.matches('[role="status"], [aria-live="polite"], [aria-live="assertive"]') && emptyMessage(node)
    );
    const tableCandidate = table => {
        const header = getTableHeader(table);
        const headers = header && simpleRow(header) ? [...header.cells].map(cell => normalizeLabel(text(cell))) : [];
        const titleColumn = matchingColumn(headers, titleLabels);
        const dateColumn = matchingColumn(headers, publicationLabels);
        const weakDateColumn = matchingColumn(headers, weakerDateLabels);
        const publishedColumn = dateColumn >= 0 ? dateColumn : weakDateColumn;
        const rows = [...table.tBodies].flatMap(section => [...section.rows]).filter(row =>
            row !== header && visible(row) && row.cells.length && [...row.cells].some(cell => cell.localName === 'td')
        );
        const values = rows.map(row => {
            const link = titleColumn >= 0 && simpleRow(row) && row.cells[titleColumn]
                ? articleLink(row.cells[titleColumn]) : articleLink(row);
            const declared = datesOf(row, publicationNodes);
            let date = singleDate(declared);
            if (!declared.size && publishedColumn >= 0 && simpleRow(row)) date = datedCell(row.cells[publishedColumn], true);
            return {row, link, date};
        });
        if (!values.some(({link}) => link)) {
            if (titleColumn >= 0 && publishedColumn >= 0 && explicitEmptyTable(table, rows, headers.length)) {
                emptyTables.add(table);
            }
            return null;
        }
        // With no date headings or declared dates, a consistent date-only column
        // may establish the row layout. A column with a different label may
        // carry event, filing, or modified dates and does not qualify.
        if (publishedColumn < 0 && !headers.length && !values.some(({date}) => date.value)) {
            const aligned = values.filter(({row, link}) => link && simpleRow(row));
            const width = aligned[0]?.row.cells.length;
            if (aligned.length >= 2 && aligned.every(({row}) => row.cells.length === width)) {
                const columns = [...Array(width).keys()].filter(index => {
                    const cells = aligned.map(({row}) => row.cells[index]);
                    const dates = cells.filter(cell => datedCell(cell).value);
                    return dates.length >= 2 && cells.every(cell => !text(cell) || datedCell(cell).value);
                });
                if (columns.length === 1) {
                    for (const value of aligned) value.date = datedCell(value.row.cells[columns[0]]);
                }
            }
        }
        const hasDates = values.some(({date, link}) => link && date.value);
        const hasPublishedHeader = publishedColumn >= 0;
        const distinctLinks = new Set(values.filter(({link}) => link).map(({link}) => link.url)).size;
        const hasTitles = titleColumn >= 0 && values.length >= 2;
        if (!hasDates && !hasPublishedHeader && !hasTitles && distinctLinks < 2) return null;
        const strength = dateColumn >= 0 ? 4 : hasPublishedHeader || hasDates ? 3 : hasTitles ? 1 : -1;
        return {container: table, values, strength, kind: 'table'};
    };

    const main = 'main, [role="main"]';
    const shortDateFields = 'div, span, small, p, em, strong, b, i, h1, h2, h3, h4, h5, h6';
    const visibleDateField = node => !node.children.length && !node.closest(chrome + ', a, ' + editingNodes)
        && (normalizedVisibleDate(dateValue(node)) || isPartialDate(dateValue(node))) && visible(node);
    const bareDateField = row => {
        const fields = [...row.querySelectorAll(shortDateFields)].filter(visibleDateField);
        const complete = fields.filter(node => normalizedVisibleDate(dateValue(node)));
        const matching = complete.length ? complete : fields;
        if (matching.length !== 1) return null;
        const node = matching[0];
        const position = [];
        for (let part = node; part !== row; part = part.parentElement) {
            position.unshift(part.localName + ':' + [...part.parentElement.children].indexOf(part));
        }
        const value = dateValue(node);
        return {date: {node, value: normalizedVisibleDate(value) || value}, position: position.join('/')};
    };

    const schemaType = (value, type) => [value?.['@type']].flat().some(name =>
        typeof name === 'string' && (name === type || name.endsWith('/' + type))
    );
    const structuredCandidates = () => {
        const lists = [];
        const findLists = value => {
            if (!value || typeof value !== 'object') return;
            if (Array.isArray(value)) {
                value.forEach(findLists);
                return;
            }
            if (schemaType(value, 'ItemList') && !schemaType(value, 'BreadcrumbList') && Array.isArray(value.itemListElement)) {
                lists.push(value.itemListElement);
            }
            findLists(value['@graph']);
            findLists(value.mainEntity);
        };
        for (const script of document.querySelectorAll('script[type="application/ld+json"]')) {
            try { findLists(JSON.parse(script.textContent)); } catch (_) {}
        }
        if (!lists.length) return [];

        const anchors = new Map(visibleList('a[href]').filter(anchor => inScope(anchor) && !anchor.closest(chrome))
            .map(anchor => [anchor.href, anchor]));
        const candidates = [];
        for (const list of lists) {
            const values = [];
            for (const element of list) {
                const item = element?.item ?? element;
                const href = typeof item === 'string' ? item : item?.url ?? item?.['@id'] ?? element?.url;
                let url;
                try { url = typeof href === 'string' ? new URL(href, location.href).href : ''; } catch (_) { continue; }
                const anchor = anchors.get(url);
                if (!anchor) continue;
                const link = articleLink(anchor);
                const date = typeof item?.datePublished === 'string' ? item.datePublished.trim() : '';
                if (link) values.push({row: anchor, link, date: {node: null, value: date}});
            }
            if (!values.some(({date}) => date.value)) continue;
            let container = values[0].row.parentElement;
            while (container && !values.every(({row}) => container.contains(row))) container = container.parentElement;
            candidates.push({container, values, strength: 3, kind: 'structured', incomplete: values.length !== list.length});
        }
        return candidates;
    };

    const addGroups = (candidates, rows, kind) => {
        const groups = new Map();
        for (const row of rows) {
            if (!groups.has(row.parentElement)) groups.set(row.parentElement, []);
            groups.get(row.parentElement).push(row);
        }
        for (const [container, members] of groups) {
            const values = members.map(row => ({row, link: articleLink(row), date: elementDate(row)}));
            const linked = values.filter(({link}) => link);
            const headings = linked.filter(({row}) => row.querySelector(heading));
            const article = kind === 'article';
            if (!linked.length || !article && linked.length < 2 &&
                !(headings.length && linked[0].date.node?.matches(publicationNodes))) continue;

            if (linked.length >= 2 && !linked.some(({date}) => date.value)) {
                const fields = linked.map(({row}) => bareDateField(row));
                const present = fields.filter(Boolean);
                if (present.length >= 2 && new Set(present.map(({position}) => position)).size === 1) {
                    linked.forEach((value, index) => {
                        if (fields[index]) value.date = fields[index].date;
                    });
                }
            }
            const dated = linked.filter(({date}) => date.value);
            const hasCompleteDate = dated.some(({date}) => !isPartialDate(date.value));
            if (hasCompleteDate || article || headings.length >= 2 || linked.length === 1) {
                candidates.push({container, values, strength: hasCompleteDate ? 3 : article ? 2 : 1, kind});
                continue;
            }
            const distinctLinks = new Set(linked.map(({link}) => link.url)).size;
            if (distinctLinks < 2) continue;
            const repeatedDates = distinctLinks === values.length && dated.length === values.length;
            candidates.push({container, values, strength: kind === 'list' && repeatedDates ? 0 : -1, kind});
        }
    };

    const addCardGroups = (candidates, nodes, rowSelector) => {
        const parents = new Map();
        for (const node of nodes) {
            for (let row = node, level = 0; row && level < 5; row = row.parentElement, level++) {
                if (!inScope(row) || row.closest(chrome) || row.matches('body, main, [role="main"]')) break;
                if (!row.matches(rowSelector)) continue;
                const parent = row.parentElement;
                if (!parents.has(parent)) parents.set(parent, new Set());
                parents.get(parent).add(row);
            }
        }
        for (const members of parents.values()) {
            if (members.size < 2) continue;
            addGroups(candidates, [...members], 'card');
        }
    };

    const rankedCandidates = () => {
        const all = visibleList('table').filter(node => inScope(node) && !node.closest(chrome))
            .map(tableCandidate).filter(Boolean);
        const articles = visibleList(articleType).filter(row =>
            inScope(row) && !row.closest(chrome) && !row.querySelector(articleType)
        );
        addGroups(all, articles, 'article');
        const listRows = visibleList('ul > li, ol > li, [role="list"] > [role="listitem"]').filter(row =>
            inScope(row) && !row.closest(chrome) && !row.closest('table') &&
            !row.matches(articleType) && !row.querySelector(articleType)
        );
        addGroups(all, listRows, 'list');

        const hasCompleteDate = () => all.some(candidate => candidate.values.some(({link, date}) =>
            link && date.value && !isPartialDate(date.value)
        ));
        if (!hasCompleteDate()) {
            const dates = new Set([
                ...visibleList(publicationNodes + ', time'),
                ...[...document.querySelectorAll(shortDateFields)].filter(visibleDateField),
            ]);
            addCardGroups(all, dates, ':not(li, [role="listitem"])');
        }
        if (!hasCompleteDate()) {
            all.push(...structuredCandidates());
        }
        const established = all.filter(candidate => candidate.strength > 0);
        const repeated = all.filter(candidate => candidate.strength === 0);
        if (!established.length && !repeated.length && !emptyTables.size) {
            const links = visibleList('a[href]').filter(anchor => !anchor.closest(
                chrome + ', header, [role="banner"], table, ul, ol, [role="list"], ' + articleType
            ));
            // Repeated card wrappers can be useful even without a date field, but need confirmation.
            const cards = [];
            addCardGroups(cards, links, 'div, section, [role="group"]');
            all.push(...cards.map(card => ({...card, strength: -1})));
        }
        const pool = established.length ? established : repeated.length ? repeated : all;
        const inMain = pool.filter(candidate => candidate.container?.closest(main));
        let relevant = inMain.length ? inMain : pool;
        if (!established.length && repeated.length && relevant.length > 1) {
            // An adjacent list pointing entirely elsewhere need not compete with the local dated list.
            const localCount = candidate => candidate.values.filter(({link}) =>
                new URL(link.url).origin === location.origin
            ).length;
            const local = relevant.filter(candidate => localCount(candidate) === candidate.values.length);
            if (local.length === 1 && relevant.every(candidate => candidate === local[0] || localCount(candidate) === 0)) {
                relevant = local;
            }
        }
        const best = Math.max(...relevant.map(candidate => candidate.strength));
        const seen = new Set();
        return relevant.filter(candidate => {
            if (candidate.strength !== best) return false;
            const key = JSON.stringify(candidate.values.map(({row, link, date}) =>
                link ? [link.url, date.value, marker(row)] : null
            ));
            if (seen.has(key)) return false;
            seen.add(key);
            return true;
        });
    };
    const describe = ({id, container, values, kind, incomplete}) => {
        const records = values.filter(({link}) => link);
        const scoped = records.length > 0 && records.length === values.length && !incomplete;
        const explicitlyDescending = scoped && records.every(({row, date}) => {
            const dateCell = date.node?.closest('td, th');
            const table = row.closest('table');
            if (table && dateCell && dateCell.closest('table') === table && simpleRow(row)) {
                const header = getTableHeader(table);
                const column = header && simpleRow(header) && header.cells[dateCell.cellIndex];
                const label = column ? normalizeLabel(text(column)) : '';
                if (column?.getAttribute?.('aria-sort') === 'descending' &&
                    (dateSelector || publicationLabels.has(label) ||
                    datesOf(row, publicationNodes).has(date.value))) return true;
            }
            const ordered = row.closest('[data-sort-by][data-sort-order]');
            return date.value && ordered && /^(?:datePublished|publishedAt)$/i.test(ordered.getAttribute('data-sort-by'))
                && /^(?:desc|descending)$/i.test(ordered.getAttribute('data-sort-order'));
        });
        const nearbyHeading = container?.previousElementSibling;
        const label = container?.getAttribute('aria-label') || (
            nearbyHeading?.matches(heading) && visible(nearbyHeading) ? text(nearbyHeading) : ''
        );
        return {
            id, kind, scope: container ? markup(container) : kind, scoped,
            region: container?.closest(main) ? 'main' : '',
            label: sample(label),
            publication_descending: Boolean(explicitlyDescending),
            articles: records.map(({row, link, date}) => ({
                url: link.url, title: link.title, published: date.value, pinned: marker(row),
                published_partial: isPartialDate(date.value),
            })),
        };
    };

    if (itemSelector) {
        const rows = visibleList(itemSelector).filter(inScope).filter(row =>
            !(row.matches('tr') && row.querySelector('th') && !row.querySelector('td'))
        );
        if (!rows.length) return JSON.stringify({...empty, article_scope: 'missing'});
        const evidence = dateSelector || publicationNodes;
        const values = rows.map(row => ({row, link: articleLink(row), date: singleDate(datesOf(row, evidence))}));
        const candidate = describe({container: rows[0].parentElement, values, kind: 'explicit'});
        return JSON.stringify({
            ...empty, articles: candidate.articles, articles_scoped: candidate.scoped,
            article_scope: 'explicit', publication_descending: candidate.publication_descending,
        });
    }

    const candidates = rankedCandidates();
    if (candidates.length === 1 && candidates[0].strength >= 0) {
        const candidate = describe(candidates[0]);
        return JSON.stringify({
            ...empty, articles: candidate.articles, articles_scoped: candidate.scoped,
            article_scope: 'semantic', publication_descending: candidate.publication_descending,
        });
    }
    if (emptyTables.size === 1 && !candidates.some(candidate => candidate.strength >= 0)) {
        return JSON.stringify({...empty, article_scope: 'semantic', articles_scoped: true, listing_empty_confirmed: true});
    }
    if (candidates.length) {
        const article_candidates = candidates.slice(0, 8).map((candidate, index) =>
            describe({...candidate, id: index + 1}));
        const article_scope = candidates[0].strength < 0 ? 'unscoped' : 'ambiguous';
        return JSON.stringify({...empty, article_scope, article_candidates});
    }
    return JSON.stringify(empty);
}"""


DETAIL_VIEW = """(publishedSelector, contentSelector) => {
""" + _DOM + """
    const fields = [];
    const metadata = (name, value) => {
        if (typeof value === 'string' && value.trim())
            fields.push({id: fields.length + 1, kind: 'metadata', markup: name, text: sample(value), value});
    };
    metadata('document.title', document.title);
    for (const node of document.querySelectorAll('meta[content]')) {
        const key = node.getAttribute('property') || node.name || node.getAttribute('itemprop') || '';
        if (key) metadata(key, node.content);
    }
    const structured = value => {
        if (!value || typeof value !== 'object') return;
        if (Array.isArray(value)) { value.forEach(structured); return; }
        for (const key of ['headline', 'name', 'datePublished', 'dateModified']) metadata('JSON-LD ' + key, value[key]);
        for (const author of [value.author].flat()) metadata('JSON-LD author', author?.name || author);
        if (value['@graph']) structured(value['@graph']);
    };
    for (const node of document.querySelectorAll('script[type="application/ld+json"]')) {
        try { structured(JSON.parse(node.textContent)); } catch (_) {}
    }
    const published = publishedSelector ? document.querySelector(publishedSelector) : null;
    const content = contentSelector ? document.querySelector(contentSelector) : null;
    const take = (nodes, first, last) => nodes.length <= first + last ? nodes : [...nodes.slice(0, first), ...nodes.slice(-last)];
    const collect = query => [...document.querySelectorAll(query)].filter(node => visible(node) && text(node));
    const headings = collect('h1,h2,h3,h4,h5,h6,time,[itemprop],[datetime]');
    const containers = collect('article,main,section,div,[role="main"]');
    const fragments = collect('p,span,small,td,li,dl,figcaption,blockquote,table,pre');
    const links = [...document.querySelectorAll('a[href]')].filter(visible);
    const nodes = new Set([published, content, ...take(headings, 44, 12), ...take(containers, 56, 22),
        ...take(fragments, 96, 24), ...take(links, 55, 20)]);
    nodes.delete(null);
    const ordered = [...nodes].sort((a, b) => a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1);
    for (const node of ordered) {
        const value = node.getAttribute('datetime') || node.getAttribute('content') || text(node);
        fields.push({
            id: fields.length + 1, kind: 'node', selector: selector(node), markup: markup(node),
            parent: node.parentElement ? markup(node.parentElement) : '',
            landmark: node.closest('main, article, nav, header, footer, aside')?.localName || '',
            text: sample(value), length: value.length, href: typeof node.href === 'string' ? node.href : '',
            label: node.getAttribute('aria-label') || node.title || '',
            requested: node === published ? 'published' : node === content ? 'body' : ''
        });
    }
    return JSON.stringify({...page(), fields});
}"""


READ_NODES = """selectors => JSON.stringify(selectors.map(selector => {
    const node = document.querySelector(selector);
    return node?.innerText ?? node?.textContent ?? null;
}))"""
