"""Send a consistent JSON payload for each collected article."""

import json
from urllib.parse import urlsplit

import requests

from trendradar.utils.article import MAX_ARTICLE_BYTES


def send_article_webhooks(urls: list[str], articles: list[dict], proxy_url: str = "") -> bool:
    if not urls:
        return False
    if not articles:
        print("[文章推送] 本轮没有符合条件的文章")
        return True

    sent = failed = 0
    unique = {}
    for article in articles:
        existing = unique.setdefault(article["url"], article)
        for field in ("author", "summary", "content"):
            if field not in existing and field in article:
                existing[field] = article[field]
    with requests.Session() as session:
        session.trust_env = False
        for article in unique.values():
            payload = dict(article)
            body = json.dumps(payload, ensure_ascii=False).encode()
            while len(body) > MAX_ARTICLE_BYTES and payload.get("content"):
                length = len(payload["content"]) * (MAX_ARTICLE_BYTES - 200) // len(body)
                payload["content"] = payload["content"][:length]
                payload["content_truncated"] = True
                body = json.dumps(payload, ensure_ascii=False).encode()
            if len(body) > MAX_ARTICLE_BYTES:
                failed += len(urls)
                continue

            for url in urls:
                local = urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}
                proxies = {"http": proxy_url, "https": proxy_url} if proxy_url and not local else None
                try:
                    response = session.post(
                        url, data=body, headers={"Content-Type": "application/json; charset=utf-8"},
                        timeout=20, proxies=proxies, allow_redirects=False,
                    )
                    if not 200 <= response.status_code < 300:
                        print(f"[文章推送] HTTP {response.status_code}")
                        failed += 1
                    else:
                        sent += 1
                except requests.RequestException as error:
                    print(f"[文章推送] 请求失败（{type(error).__name__}）")
                    failed += 1
    print(f"[文章推送] 成功 {sent} 条，失败 {failed} 条")
    return failed == 0
