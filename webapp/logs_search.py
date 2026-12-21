"""Recherche dans les logs indexés (ELK-29) : construction de la requête Elasticsearch, exécution, mise en forme.

Réutilisable par les autres routes de l'API (ELK-32).
"""
import math
import re
import time

from query_params import date_arg, int_arg, word_list_arg

DEFAULT_PER_PAGE = 50
MAX_PER_PAGE = 100
MAX_RESULT_WINDOW = 10_000  # limite d'Elasticsearch : page x per_page ne peut pas la dépasser
MAX_QUERY_LENGTH = 200

# Champs de texte libre : le message (texte analysé, insensible à la casse) et quelques champs exacts.
TEXT_FIELDS = ["message", "city", "user_id", "order_id", "payment_method"]

# Nom dans l'API -> (champ Elasticsearch, type, utilisé si le champ n'existe pas dans un index)
SORT_FIELDS = {
    "timestamp": ("@timestamp", "date"),
    "level": ("level", "keyword"),
    "service": ("service", "keyword"),
    "status_code": ("status_code", "integer"),
    "response_time_ms": ("response_time_ms", "integer"),
    "city": ("city", "keyword"),
    "payment_method": ("payment_method", "keyword"),
    "user_id": ("user_id", "keyword"),
    "order_id": ("order_id", "keyword"),
    "amount_tnd": ("amount_tnd", "float"),
    "ip": ("ip", "ip"),
    "upload_id": ("upload_id", "keyword"),
}

OUTPUT_FIELDS = [
    "@timestamp", "level", "service", "status_code", "response_time_ms", "city", "payment_method",
    "user_id", "order_id", "amount_tnd", "ip", "upload_id", "source_format", "message",
]


def parse_search_args(args):
    """Valide les paramètres d'URL. Renvoie (paramètres, erreurs)."""
    errors = []
    params = {
        "q": args.get("q", "").strip(),
        "levels": word_list_arg(args, "level", errors),
        "services": word_list_arg(args, "service", errors),
        "date_from": date_arg(args, "from", False, errors),
        "date_to": date_arg(args, "to", True, errors),
        "upload_id": args.get("upload_id", "").strip(),
        "sort": args.get("sort", "timestamp"),
        "order": args.get("order", "desc").lower(),
        "per_page": int_arg(args, "per_page", DEFAULT_PER_PAGE, 1, MAX_PER_PAGE, errors),
        "page": int_arg(args, "page", 1, 1, MAX_RESULT_WINDOW, errors),
    }
    if len(params["q"]) > MAX_QUERY_LENGTH:
        errors.append({"param": "q", "message": f"q est limité à {MAX_QUERY_LENGTH} caractères"})
    if len(params["upload_id"]) > 64:
        errors.append({"param": "upload_id", "message": "upload_id est limité à 64 caractères"})
    if params["sort"] not in SORT_FIELDS:
        errors.append({"param": "sort", "message": f"sort doit être l'un de : {', '.join(SORT_FIELDS)}"})
        params["sort"] = "timestamp"
    if params["order"] not in ("asc", "desc"):
        errors.append({"param": "order", "message": "order doit être asc ou desc"})
        params["order"] = "desc"
    if params["date_from"] is not None and params["date_to"] is not None and params["date_from"] >= params["date_to"]:
        errors.append({"param": "from", "message": "from doit être antérieure à to"})
    if not errors and params["page"] * params["per_page"] > MAX_RESULT_WINDOW:
        errors.append({
            "param": "page",
            "message": f"Au-delà de {MAX_RESULT_WINDOW} résultats, affinez la recherche (filtres, dates ou mots-clés)",
        })
    return params, errors


def _any_of(field, values):
    """Au moins une des valeurs, sans tenir compte de la casse."""
    return {"bool": {
        "should": [{"term": {field: {"value": value, "case_insensitive": True}}} for value in values],
        "minimum_should_match": 1,
    }}


def build_query(params):
    """Requête Elasticsearch (Query DSL) : texte libre dans `must`, filtres exacts dans `filter`."""
    must = []
    if params["q"]:
        must.append({"simple_query_string": {
            "query": params["q"],
            "fields": TEXT_FIELDS,
            "default_operator": "and",
            "lenient": True,
        }})
    filters = []
    if params["levels"]:
        filters.append(_any_of("level", params["levels"]))
    if params["services"]:
        filters.append(_any_of("service", params["services"]))
    if params["upload_id"]:
        filters.append({"term": {"upload_id": params["upload_id"]}})
    if params["date_from"] is not None or params["date_to"] is not None:
        window = {}
        if params["date_from"] is not None:
            window["gte"] = params["date_from"].isoformat()
        if params["date_to"] is not None:
            window["lt"] = params["date_to"].isoformat()
        filters.append({"range": {"@timestamp": window}})
    return {"bool": {"must": must or [{"match_all": {}}], "filter": filters}}


def build_sort(sort, order):
    field, field_type = SORT_FIELDS[sort]
    # `unmapped_type` évite une erreur si un index ancien n'a pas le champ ; `_doc` stabilise l'ordre à valeur égale.
    return [{field: {"order": order, "unmapped_type": field_type}}, {"_doc": "asc"}]


def public_hit(hit):
    source = hit.get("_source", {})
    item = {"id": hit["_id"]}
    for field in OUTPUT_FIELDS:
        item["timestamp" if field == "@timestamp" else field] = source.get(field)
    return item


def search_logs(es, index, params):
    """Exécute la recherche. Lève l'exception d'Elasticsearch si le service est indisponible."""
    started = time.perf_counter()
    response = es.search(
        index=index,
        query=build_query(params),
        sort=build_sort(params["sort"], params["order"]),
        from_=(params["page"] - 1) * params["per_page"],
        size=params["per_page"],
        track_total_hits=True,
        source_includes=OUTPUT_FIELDS,
    )
    duration_ms = round((time.perf_counter() - started) * 1000)
    total = int(response["hits"]["total"]["value"])
    return {
        "total": total,
        "page": params["page"],
        "per_page": params["per_page"],
        "pages": math.ceil(total / params["per_page"]),
        "sort": params["sort"],
        "order": params["order"],
        "took_ms": int(response.get("took", 0)),
        "duration_ms": duration_ms,
        "items": [public_hit(hit) for hit in response["hits"]["hits"]],
    }


LOG_ID = re.compile(r"[A-Za-z0-9_\-]{10,64}")  # identifiants générés par Elasticsearch


def get_log(es, index, log_id):
    """Un log complet par son identifiant, ou None. Lève l'exception d'Elasticsearch s'il est indisponible."""
    if not LOG_ID.fullmatch(log_id or ""):
        return None
    response = es.search(
        index=index,
        query={"ids": {"values": [log_id]}},
        size=1,
        source_includes=OUTPUT_FIELDS + ["tags"],
    )
    hits = response["hits"]["hits"]
    if not hits:
        return None
    item = public_hit(hits[0])
    item["tags"] = hits[0].get("_source", {}).get("tags", [])
    item["index"] = hits[0].get("_index")
    return item
