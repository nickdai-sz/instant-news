"""Discover and parse articles on an official publisher's public listing."""

import json
import re
from collections import Counter
from datetime import date, datetime
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from .parser import ParsedRSSItem, RSSParser


ARTICLE_BODY_CLASSES = {
    "article_con", "detail-text-content", "trs_editor", "trs_editor_view", "txt-content",
    "pages_content", "textbox", "article-body", "article-content", "post-content",
    "entry-content", "news-content", "news_content", "content-body",
    "detail-news",
}
ARTICLE_BODY_IDS = {"detail", "content", "article", "article-content", "main-content"}
BODY_TEXT_BOUNDARIES = {
    "article", "main", "div", "section", "p", "li", "td", "th",
    "blockquote", "pre", "br", "h1", "h2", "h3", "h4", "h5", "h6",
}
ARTICLE_SCHEMA_TYPES = (
    "NewsArticle", "Article", "Report", "BlogPosting", "PressRelease",
    "AnalysisNewsArticle", "ReportageNewsArticle", "TechArticle", "ScholarlyArticle",
)
CHROME_LANDMARKS = {"nav", "footer", "aside"}
LINK_LANDMARKS = {"main", "article", "nav", "footer", "aside", "h1", "h2", "h3", "h4", "h5"}
LINK_HEADINGS = {"h1", "h2", "h3", "h4", "h5"}
IGNORED_TEXT_TAGS = {"script", "style", "noscript", "template"}
VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
LABEL_BOUNDARY_TAGS = {
    "div", "p", "li", "tr", "section", "article", "header", "footer", "aside", "nav", "dl", "table",
}
ARTICLE_QUERY_KEYS = {"id", "articleid", "article_id", "contentid", "content_id", "newsid", "p", "post", "story_id"}
TRACKING_QUERY_KEYS = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "spm", "share", "from"}
ARTICLE_DATE_PATH = re.compile(
    r"(?:(?:^|/|[a-z_-])20\d{2}[-/]?\d{2}[-/]?\d{2}(?=/|[._-]|$)|(?:^|/)20\d{2}[-/]\d{2}/[^/]+)",
    re.IGNORECASE,
)
URL_DATE_PATTERNS = (
    re.compile(r"/(20\d{2})/(0[1-9]|1[0-2])/(0[1-9]|[12]\d|3[01])(?:/|$)"),
    re.compile(r"/(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])(?:/|$)"),
    re.compile(r"/(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:/|$)"),
    re.compile(r"/t(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])_\d+(?:_[a-z]+)?\.s?html?$", re.IGNORECASE),
)
DOCUMENT_EXTENSIONS = {"html", "htm", "shtml", "php", "asp", "aspx", "jsp", "do", "cms"}
COLLECTION_DIRECTORIES = {
    "term", "category", "categories", "tag", "tags", "topic", "topics",
    "archive", "page", "author", "authors", "search",
}
META_DATE_KEYS = (
    "article:published_time", "datepublished", "pubdate", "publishdate", "publish_date", "firstpublishedtime",
)
PUBLICATION_TABLE_LABELS = {"发文日期", "发布日期", "发布时间", "publication date", "published on"}
CHINESE_DATE_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日(?:\s+(\d{1,2}:\d{2}(?::\d{2})?))?")
YMD_DATE_RE = re.compile(
    r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})"
    r"(?:(?:[\sT]+|-)(\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?)(Z|[+-]\d{2}:?\d{2})?)?",
    re.IGNORECASE,
)
LABELLED_DATE_INLINE_RE = re.compile(
    r"(?:发布时间|发布日期|(?<![新改后])时间)\s*[：:]\s*"
    r"(\d{4}(?:[-/.年]\d{1,2}[-/.月]\d{1,2}日?)(?:(?:[\sT]+|-)\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?)",
    re.IGNORECASE,
)
LABELLED_DATE_VALUE_RE = re.compile(
    r"^(\d{4}(?:[-/.年]\d{1,2}[-/.月]\d{1,2}日?)(?:(?:[\sT]+|-)\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?)",
    re.IGNORECASE,
)
LABELLED_DATE_ONLY_RE = re.compile(r"(?:发布时间|发布日期|(?<![新改后])时间)\s*[：:]")
LABELLED_AUTHOR_INLINE_RE = re.compile(
    r"(?:^|[\s|｜])作者\s*[：:]\s*([^\s|｜][^|｜]{0,59}?)"
    r"(?=\s+(?:来源|编辑|责编|发布|时间|日期)\s*[：:]|$)",
)
LABELLED_AUTHOR_ONLY_RE = re.compile(r"作者\s*[：:]")
LABELLED_AUTHOR_VALUE_RE = re.compile(
    r"^([^\s|｜][^|｜]{0,59}?)(?=\s+(?:来源|编辑|责编|发布|时间|日期)\s*[：:]|[|｜]|$)",
)


