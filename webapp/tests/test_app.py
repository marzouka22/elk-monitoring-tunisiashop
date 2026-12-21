import logging
import time

import services
from app import create_app

NAMES = ("mongodb", "redis", "elasticsearch")


def healthy_checks():
    return {name: (lambda: None) for name in NAMES}


def failing_checks(*down):
    def boom():
        raise ConnectionError("secret://user:motdepasse@hote:1234")

    checks = healthy_checks()
    for name in down:
        checks[name] = boom
    return checks


def client(checks=None):
    return create_app(checks=checks or healthy_checks()).test_client()


def test_health_status_200():
    assert client().get("/health").status_code == 200


def test_health_json():
    data = client().get("/health").get_json()
    assert data["status"] == "ok"
    assert data["service"] == "tunisiashop-logops"


def test_health_all_dependencies_up():
    data = client().get("/health").get_json()
    assert set(data["dependencies"]) == set(NAMES)
    assert all(dep["status"] == "up" for dep in data["dependencies"].values())


def test_health_one_dependency_down_is_degraded():
    response = client(failing_checks("redis")).get("/health")
    data = response.get_json()
    assert response.status_code == 200
    assert data["status"] == "degraded"
    assert data["dependencies"]["redis"]["status"] == "down"
    assert data["dependencies"]["mongodb"]["status"] == "up"
    assert data["dependencies"]["elasticsearch"]["status"] == "up"


def test_health_does_not_leak_error_details():
    response = client(failing_checks("mongodb")).get("/health")
    assert data_error(response) == "ConnectionError"
    assert "motdepasse" not in response.get_data(as_text=True)


def data_error(response):
    return response.get_json()["dependencies"]["mongodb"]["error"]


def test_startup_does_not_crash_when_everything_is_down(caplog):
    caplog.set_level(logging.INFO, logger="logops.services")
    app = create_app(checks=failing_checks(*NAMES), startup_check=True)
    assert app.test_client().get("/").status_code == 200
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == len(NAMES)


def test_index_page():
    response = client().get("/")
    assert response.status_code == 200
    assert b"TunisiaShop LogOps" in response.data


def test_slow_dependency_is_reported_as_timeout():
    def slow():
        time.sleep(1)

    checks = healthy_checks()
    checks["redis"] = slow
    start = time.perf_counter()
    results = services.check_all(checks, timeout=0.2)
    assert time.perf_counter() - start < 0.8
    assert results["redis"]["status"] == "down"
    assert results["redis"]["error"] == "Timeout"
    assert results["mongodb"]["status"] == "up"
