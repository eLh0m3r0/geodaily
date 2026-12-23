"""
Full article text for the few articles the issue is written from.

The pipeline's enrichment step is skipped whenever more than 100 articles
were collected — every day, with ~1,400 — so the analyzer worked from RSS
summaries of a sentence or two. Fetching only the articles that reach the
prompt (~60) takes well under two minutes and gives the model, the
perspective grid and the final fact check real source text.
"""

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Callable, List, Optional

from ..config import Config
from ..models import Article

logger = logging.getLogger(__name__)

WORKERS = 8
BUDGET_S = 90.0
MAX_CHARS = 6000
MIN_WORDS = 60
_BOILERPLATE = re.compile(
    r"\b(cookies?|subscribe|sign up|sign in|log in|newsletter|all rights reserved|enable javascript|"
    r"privacy policy|terms of (?:use|service)|advertisement|follow us|share this|listen to this|"
    r"read more|click here|your browser|access denied|captcha)\b", re.I)


def clean_text(text: str) -> str:
    """Body paragraphs only: menus, captions, bylines and calls to
    subscribe are short or carry a boilerplate phrase."""
    kept = []
    for para in re.split(r"\n+", text or ""):
        para = re.sub(r"\s+", " ", para).strip()
        words = len(para.split())
        if words < 8 or (words < 40 and _BOILERPLATE.search(para)):
            continue
        kept.append(para)
    return " ".join(kept)[:MAX_CHARS]


def usable(article: Article, text: str) -> bool:
    """The page really is this article: long enough, longer than the feed's
    summary, and about the headline (a consent wall or a section front page
    is none of these)."""
    from ..ai.editorial import content_words
    if len(text.split()) < MIN_WORDS or len(text) <= len(article.summary or ""):
        return False
    title = content_words(article.title, stem=True)
    return not title or len(title & content_words(text, stem=True)) / len(title) >= 0.4


def fetch_full_texts(articles: List[Article], fetch: Optional[Callable] = None,
                     budget_s: float = BUDGET_S) -> dict:
    """Set `full_content` on the articles whose page could be read; the rest
    keep their summary. Never raises and never exceeds `budget_s` by more
    than one request. Returns {"requested", "fetched", "seconds"}."""
    todo = [a for a in articles if a.url and len((getattr(a, 'full_content', None) or "").split()) < 150]
    stats = {"requested": len(todo), "fetched": 0, "seconds": 0.0}
    if not todo or not Config.FETCH_FULL_CONTENT:
        return stats
    start = time.time()
    try:
        if fetch is None:
            from ..collectors.article_content_fetcher import ArticleContentFetcher
            fetcher = ArticleContentFetcher()
            fetch = lambda url: fetcher.fetch_article_content(url)[0]

        def work(article):
            if time.time() - start > budget_s:
                return None
            return fetch(article.url)

        pool = ThreadPoolExecutor(max_workers=WORKERS)
        futures = {pool.submit(work, a): a for a in todo}
        done, _ = wait(futures, timeout=budget_s)
        pool.shutdown(wait=False, cancel_futures=True)
        for future in done:
            article = futures[future]
            try:
                text = clean_text(future.result() or "")
            except Exception as e:
                logger.debug(f"Full text failed for {article.url}: {e}")
                continue
            if usable(article, text):
                article.full_content = text
                article.extraction_method = "selected_full_text"
                stats["fetched"] += 1
    except Exception as e:
        logger.warning(f"Full-text fetch failed, using summaries: {e}")
    stats["seconds"] = round(time.time() - start, 1)
    logger.info(f"Full text: {stats['fetched']}/{stats['requested']} articles in {stats['seconds']}s")
    return stats
