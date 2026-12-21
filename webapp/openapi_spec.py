"""Spécification OpenAPI 3 de l'application (affichée par Swagger UI sur /api/docs).

Un test vérifie que chaque route de l'application est décrite ici, et réciproquement.
"""
import logs_search
import logs_stats
import uploads_store


def _ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def _param(name, description, schema, required=False, example=None):
    parameter = {"name": name, "in": "query", "required": required, "description": description, "schema": schema}
    if example is not None:
        parameter["example"] = example
    return parameter


def _path_param(name, description, example):
    return {"name": name, "in": "path", "required": True, "description": description,
            "schema": {"type": "string"}, "example": example}


def _json(schema, description):
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def _error(description):
    return _json(_ref("Error"), description)


def _invalid_parameters():
    return _json(_ref("InvalidParameters"), "Paramètres invalides : tous les paramètres fautifs sont listés")


PERIOD = [
    _param("from", "Début de la période (UTC) : date AAAA-MM-JJ ou date et heure ISO 8601", {"type": "string"}, example="2026-12-05"),
    _param("to", "Fin de la période (UTC), jour entier inclus quand c'est une date", {"type": "string"}, example="2026-12-06"),
]

SEARCH_PARAMETERS = [
    _param("q", "Texte libre : message (insensible à la casse) et city, user_id, order_id, payment_method (valeur exacte). "
                 "Les mots sont combinés avec « et » ; \"phrase\", -mot et mot* sont acceptés.", {"type": "string", "maxLength": 200}, example="passerelle -timeout"),
    _param("level", "Un ou plusieurs niveaux séparés par des virgules (casse ignorée)", {"type": "string"}, example="error,warning"),
    _param("service", "Un ou plusieurs services séparés par des virgules (casse ignorée)", {"type": "string"}, example="payment"),
    *PERIOD,
    _param("upload_id", "Logs d'un import précis", {"type": "string", "maxLength": 64}),
    _param("sort", "Colonne de tri", {"type": "string", "enum": list(logs_search.SORT_FIELDS), "default": "timestamp"}),
    _param("order", "Sens du tri", {"type": "string", "enum": ["asc", "desc"], "default": "desc"}),
    _param("page", "Numéro de page (page x per_page ne peut pas dépasser 10 000)", {"type": "integer", "minimum": 1, "default": 1}),
    _param("per_page", "Résultats par page", {"type": "integer", "minimum": 1, "maximum": logs_search.MAX_PER_PAGE, "default": logs_search.DEFAULT_PER_PAGE}),
]

UPLOAD_ID = _path_param("upload_id", "Identifiant d'import renvoyé par POST /upload", "UP-20261206-171405-bc00")
STATUS_ENUM = list(uploads_store.STATUSES)


def _search_operation(summary):
    return {
        "tags": ["Logs"],
        "summary": summary,
        "parameters": SEARCH_PARAMETERS,
        "responses": {
            "200": _json(_ref("SearchResponse"), "Résultats paginés, avec le total et la durée"),
            "400": _invalid_parameters(),
            "503": _error("Elasticsearch ne répond pas"),
        },
    }


