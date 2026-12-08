from datetime import datetime, timedelta, timezone

import pytest

import uploads_store as store
from app import create_app

BASE = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)
LOG_ID = "Qm3x9pQBabcDEFghiJKL"


class FakeEs:
    """Faux Elasticsearch : search() et count() mémorisent leurs paramètres et renvoient des réponses préparées."""

    def __init__(self, hits=None, total=None, aggregations=None, rejected=0, error=None, took=5):
        self.hits = hits if hits is not None else []
        self.total = len(self.hits) if total is None else total
        self.aggregations = aggregations
        self.rejected = rejected
        self.error = error
        self.took = took
        self.searches, self.counts = [], []

    def search(self, **kwargs):
        self.searches.append(kwargs)
        if self.error:
            raise self.error
        response = {"took": self.took, "hits": {"total": {"value": self.total, "relation": "eq"}, "hits": self.hits}}
        if self.aggregations is not None:
            response["aggregations"] = self.aggregations
        return response

    def count(self, index, query):
        self.counts.append((index, query))
        if self.error:
            raise self.error
        return {"count": self.rejected}


def make_client(es, db=None):
    app = create_app(checks={n: (lambda: None) for n in ("mongodb", "redis", "elasticsearch")})
    app.extensions["db"] = db
    app.extensions["clients"] = {"elasticsearch": es}
    return app.test_client()


def log_hit(doc_id=LOG_ID, **source):
    base = {"@timestamp": "2026-12-06T10:15:00.000Z", "level": "ERROR", "service": "payment", "status_code": 500,
            "response_time_ms": 1164, "city": "Sfax", "payment_method": "carte", "user_id": "U1005",
            "order_id": "ORD-1", "amount_tnd": 78.628, "ip": "41.226.10.5", "upload_id": "UP-1",
            "source_format": "csv", "message": "Erreur passerelle de paiement", "tags": ["csv"]}
    base.update(source)
    return {"_id": doc_id, "_index": "logs-ecommerce-2026.12.06", "_source": base}


# --- GET /api/v1/logs -------------------------------------------------------------------------

@pytest.mark.parametrize("query", [
    "", "q=passerelle&level=error", "service=payment&sort=response_time_ms&order=asc&page=2&per_page=10",
    "from=2026-12-05&to=2026-12-06&upload_id=UP-1",
])
def test_logs_route_behaves_exactly_like_search(query):
    hits = [log_hit("a1" * 6)]
    es1, es2 = FakeEs(hits=hits, total=77), FakeEs(hits=hits, total=77)
    first = make_client(es1).get(f"/search?{query}").get_json()
    second = make_client(es2).get(f"/api/v1/logs?{query}").get_json()
    for body in (first, second):
        body.pop("duration_ms")
    assert first == second
    assert es1.searches == es2.searches


def test_logs_route_rejects_invalid_parameters_like_search():
    response = make_client(FakeEs()).get("/api/v1/logs?sort=message&per_page=500")
    assert response.status_code == 400
    assert sorted(d["param"] for d in response.get_json()["details"]) == ["per_page", "sort"]


# --- GET /api/v1/logs/<id> -----------------------------------------------------------------------

def test_one_log_with_all_its_fields_tags_and_index():
    es = FakeEs(hits=[log_hit()])
    response = make_client(es).get(f"/api/v1/logs/{LOG_ID}")
    data = response.get_json()
    assert response.status_code == 200
    assert data["id"] == LOG_ID and data["timestamp"] == "2026-12-06T10:15:00.000Z"
    assert data["message"] == "Erreur passerelle de paiement" and data["amount_tnd"] == 78.628
    assert data["tags"] == ["csv"] and data["index"] == "logs-ecommerce-2026.12.06"
    call = es.searches[0]
    assert call["query"] == {"ids": {"values": [LOG_ID]}} and call["size"] == 1 and call["index"] == "logs-ecommerce-2*"


def test_unknown_log_gives_a_404():
    response = make_client(FakeEs(hits=[])).get(f"/api/v1/logs/{LOG_ID}")
    assert response.status_code == 404 and response.get_json()["error"] == "Log introuvable"


@pytest.mark.parametrize("log_id", ["abc", "x" * 65, "a b c d e f g h i j", "id%3Bdrop%20table%20x", "a.b.c.d.e.f.g.h.i.j"])
def test_malformed_log_ids_give_a_404_without_calling_elasticsearch(log_id):
    es = FakeEs(hits=[log_hit()])
    assert make_client(es).get(f"/api/v1/logs/{log_id}").status_code == 404
    assert es.searches == []


