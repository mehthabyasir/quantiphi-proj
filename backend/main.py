"""FastAPI app: news feed, search, 'For You' recommendations, history & bookmarks API, static UI."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles

from . import recommender
from .aggregator import AggregationError, Aggregator, paginate
from .config import CATEGORIES, settings
from .db import KINDS, Store
from .models import Article, ArticlePage
from .providers import DemoProvider, GNewsProvider, NewsAPIProvider
from .related import rank_related
from .summarizer import SummarizationEngine, Summary

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
# httpx logs full request URLs at INFO, and both providers put the API key in the query string.
logging.getLogger("httpx").setLevel(logging.WARNING)
FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    client = httpx.AsyncClient(headers={"User-Agent": "news-aggregator/1.0"})
    providers = []
    if settings.newsapi_key:
        providers.append(NewsAPIProvider(settings, client))
    if settings.gnews_key:
        providers.append(GNewsProvider(settings, client))
    if not providers:
        logging.getLogger("app").warning("No NEWSAPI_KEY or GNEWS_KEY set: serving demo articles.")
        providers.append(DemoProvider())
    app.state.aggregator = Aggregator(providers, settings.cache_ttl_seconds)
    app.state.store = await run_in_threadpool(Store, settings.mongo_uri, settings.mongo_db)
    app.state.summarizer = SummarizationEngine(settings.summary_latency_ms)
    yield
    await client.aclose()


app = FastAPI(title="News Aggregator", lifespan=lifespan)

PageNo = Annotated[int, Query(ge=1, le=100)]
PageSize = Annotated[int, Query(ge=1, le=50)]


def user_id(x_user_id: Annotated[str, Header(pattern=r"^[A-Za-z0-9-]{8,64}$")]) -> str:
    """Anonymous per-browser identity (a UUID kept in localStorage). Not authentication."""
    return x_user_id


UserId = Annotated[str, Depends(user_id)]


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise HTTPException(404, "Unknown collection")
    return kind


# --------------------------------------------------------------------------- feed
@app.get("/api/config")
def get_config():
    return {
        "categories": [{"key": k, "label": v["label"]} for k, v in CATEGORIES.items()],
        "demoMode": settings.demo_mode,
        "providers": [p.name for p in app.state.aggregator.providers],
        "storage": app.state.store.backend,
    }


@app.get("/api/articles", response_model=ArticlePage)
async def get_articles(category: str = "tech", page: PageNo = 1, pageSize: PageSize = 12):
    if category not in CATEGORIES:
        raise HTTPException(400, f"category must be one of {list(CATEGORIES)}")
    try:
        pool, warnings = await app.state.aggregator.category(category)
    except AggregationError as exc:
        raise HTTPException(502, f"Could not load news: {exc}")
    return paginate(pool, page, pageSize, warnings=warnings)


@app.get("/api/search", response_model=ArticlePage)
async def search(q: Annotated[str, Query(min_length=2, max_length=100)], page: PageNo = 1, pageSize: PageSize = 12):
    try:
        pool, warnings = await app.state.aggregator.search(q)
    except AggregationError as exc:
        raise HTTPException(502, f"Search failed: {exc}")
    return paginate(pool, page, pageSize, warnings=warnings)


@app.get("/api/recommendations", response_model=ArticlePage)
async def recommendations(uid: UserId, page: PageNo = 1, pageSize: PageSize = 12):
    agg: Aggregator = app.state.aggregator
    results = await asyncio.gather(*(agg.category(c) for c in CATEGORIES), return_exceptions=True)
    pools = [r[0] for r in results if not isinstance(r, Exception)]
    warnings = [w for r in results if not isinstance(r, Exception) for w in r[1]]
    if not pools:
        raise HTTPException(502, "Could not load news for recommendations")
    candidates = [a for pool in pools for a in pool]

    store: Store = app.state.store
    history, bookmarks = await asyncio.gather(
        run_in_threadpool(store.list, "history", uid), run_in_threadpool(store.list, "bookmarks", uid)
    )
    ranked, personalized = recommender.rank(candidates, history, bookmarks)
    return paginate(ranked, page, pageSize, personalized=personalized, warnings=warnings)


async def _all_categories(agg: Aggregator) -> tuple[list[Article], list[str]]:
    results = await asyncio.gather(*(agg.category(c) for c in CATEGORIES), return_exceptions=True)
    ok = [r for r in results if not isinstance(r, Exception)]
    if not ok:
        raise HTTPException(502, "Could not load news")
    return [a for pool, _ in ok for a in pool], [w for _, warns in ok for w in warns]


@app.post("/api/related", response_model=ArticlePage)
async def related_articles(article: Article, page: PageNo = 1, pageSize: PageSize = 8):
    """Articles covering the same story or topic as `article`, then more from its category."""
    candidates, warnings = await _all_categories(app.state.aggregator)
    ranked = await run_in_threadpool(rank_related, article, candidates)
    return paginate(ranked, page, pageSize, warnings=warnings)


# --------------------------------------------------------------------------- summarization
@app.post("/api/summarize", response_model=Summary)
async def summarize(article: Article):
    """Simulated AI request: condense the article into 3 bullet points."""
    return await app.state.summarizer.summarize(article)


# --------------------------------------------------------------------------- history & bookmarks
@app.get("/api/library/ids")
def library_ids(uid: UserId):
    store: Store = app.state.store
    return {kind: store.ids(kind, uid) for kind in KINDS}


@app.get("/api/{kind}")
def list_items(kind: str, uid: UserId):
    return app.state.store.list(_kind(kind), uid)


@app.post("/api/{kind}", status_code=201)
def add_item(kind: str, article: Article, uid: UserId):
    data = article.model_dump(exclude={"reason"})
    return app.state.store.add(_kind(kind), uid, data)


@app.delete("/api/{kind}/{article_id}", status_code=204)
def remove_item(kind: str, article_id: str, uid: UserId):
    if not app.state.store.remove(_kind(kind), uid, article_id):
        raise HTTPException(404, "Not found")


@app.delete("/api/{kind}")
def clear_items(kind: str, uid: UserId):
    return {"deleted": app.state.store.clear(_kind(kind), uid)}


app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