class PublisherPage(HTMLParser):
    def __init__(self, body: str):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.meta = {}
        self.structured = []
        self.paragraphs = []
        self.body_blocks = []
        self._body_text = []
        self.fallback_paragraphs = []
        self.headlines = []
        self.fallback_headlines = []
        self.times = []
        self.fallback_times = []
        self.publication_times = []
        self.fallback_publication_times = []
        self.publication_table_dates = []
        self.explicit_publication_table_dates = []
        self.labelled_author = ""
        self.saw_body = False
        self._tags = []
        self._body_starts = []
        self._link = None
        self._link_landmarks = Counter()
        self._ignored = Counter()
        self._script = None
        self._paragraph = None
        self._paragraph_in_body = False
        self._headline = None
        self._headline_in_body = False
        self._pending_label = None
        self.feed(body)
        self.close()
        self._flush_paragraph()
        self._flush_headline()
        self._flush_link()
        self._flush_body_text()

    @property
    def _reading_body(self) -> bool:
        return bool(self._body_starts)

    @property
    def _outside_chrome(self) -> bool:
        return not CHROME_LANDMARKS.intersection(self._link_landmarks)

    def _flush_paragraph(self):
        if self._paragraph is None:
            return
        text = " ".join("".join(self._paragraph).split())
        if text:
            target = self.paragraphs if self._paragraph_in_body else self.fallback_paragraphs
            target.append(text)
        self._paragraph = None

    def _flush_body_text(self):
        if self._body_text:
            text = " ".join("".join(self._body_text).split())
            if text:
                self.body_blocks.append(text)
            self._body_text.clear()

    def _flush_headline(self):
        if self._headline is None:
            return
        text = " ".join("".join(self._headline).split())
        if text:
            target = self.headlines if self._headline_in_body else self.fallback_headlines
            target.append(text)
        self._headline = None

    def _flush_link(self):
        if self._link is None:
            return
        href, label_parts, landmarks, alt_parts = self._link
        attr_label = label_parts[0]
        body_label = "".join(label_parts[1:])
        label = " ".join(f"{attr_label} {body_label}".split())
        if not label and alt_parts:
            label = " ".join(" ".join(alt_parts).split())
        self.links.append((href, label, landmarks))
        self._link = None

    def _pop_to(self, index: int):
        popped = self._tags[index:]
        del self._tags[index:]
        if "p" in popped:
            self._flush_paragraph()
        if "h1" in popped or "h5" in popped:
            self._flush_headline()
        if "a" in popped:
            self._flush_link()
        for name in popped:
            if self._link_landmarks[name] > 0:
                self._link_landmarks[name] -= 1
                if self._link_landmarks[name] == 0:
                    del self._link_landmarks[name]
        while self._body_starts and self._body_starts[-1] >= index:
            self._body_starts.pop()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script":
            mime = (values.get("type") or "").split(";", 1)[0].strip().lower()
            if mime == "application/ld+json":
                self._script = []
            else:
                self._ignored[tag] += 1
            return
        if tag in IGNORED_TEXT_TAGS:
            self._ignored[tag] += 1
            return
        if self._ignored:
            return
        if self._reading_body and tag in BODY_TEXT_BOUNDARIES:
            self._flush_body_text()

        if tag == "img" and self._link is not None and values.get("alt"):
            self._link[3].append(values["alt"])
        if tag == "br" and self._paragraph is not None:
            self._paragraph.append(" ")
        if tag == "meta":
            key = values.get("property") or values.get("name") or values.get("itemprop")
            if key and values.get("content"):
                self.meta.setdefault(key.lower(), values["content"])
        if tag in VOID_TAGS:
            return

        if tag == "p" and self._paragraph is not None:
            floor = self._body_starts[-1] + 1 if self._body_starts else 0
            for idx in range(len(self._tags) - 1, floor - 1, -1):
                if self._tags[idx] == "p":
                    self._pop_to(idx)
                    break
            else:
                self._flush_paragraph()

        self._tags.append(tag)
        if tag in LINK_LANDMARKS:
            self._link_landmarks[tag] += 1
            if self._link is not None:
                self._link[2].add(tag)

        classes = (values.get("class") or "").lower().split()
        element_id = (values.get("id") or "").lower()
        if (
            tag in {"main", "article"}
            or element_id in ARTICLE_BODY_IDS
            or ARTICLE_BODY_CLASSES.intersection(classes)
        ):
            self._body_starts.append(len(self._tags) - 1)
            self.saw_body = True

        if tag == "a" and values.get("href"):
            self._flush_link()
            landmarks = set(self._link_landmarks)
            if {"next", "prev"}.intersection((values.get("rel") or "").lower().split()):
                landmarks.add("nav")
            self._link = (values["href"], [values.get("title") or values.get("aria-label") or ""], landmarks, [])

        if tag == "p" and self._outside_chrome:
            self._paragraph = []
            self._paragraph_in_body = self._reading_body

        if (tag == "h1" and ((self._reading_body and self._outside_chrome) or element_id == "ti")) or (
            tag == "h5" and self._reading_body and self._outside_chrome
        ):
            self._flush_headline()
            self._headline = []
            self._headline_in_body = True
        elif tag == "h1" and self._outside_chrome:
            self._flush_headline()
            self._headline = []
            self._headline_in_body = False

        if tag == "time" and values.get("datetime"):
            date_kind = values.get("itemprop", "")
            is_published = date_kind == "datePublished" or "published" in classes
            is_modified = date_kind == "dateModified" or bool({"modified", "updated"}.intersection(classes))
            if is_published:
                if self._reading_body:
                    self.publication_times.append(values["datetime"])
                elif self._outside_chrome:
                    self.fallback_publication_times.append(values["datetime"])
            if not is_modified and self._outside_chrome:
                target = self.times if self._reading_body else self.fallback_times
                target.append(values["datetime"])

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            try:
                self.structured.append(json.loads("".join(self._script)))
            except ValueError:
                pass
            self._script = None
            return
        if tag in IGNORED_TEXT_TAGS:
            if self._ignored[tag] > 0:
                self._ignored[tag] -= 1
                if self._ignored[tag] == 0:
                    del self._ignored[tag]
            return
        if self._ignored or tag in VOID_TAGS:
            return
        if self._reading_body and tag in BODY_TEXT_BOUNDARIES:
            self._flush_body_text()
        if tag in LABEL_BOUNDARY_TAGS:
            self._pending_label = None
        for idx in range(len(self._tags) - 1, -1, -1):
            if self._tags[idx] == tag:
                self._pop_to(idx)
                return

    def handle_data(self, data):
        if self._script is not None:
            self._script.append(data)
            return
        if self._ignored:
            return
        if self._link is not None:
            self._link[1].append(data)
        if self._headline is not None:
            self._headline.append(data)
        if self._paragraph is not None:
            self._paragraph.append(data)
        if not self._outside_chrome:
            return
        if self._reading_body and self._headline is None:
            self._body_text.append(data)
        cleaned = data.replace("\xa0", " ").strip()
        if not cleaned:
            return
        date_target = self.publication_times if self._reading_body else self.fallback_publication_times
        if self._pending_label in {"table_date", "issue_date"}:
            label = self._pending_label
            self._pending_label = None
            if "td" in self._tags and (match := LABELLED_DATE_VALUE_RE.match(cleaned)):
                stamp = match.group(1).strip()
                self.publication_table_dates.append(stamp)
                if label == "table_date":
                    self.explicit_publication_table_dates.append(stamp)
                return
        elif self._pending_label == "date":
            self._pending_label = None
            if match := LABELLED_DATE_VALUE_RE.match(cleaned):
                date_target.append(match.group(1).strip())
                return
        elif self._pending_label == "author":
            self._pending_label = None
            if not self.labelled_author and (match := LABELLED_AUTHOR_VALUE_RE.match(cleaned)):
                self.labelled_author = match.group(1).strip()
                return
        table_label = cleaned.rstrip(":： ").casefold()
        if "th" in self._tags and table_label in PUBLICATION_TABLE_LABELS:
            self._pending_label = "issue_date" if table_label == "发文日期" else "table_date"
            return
        if LABELLED_DATE_ONLY_RE.fullmatch(cleaned):
            self._pending_label = "date"
            return
        if LABELLED_AUTHOR_ONLY_RE.fullmatch(cleaned):
            self._pending_label = "author"
            return
        if labelled_date := LABELLED_DATE_INLINE_RE.search(cleaned):
            date_target.append(labelled_date.group(1).strip())
        if not self.labelled_author and (labelled_author := LABELLED_AUTHOR_INLINE_RE.search(cleaned)):
            self.labelled_author = labelled_author.group(1).strip()


