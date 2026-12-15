import os

os.environ["NEWSAPI_KEY"] = ""
os.environ["GNEWS_KEY"] = ""
os.environ["MONGO_URI"] = "mongodb://127.0.0.1:1"  # unreachable -> in-memory fallback
os.environ["SUMMARY_LATENCY_MS"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from backend.aggregator import merge  # noqa: E402
from backend.main import app  # noqa: E402
from backend.providers import article_id, normalize_gnews, normalize_newsapi  # noqa: E402
from backend import recommender  # noqa: E402
from backend.summarizer import summarize_text  # noqa: E402

NEWSAPI_RAW = {
    "source": {"id": "the-verge", "name": "The Verge"},
    "author": "Jane Doe",
    "title": "New chip doubles battery life - The Verge",
    "description": "<p>A <b>new</b> chip.</p>",
    "url": "https://www.theverge.com/2026/chip?utm_source=x",
    "urlToImage": "https://img.example/chip.jpg",
    "publishedAt": "2026-12-15T08:00:00Z",
    "content": "The chip was announced today and it is fast… [+2345 chars]",
}
GNEWS_RAW = {
    "title": "New chip doubles battery life",
    "description": "A new chip.",
    "content": "The chip was announced today... [1234 chars]",
    "url": "https://www.theverge.com/2026/chip/",
    "image": "https://img.example/chip2.jpg",
    "publishedAt": "2026-12-15T09:00:00+01:00",
    "source": {"name": "The Verge", "url": "https://www.theverge.com"},
}


def test_normalizers_produce_same_unified_shape():
    a = normalize_newsapi(NEWSAPI_RAW, "tech")
    b = normalize_gnews(GNEWS_RAW, "tech")
    assert a.id == b.id  # same story, different URL decorations
    assert a.description == "A new chip."
    assert a.content.endswith("it is fast") and a.contentTruncated
    assert b.contentTruncated and b.imageUrl == "https://img.example/chip2.jpg"
    assert b.publishedAt == "2026-12-15T08:00:00Z"
    assert set(a.model_dump()) == set(b.model_dump())


def test_removed_articles_are_skipped():
    assert normalize_newsapi({**NEWSAPI_RAW, "title": "[Removed]"}, "tech") is None


def test_merge_dedupes_by_url_and_headline():
    a = normalize_newsapi(NEWSAPI_RAW, "tech")
    b = normalize_gnews({**GNEWS_RAW, "url": "https://mirror.example/chip"}, "tech")
    assert len(merge([[a], [b]])) == 1


def test_recommender_prefers_read_topics_and_excludes_read():
    tech = normalize_newsapi(NEWSAPI_RAW, "tech")
    sport = tech.model_copy(update={"id": "s1", "title": "Derby thriller ends in draw", "category": "sports"})
    tech2 = tech.model_copy(update={"id": "t2", "title": "Another chip startup raises funds"})
    history = [tech.model_dump()]
    ranked, personalized = recommender.rank([tech, sport, tech2], history, [])
    assert personalized
    assert [a.id for a in ranked] == ["t2", "s1"]
    assert "chip" in ranked[0].reason


def test_api_end_to_end():
    with TestClient(app) as c:
        h = {"X-User-Id": "test-user-0001"}
        cfg = c.get("/api/config").json()
        assert cfg["demoMode"] and cfg["storage"] == "in-memory"

        p1 = c.get("/api/articles", params={"category": "sports", "page": 1, "pageSize": 10}).json()
        p2 = c.get("/api/articles", params={"category": "sports", "page": 2, "pageSize": 10}).json()
        assert p1["hasMore"] and len(p1["articles"]) == 10
        assert not {a["id"] for a in p1["articles"]} & {a["id"] for a in p2["articles"]}
        assert c.get("/api/articles", params={"category": "nope"}).status_code == 400

        art = p1["articles"][0]
        assert c.post("/api/bookmarks", json=art, headers=h).status_code == 201
        assert c.post("/api/bookmarks", json=art, headers=h).status_code == 201  # idempotent
        assert c.post("/api/history", json=art, headers=h).status_code == 201
        assert [b["id"] for b in c.get("/api/bookmarks", headers=h).json()] == [art["id"]]
        assert c.get("/api/bookmarks", headers={"X-User-Id": "other-user-01"}).json() == []
        assert c.get("/api/library/ids", headers=h).json()["history"] == [art["id"]]

        recs = c.get("/api/recommendations", headers=h).json()
        assert recs["personalized"] and art["id"] not in {a["id"] for a in recs["articles"]}
        assert recs["articles"][0]["category"] == "sports"

        word = art["title"].split()[0]
        found = c.get("/api/search", params={"q": word}).json()
        assert any(a["id"] == art["id"] for a in found["articles"])

        assert c.delete(f"/api/bookmarks/{art['id']}", headers=h).status_code == 204
        assert c.delete(f"/api/bookmarks/{art['id']}", headers=h).status_code == 404
        assert c.get("/api/bookmarks").status_code == 422  # user header required


def test_summary_full_text_has_three_distinct_bullets_in_reading_order():
    art = normalize_newsapi(NEWSAPI_RAW, "tech").model_copy(update={
        "description": "A new chip doubles phone battery life, its maker said on Monday.",
        "content": (
            "A new chip doubles phone battery life, its maker said on Monday. "
            "The chip uses a smaller manufacturing process that cuts power draw. "
            "Analysts expect rivals to respond within a year. "
            "The weather in the city was mild. "
            "Phones with the chip ship in March and will cost slightly more."
        ),
        "contentTruncated": False,
    })
    bullets = summarize_text(art)
    assert len(bullets) == 3 and len(set(bullets)) == 3
    assert not any("weather" in b for b in bullets)
    text = art.content
    assert [text.index(b) for b in bullets] == sorted(text.index(b) for b in bullets)


def test_summary_short_excerpt_still_returns_three_bullets():
    art = normalize_newsapi(NEWSAPI_RAW, "tech")  # one-sentence excerpt
    bullets = summarize_text(art)
    assert len(bullets) == 3 and all(b.strip() for b in bullets)


def test_summary_headline_only():
    art = normalize_gnews({**GNEWS_RAW, "description": "", "content": ""}, "tech")
    bullets = summarize_text(art)
    assert len(bullets) == 3 and bullets[0].startswith("New chip doubles battery life")


def test_summarize_endpoint_and_cache():
    with TestClient(app) as c:
        art = c.get("/api/articles", params={"category": "tech", "pageSize": 1}).json()["articles"][0]
        first = c.post("/api/summarize", json=art).json()
        assert len(first["bullets"]) == 3 and first["basis"] == "full" and not first["cached"]
        again = c.post("/api/summarize", json=art).json()
        assert again["cached"] and again["bullets"] == first["bullets"]
        assert c.post("/api/summarize", json={"title": "x"}).status_code == 422


def _mk(i, title, category="sports", desc="", hours=0):
    from backend.models import Article
    return Article(id=f"a{i}", title=title, description=desc, url=f"https://x.example/{i}", source="S",
                   category=category, publishedAt=f"2026-12-15T{10 - hours:02d}:00:00Z", provider="demo")


def test_related_puts_same_story_first_then_fills_with_category():
    from backend.related import rank_related
    target = _mk(0, "Lindsey Vonn says she had cancer cells removed from under her eye")
    pool = [
        _mk(1, "Mancini will remain Italy coach", hours=1),
        _mk(2, "Olympian Lindsey Vonn has cancer cells removed from eyelid", hours=3),
        _mk(3, "Chip startup raises funds", category="tech"),
        _mk(4, "Lindsey Vonn says she had cancer cells removed from under her eye - ESPN"),  # syndicated copy
        target,
    ]
    ranked = rank_related(target, pool)
    assert [a.id for a in ranked] == ["a2", "a1"]
    assert ranked[0].reason == "Same story" and ranked[1].reason == "More in Sports"


def test_related_endpoint_paginates():
    with TestClient(app) as c:
        art = c.get("/api/articles", params={"category": "finance", "pageSize": 1}).json()["articles"][0]
        p1 = c.post("/api/related", params={"pageSize": 8}, json=art).json()
        p2 = c.post("/api/related", params={"page": 2, "pageSize": 8}, json=art).json()
        assert len(p1["articles"]) == 8 and p1["hasMore"]
        ids = [a["id"] for a in p1["articles"] + p2["articles"]]
        assert art["id"] not in ids and len(set(ids)) == len(ids)
        assert all(a["reason"] for a in p1["articles"])