def _schemas():
    nullable_string = {"type": "string", "nullable": True}
    log_fields = {
        "id": {"type": "string", "description": "Identifiant Elasticsearch du log"},
        "timestamp": {"type": "string", "format": "date-time", "nullable": True},
        "level": nullable_string, "service": nullable_string,
        "status_code": {"type": "integer", "nullable": True},
        "response_time_ms": {"type": "integer", "nullable": True},
        "city": nullable_string, "payment_method": nullable_string, "user_id": nullable_string,
        "order_id": nullable_string, "amount_tnd": {"type": "number", "nullable": True},
        "ip": nullable_string, "upload_id": nullable_string, "source_format": nullable_string,
        "message": nullable_string,
    }
    preview_row = {"type": "object", "properties": {
        "line": {"type": "integer", "description": "Numéro de la ligne dans le fichier"},
        "values": {"type": "object", "nullable": True, "additionalProperties": True,
                   "description": "Champs de la ligne, ou null si Logstash la rejettera"},
        "raw": {"type": "string", "description": "Texte brut, présent seulement quand values est null"},
    }}
    preview = {"type": "object", "properties": {
        "file_type": {"type": "string", "enum": ["csv", "json", "txt"]},
        "columns": {"type": "array", "items": {"type": "string"}},
        "rows": {"type": "array", "items": preview_row},
        "rows_shown": {"type": "integer"}, "limit": {"type": "integer"}, "has_more": {"type": "boolean"},
    }}
    return {
        "Error": {"type": "object", "properties": {"error": {"type": "string"}}, "required": ["error"]},
        "InvalidParameters": {"type": "object", "properties": {
            "error": {"type": "string", "example": "Paramètres invalides"},
            "details": {"type": "array", "items": {"type": "object", "properties": {
                "param": {"type": "string"}, "message": {"type": "string"}}}},
        }},
        "LogItem": {"type": "object", "properties": log_fields},
        "LogDetail": {"type": "object", "properties": {
            **log_fields,
            "tags": {"type": "array", "items": {"type": "string"}},
            "index": {"type": "string", "description": "Index Elasticsearch qui contient le log"},
        }},
        "SearchResponse": {"type": "object", "properties": {
            "total": {"type": "integer"}, "page": {"type": "integer"}, "per_page": {"type": "integer"},
            "pages": {"type": "integer"}, "sort": {"type": "string"}, "order": {"type": "string"},
            "took_ms": {"type": "integer", "description": "Durée d'Elasticsearch"},
            "duration_ms": {"type": "integer", "description": "Durée mesurée par l'application"},
            "items": {"type": "array", "items": _ref("LogItem")},
        }},
        "SearchHistoryItem": {"type": "object", "properties": {
            "searched_at": {"type": "string", "format": "date-time"},
            "q": {"type": "string", "description": "Texte recherché (vide si la recherche n'utilise que des filtres)"},
            "filters": {"type": "object", "description": "Filtres utilisés : level, service, from, to, upload_id",
                        "additionalProperties": True},
            "sort": {"type": "string"}, "order": {"type": "string"}, "per_page": {"type": "integer"},
            "results": {"type": "integer", "description": "Nombre de résultats"},
            "took_ms": {"type": "integer"}, "duration_ms": {"type": "integer"},
            "source": {"type": "string", "enum": ["search", "api"], "description": "Route utilisée : /search ou /api/v1/logs"},
        }},
        "SearchHistoryResponse": {"type": "object", "properties": {
            "items": {"type": "array", "items": _ref("SearchHistoryItem")},
            "page": {"type": "integer"}, "per_page": {"type": "integer"}, "total": {"type": "integer"},
            "pages": {"type": "integer"},
        }},
        "ImportRecord": {"type": "object", "properties": {
            "upload_id": {"type": "string"}, "filename": {"type": "string"},
            "file_type": {"type": "string", "enum": ["csv", "json", "txt"]},
            "size_bytes": {"type": "integer"}, "status": {"type": "string", "enum": STATUS_ENUM},
            "lines_total": {"type": "integer"}, "log_count": {"type": "integer"},
            "rejected_count": {"type": "integer"}, "progress_percent": {"type": "integer"},
            "errors": {"type": "array", "items": {"type": "object", "properties": {
                "line": {"type": "integer", "nullable": True}, "message": {"type": "string"}}}},
            "uploaded_at": {"type": "string", "format": "date-time"},
            "completed_at": {"type": "string", "format": "date-time", "nullable": True},
            "counts_stale": {"type": "boolean", "description": "Présent (true) si Elasticsearch était injoignable"},
        }},
        "FilesResponse": {"type": "object", "properties": {
            "items": {"type": "array", "items": _ref("ImportRecord")},
            "page": {"type": "integer"}, "per_page": {"type": "integer"}, "total": {"type": "integer"},
            "pages": {"type": "integer"}, "sort": {"type": "string"}, "order": {"type": "string"},
            "counts_stale": {"type": "boolean"},
        }},
        "StatsResponse": {"type": "object", "properties": {
            "period": {"type": "object", "properties": {
                "from": {"type": "string", "nullable": True}, "to": {"type": "string", "nullable": True}}},
            "logs": {"type": "object", "properties": {
                "total": {"type": "integer"},
                "by_level": {"type": "object", "additionalProperties": {"type": "integer"}},
                "by_service": {"type": "object", "additionalProperties": {"type": "object", "properties": {
                    "count": {"type": "integer"}, "avg_response_ms": {"type": "number", "nullable": True}}}},
                "error_rate": {"type": "number", "description": "Part des logs de niveau ERROR (0 à 1)"},
                "rejected_lines": {"type": "integer", "description": "Lignes rejetées par Logstash (index des erreurs)"},
                "response_time_ms": {"type": "object", "properties": {
                    "avg": {"type": "number", "nullable": True}, "min": {"type": "integer", "nullable": True},
                    "max": {"type": "integer", "nullable": True}, "p95": {"type": "number", "nullable": True}}},
                "interval": {"type": "string", "enum": list(logs_stats.INTERVALS)},
                "over_time": {"type": "array", "items": {"type": "object", "properties": {
                    "time": {"type": "string", "format": "date-time"}, "count": {"type": "integer"}}}},
            }},
            "imports": {"type": "object", "nullable": True, "properties": {
                "total": {"type": "integer"},
                "by_status": {"type": "object", "additionalProperties": {"type": "integer"}},
                "logs_indexed": {"type": "integer"}, "lines_rejected": {"type": "integer"}}},
            "took_ms": {"type": "integer"}, "duration_ms": {"type": "integer"},
        }},
        "ValidationResult": {"type": "object", "properties": {
            "valid": {"type": "boolean"}, "file_type": {"type": "string", "nullable": True},
            "lines_total": {"type": "integer"}, "errors_total": {"type": "integer"},
            "errors": {"type": "array", "items": {"type": "object", "properties": {
                "code": {"type": "string"}, "line": {"type": "integer", "nullable": True}, "message": {"type": "string"}}}},
        }},
        "UploadResponse": {"type": "object", "properties": {
            "upload_id": {"type": "string"}, "filename": {"type": "string"},
            "file_type": {"type": "string", "enum": ["csv", "json", "txt"]},
            "size_bytes": {"type": "integer"}, "lines_total": {"type": "integer"},
            "state": {"type": "string", "example": "AWAITING_CONFIRMATION"}, "preview": preview,
        }},
        "Preview": {"allOf": [
            {"type": "object", "properties": {"upload_id": {"type": "string"}, "filename": {"type": "string"}}}, preview]},
        "ConfirmResponse": {"type": "object", "properties": {
            "upload_id": {"type": "string"}, "status": {"type": "string", "enum": ["PENDING"]},
            "filename": {"type": "string"}, "file_type": {"type": "string"},
            "size_bytes": {"type": "integer"}, "lines_total": {"type": "integer"},
        }},
        "CancelResponse": {"type": "object", "properties": {
            "upload_id": {"type": "string"}, "cancelled": {"type": "boolean"}}},
        "Health": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["ok", "degraded"]}, "service": {"type": "string"},
            "time": {"type": "string", "format": "date-time"},
            "dependencies": {"type": "object", "additionalProperties": {"type": "object", "properties": {
                "status": {"type": "string", "enum": ["up", "down"]}, "latency_ms": {"type": "integer"},
                "error": {"type": "string"}}}},
        }},
    }


