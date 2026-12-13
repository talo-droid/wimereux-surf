"""
Détecteur de surfeurs à l'eau à Wimereux — tourne tout seul sur GitHub Actions.

À chaque passage :
  1. récupère quelques images des webcams (guinamard, ipcamlive, YouTube du CNW) ;
  2. compte les surfeurs : silhouettes sombres (combinaisons) quasi immobiles dans l'eau,
     sans voile ni aile au-dessus — les wings, planches à voile et kites sont ignorés ;
  3. si du monde vient d'arriver à l'eau, envoie une notification ntfy avec la photo annotée.

Il ne tourne que de jour et pas autour de la basse mer (marée calculée par
maree_harmonique.py, comme les prévisions) : `python detecteur.py --creneau` dit s'il faut
regarder, sans rien installer, pour que le workflow s'arrête tout de suite sinon.

Réglages : voir WEBCAMS et SEUIL plus bas. Le sujet ntfy est lu dans le secret NTFY_TOPIC.
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

try:  # absents lors du simple test de créneau (--creneau), installés ensuite
    import cv2
    import numpy as np
    import requests
except ImportError:
    pass

ICI = Path(__file__).resolve().parent
ETAT = ICI / "etat_detecteur.json"
DERNIERES = ICI / "dernieres_images"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"}

# --------------------------------------------------------------------------- réglages
WIMEREUX = (50.7690, 1.6080)                    # pour le lever / coucher du soleil
MARGE_SOLEIL_MIN = 20                            # après le lever, avant le coucher
BASSE_MER_H = 2.0                                # on ne regarde pas à ± 2 h de la basse mer
SEUIL = int(os.environ.get("SEUIL", "1"))       # nb de personnes à partir duquel on prévient
HAUSSE = 3                                       # re-prévenir si le nombre augmente d'autant
PAUSE_MIN = 90                                   # minutes mini entre deux notifications
NB_IMAGES = 5                                    # images par webcam (on garde le compte médian)
ECART_S = 4                                      # secondes entre deux images d'un flux vidéo
NB_JPEG, ECART_JPEG_S = 3, 20                    # idem pour une photo qui se rafraîchit seule
LUMIERE_MIN = 60                                 # en dessous : nuit, on ne compte pas
RAYON_IMMOBILE = 25                              # px : déplacement max en 4 s pour un surfeur
                                                 # qui attend (un wing en fait 5 à 20 fois plus)

# Zones d'eau en fractions de l'image (x, y), de gauche à droite puis retour par le bord.
# taille_min / taille_max : hauteur d'une silhouette en pixels (image ramenée à 1920 px).
WEBCAMS = [
    {
        "nom": "Wimereux digue (guinamard)",
        "type": "jpeg",
        "url": "http://webcam.guinamard.com/Webcam_1/Photo.jpg",
        "zone": [(0.00, 0.47), (0.93, 0.47), (0.93, 0.53), (0.70, 0.58),
                 (0.50, 0.62), (0.30, 0.66), (0.00, 0.69)],
        "taille_min": 3, "taille_max": 30,
    },
    {
        "nom": "Wimereux CNW (YouTube)",
        "type": "youtube",
        "url": "https://www.youtube.com/channel/UCGwz0lO8Mp9ZvmGZOQmX7nQ/live",
        "zone": [(0.00, 0.435), (1.00, 0.435), (1.00, 0.528), (0.52, 0.537),
                 (0.31, 0.648), (0.00, 0.704)],
        "taille_min": 4, "taille_max": 40,
    },
    {
        "nom": "Wimereux (ipcamlive)",
        "type": "ipcamlive",
        "alias": "5eaaa2be7479e",
        # zone provisoire : à caler quand la caméra diffusera de nouveau
        "zone": [(0.00, 0.45), (1.00, 0.45), (1.00, 0.70), (0.00, 0.70)],
        "taille_min": 4, "taille_max": 40,
    },
]


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


# --------------------------------------------------------------------------- images
def _decoder(octets):
    img = cv2.imdecode(np.frombuffer(octets, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError("image illisible")
    return img


def images_jpeg(cam):
    """Plusieurs téléchargements de la photo, espacés (elle se met à jour toute seule)."""
    vues, derniers = [], None
    for i in range(NB_JPEG):
        r = requests.get(cam["url"], params={"t": int(time.time())}, headers=UA, timeout=20)
        r.raise_for_status()
        if r.content != derniers:  # ignore une photo pas encore rafraîchie
            vues.append(_decoder(r.content))
            derniers = r.content
        if i < NB_JPEG - 1:
            time.sleep(ECART_JPEG_S)
    return vues


def images_flux(url_flux):
    """Quelques images d'un flux vidéo (HLS) via ffmpeg."""
    sortie = Path("/tmp/flux_%03d.jpg")
    for f in Path("/tmp").glob("flux_*.jpg"):
        f.unlink()
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", url_flux,
                    "-vf", f"fps=1/{ECART_S}", "-frames:v", str(NB_IMAGES), "-q:v", "2",
                    str(sortie)], timeout=ECART_S * NB_IMAGES + 60, check=True)
    vues = [cv2.imread(str(f)) for f in sorted(Path("/tmp").glob("flux_*.jpg"))]
    vues = [v for v in vues if v is not None]
    if not vues:
        raise RuntimeError("aucune image du flux")
    return vues


