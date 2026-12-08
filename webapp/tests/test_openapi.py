import json
import re

import pytest

import openapi_spec
from app import create_app

HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
NOT_DOCUMENTED = {"/", "/api/v1/openapi.json"}  # la page d'accueil et la spécification elle-même


@pytest.fixture(scope="module")
def app():
    return create_app(checks={n: (lambda: None) for n in ("mongodb", "redis", "elasticsearch")})


def application_routes(app):
    routes = set()
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static" or rule.endpoint.startswith("swagger_ui") or rule.rule in NOT_DOCUMENTED:
            continue
        path = re.sub(r"<(?:[^:>]+:)?([^>]+)>", r"{\1}", rule.rule)
        routes.update((path, method) for method in rule.methods & HTTP_METHODS)
    return routes


def documented_routes(spec):
    return {(path, method.upper()) for path, item in spec["paths"].items() for method in item}


def test_the_specification_is_served_as_json(app):
    response = app.test_client().get("/api/v1/openapi.json")
    spec = response.get_json()
    assert response.status_code == 200
    assert spec["openapi"].startswith("3.") and spec["info"]["title"] == "TunisiaShop LogOps"


def test_swagger_ui_is_served_and_points_to_the_specification(app):
    client = app.test_client()
    page = client.get("/api/docs/")
    assert page.status_code == 200 and b"swagger" in page.data.lower()
    assert client.get("/api/docs/swagger-ui-bundle.js").status_code == 200
    assert client.get("/api/docs/swagger-ui.css").status_code == 200


def test_every_route_of_the_application_is_documented_and_every_documented_route_exists(app):
    spec = openapi_spec.build_spec()
    assert application_routes(app) == documented_routes(spec)


def test_every_reference_resolves():
    spec = openapi_spec.build_spec()
    names = set(spec["components"]["schemas"])
    references = set(re.findall(r'"\$ref": "#/components/schemas/([^"]+)"', json.dumps(spec)))
    assert references and references <= names


def test_every_operation_is_described():
    for path, item in openapi_spec.build_spec()["paths"].items():
        for method, operation in item.items():
            assert operation.get("summary") and operation.get("tags") and operation.get("responses"), (path, method)


def test_path_parameters_are_declared_for_every_templated_path():
    for path, item in openapi_spec.build_spec()["paths"].items():
        wanted = set(re.findall(r"{([^}]+)}", path))
        for method, operation in item.items():
            declared = {p["name"] for p in operation.get("parameters", []) if p["in"] == "path"}
            assert wanted <= declared, (path, method)


def test_the_documented_search_parameters_are_the_ones_the_code_accepts():
    import logs_search

    spec = openapi_spec.build_spec()
    names = {p["name"] for p in spec["paths"]["/search"]["get"]["parameters"]}
    assert names == {"q", "level", "service", "from", "to", "upload_id", "sort", "order", "page", "per_page"}
    sort = next(p for p in spec["paths"]["/search"]["get"]["parameters"] if p["name"] == "sort")
    assert sort["schema"]["enum"] == list(logs_search.SORT_FIELDS)
    assert spec["paths"]["/api/v1/logs"]["get"]["parameters"] == spec["paths"]["/search"]["get"]["parameters"]


def test_the_specification_passes_the_official_validator():
    validator = pytest.importorskip("openapi_spec_validator")
    validator.validate(openapi_spec.build_spec())