def _article_metadata(objects):
    primary, secondary = [], []

    def walk(node):
        if isinstance(node, list):
            for entry in node:
                walk(entry)
        elif isinstance(node, dict):
            types = node.get("@type", [])
            types = [types] if isinstance(types, str) else types
            if isinstance(types, list):
                if any(name in ARTICLE_SCHEMA_TYPES for name in types):
                    primary.append(node)
                elif "WebPage" in types:
                    secondary.append(node)
            if isinstance(node.get("@graph"), list):
                walk(node["@graph"])

    walk(objects)
    return primary + secondary


def _first_clean_text(*values) -> str:
    for value in values:
        cleaned = RSSParser._clean_text(value) if isinstance(value, str) else ""
        if cleaned:
            return cleaned
    return ""


def _pad_clock(clock: str) -> str:
    return f"0{clock}" if len(clock) >= 2 and clock[1] == ":" else clock


def _parse_date_candidate(raw: object, article_timezone: str = "", article_date_format: str = "") -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.replace("\xa0", " ").strip()
    if not text:
        return None

    normalized = None
    has_time = False
    if match := CHINESE_DATE_RE.fullmatch(text):
        year, month, day, clock = match.groups()
        has_time = bool(clock)
        normalized = f"{year}-{int(month):02d}-{int(day):02d}" + (f"T{_pad_clock(clock)}" if clock else "")
    elif match := YMD_DATE_RE.fullmatch(text):
        year, month, day, clock, offset = match.groups()
        has_time = bool(clock)
        tz_suffix = "+00:00" if offset and offset.upper() == "Z" else (offset or "")
        normalized = f"{year}-{int(month):02d}-{int(day):02d}" + (f"T{_pad_clock(clock)}{tz_suffix}" if clock else "")

    if normalized is not None:
        try:
            published = datetime.fromisoformat(normalized)
        except ValueError:
            return None
        if has_time and published.tzinfo is None and article_timezone:
            published = published.replace(tzinfo=ZoneInfo(article_timezone))
        return published.isoformat() if has_time else published.date().isoformat()

    if not article_date_format:
        return None
    try:
        published = datetime.strptime(text, article_date_format)
    except ValueError:
        return None
    includes_time = any(part in article_date_format for part in ("%H", "%I", "%X", "%z"))
    if includes_time and published.tzinfo is None and article_timezone:
        published = published.replace(tzinfo=ZoneInfo(article_timezone))
    return published.isoformat() if includes_time else published.date().isoformat()


