from datetime import datetime, timedelta, timezone

import pytest

import uploads_store as store
from app import create_app

BASE = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)


class FakeEs:
    def __init__(self, indexed=0, rejected=0, error=None):
        self.counts = {"logs-ecommerce-2*": indexed, "logs-ecommerce-errors-*": rejected}
        self.error = error
        self.calls = []

    def count(self, index, query):
        self.calls.append((index, query))
        if self.error:
            raise self.error
        return {"count": self.counts[index]}


def healthy_checks():
    return {name: (lambda: None) for name in ("mongodb", "redis", "elasticsearch")}


def make_client(db, es=None):
    app = create_app(checks=healthy_checks())
    app.extensions["db"] = db
    app.extensions["clients"] = {"elasticsearch": es if es is not None else FakeEs()}
    return app.test_client()


def seed(db, upload_id, *, filename="a.csv", size=100, status="INDEXED", logs=10, minutes=0, lines=10):
    """Crée un import à une date précise (BASE + minutes) avec les valeurs voulues."""
    store.create_upload(db, upload_id=upload_id, filename=filename, file_type="csv", size_bytes=size, lines_total=lines)
    db[store.COLLECTION].update_one(
        {"upload_id": upload_id},
        {"$set": {"uploaded_at": BASE + timedelta(minutes=minutes), "status": status, "log_count": logs}},
    )


def ids(response):
    return [item["upload_id"] for item in response.get_json()["items"]]


@pytest.fixture
def five(db):
    seed(db, "UP-20261205-000001-0001", filename="beta.csv", size=300, status="INDEXED", logs=30, minutes=0)
    seed(db, "UP-20261205-000002-0002", filename="alpha.csv", size=100, status="ERROR", logs=0, minutes=10)
    seed(db, "UP-20261205-000003-0003", filename="delta.csv", size=500, status="INDEXED", logs=50, minutes=20)
    seed(db, "UP-20261205-000004-0004", filename="charlie.csv", size=200, status="INDEXED", logs=20, minutes=30)
    seed(db, "UP-20261205-000005-0005", filename="echo.csv", size=400, status="ERROR", logs=0, minutes=40)
    return db


# --- Liste, pagination ----------------------------------------------------------------------

def test_default_list_is_newest_first_with_the_expected_fields(five):
    response = make_client(five).get("/api/v1/files")
    data = response.get_json()
    assert response.status_code == 200
    assert ids(response) == [f"UP-20261205-00000{n}-000{n}" for n in (5, 4, 3, 2, 1)]
    assert (data["page"], data["per_page"], data["total"], data["pages"]) == (1, 20, 5, 1)
    assert (data["sort"], data["order"]) == ("uploaded_at", "desc")
    item = data["items"][0]
    assert set(item) >= {"upload_id", "filename", "uploaded_at", "size_bytes", "status", "log_count"}
    assert "progress_count" not in item and "_id" not in item


def test_pagination_covers_every_import_exactly_once(db):
    for n in range(25):
        seed(db, f"UP-20261205-0000{n:02d}-{n:04x}", minutes=n)
    client = make_client(db)
    pages = [client.get(f"/api/v1/files?per_page=10&page={p}") for p in (1, 2, 3)]
    assert [len(ids(r)) for r in pages] == [10, 10, 5]
    seen = [i for r in pages for i in ids(r)]
    assert len(seen) == 25 and len(set(seen)) == 25
    assert pages[0].get_json()["total"] == 25 and pages[0].get_json()["pages"] == 3
    beyond = client.get("/api/v1/files?per_page=10&page=4")
    assert beyond.status_code == 200 and ids(beyond) == [] and beyond.get_json()["total"] == 25


def test_ties_are_broken_by_upload_id_so_pages_never_overlap(db):
    for n in range(6):
        seed(db, f"UP-20261205-0000{n:02d}-{n:04x}", size=100)
    client = make_client(db)
    first = ids(client.get("/api/v1/files?sort=size_bytes&per_page=3&page=1"))
    second = ids(client.get("/api/v1/files?sort=size_bytes&per_page=3&page=2"))
    assert len(set(first + second)) == 6


def test_empty_history(db):
    data = make_client(db).get("/api/v1/files").get_json()
    assert data["items"] == [] and data["total"] == 0 and data["pages"] == 0


