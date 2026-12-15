"""Content aggregation pipeline: fan out to providers, merge, dedupe, sort, cache, paginate."""
from __future__ import annotations

import asyncio
import logging
import re
import time

from .models import Article, ArticlePage
from .providers import Provider, ProviderError

log = logging.getLogger("aggregator")

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _title_key(title: str) -> str:
    # Many outlets append " - Source Name" to syndicated headlines.
    base = re.split(r"\s[-|–]\s", title)[0]
    return _NON_ALNUM.sub("", base.lower())


def merge(batches: list[list[Article]]) -> list[Article]:
    """Dedupe by canonical URL id and normalized headline; newest first."""
    seen_ids, seen_titles, merged = set(), set(), []
    for batch in batches:
        for art in batch:
            tkey = _title_key(art.title)
            if art.id in seen_ids or tkey in seen_titles:
                continue
            seen_ids.add(art.id)
            seen_titles.add(tkey)
            merged.append(art)
    merged.sort(key=lambda a: a.publishedAt, reverse=True)
    return merged


def paginate(pool: list[Article], page: int, page_size: int, **extra) -> ArticlePage:
    start = (page - 1) * page_size
    return ArticlePage(
        articles=pool[start : start + page_size],
        page=page,
        hasMore=start + page_size < len(pool),
        total=len(pool),
        **extra,
    )


class AggregationError(Exception):
    pass


class Aggregator:
    def __init__(self, providers: list[Provider], ttl_seconds: int):
        self.providers = providers
        self.ttl = ttl_seconds
        self._cache: dict[str, tuple[float, list[Article], list[str]]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def _collect(self, key: str, make_calls) -> tuple[list[Article], list[str]]:
        hit = self._cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1], hit[2]
        # One upstream fetch per key even if many scroll requests arrive at once.
        async with self._locks.setdefault(key, asyncio.Lock()):
            hit = self._cache.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1], hit[2]
            results = await asyncio.gather(*make_calls(), return_exceptions=True)
            batches, warnings = [], []
            for provider, res in zip(self.providers, results):
                if isinstance(res, Exception):
                    msg = str(res) if isinstance(res, ProviderError) else f"{provider.name}: {res!r}"
                    log.warning("provider failed: %s", msg)
                    warnings.append(msg)
                else:
                    batches.append(res)
            if not batches:
                raise AggregationError("; ".join(warnings) or "no providers configured")
            pool = merge(batches)
            # Partial failures are cached briefly so a flaky provider is retried soon.
            ttl = self.ttl if not warnings else min(self.ttl, 60)
            self._cache[key] = (time.monotonic() + ttl, pool, warnings)
            return pool, warnings

    async def category(self, category: str) -> tuple[list[Article], list[str]]:
        return await self._collect(f"cat:{category}", lambda: [p.top(category) for p in self.providers])

    async def search(self, query: str) -> tuple[list[Article], list[str]]:
        q = " ".join(query.lower().split())
        return await self._collect(f"q:{q}", lambda: [p.search(q) for p in self.providers])
