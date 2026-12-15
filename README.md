# Brief — News Aggregator

A personalized news reader that pulls from NewsAPI and GNews, normalizes both into one article card model, and stores per-user reading history and bookmarks in MongoDB.

## Run it

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env          # add NEWSAPI_KEY and/or GNEWS_KEY
.venv/bin/uvicorn backend.main:app --port 8077
# open http://localhost:8077
```

- **No API keys?** The app serves built-in demo articles and shows a banner saying so.
- **No MongoDB?** It falls back to an in-memory store (via `mongomock`) and shows a banner. Bookmarks and history then last only until the server restarts. Start MongoDB locally (`brew services start mongodb-community`) or set `MONGO_URI` to an Atlas URI for real persistence.

Tests: `.venv/bin/python -m pytest -q`

## Tech stack
| Layer | Tools |
|---|---|
| Backend | Python 3.11, FastAPI, Uvicorn, httpx (async calls to the news APIs), Pydantic (the unified `Article` model) |
| Database | MongoDB via PyMongo; `mongomock` as an in-memory fallback and in tests |
| Frontend | Plain HTML, CSS and JavaScript (no framework or build step), served by FastAPI |
| News sources | NewsAPI.org, GNews.io |
| Tests | pytest with FastAPI's TestClient |

## How AI tools were used
This project was built with **Claude Code** (Anthropic's AI coding assistant) as a pair programmer.
- **The developer** provided the problem statement and chose which features to build, including the hybrid "related coverage" approach. They also supplied the API keys, ran the app, and reviewed the results.
- **The AI** wrote most of the code and tests, proposed the two extra features (For You and cross-source search), and tested the code against the live NewsAPI and GNews APIs. Problems found that way were fixed: GNews's rate limit, API keys appearing in logs, and the summary quality issues.

All code was reviewed and run locally before committing.

## Features

### Required
| Feature | Where |
|---|---|
| Infinite scroll feed with cards (thumbnail, headline, source tag, timestamp) | `frontend/app.js` (`loadMore`, IntersectionObserver sentinel) |
| Sticky category tabs: Tech, Finance, Global, Sports | `.topbar` in `frontend/styles.css`, `renderTabs` |
| Reading mode modal with **Add to History** and **Bookmark** | `<dialog id="reader">`, `openReader`, `toggle` |
| Aggregation pipeline: NewsAPI + GNews → unified `Article` model, merged, deduped, sorted, cached, paginated | `backend/providers.py`, `backend/aggregator.py`, `backend/models.py` |
| History and bookmarks persisted per user in MongoDB | `backend/db.py` |

### Additional feature 1: "For You" personalized feed
The ★ For You tab ranks fresh articles from every category by how well they match the user's history and bookmarks. Bookmarks count twice as much as history.
- **Signals:** how often the user reads each category, overlap with headline keywords from articles they read, and a recency decay with a 24-hour half-life.
- **Filtering:** articles the user has already read or saved are excluded, and the feed avoids long runs from a single category.
- **Explanations:** each card says why it was picked, for example *Because you read about "chip"* or *More from Tech*.
- **New users:** with no history yet, the tab shows the latest news and a hint to start reading.

Code: `backend/recommender.py`, `GET /api/recommendations`.

### Additional feature 2: Cross-source search
The header search box queries NewsAPI `/everything` and GNews `/search` together. Results go through the same normalize, dedupe and paginate pipeline, so they scroll infinitely like the main feed.
- Typing triggers a search after a 450 ms pause (debounced).
- Results are cached per query.
- Search URLs are shareable, e.g. `#search=climate`.

Code: `GET /api/search`.

### Summarization Engine
Every card has a **✦ Summarize** button. Clicking it sends the article to `POST /api/summarize`, which simulates an AI request: a delay of about 0.9 s with random variation (set with `SUMMARY_LATENCY_MS`), then a structured response with model metadata. The card widens and shows a **3-bullet summary** in place of the description. Click the button again to switch back.

How the summary is built (`backend/summarizer.py`):
- Each sentence is scored by how common its keywords are across the article, how much it overlaps the headline, and how early it appears.
- Near-duplicates, sentences that just repeat the headline, newsletter boilerplate, URLs and cut-off excerpt fragments are down-ranked or removed.
- The top 3 are shown in reading order.
- Short excerpts still produce 3 bullets: long sentences are split into clauses, then the headline and source are used.
- Summaries are cached per article.

Replacing `summarize_text` with a call to a real model is the only change needed to make it a real AI request.

### Related coverage (bottom of the reading view)
Below every article in the reader is a **Related coverage** list that loads more as you scroll (`POST /api/related`, `backend/related.py`).
1. **Same story / Related** come first. They're found by comparing the open article's headline and description with every cached article. Rare shared words ("Vellum", "Nvidia") count much more than common ones, and syndicated copies of the article itself are skipped.
2. **More in {category}** follows, newest first, so the list never runs out.

Clicking an item opens it in the same reader, and a **← Back** link returns to the previous article. Matches only come from the articles currently cached (about 260 with both keys), so many stories show mostly category items.

## API
| Method | Path | Notes |
|---|---|---|
| GET | `/api/articles?category=tech&page=1&pageSize=12` | `category` ∈ tech, finance, global, sports |
| GET | `/api/search?q=…&page=1` | |
| GET | `/api/recommendations?page=1` | needs `X-User-Id` |
| GET / POST / DELETE | `/api/bookmarks`, `/api/history` | POST body = article JSON; DELETE without id clears |
| DELETE | `/api/bookmarks/{id}`, `/api/history/{id}` | |
| GET | `/api/library/ids` | ids of saved articles, used to show button states |

**User identity:** each browser generates a UUID, stores it in localStorage, and sends it as `X-User-Id`. This keeps every user's data separate, but it is **not authentication**. Add real login before deploying publicly.

**MongoDB documents:** `{userId, articleId, article: {…card…}, savedAt}` in the `history` and `bookmarks` collections. A unique index on `(userId, articleId)` stops the same article being saved twice.

## Provider notes
- NewsAPI's free plan returns only the first ~200 characters of each article body, and only works from `localhost`. The reader marks shortened articles and links to the original.
- GNews's free plan returns at most 10 articles per request and allows about one request per second. The app spaces GNews calls 1.1 s apart, so the first load of For You (four categories) takes a few seconds; after that it is cached. The pool merges both providers when both keys are set.
- If one provider fails, the other's results are still shown, and the failed request is retried after 60 seconds instead of the full cache TTL.
