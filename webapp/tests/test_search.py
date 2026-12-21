from datetime import datetime, timezone

import pytest

import logs_search as ls
from app import create_app


class FakeEs:
    """Faux Elasticsearch : mémorise les paramètres de search() et renvoie une réponse préparée."""

    def __init__(self, hits=None, total=None, error=None, took=7):
        self.hits = hits if hits is not None else []
        self.total = len(self.hits) if total is None else total
        self.error = error
        self.took = took
        self.calls = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return {"took": self.took, "hits": {"total": {"value": self.total, "relation": "eq"}, "hits": self.hits}}


def hit(doc_id="abc123", **source):
    base = {
        "@timestamp": "2026-12-06T10:15:00.000Z", "level": "ERROR", "service": "payment", "status_code": 500,
        "response_time_ms": 1164, "city": "Sfax", "payment_method": "carte", "user_id": "U1005",
        "order_id": "ORD-1", "amount_tnd": 78.628, "ip": "41.226.10.5", "upload_id": "UP-20261206-012447-be6e",
        "source_format": "csv", "message": "Erreur passerelle de paiement", "extra_interne": "ne doit pas sortir",
    }
    base.update(source)
    return {"_id": doc_id, "_source": base}


def make_client(es):
    app = create_app(checks={n: (lambda: None) for n in ("mongodb", "redis", "elasticsearch")})
    app.extensions["clients"] = {"elasticsearch": es}
    return app.test_client()


def search(es, query=""):
    response = make_client(es).get(f"/search?{query}")
    return response, es.calls[-1] if es.calls else None


# --- Réponse -----------------------------------------------------------------------------------

def test_default_search_returns_total_duration_and_items():
    es = FakeEs(hits=[hit("a1"), hit("a2", level="INFO")], total=1234)
    response, _call = search(es)
    data = response.get_json()
    assert response.status_code == 200
    assert data["total"] == 1234 and data["page"] == 1 and data["per_page"] == 50 and data["pages"] == 25
    assert data["took_ms"] == 7 and isinstance(data["duration_ms"], int) and data["duration_ms"] >= 0
    assert (data["sort"], data["order"]) == ("timestamp", "desc")
    assert [item["id"] for item in data["items"]] == ["a1", "a2"]


def test_items_have_a_stable_shape_and_hide_internal_fields():
    es = FakeEs(hits=[hit("a1"), {"_id": "a2", "_source": {"level": "INFO"}}])
    items = search(es)[0].get_json()["items"]
    expected = {"id", "timestamp", "level", "service", "status_code", "response_time_ms", "city",
                "payment_method", "user_id", "order_id", "amount_tnd", "ip", "upload_id", "source_format", "message"}
    assert set(items[0]) == expected and set(items[1]) == expected
    assert items[0]["timestamp"] == "2026-12-06T10:15:00.000Z" and items[0]["status_code"] == 500
    assert items[1]["service"] is None
    assert "extra_interne" not in items[0] and "@timestamp" not in items[0]


def test_empty_result():
    data = search(FakeEs())[0].get_json()
    assert data["items"] == [] and data["total"] == 0 and data["pages"] == 0


# --- Requête envoyée à Elasticsearch -------------------------------------------------------------

def test_default_query_matches_everything_newest_first_in_the_logs_index_only():
    _response, call = search(FakeEs())
    assert call["index"] == "logs-ecommerce-2*"  # jamais l'index des erreurs
    assert call["query"] == {"bool": {"must": [{"match_all": {}}], "filter": []}}
    assert call["sort"] == [{"@timestamp": {"order": "desc", "unmapped_type": "date"}}, {"_doc": "asc"}]
    assert call["from_"] == 0 and call["size"] == 50 and call["track_total_hits"] is True
    assert "message" in call["source_includes"] and "extra_interne" not in call["source_includes"]


def test_full_text_query():
    _response, call = search(FakeEs(), "q=passerelle%20paiement")
    must = call["query"]["bool"]["must"]
    assert must == [{"simple_query_string": {
        "query": "passerelle paiement", "fields": ls.TEXT_FIELDS, "default_operator": "and", "lenient": True}}]


def test_level_and_service_filters_ignore_case_and_accept_several_values():
    _response, call = search(FakeEs(), "level=error,warning&service=Payment")
    filters = call["query"]["bool"]["filter"]
    assert filters[0] == {"bool": {"should": [
        {"term": {"level": {"value": "error", "case_insensitive": True}}},
        {"term": {"level": {"value": "warning", "case_insensitive": True}}}], "minimum_should_match": 1}}
    assert filters[1]["bool"]["should"] == [{"term": {"service": {"value": "Payment", "case_insensitive": True}}}]