def _min_summary_length(text: str) -> int:
    return 35 if text.isascii() else 18


def parse_article_with_reason(
    body: str, url: str, article_timezone: str = "", article_date_format: str = "",
    summary_from_body: bool = False, *, require_summary: bool = True, explicit_publication_only: bool = False,
) -> tuple[ParsedRSSItem | None, str]:
    page = PublisherPage(body)
    metadata = _article_metadata(page.structured)
    title = _first_clean_text(
        *(item.get("headline") for item in metadata),
        page.meta.get("og:title"),
        page.meta.get("articletitle"),
        page.meta.get("title"),
        *page.headlines,
        *page.fallback_headlines,
    )
    if not title:
        return None, "缺少标题"

    date_candidates = [
        *(item.get("datePublished") for item in metadata),
        *page.publication_table_dates,
        *(page.meta.get(key) for key in META_DATE_KEYS),
        *page.publication_times,
        *page.fallback_publication_times,
        *page.times,
        *([] if page.saw_body else page.fallback_times),
    ]
    if explicit_publication_only:
        date_candidates = [
            *(item.get("datePublished") for item in metadata),
            *(page.meta.get(key) for key in META_DATE_KEYS),
            *page.explicit_publication_table_dates,
            *page.publication_times,
            *page.fallback_publication_times,
        ]
    non_empty_dates = [value.replace("\xa0", " ").strip() for value in date_candidates if isinstance(value, str) and value.strip()]
    published_at = None
    for candidate in non_empty_dates:
        published_at = _parse_date_candidate(candidate, article_timezone, article_date_format)
        if published_at:
            break
    if not published_at:
        if not non_empty_dates:
            return None, "缺少发布日期"
        return None, f"日期无法解析({non_empty_dates[0][:32]})"

    content = next((
        value.strip() for entry in metadata
        if isinstance(value := entry.get("articleBody"), str) and value.strip()
    ), "")
    if not content and page.saw_body:
        content = "\n\n".join(p for p in page.body_blocks if p != title)
    paragraphs = page.paragraphs if page.saw_body else page.fallback_paragraphs
    summary = _first_clean_text(
        *(item.get("description") for item in metadata),
        page.meta.get("description"),
        page.meta.get("og:description"),
    )
    if summary_from_body or not summary or summary.startswith(title) or len(summary) < _min_summary_length(summary):
        body_summary = next((p for p in paragraphs if len(p) >= _min_summary_length(p) and p != title), "")
        summary = body_summary or (summary if not summary_from_body else "")
        if not summary and content:
            summary = next((block for block in content.splitlines() if len(block) >= _min_summary_length(block)), "")
    if not summary and require_summary:
        return None, "缺少摘要"

    author = ""
    for item in metadata:
        authors = item.get("author") or []
        if not isinstance(authors, list):
            authors = [authors]
        names = [entry.get("name") if isinstance(entry, dict) else entry for entry in authors]
        cleaned_names = [RSSParser._clean_text(name) for name in names if isinstance(name, str)]
        author = ", ".join(name for name in cleaned_names if name)
        if author:
            break
    author = author or _first_clean_text(page.meta.get("author"), page.labelled_author)
    if author:
        author = author[:120]
    return ParsedRSSItem(title, url, published_at, summary[:500], author or None, url, content), ""


