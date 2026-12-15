"""'Related coverage' for the reading view.

Ranks cached articles against the one being read:
1. Same story / related: cosine similarity of IDF-weighted headline+description
   keywords, so rare shared terms ("Vellum", "Nvidia") count far more than common ones.
2. Then the latest articles from the same category, so the scroll never dead-ends.
"""
from __future__ import annotations

import math
from collections import Counter

from .aggregator import _title_key
from .config import CATEGORIES
from .models import Article
from .recommender import keywords

SAME_STORY = 0.40   # similarity at or above which two articles cover the same event
RELATED = 0.12      # minimum similarity for a topical match
MIN_SHARED = 2      # ...which must also share at least this many keywords


def _kw(a: Article) -> set[str]:
    return keywords(f"{a.title} {a.description}".replace("’", "'"))


def rank_related(target: Article, candidates: list[Article]) -> list[Article]:
    # Dedupe across category pools; drop the article itself and syndicated copies of it.
    target_title = _title_key(target.title)
    pool, seen = [], {target.id}
    for a in candidates:
        if a.id in seen or _title_key(a.title) == target_title:
            continue
        seen.add(a.id)
        pool.append(a)

    docs = {a.id: _kw(a) for a in pool}
    target_kw = _kw(target)
    df = Counter(w for k in docs.values() for w in k)
    n = len(docs) + 1
    idf = {w: math.log((n + 1) / (df[w] + 1)) + 1 for w in set(df) | target_kw}
    norm_t = math.sqrt(sum(idf[w] ** 2 for w in target_kw)) or 1.0

    matches, rest = [], []
    for a in pool:
        k = docs[a.id]
        shared = target_kw & k
        sim = 0.0
        if shared:
            norm_a = math.sqrt(sum(idf[w] ** 2 for w in k)) or 1.0
            sim = sum(idf[w] ** 2 for w in shared) / (norm_t * norm_a)
        if sim >= SAME_STORY:
            matches.append((sim, a.model_copy(update={"reason": "Same story"})))
        elif sim >= RELATED and len(shared) >= MIN_SHARED:
            top = max(shared, key=lambda w: idf[w])
            matches.append((sim, a.model_copy(update={"reason": f"Related: “{top}”"})))
        else:
            rest.append(a)

    matches.sort(key=lambda m: m[0], reverse=True)

    if target.category in CATEGORIES:
        label = CATEGORIES[target.category]["label"]
        fill = [a.model_copy(update={"reason": f"More in {label}"}) for a in rest if a.category == target.category]
    else:  # search results have no category: fall back to the latest across all
        fill = [a.model_copy(update={"reason": "Latest news"}) for a in rest]
    fill.sort(key=lambda a: a.publishedAt, reverse=True)
    return [a for _, a in matches] + fill
