"""MongoDB persistence for per-user reading history and bookmarks.

Each entry is one document: {userId, articleId, article: {...card JSON...}, savedAt}.
A unique (userId, articleId) index makes saves idempotent.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import PyMongoError

log = logging.getLogger("db")

KINDS = ("history", "bookmarks")


class Store:
    def __init__(self, uri: str, db_name: str):
        try:
            client = MongoClient(uri, serverSelectionTimeoutMS=2000, tz_aware=True)
            client.admin.command("ping")
            self.backend = "mongodb"
        except PyMongoError as exc:
            import mongomock

            log.warning("MongoDB unreachable at %s (%s). Using in-memory store; data will not persist.",
                        uri, exc.__class__.__name__)
            client = mongomock.MongoClient(tz_aware=True)
            self.backend = "in-memory"
        self.db = client[db_name]
        for kind in KINDS:
            coll = self.db[kind]
            coll.create_index([("userId", ASCENDING), ("articleId", ASCENDING)], unique=True)
            coll.create_index([("userId", ASCENDING), ("savedAt", DESCENDING)])

    def add(self, kind: str, user_id: str, article: dict) -> dict:
        now = datetime.now(timezone.utc)
        update = {"$set": {"article": article}}
        if kind == "history":
            # Re-reading moves the article back to the top of history.
            update["$set"]["savedAt"] = now
        else:
            update["$setOnInsert"] = {"savedAt": now}
        self.db[kind].update_one({"userId": user_id, "articleId": article["id"]}, update, upsert=True)
        doc = self.db[kind].find_one({"userId": user_id, "articleId": article["id"]})
        return self._out(doc)

    def list(self, kind: str, user_id: str, limit: int = 200) -> list[dict]:
        cur = self.db[kind].find({"userId": user_id}).sort("savedAt", DESCENDING).limit(limit)
        return [self._out(d) for d in cur]

    def ids(self, kind: str, user_id: str) -> list[str]:
        return [d["articleId"] for d in self.db[kind].find({"userId": user_id}, {"articleId": 1})]

    def remove(self, kind: str, user_id: str, article_id: str) -> bool:
        return self.db[kind].delete_one({"userId": user_id, "articleId": article_id}).deleted_count > 0

    def clear(self, kind: str, user_id: str) -> int:
        return self.db[kind].delete_many({"userId": user_id}).deleted_count

    @staticmethod
    def _out(doc: dict) -> dict:
        saved = doc["savedAt"]
        if saved.tzinfo is None:
            saved = saved.replace(tzinfo=timezone.utc)
        return {**doc["article"], "savedAt": saved.isoformat().replace("+00:00", "Z")}