def parse_article(
    body: str, url: str, article_timezone: str = "", article_date_format: str = "",
    summary_from_body: bool = False,
) -> ParsedRSSItem | None:
    item, _ = parse_article_with_reason(body, url, article_timezone, article_date_format, summary_from_body)
    return item


def extract_url_date(url: str) -> date | None:
    """Extract an unambiguous publication date segment from a URL path when present."""
    path = urlsplit(url).path
    for pattern in URL_DATE_PATTERNS:
        if match := pattern.search(path):
            year, month, day = (int(group) for group in match.groups())
            try:
                return date(year, month, day)
            except ValueError:
                return None
    return None


def _clean_article_query(query: str) -> tuple[str, bool]:
    if not query:
        return "", False
    filtered = [
        (key, value)
        for key, value in parse_qsl(query, keep_blank_values=False)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING_QUERY_KEYS
    ]
    has_article_id = any(key.lower() in ARTICLE_QUERY_KEYS and value for key, value in filtered)
    return (urlencode(filtered), True) if has_article_id else ("", False)


def _same_origin(parts, listing) -> bool:
    if parts.scheme != "https" or not parts.hostname or not listing.hostname:
        return False
    return parts.hostname.lower() == listing.hostname.lower() and (parts.port or 443) == (listing.port or 443)


