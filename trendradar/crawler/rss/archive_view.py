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
        entries.push({
            id: entries.length + 1, selector: headLink ? '' : selector(node), href, kind: input ? 'input' : 'element',
            enabled: Boolean(available && (headLink || input || interactive)), selected,
            in_scope: !headLink && scopes.some(scope => scope.contains(node)), group,
            label: sample(text(node) || node.getAttribute('aria-label') || node.title || (interactive && !input ? node.value : '') || ''),
            markup: markup(node), landmark: node.closest('main, article, nav, header, footer, aside')?.localName || '',
            rel: node.getAttribute('rel') || '', current: node.getAttribute('aria-current') || ''
        });
    }
    return JSON.stringify({...page(), entries, groups, scope_found: scopes.length > 0});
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
