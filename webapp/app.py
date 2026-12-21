import logging
from datetime import datetime, timezone

from flask import Flask, jsonify
from flask_swagger_ui import get_swaggerui_blueprint

import api_routes
import rate_limit
import redis_guard
import search_routes
import searches_store
import services
import upload_routes
import uploads_store
from config import Config


def create_app(checks=None, startup_check=None, config=None):
    """Crée l'application.

    `checks` permet d'injecter de faux contrôles (tests).
    `startup_check` force ou désactive le test de connectivité au démarrage
    (par défaut : valeur de la variable STARTUP_CHECK).
    `config` permet de surcharger la configuration (tests).
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # Le client Elasticsearch loggue chaque requête en INFO : trop bruyant avec le healthcheck Docker.
    logging.getLogger("elastic_transport").setLevel(logging.WARNING)

    app = Flask(__name__)
    app.config.from_object(Config)
    if config:
        app.config.update(config)
    # Limite de la requête : taille maximale du fichier + 1 Mo pour l'enveloppe multipart.
    app.config["MAX_CONTENT_LENGTH"] = int(app.config["MAX_UPLOAD_MB"] * 1024 * 1024) + 1024 * 1024

    if checks is None:
        clients = services.create_clients(app.config)
        app.extensions["clients"] = clients
        app.extensions["db"] = clients["mongodb"].get_default_database()
        app.extensions["redis_guard"] = redis_guard.RedisGuard(clients["redis"], cooldown=app.config["REDIS_COOLDOWN_S"])
        checks = services.build_checks(clients)
    app.extensions["health_checks"] = checks
    check_timeout = app.config["SERVICE_TIMEOUT_S"] + 0.5

    if startup_check is None:
        startup_check = app.config["STARTUP_CHECK"]
    if startup_check:
        services.log_startup_check(checks, check_timeout)
        if app.extensions.get("db") is not None:
            uploads_store.ensure_indexes_safely(app.extensions["db"])
            searches_store.ensure_indexes_safely(app.extensions["db"])

    app.register_blueprint(upload_routes.bp)
    app.register_blueprint(api_routes.bp)
    app.register_blueprint(search_routes.bp)
    app.register_blueprint(get_swaggerui_blueprint(
        "/api/docs", "/api/v1/openapi.json", config={"app_name": "TunisiaShop LogOps"}))
    rate_limit.init_app(app)

    @app.get("/health")
    def health():
        dependencies = services.check_all(app.extensions["health_checks"], check_timeout)
        all_up = all(dep["status"] == "up" for dep in dependencies.values())
        return jsonify(
            status="ok" if all_up else "degraded",
            service="tunisiashop-logops",
            time=datetime.now(timezone.utc).isoformat(),
            dependencies=dependencies,
        )

    @app.get("/")
    def index():
        return (
            "<h1>TunisiaShop LogOps</h1>"
            "<p>Plateforme de monitoring et d'analyse de logs e-commerce.</p>"
        )

    return app


app = create_app()