def test_date_range_filter_uses_whole_days_and_utc():
    _response, call = search(FakeEs(), "from=2026-12-05&to=2026-12-05")
    window = call["query"]["bool"]["filter"][0]["range"]["@timestamp"]
    assert window == {"gte": "2026-12-05T00:00:00+00:00", "lt": "2026-12-06T00:00:00+00:00"}


def test_upload_filter():
    _response, call = search(FakeEs(), "upload_id=UP-20261206-012447-be6e")
    assert call["query"]["bool"]["filter"] == [{"term": {"upload_id": "UP-20261206-012447-be6e"}}]


def test_every_criterion_combines():
    _response, call = search(FakeEs(), "q=erreur&level=ERROR&service=payment&from=2026-12-01&upload_id=UP-1")
    query = call["query"]["bool"]
    assert len(query["must"]) == 1 and len(query["filter"]) == 4


# --- Pagination et tri -------------------------------------------------------------------------------

def test_pagination_offsets():
    _response, call = search(FakeEs(total=500), "page=3")
    assert call["from_"] == 100 and call["size"] == 50
    _response, call = search(FakeEs(total=500), "page=2&per_page=10")
    assert call["from_"] == 10 and call["size"] == 10


def test_pages_are_computed_from_the_total():
    assert search(FakeEs(total=101))[0].get_json()["pages"] == 3
    assert search(FakeEs(total=100))[0].get_json()["pages"] == 2


@pytest.mark.parametrize("name, field, field_type", [
    ("timestamp", "@timestamp", "date"), ("level", "level", "keyword"), ("service", "service", "keyword"),
    ("status_code", "status_code", "integer"), ("response_time_ms", "response_time_ms", "integer"),
    ("city", "city", "keyword"), ("amount_tnd", "amount_tnd", "float"), ("ip", "ip", "ip"),
    ("user_id", "user_id", "keyword"), ("order_id", "order_id", "keyword"),
    ("payment_method", "payment_method", "keyword"), ("upload_id", "upload_id", "keyword"),
])
def test_sorting_by_each_column(name, field, field_type):
    _response, call = search(FakeEs(), f"sort={name}&order=asc")
    assert call["sort"] == [{field: {"order": "asc", "unmapped_type": field_type}}, {"_doc": "asc"}]


def test_the_message_cannot_be_sorted():
    assert search(FakeEs(), "sort=message")[0].status_code == 400


# --- Paramètres invalides ----------------------------------------------------------------------------------

@pytest.mark.parametrize("query, param", [
    ("per_page=101", "per_page"), ("per_page=0", "per_page"), ("per_page=x", "per_page"), ("page=0", "page"),
    ("sort=password", "sort"), ("order=up", "order"),
    ("level=ERROR;DROP", "level"), ("service=a" + ",b" * 10, "service"),
    ("from=hier", "from"), ("to=2026-13-45", "to"), ("from=2026-12-06&to=2026-12-05", "from"),
    ("q=" + "x" * 201, "q"), ("upload_id=" + "x" * 65, "upload_id"),
    ("page=201", "page"),  # 201 x 50 dépasse la limite de 10 000 résultats d'Elasticsearch
])
def test_invalid_parameters_give_a_clear_400_without_calling_elasticsearch(query, param):
    es = FakeEs()
    response, _call = search(es, query)
    assert response.status_code == 400
    assert param in [detail["param"] for detail in response.get_json()["details"]]
    assert es.calls == []


def test_the_last_reachable_page_is_accepted():
    assert search(FakeEs(), "page=200")[0].status_code == 200


def test_all_invalid_parameters_are_reported_together():
    data = search(FakeEs(), "sort=x&order=y&per_page=999")[0].get_json()
    assert sorted(d["param"] for d in data["details"]) == ["order", "per_page", "sort"]


# --- Elasticsearch indisponible ----------------------------------------------------------------------------

def test_elasticsearch_error_gives_a_503_without_leaking_details():
    es = FakeEs(error=ConnectionError("http://elasticsearch:9200 refusé"))
    response, _call = search(es)
    assert response.status_code == 503
    assert "elasticsearch:9200" not in response.get_data(as_text=True)


def test_without_an_elasticsearch_client_the_route_gives_a_503():
    app = create_app(checks={n: (lambda: None) for n in ("mongodb", "redis", "elasticsearch")})
    app.extensions["clients"] = {}
    assert app.test_client().get("/search").status_code == 503


def test_user_text_is_never_interpreted_as_code():
    _response, call = search(FakeEs(), "q=%22%7B%22bool%22%3A%7B%7D%7D%22%20OR%20*%20--%20DROP")
    assert call["query"]["bool"]["must"][0]["simple_query_string"]["lenient"] is True
