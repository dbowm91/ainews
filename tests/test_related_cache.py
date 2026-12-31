"""Regression tests for related-article cache limits."""


class _DictCache:
    def __init__(self):
        self.store = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ttl=120):
        self.store[key] = list(value)


def test_related_cache_keys_include_limit(app, create_article, create_source, monkeypatch):
    from extensions import db
    from services import related

    cache = _DictCache()
    monkeypatch.setattr(related, "get_response_cache", lambda: cache)
    with app.app_context():
        source = create_source(source_key="related-cache-source")
        origin = create_article(source=source, original_title="Origin")
        candidates = [
            create_article(source=source, original_title=f"Candidate {index}") for index in range(3)
        ]
        db.session.commit()
        monkeypatch.setattr(
            related,
            "find_related_articles",
            lambda article, limit: candidates[:limit],
        )
        first = related.find_related_articles_cached(origin, limit=1)
        assert [article.id for article in first] == [candidates[0].id]
        second = related.find_related_articles_cached(origin, limit=3)
        assert [article.id for article in second] == [article.id for article in candidates]
        assert f"pub:related:v2:{origin.id}:limit:1" in cache.store
        assert f"pub:related:v2:{origin.id}:limit:3" in cache.store


def test_cached_related_results_respect_requested_limit(app, create_article, create_source, monkeypatch):
    from extensions import db
    from services import related

    cache = _DictCache()
    monkeypatch.setattr(related, "get_response_cache", lambda: cache)
    with app.app_context():
        source = create_source(source_key="related-cache-source-2")
        origin = create_article(source=source, original_title="Origin")
        candidates = [
            create_article(source=source, original_title=f"Candidate {index}") for index in range(3)
        ]
        db.session.commit()
        cache.store[f"pub:related:v2:{origin.id}:limit:2"] = [article.id for article in candidates]
        monkeypatch.setattr(
            related,
            "find_related_articles",
            lambda article, limit: (_ for _ in ()).throw(AssertionError("loader should not run")),
        )
        result = related.find_related_articles_cached(origin, limit=2)
        assert [article.id for article in result] == [candidates[0].id, candidates[1].id]
