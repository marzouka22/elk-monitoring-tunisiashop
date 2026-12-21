from datetime import datetime, timezone

import pytest

import logs_stats
import response_cache as cache
from app import create_app
from fake_redis import FakeRedis
from redis_guard import RedisGuard


class FakeEs:
    """Faux Elasticsearch : compte les appels pour montrer qu'un résultat en cache n'interroge pas Elasticsearch."""

    def __init__(self, total=7, error=None):
        self.total, self.error = total, error
        self.searches, self.counts = [], []

    def search(self, **kwargs):
        self.searches.append(kwargs)
        if self.error:
            raise self.error
        response = {"took": 6, "hits": {"total": {"value": self.total, "relation": "eq"}, "hits": [
            {"_id": "abcdefghij1234", "_source": {"@timestamp": "2026-12-06T10:00:00.000Z", "level": "ERROR"}}]}}
        if "aggs" in kwargs:
            response["aggregations"] = {
                "by_level": {"buckets": [{"key": "ERROR", "doc_count": 1}]},
                "by_service": {"buckets": []},
                "response_time": {"count": 1, "min": 10.0, "max": 10.0, "avg": 10.0, "sum": 10.0},
                "response_time_p95": {"values": {"95.0": 10.0}},
                "over_time": {"buckets": []},
            }
        return response

    def count(self, index, query):
        self.counts.append((index, query))
        return {"count": 0}


def make_client(es, redis=None, db=None, **config):
    app = create_app(checks={n: (lambda: None) for n in ("mongodb", "redis", "elasticsearch")}, config=config or None)
    app.extensions["db"] = db
    app.extensions["clients"] = {"elasticsearch": es}
    if redis is not None:
        app.extensions["redis_guard"] = RedisGuard(redis)
    return app.test_client()


def params(**changes):
    base = {"q": "", "levels": [], "services": [], "upload_id": "", "date_from": None, "date_to": None,
            "sort": "timestamp", "order": "desc", "page": 1, "per_page": 50}
    base.update(changes)
    return base


# --- Clés de cache ---------------------------------------------------------------------------------

def test_equivalent_searches_share_a_cache_key():
    assert cache.search_key(params(levels=["error", "WARNING"])) == cache.search_key(params(levels=["warning", "ERROR"]))
    assert cache.search_key(params(services=["Payment"])) == cache.search_key(params(services=["payment"]))


def test_different_searches_have_different_keys():
    base = cache.search_key(params(q="a"))
    for change in ({"q": "b"}, {"page": 2}, {"per_page": 10}, {"sort": "level"}, {"order": "asc"},
                   {"upload_id": "UP-1"}, {"levels": ["error"]},
                   {"date_from": datetime(2026, 12, 5, tzinfo=timezone.utc)}):
        assert cache.search_key(params(**{"q": "a", **change})) != base, change


def test_search_and_stats_keys_do_not_collide_and_have_a_readable_prefix():
    stats = {"date_from": None, "date_to": None, "interval": "day"}
    assert cache.stats_key(stats).startswith("logops:cache:stats:")
    assert cache.search_key(params()).startswith("logops:cache:search:")
    assert cache.stats_key(stats) != cache.stats_key({**stats, "interval": "hour"})


# --- fetch_or_compute ---------------------------------------------------------------------------------

def test_miss_then_hit_and_the_value_is_computed_once():
    redis, calls = FakeRedis(), []
    guard = RedisGuard(redis)

    def compute():
        calls.append(1)
        return {"valeur": "é", "n": len(calls)}

    first = cache.fetch_or_compute(guard, "k", 60, compute)
    second = cache.fetch_or_compute(guard, "k", 60, compute)
    assert first == ({"valeur": "é", "n": 1}, "MISS") and second == ({"valeur": "é", "n": 1}, "HIT")
    assert len(calls) == 1 and redis.ttl("k") == 60


def test_the_entry_expires_after_its_ttl():
    redis, calls = FakeRedis(), []
    guard = RedisGuard(redis)
    compute = lambda: calls.append(1) or {"n": len(calls)}
    cache.fetch_or_compute(guard, "k", 60, compute)
    redis.now += 59
    assert cache.fetch_or_compute(guard, "k", 60, compute)[1] == "HIT"
    redis.now += 2
    assert cache.fetch_or_compute(guard, "k", 60, compute) == ({"n": 2}, "MISS")


