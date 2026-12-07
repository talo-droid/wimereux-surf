#!/usr/bin/env python3
"""
mfwam.py — La houle du modèle MFWAM-FR de Météo-France (2,5 km), aux points
de houle des spots.

Météo-France publie en données ouvertes, sans clé, les sorties de son modèle
de vagues régional : maille de 0,025° sur la France élargie (38–53 °N,
8 °W–12 °E), pas horaire, échéance d'environ 48 h, quatre runs par jour
(00, 06, 12 et 18 UTC, disponibles 4 h 30 plus tard). Un fichier GRIB2 par
échéance, d'environ 5 Mo, sur le miroir public :

  https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net/pnt/<run>/vague-surcote/
      MFWAM/0025/SP1/vague-surcote-MFWAM__0025__SP1__<HHH>H__<run>.grib2

Le script cherche le dernier run complet, télécharge ses fichiers, lit la
maille de mer la plus proche de chaque point et écrit le résultat dans
mfwam_cache.json. Rien n'est retéléchargé tant que le run n'a pas changé.
previsions.py lit ce cache et prend MFWAM-FR comme référence à courte
échéance ; un échec ici n'arrête donc rien : on retombe sur Open-Meteo.

Champs gardés (discipline 10, catégorie 0 des tables GRIB2) :
  3  swh   hauteur significative, mer totale (m)
  34 pp1d  période pic (s)
  14 mwd   direction moyenne d'où viennent les vagues (°)
  8  shts  hauteur de la houle totale, sans la mer du vent (m)
  9  mpts  période moyenne de la houle (s)

Usage :
    python mfwam.py            # met le cache à jour si un run plus récent existe
    python mfwam.py --force    # retélécharge le dernier run quoi qu'il arrive
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

RACINE = Path(__file__).parent
CACHE = RACINE / "mfwam_cache.json"
DEPOT = "https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net"
DOSSIER = "vague-surcote/MFWAM/0025/SP1/"
AGENT = {"User-Agent": "wimereux-surf/1.0 (+https://github.com/talo-droid/wimereux-surf)"}

CHAMPS = {3: "swh", 34: "pp1d", 14: "mwd", 8: "shts", 9: "mpts"}
# Un run compte comme complet à partir de 48 échéances publiées.
ECHEANCES_MIN = 48
# Recherche de la maille de mer la plus proche : jusqu'à 4 mailles (10 km).
RAYON_MAX = 4


def cle_point(lat: float, lon: float) -> str:
    return f"{lat:.3f},{lon:.3f}"


def points_suivis() -> dict[str, tuple[float, float]]:
    """Les points MFWAM-FR des spots (devant la plage) et du week-end à Siouville."""
    import previsions
    pts = {}
    for sp in previsions.SPOTS.values():
        pt = sp.get("point_houle_fr", sp["point_houle"])
        pts[cle_point(*pt)] = pt
    try:
        import weekend
        pts[cle_point(*weekend.SIOUVILLE["point_houle"])] = weekend.SIOUVILLE["point_houle"]
    except Exception:
        pass
    return pts


def _lire(url: str, essais: int = 3) -> bytes:
    import time
    derniere = None
    for k in range(essais):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT),
                                        timeout=90) as r:
                return r.read()
        except Exception as e:          # réseau ou 5xx : on réessaie
            derniere = e
            time.sleep(5 * (k + 1))
    raise RuntimeError(f"{url} : {derniere}")


def _lister(prefixe: str, delimiteur: bool = False) -> tuple[list[str], list[str]]:
    """Liste S3 (v2) : renvoie (sous-dossiers, fichiers)."""
    dossiers, fichiers, jeton = [], [], None
    while True:
        url = f"{DEPOT}/?list-type=2&max-keys=1000&prefix={prefixe}"
        if delimiteur:
            url += "&delimiter=/"
        if jeton:
            url += "&continuation-token=" + urllib.request.quote(jeton, safe="")
        xml = _lire(url).decode("utf-8")
        dossiers += re.findall(r"<Prefix>([^<]+)</Prefix>", xml)
        fichiers += re.findall(r"<Key>([^<]+)</Key>", xml)
        m = re.search(r"<NextContinuationToken>([^<]+)</NextContinuationToken>", xml)
        if not m:
            return dossiers, fichiers
        jeton = m.group(1)


def dernier_run() -> tuple[str, list[str]] | None:
    """Le run le plus récent dont toutes les échéances sont publiées."""
    dossiers, _ = _lister("pnt/", delimiteur=True)
    runs = sorted(d.split("/")[1] for d in dossiers if re.match(r"pnt/\d{4}-", d))
    for run in reversed(runs[-8:]):          # deux jours de runs au plus
        _, fichiers = _lister(f"pnt/{run}/{DOSSIER}")
        fichiers = sorted(f for f in fichiers if f.endswith(".grib2"))
        if len(fichiers) >= ECHEANCES_MIN:
            return run, fichiers
    return None


def _maille(lat, lon, la1, lo1, dlat, dlon, ni, nj, valeurs, manquant):
    """Indice de la maille de mer la plus proche du point."""
    j0 = round((la1 - lat) / dlat)
    i0 = round(((lon - lo1) % 360.0) / dlon)
    meilleur = None
    for r in range(RAYON_MAX + 1):
        for dj in range(-r, r + 1):
            for di in range(-r, r + 1):
                if max(abs(dj), abs(di)) != r:
                    continue
                j, i = j0 + dj, i0 + di
                if not (0 <= j < nj and 0 <= i < ni):
                    continue
                k = j * ni + i
                if valeurs[k] == manquant:
                    continue
                d = dj * dj + di * di
                if meilleur is None or d < meilleur[0]:
                    meilleur = (d, k, j, i)
        if meilleur:
            _, k, j, i = meilleur
            return k, (round(la1 - j * dlat, 3), round((lo1 + i * dlon + 180) % 360 - 180, 3))
    return None, None


def extraire(contenu: bytes, points: dict) -> dict[str, dict[str, dict]]:
    """
    Lit un fichier GRIB2 et renvoie {point: {heure UTC ISO: {champ: valeur}}}
    plus, sous la clé "_grille", la position de la maille retenue par point.
    """
    import eccodes as ec

    sortie: dict = {p: {} for p in points}
    grille: dict = {}
    mailles: dict = {}
    import tempfile
    with tempfile.TemporaryFile() as f:
        f.write(contenu)
        f.seek(0)
        while True:
            h = ec.codes_grib_new_from_file(f)
            if h is None:
                break
            try:
                if ec.codes_get(h, "discipline") != 10 or ec.codes_get(h, "parameterCategory") != 0:
                    continue
                nom = CHAMPS.get(ec.codes_get(h, "parameterNumber"))
                if not nom:
                    continue
                valide = datetime.strptime(
                    f"{ec.codes_get(h, 'validityDate')}{ec.codes_get(h, 'validityTime'):04d}",
                    "%Y%m%d%H%M").replace(tzinfo=timezone.utc).isoformat(timespec="minutes")
                valeurs = ec.codes_get_values(h)
                manquant = ec.codes_get(h, "missingValue")
                geo = (ec.codes_get(h, "latitudeOfFirstGridPointInDegrees"),
                       ec.codes_get(h, "longitudeOfFirstGridPointInDegrees"),
                       ec.codes_get(h, "jDirectionIncrementInDegrees"),
                       ec.codes_get(h, "iDirectionIncrementInDegrees"),
                       ec.codes_get(h, "Ni"), ec.codes_get(h, "Nj"))
                for p, (lat, lon) in points.items():
                    if (p, geo) not in mailles:
                        mailles[(p, geo)] = _maille(lat, lon, *geo, valeurs, manquant)
                    k, pos = mailles[(p, geo)]
                    if k is None or valeurs[k] == manquant:
                        continue
                    grille[p] = pos
                    sortie[p].setdefault(valide, {})[nom] = round(float(valeurs[k]), 2)
            finally:
                ec.codes_release(h)
    sortie["_grille"] = grille
    return sortie


def mettre_a_jour(force: bool = False) -> int:
    points = points_suivis()
    ancien = {}
    if CACHE.exists():
        try:
            ancien = json.loads(CACHE.read_text(encoding="utf-8"))
        except Exception:
            ancien = {}

    trouve = dernier_run()
    if not trouve:
        print("MFWAM-FR : aucun run complet sur le dépôt de Météo-France.")
        return 0
    run, fichiers = trouve
    if (not force and ancien.get("run") == run
            and set(points) <= set(ancien.get("points", {}))):
        print(f"MFWAM-FR : run {run} déjà en cache.")
        return 0

    print(f"MFWAM-FR : run {run}, {len(fichiers)} échéances à lire…")

    def traiter(cle):
        return extraire(_lire(f"{DEPOT}/{cle}"), points)

    resultat = {p: {"grille": None, "heures": {}} for p in points}
    with ThreadPoolExecutor(max_workers=6) as pool:
        for morceau in pool.map(traiter, fichiers):
            for p in points:
                resultat[p]["heures"].update(morceau.get(p, {}))
                if morceau["_grille"].get(p):
                    resultat[p]["grille"] = morceau["_grille"][p]

    for p, r in resultat.items():
        r["heures"] = dict(sorted(r["heures"].items()))
        print(f"  {p} → maille {r['grille']}, {len(r['heures'])} heures")
    if not any(r["heures"] for r in resultat.values()):
        print("MFWAM-FR : aucune valeur lue, cache inchangé.")
        return 1

    CACHE.write_text(json.dumps({
        "modele": "MFWAM-FR 0.025°",
        "source": DEPOT,
        "run": run,
        "lu_le": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "points": resultat,
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


def charger(point: tuple[float, float], age_max_h: float = 30.0) -> tuple[str, dict]:
    """
    Pour previsions.py : (run, {datetime UTC: {champ: valeur}}) au point
    demandé, vide si le cache manque, est trop vieux ou ignore ce point.
    """
    try:
        d = json.loads(CACHE.read_text(encoding="utf-8"))
        run = datetime.fromisoformat(d["run"].replace("Z", "+00:00"))
        if datetime.now(timezone.utc) - run > timedelta(hours=age_max_h):
            return "", {}
        heures = d["points"][cle_point(*point)]["heures"]
        return d["run"], {datetime.fromisoformat(t): v for t, v in heures.items()}
    except Exception:
        return "", {}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--force", action="store_true")
    try:
        sys.exit(mettre_a_jour(ap.parse_args().force))
    except Exception as e:
        print(f"MFWAM-FR indisponible : {e}", file=sys.stderr)
        sys.exit(1)
