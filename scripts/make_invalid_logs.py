#!/usr/bin/env python3
"""Fabrique des fichiers de test qui PASSENT la validation de l'application, mais que Logstash ou
Elasticsearch ne peuvent pas indexer en entier (ELK-33).

À partir d'un fichier valide (CSV, JSON ou TXT produit par generate_logs.py --bad 0), corrompt :
  --bad-dates N   : N lignes dont la date est illisible      -> Logstash les envoie dans l'index des erreurs
  --bad-values N  : N lignes dont status_code vaut « abc »   -> CSV/JSON : refusées par Elasticsearch (type entier) ;
                                                                TXT : le grok échoue, ligne rejetée par Logstash
  --keep N        : ne garde que les N premières lignes de données (pour fabriquer un fichier entièrement invalide)

Exemple : python3 scripts/make_invalid_logs.py /tmp/ok/logs.csv --bad-dates 5 --out /tmp/invalides
"""
import argparse
import csv
import io
import json
import random
import re
import sys
from pathlib import Path

BAD_DATE = "pas-une-date"
BAD_VALUE = "abc"
CSV_DATE, CSV_STATUS = 0, 3  # positions dans les 13 colonnes du CSV


def csv_line(fields):
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="").writerow(fields)
    return buffer.getvalue()


def corrupt(lines, extension, date_rows, value_rows):
    """Renvoie les lignes de données corrompues. `date_rows` et `value_rows` sont des positions (0 = première ligne de données)."""
    result = []
    for position, line in enumerate(lines):
        if extension == "csv":
            fields = next(csv.reader([line]))
            if position in date_rows:
                fields[CSV_DATE] = BAD_DATE
            if position in value_rows:
                fields[CSV_STATUS] = BAD_VALUE
            line = csv_line(fields)
        elif extension == "json":
            record = json.loads(line)
            if position in date_rows:
                record["timestamp"] = BAD_DATE
            if position in value_rows:
                record["status_code"] = BAD_VALUE
            line = json.dumps(record, ensure_ascii=False)
        else:  # txt
            if position in date_rows:
                line = re.sub(r"^\S+", BAD_DATE, line, count=1)
            if position in value_rows:
                line = re.sub(r"status=\d+", f"status={BAD_VALUE}", line, count=1)
        result.append(line)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Fabrique des fichiers valides pour l'application mais partiellement rejetés par Logstash")
    parser.add_argument("source", help="fichier .csv, .json ou .txt valide")
    parser.add_argument("--bad-dates", type=int, default=0, help="nombre de lignes à date illisible")
    parser.add_argument("--bad-values", type=int, default=0, help="nombre de lignes à status_code non numérique")
    parser.add_argument("--keep", type=int, default=None, help="ne garder que les N premières lignes de données")
    parser.add_argument("--out", default="samples", help="dossier de sortie")
    parser.add_argument("--seed", type=int, default=None, help="graine aléatoire (reproductible)")
    args = parser.parse_args(argv)

    source = Path(args.source)
    extension = source.suffix.lstrip(".").lower()
    if extension not in ("csv", "json", "txt"):
        print("Extension non prise en charge (csv, json ou txt)", file=sys.stderr)
        return 2

    lines = [line for line in source.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    header = lines[0] if extension == "csv" else None
    data = lines[1:] if header is not None else lines
    if args.keep is not None:
        data = data[: args.keep]

    wanted = args.bad_dates + args.bad_values
    if wanted > len(data):
        print(f"Impossible : {wanted} lignes à corrompre, mais le fichier n'en a que {len(data)}", file=sys.stderr)
        return 2
    chosen = random.Random(args.seed).sample(range(len(data)), wanted)
    date_rows, value_rows = set(chosen[: args.bad_dates]), set(chosen[args.bad_dates:])

    output_lines = corrupt(data, extension, date_rows, value_rows)
    if header is not None:
        output_lines.insert(0, header)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{source.stem}-invalide.{extension}"
    target.write_text("\n".join(output_lines) + "\n", encoding="utf-8")

    offset = 2 if header is not None else 1  # numéro de ligne dans le fichier = position + offset
    print(f"{target} : {len(data)} lignes de données")
    if date_rows:
        print(f"  {len(date_rows)} date(s) illisible(s), lignes {sorted(p + offset for p in date_rows)}")
    if value_rows:
        print(f"  {len(value_rows)} status_code non numérique(s), lignes {sorted(p + offset for p in value_rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
