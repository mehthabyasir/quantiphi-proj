"""The unified article card model every provider is normalized into."""
from typing import Optional

from pydantic import BaseModel, Field


class Article(BaseModel):
    id: str = Field(max_length=64)  # stable hash of the canonical URL
    title: str = Field(max_length=500)
    description: str = Field(default="", max_length=5_000)
    content: str = Field(default="", max_length=50_000)
    url: str = Field(max_length=2_000)
    imageUrl: Optional[str] = Field(default=None, max_length=2_000)
    source: str = Field(max_length=200)
    author: Optional[str] = Field(default=None, max_length=300)
    category: str = Field(max_length=32)
    publishedAt: str = Field(max_length=40)  # ISO-8601, UTC
    provider: str = Field(max_length=32)  # newsapi | gnews | demo
    contentTruncated: bool = False  # provider only returned an excerpt of the body
    reason: Optional[str] = Field(default=None, max_length=200)  # "For You" explanation


class ArticlePage(BaseModel):
    articles: list[Article]
    page: int
    hasMore: bool
    total: int
    personalized: Optional[bool] = None
    warnings: list[str] = []
