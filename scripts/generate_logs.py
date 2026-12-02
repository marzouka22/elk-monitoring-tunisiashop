#!/usr/bin/env python3
"""Génère des logs e-commerce TunisiaShop en CSV, JSON (une ligne par événement) et TXT."""
import argparse
import csv
import io
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

VILLES = ["Tunis", "Sfax", "Sousse", "Nabeul", "Bizerte", "Gabès",
          "Kairouan", "Monastir", "Gafsa", "Tozeur", "Ariana", "Ben Arous"]
PAIEMENTS = ["carte", "e-dinar", "paiement_livraison"]
POIDS_SERVICES = {"catalog": 40, "cart": 25, "payment": 15, "delivery": 10, "auth": 10}
OK = {
    "catalog": (200, "Consultation du catalogue"),
    "cart": (200, "Ajout au panier"),
    "payment": (200, "Paiement accepté"),
    "delivery": (200, "Livraison mise à jour"),
    "auth": (200, "Connexion réussie"),
}
ERREURS = {
    "catalog": [(404, "Produit introuvable")],
    "cart": [(409, "Stock insuffisant")],
    "payment": [(402, "Paiement refusé"), (500, "Erreur passerelle de paiement"),
                (504, "Timeout passerelle de paiement")],
    "delivery": [(500, "Erreur transporteur")],
    "auth": [(401, "Échec de connexion")],
}
TEMPS_BASE = {"catalog": 60, "cart": 80, "payment": 250, "delivery": 150, "auth": 90}
PREFIXES_IP = ["41.226", "41.228", "41.230", "197.2", "196.203"]
CHAMPS = ["timestamp", "level", "service", "status_code", "response_time_ms", "city",
          "payment_method", "user_id", "order_id", "amount_tnd", "ip", "upload_id", "message"]


def generer_evenements(nb, upload_id, pic, rng):
    fin = datetime.now(timezone.utc).replace(microsecond=0)
    debut = fin - timedelta(hours=24)
    pas = (fin - debut).total_seconds() / nb
    evenements = []
    for i in range(nb):
        ts = debut + timedelta(seconds=i * pas + rng.uniform(0, pas))
        service = rng.choices(list(POIDS_SERVICES), weights=list(POIDS_SERVICES.values()))[0]
        en_pic = (pic and service == "payment"
                  and fin - timedelta(hours=3) <= ts <= fin - timedelta(hours=2, minutes=30))
        taux_erreur = 0.7 if en_pic else 0.06
        if rng.random() < taux_erreur:
            status, message = rng.choice(ERREURS[service])
        else:
            status, message = OK[service]
        base = TEMPS_BASE[service]
        duree = max(5, int(rng.gauss(base, base * 0.3)))
        if status >= 500:
            duree *= 3
        level = "ERROR" if status >= 500 else "WARNING" if status >= 400 else "INFO"
        evenements.append({
            "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": level,
            "service": service,
            "status_code": status,
            "response_time_ms": duree,
            "city": rng.choice(VILLES),
            "payment_method": rng.choice(PAIEMENTS) if service == "payment" else "-",
            "user_id": f"U{rng.randint(1000, 1999)}",
            "order_id": f"ORD-{rng.randint(100000, 999999)}" if service in ("cart", "payment", "delivery") else "-",
            "amount_tnd": round(rng.uniform(5, 400), 3) if service in ("cart", "payment") else 0.0,
            "ip": f"{rng.choice(PREFIXES_IP)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}",
            "upload_id": upload_id,
            "message": message,
        })
    return evenements


def melanger(lignes, mauvaise, nb, rng, debut=0):
    for _ in range(nb):
        lignes.insert(rng.randint(debut, len(lignes)), mauvaise)
    return lignes


def ligne_csv(valeurs):
    tampon = io.StringIO()
    csv.writer(tampon, lineterminator="").writerow(valeurs)
    return tampon.getvalue()


def ecrire(chemin, lignes):
    chemin.write_text("\n".join(lignes) + "\n", encoding="utf-8")


def ecrire_csv(chemin, evenements, nb_mauvaises, rng):
    lignes = [ligne_csv(CHAMPS)] + [ligne_csv([e[c] for c in CHAMPS]) for e in evenements]
    ecrire(chemin, melanger(lignes, '"2026-01-01T00:00:00Z,INFO,payment', nb_mauvaises, rng, debut=1))


def ecrire_json(chemin, evenements, nb_mauvaises, rng):
    lignes = [json.dumps(e, ensure_ascii=False) for e in evenements]
    ecrire(chemin, melanger(lignes, '{"timestamp": "2026-01-01T00:00:00Z", "level": "INFO", "service": "pay',
                            nb_mauvaises, rng))


def ecrire_txt(chemin, evenements, nb_mauvaises, rng):
    lignes = [
        (f'{e["timestamp"]} [{e["level"]}] {e["service"]} status={e["status_code"]} '
         f'time={e["response_time_ms"]}ms city={e["city"]} method={e["payment_method"]} '
         f'user={e["user_id"]} order={e["order_id"]} amount={e["amount_tnd"]} ip={e["ip"]} '
         f'upload={e["upload_id"]} msg="{e["message"]}"')
        for e in evenements
    ]
    ecrire(chemin, melanger(lignes, "LIGNE CORROMPUE : format inattendu", nb_mauvaises, rng))


def main():
    p = argparse.ArgumentParser(description="Générateur de logs TunisiaShop")
    p.add_argument("--lines", type=int, default=1000, help="nombre de lignes valides par format")
    p.add_argument("--out", default="samples", help="dossier de sortie")
    p.add_argument("--spike", action="store_true", help="ajoute un pic d'erreurs de paiement")
    p.add_argument("--bad", type=int, default=5, help="lignes corrompues volontaires par fichier")
    p.add_argument("--seed", type=int, default=None, help="graine aléatoire (reproductible)")
    args = p.parse_args()

    rng = random.Random(args.seed)
    sortie = Path(args.out)
    sortie.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    fichiers = []
    for fmt, ecrivain in (("csv", ecrire_csv), ("json", ecrire_json), ("txt", ecrire_txt)):
        chemin = sortie / f"tunisiashop-{stamp}.{fmt}"
        evenements = generer_evenements(args.lines, f"UP-{stamp}-{fmt}", args.spike, rng)
        ecrivain(chemin, evenements, args.bad, rng)
        fichiers.append(chemin)

    print(f"{args.lines} lignes valides + {args.bad} corrompues par fichier :")
    for f in fichiers:
        print(f"  - {f}")


if __name__ == "__main__":
    main()
