import os
from datetime import datetime, timezone

from flask import Flask, jsonify


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "dev")

    @app.get("/health")
    def health():
        return jsonify(
            status="ok",
            service="tunisiashop-logops",
            time=datetime.now(timezone.utc).isoformat(),
        )

    @app.get("/")
    def index():
        return (
            "<h1>TunisiaShop LogOps</h1>"
            "<p>Plateforme de monitoring et d'analyse de logs e-commerce.</p>"
        )

    return app


app = create_app()
