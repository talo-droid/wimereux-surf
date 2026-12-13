#!/usr/bin/env python3
"""
webcam_youtube.py — Surveille le direct YouTube de la webcam du CNW (Wimereux).

Le club relance régulièrement son direct, et YouTube lui donne alors une nouvelle
adresse : l'ancien lien affiche « diffusion terminée ». L'adresse « /live » de la
chaîne, elle, pointe toujours sur le direct en cours. Ce script la consulte, retient
l'identifiant de la vidéo dans webcam_youtube.json et prévient par ntfy :
  - quand le direct change d'adresse (avec le nouveau lien) ;
  - quand il n'y a plus de direct (une seule fois), puis quand il revient.

Sans dépendance : uniquement la bibliothèque standard.
"""

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

CHAINE = "UCGwz0lO8Mp9ZvmGZOQmX7nQ"   # Webcam Club Nautique Wimereux
LIVE = f"https://www.youtube.com/channel/{CHAINE}/live"
ETAT = Path(__file__).parent / "webcam_youtube.json"
ENTETES = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "fr-FR,fr;q=0.9",
    "Cookie": "SOCS=CAI; CONSENT=YES+cb",   # évite la page de consentement européenne
}


def direct_en_cours():
    """Identifiant de la vidéo en direct, ou None s'il n'y a pas de direct."""
    req = urllib.request.Request(LIVE, headers=ENTETES)
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8", "replace")
        finale = r.geturl()
    if "consent." in finale:
        raise RuntimeError("page de consentement YouTube")
    canon = re.search(r'<link rel="canonical" href="([^"]+)"', page)
    m = re.search(r"watch\?v=([\w-]{11})", canon.group(1)) if canon else None
    if not m:
        return None                     # la page de la chaîne : aucun direct
    en_direct = '"isLiveNow":true' in page or '"isLive":true' in page
    return m.group(1) if en_direct else None


def notifier(titre, message, lien):
    sujet = os.environ.get("NTFY_TOPIC", "").strip()
    if not sujet:
        print("(pas de NTFY_TOPIC)", titre, message)
        return
    params = urllib.parse.urlencode({"title": titre, "tags": "video_camera",
                                     "click": lien, "priority": "low"})
    url = f"https://ntfy.sh/{urllib.parse.quote(sujet)}?{params}"
    req = urllib.request.Request(url, data=message.encode("utf-8"), method="POST")
    urllib.request.urlopen(req, timeout=30).read()


def main():
    try:
        etat = json.loads(ETAT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        etat = {"video": None}
    try:
        vid = direct_en_cours()
    except Exception as e:  # YouTube injoignable ou bloquant : on ne conclut rien
        print(f"Vérification impossible : {e}")
        return 0

    avant = etat.get("video")
    maintenant = datetime.now(timezone.utc).isoformat(timespec="minutes")
    print(f"Direct actuel : {vid or 'aucun'} (avant : {avant or 'aucun'})")
    if vid == avant:
        if etat.pop("absences", None):
            ETAT.write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    if vid is None and avant and etat.get("absences", 0) < 1:
        # un seul contrôle sans direct peut être un raté : on attend le suivant pour conclure
        etat["absences"] = etat.get("absences", 0) + 1
        ETAT.write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    etat.pop("absences", None)

    lien = f"https://www.youtube.com/watch?v={vid}" if vid else LIVE
    if vid and avant:
        notifier("Webcam CNW : nouveau lien", f"Le direct a changé d'adresse : {lien}", lien)
    elif vid:
        notifier("Webcam CNW de retour", f"Le direct est revenu : {lien}", lien)
    else:
        notifier("Webcam CNW hors ligne", "Plus de direct sur la chaîne du CNW pour l'instant.",
                 LIVE)
    etat.update(video=vid, lien=lien, depuis=maintenant)
    if avant:
        etat.setdefault("historique", []).append({"video": avant, "jusqu_a": maintenant})
        etat["historique"] = etat["historique"][-20:]
    ETAT.write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
