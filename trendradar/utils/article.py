"""The common payload for article notifications."""

from urllib.parse import urlsplit


ARTICLE_METHODS = {"website", "rss", "search", "hotlist"}
MAX_ARTICLE_BYTES = 2 * 1024 * 1024


def article_payload(title, url, source, method, author="", summary="", content="", published_at="") -> dict:
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
        raise ValueError("文章链接须为 HTTP 或 HTTPS 地址")
    if not title.strip() or method not in ARTICLE_METHODS:
        raise ValueError("文章须有标题、来源和有效的采集方式")
    article = {"type": "article", "title": title.strip(), "url": url, "source": source.strip() or parts.hostname, "method": method}
    for key, value in (("author", author), ("summary", summary), ("content", content), ("published_at", published_at)):
        if value and value.strip():
            article[key] = value.strip()
    return article


def format_article_text(article: dict) -> str:
    lines = [f"标题：{article['title']}", f"URL：{article['url']}", f"来源：{article['source']}"]
    if article.get("published_at"):
        lines.append(f"发布时间：{article['published_at']}")
    if article.get("author"):
        lines.append(f"作者：{article['author']}")
    if article.get("summary"):
        lines.append(f"摘要：{article['summary']}")
    if article.get("content"):
        label = "正文（已截断）" if article.get("content_truncated") else "全文"
        lines.append(f"{label}：\n{article['content']}")
    return "\n".join(lines)
