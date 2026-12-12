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
    const ownDate = (row, evidence) => {
        const nodes = row.matches(evidence) ? [row] : [...row.querySelectorAll(evidence)];
        const values = [...new Set(nodes.filter(node => {
            const machineReadable = node.matches('meta[content], [data-published-at], [data-date-published], [data-published]');
            return !node.closest(chrome) && !node.closest(editingNodes) && (visible(node) || machineReadable);
        }).map(dateValue).filter(Boolean))];
        return values.length === 1 ? values[0] : '';
    };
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

    if (itemSelector && !scopes.length) return JSON.stringify({...empty, article_scope: 'missing'});
    let rows = itemSelector
        ? visibleList(itemSelector).filter(inScope)
        : visibleList(articleType).filter(row => inScope(row) && !row.closest(chrome) && !row.querySelector(articleType));
    if (itemSelector && !rows.length) return JSON.stringify({...empty, article_scope: 'missing'});

    if (!itemSelector && !rows.length) {
        // A standard list/table with a row-level publication marker can establish
        // a repeating row inventory, including its rows whose date is missing.
        const parents = new Set(visibleList('ul > li, ol > li, tbody > tr').filter(row =>
            inScope(row) && !row.closest(chrome) && row.querySelector(publicationNodes) && articleLink(row)
        ).map(row => row.parentElement));
        if (parents.size === 1) {
            const [parent] = parents;
            rows = [...parent.children].filter(row => row.matches('li, tr') && visible(row));
        }
    }

    const values = [];
    let missingTitle = false;
    for (const row of rows) {
        const link = articleLink(row);
        if (!link) {
            if (!row.matches('tr') || !row.querySelector('th') || row.querySelector('td')) missingTitle = true;
            continue;
        }
        const evidence = dateSelector || publicationNodes;
        const published = ownDate(row, evidence);
        values.push({row, dateNode: row.matches(evidence) ? row : row.querySelector(evidence),
                     article: {url: link.url, title: link.title, published, pinned: marker(row)}});
    }

    const parents = new Set(values.map(value => value.row.parentElement));
    const articlesScoped = !missingTitle && (Boolean(itemSelector) || (values.length > 0 && parents.size === 1));
    const sort = values.length > 0 && values.every(({row, dateNode}) => {
        const dateCell = dateNode?.closest('td, th');
        const table = row.closest('table');
        if (table && dateCell && dateCell.closest('table') === table && dateCell.colSpan === 1) {
            // Scope the accessibility sort declaration to the actual publication column.
            const header = table.tHead?.rows.length === 1 ? table.tHead.rows[0] : null;
            const column = header?.cells[dateCell.cellIndex];
            if (column?.getAttribute('aria-sort') === 'descending'
                && [...header.cells].every(cell => cell.colSpan === 1 && cell.rowSpan === 1)) return true;
        }
        const ordered = row.closest('[data-sort-by][data-sort-order]');
        return ordered && /^(?:datePublished|publishedAt)$/i.test(ordered.getAttribute('data-sort-by'))
            && /^(?:desc|descending)$/i.test(ordered.getAttribute('data-sort-order'));
    });
    return JSON.stringify({
        ...empty, articles: values.map(value => value.article), articles_scoped: articlesScoped,
        article_scope: itemSelector ? 'explicit' : articlesScoped ? 'semantic' : 'unscoped',
        publication_descending: Boolean(articlesScoped && sort)
    });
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
