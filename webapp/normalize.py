"""Nettoyage d'un fichier validé avant son import.

Logstash lit le fichier ligne par ligne : un BOM UTF-8 casserait la détection de l'en-tête CSV,
un « \\r » en fin de ligne ferait échouer le grok du format TXT, et une ligne vide est une ligne rejetée.
"""
import os

from validation import UTF8_BOM


def normalize_file(path):
    """Réécrit le fichier sans BOM, avec des fins de ligne « \\n », sans lignes vides.

    Lecture et écriture ligne par ligne (jamais le fichier entier en mémoire).
    Renvoie le nombre de lignes écrites.
    """
    temporary = path + ".tmp"
    written = 0
    with open(path, "rb") as source, open(temporary, "wb") as target:
        for number, raw in enumerate(source, start=1):
            if number == 1 and raw.startswith(UTF8_BOM):
                raw = raw[len(UTF8_BOM):]
            line = raw.rstrip(b"\r\n")
            if line.strip():
                target.write(line + b"\n")
                written += 1
    os.replace(temporary, path)
    return written