def test_without_redis_configured_the_value_is_computed_each_time():
    calls = []
    compute = lambda: calls.append(1) or {"n": len(calls)}
    assert cache.fetch_or_compute(None, "k", 60, compute)[1] == "BYPASS"
    assert cache.fetch_or_compute(None, "k", 60, compute)[1] == "BYPASS" and len(calls) == 2


def test_a_redis_failure_is_never_an_error_and_redis_is_skipped_during_the_cooldown():
    redis, clock, calls = FakeRedis(), [0.0], []
    redis.fail = ConnectionError("redis down")
    guard = RedisGuard(redis, cooldown=10, clock=lambda: clock[0])
    compute = lambda: calls.append(1) or {"n": len(calls)}
    assert cache.fetch_or_compute(guard, "k", 60, compute) == ({"n": 1}, "BYPASS")
    attempts = len(redis.calls)
    assert cache.fetch_or_compute(guard, "k", 60, compute)[1] == "BYPASS"
    assert len(redis.calls) == attempts  # Redis n'est pas réinterrogé pendant le délai de repos
    clock[0] = 11.0
    redis.fail = None
    assert cache.fetch_or_compute(guard, "k", 60, compute)[1] == "MISS"
    assert cache.fetch_or_compute(guard, "k", 60, compute)[1] == "HIT"


def test_a_corrupted_entry_is_recomputed():
    redis = FakeRedis()
    redis.set("k", "ceci n'est pas du JSON", ex=60)
    body, status = cache.fetch_or_compute(RedisGuard(redis), "k", 60, lambda: {"ok": True})
    assert body == {"ok": True} and status == "MISS"
    assert cache.fetch_or_compute(RedisGuard(redis), "k", 60, lambda: {"ok": False}) == ({"ok": True}, "HIT")


def test_force_refresh_recomputes_and_replaces_the_cached_value():
    guard, calls = RedisGuard(FakeRedis()), []
    compute = lambda: calls.append(1) or {"n": len(calls)}
    cache.fetch_or_compute(guard, "k", 60, compute)
    assert cache.fetch_or_compute(guard, "k", 60, compute, force_refresh=True) == ({"n": 2}, "MISS")
    assert cache.fetch_or_compute(guard, "k", 60, compute) == ({"n": 2}, "HIT")


def test_errors_from_the_computation_are_propagated_and_never_cached():
    redis = FakeRedis()
    with pytest.raises(ConnectionError):
        cache.fetch_or_compute(RedisGuard(redis), "k", 60, lambda: (_ for _ in ()).throw(ConnectionError("es down")))
    assert redis.keys_with("k") == []


# --- Recherche ----------------------------------------------------------------------------------------

def test_a_repeated_search_is_served_by_the_cache_without_calling_elasticsearch():
    es, redis = FakeEs(total=42), FakeRedis()
    client = make_client(es, redis)
    first = client.get("/search?q=passerelle&level=error")
    second = client.get("/search?q=passerelle&level=error")
    assert first.headers["X-Cache"] == "MISS" and first.get_json()["cache"] == "MISS"
    assert second.headers["X-Cache"] == "HIT" and second.get_json()["cache"] == "HIT"
    assert len(es.searches) == 1
    a, b = first.get_json(), second.get_json()
    assert a["total"] == b["total"] == 42 and a["items"] == b["items"]
    assert isinstance(b["duration_ms"], int) and b["took_ms"] == a["took_ms"]


def test_search_entries_live_60_seconds_and_stats_entries_30():
    redis = FakeRedis()
    client = make_client(FakeEs(), redis)
    client.get("/search?q=a")
    client.get("/api/v1/stats")
    (search_key,) = redis.keys_with("logops:cache:search:")
    (stats_key,) = redis.keys_with("logops:cache:stats:")
    assert redis.ttl(search_key) == 60 and redis.ttl(stats_key) == 30


def test_a_different_search_is_a_miss():
    es, redis = FakeEs(), FakeRedis()
    client = make_client(es, redis)
    client.get("/search?q=a")
    assert client.get("/search?q=b").headers["X-Cache"] == "MISS"
    assert client.get("/search?q=a&page=2").headers["X-Cache"] == "MISS"
    assert len(es.searches) == 3


def test_the_search_expires_after_60_seconds():
    es, redis = FakeEs(), FakeRedis()
    client = make_client(es, redis)
    client.get("/search?q=a")
    redis.now += 61
    assert client.get("/search?q=a").headers["X-Cache"] == "MISS" and len(es.searches) == 2


