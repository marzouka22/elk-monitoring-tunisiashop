"""Lecture et validation des paramètres d'URL communs aux routes de l'API (pagination, dates, listes)."""
import re
from datetime import datetime, timedelta, timezone

WORD = re.compile(r"[A-Za-z0-9_.\-]{1,40}")


def int_arg(args, name, default, minimum, maximum, errors):
    raw = args.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        errors.append({"param": name, "message": f"{name} doit être un entier"})
        return default
    if not minimum <= value <= maximum:
        errors.append({"param": name, "message": f"{name} doit être compris entre {minimum} et {maximum}"})
        return default
    return value


def parse_moment(raw, is_end):
    """Date (AAAA-MM-JJ) ou date et heure ISO 8601 -> datetime UTC. Pour `to`, renvoie une borne exclusive."""
    text = raw.strip()
    if len(text) == 10:
        day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return day + timedelta(days=1) if is_end else day
    moment = datetime.fromisoformat(text)
    moment = moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)
    return moment + timedelta(milliseconds=1) if is_end else moment


def date_arg(args, name, is_end, errors):
    raw = args.get(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        return parse_moment(raw, is_end)
    except ValueError:
        errors.append({
            "param": name,
            "message": f"{name} doit être une date AAAA-MM-JJ ou une date et heure ISO 8601 "
                       "(utilisez Z pour UTC, ou encodez le + en %2B)",
        })
        return None


def word_list_arg(args, name, errors, max_items=10):
    """Valeurs séparées par des virgules (par exemple level=ERROR,WARNING). Renvoie une liste, éventuellement vide."""
    raw = args.get(name, "").strip()
    if not raw:
        return []
    values = [item.strip() for item in raw.split(",") if item.strip()]
    if len(values) > max_items or any(not WORD.fullmatch(value) for value in values):
        errors.append({
            "param": name,
            "message": f"{name} : {max_items} valeurs au plus, séparées par des virgules "
                       "(lettres, chiffres, _ . - uniquement, 40 caractères au plus)",
        })
        return []
    return values