def images_youtube(cam):
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "-g", "-f", "best", "--no-warnings",
                        cam["url"]], capture_output=True, text=True, timeout=90)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError("YouTube : " + (r.stderr.strip().splitlines() or ["?"])[-1][:160])
    return images_flux(r.stdout.strip().splitlines()[0])


def images_ipcamlive(cam):
    r = requests.get("https://www.ipcamlive.com/ajax/getcamerastreamstate.php",
                     params={"cameraalias": cam["alias"]}, headers=UA, timeout=20)
    d = r.json()["details"]
    if d.get("streamavailable") != "1" or not d.get("streamid"):
        raise RuntimeError("caméra hors ligne")
    url = f"{d['address']}streams/{d['streamid']}/snapshot.jpg"
    vues = []
    for i in range(NB_IMAGES):
        s = requests.get(url, headers=UA, timeout=20)
        s.raise_for_status()
        vues.append(_decoder(s.content))
        if i < NB_IMAGES - 1:
            time.sleep(ECART_S)
    return vues


SOURCES = {"jpeg": images_jpeg, "youtube": images_youtube, "ipcamlive": images_ipcamlive}


# --------------------------------------------------------------------------- détection
def normaliser(img):
    """Ramène l'image à 1920 px de large pour que les tailles soient comparables."""
    h, w = img.shape[:2]
    if w != 1920:
        img = cv2.resize(img, (1920, int(h * 1920 / w)), interpolation=cv2.INTER_AREA)
    return img


def masque_zone(cam, img):
    h, w = img.shape[:2]
    pts = np.array([(x * w, y * h) for x, y in cam["zone"]], np.int32)
    m = np.zeros((h, w), np.uint8)
    cv2.fillPoly(m, [pts], 255)
    return m > 0, pts


