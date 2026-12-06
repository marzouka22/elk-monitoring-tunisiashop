"""Routes liées à l'import de fichiers : envoi, prévisualisation, confirmation, annulation.

Parcours : POST /upload (validation, nettoyage, aperçu, dossier de transit)
           -> POST /upload/<id>/confirm (fiche MongoDB PENDING + déplacement vers le dossier surveillé par Logstash)
           ou DELETE /upload/<id> (annulation : rien n'est enregistré ni indexé).
"""
import logging
import os
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request
from pymongo.errors import PyMongoError
from werkzeug.utils import secure_filename

import ingestion_status
import normalize
import preview
import staging
import uploads_store
import validation

logger = logging.getLogger("logops.uploads")

bp = Blueprint("uploads", __name__)

NOT_FOUND = "Import introuvable, annulé ou déjà confirmé"
STATUS_NOT_FOUND = "Import introuvable ou non confirmé"
MAX_ID_ATTEMPTS = 5


def _display_name(original, extension):
    """Nom nettoyé du fichier (D12=A). Un nom entièrement non latin (arabe, par exemple) devient « fichier »."""
    stem = secure_filename(os.path.splitext(original)[0]) or "fichier"
    return f"{stem}.{extension}" if extension else stem


def _new_staging_dir(root):
    """Crée le dossier de transit avec un nouvel identifiant (régénéré si déjà pris)."""
    for _ in range(MAX_ID_ATTEMPTS):
        upload_id = uploads_store.new_upload_id()
        try:
            return staging.create_staging_dir(root, upload_id), upload_id
        except FileExistsError:
            continue
    return None, None


@bp.app_errorhandler(413)
def too_large(_error):
    maximum = current_app.config["MAX_UPLOAD_MB"]
    message = f"Fichier trop volumineux (maximum {maximum:g} Mo)"
    return jsonify(
        valid=False,
        file_type=None,
        lines_total=0,
        errors_total=1,
        errors=[{"code": "fichier_trop_gros", "line": None, "message": message}],
    ), 413


@bp.post("/upload")
def upload():
    """Reçoit un fichier, le valide et le range en transit avec son aperçu. Rien n'est encore importé."""
    config = current_app.config
    file = request.files.get("file")
    if file is None or not file.filename:
        return jsonify(error="Aucun fichier reçu : envoyez-le dans le champ « file »"), 400

    root = config["STAGING_DIR"]
    staging.purge_expired(root, config["STAGING_TTL_HOURS"] * 3600)

    original = file.filename
    extension = os.path.splitext(original)[1].lstrip(".").lower()
    stored_extension = extension if extension in validation.ALLOWED_EXTENSIONS else "bin"
    display = _display_name(original, extension)

    directory, upload_id = _new_staging_dir(root)
    if directory is None:
        logger.error("Aucun identifiant d'import libre après %d essais", MAX_ID_ATTEMPTS)
        return jsonify(error="Création de l'import impossible, réessayez"), 500

    data_path = os.path.join(directory, f"data.{stored_extension}")
    try:
        file.save(data_path)
        size_bytes = os.path.getsize(data_path)
        max_bytes = int(config["MAX_UPLOAD_MB"] * 1024 * 1024)
        result = validation.validate_file(data_path, original, max_bytes)
        if not result.valid:
            staging.remove_staged(root, upload_id)
            return jsonify(result.to_dict()), 422
        normalize.normalize_file(data_path)
        os.chmod(data_path, 0o644)
        staging.write_meta(directory, {
            "filename": display,
            "file_type": result.file_type,
            "size_bytes": size_bytes,
            "lines_total": result.lines_total,
            "staged_at": datetime.now(timezone.utc).isoformat(),
        })
        data = preview.build_preview(data_path, display)
    except OSError as exc:
        logger.error("Enregistrement du fichier impossible (%s)", type(exc).__name__)
        staging.remove_staged(root, upload_id)
        return jsonify(error="Enregistrement du fichier impossible"), 500

    return jsonify(
        upload_id=upload_id,
        filename=display,
        file_type=result.file_type,
        size_bytes=size_bytes,
        lines_total=result.lines_total,
        state="AWAITING_CONFIRMATION",
        preview=data,
    ), 201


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


