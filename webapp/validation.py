"""Validation des fichiers avant import (ELK-24).

Les règles suivent les pipelines Logstash du Sprint 1 :
- CSV : en-tête obligatoire avec les 13 colonnes de `logstash/pipeline/csv.conf` (le pipeline
  nomme les colonnes par position) ; chaque ligne est lue seule, comme le fait Logstash.
- JSON : un objet JSON par ligne (JSON Lines), comme `json.conf`.
- TXT : encodage seulement ; la conformité au grok est vérifiée par Logstash (lignes rejetées).

Le fichier est lu ligne par ligne : jamais entièrement en mémoire.
Utilisable en ligne de commande : python -m validation fichier.csv
"""
import csv
import json
import os
import sys
from dataclasses import dataclass, field

from config import Config

ALLOWED_EXTENSIONS = ("csv", "json", "txt")

# Même ordre que `columns` dans logstash/pipeline/csv.conf : à garder synchronisé.
CSV_COLUMNS = [
    "timestamp", "level", "service", "status_code", "response_time_ms", "city",
    "payment_method", "user_id", "order_id", "amount_tnd", "ip", "upload_id", "message",
]

MAX_REPORTED_ERRORS = 20
UTF8_BOM = b"\xef\xbb\xbf"


@dataclass
class ValidationResult:
    file_type: str | None = None
    lines_total: int = 0
    errors: list = field(default_factory=list)
    errors_total: int = 0

    @property
    def valid(self):
        return self.errors_total == 0

    def add_error(self, code, message, line=None):
        self.errors_total += 1
        if len(self.errors) < MAX_REPORTED_ERRORS:
            self.errors.append({"code": code, "line": line, "message": message})

    def to_dict(self):
        return {
            "valid": self.valid,
            "file_type": self.file_type,
            "lines_total": self.lines_total,
            "errors_total": self.errors_total,
            "errors": self.errors,
        }


def _mb(size_bytes):
    return f"{size_bytes / 1024 / 1024:.1f}"


def _read_lines(path, result):
    """Génère (numéro de ligne, texte) pour chaque ligne non vide. S'arrête à la première erreur d'encodage."""
    with open(path, "rb") as source:
        for number, raw in enumerate(source, start=1):
            if number == 1 and raw.startswith(UTF8_BOM):
                raw = raw[len(UTF8_BOM):]
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                result.add_error(
                    "encodage_invalide",
                    f"Ligne {number} : encodage non valide, le fichier doit être en UTF-8 (fichier binaire ?)",
                    number,
                )
                return
            if "\x00" in text:
                result.add_error(
                    "encodage_invalide",
                    f"Ligne {number} : contenu binaire détecté, un fichier texte est attendu",
                    number,
                )
                return
            text = text.rstrip("\r\n")
            if text.strip():
                yield number, text


def _check_csv(path, result):
    header_seen = False
    for number, text in _read_lines(path, result):
        try:
            row = next(csv.reader([text], strict=True))
        except (csv.Error, StopIteration):
            if not header_seen:
                result.add_error("csv_entete", f"Ligne {number} : en-tête CSV illisible", number)
                return
            result.add_error("csv_format", f"Ligne {number} : format CSV invalide (guillemets mal fermés ?)", number)
            result.lines_total += 1
            continue
        if not header_seen:
            header_seen = True
            if row != CSV_COLUMNS:
                result.add_error(
                    "csv_entete",
                    f"Ligne {number} : en-tête inattendu. Colonnes attendues, dans cet ordre : {', '.join(CSV_COLUMNS)}",
                    number,
                )
                return
            continue
        result.lines_total += 1
        if len(row) != len(CSV_COLUMNS):
            result.add_error(
                "csv_colonnes",
                f"Ligne {number} : {len(row)} colonnes trouvées, {len(CSV_COLUMNS)} attendues",
                number,
            )


def _check_json(path, result):
    first = True
    for number, text in _read_lines(path, result):
        if first and text.lstrip().startswith("["):
            result.add_error(
                "json_tableau",
                f"Ligne {number} : tableau JSON détecté, un objet JSON par ligne est attendu (format JSON Lines)",
                number,
            )
            return
        first = False
        result.lines_total += 1
        try:
            value = json.loads(text)
        except json.JSONDecodeError as exc:
            result.add_error(
                "json_invalide",
                f"Ligne {number} : JSON invalide (colonne {exc.colno} : {exc.msg})",
                number,
            )
            continue
        if not isinstance(value, dict):
            result.add_error("json_non_objet", f"Ligne {number} : un objet JSON est attendu sur chaque ligne", number)


def _check_txt(path, result):
    for _number, _text in _read_lines(path, result):
        result.lines_total += 1


def validate_file(path, filename, max_bytes=None):
    """Valide un fichier sur disque. `filename` est le nom d'origine (son extension fait foi)."""
    if max_bytes is None:
        max_bytes = int(Config.MAX_UPLOAD_MB * 1024 * 1024)
    result = ValidationResult()

    extension = os.path.splitext(filename)[1].lstrip(".").lower()
    if extension not in ALLOWED_EXTENSIONS:
        shown = f".{extension}" if extension else "(aucune)"
        result.add_error(
            "extension_invalide",
            f"Extension {shown} non acceptée : utilisez .csv, .json ou .txt",
        )
        return result
    result.file_type = extension

    size = os.path.getsize(path)
    if size == 0:
        result.add_error("fichier_vide", "Le fichier est vide")
        return result
    if size > max_bytes:
        result.add_error(
            "fichier_trop_gros",
            f"Fichier trop volumineux : {_mb(size)} Mo (maximum {max_bytes / 1024 / 1024:g} Mo)",
        )
        return result

    {"csv": _check_csv, "json": _check_json, "txt": _check_txt}[extension](path, result)

    if result.errors_total == 0 and result.lines_total == 0:
        result.add_error("aucune_donnee", "Le fichier ne contient aucune ligne de données")
    return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("Usage : python -m validation fichier.csv|json|txt", file=sys.stderr)
        return 2
    path = argv[0]
    result = validate_file(path, os.path.basename(path))
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.valid else 1


if __name__ == "__main__":
    sys.exit(main())
