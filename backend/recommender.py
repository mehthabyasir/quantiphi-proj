"""'For You' ranking: score fresh articles by affinity with the user's history and bookmarks.

Signals: category share (what topics the user reads) and headline keywords
(what subjects the user reads about), plus a recency bonus. Already-read and
bookmarked articles are excluded. Each result carries a human-readable `reason`.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime, timezone

from .config import CATEGORIES
from .models import Article

_WORD = re.compile(r"[a-z][a-z0-9'-]{3,}")
_STOP = set("""
about after again against also among amid amidst back because been before being between both could
does doing down during each from further have having here into just more most much need over
says said same should since some such than that their them then there these they this those
through under until very want were what when where which while will with would year years your
news report reports today week first last make makes new""".split())

BOOKMARK_WEIGHT = 2.0
HISTORY_WEIGHT = 1.0
RECENCY_HALF_LIFE_H = 24.0


def keywords(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def _age_hours(iso: str, now: datetime) -> float:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return 48.0
    return max(0.0, (now - dt).total_seconds() / 3600)


def build_profile(history: list[dict], bookmarks: list[dict]) -> tuple[Counter, Counter]:
    cats, words = Counter(), Counter()
    for items, weight in ((history, HISTORY_WEIGHT), (bookmarks, BOOKMARK_WEIGHT)):
        for a in items:
            if a.get("category") in CATEGORIES:
                cats[a["category"]] += weight
            for w in keywords(a.get("title", "")):
                words[w] += weight
    return cats, words


def rank(candidates: list[Article], history: list[dict], bookmarks: list[dict]) -> tuple[list[Article], bool]:
    exclude = {a["id"] for a in history} | {a["id"] for a in bookmarks}
    cats, words = build_profile(history, bookmarks)
    personalized = bool(cats or words)
    now = datetime.now(timezone.utc)
    cat_total = sum(cats.values()) or 1
    top_word_weight = max(words.values(), default=1)

    scored = []
    for art in candidates:
        if art.id in exclude:
            continue
        recency = math.pow(0.5, _age_hours(art.publishedAt, now) / RECENCY_HALF_LIFE_H)
        cat_score = cats.get(art.category, 0) / cat_total
        matched = sorted(
            (w for w in keywords(art.title) if w in words), key=lambda w: words[w], reverse=True
        )
        kw_score = sum(words[w] for w in matched) / top_word_weight
        score = 3.0 * cat_score + 1.5 * min(kw_score, 3.0) + recency

        reason = None
        if personalized:
            if matched:
                reason = f"Because you read about “{matched[0]}”"
            elif cat_score > 0:
                reason = f"More from {CATEGORIES[art.category]['label']}"
            else:
                reason = "Something different"
        scored.append((score, art.model_copy(update={"reason": reason})))

    scored.sort(key=lambda s: s[0], reverse=True)
    return _diversify([a for _, a in scored]), personalized


def _diversify(ranked: list[Article], max_run: int = 3) -> list[Article]:
    """Avoid long runs from a single category so the feed doesn't collapse into one topic."""
    out, pending = [], list(ranked)
    while pending:
        recent = [a.category for a in out[-max_run:]]
        pick = 0
        if len(recent) == max_run and len(set(recent)) == 1:
            pick = next((i for i, a in enumerate(pending) if a.category != recent[0]), 0)
        out.append(pending.pop(pick))
    return out
