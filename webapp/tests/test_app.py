from app import create_app


def client():
    return create_app().test_client()


def test_health_status_200():
    assert client().get("/health").status_code == 200


def test_health_json():
    data = client().get("/health").get_json()
    assert data["status"] == "ok"
    assert data["service"] == "tunisiashop-logops"


def test_index_page():
    response = client().get("/")
    assert response.status_code == 200
    assert b"TunisiaShop LogOps" in response.data
