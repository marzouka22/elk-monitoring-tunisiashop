"""Dossier de transit : les fichiers y attendent la confirmation de l'utilisateur.

Organisation : <STAGING_DIR>/<upload_id>/data.<ext> + meta.json (nom affiché, taille, nombre de lignes)
Le dossier de transit est dans le même volume que le dossier surveillé par Logstash
(/data/incoming/uploads) mais Logstash ne lit pas ses sous-dossiers : rien n'y est indexé.
Après confirmation, le fichier est déplacé d'un seul geste (os.replace, atomique dans un même volume)
vers le dossier surveillé.
"""
import json
import os
import re
import shutil
import time

# Format produit par uploads_store.new_upload_id() : UP-AAAAMMJJ-HHMMSS-xxxx
UPLOAD_ID_PATTERN = re.compile(r"UP-\d{8}-\d{6}-[0-9a-f]{4}")
META_NAME = "meta.json"


def is_valid_upload_id(upload_id):
    return bool(UPLOAD_ID_PATTERN.fullmatch(upload_id or ""))


def _directory_for(root, upload_id):
    """Dossier d'un import si l'identifiant est valide et reste sous `root` (ni `../` ni lien symbolique), sinon None."""
    if not is_valid_upload_id(upload_id):
        return None
    directory = os.path.join(os.path.realpath(root), upload_id)
    if os.path.realpath(directory) != directory or not os.path.isdir(directory):
        return None
    return directory


def create_staging_dir(root, upload_id):
    """Crée le dossier d'un import. Lève FileExistsError si l'identifiant est déjà pris."""
    if not is_valid_upload_id(upload_id):
        raise ValueError(f"Identifiant d'import invalide : {upload_id!r}")
    os.makedirs(root, exist_ok=True)
    directory = os.path.join(os.path.realpath(root), upload_id)
    os.mkdir(directory)
    return directory


def read_meta(directory):
    try:
        with open(os.path.join(directory, META_NAME), encoding="utf-8") as source:
            data = json.load(source)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_meta(directory, meta):
    with open(os.path.join(directory, META_NAME), "w", encoding="utf-8") as target:
        json.dump(meta, target, ensure_ascii=False)


def find_staged_file(root, upload_id):
    """Renvoie (chemin du fichier, nom affiché) du fichier en transit, ou None."""
    directory = _directory_for(root, upload_id)
    if directory is None:
        return None
    entries = [name for name in os.listdir(directory) if name != META_NAME]
    if len(entries) != 1:
        return None
    path = os.path.join(directory, entries[0])
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    return path, read_meta(directory).get("filename") or entries[0]


def remove_staged(root, upload_id):
    """Supprime le dossier d'un import en transit. Renvoie False s'il n'existe pas."""
    directory = _directory_for(root, upload_id)
    if directory is None:
        return False
    shutil.rmtree(directory)
    return True


def purge_expired(root, ttl_seconds, now=None):
    """Supprime les imports abandonnés depuis plus de `ttl_seconds`. Renvoie leur nombre."""
    if not os.path.isdir(root):
        return 0
    now = time.time() if now is None else now
    removed = 0
    for name in os.listdir(root):
        directory = _directory_for(root, name)
        if directory is not None and now - os.path.getmtime(directory) > ttl_seconds:
            shutil.rmtree(directory, ignore_errors=True)
            removed += 1
    return removed