def test_cache_control_no_cache_forces_a_fresh_result():
    es, redis = FakeEs(), FakeRedis()
    client = make_client(es, redis)
    client.get("/search?q=a")
    fresh = client.get("/search?q=a", headers={"Cache-Control": "no-cache"})
    assert fresh.headers["X-Cache"] == "MISS" and len(es.searches) == 2
    assert client.get("/search?q=a").headers["X-Cache"] == "HIT"


def test_search_and_api_logs_share_the_same_cache():
    es, redis = FakeEs(), FakeRedis()
    client = make_client(es, redis)
    client.get("/search?q=a&level=error")
    assert client.get("/api/v1/logs?q=a&level=ERROR").headers["X-Cache"] == "HIT"
    assert len(es.searches) == 1


def test_search_without_redis_still_works_and_says_bypass():
    es = FakeEs()
    client = make_client(es, None)
    assert client.get("/search?q=a").headers["X-Cache"] == "BYPASS"
    assert client.get("/search?q=a").headers["X-Cache"] == "BYPASS" and len(es.searches) == 2


def test_search_with_redis_down_still_works():
    redis, es = FakeRedis(), FakeEs(total=5)
    redis.fail = ConnectionError("redis down")
    client = make_client(es, redis)
    response = client.get("/search?q=a")
    assert response.status_code == 200 and response.get_json()["total"] == 5 and response.headers["X-Cache"] == "BYPASS"


def test_a_failed_search_is_not_cached():
    redis = FakeRedis()
    response = make_client(FakeEs(error=ConnectionError("es down")), redis).get("/search?q=a")
    assert response.status_code == 503 and redis.keys_with("logops:cache:") == []


def test_an_invalid_search_never_reads_or_writes_the_cache():
    redis = FakeRedis()
    assert make_client(FakeEs(), redis).get("/search?sort=password").status_code == 400
    assert [call for call in redis.calls if call[0] in ("get", "set")] == []
    assert redis.keys_with("logops:cache:") == []


def test_every_search_is_recorded_in_the_history_even_when_served_from_the_cache(db):
    import searches_store

    client = make_client(FakeEs(total=3), FakeRedis(), db)
    client.get("/search?q=passerelle")
    client.get("/search?q=passerelle")
    saved = list(db[searches_store.COLLECTION].find({}, {"_id": 0}))
    assert len(saved) == 2 and all(item["results"] == 3 for item in saved)


# --- Statistiques ------------------------------------------------------------------------------------

def test_statistics_are_cached_30_seconds():
    es, redis = FakeEs(), FakeRedis()
    client = make_client(es, redis)
    first = client.get("/api/v1/stats")
    second = client.get("/api/v1/stats")
    assert first.headers["X-Cache"] == "MISS" and second.headers["X-Cache"] == "HIT"
    assert len(es.searches) == 1 and len(es.counts) == 1
    assert first.get_json()["logs"] == second.get_json()["logs"] and second.get_json()["cache"] == "HIT"
    redis.now += 31
    assert client.get("/api/v1/stats").headers["X-Cache"] == "MISS" and len(es.searches) == 2


def test_statistics_for_another_period_are_a_miss():
    es, redis = FakeEs(), FakeRedis()
    client = make_client(es, redis)
    client.get("/api/v1/stats")
    assert client.get("/api/v1/stats?from=2026-12-05&to=2026-12-05").headers["X-Cache"] == "MISS"
    assert client.get("/api/v1/stats?interval=hour&from=2026-12-05&to=2026-12-06").headers["X-Cache"] == "MISS"


def test_statistics_no_cache_header_and_redis_down():
    es, redis = FakeEs(), FakeRedis()
    client = make_client(es, redis)
    client.get("/api/v1/stats")
    assert client.get("/api/v1/stats", headers={"Cache-Control": "no-cache"}).headers["X-Cache"] == "MISS"
    redis.fail = ConnectionError("down")
    other = make_client(FakeEs(), redis)
    assert other.get("/api/v1/stats").status_code == 200


def test_failed_statistics_are_not_cached():
    redis = FakeRedis()
    response = make_client(FakeEs(error=ConnectionError("es down")), redis).get("/api/v1/stats")
    assert response.status_code == 503 and redis.keys_with("logops:cache:") == []
