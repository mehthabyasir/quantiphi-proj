"""News providers and the normalizers that map their schemas onto `Article`.

NewsAPI and GNews return differently shaped JSON (e.g. `urlToImage` vs `image`,
`source.id` vs `source.url`, truncation markers in `content`). Each provider
returns already-normalized `Article` objects so the aggregator never sees raw data.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx

from .config import CATEGORIES, Settings
from .models import Article

HTTP_TIMEOUT = httpx.Timeout(10.0)

_TAG_RE = re.compile(r"<[^>]+>")
_TRUNC_RE = re.compile(r"\s*(\.\.\.|…)?\s*\[\+?\d+\s*chars\]\s*$", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


# --------------------------------------------------------------------------- helpers
def canonical_url(url: str) -> str:
    """Drop query string, fragment and trailing slash so the same story dedupes."""
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/")
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, "", ""))


def article_id(url: str) -> str:
    return hashlib.sha1(canonical_url(url).encode()).hexdigest()[:16]


def clean_text(text: Optional[str]) -> tuple[str, bool]:
    """Strip HTML and provider truncation markers. Returns (text, was_truncated)."""
    if not text:
        return "", False
    text = html.unescape(_TAG_RE.sub(" ", text))
    truncated = bool(_TRUNC_RE.search(text))
    text = _TRUNC_RE.sub("", text)
    return _WS_RE.sub(" ", text).strip(), truncated


def to_iso(ts: Optional[str]) -> str:
    if ts:
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        except ValueError:
            pass
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _valid(raw: dict) -> bool:
    title, url = raw.get("title"), raw.get("url")
    # NewsAPI replaces taken-down stories with "[Removed]" placeholders.
    return bool(title and url and title != "[Removed]" and url.startswith("http"))


# --------------------------------------------------------------------------- normalizers
def normalize_newsapi(raw: dict, category: str) -> Optional[Article]:
    if not _valid(raw):
        return None
    content, truncated = clean_text(raw.get("content"))
    description, _ = clean_text(raw.get("description"))
    source = (raw.get("source") or {}).get("name") or urlsplit(raw["url"]).netloc
    return Article(
        id=article_id(raw["url"]),
        title=clean_text(raw["title"])[0],
        description=description,
        content=content,
        url=raw["url"],
        imageUrl=raw.get("urlToImage") or None,
        source=source,
        author=raw.get("author") or None,
        category=category,
        publishedAt=to_iso(raw.get("publishedAt")),
        provider="newsapi",
        contentTruncated=truncated,
    )


def normalize_gnews(raw: dict, category: str) -> Optional[Article]:
    if not _valid(raw):
        return None
    content, truncated = clean_text(raw.get("content"))
    description, _ = clean_text(raw.get("description"))
    source = (raw.get("source") or {}).get("name") or urlsplit(raw["url"]).netloc
    return Article(
        id=article_id(raw["url"]),
        title=clean_text(raw["title"])[0],
        description=description,
        content=content,
        url=raw["url"],
        imageUrl=raw.get("image") or None,
        source=source,
        author=None,  # GNews does not expose authors
        category=category,
        publishedAt=to_iso(raw.get("publishedAt")),
        provider="gnews",
        contentTruncated=truncated,
    )


# --------------------------------------------------------------------------- providers
class Provider(Protocol):
    name: str

    async def top(self, category: str) -> list[Article]: ...
    async def search(self, query: str) -> list[Article]: ...


class ProviderError(Exception):
    pass


async def _get_json(client: httpx.AsyncClient, url: str, params: dict, provider: str) -> dict:
    try:
        resp = await client.get(url, params=params, timeout=HTTP_TIMEOUT)
    except httpx.HTTPError as exc:
        raise ProviderError(f"{provider}: network error ({exc.__class__.__name__})") from exc
    if resp.status_code != 200:
        try:
            msg = resp.json().get("message") or resp.json().get("errors")
        except ValueError:
            msg = resp.text[:200]
        raise ProviderError(f"{provider}: HTTP {resp.status_code} {msg}")
    return resp.json()


class NewsAPIProvider:
    name = "newsapi"
    BASE = "https://newsapi.org/v2"

    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.key, self.country, self.client = settings.newsapi_key, settings.news_country, client

    async def top(self, category: str) -> list[Article]:
        data = await _get_json(
            self.client,
            f"{self.BASE}/top-headlines",
            {
                "category": CATEGORIES[category]["newsapi"],
                "country": self.country,
                "pageSize": 100,
                "apiKey": self.key,
            },
            self.name,
        )
        return [a for r in data.get("articles", []) if (a := normalize_newsapi(r, category))]

    async def search(self, query: str) -> list[Article]:
        data = await _get_json(
            self.client,
            f"{self.BASE}/everything",
            {"q": query, "language": "en", "sortBy": "publishedAt", "pageSize": 100, "apiKey": self.key},
            self.name,
        )
        return [a for r in data.get("articles", []) if (a := normalize_newsapi(r, "search"))]


class GNewsProvider:
    name = "gnews"
    BASE = "https://gnews.io/api/v4"
    MAX = 10  # free plan cap per request
    MIN_INTERVAL = 1.1  # free plan allows ~1 request/second; space calls out instead of getting 429s

    def __init__(self, settings: Settings, client: httpx.AsyncClient):
        self.key, self.client = settings.gnews_key, client
        self._throttle = asyncio.Lock()
        self._last_call = 0.0

    async def _get(self, path: str, params: dict) -> dict:
        async with self._throttle:
            wait = self._last_call + self.MIN_INTERVAL - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return await _get_json(self.client, f"{self.BASE}/{path}", params, self.name)
            finally:
                self._last_call = time.monotonic()

    async def top(self, category: str) -> list[Article]:
        data = await self._get(
            "top-headlines",
            {"category": CATEGORIES[category]["gnews"], "lang": "en", "max": self.MAX, "apikey": self.key},
        )
        return [a for r in data.get("articles", []) if (a := normalize_gnews(r, category))]

    async def search(self, query: str) -> list[Article]:
        data = await self._get(
            "search",
            {"q": query, "lang": "en", "max": self.MAX, "sortby": "publishedAt", "apikey": self.key},
        )
        return [a for r in data.get("articles", []) if (a := normalize_gnews(r, "search"))]


# --------------------------------------------------------------------------- demo data
_DEMO = {
    "tech": {
        "subjects": ["Open-source AI model", "Quantum chip startup", "Smartphone maker", "Cloud provider",
                     "Chip designer", "Cybersecurity firm", "Electric-vehicle software team", "Robotics lab"],
        "actions": ["unveils", "reports breakthrough in", "faces scrutiny over", "doubles investment in",
                    "opens source code for", "delays launch of"],
        "objects": ["on-device assistants", "battery efficiency", "data-center cooling", "zero-trust networking",
                    "satellite internet", "developer tooling"],
        "sources": ["The Daily Byte", "Circuit Weekly", "Stack Report"],
    },
    "finance": {
        "subjects": ["Central bank", "Regional lender", "Retail investors", "Bond market",
                     "Fintech unicorn", "Commodity traders", "Pension fund", "Insurance giant"],
        "actions": ["signals shift on", "bets big on", "pulls back from", "warns about",
                    "rallies behind", "reshapes strategy for"],
        "objects": ["interest rates", "green bonds", "emerging markets", "digital payments",
                    "inflation outlook", "quarterly earnings"],
        "sources": ["Ledger Line", "Market Pulse", "Capital Brief"],
    },
    "global": {
        "subjects": ["Climate summit", "Coastal cities", "Trade ministers", "Aid agencies",
                     "Election observers", "Space agencies", "Health officials", "Border regions"],
        "actions": ["agree on", "push for", "struggle with", "prepare for", "call for review of", "celebrate"],
        "objects": ["flood defenses", "a new trade pact", "vaccine distribution", "renewable targets",
                    "a lunar mission", "water-sharing rules"],
        "sources": ["World Desk", "Global Dispatch", "Horizon News"],
    },
    "sports": {
        "subjects": ["Underdog club", "Olympic sprinter", "National cricket team", "Tennis veteran",
                     "Basketball rookie", "Marathon field", "Football league", "Cycling team"],
        "actions": ["stuns favourites in", "sets record at", "prepares for", "withdraws from",
                    "dominates", "returns to"],
        "objects": ["the season opener", "the world championships", "a derby clash", "the final round",
                    "an overtime thriller", "the qualifiers"],
        "sources": ["Final Whistle", "Sideline Times", "Scoreboard Daily"],
    },
}

_DEMO_PARAGRAPHS = [
    "Analysts said the development had been expected for months, but the timing still caught many "
    "observers off guard. Early reactions were mixed, with supporters pointing to long-term benefits "
    "and critics warning of short-term disruption.",
    "People familiar with the matter said discussions continued late into the night. Several details "
    "remain unresolved, and officials declined to give a firm timeline for the next steps.",
    "The move follows a year of rapid change across the sector, during which competitors have raced "
    "to adapt. Industry groups said they would publish a fuller assessment in the coming weeks.",
    "For readers following the story, the key question is how quickly the effects will be felt. "
    "Most experts agree that the impact will be gradual rather than immediate.",
]


class DemoProvider:
    """Deterministic offline articles so the app works without API keys."""

    name = "demo"
    PER_CATEGORY = 48

    def __init__(self) -> None:
        self._cache: dict[str, list[Article]] = {}

    def _build(self, category: str) -> list[Article]:
        spec = _DEMO[category]
        rng = random.Random(f"demo-{category}")
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        seen, out = set(), []
        while len(out) < self.PER_CATEGORY:
            s, a, o = rng.choice(spec["subjects"]), rng.choice(spec["actions"]), rng.choice(spec["objects"])
            title = f"{s} {a} {o}"
            if title in seen:
                continue
            seen.add(title)
            url = f"https://example.com/{category}/{len(out) + 1}-{re.sub(r'[^a-z0-9]+', '-', title.lower())}"
            aid = article_id(url)
            body = rng.sample(_DEMO_PARAGRAPHS, k=3)
            out.append(Article(
                id=aid,
                title=title,
                description=f"{s} {a} {o}, in a development that could shape the months ahead.",
                content="\n\n".join(body),
                url=url,
                imageUrl=f"https://picsum.photos/seed/{aid}/640/360",
                source=rng.choice(spec["sources"]),
                author=rng.choice(["A. Rivera", "J. Chen", "S. Okafor", "M. Novak", None]),
                category=category,
                publishedAt=(now - timedelta(hours=len(out) * 2 + rng.randint(0, 1))).isoformat().replace("+00:00", "Z"),
                provider="demo",
            ))
        return out

    async def top(self, category: str) -> list[Article]:
        if category not in self._cache:
            self._cache[category] = self._build(category)
        return self._cache[category]

    async def search(self, query: str) -> list[Article]:
        terms = [t for t in query.lower().split() if t]
        results = []
        for cat in CATEGORIES:
            for art in await self.top(cat):
                hay = f"{art.title} {art.description} {art.source}".lower()
                if all(t in hay for t in terms):
                    results.append(art)
        return results
