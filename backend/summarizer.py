"""Summarization Engine: condenses an article into exactly 3 bullet points.

The engine *simulates* an AI request: it has the call shape of an LLM service
(async request, network-like latency, structured response with model metadata)
but the work is done locally by an extractive summarizer, so no AI key is
needed. Swapping in a real model only means replacing `_generate`.

Extractive method: split the text into sentences, score each by the frequency
of its keywords across the article, overlap with the headline and position in
the article, drop near-duplicates (providers often repeat the description at
the start of the content), and keep the top 3 in reading order.
"""
from __future__ import annotations

import asyncio
import math
import random
import re
import time
from collections import Counter, OrderedDict
from datetime import datetime

from pydantic import BaseModel

from .models import Article
from .recommender import keywords

MODEL_NAME = "brief-extractive-sim-1"
BULLETS = 3
MAX_WORDS = 32

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])[\"”’)]?\s+(?=[\"“‘(]?[A-Z0-9])")
_URL = re.compile(r"\(?(?:https?://|www\.)\S+\)?")
_TERMINAL = ("." ,"!", "?", "…", '"', "”", "’", ")")
# Newsletter / promo boilerplate that providers sometimes include in excerpts.
_BOILERPLATE = re.compile(r"\b(subscribe|sign up|newsletter|daily digest|daily roundup|free daily|click here|follow us|read more)\b", re.I)
_CLAUSE_SPLIT = re.compile(r";\s+|,\s+(?:but|while|although|which|and)\s+|\s+[—–]\s+")


class Summary(BaseModel):
    articleId: str
    bullets: list[str]
    model: str = MODEL_NAME
    basis: str  # "full" text or provider "excerpt"
    latencyMs: int
    cached: bool = False


def _sentences(text: str, truncated: bool = False) -> list[tuple[str, bool]]:
    """Split into (sentence, complete) pairs. With a truncated excerpt the last
    fragment usually stops mid-word: drop that word and mark it incomplete."""
    out = []
    text = _URL.sub("", text)
    for para in re.split(r"\n{2,}", text):
        for s in _SENTENCE_SPLIT.split(para.strip()):
            s = " ".join(s.split())
            if len(s.split()) >= 4:
                out.append((s, True))
    if truncated and out and not out[-1][0].endswith(_TERMINAL):
        words = out[-1][0].split()[:-1]
        if len(words) >= 8:  # shorter cut-off fragments are rarely meaningful
            out[-1] = (" ".join(words).rstrip(",;:—–-") + "…", False)
        else:
            out.pop()
    return out


def _kw(text: str) -> set[str]:
    return keywords(text.replace("’", "'"))


def _trim(sentence: str) -> str:
    words = sentence.split()
    if len(words) <= MAX_WORDS:
        return sentence
    return " ".join(words[:MAX_WORDS]).rstrip(",;:—–-") + "…"


def _similar(a: set[str], b: set[str]) -> bool:
    """Near-duplicates: high overlap, or one sentence mostly contained in the other."""
    if not (a and b):
        return False
    common = len(a & b)
    return common / len(a | b) > 0.6 or common / min(len(a), len(b)) >= 0.7


def summarize_text(article: Article) -> list[str]:
    sentences = _sentences(article.description) + _sentences(article.content, article.contentTruncated)
    title_kw = _kw(article.title)
    kw = [_kw(s) for s, _ in sentences]
    freq = Counter(w for k in kw for w in k)

    scored = []
    for i, ((s, complete), k) in enumerate(zip(sentences, kw)):
        if not k:
            continue
        importance = sum(freq[w] for w in k) / math.sqrt(len(k))
        headline = 1.5 * len(k & title_kw)
        position = 1.0 / (1 + i)
        score = importance + headline + position
        if not complete:
            score *= 0.5
        if _BOILERPLATE.search(s):
            score *= 0.2
        if _similar(k, title_kw):  # the card already shows the headline
            score *= 0.3
        scored.append((score, i, s, k))

    chosen: list[tuple[int, str, set[str]]] = []
    for _, i, s, k in sorted(scored, reverse=True):
        if len(chosen) == BULLETS:
            break
        if any(_similar(k, ck) for _, _, ck in chosen):
            continue
        chosen.append((i, s, k))
    bullets = [_trim(s) for _, s, _ in sorted(chosen)]

    # Short provider excerpts can have fewer than 3 sentences: split long ones into clauses.
    if len(bullets) < BULLETS:
        expanded = []
        for b in bullets:
            parts = [] if b.endswith("…") else [p.strip().rstrip(".") for p in _CLAUSE_SPLIT.split(b)]
            # Only split when every piece can stand alone as a bullet.
            ok = len(parts) > 1 and all(len(p.split()) >= 6 for p in parts)
            expanded.extend(parts if ok else [b])
        bullets = [p[0].upper() + p[1:] + ("" if p.endswith(("…", ".", "!", "?")) else ".") for p in expanded][:BULLETS]

    # Still short (e.g. headline-only articles): fall back to what we know for certain.
    if len(bullets) < BULLETS and not any(_similar(_kw(b), title_kw) for b in bullets):
        bullets.insert(0, article.title.rstrip(".") + ".")
    if len(bullets) < BULLETS:
        try:
            when = datetime.fromisoformat(article.publishedAt.replace("Z", "+00:00")).strftime("%d %b %Y")
            bullets.append(f"Reported by {article.source} on {when}.")
        except ValueError:
            bullets.append(f"Reported by {article.source}.")
    if len(bullets) < BULLETS:
        bullets.append("The provider shared only a short excerpt; open the original for full details.")
    return bullets[:BULLETS]


class SummarizationEngine:
    def __init__(self, latency_ms: int = 900, cache_size: int = 500):
        self.latency_ms = latency_ms
        self._cache: OrderedDict[str, Summary] = OrderedDict()
        self._cache_size = cache_size

    async def summarize(self, article: Article) -> Summary:
        if (hit := self._cache.get(article.id)) is not None:
            self._cache.move_to_end(article.id)
            return hit.model_copy(update={"cached": True, "latencyMs": 0})

        start = time.monotonic()
        # Simulated model round-trip: network + inference time, with jitter.
        if self.latency_ms > 0:
            await asyncio.sleep(self.latency_ms * random.uniform(0.6, 1.4) / 1000)
        bullets = await asyncio.to_thread(summarize_text, article)
        result = Summary(
            articleId=article.id,
            bullets=bullets,
            basis="excerpt" if article.contentTruncated or not article.content else "full",
            latencyMs=round((time.monotonic() - start) * 1000),
        )
        self._cache[article.id] = result
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return result
