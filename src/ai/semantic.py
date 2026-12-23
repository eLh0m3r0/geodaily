"""
Shared sentence embeddings (the clusterer's MiniLM model) for the editorial
steps: storyline continuity, blindspot screening, story coverage.

Soft dependency: every function returns None (or an empty result) when the
model cannot load, and callers fall back to their word-based rules. Nothing
here runs in DRY_RUN or in unit tests unless a test sets the model itself.
"""

import logging
from typing import Dict, List, Optional, Sequence

import numpy as np

logger = logging.getLogger(__name__)

_model = None
_failed = False
# url -> unit vector, filled by the clusterer so the pool (~1,400 articles)
# is embedded once per run. A side table on purpose: vectors on the Article
# objects would end up in the JSON archives.
_article_vectors: Dict[str, np.ndarray] = {}
# text -> unit vector: the same history is compared against many candidates
_text_vectors: Dict[str, np.ndarray] = {}


def set_model(model) -> None:
    """Share an already loaded model (anything with .embed(list of str))."""
    global _model, _failed
    _model, _failed = model, model is None


def remember(urls: Sequence[str], vectors) -> None:
    for url, vec in zip(urls, vectors):
        if url:
            _article_vectors[url] = vec


def embed_texts(texts: Sequence[str]) -> Optional[np.ndarray]:
    """Unit vectors for `texts`, or None when the model is unavailable."""
    global _model, _failed
    if not texts or _failed:
        return None
    try:
        if _model is None:
            from fastembed import TextEmbedding
            from ..processors.embedding_clusterer import EMBED_MODEL
            _model = TextEmbedding(model_name=EMBED_MODEL)
        new = [t for t in dict.fromkeys(texts) if t not in _text_vectors]
        if new:
            vectors = np.array(list(_model.embed(new)), dtype=np.float32)
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            _text_vectors.update(zip(new, vectors / norms))
        return np.vstack([_text_vectors[t] for t in texts])
    except Exception as e:
        logger.warning(f"Embeddings unavailable, using word-based rules: {e}")
        _failed = True
        return None


def article_vectors(articles: List) -> Optional[np.ndarray]:
    """Unit vectors for `articles`, reusing the clusterer's where known."""
    if not articles:
        return None
    missing = [a for a in articles if a.url not in _article_vectors]
    if missing:
        vecs = embed_texts([f"{a.title}. {(a.summary or '')[:300]}" for a in missing])
        if vecs is None:
            return None
        remember([a.url for a in missing], vecs)
    return np.vstack([_article_vectors[a.url] for a in articles])


def max_similarity(text: str, others: Sequence[str]) -> Optional[float]:
    """Highest cosine between `text` and any of `others`, None if unknown."""
    others = [o for o in others if o]
    if not text or not others:
        return None
    vecs = embed_texts([text] + others)
    return None if vecs is None else float((vecs[1:] @ vecs[0]).max())