def test_log_lookup_with_elasticsearch_down_gives_a_503():
    assert make_client(FakeEs(error=ConnectionError("down"))).get(f"/api/v1/logs/{LOG_ID}").status_code == 503


# --- GET /api/v1/stats ---------------------------------------------------------------------------------

def aggregations(total_levels=None):
    return {
        "by_level": {"buckets": [{"key": "INFO", "doc_count": 90}, {"key": "ERROR", "doc_count": 7}, {"key": "WARNING", "doc_count": 3}]},
        "by_service": {"buckets": [
            {"key": "catalog", "doc_count": 60, "avg_response_ms": {"value": 61.2345}},
            {"key": "payment", "doc_count": 40, "avg_response_ms": {"value": 301.0}}]},
        "response_time": {"count": 100, "min": 32.0, "max": 1164.0, "avg": 148.26, "sum": 14826.0},
        "response_time_p95": {"values": {"95.0": 412.349}},
        "over_time": {"buckets": [
            {"key_as_string": "2026-12-05T00:00:00.000Z", "key": 1, "doc_count": 60},
            {"key_as_string": "2026-12-06T00:00:00.000Z", "key": 2, "doc_count": 40}]},
    }


def test_stats_are_read_from_one_aggregation_request():
    es = FakeEs(total=100, aggregations=aggregations(), rejected=12)
    data = make_client(es).get("/api/v1/stats").get_json()
    request = es.searches[0]
    assert request["size"] == 0 and request["index"] == "logs-ecommerce-2*" and request["query"] == {"match_all": {}}
    assert set(request["aggs"]) == {"by_level", "by_service", "response_time", "response_time_p95", "over_time"}
    assert request["aggs"]["over_time"]["date_histogram"]["calendar_interval"] == "day"
    assert es.counts == [("logs-ecommerce-errors-*", {"match_all": {}})]
    logs = data["logs"]
    assert logs["total"] == 100 and logs["rejected_lines"] == 12 and logs["interval"] == "day"
    assert logs["by_level"] == {"INFO": 90, "ERROR": 7, "WARNING": 3}
    assert logs["by_service"]["catalog"] == {"count": 60, "avg_response_ms": 61.2}
    assert logs["error_rate"] == 0.07
    assert logs["response_time_ms"] == {"avg": 148.3, "min": 32, "max": 1164, "p95": 412.3}
    assert logs["over_time"] == [{"time": "2026-12-05T00:00:00.000Z", "count": 60}, {"time": "2026-12-06T00:00:00.000Z", "count": 40}]
    assert data["period"] == {"from": None, "to": None}
    assert isinstance(data["took_ms"], int) and isinstance(data["duration_ms"], int)


def test_stats_period_filters_logs_and_rejected_lines_alike():
    es = FakeEs(total=10, aggregations=aggregations())
    data = make_client(es).get("/api/v1/stats?from=2026-12-05&to=2026-12-05").get_json()
    window = {"bool": {"filter": [{"range": {"@timestamp": {"gte": "2026-12-05T00:00:00+00:00", "lt": "2026-12-06T00:00:00+00:00"}}}]}}
    assert es.searches[0]["query"] == window and es.counts[0][1] == window
    assert data["period"] == {"from": "2026-12-05", "to": "2026-12-05"}


def test_hourly_histogram_with_a_period():
    es = FakeEs(total=10, aggregations=aggregations())
    make_client(es).get("/api/v1/stats?interval=hour&from=2026-12-05&to=2026-12-06")
    assert es.searches[0]["aggs"]["over_time"]["date_histogram"]["calendar_interval"] == "hour"


def test_stats_with_no_logs():
    empty = {"by_level": {"buckets": []}, "by_service": {"buckets": []},
             "response_time": {"count": 0, "min": None, "max": None, "avg": None, "sum": 0.0},
             "response_time_p95": {"values": {"95.0": None}}, "over_time": {"buckets": []}}
    logs = make_client(FakeEs(total=0, aggregations=empty)).get("/api/v1/stats").get_json()["logs"]
    assert logs["total"] == 0 and logs["error_rate"] == 0.0 and logs["over_time"] == []
    assert logs["response_time_ms"] == {"avg": None, "min": None, "max": None, "p95": None}


