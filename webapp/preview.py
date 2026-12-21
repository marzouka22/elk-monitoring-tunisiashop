"""Prévisualisation des premières lignes d'un fichier avant l'import (ELK-26).

Ne lit que le début du fichier. Chaque ligne affichée garde son numéro de ligne dans
le fichier (le même que dans les messages de validation). Une ligne illisible est
renvoyée telle quelle (`values` vaut None) au lieu de faire échouer la prévisualisation.
"""
import csv
import json
import os
import re

from validation import ALLOWED_EXTENSIONS, CSV_COLUMNS, UTF8_BOM

PREVIEW_LINES = 10
MAX_VALUE_LENGTH = 200

TXT_FIELDS = [
    "timestamp", "level", "service", "status_code", "response_time_ms", "city",
    "payment_method", "user_id", "order_id", "amount_tnd", "ip", "upload_id", "message",
]

# Copie en Python du pattern grok de logstash/pipeline/txt.conf (à garder synchronisée).
# Fidèle pour les logs TunisiaShop, approximative pour les cas limites (IPv6, fuseaux horaires).
_LOGLEVEL = (
    r"(?:[Aa]lert|ALERT|[Tt]race|TRACE|[Dd]ebug|DEBUG|[Nn]otice|NOTICE|[Ii]nfo?(?:rmation)?|"
    r"INFO?(?:RMATION)?|[Ww]arn?(?:ing)?|WARN?(?:ING)?|[Ee]rr?(?:or)?|ERR?(?:OR)?|"
    r"[Cc]rit?(?:ical)?|CRIT?(?:ICAL)?|[Ff]atal|FATAL|[Ss]evere|SEVERE|EMERG(?:ENCY)?|[Ee]merg(?:ency)?)"
)
_TIMESTAMP = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:?\d{2}(?::?\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?"
_IP = r"(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9A-Fa-f:]*:[0-9A-Fa-f:.]*)"
TXT_PATTERN = re.compile(
    rf"(?P<timestamp>{_TIMESTAMP}) \[(?P<level>{_LOGLEVEL})\] (?P<service>\w+) "
    r"status=(?P<status_code>[+-]?\d+) time=(?P<response_time_ms>[+-]?\d+)ms "
    r"city=(?P<city>.*?) method=(?P<payment_method>.*?) user=(?P<user_id>.*?) "
    r"order=(?P<order_id>.*?) amount=(?P<amount_tnd>[+-]?(?:\d+(?:\.\d+)?|\.\d+)) "
    rf"ip=(?P<ip>{_IP}) upload=(?P<upload_id>.*?) msg=\"(?P<message>.*?)\"$"
)


def _truncate(value):
    if value is not None and not isinstance(value, (str, int, float, bool)):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str) and len(value) > MAX_VALUE_LENGTH:
        return value[:MAX_VALUE_LENGTH] + "…"
    return value


def _iter_lines(path):
    """Génère (numéro de ligne, texte) pour chaque ligne non vide."""
    with open(path, "rb") as source:
        for number, raw in enumerate(source, start=1):
            if number == 1 and raw.startswith(UTF8_BOM):
                raw = raw[len(UTF8_BOM):]
            text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if text.strip():
                yield number, text


def _row(number, values, raw):
    row = {"line": number, "values": values}
    if values is None:
        row["raw"] = _truncate(raw)
    return row


def _parse_csv(lines, columns):
    for number, text in lines:
        try:
            fields = next(csv.reader([text], strict=True))
        except (csv.Error, StopIteration):
            yield _row(number, None, text)
            continue
        if len(fields) != len(columns):
            yield _row(number, None, text)
        else:
            yield _row(number, {c: _truncate(v) for c, v in zip(columns, fields)}, text)


def _parse_json(lines):
    for number, text in lines:
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            yield _row(number, None, text)
            continue
        if not isinstance(value, dict):
            yield _row(number, None, text)
        else:
            yield _row(number, {k: _truncate(v) for k, v in value.items()}, text)


def _parse_txt(lines):
    for number, text in lines:
        match = TXT_PATTERN.search(text)
        if match is None:
            yield _row(number, None, text)
        else:
            yield _row(number, {k: _truncate(v) for k, v in match.groupdict().items()}, text)


def build_preview(path, filename, limit=PREVIEW_LINES):
    """Renvoie les `limit` premières lignes de données, parsées. Lève ValueError si l'extension n'est pas acceptée."""
    file_type = os.path.splitext(filename)[1].lstrip(".").lower()
    if file_type not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Type de fichier non pris en charge : {file_type!r}")

    lines = _iter_lines(path)
    columns = list(TXT_FIELDS)
    if file_type == "csv":
        header = next(lines, None)
        columns = list(CSV_COLUMNS)
        if header is not None:
            try:
                columns = next(csv.reader([header[1]], strict=True))
            except (csv.Error, StopIteration):
                pass
        rows_iter = _parse_csv(lines, columns)
    elif file_type == "json":
        rows_iter = _parse_json(lines)
    else:
        rows_iter = _parse_txt(lines)

    rows = []
    has_more = False
    for row in rows_iter:
        if len(rows) == limit:
            has_more = True
            break
        rows.append(row)

    if file_type == "json":
        columns = []
        for row in rows:
            for key in row["values"] or {}:
                if key not in columns:
                    columns.append(key)

    return {
        "file_type": file_type,
        "columns": columns,
        "rows": rows,
        "rows_shown": len(rows),
        "limit": limit,
        "has_more": has_more,
    }
