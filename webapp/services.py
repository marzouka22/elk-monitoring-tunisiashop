"""Clients MongoDB, Redis et Elasticsearch, et contrôle de leur disponibilité."""
import logging
import time
from concurrent.futures import ThreadPoolExecutor, wait

import redis
from elasticsearch import Elasticsearch
from pymongo import MongoClient

logger = logging.getLogger("logops.services")


def create_clients(config):
    """Crée les 3 clients. Aucun ne se connecte avant sa première utilisation."""
    timeout = config["SERVICE_TIMEOUT_S"]
    timeout_ms = int(timeout * 1000)
    return {
        "mongodb": MongoClient(
            config["MONGO_URI"],
            serverSelectionTimeoutMS=timeout_ms,
            connectTimeoutMS=timeout_ms,
        ),
        "redis": redis.Redis(
            host=config["REDIS_HOST"],
            port=config["REDIS_PORT"],
            socket_connect_timeout=timeout,
            socket_timeout=timeout,
        ),
        "elasticsearch": Elasticsearch(
            config["ELASTICSEARCH_URL"],
            request_timeout=timeout,
            max_retries=0,
        ),
    }


def build_checks(clients):
    """Un contrôle par service : une fonction sans argument qui lève une exception si le service est indisponible."""

    def check_elasticsearch():
        if not clients["elasticsearch"].ping():
            raise ConnectionError("Elasticsearch ne répond pas")

    return {
        "mongodb": lambda: clients["mongodb"].admin.command("ping"),
        "redis": lambda: clients["redis"].ping(),
        "elasticsearch": check_elasticsearch,
    }


def _run_check(check):
    start = time.perf_counter()
    try:
        check()
    except Exception as exc:
        # Seul le nom de l'exception est exposé : jamais d'URL ni d'identifiants.
        return {
            "status": "down",
            "latency_ms": round((time.perf_counter() - start) * 1000),
            "error": type(exc).__name__,
        }
    return {"status": "up", "latency_ms": round((time.perf_counter() - start) * 1000)}


def check_all(checks, timeout=3.0):
    """Exécute les contrôles en parallèle et renvoie l'état de chaque dépendance.

    `timeout` est la durée maximale totale (en secondes). Un contrôle encore en cours
    après ce délai est déclaré « down » (Timeout), par exemple quand la résolution DNS
    d'un conteneur arrêté traîne : les délais des clients ne couvrent pas ce cas.
    """
    if not checks:
        return {}
    start = time.perf_counter()
    pool = ThreadPoolExecutor(max_workers=len(checks))
    futures = {name: pool.submit(_run_check, check) for name, check in checks.items()}
    wait(futures.values(), timeout=timeout)
    pool.shutdown(wait=False)
    results = {}
    for name, future in futures.items():
        if future.done():
            results[name] = future.result()
        else:
            results[name] = {
                "status": "down",
                "latency_ms": round((time.perf_counter() - start) * 1000),
                "error": "Timeout",
            }
    return results


def log_startup_check(checks, timeout=3.0):
    """Test de connectivité au démarrage : écrit le résultat dans les logs, ne lève jamais d'erreur."""
    try:
        results = check_all(checks, timeout)
    except Exception:
        logger.exception("Test de connectivité impossible à exécuter")
        return {}
    for name, result in results.items():
        if result["status"] == "up":
            logger.info("Démarrage : %s joignable (%d ms)", name, result["latency_ms"])
        else:
            logger.warning(
                "Démarrage : %s injoignable (%s), l'application démarre quand même",
                name,
                result["error"],
            )
    return results