# --- Tri ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("column, order, expected", [
    ("filename", "asc", ["alpha.csv", "beta.csv", "charlie.csv", "delta.csv", "echo.csv"]),
    ("filename", "desc", ["echo.csv", "delta.csv", "charlie.csv", "beta.csv", "alpha.csv"]),
    ("size_bytes", "asc", [100, 200, 300, 400, 500]),
    ("size_bytes", "desc", [500, 400, 300, 200, 100]),
    ("log_count", "desc", [50, 30, 20, 0, 0]),
    ("uploaded_at", "asc", [0, 10, 20, 30, 40]),
])
def test_sorting_by_each_column(five, column, order, expected):
    response = make_client(five).get(f"/api/v1/files?sort={column}&order={order}")
    items = response.get_json()["items"]
    if column == "uploaded_at":
        values = [int((datetime.fromisoformat(i["uploaded_at"].replace("Z", "+00:00")) - BASE).total_seconds() // 60) for i in items]
    else:
        values = [i[column] for i in items]
    assert response.status_code == 200 and values == expected


def test_sorting_by_status(five):
    statuses = [i["status"] for i in make_client(five).get("/api/v1/files?sort=status&order=asc").get_json()["items"]]
    assert statuses == sorted(statuses)


# --- Filtres -------------------------------------------------------------------------------------------

def test_filter_by_one_status(five):
    response = make_client(five).get("/api/v1/files?status=ERROR")
    assert response.get_json()["total"] == 2
    assert {i["status"] for i in response.get_json()["items"]} == {"ERROR"}


def test_filter_by_several_statuses_ignores_case(five):
    response = make_client(five).get("/api/v1/files?status=indexed,error")
    assert response.get_json()["total"] == 5


def test_filter_by_period_with_whole_days(db):
    seed(db, "UP-20261204-000001-0001", minutes=-60 * 24)  # 4 décembre 10:00
    seed(db, "UP-20261205-000002-0002", minutes=0)  # 5 décembre 10:00
    seed(db, "UP-20261205-000003-0003", minutes=13 * 60 + 59)  # 5 décembre 23:59
    seed(db, "UP-20261206-000004-0004", minutes=14 * 60)  # 6 décembre 00:00
    client = make_client(db)
    assert sorted(ids(client.get("/api/v1/files?from=2026-12-05&to=2026-12-05"))) == [
        "UP-20261205-000002-0002", "UP-20261205-000003-0003"]
    assert ids(client.get("/api/v1/files?from=2026-12-06")) == ["UP-20261206-000004-0004"]
    assert client.get("/api/v1/files?to=2026-12-04").get_json()["total"] == 1


def test_filter_by_period_with_exact_times(db):
    seed(db, "UP-20261205-000001-0001", minutes=0)
    seed(db, "UP-20261205-000002-0002", minutes=30)
    client = make_client(db)
    assert ids(client.get("/api/v1/files?from=2026-12-05T10:15:00Z")) == ["UP-20261205-000002-0002"]
    assert ids(client.get("/api/v1/files?to=2026-12-05T10:00:00Z")) == ["UP-20261205-000001-0001"]


def test_filters_sorting_and_pagination_combine(five):
    response = make_client(five).get("/api/v1/files?status=INDEXED&sort=size_bytes&order=desc&per_page=2&page=2")
    data = response.get_json()
    assert data["total"] == 3 and data["pages"] == 2
    assert [i["size_bytes"] for i in data["items"]] == [200]  # 500 et 300 sont sur la page 1


# --- Paramètres invalides ---------------------------------------------------------------------------

@pytest.mark.parametrize("query, param", [
    ("per_page=101", "per_page"), ("per_page=0", "per_page"), ("per_page=abc", "per_page"),
    ("page=0", "page"), ("page=-1", "page"), ("page=x", "page"),
    ("sort=password", "sort"), ("order=sideways", "order"),
    ("status=DONE", "status"), ("from=hier", "from"), ("to=2026-13-45", "to"),
    ("from=2026-12-06&to=2026-12-05", "from"),
])
def test_invalid_parameters_give_a_clear_400(five, query, param):
    response = make_client(five).get(f"/api/v1/files?{query}")
    data = response.get_json()
    assert response.status_code == 400
    assert data["error"] == "Paramètres invalides"
    assert param in [detail["param"] for detail in data["details"]]


def test_all_invalid_parameters_are_reported_together(five):
    data = make_client(five).get("/api/v1/files?page=0&sort=x&status=DONE").get_json()
    assert sorted(d["param"] for d in data["details"]) == ["page", "sort", "status"]


def test_without_database_the_route_gives_503():
    assert make_client(None).get("/api/v1/files").status_code == 503


# --- Statuts à jour (D15=A) ------------------------------------------------------------------------

def test_active_imports_are_refreshed_before_the_list_so_the_status_filter_is_exact(db):
    seed(db, "UP-20261205-000001-0001", status="PENDING", logs=0, lines=200)
    client = make_client(db, FakeEs(indexed=200))
    done = client.get("/api/v1/files?status=INDEXED")
    assert ids(done) == ["UP-20261205-000001-0001"]
    assert done.get_json()["items"][0]["log_count"] == 200
    assert client.get("/api/v1/files?status=PENDING").get_json()["total"] == 0


def test_finished_imports_do_not_call_elasticsearch(five):
    es = FakeEs()
    make_client(five, es).get("/api/v1/files")
    assert es.calls == []


def test_elasticsearch_down_returns_stored_statuses_and_stops_after_the_first_failure(db):
    for n in range(5):
        seed(db, f"UP-20261205-0000{n:02d}-{n:04x}", status="PENDING", logs=0, lines=200)
    es = FakeEs(error=ConnectionError("down"))
    data = make_client(db, es).get("/api/v1/files").get_json()
    assert data["counts_stale"] is True and data["total"] == 5
    assert {i["status"] for i in data["items"]} == {"PENDING"}
    assert len(es.calls) == 1


def test_only_the_50_most_recent_active_imports_are_refreshed(db):
    for n in range(55):
        seed(db, f"UP-20261205-0000{n:02d}-{n:04x}", status="PENDING", logs=0, lines=200, minutes=n)
    es = FakeEs()
    make_client(db, es).get("/api/v1/files?per_page=1")
    assert len(es.calls) == 100  # 50 imports x 2 compteurs


def test_history_survives_a_new_application_instance(db):
    seed(db, "UP-20261205-000001-0001")
    make_client(db).get("/api/v1/files")
    assert make_client(db).get("/api/v1/files").get_json()["total"] == 1
