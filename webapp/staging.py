"""Dossier de transit : les fichiers y attendent la confirmation de l'utilisateur.

Organisation : <STAGING_DIR>/<upload_id>/<nom du fichier>
Le dossier de transit est dans le même volume que le dossier surveillé par Logstash
(/data/incoming/uploads) mais Logstash ne lit pas ses sous-dossiers : rien n'y est indexé.
Après confirmation, le fichier est déplacé vers le dossier surveillé (étape suivante).
"""
import os
import re

# Format produit par uploads_store.new_upload_id() : UP-AAAAMMJJ-HHMMSS-xxxx
UPLOAD_ID_PATTERN = re.compile(r"UP-\d{8}-\d{6}-[0-9a-f]{4}")


def is_valid_upload_id(upload_id):
    return bool(UPLOAD_ID_PATTERN.fullmatch(upload_id or ""))


def find_staged_file(root, upload_id):
    """Renvoie (chemin, nom du fichier) du fichier en transit, ou None.

    L'identifiant vient de l'URL : on n'accepte que le format exact et on vérifie
    que le chemin reste sous `root` (pas de `../`, pas de lien symbolique).
    """
    if not is_valid_upload_id(upload_id):
        return None
    root_real = os.path.realpath(root)
    directory = os.path.join(root_real, upload_id)
    if os.path.realpath(directory) != directory or not os.path.isdir(directory):
        return None
    entries = os.listdir(directory)
    if len(entries) != 1:
        return None
    path = os.path.join(directory, entries[0])
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    return path, entries[0]