def discover_article_urls(body: str, listing_url: str, path_pattern: str = "", listing_title_pattern: str = "") -> list[str]:
    listing_parts = urlsplit(listing_url)
    pattern = re.compile(path_pattern) if path_pattern else None
    title_filter = re.compile(listing_title_pattern, re.IGNORECASE) if listing_title_pattern else None
    page = PublisherPage(body)
    seen = {}
    for href, label, landmarks in page.links:
        if title_filter and not title_filter.search(label):
            continue
        try:
            parts = urlsplit(urljoin(listing_url, href))
        except ValueError:
            continue
        if not _same_origin(parts, listing_parts):
            continue
        kept_query, has_article_id = _clean_article_query(parts.query)
        if pattern:
            if not pattern.fullmatch(parts.path):
                continue
            score = -1 if CHROME_LANDMARKS.intersection(landmarks) else 0
            url = urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, kept_query, ""))
        else:
            candidate = _automatic_article_link(parts, listing_parts, label, landmarks, kept_query, has_article_id)
            if not candidate:
                continue
            url, score = candidate
        dedup_key = (parts.hostname.lower(), parts.port or 443, parts.path.rstrip("/") or "/", kept_query)
        existing = seen.get(dedup_key)
        if existing is None:
            seen[dedup_key] = (url, score)
        elif score > existing[1]:
            del seen[dedup_key]
            seen[dedup_key] = (url, score)
    ordered = sorted(seen.values(), key=lambda entry: entry[1], reverse=True)
    return [url for url, _ in ordered]


def _automatic_article_link(parts, listing, label, landmarks, kept_query, article_query):
    if not label or CHROME_LANDMARKS.intersection(landmarks):
        return None
    path = parts.path.rstrip("/")
    listing_path = listing.path.rstrip("/")
    directory, _, leaf = path.rpartition("/")
    if any(segment.lower() in COLLECTION_DIRECTORIES for segment in directory.split("/") if segment):
        return None
    extension = leaf.rpartition(".")[2].lower() if "." in leaf else ""
    if extension and extension not in DOCUMENT_EXTENSIONS:
        return None
    if not article_query and (not path or path == listing_path):
        return None
    listing_query, _ = _clean_article_query(listing.query)
    if path == listing_path and kept_query == listing_query:
        return None

    article_container = "article" in landmarks
    heading = bool(LINK_HEADINGS.intersection(landmarks))
    dated_or_numbered = bool(ARTICLE_DATE_PATH.search(path) or re.fullmatch(r"\d{3,}(?:\.[a-z]+)?", leaf))
    under_listing = bool(listing_path and path.startswith(listing_path + "/"))
    looks_like_headline = len(label) >= 10 or (len(label) >= 6 and not label.isascii())
    if not (article_container or heading or article_query or dated_or_numbered or looks_like_headline):
        return None

    # Keep structural tiers only (no headline-length tie-breaker) so sibling cards preserve chronological DOM order.
    score = 8 * article_container + 4 * heading + 4 * (article_query or dated_or_numbered)
    score += 2 * under_listing + 2 * ("main" in landmarks) + looks_like_headline
    url = urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, kept_query, ""))
    return url, score