@bp.post("/upload/<upload_id>/confirm")
def confirm_upload(upload_id):
    """Confirme l'import : fiche MongoDB (PENDING), puis déplacement vers le dossier surveillé par Logstash."""
    config = current_app.config
    root = config["STAGING_DIR"]
    staged = staging.find_staged_file(root, upload_id)
    if staged is None:
        return jsonify(error=NOT_FOUND), 404
    path, filename = staged
    meta = staging.read_meta(os.path.dirname(path))

    file_type = meta.get("file_type") or os.path.splitext(filename)[1].lstrip(".").lower()
    if file_type not in uploads_store.FILE_TYPES:
        return jsonify(error=NOT_FOUND), 404
    size_bytes = meta.get("size_bytes", os.path.getsize(path))
    lines_total = meta.get("lines_total", 0)

    db = current_app.extensions.get("db")
    if db is None:
        return jsonify(error="Base de données indisponible, réessayez dans un instant"), 503

    # La fiche est créée AVANT le déplacement : elle existe déjà quand les premiers logs arrivent.
    try:
        uploads_store.create_upload(
            db, upload_id=upload_id, filename=filename, file_type=file_type,
            size_bytes=size_bytes, lines_total=lines_total,
        )
    except uploads_store.DuplicateKeyError:
        return jsonify(error="Cet import a déjà été confirmé"), 409
    except PyMongoError as exc:
        logger.error("Création de la fiche impossible (%s)", type(exc).__name__)
        return jsonify(error="Base de données indisponible, réessayez dans un instant"), 503

    uploads_dir = config["UPLOADS_DIR"]
    target = os.path.join(uploads_dir, f"{upload_id}.{file_type}")
    try:
        os.makedirs(uploads_dir, exist_ok=True)
        os.replace(path, target)  # atomique : Logstash ne voit jamais un fichier à moitié copié
    except OSError as exc:
        logger.error("Déplacement du fichier impossible (%s)", type(exc).__name__)
        try:
            uploads_store.delete_upload(db, upload_id)  # on annule la fiche : l'utilisateur peut réessayer
        except PyMongoError:
            logger.error("Fiche %s à nettoyer à la main", upload_id)
        return jsonify(error="Déplacement du fichier impossible, réessayez"), 500

    staging.remove_staged(root, upload_id)
    return jsonify(
        upload_id=upload_id,
        status=uploads_store.PENDING,
        filename=filename,
        file_type=file_type,
        size_bytes=size_bytes,
        lines_total=lines_total,
    ), 202


@bp.delete("/upload/<upload_id>")
def cancel_upload(upload_id):
    """Annule un import en attente : le fichier en transit est supprimé, rien n'est enregistré ni indexé."""
    if not staging.remove_staged(current_app.config["STAGING_DIR"], upload_id):
        return jsonify(error=NOT_FOUND), 404
    return jsonify(upload_id=upload_id, cancelled=True)


@bp.get("/upload/<upload_id>/status")
def upload_status(upload_id):
    """Statut d'un import confirmé (PENDING, PROCESSING, INDEXED ou ERROR), recalculé à la lecture."""
    if not staging.is_valid_upload_id(upload_id):
        return jsonify(error=STATUS_NOT_FOUND), 404
    db = current_app.extensions.get("db")
    if db is None:
        return jsonify(error="Base de données indisponible, réessayez dans un instant"), 503
    config = current_app.config
    es = current_app.extensions.get("clients", {}).get("elasticsearch")
    try:
        record, stale = ingestion_status.refresh_upload(
            db, es, upload_id,
            logs_index=config["ES_LOGS_INDEX"],
            errors_index=config["ES_ERRORS_INDEX"],
            stall_seconds=config["STALL_SECONDS"],
        )
    except PyMongoError as exc:
        logger.error("Lecture de la fiche impossible (%s)", type(exc).__name__)
        return jsonify(error="Base de données indisponible, réessayez dans un instant"), 503
    if record is None:
        return jsonify(error=STATUS_NOT_FOUND), 404
    body = ingestion_status.public_view(record)
    if stale:
        body["counts_stale"] = True  # Elasticsearch injoignable : statut et compteurs enregistrés, peut-être en retard
    return jsonify(body)
