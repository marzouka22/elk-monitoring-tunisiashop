"""Statistiques sur les logs indexés (ELK-32) : une seule requête d'agrégations Elasticsearch, mise en forme du résultat."""
import time
from datetime import timedelta

from query_params import date_arg

INTERVALS = ("day", "hour")
MAX_HOURLY_SPAN = timedelta(days=14)


def parse_stats_args(args):
    """Valide les paramètres d'URL. Renvoie (paramètres, erreurs)."""
    errors = []
    params = {
        "date_from": date_arg(args, "from", False, errors),
        "date_to": date_arg(args, "to", True, errors),
        "interval": args.get("interval", "day").lower(),
        "raw_from": args.get("from") or None,
        "raw_to": args.get("to") or None,
    }
    if params["interval"] not in INTERVALS:
        errors.append({"param": "interval", "message": f"interval doit être l'un de : {', '.join(INTERVALS)}"})
        params["interval"] = "day"
    if params["date_from"] is not None and params["date_to"] is not None and params["date_from"] >= params["date_to"]:
        errors.append({"param": "from", "message": "from doit être antérieure à to"})
    elif params["interval"] == "hour" and not errors:
        if params["date_from"] is None or params["date_to"] is None:
            errors.append({"param": "interval", "message": "interval=hour demande une période : indiquez from et to"})
        elif params["date_to"] - params["date_from"] > MAX_HOURLY_SPAN:
            errors.append({"param": "interval", "message": "interval=hour est limité à une période de 14 jours"})
    return params, errors


def build_query(params):
    window = {}
    if params["date_from"] is not None:
        window["gte"] = params["date_from"].isoformat()
    if params["date_to"] is not None:
        window["lt"] = params["date_to"].isoformat()
    if not window:
        return {"match_all": {}}
    return {"bool": {"filter": [{"range": {"@timestamp": window}}]}}


def build_aggregations(interval):
    return {
        "by_level": {"terms": {"field": "level", "size": 20}},
        "by_service": {
            "terms": {"field": "service", "size": 20},
            "aggs": {"avg_response_ms": {"avg": {"field": "response_time_ms"}}},
        },
        "response_time": {"stats": {"field": "response_time_ms"}},
        "response_time_p95": {"percentiles": {"field": "response_time_ms", "percents": [95]}},
        "over_time": {"date_histogram": {"field": "@timestamp", "calendar_interval": interval, "min_doc_count": 0}},
    }


def _round(value, digits=1):
    return None if value is None else round(value, digits)


def read_stats(es, logs_index, errors_index, params):
    """Calcule les statistiques. Lève l'exception d'Elasticsearch s'il est indisponible."""
    started = time.perf_counter()
    query = build_query(params)
    response = es.search(
        index=logs_index, size=0, query=query, aggs=build_aggregations(params["interval"]), track_total_hits=True
    )
    rejected = int(es.count(index=errors_index, query=query)["count"])

    total = int(response["hits"]["total"]["value"])
    aggs = response["aggregations"]
    by_level = {b["key"]: b["doc_count"] for b in aggs["by_level"]["buckets"]}
    by_service = {
        b["key"]: {"count": b["doc_count"], "avg_response_ms": _round(b["avg_response_ms"]["value"])}
        for b in aggs["by_service"]["buckets"]
    }
    errors = sum(count for level, count in by_level.items() if level.upper() == "ERROR")
    stats = aggs["response_time"]
    percentiles = aggs["response_time_p95"]["values"]
    p95 = percentiles.get("95.0", percentiles.get("95"))
    return {
        "period": {"from": params["raw_from"], "to": params["raw_to"]},
        "logs": {
            "total": total,
            "by_level": by_level,
            "by_service": by_service,
            "error_rate": round(errors / total, 4) if total else 0.0,
            "rejected_lines": rejected,
            "response_time_ms": {
                "avg": _round(stats["avg"]),
                "min": None if stats["min"] is None else round(stats["min"]),
                "max": None if stats["max"] is None else round(stats["max"]),
                "p95": _round(p95),
            },
            "interval": params["interval"],
            "over_time": [
                {"time": bucket["key_as_string"], "count": bucket["doc_count"]}
                for bucket in aggs["over_time"]["buckets"]
            ],
        },
        "took_ms": int(response.get("took", 0)),
        "duration_ms": round((time.perf_counter() - started) * 1000),
    }
