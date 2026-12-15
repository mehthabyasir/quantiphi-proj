"""Runtime settings, read from environment variables (and a local .env file)."""
import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

# Feed categories exposed to the UI, mapped to each provider's own category name.
CATEGORIES: dict[str, dict[str, str]] = {
    "tech": {"label": "Tech", "newsapi": "technology", "gnews": "technology"},
    "finance": {"label": "Finance", "newsapi": "business", "gnews": "business"},
    "global": {"label": "Global", "newsapi": "general", "gnews": "world"},
    "sports": {"label": "Sports", "newsapi": "sports", "gnews": "sports"},
}


@dataclass(frozen=True)
class Settings:
    newsapi_key: str = os.getenv("NEWSAPI_KEY", "").strip()
    gnews_key: str = os.getenv("GNEWS_KEY", "").strip()
    news_country: str = os.getenv("NEWS_COUNTRY", "us").strip() or "us"
    mongo_uri: str = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    mongo_db: str = os.getenv("MONGO_DB", "news_aggregator")
    cache_ttl_seconds: int = int(os.getenv("CACHE_TTL_MINUTES", "10")) * 60
    # Average simulated latency of the summarization "AI request"
    summary_latency_ms: int = int(os.getenv("SUMMARY_LATENCY_MS", "900"))

    @property
    def demo_mode(self) -> bool:
        return not (self.newsapi_key or self.gnews_key)


settings = Settings()
