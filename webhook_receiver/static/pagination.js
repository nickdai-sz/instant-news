function pageEntries(current, total) {
  if (total <= 7) return Array.from({length: total}, (_, index) => index + 1);
  const pages = [...new Set([1, current - 1, current, current + 1, total])]
    .filter(page => page >= 1 && page <= total).sort((a, b) => a - b);
  return pages.flatMap((page, index) =>
    index > 0 && page - pages[index - 1] > 1 ? ['ellipsis', page] : [page]);
}

export function mountPagination(nav, onChange) {
  const previous = nav.querySelector('[data-page-previous]');
  const next = nav.querySelector('[data-page-next]');
  const numbers = nav.querySelector('.ui-page-pages');
  let current = 1;
  previous.addEventListener('click', () => onChange(current - 1));
  next.addEventListener('click', () => onChange(current + 1));

  return (page, pages, visible) => {
    const focused = document.activeElement;
    current = page;
    nav.hidden = !visible;
    previous.disabled = page <= 1;
    next.disabled = page >= pages;
    const restoreFocus = numbers.contains(focused) ||
      (focused === previous && previous.disabled) || (focused === next && next.disabled);
    const fragment = document.createDocumentFragment();
    if (visible) {
      for (const entry of pageEntries(page, pages)) {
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
        button.dataset.variant = entry === page ? 'outline' : 'ghost';
        button.dataset.size = 'icon';
        button.textContent = String(entry);
        button.setAttribute('aria-label', `第 ${entry} 页`);
        if (entry === page) {
          button.setAttribute('aria-current', 'page');
        } else {
          button.addEventListener('click', () => onChange(entry));
        }
        fragment.append(button);
      }
    }
    numbers.replaceChildren(fragment);
    if (restoreFocus) numbers.querySelector('[aria-current="page"]')?.focus({preventScroll: true});
  };
}
