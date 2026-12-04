"""Routes liées à l'import de fichiers."""
import logging

from flask import Blueprint, current_app, jsonify

import preview
import staging

logger = logging.getLogger("logops.uploads")

bp = Blueprint("uploads", __name__)

NOT_FOUND = "Import introuvable ou expiré"


@bp.get("/upload/<upload_id>/preview")
def preview_upload(upload_id):
    """Prévisualise les 10 premières lignes d'un fichier en attente de confirmation."""
    staged = staging.find_staged_file(current_app.config["STAGING_DIR"], upload_id)
    if staged is None:
        return jsonify(error=NOT_FOUND), 404
    path, filename = staged
    try:
        data = preview.build_preview(path, filename)
    except ValueError:
        return jsonify(error=NOT_FOUND), 404
    except OSError as exc:
        logger.error("Lecture impossible pour la prévisualisation (%s)", type(exc).__name__)
        return jsonify(error="Fichier illisible"), 500
    return jsonify(upload_id=upload_id, filename=filename, **data)