def _base_spec():
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "TunisiaShop LogOps",
            "version": "1.0.0",
            "description": "Plateforme de monitoring et d'analyse de logs e-commerce : import de fichiers (CSV, JSON, TXT), "
                           "recherche dans les logs indexés, statistiques et historique des imports.",
        },
        "servers": [{"url": "/"}],
        "tags": [
            {"name": "Logs", "description": "Recherche et consultation des logs indexés"},
            {"name": "Imports", "description": "Envoi, prévisualisation, confirmation et suivi des fichiers"},
            {"name": "Statistiques"},
            {"name": "Santé"},
        ],
        "paths": {
            "/search": {"get": _search_operation("Rechercher dans les logs (plein texte, filtres, tri, pagination)")},
            "/api/v1/logs": {"get": _search_operation("Lister les logs (mêmes paramètres et même réponse que /search)")},
            "/api/v1/logs/{log_id}": {"get": {
                "tags": ["Logs"], "summary": "Consulter un log complet",
                "parameters": [_path_param("log_id", "Identifiant d'un log (champ id des résultats de recherche)", "Qm3x9pQBabcDEFghiJKL")],
                "responses": {
                    "200": _json(_ref("LogDetail"), "Le log"),
                    "404": _error("Log introuvable"),
                    "503": _error("Elasticsearch ne répond pas"),
                },
            }},
            "/api/v1/files": {"get": {
                "tags": ["Imports"], "summary": "Historique des imports (pagination, tri, filtres statut et période)",
                "parameters": [
                    _param("page", "Numéro de page", {"type": "integer", "minimum": 1, "default": 1}),
                    _param("per_page", "Imports par page", {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}),
                    _param("sort", "Colonne de tri", {"type": "string", "enum": list(uploads_store.SORTABLE), "default": "uploaded_at"}),
                    _param("order", "Sens du tri", {"type": "string", "enum": ["asc", "desc"], "default": "desc"}),
                    _param("status", "Un ou plusieurs statuts séparés par des virgules", {"type": "string"}, example="INDEXED,ERROR"),
                    *PERIOD,
                ],
                "responses": {
                    "200": _json(_ref("FilesResponse"), "Liste paginée des imports confirmés"),
                    "400": _invalid_parameters(),
                    "503": _error("Base de données indisponible"),
                },
            }},
            "/api/v1/searches": {"get": {
                "tags": ["Logs"], "summary": "Recherches récentes (enregistrées automatiquement dans MongoDB)",
                "parameters": [
                    _param("page", "Numéro de page", {"type": "integer", "minimum": 1, "default": 1}),
                    _param("per_page", "Recherches par page", {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}),
                ],
                "responses": {
                    "200": _json(_ref("SearchHistoryResponse"), "Recherches, la plus récente d'abord"),
                    "400": _invalid_parameters(),
                    "503": _error("Base de données indisponible"),
                },
            }},
            "/api/v1/stats": {"get": {
                "tags": ["Statistiques"], "summary": "Statistiques sur les logs et les imports",
                "parameters": [
                    *PERIOD,
                    _param("interval", "Pas de l'histogramme (hour demande from et to, 14 jours au plus)",
                           {"type": "string", "enum": list(logs_stats.INTERVALS), "default": "day"}),
                ],
                "responses": {
                    "200": _json(_ref("StatsResponse"), "Statistiques"),
                    "400": _invalid_parameters(),
                    "503": _error("Elasticsearch ne répond pas"),
                },
            }},
            "/upload": {"post": {
                "tags": ["Imports"], "summary": "Envoyer un fichier (validation, nettoyage, aperçu) sans l'importer encore",
                "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
                    "type": "object", "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary", "description": "Fichier .csv, .json ou .txt"}}}}}},
                "responses": {
                    "201": _json(_ref("UploadResponse"), "Fichier valide, en attente de confirmation"),
                    "400": _error("Aucun fichier reçu"),
                    "413": _json(_ref("ValidationResult"), "Fichier trop volumineux"),
                    "422": _json(_ref("ValidationResult"), "Fichier refusé : erreurs avec numéros de ligne"),
                },
            }},
            "/upload/{upload_id}": {"delete": {
                "tags": ["Imports"], "summary": "Annuler un import en attente (rien n'est enregistré ni indexé)",
                "parameters": [UPLOAD_ID],
                "responses": {"200": _json(_ref("CancelResponse"), "Import annulé"), "404": _error("Import introuvable, annulé ou déjà confirmé")},
            }},
            "/upload/{upload_id}/preview": {"get": {
                "tags": ["Imports"], "summary": "Prévisualiser les 10 premières lignes d'un import en attente",
                "parameters": [UPLOAD_ID],
                "responses": {"200": _json(_ref("Preview"), "Aperçu"), "404": _error("Import introuvable, annulé ou déjà confirmé")},
            }},
            "/upload/{upload_id}/confirm": {"post": {
                "tags": ["Imports"], "summary": "Confirmer l'import : fiche MongoDB (PENDING) puis ingestion par Logstash",
                "parameters": [UPLOAD_ID],
                "responses": {
                    "202": _json(_ref("ConfirmResponse"), "Import confirmé, ingestion en cours"),
                    "404": _error("Import introuvable, annulé ou déjà confirmé"),
                    "409": _error("Cet import a déjà été confirmé"),
                    "500": _error("Déplacement du fichier impossible, réessayez"),
                    "503": _error("Base de données indisponible"),
                },
            }},
            "/upload/{upload_id}/status": {"get": {
                "tags": ["Imports"], "summary": "Statut d'un import confirmé (PENDING, PROCESSING, INDEXED, ERROR)",
                "parameters": [UPLOAD_ID],
                "responses": {
                    "200": _json(_ref("ImportRecord"), "Statut recalculé à la lecture"),
                    "404": _error("Import introuvable ou non confirmé"),
                    "503": _error("Base de données indisponible"),
                },
            }},
            "/health": {"get": {
                "tags": ["Santé"], "summary": "État de l'application et de ses dépendances",
                "responses": {"200": _json(_ref("Health"), "ok ou degraded (code 200 dans les deux cas)")},
            }},
        },
        "components": {"schemas": _schemas()},
    }