def test_error_rate_counts_every_spelling_of_error():
    agg = aggregations()
    agg["by_level"]["buckets"] = [{"key": "ERROR", "doc_count": 5}, {"key": "error", "doc_count": 5}, {"key": "INFO", "doc_count": 90}]
    assert make_client(FakeEs(total=100, aggregations=agg)).get("/api/v1/stats").get_json()["logs"]["error_rate"] == 0.1


@pytest.mark.parametrize("query, param", [
    ("interval=week", "interval"), ("interval=hour", "interval"), ("interval=hour&from=2026-12-01", "interval"),
    ("interval=hour&from=2026-12-01&to=2026-12-31", "interval"),
    ("from=hier", "from"), ("to=2026-13-45", "to"), ("from=2026-12-06&to=2026-12-05", "from"),
])
def test_invalid_stats_parameters_give_a_400_without_calling_elasticsearch(query, param):
    es = FakeEs(aggregations=aggregations())
    response = make_client(es).get(f"/api/v1/stats?{query}")
    assert response.status_code == 400
    assert param in [d["param"] for d in response.get_json()["details"]]
    assert es.searches == [] and es.counts == []


def test_hourly_histogram_over_exactly_14_days_is_accepted():
    es = FakeEs(total=1, aggregations=aggregations())
    assert make_client(es).get("/api/v1/stats?interval=hour&from=2026-12-01&to=2026-12-14").status_code == 200


def test_stats_with_elasticsearch_down_gives_a_503():
    response = make_client(FakeEs(error=ConnectionError("elasticsearch:9200 down"))).get("/api/v1/stats")
    assert response.status_code == 503 and "9200" not in response.get_data(as_text=True)


# --- Résumé des imports dans /stats ----------------------------------------------------------------------------

def seed(db, upload_id, status, logs, rejected, minutes=0, lines=10):
    store.create_upload(db, upload_id=upload_id, filename="a.csv", file_type="csv", size_bytes=1, lines_total=lines)
    db[store.COLLECTION].update_one({"upload_id": upload_id}, {"$set": {
        "status": status, "log_count": logs, "rejected_count": rejected, "uploaded_at": BASE + timedelta(minutes=minutes)}})


def test_stats_include_the_imports_summary(db):
    seed(db, "UP-20261205-000001-0001", "INDEXED", 200, 0)
    seed(db, "UP-20261205-000002-0002", "INDEXED", 195, 5)
    seed(db, "UP-20261205-000003-0003", "ERROR", 0, 10)
    data = make_client(FakeEs(total=1, aggregations=aggregations()), db).get("/api/v1/stats").get_json()
    assert data["imports"] == {
        "total": 3, "by_status": {"PENDING": 0, "PROCESSING": 0, "INDEXED": 2, "ERROR": 1},
        "logs_indexed": 395, "lines_rejected": 15}


def test_imports_summary_follows_the_period(db):
    seed(db, "UP-20261204-000001-0001", "INDEXED", 100, 0, minutes=-60 * 24)
    seed(db, "UP-20261205-000002-0002", "INDEXED", 50, 2, minutes=0)
    data = make_client(FakeEs(total=1, aggregations=aggregations()), db).get("/api/v1/stats?from=2026-12-05&to=2026-12-05").get_json()
    assert data["imports"]["total"] == 1 and data["imports"]["logs_indexed"] == 50


def test_active_imports_are_refreshed_before_the_summary(db):
    seed(db, "UP-20261205-000001-0001", "PENDING", 0, 0, lines=200)
    es = FakeEs(total=200, aggregations=aggregations(), rejected=200)  # compte 200 pour chaque index interrogé
    data = make_client(es, db).get("/api/v1/stats").get_json()
    assert data["imports"]["by_status"]["PENDING"] == 0


def test_without_a_database_the_logs_statistics_are_still_served():
    data = make_client(FakeEs(total=100, aggregations=aggregations()), None).get("/api/v1/stats").get_json()
    assert data["imports"] is None and data["logs"]["total"] == 100


def test_empty_imports_summary(db):
    data = make_client(FakeEs(total=1, aggregations=aggregations()), db).get("/api/v1/stats").get_json()
    assert data["imports"] == {"total": 0, "by_status": {"PENDING": 0, "PROCESSING": 0, "INDEXED": 0, "ERROR": 0},
                               "logs_indexed": 0, "lines_rejected": 0}
