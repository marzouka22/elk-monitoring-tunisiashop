import logging
from datetime import datetime, timedelta, timezone

import pytest

import searches_store as searches
from app import create_app


class FakeEs:
    def __init__(self, total=7, took=6, error=None):
        self.total, self.took, self.error = total, took, error
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        hit = {"_id": "abcdefghij1234", "_source": {"@timestamp": "2026-12-06T10:00:00.000Z", "level": "ERROR"}}
        return {"took": self.took, "hits": {"total": {"value": self.total, "relation": "eq"}, "hits": [hit]}}


def make_client(db, es=None):
    app = create_app(checks={n: (lambda: None) for n in ("mongodb", "redis", "elasticsearch")})
    app.extensions["db"] = db
    app.extensions["clients"] = {"elasticsearch": es if es is not None else FakeEs()}
    return app.test_client()


def history(db):
    return list(db[searches.COLLECTION].find({}, {"_id": 0}).sort("searched_at", 1))


# --- Enregistrement automatique -------------------------------------------------------------------

def test_a_search_is_recorded_with_everything_the_ticket_asks_for(db):
    client = make_client(db, FakeEs(total=42, took=9))
    before = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=5)
    response = client.get("/search?q=passerelle&level=error,warning&service=payment&from=2026-12-05&to=2026-12-06"
                          "&upload_id=UP-1&sort=response_time_ms&order=asc&per_page=20")
    assert response.status_code == 200
    (saved,) = history(db)
    assert saved["q"] == "passerelle"
    assert saved["filters"] == {"level": ["error", "warning"], "service": ["payment"], "upload_id": "UP-1",
                                "from": "2026-12-05", "to": "2026-12-06"}
    assert saved["results"] == 42 and saved["took_ms"] == 9 and isinstance(saved["duration_ms"], int)
    assert (saved["sort"], saved["order"], saved["per_page"]) == ("response_time_ms", "asc", 20)
    assert saved["source"] == "search"
    assert saved["searched_at"].replace(tzinfo=None) >= before


def test_only_the_filters_actually_used_are_stored(db):
    make_client(db).get("/search?level=ERROR")
    (saved,) = history(db)
    assert saved["q"] == "" and saved["filters"] == {"level": ["ERROR"]}


def test_the_api_route_is_recorded_with_its_own_source(db):
    client = make_client(db)
    client.get("/search?q=a1")
    client.get("/api/v1/logs?q=a2")
    assert [h["source"] for h in history(db)] == ["search", "api"]


def test_a_search_without_any_criterion_is_not_recorded(db):
    client = make_client(db)
    assert client.get("/search").status_code == 200
    assert client.get("/search?sort=level&per_page=10").status_code == 200
    assert history(db) == []


def test_next_pages_are_not_new_searches(db):
    client = make_client(db)
    client.get("/search?q=passerelle")
    client.get("/search?q=passerelle&page=2")
    client.get("/search?q=passerelle&page=3")
    assert len(history(db)) == 1


def test_changing_the_sort_is_a_new_search(db):
    client = make_client(db)
    client.get("/search?q=passerelle")
    client.get("/search?q=passerelle&sort=level")
    assert len(history(db)) == 2


def test_failed_searches_are_not_recorded(db):
    assert make_client(db).get("/search?q=a&sort=password").status_code == 400
    assert make_client(db, FakeEs(error=ConnectionError("down"))).get("/search?q=a").status_code == 503
    assert history(db) == []


def test_a_mongodb_failure_never_breaks_the_search(caplog):
    class BrokenDb:
        def __getitem__(self, name):
            raise ConnectionError("secret://user:motdepasse@hote")

    caplog.set_level(logging.WARNING, logger="logops.search")
    response = make_client(BrokenDb()).get("/search?q=passerelle")
    assert response.status_code == 200 and response.get_json()["total"] == 7
    assert "motdepasse" not in caplog.text and "ConnectionError" in caplog.text


def test_search_works_without_a_database():
    assert make_client(None).get("/search?q=passerelle").status_code == 200


# --- Index et conservation --------------------------------------------------------------------------

def test_the_history_index_expires_old_searches(db):
    searches.ensure_indexes(db)
    info = db[searches.COLLECTION].index_information()
    ttl = [index for index in info.values() if "expireAfterSeconds" in index]
    assert len(ttl) == 1 and ttl[0]["expireAfterSeconds"] == 30 * 24 * 3600
    assert ttl[0]["key"] == [("searched_at", -1)]


def test_ensure_indexes_safely_never_raises(caplog):
    class BrokenDb:
        def __getitem__(self, name):
            raise ConnectionError("secret://user:motdepasse@hote")

    caplog.set_level(logging.WARNING, logger="logops.searches")
    assert searches.ensure_indexes_safely(BrokenDb()) is False
    assert "motdepasse" not in caplog.text and "ConnectionError" in caplog.text


# --- GET /api/v1/searches -----------------------------------------------------------------------------

def seed(db, n):
    for index in range(n):
        searches.record_search(db, q=f"recherche {index}", filters={}, sort="timestamp", order="desc",
                               per_page=50, results=index, took_ms=5, duration_ms=8, source="search")
        db[searches.COLLECTION].update_one(
            {"q": f"recherche {index}"},
            {"$set": {"searched_at": datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc) + timedelta(minutes=index)}})


def test_recent_searches_are_listed_newest_first(db):
    seed(db, 3)
    response = make_client(db).get("/api/v1/searches")
    data = response.get_json()
    assert response.status_code == 200
    assert [item["q"] for item in data["items"]] == ["recherche 2", "recherche 1", "recherche 0"]
    assert (data["page"], data["per_page"], data["total"], data["pages"]) == (1, 20, 3, 1)
    item = data["items"][0]
    assert item["searched_at"] == "2026-12-06T10:02:00.000Z"
    assert set(item) == {"searched_at", "q", "filters", "sort", "order", "per_page", "results", "took_ms", "duration_ms", "source"}


def test_the_searches_list_is_paginated(db):
    seed(db, 5)
    client = make_client(db)
    first = client.get("/api/v1/searches?per_page=2&page=1").get_json()
    third = client.get("/api/v1/searches?per_page=2&page=3").get_json()
    assert [i["q"] for i in first["items"]] == ["recherche 4", "recherche 3"]
    assert [i["q"] for i in third["items"]] == ["recherche 0"]
    assert first["total"] == 5 and first["pages"] == 3
    assert client.get("/api/v1/searches?per_page=2&page=4").get_json()["items"] == []


def test_empty_history(db):
    data = make_client(db).get("/api/v1/searches").get_json()
    assert data["items"] == [] and data["total"] == 0 and data["pages"] == 0


@pytest.mark.parametrize("query, param", [("per_page=101", "per_page"), ("per_page=0", "per_page"), ("page=0", "page"), ("page=x", "page")])
def test_invalid_pagination_gives_a_400(db, query, param):
    response = make_client(db).get(f"/api/v1/searches?{query}")
    assert response.status_code == 400
    assert param in [d["param"] for d in response.get_json()["details"]]


def test_searches_list_without_database_gives_a_503():
    assert make_client(None).get("/api/v1/searches").status_code == 503


def test_a_search_then_the_list_shows_it(db):
    client = make_client(db, FakeEs(total=3))
    client.get("/search?q=passerelle&level=error")
    item = client.get("/api/v1/searches").get_json()["items"][0]
    assert item["q"] == "passerelle" and item["filters"] == {"level": ["error"]} and item["results"] == 3
