"""Verify an unlabeled detail timestamp against its listing record."""

import json
import re
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .archive_view import _DOM
from .publication_date import parse_publication_date


_PARTIAL_CLOCK = re.compile(
    r"(?:(\d{1,2})月(\d{1,2})日|(?:--)?(\d{1,2})[-/](\d{1,2}))[\sT]+"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?"
)
_WITH_YEAR = re.compile(r"^\d{4}(?:[-/.]|年)")


_DETAIL_DATES = """expectedTitle => {
""" + _DOM + r"""
    const normalize = value => value.normalize('NFKC').replace(/\s+/g, ' ').trim();
    const excluded = 'a, nav, aside, footer, form, button, script, style, template, noscript, ' +
        '[role="navigation"], [role="complementary"], [role="contentinfo"]';
    const expected = normalize(expectedTitle);
    const matches = [...document.querySelectorAll('h1,h2,h3,h4,h5,h6,[role="heading"],div,p,span,strong')].filter(node =>
        normalize(node.textContent) === expected && !node.closest(excluded) && !node.querySelector('a[href]') &&
        visible(node) && normalize(text(node)) === expected
    );
    const titles = matches.filter(node => !matches.some(ancestor => ancestor !== node && ancestor.contains(node)));
    const dates = new Set();
    if (titles.length !== 1) return JSON.stringify({...page(), dates: []});

    // The matching title and its metadata must share a narrow header, rather than
    // an entire article or page that can also include event and comment dates.
    const read = (node, depth) => {
        if (node.matches(excluded + ', [itemprop~="dateModified"], [itemprop~="dateUpdated"]') || !visible(node)) return;
        const machineDate = node.matches('time[datetime]');
        const value = machineDate ? node.getAttribute('datetime') :
            !node.childElementCount ? normalize(text(node)) : '';
        if (value && /^\d{4}(?:[-/.]|年)/.test(value) && /\d{1,2}:\d{2}/.test(value) && value.length <= 48) {
            dates.add(value);
        }
        if (depth && !machineDate) for (const child of node.children) read(child, depth - 1);
    };
    let sibling = titles[0].nextElementSibling;
    for (let offset = 0; sibling && offset < 3; offset++, sibling = sibling.nextElementSibling) {
        if (sibling.matches('article, main, section, [role="main"], h1,h2,h3,h4,h5,h6,[role="heading"]')) break;
        read(sibling, 2);
    }
    return JSON.stringify({...page(), dates: [...dates]});
}"""


def verify_detail_publication(browser, page_url: str, title: str, listing_date: str, timezone: str) -> str | None:
    """Return a full date only when the nearby detail timestamp corroborates the listing."""
    partial = _PARTIAL_CLOCK.fullmatch(listing_date.strip())
    if not title or partial is None:
        return None

    snapshot = browser._read_page(
        urlsplit(page_url).hostname, f"({_DETAIL_DATES})({json.dumps(title)})", detect_challenge=True,
    )
    if snapshot["url"] != page_url:
        return None
    parsed_dates = set()
    for raw in snapshot.get("dates", ()):
        if isinstance(raw, str) and _WITH_YEAR.match(raw):
            parsed = parse_publication_date(raw, timezone)
            if parsed and "T" in parsed:
                parsed_dates.add(parsed)
    if len(parsed_dates) != 1:
        return None

    published_at = parsed_dates.pop()
    timestamp = datetime.fromisoformat(published_at)
    if timestamp.tzinfo and timezone:
        timestamp = timestamp.astimezone(ZoneInfo(timezone))
    chinese_month, chinese_day, month, day, hour, minute, second = partial.groups()
    expected = (int(chinese_month or month), int(chinese_day or day), int(hour), int(minute))
    actual = (timestamp.month, timestamp.day, timestamp.hour, timestamp.minute)
    if expected != actual or (second is not None and timestamp.second != int(second)):
        return None
    return published_at
