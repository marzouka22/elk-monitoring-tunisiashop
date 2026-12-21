import pytest

import rate_limit
from app import create_app
from fake_redis import FakeRedis
from redis_guard import RedisGuard


class FakeEs:
    def search(self, **kwargs):
        response = {"took": 1, "hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}}
        if "aggs" in kwargs:
            response["aggregations"] = {
                "by_level": {"buckets": []}, "by_service": {"buckets": []},
                "response_time": {"count": 0, "min": None, "max": None, "avg": None, "sum": 0.0},
                "response_time_p95": {"values": {"95.0": None}}, "over_time": {"buckets": []}}
        return response

    def count(self, index, query):
        return {"count": 0}


def make_client(redis, limit=3, db=None):
    app = create_app(checks={n: (lambda: None) for n in ("mongodb", "redis", "elasticsearch")},
                     config={"RATE_LIMIT_PER_MINUTE": limit})
    app.extensions["db"] = db
    app.extensions["clients"] = {"elasticsearch": FakeEs()}
    if redis is not None:
        app.extensions["redis_guard"] = RedisGuard(redis)
    return app.test_client()


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch):
    """Horloge figée à 20 s après le début d'une minute : la fenêtre se termine dans 40 s."""
    clock = {"now": 6000.0 + 20}
    monkeypatch.setattr(rate_limit, "_now", lambda: clock["now"])
    return clock


def test_requests_over_the_limit_get_a_429_with_retry_after():
    client = make_client(FakeRedis(), limit=3)
    codes = [client.get("/search?q=a").status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    blocked = client.get("/search?q=a")
    body = blocked.get_json()
    assert blocked.headers["Retry-After"] == "40" and body["retry_after_s"] == 40
    assert "3 par minute" in body["error"]


def test_the_headers_show_the_remaining_requests_and_the_reset_delay():
    client = make_client(FakeRedis(), limit=3)
    seen = [client.get("/search?q=a").headers for _ in range(3)]
    assert [h["X-RateLimit-Remaining"] for h in seen] == ["2", "1", "0"]
    assert all(h["X-RateLimit-Limit"] == "3" and h["X-RateLimit-Reset"] == "40" for h in seen)
    blocked = client.get("/search?q=a").headers
    assert blocked["X-RateLimit-Remaining"] == "0" and blocked["Retry-After"] == "40"


def test_the_counter_starts_again_in_the_next_minute(fixed_clock):
    client = make_client(FakeRedis(), limit=2)
    assert [client.get("/search?q=a").status_code for _ in range(3)] == [200, 200, 429]
    fixed_clock["now"] += 41  # minute suivante
    assert client.get("/search?q=a").status_code == 200


def test_each_ip_address_has_its_own_counter():
    client = make_client(FakeRedis(), limit=2)
    other = {"REMOTE_ADDR": "10.9.8.7"}
    assert [client.get("/search?q=a").status_code for _ in range(3)] == [200, 200, 429]
    assert client.get("/search?q=a", environ_overrides=other).status_code == 200
    assert client.get("/search?q=a", environ_overrides=other).status_code == 200
    assert client.get("/search?q=a", environ_overrides=other).status_code == 429


@pytest.mark.parametrize("path", [
    "/search?q=a", "/api/v1/logs", "/api/v1/logs/Qm3x9pQBabcDEFghiJKL", "/api/v1/stats", "/api/v1/files", "/api/v1/searches",
])
def test_every_api_route_is_limited(path):
    client = make_client(FakeRedis(), limit=1)
    client.get(path)
    assert client.get(path).status_code == 429


@pytest.mark.parametrize("path", [
    "/health", "/", "/api/v1/openapi.json", "/api/docs/", "/upload/UP-20261206-171405-bc00/status",
    "/upload/UP-20261206-171405-bc00/preview",
])
def test_health_documentation_and_import_routes_are_not_limited(path):
    client = make_client(FakeRedis(), limit=1)
    codes = {client.get(path).status_code for _ in range(4)}
    assert 429 not in codes


def test_the_limit_is_shared_by_search_and_api_routes():
    client = make_client(FakeRedis(), limit=3)
    client.get("/search?q=a")
    client.get("/api/v1/logs")
    client.get("/api/v1/stats")
    assert client.get("/search?q=a").status_code == 429


def test_invalid_requests_count_too():
    client = make_client(FakeRedis(), limit=2)
    assert client.get("/search?sort=password").status_code == 400
    assert client.get("/search?sort=password").status_code == 400
    assert client.get("/search?q=a").status_code == 429


def test_a_limit_of_zero_disables_rate_limiting():
    redis = FakeRedis()
    client = make_client(redis, limit=0)
    assert all(client.get("/search?q=a").status_code == 200 for _ in range(10))
    assert not [call for call in redis.calls if call[0] == "incr"]


def test_without_redis_nothing_is_limited():
    client = make_client(None, limit=1)
    assert all(client.get("/search?q=a").status_code == 200 for _ in range(5))
    assert "X-RateLimit-Limit" not in client.get("/search?q=a").headers


def test_with_redis_down_requests_are_allowed():
    redis = FakeRedis()
    redis.fail = ConnectionError("redis down")
    client = make_client(redis, limit=1)
    assert all(client.get("/search?q=a").status_code == 200 for _ in range(4))


def test_the_counter_key_expires():
    redis = FakeRedis()
    make_client(redis, limit=5).get("/search?q=a")
    (key,) = redis.keys_with("logops:ratelimit:")
    assert redis.ttl(key) == 120 and key.endswith(":100")  # fenêtre numéro 6020 // 60


def test_the_default_limit_is_120_per_minute():
    from config import Config

    assert Config.RATE_LIMIT_PER_MINUTE == 120
    assert Config.CACHE_SEARCH_TTL == 60 and Config.CACHE_STATS_TTL == 30
