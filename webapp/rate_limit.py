"""Limitation de débit par adresse IP sur l'API (ELK-31) : fenêtre fixe d'une minute, compteurs dans Redis.

Routes concernées : /search et /api/v1/* (sauf la spécification OpenAPI). Les routes d'import, /health et
la documentation Swagger ne sont pas limitées : l'interface interroge le statut d'un import toutes les 2 secondes.
Si Redis est indisponible, aucune limite n'est appliquée (l'API reste disponible).
"""
import time

from flask import g, jsonify, request

_now = time.time  # remplaçable dans les tests


def _is_limited(path):
    return path == "/search" or (path.startswith("/api/v1/") and path != "/api/v1/openapi.json")


def init_app(app):
    @app.before_request
    def limit_requests():
        limit = app.config["RATE_LIMIT_PER_MINUTE"]
        guard = app.extensions.get("redis_guard")
        if limit <= 0 or guard is None or not _is_limited(request.path):
            return None
        now = _now()
        key = f"logops:ratelimit:{request.remote_addr or 'inconnue'}:{int(now // 60)}"

        def count(redis):
            pipe = redis.pipeline()
            pipe.incr(key)
            pipe.expire(key, 120)
            return int(pipe.execute()[0])

        available, used = guard.run(count)
        if not available:
            return None  # Redis indisponible : on laisse passer
        reset = 60 - int(now % 60)
        g.rate_limit = (limit, max(0, limit - used), reset)
        if used > limit:
            response = jsonify(error=f"Trop de requêtes : limite de {limit} par minute atteinte", retry_after_s=reset)
            response.status_code = 429
            response.headers["Retry-After"] = str(reset)
            return response
        return None

    @app.after_request
    def add_rate_limit_headers(response):
        info = g.get("rate_limit")
        if info:
            response.headers["X-RateLimit-Limit"] = str(info[0])
            response.headers["X-RateLimit-Remaining"] = str(info[1])
            response.headers["X-RateLimit-Reset"] = str(info[2])
        return response