def _is_limited(path):
    """Mêmes routes que la limitation de débit de l'application (rate_limit.py)."""
    return path == "/search" or (path.startswith("/api/v1/") and path != "/api/v1/openapi.json")


def build_spec():
    spec = _base_spec()
    schemas = spec["components"]["schemas"]
    schemas["TooManyRequests"] = {"type": "object", "properties": {
        "error": {"type": "string", "example": "Trop de requêtes : limite de 120 par minute atteinte"},
        "retry_after_s": {"type": "integer", "description": "Secondes à attendre avant de réessayer"},
    }}
    cache_property = {"type": "string", "enum": ["HIT", "MISS", "BYPASS"],
                      "description": "HIT : servi par le cache Redis ; MISS : calculé puis mis en cache ; "
                                     "BYPASS : Redis indisponible, calculé sans cache"}
    for name in ("SearchResponse", "StatsResponse"):
        schemas[name]["properties"]["cache"] = cache_property
    rate_headers = {
        "X-RateLimit-Limit": {"description": "Requêtes autorisées par minute et par adresse IP", "schema": {"type": "integer"}},
        "X-RateLimit-Remaining": {"description": "Requêtes restantes dans la minute en cours", "schema": {"type": "integer"}},
        "X-RateLimit-Reset": {"description": "Secondes avant le début de la minute suivante", "schema": {"type": "integer"}},
    }
    cache_header = {"X-Cache": {"description": "HIT, MISS ou BYPASS (voir le champ cache)", "schema": {"type": "string", "enum": ["HIT", "MISS", "BYPASS"]}}}
    for path, item in spec["paths"].items():
        if not _is_limited(path):
            continue
        for operation in item.values():
            responses = operation["responses"]
            responses["429"] = {
                "description": "Trop de requêtes : limite par minute et par adresse IP atteinte",
                "headers": {"Retry-After": {"description": "Secondes à attendre", "schema": {"type": "integer"}}},
                "content": {"application/json": {"schema": _ref("TooManyRequests")}},
            }
            if "200" in responses:
                responses["200"].setdefault("headers", {}).update(rate_headers)
                if path in ("/search", "/api/v1/logs", "/api/v1/stats"):
                    responses["200"]["headers"].update(cache_header)
    return spec