def voiles_colorees(img, masque):
    """Centres des taches très colorées (voiles de planche, ailes de wing, kites) dans
    et juste au-dessus de la zone d'eau."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    zone = cv2.dilate(masque.astype(np.uint8), np.ones((61, 9), np.uint8)) > 0  # + 30 px au-dessus
    teinte = hsv[..., 0]
    pas_mer = (teinte < 80) | (teinte > 115)        # on écarte les bleus/verts de l'eau
    c = ((hsv[..., 1] > 140) & (hsv[..., 2] > 80) & pas_mer & zone).astype(np.uint8)
    c = cv2.morphologyEx(c, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    n, _, st, cen = cv2.connectedComponentsWithStats(c)
    return [tuple(cen[k]) for k in range(1, n) if st[k, 4] >= 12]


def silhouettes(cam, img, masque):
    """Taches très sombres et compactes dans l'eau = personnes en combinaison."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    eau = g[masque]
    med = float(np.median(eau[::5]))
    if med < LUMIERE_MIN:
        return None, med  # trop sombre
    b = ((g < med * 0.2) & masque).astype(np.uint8)
    b = cv2.dilate(b, np.ones((3, 3), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(b)
    voiles = voiles_colorees(img, masque)
    res = []
    for k in range(1, n):
        x, y, w, h, a = map(int, st[k])
        if not (cam["taille_min"] <= h <= cam["taille_max"]):
            continue
        if w > 3 * h or a < 6:      # creux de vague allongé, poussière
            continue
        if int(g[y:y + h, x:x + w].min()) > med * 0.1:
            continue                # pas assez noir : ombre dans l'écume, pas une combinaison
        cx, cy = x + w / 2, y + h / 2
        if any(abs(cx - vx) <= 4 * max(h, 6) and -2 * h <= cy - vy <= 8 * max(h, 6)
               for vx, vy in voiles):
            continue                # voile / aile / kite juste au-dessus : wing, planche, kite
        res.append((cx, cy, w, h))
    return res, med


def analyser(cam):
    vues = [normaliser(v) for v in SOURCES[cam["type"]](cam)]
    masque, poly = masque_zone(cam, vues[-1])
    listes, lum = [], 0
    for v in vues:
        s, lum = silhouettes(cam, v, masque)
        if s is None:
            return {"cam": cam["nom"], "nuit": True, "nombre": 0, "lumiere": lum}
        listes.append(s)
    # Ne garder que les silhouettes quasi immobiles (surfeurs qui attendent au pic) :
    # un wingfoiler ou un kite file à toute vitesse et n'est jamais au même endroit 4 s plus tard.
    fixes = [immobiles(listes, i) for i in range(len(listes))]
    comptes = sorted(len(L) for L in fixes)
    n = comptes[len(comptes) // 2]
    i = min(range(len(fixes)), key=lambda k: abs(len(fixes[k]) - n))
    return {"cam": cam["nom"], "nuit": False, "nombre": n, "lumiere": round(lum),
            "image": annoter(vues[i], poly, fixes[i], cam["nom"])}


def immobiles(listes, i, rayon=RAYON_IMMOBILE):
    """Silhouettes de l'image i qu'on retrouve au même endroit sur une image voisine."""
    if len(listes) == 1:
        return listes[0]
    voisines = [listes[j] for j in (i - 1, i + 1) if 0 <= j < len(listes)]
    return [(x, y, w, h) for x, y, w, h in listes[i]
            if any(abs(x - x2) <= rayon and abs(y - y2) <= rayon / 2
                   for L in voisines for x2, y2, _, _ in L)]


def annoter(img, poly, pers, nom):
    out = img.copy()
    cv2.polylines(out, [poly], True, (0, 220, 255), 2)
    for x, y, w, h in pers:
        cv2.circle(out, (int(x), int(y)), int(max(14, h * 1.4)), (60, 60, 255), 3)
    x0, y0, x1, y1 = cv2.boundingRect(poly)
    marge = 80
    crop = out[max(0, y0 - marge):y0 + y1 + marge, max(0, x0):x0 + x1]
    texte = f"{len(pers)} a l'eau - {datetime.now().strftime('%d/%m %H:%M')} - {nom}"
    texte = texte.replace("a l'eau", "surfeur(s)")
    cv2.putText(crop, texte, (12, 36), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 5)
    cv2.putText(crop, texte, (12, 36), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
    ok, jpg = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return jpg.tobytes()


# --------------------------------------------------------------------------- créneau
def soleil(lat, lon, jour):
    """Lever et coucher du soleil (formules NOAA), en UTC."""
    import math
    doy = jour.timetuple().tm_yday
    g = 2 * math.pi / 365 * (doy - 1)
    eq = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                   - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g)
            - 0.006758 * math.cos(2 * g) + 0.000907 * math.sin(2 * g)
            - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    phi = math.radians(lat)
    ha = math.degrees(math.acos(math.cos(math.radians(90.833)) / (math.cos(phi) * math.cos(decl))
                                - math.tan(phi) * math.tan(decl)))
    minuit = datetime(jour.year, jour.month, jour.day, tzinfo=timezone.utc)
    return (minuit + timedelta(minutes=720 - 4 * (lon + ha) - eq),
            minuit + timedelta(minutes=720 - 4 * (lon - ha) - eq))


def creneau(maintenant=None):
    """(True, raison) s'il faut regarder les webcams maintenant."""
    maintenant = maintenant or datetime.now(timezone.utc)
    lever, coucher = soleil(*WIMEREUX, maintenant.date())
    marge = timedelta(minutes=MARGE_SOLEIL_MIN)
    if not (lever + marge <= maintenant <= coucher - marge):
        return False, f"nuit (jour de {lever:%H:%M} à {coucher:%H:%M} UTC)"
    try:
        import maree_harmonique as M
        c = M.charger("boulogne-sur-mer")
        local = M._vers_local(maintenant)
        bms = [e for e in M.extrema(c, local - timedelta(hours=8), local + timedelta(hours=8))
               if e["type"] == "BM"]
        proche = min(bms, key=lambda e: abs((e["instant"] - local).total_seconds()), default=None)
        if proche and abs((proche["instant"] - local).total_seconds()) <= BASSE_MER_H * 3600:
            return False, (f"marée basse (BM {proche['instant']:%H:%M}, "
                           f"{proche['hauteur_m']:.1f} m, eau à {M.hauteur(c, local):.1f} m)")
        return True, f"jour, eau à {M.hauteur(c, local):.1f} m"
    except Exception as e:  # sans marée calculable, on regarde quand même
        return True, f"jour (marée inconnue : {e})"


# --------------------------------------------------------------------------- notification
def notifier(sujet, titre, message, image):
    url = f"https://ntfy.sh/{quote(sujet)}"
    params = {"title": titre, "message": message, "tags": "surfer,ocean",
              "click": "https://www.youtube.com/channel/UCGwz0lO8Mp9ZvmGZOQmX7nQ/live",
              "filename": "wimereux.jpg"}
    r = requests.put(url, params=params, data=image, timeout=30)
    r.raise_for_status()


def charger_etat():
    try:
        return json.loads(ETAT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"nombre": 0, "derniere_notif": None, "dernier_nombre_notifie": 0}


def main():
    import cv2  # noqa: F401  (vérifie que les outils sont là)
    sujet = os.environ.get("NTFY_TOPIC", "").strip()
    etat = charger_etat()
    DERNIERES.mkdir(exist_ok=True)

    resultats = []
    for cam in WEBCAMS:
        try:
            r = analyser(cam)
            log(f"{cam['nom']} : {'nuit' if r['nuit'] else str(r['nombre']) + ' surfeur(s)'}"
                f" (lumière {r['lumiere']})")
            resultats.append(r)
            if r.get("image"):
                nom = cam["type"] + ".jpg"
                (DERNIERES / nom).write_bytes(r["image"])
        except Exception as e:  # une webcam en panne ne bloque pas les autres
            log(f"{cam['nom']} : indisponible ({e})")

    utiles = [r for r in resultats if not r["nuit"]]
    if not utiles:
        log("Aucune webcam exploitable (nuit ou pannes).")
        etat.update(nombre=0, maj=datetime.now(timezone.utc).isoformat(timespec="minutes"))
        ETAT.write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")
        return

    meilleur = max(utiles, key=lambda r: r["nombre"])
    n = meilleur["nombre"]
    maintenant = datetime.now(timezone.utc)
    derniere = etat.get("derniere_notif")
    attente_ok = (derniere is None or
                  (maintenant - datetime.fromisoformat(derniere)).total_seconds() >= PAUSE_MIN * 60)
    arrivee = n >= SEUIL and etat.get("nombre", 0) < SEUIL
    hausse = n >= etat.get("dernier_nombre_notifie", 0) + HAUSSE

    if n >= SEUIL and attente_ok and (arrivee or hausse):
        titre = f"{n} surfeur{'s' if n > 1 else ''} à l'eau à Wimereux"
        detail = " · ".join(f"{r['cam'].split('(')[-1].rstrip(')')} : {r['nombre']}"
                            for r in utiles)
        if sujet:
            notifier(sujet, titre, detail, meilleur["image"])
            log("Notification envoyée :", titre)
        else:
            log("(pas de NTFY_TOPIC : notification non envoyée)", titre)
        etat["derniere_notif"] = maintenant.isoformat(timespec="minutes")
        etat["dernier_nombre_notifie"] = n
    if n < SEUIL:
        etat["dernier_nombre_notifie"] = 0

    etat.update(nombre=n, maj=maintenant.isoformat(timespec="minutes"),
                detail={r["cam"]: r["nombre"] for r in utiles})
    ETAT.write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    if "--creneau" in sys.argv:
        ok, raison = creneau()
        print(("Regarder : " if ok else "Pas maintenant : ") + raison)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"regarder={'oui' if ok else 'non'}\n")
        sys.exit(0)
    main()
