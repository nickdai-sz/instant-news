"""Unified local article library shared by the collectors and inbox."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from trendradar.utils.article import article_url_key


ARTICLE_DB_ENV = "TRENDRADAR_ARTICLE_DB"
ARTICLE_DB_PATH = Path("webhook/deliveries.db")


def article_db_path(data_dir: str | Path = "output") -> Path:
    return Path(os.environ.get(ARTICLE_DB_ENV) or Path(data_dir) / ARTICLE_DB_PATH)


def init_article_tables(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS articles (
            id INTEGER PRIMARY KEY,
            url_key TEXT NOT NULL UNIQUE,
            url TEXT NOT NULL,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            summary TEXT NOT NULL,
            content TEXT NOT NULL,
            published_at TEXT NOT NULL,
            content_truncated INTEGER NOT NULL DEFAULT 0,
            last_seen TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS article_sources (
            id INTEGER PRIMARY KEY,
            article_id INTEGER NOT NULL REFERENCES articles(id),
            method TEXT NOT NULL,
            source TEXT NOT NULL,
            source_key TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            UNIQUE (article_id, method, source_key)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS idx_articles_last_seen ON articles(last_seen DESC, id DESC)")


def record_article(db: sqlite3.Connection, article: dict, seen_at: str, target_id: str = "") -> int:
    """Upsert one URL and return the ID of its acquisition source."""
    url, title = article["url"], article["title"]
    article_id = db.execute("""
        INSERT INTO articles (
            url_key, url, title, author, summary, content, published_at, content_truncated, last_seen
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(url_key) DO UPDATE SET
            title = CASE WHEN excluded.last_seen >= articles.last_seen THEN excluded.title ELSE articles.title END,
            author = coalesce(nullif(articles.author, ''), excluded.author),
            summary = coalesce(nullif(articles.summary, ''), excluded.summary),
            published_at = coalesce(nullif(articles.published_at, ''), excluded.published_at),
            content = CASE WHEN articles.content = ''
                OR (articles.content_truncated AND NOT excluded.content_truncated AND excluded.content <> '')
                THEN excluded.content ELSE articles.content END,
            content_truncated = CASE WHEN articles.content = ''
                OR (articles.content_truncated AND NOT excluded.content_truncated AND excluded.content <> '')
                THEN excluded.content_truncated ELSE articles.content_truncated END,
            last_seen = max(articles.last_seen, excluded.last_seen)
        RETURNING id
    """, (
        article_url_key(url) or url, url, title,
        article.get("author", ""), article.get("summary", ""), article.get("content", ""),
        article.get("published_at", ""), int(bool(article.get("content_truncated"))), seen_at,
    )).fetchone()[0]

    method, source = article["method"], article["source"]
    if not target_id:
        existing = db.execute("""
            SELECT id FROM article_sources WHERE article_id = ? AND method = ? AND source = ?
            ORDER BY last_seen DESC, id DESC LIMIT 1
        """, (article_id, method, source)).fetchone()
        if existing:
            db.execute("""
                UPDATE article_sources SET first_seen = min(first_seen, ?), last_seen = max(last_seen, ?)
                WHERE id = ?
            """, (seen_at, seen_at, existing[0]))
            return existing[0]
    source_key = f"id:{target_id}" if target_id else f"name:{source}"
    return db.execute("""
        INSERT INTO article_sources (article_id, method, source, source_key, first_seen, last_seen)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(article_id, method, source_key) DO UPDATE SET
            source = CASE WHEN excluded.last_seen >= article_sources.last_seen
                THEN excluded.source ELSE article_sources.source END,
            first_seen = min(article_sources.first_seen, excluded.first_seen),
            last_seen = max(article_sources.last_seen, excluded.last_seen)
        RETURNING id
    """, (article_id, method, source, source_key, seen_at, seen_at)).fetchone()[0]


def record_collection(path: Path, records: list[tuple[str, dict]], seen_at: str) -> None:
    if not records:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        init_article_tables(db)
        for target_id, article in records:
            record_article(db, article, seen_at, target_id)
