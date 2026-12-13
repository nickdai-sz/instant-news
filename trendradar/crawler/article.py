"""Normalized articles shared by feed and webpage collectors."""

import html
import re
from dataclasses import dataclass


@dataclass
class ParsedArticle:
    title: str
    url: str
    published_at: str | None = None
    summary: str | None = None
    author: str | None = None
    guid: str | None = None
    content: str = ""


def clean_text(text: str) -> str:
    """Decode HTML entities, strip tags, and collapse whitespace."""
    if not isinstance(text, str) or not text:
        return ""

    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()
