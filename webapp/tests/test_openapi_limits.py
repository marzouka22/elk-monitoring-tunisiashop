import openapi_spec

LIMITED = ["/search", "/api/v1/logs", "/api/v1/logs/{log_id}", "/api/v1/files", "/api/v1/stats", "/api/v1/searches"]
NOT_LIMITED = ["/health", "/upload", "/upload/{upload_id}", "/upload/{upload_id}/preview",
               "/upload/{upload_id}/confirm", "/upload/{upload_id}/status"]


def test_the_429_response_is_documented_on_every_limited_route_only():
    paths = openapi_spec.build_spec()["paths"]
    for path in LIMITED:
        for operation in paths[path].values():
            assert "429" in operation["responses"], path
            assert "Retry-After" in operation["responses"]["429"]["headers"]
    for path in NOT_LIMITED:
        for operation in paths[path].values():
            assert "429" not in operation["responses"], path


def test_rate_limit_and_cache_headers_are_documented():
    paths = openapi_spec.build_spec()["paths"]
    for path in LIMITED:
        headers = paths[path]["get"]["responses"]["200"]["headers"]
        assert {"X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset"} <= set(headers), path
    for path in ("/search", "/api/v1/logs", "/api/v1/stats"):
        assert "X-Cache" in paths[path]["get"]["responses"]["200"]["headers"]
    assert "X-Cache" not in paths["/api/v1/files"]["get"]["responses"]["200"]["headers"]


def test_the_cache_field_is_documented_in_the_search_and_stats_responses():
    schemas = openapi_spec.build_spec()["components"]["schemas"]
    for name in ("SearchResponse", "StatsResponse"):
        assert schemas[name]["properties"]["cache"]["enum"] == ["HIT", "MISS", "BYPASS"]
    assert "TooManyRequests" in schemas


def test_the_specification_is_still_valid_for_the_official_validator():
    import pytest

    validator = pytest.importorskip("openapi_spec_validator")
    validator.validate(openapi_spec.build_spec())
