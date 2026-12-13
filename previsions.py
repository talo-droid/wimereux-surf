#!/usr/bin/env python3
"""
previsions.py — Notation des sessions de surf à Wimereux et à Calais.

Trois notes sur 5 (houle, marée, vent) plus une note globale, enrichies par
quatre apports de la littérature sur les plages macrotidales à barres et
bâches, dont fait partie la Côte d'Opale :

  - Nombre d'Iribarren (Battjes 1974) : type de déferlement, à partir de la
    cambrure et de la pente locale, laquelle varie avec le niveau de marée.
  - Vitesse de translation de la marée : sur une plage large de plusieurs
    centaines de mètres, la zone de déferlement se déplace vite à mi-marée et
    stationne près des étales. Elle dépend du marnage, donc du coefficient.
  - Amplitude de marée relative RTR = marnage / Hb (Masselink & Short 1993) :
    au-delà de ~8, la plage devient dominée par la marée plutôt que par les
    vagues, et la zone de surf se définit mal.
  - Fetch limité du détroit (croissance JONSWAP) : la période maximale que le
    vent local peut produire dans sa direction. Si la mer observée n'excède
    pas cette limite, il n'y a pas de houle venue d'ailleurs, juste du clapot.

Le courant de marée est calculé et affiché à part, en bonus, sans entrer dans
la note : son effet sur la qualité reste une hypothèse à valider par le journal.

Les deux spots ne se ressemblent pas : Wimereux regarde l'ouest-nord-ouest et
marche sur la houle d'ouest-sud-ouest une heure après la pleine mer ; Calais
regarde le nord, marche sur la houle de nord et au montant avant la pleine
mer. Chacun a donc sa bouée, sa fenêtre de direction, son optimum de marée,
ses secteurs de vent et sa table de fetch — tout est dans SPOTS ci-dessous.

Sources : Météo-France MFWAM-FR (houle à courte échéance, voir mfwam.py),
Open-Meteo (houle au-delà, vent, courant), api-maree.fr (marée, clé requise
dans API_MAREE_KEY).

Usage :
    python previsions.py                          # les deux spots, console
    python previsions.py --spot calais            # un seul
    python previsions.py --json docs/data.json    # export pour la page web
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import urllib.parse
import urllib.request
from bisect import bisect_left
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    _ZONE = ZoneInfo("Europe/Paris")
except Exception:          # tzdata absent : on retombe sur l'horloge système
    _ZONE = None


def maintenant():
    """
    Heure locale française, quel que soit le fuseau de la machine. Les
    serveurs GitHub tournent en temps universel : sans ça, l'horodatage
    publié serait en retard d'une à deux heures selon la saison.
    """
    return datetime.now(_ZONE) if _ZONE else datetime.now()

# ==========================================================================
# CONFIGURATION DES SPOTS
# ==========================================================================
#
# Chaque spot a sa propre bouée de référence, sa fenêtre de houle, son
# optimum de marée, son orientation et son barème. Wimereux regarde
# l'ouest-nord-ouest et marche sur la houle d'ouest-sud-ouest ; Calais regarde
# le nord et marche sur la houle de nord, au montant avant la pleine mer.

SPOTS = {
    "wimereux": {
        "nom": "Wimereux",
        # Bouée CEFAS HASTINGSWN. Vérifie la position exacte en haut de la
        # page WaveNet ("The wave conditions at ...").
        "bouee": "Hastings",
        "point_houle": (50.80, 0.65),
        # MFWAM-FR (2,5 km) dessine la côte : on le lit juste devant le spot,
        # à 2-3 km du bord. Au point de Hastings, en pleine Manche, un clapot
        # d'est que la côte arrête à Wimereux fausserait la direction.
        "point_houle_fr": (50.775, 1.565),
        "point_spot": (50.7683, 1.6086),
        # Vent pris un peu au large : une maille de 1,5 à 2 km posée sur le
        # trait de côte mélange terre et mer, et la rugosité du sol freine le
        # vent calculé à 10 m. À vérifier : le point doit tomber en mer.
        "point_vent": (50.7700, 1.5800),
        "point_courant": (50.79, 1.55),
        "site_maree": os.environ.get("SITE_MAREE_WIMEREUX", "boulogne-sur-mer"),
        # Fenêtre de direction de houle. Au-delà, la note décroît sur
        # "marge_direction" degrés au lieu de tomber d'un coup à zéro.
        "direction_houle": (200.0, 270.0),
        "marge_direction": 15.0,
        # Houle de plein sud : moins bien orientée, mais ça marche quand elle
        # est assez grosse. Entre 200° et 180°, le facteur glisse de 1 à 0,6,
        # puis la marge habituelle l'amène à zéro (vers 165°). La hauteur
        # fait le reste : une bonne houle sud garde une vraie note.
        "palier_sud": (180.0, 0.6),
        # Optimum de marée, en heures par rapport à la pleine mer.
        # Positif = après la PM.
        "pic_maree_h": 1.0,
        # Axe de vent idéal pour le SURF, issu de ton expérience : le vent de
        # sud y est bon. C'est le centre de l'ancien secteur favorable.
        "axe_offshore_surf": 167.0,
        # Direction vers laquelle la plage regarde, c'est-à-dire vers le large.
        # Sert à la WING, où compte la géométrie réelle : un vent qui vient de
        # la direction opposée pousse vers le large. Estimation à vérifier.
        "face_plage": 285.0,
        # Temps pour être à l'eau depuis chez toi, en minutes.
        "trajet_min": 0,
        # Barème de houle propre au spot.
        "seuils_houle": {
            "h_nulle": 0.50, "h_min": 0.70, "h_pleine": 1.00,
            "t_min": 5.5, "t_pleine": 7.5,
            "xi_mou": 0.15, "xi_franc": 0.32,
        },
        "pente_haute": 0.035,
        "pente_basse": 0.010,
        # Au-dessus de ce niveau d'eau (hauteur de marée, même référence que
        # les tables de Boulogne), la plage est couverte : la mer bat la digue
        # et le ressac brouille les vagues. Souvent pas surfable, sauf si la
        # houle est assez grosse pour casser plus au large. La note surf est
        # multipliée par un facteur qui descend de 1 à "plancher" sur
        # "transition_m" mètres au-dessus du seuil ; le plancher remonte avec
        # la houle, de "plancher_petit" (h ≤ h_petite) à "plancher_gros"
        # (h ≥ h_grosse). Seuil d'expérience, valeurs de houle à valider au journal.
        "digue": {
            "seuil_m": 7.50, "transition_m": 0.40,
            "plancher_petit": 0.25, "plancher_gros": 0.85,
            "h_petite": 1.0, "h_grosse": 1.8,
        },
        # Liens affichés en haut de la page, pour vérifier la prévision
        # contre la mesure et contre l'œil.
        "liens": {
            "bouee": "https://wavenet.cefas.co.uk/details/HASTINGSWN/INT",
            "webcam": "https://www.youtube.com/channel/UCGwz0lO8Mp9ZvmGZOQmX7nQ/live",
            "previsions": "https://www.windguru.cz/48354",
        },
    },
    "calais": {
        "nom": "Calais",
        # Bateau-feu Sandettie, au nord-est du détroit. Position approximative,
        # à vérifier sur la fiche de la station.
        "bouee": "Sandettie",
        "point_houle": (51.15, 1.79),
        "point_houle_fr": (50.990, 1.835),
        "point_spot": (50.9700, 1.8500),
        "point_vent": (50.9850, 1.8400),
        "point_courant": (51.00, 1.83),
        "site_maree": os.environ.get("SITE_MAREE_CALAIS", "calais"),
        # La plage regarde le nord : fenêtre à cheval sur 0°, du nord-ouest
        # au nord-est.
        "direction_houle": (300.0, 60.0),
        "marge_direction": 15.0,
        # Marche au montant, avant la pleine mer.
        "pic_maree_h": -1.5,
        "axe_offshore_surf": 180.0,
        "face_plage": 350.0,
        "trajet_min": 35,
        # La houle de nord en mer du Nord est courte par nature : avec les
        # seuils de Wimereux, Calais serait sous-noté par construction.
        # Période décalée d'une seconde, point de départ à valider au journal.
        "seuils_houle": {
            "h_nulle": 0.50, "h_min": 0.70, "h_pleine": 1.00,
            "t_min": 4.5, "t_pleine": 6.5,
            "xi_mou": 0.15, "xi_franc": 0.32,
        },
        "pente_haute": 0.035,
        "pente_basse": 0.010,
        "liens": {
            # Bouée houlographe de Goodwin Sands, de l'autre côté du détroit :
            # le bateau-feu de Sandettie sous-estime la mer courte.
            "bouee": "https://wavenet.cefas.co.uk/details/218/EXT",
            "webcam": "https://www.vision-environnement.com/it/webcam/francia/"
                      "hauts-de-france/1241-sangatte/",
            "previsions": "https://www.windguru.cz/48349",
        },
    },
}

FUSEAU = "Europe/Paris"
CLE_MAREE = os.environ.get("API_MAREE_KEY", "")

# --- Houle ----------------------------------------------------------------
# Le barème lui-même est dans SPOTS["…"]["seuils_houle"].
CALIBRATION_HOULE = 1.0

# --- Vitesse de translation de la marée, en mètres par minute ------------
TRANSLATION_LENTE = 0.6
TRANSLATION_RAPIDE = 2.2

# --- Amplitude de marée relative (RTR) : affichée, n'entre plus dans la note.
# Elle dépend du coefficient, comme la vitesse de translation : la garder
# dans la note pénalisait deux fois la même cause.

# --- Vent -----------------------------------------------------------------

# Modèles de vent à haute résolution, du préféré au moins préféré. Les deux
# ne couvrent qu'environ deux jours ; au-delà, on relaie sur les suivants.
#   AROME HD : Météo-France, ~1,5 km, jusqu'à ~42 h
#   UKV      : Met Office, ~2 km, jusqu'à ~48 h, très bon sur la Manche
# Le Met Office fait tourner l'UKV jusqu'à 120 h, mais Open-Meteo n'en
# redistribue que 48. Au-delà, on relaie par le global du Met Office : même
# physique que l'UKV, donc une prévision cohérente de bout en bout.
MODELES_VENT = ["meteofrance_arome_france_hd", "ukmo_uk_deterministic_2km"]
MODELES_VENT_RELAIS = ["ukmo_global_deterministic_10km",
                       "meteofrance_arpege_europe", "best_match"]
NOMS_MODELES = {
    "meteofrance_arome_france_hd": "AROME HD",
    "ukmo_uk_deterministic_2km": "UKV",
    "ukmo_global_deterministic_10km": "UKMO Global",
    "meteofrance_arpege_europe": "ARPEGE",
    "best_match": "Open-Meteo",
}
# "moyenne" : moyenne d'AROME HD et d'UKV quand les deux existent — deux
#             modèles fins indépendants font en général mieux qu'un seul ;
# "arome"   : AROME HD d'abord, UKV en secours ;
# "ukv"     : l'inverse.
MODE_VENT = os.environ.get("MODE_VENT", "moyenne")
# Écart entre AROME et UKV au-delà duquel on signale une prévision incertaine.
ECART_VENT_ALERTE_KT = 5.0

# --- Courant (bonus, hors note) ------------------------------------------
COURANT_SEUIL_KT = 0.4
COURANT_OPPOSE_DEFAVORABLE = True

# --- Orage ----------------------------------------------------------------
CODES_ORAGE = {95, 96, 99}
CAPE_FAIBLE, CAPE_MODEREE, CAPE_FORTE = 150.0, 400.0, 1000.0
LI_MODERE, LI_FORT = -2.0, -4.0
HALO_ORAGE_H = 2
NIVEAUX_ORAGE = ["nul", "faible", "modéré", "élevé"]
ORAGE_VETO = "élevé"
ORAGE_PLAFOND_NOTE = 2.5

# --- Notes globales : moyennes géométriques --------------------------------
# Un critère très mauvais tire fortement la note vers le bas, et un zéro
# donne zéro. Ce principe remplace les anciens plafonds et vétos de confort.
POIDS_SURF = {"houle": 0.50, "vent": 0.30, "maree": 0.20}
# Petits jours. Sous ~0,7 m, la houle seule ne dit plus grand-chose : c'est la
# propreté du plan d'eau qui décide si ça vaut le coup d'œil. Le vent pèse
# donc davantage, et la houle reçoit un plancher modeste au lieu de zéro.
POIDS_SURF_PETIT = {"houle": 0.40, "vent": 0.45, "maree": 0.15}
# Les poids passent progressivement de l'un à l'autre entre ces hauteurs.
HAUTEUR_PETIT_JOUR = (0.45, 0.70)
# Plancher de la note de houle pour une petite mer : rien sous 0,30 m, 1 à
# 0,45 m, 1,6 à 0,70 m. Assez pour qu'un petit jour glassy ressorte à 2 ou
# 2,5, pas assez pour déclencher une alerte réglée à 3.
PETITE_HOULE = [(0.30, 0.0), (0.45, 1.0), (0.60, 1.4), (0.70, 1.6)]
POIDS_MAREE = {"position": 0.6, "stabilite": 0.4}
# Pour la wing, la force du vent n'entre pas dans la moyenne : elle la
# multiplie. Sous-toilé ou débordé, le reste ne compte plus.
POIDS_WING = {"rafales": 0.33, "maree": 0.42, "mer": 0.25}

# --- Planches de surf ------------------------------------------------------
# Ton quiver. "possedee" à False tant que la planche n'est pas achetée :
# elle reste proposée, marquée d'un astérisque sur la page. Le jour où tu
# l'as, passe-la à True.
PLANCHES = [
    {"nom": "5'6", "litres": 32.7, "possedee": True},
    {"nom": "5'9", "litres": 37.3, "possedee": False},
    {"nom": "6'1", "litres": 46.5, "possedee": True},
]
# Volume idéal selon la hauteur de houle : plus la mer est petite, plus il
# faut de flottaison pour ramer et partir tôt. Point de départ, à recaler
# avec la colonne « planche » du journal.
VOLUME_SELON_HAUTEUR = [(0.4, 47.0), (0.6, 44.0), (0.75, 38.0), (0.9, 35.0),
                        (1.1, 33.0), (2.0, 32.0)]
# Supplément quand la période est courte : une mer molle pousse peu, il faut
# du volume en plus pour garder de la vitesse.
SUPPLEMENT_MER_MOLLE = [(4.5, 4.0), (6.0, 2.0), (7.0, 0.0)]

# --- Équipement néoprène ---------------------------------------------------
# On part de la température de l'eau, puis on la « refroidit » quand l'air
# ressenti est plus froid que l'eau et quand le vent souffle : c'est hors de
# l'eau, en attendant les séries ou en wing, qu'on a froid.
#   malus air  : 0,25 °C par degré d'écart eau − air ressenti, 3 °C au plus
#   malus vent : 0,1 °C par nœud au-delà de 12 nœuds, 2 °C au plus
# Chaque liste donne (seuil de température effective, équipement), du plus
# chaud au plus froid : on retient la première ligne dont le seuil est atteint.
COMBINAISONS = [(21, "shorty 2 mm"), (16, "3/2"), (13, "4/3"), (10, "5/4"), (-99, "6/5")]
CHAUSSONS = [(13, None), (10, "3 mm"), (7, "5 mm"), (-99, "7 mm")]
GANTS = [(11, None), (8, "3 mm"), (-99, "5 mm")]
SEUIL_CAGOULE = 9.0

# --- Bouée d'Ambleteuse (Géodunes) -----------------------------------------
# Bouée Sofar Spotter mouillée au large d'Ambleteuse, à quelques kilomètres au
# nord de Wimereux. Ses mesures servent à afficher les conditions du moment et
# à constituer, calcul après calcul, un historique « prévu contre mesuré ».
BOUEE_AMBLETEUSE = "https://www.geodunes.fr/wp-json/geodunes/v1/sofar/bouee1/latest"
PERIODE_MAX_BOUEE_S = 20     # au-delà, mesure parasite de la bouée

# Hastings WaveNet en direct, relais de la bouée d'Ambleteuse. Par houle de
# sud-ouest, Ambleteuse mesure à peu près la même hauteur que Hastings
# (×0,9 à ×1,2 sur les premières semaines communes) : quand Ambleteuse est
# muette ou parasitée, Hastings donne une mesure de remplacement.
HASTINGS_DIRECT = "https://wavenet-api.cefas.co.uk/api/Map/Current"
PAGE_HASTINGS = "https://wavenet.cefas.co.uk/details/HASTINGSWN/INT"
SECTEUR_RELAIS_HASTINGS = (195.0, 285.0)
FACTEUR_HASTINGS_WIMEREUX = 1.0
OBSERVATIONS_HASTINGS = Path(__file__).parent / "observations" / "hastings.csv"
PAGE_BOUEE_AMBLETEUSE = ("https://www.geodunes.fr/"
                         "acces-aux-donnees-temps-reel-de-la-bouee-dambleteuse-62/")
OBSERVATIONS = Path(__file__).parent / "observations" / "ambleteuse.csv"

# --- Session ---------------------------------------------------------------
# On surfe des sessions, pas des heures : la note de session est la moyenne
# de deux heures consécutives de jour.
DUREE_SESSION_H = 2

G = 9.81

JOURS_FR = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS_FR = ["janv.", "févr.", "mars", "avril", "mai", "juin",
           "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def date_fr(d) -> str:
    return f"{JOURS_FR[d.weekday()]} {d.day} {MOIS_FR[d.month - 1]}"


# ==========================================================================
# GRANDEURS PHYSIQUES
# ==========================================================================

def energie_houle(hauteur_m, periode_s) -> float:
    """
    Flux d'énergie, en kW/m de crête — le "kJ" des sites de surf, un kW/m
    valant un kJ par seconde et par mètre.  P = rho g² / (64 pi) Hs² T.
    La puissance croît avec le carré de la hauteur mais seulement
    linéairement avec la période.
    """
    if not hauteur_m or not periode_s:
        return 0.0
    return round(0.49 * hauteur_m ** 2 * periode_s, 1)


def pente_locale(sp, fraction_maree: float) -> float:
    """
    Pente de l'estran au niveau d'eau courant. fraction_maree vaut 0 à basse
    mer et 1 à pleine mer. Sur une plage à barres et bâches, la pente augmente
    vers le haut de plage : c'est pourquoi le déferlement change de nature au
    cours de la marée, à houle constante.
    """
    f = max(0.0, min(1.0, fraction_maree))
    return sp["pente_basse"] + (sp["pente_haute"] - sp["pente_basse"]) * f


def iribarren(hauteur_m, periode_s, pente) -> float:
    """
    Nombre d'Iribarren (surf similarity parameter), xi = pente / sqrt(H/L0)
    avec L0 = g T² / 2pi la longueur d'onde en eau profonde.
    Bas = déferlement glissant et mou ; haut = plongeant et franc.
    """
    if not hauteur_m or not periode_s or hauteur_m <= 0:
        return 0.0
    L0 = G * periode_s ** 2 / (2 * math.pi)
    cambrure = hauteur_m / L0
    if cambrure <= 0:
        return 0.0
    return round(pente / math.sqrt(cambrure), 3)


# ==========================================================================
# NOTATION
# ==========================================================================

# ---------- Outils ----------

def _interp(x, points):
    """Interpolation linéaire par morceaux sur une liste de (x, y) triée."""
    if x is None:
        return None
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def _borne(x, bas=0.0, haut=1.0):
    return max(bas, min(haut, x))


def _ecart_angle(a, b) -> float:
    """Écart entre deux directions, entre 0 et 180°."""
    return abs((a - b + 180) % 360 - 180)


def _dans_secteur(direction, debut, fin) -> bool:
    direction, debut, fin = direction % 360, debut % 360, fin % 360
    if debut <= fin:
        return debut <= direction <= fin
    return direction >= debut or direction <= fin


def moyenne_geometrique(notes: dict, poids: dict) -> float:
    """
    Moyenne géométrique pondérée de notes sur 5. Contrairement à la moyenne
    arithmétique, un critère mauvais n'est pas compensé par les autres : la
    qualité d'une session est limitée par son facteur le plus faible.
    """
    total = sum(poids.values())
    log = 0.0
    for cle, w in poids.items():
        n = notes[cle]
        if n is None or n <= 0:
            return 0.0
        log += (w / total) * math.log(n / 5.0)
    return round(5.0 * math.exp(log), 2)


# ---------- Surf : houle ----------

def facteur_direction(sp, direction_deg) -> float:
    """1 dans la fenêtre, puis décroissance linéaire sur la marge."""
    if direction_deg is None:
        return 0.0
    debut, fin = sp["direction_houle"]
    if _dans_secteur(direction_deg, debut, fin):
        return 1.0
    palier = sp.get("palier_sud")
    if palier:
        bord, f_bord = palier
        if _dans_secteur(direction_deg, bord, debut):
            # Entre le bord du palier et le début de la fenêtre.
            frac = _ecart_angle(direction_deg, debut) / max(_ecart_angle(bord, debut), 1e-6)
            return round(1 - frac * (1 - f_bord), 3)
        d_bord = _ecart_angle(direction_deg, bord)
        d_fin = _ecart_angle(direction_deg, fin)
        if d_bord <= d_fin:
            return round(_borne(f_bord * (1 - d_bord / sp["marge_direction"])), 3)
        return round(_borne(1 - d_fin / sp["marge_direction"]), 3)
    d = min(_ecart_angle(direction_deg, debut), _ecart_angle(direction_deg, fin))
    return round(_borne(1 - d / sp["marge_direction"]), 3)


def part_houle_longue(hauteur_m, houle_longue_m):
    """
    Part de l'énergie portée par la houle longue, entre 0 et 1. L'énergie
    variant comme le carré de la hauteur, on compare des carrés. Mesurée au
    même point que la mer totale, contrairement à l'ancien test de fetch qui
    mélangeait la mer de Hastings et le vent de Wimereux.
    """
    if not hauteur_m or houle_longue_m is None:
        return None
    return round(_borne((houle_longue_m / hauteur_m) ** 2), 2)


def score_houle(sp, hauteur_m, tpeak_s, direction_deg, xi=None, part_houle=None):
    """
    Barème continu, sans marche :
      - hauteur : jusqu'à 3 points entre h_min et h_pleine ;
      - période : jusqu'à 2 points entre t_min et t_pleine ;
      - déferlement (Iribarren) : de -0,5 à +0,5 ;
      - part de houle longue : de -0,5 à +0,5 ;
    le tout atténué sous h_min, et multiplié par le facteur de direction.
    """
    if hauteur_m is None or tpeak_s is None:
        return 0.0
    s = sp["seuils_houle"]
    f_dir = facteur_direction(sp, direction_deg)
    hs = hauteur_m * CALIBRATION_HOULE
    if f_dir == 0:
        return 0.0
    # Plancher des petits jours, sans les bonus de période ni de déferlement :
    # une petite mer reste une petite mer, seul le vent la rendra jouable.
    plancher = round(_interp(hs, PETITE_HOULE) * f_dir, 2) if hs > PETITE_HOULE[0][0] else 0.0
    if hs <= s["h_nulle"]:
        return plancher

    points = (3.0 * _borne((hs - s["h_min"]) / (s["h_pleine"] - s["h_min"]))
              + 2.0 * _borne((tpeak_s - s["t_min"]) / (s["t_pleine"] - s["t_min"])))
    if xi is not None:
        points += _borne(-0.5 + (xi - s["xi_mou"]) / (s["xi_franc"] - s["xi_mou"]),
                         -0.5, 0.5)
    if part_houle is not None:
        points += _borne(-0.5 + (part_houle - 0.1) / 0.5, -0.5, 0.5)
    points = _borne(points, 0.0, 5.0)

    if hs < s["h_min"]:
        points *= (hs - s["h_nulle"]) / (s["h_min"] - s["h_nulle"])
    return max(round(points * f_dir, 2), plancher)


# ---------- Surf : vent ----------

# Note de vent selon la force, pour un vent parfaitement offshore et pour un
# vent plein onshore. Entre les deux, on passe continûment selon l'angle.
VENT_OFFSHORE = [(0, 5), (9, 5), (12, 3), (16, 3), (20, 2), (25, 1), (40, 1)]
VENT_ONSHORE = [(0, 5), (4, 5), (9, 2), (13, 1), (18, 0.5), (40, 0.5)]


def categorie_vent(sp, direction_deg: float) -> str:
    theta = _ecart_angle(direction_deg or 0, sp["axe_offshore_surf"])
    if theta < 60:
        return "offshore"
    if theta < 105:
        return "travers"
    return "onshore"


def score_vent(sp, vitesse_kt, direction_deg, rafales_kt=None) -> float:
    """
    Le vent est projeté sur l'axe de la plage : plus il est offshore, plus on
    se rapproche de la courbe offshore. Plus de secteurs aux frontières
    franches, plus de marche à 10 nœuds de rafales.
    """
    if vitesse_kt is None or direction_deg is None:
        return 1.0
    theta = math.radians(_ecart_angle(direction_deg, sp["axe_offshore_surf"]))
    poids = ((1 + math.cos(theta)) / 2) ** 2
    bas = _interp(vitesse_kt, VENT_ONSHORE)
    haut = _interp(vitesse_kt, VENT_OFFSHORE)
    note = bas + (haut - bas) * poids
    if rafales_kt is not None:
        note -= _borne((rafales_kt - vitesse_kt - 6) / 6, 0.0, 1.5)
    return round(_borne(note, 0.5, 5.0), 2)


# ---------- Surf : marée ----------

ANCRAGES_MAREE = [(-1.0, 1.0), (-0.5, 3.0), (0.5, 3.0), (1.0, 1.0)]


def score_position_maree(sp, heures_depuis_pm, duree_demi_cycle_h=6.2) -> float:
    """
    Position dans le cycle. L'optimum n'est pas au même endroit selon le
    spot : une heure APRÈS la pleine mer à Wimereux, une heure et demie
    AVANT à Calais, qui marche au montant.
    """
    if duree_demi_cycle_h <= 0:
        return 1.0
    x = _borne(heures_depuis_pm / duree_demi_cycle_h, -1.0, 1.0)
    pic = _borne(sp["pic_maree_h"] / duree_demi_cycle_h, -0.45, 0.45)
    return round(_interp(x, sorted(ANCRAGES_MAREE + [(pic, 5.0)])), 2)


# Wimereux, pleines mers au-dessus du seuil de la digue : le meilleur moment
# est quand la mer redescend sous ce seuil et rend la plage. Position notée
# en heures par rapport à ce passage, au jusant : 5 au passage, puis on perd
# un point par heure de retard. Avant le passage, la mer est encore à la digue
# et c'est le facteur de digue qui pénalise.
ANCRAGES_PASSAGE_DIGUE = [(-1.0, 4.5), (0.0, 5.0), (1.0, 4.0),
                          (2.0, 3.0), (3.0, 2.0), (4.5, 1.0)]


def passages_digue(sp, extrema, hauteurs) -> dict:
    """
    Pour chaque pleine mer au-dessus du seuil de la digue : l'instant où la
    mer redescend à ce seuil, interpolé sur les hauteurs d'eau à 30 min.
    """
    d = sp.get("digue")
    if not d or not hauteurs:
        return {}
    seuil = d["seuil_m"]
    serie = sorted(hauteurs.items())
    passages = {}
    for e in extrema:
        if e["type"] != "PM" or (e.get("hauteur_m") or 0) <= seuil:
            continue
        precedent = None
        for t, h in serie:
            if t < e["instant"]:
                continue
            if h is not None and h <= seuil:
                if precedent and precedent[1] > seuil:
                    t0, h0 = precedent
                    passages[e["instant"]] = t0 + (t - t0) * ((h0 - seuil) / (h0 - h))
                else:
                    passages[e["instant"]] = t
                break
            precedent = (t, h)
    return passages


def score_position_digue(heures_depuis_passage: float) -> float:
    return round(_interp(heures_depuis_passage, ANCRAGES_PASSAGE_DIGUE), 2)


def translation_m_min(dh_dt_m_h, pente) -> float:
    """
    Vitesse de déplacement horizontal du bord de l'eau. Sur un estran de
    plusieurs centaines de mètres, elle atteint quelques mètres par minute à
    mi-marée de vive-eau : la zone de déferlement ne stationne alors au-dessus
    d'aucune barre. Près des étales elle tend vers zéro.
    """
    if pente <= 0:
        return 0.0
    return round(abs(dh_dt_m_h) / pente / 60.0, 2)


def score_stabilite(vitesse_m_min: float) -> float:
    """5 quand la zone de surf stationne, 1 quand elle balaie le profil."""
    return round(_interp(vitesse_m_min, [(TRANSLATION_LENTE, 5.0),
                                         (TRANSLATION_RAPIDE, 1.0)]), 2)


def score_maree(position: float, stabilite: float) -> float:
    return moyenne_geometrique({"position": position, "stabilite": stabilite},
                               POIDS_MAREE)


def rapport_rtr(marnage_m, hauteur_m) -> float:
    """RTR = marnage / hauteur : affiché pour contexte, hors de la note."""
    if not marnage_m or not hauteur_m:
        return 0.0
    return round(marnage_m / hauteur_m, 1)


def appliquer_orage(note: float, orage: str) -> float:
    """
    Le seul véto restant, parce qu'il relève de la sécurité et non du
    confort : risque élevé, zéro ; risque modéré, plafond.
    """
    if orage == ORAGE_VETO:
        return 0.0
    if orage == "modéré":
        return round(min(note, ORAGE_PLAFOND_NOTE), 2)
    return note


def poids_surf(hauteur_m):
    """Poids de la note surf : ceux des petits jours sous 0,45 m, les poids
    normaux au-delà de 0,70 m, et un passage progressif entre les deux."""
    if hauteur_m is None:
        return POIDS_SURF
    bas, haut = HAUTEUR_PETIT_JOUR
    t = _borne((hauteur_m - bas) / (haut - bas))
    return {k: POIDS_SURF_PETIT[k] + (POIDS_SURF[k] - POIDS_SURF_PETIT[k]) * t
            for k in POIDS_SURF}


def note_surf(houle, maree, vent, orage="nul", hauteur_m=None) -> float:
    n = moyenne_geometrique({"houle": houle, "vent": vent, "maree": maree},
                            poids_surf(hauteur_m))
    # Près de zéro, une moyenne géométrique bondit : un dixième de point de
    # houle donnerait déjà presque 1 sur 5. Sous un point de houle, la note
    # s'efface donc proportionnellement, en bas de taille comme au bord de la
    # fenêtre de direction.
    n *= _borne(houle / 1.0)
    return appliquer_orage(round(n, 2), orage)


# ---------- Wing ----------
#
# La wing a d'autres besoins que le surf : du vent, pas trop rafaleux, de
# l'eau sur les bancs, et surtout PAS de vent qui pousse vers le large.
# Les courbes ci-dessous sont un point de départ, pour une wing moyenne.

# Ton matériel et ton gabarit. Les courbes de force en sont dérivées : si ton
# quiver change, change seulement cette ligne.
RIDEUR = {"poids_kg": 75, "ailes_m2": [4.5, 5.0, 5.5]}

# Vent idéal d'une aile : règle usuelle des fabricants, taille ≈ k × poids ÷
# vent. k vaut 1,05 pour un bon niveau ; on majore à 1,10 en intermédiaire.
K_TAILLE = 1.10


def vent_ideal(taille_m2: float) -> float:
    return K_TAILLE * RIDEUR["poids_kg"] / taille_m2


def _courbes_wing():
    """
    Courbes de force déduites du quiver. Le bas vient de la plus grande
    aile (le vent minimum pour décoller), le haut de la plus petite (le
    vent au-delà duquel tu es surtoilé). Les coefficients traduisent un
    niveau intermédiaire qui ne cherche pas les grosses conditions.
    """
    bas = vent_ideal(max(RIDEUR["ailes_m2"]))    # 15,0 nds avec une 5,5
    haut = vent_ideal(min(RIDEUR["ailes_m2"]))   # 18,3 nds avec une 4,5
    force = [(0, 0), (0.80 * bas, 0), (0.90 * bas, 2.5), (1.00 * bas, 4.3),
             (1.10 * bas, 5), (1.30 * haut, 5), (1.42 * haut, 2.5),
             (1.60 * haut, 0.5), (60, 0.2)]
    # Plafond imposé par les rafales : même avec un vent moyen correct, des
    # rafales trop fortes pour la plus petite aile rendent la session pénible.
    puissance = [(0, 5), (1.55 * haut, 5), (1.75 * haut, 2), (2.0 * haut, 0.5), (80, 0.2)]
    return force, puissance


WING_FORCE, WING_PUISSANCE = _courbes_wing()

# Rafales rapportées au vent moyen. Un vent irrégulier pèse plus lourd pour
# un intermédiaire, qui relance moins facilement dans les trous.
WING_RAFALES = [(1.0, 5), (1.2, 5), (1.3, 3.8), (1.45, 2.2), (1.65, 1), (2.0, 0.5)]
# Écart entre le vent et l'axe offshore réel de la plage : 0° = vent qui
# pousse droit vers le large. C'est un facteur de sécurité, pas de confort.
WING_DIRECTION = [(0, 0.1), (45, 0.15), (70, 0.6), (90, 1.0), (145, 1.0), (180, 0.8)]
# Niveau d'eau entre basse mer (0) et pleine mer (1) : à basse mer, les
# bancs affleurent et l'aileron touche.
WING_MAREE = [(0, 0.5), (0.25, 1.5), (0.45, 4), (0.6, 5), (1, 5)]
# Hauteur de mer : au-delà, le shorebreak complique la mise à l'eau. Réglée
# plus serrée pour qui ne cherche pas les grosses conditions.
WING_MER = [(0, 5), (1.0, 5), (1.5, 3.5), (2.0, 2), (2.5, 1), (4, 0.3)]


def aile_conseillee(vitesse_kt, rafales_kt):
    """
    Aile du quiver la mieux adaptée au vent moyen, et état de toilage :
    « sous-toilé » sous le seuil de décollage de la plus grande aile,
    « surtoilé » au-delà du confortable avec la plus petite.
    """
    if not vitesse_kt or vitesse_kt <= 0:
        return None, "sous-toilé"
    ideale = K_TAILLE * RIDEUR["poids_kg"] / vitesse_kt
    ailes = sorted(RIDEUR["ailes_m2"])
    aile = min(ailes, key=lambda a: abs(a - ideale))
    bas = vent_ideal(max(ailes))
    haut = vent_ideal(min(ailes))
    if vitesse_kt < 0.92 * bas:
        etat = "sous-toilé"
    elif vitesse_kt > 1.30 * haut or (rafales_kt or 0) > 1.55 * haut:
        etat = "surtoilé"
    else:
        etat = "bien toilé"
    return aile, etat


def facteur_direction_wing(sp, direction_deg) -> float:
    if direction_deg is None:
        return 0.0
    offshore = (sp["face_plage"] + 180) % 360
    return round(_interp(_ecart_angle(direction_deg, offshore), WING_DIRECTION), 2)


def score_wing(sp, vitesse_kt, rafales_kt, direction_deg, fraction_maree,
               hauteur_m, orage="nul"):
    """Renvoie (note, détail des sous-notes)."""
    if vitesse_kt is None:
        return 0.0, {}
    detail = {
        # La force retenue est la plus défavorable entre le vent moyen et le
        # plafond imposé par les rafales.
        "force": round(min(_interp(vitesse_kt, WING_FORCE),
                           _interp(rafales_kt or vitesse_kt, WING_PUISSANCE)), 2),
        "rafales": round(_interp((rafales_kt or vitesse_kt) / max(vitesse_kt, 1.0),
                                 WING_RAFALES), 2),
        "maree": round(_interp(fraction_maree, WING_MAREE), 2),
        "mer": round(_interp(hauteur_m or 0.0, WING_MER), 2),
        "direction": facteur_direction_wing(sp, direction_deg),
    }
    n = (moyenne_geometrique(detail, POIDS_WING)
         * detail["force"] / 5.0 * detail["direction"])
    return appliquer_orage(round(n, 2), orage), detail


# ---------- Équipement ----------

def equipement(temp_eau, temp_ressentie, vent_kt):
    """
    Épaisseur de combinaison et accessoires conseillés. Renvoie None si la
    température de l'eau manque : mieux vaut ne rien conseiller que deviner.
    """
    if temp_eau is None:
        return None
    malus_air = _borne((temp_eau - temp_ressentie) * 0.25, 0.0, 3.0) if temp_ressentie is not None else 0.0
    malus_vent = _borne(((vent_kt or 0) - 12) * 0.1, 0.0, 2.0)
    t = temp_eau - malus_air - malus_vent
    choisir = lambda table: next(v for seuil, v in table if t >= seuil)
    return {
        "temp_effective": round(t, 1),
        "combi": choisir(COMBINAISONS),
        "chaussons": choisir(CHAUSSONS),
        "gants": choisir(GANTS),
        "cagoule": t < SEUIL_CAGOULE,
    }


def texte_equipement(eq) -> str:
    """« 5/4 · chaussons 5 mm · gants 3 mm · cagoule »."""
    if not eq:
        return ""
    morceaux = [eq["combi"]]
    if eq["chaussons"]:
        morceaux.append(f"chaussons {eq['chaussons']}")
    if eq["gants"]:
        morceaux.append(f"gants {eq['gants']}")
    if eq["cagoule"]:
        morceaux.append("cagoule")
    return " · ".join(morceaux)


# ---------- Planches ----------

def planches_conseillees(hauteur_m, periode_s):
    """
    Les deux planches dont le volume approche le plus le volume idéal pour
    ces conditions, de la plus adaptée à la seconde. Les volumes se suivant,
    les deux proposées sont voisines : la paire contient donc toujours au
    moins une planche que tu possèdes.
    """
    if not hauteur_m or not periode_s:
        return []
    cible = (_interp(hauteur_m, VOLUME_SELON_HAUTEUR)
             + _interp(periode_s, SUPPLEMENT_MER_MOLLE))
    classees = sorted(PLANCHES, key=lambda pl: abs(pl["litres"] - cible))
    return [{"nom": pl["nom"], "possedee": pl["possedee"]} for pl in classees[:2]]


# ---------- Fiabilité ----------

FIABILITE_ECHEANCE = [(0, 1.0), (24, 1.0), (72, 0.75), (120, 0.55), (168, 0.45)]


def fiabilite(echeance_h, ecart_vent_kt, ecart_houle_m) -> float:
    """
    Confiance qu'on peut accorder à la note, entre 0 et 1 : elle baisse avec
    l'échéance, et quand les modèles ne s'accordent pas.
    """
    f = _interp(max(0.0, echeance_h), FIABILITE_ECHEANCE)
    if ecart_vent_kt is not None and ecart_vent_kt >= ECART_VENT_ALERTE_KT:
        f *= 0.85
    if ecart_houle_m is not None and ecart_houle_m >= 0.3:
        f *= 0.85
    return round(f, 2)


def risque_orage(code_meteo, cape, lifted_index) -> str:
    """
    Niveau de risque orageux pour une heure donnée, à partir du code météo
    WMO et de deux indices d'instabilité. Le code météo prime : s'il annonce
    un orage, le risque est élevé quelles que soient les autres valeurs.
    """
    if code_meteo is not None and int(code_meteo) in CODES_ORAGE:
        return "élevé"

    niveau = "nul"
    if cape is not None:
        if cape >= CAPE_FORTE:
            niveau = "élevé"
        elif cape >= CAPE_MODEREE:
            niveau = "modéré"
        elif cape >= CAPE_FAIBLE:
            niveau = "faible"
    if lifted_index is not None:
        if lifted_index <= LI_FORT:
            niveau = "élevé"
        elif lifted_index <= LI_MODERE and niveau in ("nul", "faible"):
            niveau = "modéré"
    return niveau


def propager_orage(risques: dict) -> dict:
    """
    Étend le risque aux heures voisines : un orage à 15h rend 13h et 17h
    imprudents aussi, parce que les cellules se déplacent et que la foudre
    précède souvent la pluie.
    """
    etendu = dict(risques)
    for instant, niveau in risques.items():
        if niveau != "élevé":
            continue
        for delta in range(-HALO_ORAGE_H, HALO_ORAGE_H + 1):
            voisin = instant + timedelta(hours=delta)
            if voisin in etendu and NIVEAUX_ORAGE.index(etendu[voisin]) < 2:
                etendu[voisin] = "modéré"
    return etendu


def effet_courant(vitesse_kt, direction_vers_deg, dir_houle_deg):
    """
    Angle entre le courant et le sens de propagation de la houle.
    0° : le courant porte la houle (mer aplanie). 180° : il s'y oppose
    (mer raccourcie et cabrée). Renvoie (libellé, angle).

    Convention : la direction du courant est celle VERS laquelle il va,
    celle de la houle celle d'où elle vient — d'où le +180.
    """
    if not vitesse_kt or vitesse_kt < COURANT_SEUIL_KT or direction_vers_deg is None:
        return "négligeable", None
    houle_vers = (dir_houle_deg + 180) % 360
    ecart = abs((direction_vers_deg - houle_vers + 180) % 360 - 180)
    if ecart <= 45:
        sens = "portant"
    elif ecart >= 135:
        sens = "opposé"
    else:
        sens = "travers"
    if sens == "travers":
        effet = "neutre"
    elif sens == "opposé":
        effet = "défavorable" if COURANT_OPPOSE_DEFAVORABLE else "favorable"
    else:
        effet = "favorable" if COURANT_OPPOSE_DEFAVORABLE else "défavorable"
    return f"{sens} · {effet}", round(ecart)


# ==========================================================================
# RÉCUPÉRATION
# ==========================================================================

# Attentes entre deux tentatives, en secondes. Trois essais au total.
ATTENTES_RESEAU = [3, 10]
# Open-Meteo limite le nombre d'appels par adresse IP, et les serveurs de
# GitHub partagent les leurs : un refus « trop de requêtes » (HTTP 429) se lève
# en une ou deux minutes, pas en dix secondes.
ATTENTES_429 = [45, 120]


def _get_json(url: str, params: dict) -> dict:
    """
    Appel HTTP avec nouvelles tentatives. Une coupure réseau passagère
    (délai dépassé, service surchargé) ne doit pas faire tomber tout un
    spot : on réessaie deux fois en espaçant. Une erreur de requête (4xx,
    hors 429), elle, ne se corrigera pas en réessayant — on abandonne tout
    de suite.
    """
    import time
    import urllib.error

    requete = urllib.request.Request(
        f"{url}?{urllib.parse.urlencode(params)}",
        # Un identifiant qui dit d'où viennent les requêtes, et où trouver
        # leur auteur.
        headers={"User-Agent": "wimereux-surf/1.0 (+https://github.com/talo-droid/wimereux-surf)"},
    )
    hote = urllib.parse.urlparse(url).netloc
    derniere = None
    for tentative, attente in enumerate([0] + ATTENTES_RESEAU):
        if derniere == "HTTP 429":
            attente = ATTENTES_429[min(tentative, len(ATTENTES_429)) - 1]
        if attente:
            print(f"  {hote} : nouvel essai dans {attente} s ({derniere})",
                  file=sys.stderr)
            time.sleep(attente)
        try:
            with urllib.request.urlopen(requete, timeout=45) as reponse:
                return json.loads(reponse.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if 400 <= e.code < 500 and e.code != 429:
                raise RuntimeError(f"{hote} a refusé la requête ({e.code})") from e
            derniere = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            derniere = str(getattr(e, "reason", e))
    # Le nom du service dans le message : on sait tout de suite qui a flanché.
    raise RuntimeError(f"{hote} injoignable après 3 essais ({derniere})")


def _premier_non_nul(*valeurs):
    for v in valeurs:
        if v is not None:
            return v
    return None


# Modèles de vagues, du préféré au moins préféré. MFWAM-FR vient du dépôt
# public de Météo-France (voir mfwam.py) ; les trois autres d'Open-Meteo.
#   MFWAM-FR : Météo-France, 2,5 km, horaire, ~48 h — la référence à courte échéance
#   EWAM     : DWD, ~5 km, horaire, 78 h
#   MFWAM    : Météo-France global, ~8 km (le « 10 km » de Windguru), 10 jours
#   GWAM     : DWD, ~25 km, 7 jours
MODELES_HOULE = ["ewam", "meteofrance_wave", "gwam"]
NOMS_HOULE = {"mfwam_fr": "MFWAM-FR 2,5 km", "ewam": "EWAM",
              "meteofrance_wave": "MFWAM", "gwam": "GWAM"}
# Après la dernière heure de MFWAM-FR, l'écart de hauteur avec le modèle relais
# s'efface sur ce nombre d'heures : pas de marche d'escalier à 48 h.
RACCORD_HOULE_H = 12.0


def _vers_local(t: datetime) -> datetime:
    """Heure UTC → heure de Paris sans fuseau, comme les heures d'Open-Meteo."""
    if _ZONE:
        return t.astimezone(_ZONE).replace(tzinfo=None)
    return t.replace(tzinfo=None) + timedelta(hours=1)


def recuperer_houle(sp, heures: int) -> dict[datetime, dict]:
    """
    Mer TOTALE (wave_*), c'est-à-dire mer du vent et houle longue combinées :
    c'est ce que publie la bouée dans ses colonnes Sig. wave height, Tpeak et
    Peak direction.

    MFWAM-FR (2,5 km) sert de référence tant qu'il couvre l'heure, soit environ
    deux jours. Au-delà, on relaie par EWAM, puis MFWAM global, puis GWAM. Le
    relais est recalé sur MFWAM-FR pour éviter une marche à la jonction :
      - période : Open-Meteo ne fournit plus que la période moyenne, MFWAM-FR
        donne la vraie période pic ; on applique au relais le rapport médian
        des deux, mesuré sur les heures communes ;
      - hauteur : l'écart à la dernière heure commune s'efface en douze heures.
    L'écart entre la référence et la médiane des autres modèles mesure la
    fiabilité du créneau.
    """
    champs = ["wave_height", "wave_peak_period", "wave_period", "wave_direction",
              "swell_wave_height", "swell_wave_peak_period"]
    lat, lon = sp["point_houle"]
    donnees = _get_json(
        "https://marine-api.open-meteo.com/v1/marine",
        {"latitude": lat, "longitude": lon, "hourly": ",".join(champs),
         "models": ",".join(MODELES_HOULE), "timezone": FUSEAU,
         "forecast_hours": min(heures, 168), "cell_selection": "sea"},
    )
    h = donnees["hourly"]
    temps = [datetime.fromisoformat(t) for t in h["time"]]

    def serie(champ, mod):
        return h.get(f"{champ}_{mod}") or [None] * len(temps)

    # Une prévision par modèle et par heure : (hauteur, période, direction,
    # houle longue, sa période). Période pic si le modèle la donne, sinon moyenne.
    prev = {}
    for mod in MODELES_HOULE:
        hs, tp, tm, dr = (serie("wave_height", mod), serie("wave_peak_period", mod),
                          serie("wave_period", mod), serie("wave_direction", mod))
        sh, st = serie("swell_wave_height", mod), serie("swell_wave_peak_period", mod)
        prev[mod] = {t: (hs[i], _premier_non_nul(tp[i], tm[i]), dr[i], sh[i], st[i])
                     for i, t in enumerate(temps) if hs[i] is not None}

    try:
        import mfwam
        _, fr_utc = mfwam.charger(sp.get("point_houle_fr", sp["point_houle"]))
    except Exception:
        fr_utc = {}
    prev["mfwam_fr"] = {
        _vers_local(t): (v.get("swh"), v.get("pp1d"), v.get("mwd"),
                         v.get("shts"), v.get("mpts"))
        for t, v in fr_utc.items() if v.get("swh") is not None}
    fr = prev["mfwam_fr"]
    fin_fr = max(fr) if fr else None

    # Recalage de chaque relais sur MFWAM-FR, à partir des heures communes.
    recalage = {}
    for mod in MODELES_HOULE:
        communes = sorted(t for t in fr if t in prev[mod])
        # Rapport pic / moyenne mesuré seulement sur une vraie mer (≥ 40 cm) :
        # par mer plate, le pic saute entre un clapot de 3 s et un reste de
        # houle de 10 s et le rapport ne veut plus rien dire. Borné à la plage
        # physique d'un spectre de mer du vent ou de houle (×0,9 à ×1,35).
        rapports = sorted(fr[t][1] / prev[mod][t][1] for t in communes
                          if fr[t][1] and prev[mod][t][1] and fr[t][0] >= 0.4)
        k = rapports[len(rapports) // 2] if rapports else 1.0
        fin = communes[-6:]
        dh = (sum(fr[t][0] - prev[mod][t][0] for t in fin) / len(fin)) if fin else 0.0
        recalage[mod] = (min(1.35, max(0.9, k)), dh)

    resultat = {}
    for t in temps:
        dispo = [m for m in ["mfwam_fr"] + MODELES_HOULE if t in prev[m]]
        if not dispo:
            resultat[t] = {"hauteur_m": None, "tpeak_s": None, "direction_deg": None,
                           "houle_longue_m": None, "houle_longue_s": None,
                           "ecart_modeles_m": None, "modele_houle": "—"}
            continue
        ref = dispo[0]
        hs, tp, dr, sh, st = prev[ref][t]
        if ref != "mfwam_fr" and fin_fr is not None:
            k, dh = recalage[ref]
            poids = 1.0 if t <= fin_fr else max(
                0.0, 1.0 - (t - fin_fr).total_seconds() / 3600.0 / RACCORD_HOULE_H)
            hs = max(0.0, hs + dh * poids)
            tp = tp * k if tp is not None else None
        autres = sorted(prev[m][t][0] for m in dispo[1:])
        ecart = None
        if autres:
            n = len(autres)
            med = autres[n // 2] if n % 2 else (autres[n // 2 - 1] + autres[n // 2]) / 2
            ecart = round(abs(prev[ref][t][0] - med), 2)
        resultat[t] = {
            "hauteur_m": round(hs, 2),
            "tpeak_s": round(tp, 2) if tp is not None else None,
            "direction_deg": dr,
            "houle_longue_m": sh,
            "houle_longue_s": st,
            "ecart_modeles_m": ecart,
            "modele_houle": NOMS_HOULE[ref],
        }

    if all(v["hauteur_m"] is None for v in resultat.values()):
        raise RuntimeError(
            "L'API Marine n'a renvoyé que des valeurs nulles. Vérifie les "
            f"coordonnées de la bouée {sp['bouee']} : elles doivent tomber en mer.")
    return resultat


def recuperer_courant(sp, heures: int) -> dict[datetime, dict]:
    """Courant de surface au large du spot. Facultatif : l'échec est toléré."""
    try:
        donnees = _get_json(
            "https://marine-api.open-meteo.com/v1/marine",
            {"latitude": sp["point_courant"][0], "longitude": sp["point_courant"][1],
             "hourly": "ocean_current_velocity,ocean_current_direction,sea_surface_temperature",
             "timezone": FUSEAU, "forecast_hours": min(heures, 168),
             "cell_selection": "sea"},
        )
        h = donnees["hourly"]
        return {
            datetime.fromisoformat(t): {
                # l'API renvoie des km/h, on passe en nœuds
                "vitesse_kt": (round(h["ocean_current_velocity"][i] * 0.539957, 2)
                               if h["ocean_current_velocity"][i] is not None else None),
                "direction_deg": h["ocean_current_direction"][i],
                "temp_eau": (h.get("sea_surface_temperature") or [None] * (i + 1))[i],
            }
            for i, t in enumerate(h["time"])
        }
    except Exception:
        return {}


def _moyenne_vent(mesures):
    """
    Combine plusieurs prévisions (vitesse, direction, rafales).
    La vitesse et les rafales sont moyennées ; la direction l'est
    vectoriellement, sinon 350° et 10° donneraient 180°.
    """
    n = len(mesures)
    vit = sum(m[0] for m in mesures) / n
    raf = sum(m[2] for m in mesures) / n
    x = sum(math.cos(math.radians(m[1])) for m in mesures)
    y = sum(math.sin(math.radians(m[1])) for m in mesures)
    direction = math.degrees(math.atan2(y, x)) % 360
    return vit, direction, raf


def recuperer_vent(sp, heures: int) -> dict[datetime, dict]:
    """
    Vent horaire issu des modèles fins (AROME HD, UKV), relayé au-delà de
    leur portée par ARPEGE puis par le choix automatique d'Open-Meteo.
    Les indices d'orage viennent du choix automatique, qui les fournit tous.
    """
    lat, lon = sp.get("point_vent", sp["point_spot"])
    tous = MODELES_VENT + MODELES_VENT_RELAIS
    variables = ("wind_speed_10m,wind_direction_10m,wind_gusts_10m,"
                 "weather_code,cape,lifted_index,precipitation_probability,"
                 "temperature_2m,apparent_temperature")
    try:
        donnees = _get_json(
            "https://api.open-meteo.com/v1/forecast",
            {"latitude": lat, "longitude": lon, "hourly": variables,
             "models": ",".join(tous), "wind_speed_unit": "kn",
             "timezone": FUSEAU, "forecast_hours": min(heures, 168)})
        multi = True
    except Exception:
        # Un modèle indisponible ne doit pas priver la page de vent.
        donnees = _get_json(
            "https://api.open-meteo.com/v1/forecast",
            {"latitude": lat, "longitude": lon, "hourly": variables,
             "wind_speed_unit": "kn", "timezone": FUSEAU,
             "forecast_hours": min(heures, 168)})
        multi = False
    h = donnees["hourly"]

    def col(nom, modele, i):
        cle = f"{nom}_{modele}" if multi and modele else nom
        serie = h.get(cle)
        return serie[i] if serie and i < len(serie) else None

    def mesure(modele, i):
        v = col("wind_speed_10m", modele, i)
        d = col("wind_direction_10m", modele, i)
        r = col("wind_gusts_10m", modele, i)
        if v is None or d is None:
            return None
        return (v, d, r if r is not None else v)

    ordre = {"arome": MODELES_VENT, "ukv": list(reversed(MODELES_VENT))
             }.get(MODE_VENT, MODELES_VENT)

    resultat = {}
    for i, t in enumerate(h["time"]):
        if not multi:
            m = mesure(None, i)
            vit, direc, raf = m if m else (None, None, None)
            source, ecart = "Open-Meteo", None
        else:
            fins = {mod: mesure(mod, i) for mod in MODELES_VENT}
            dispo = [mod for mod in ordre if fins[mod]]
            ecart = None
            if len(dispo) == len(MODELES_VENT):
                vitesses = [fins[mod][0] for mod in MODELES_VENT]
                ecart = round(max(vitesses) - min(vitesses), 1)
            if MODE_VENT == "moyenne" and len(dispo) > 1:
                vit, direc, raf = _moyenne_vent([fins[mod] for mod in dispo])
                source = " + ".join(NOMS_MODELES[mod] for mod in dispo)
            elif dispo:
                vit, direc, raf = fins[dispo[0]]
                source = NOMS_MODELES[dispo[0]]
            else:
                vit = direc = raf = None
                source = "—"
                for mod in MODELES_VENT_RELAIS:
                    m = mesure(mod, i)
                    if m:
                        vit, direc, raf = m
                        source = NOMS_MODELES[mod]
                        break

        def indice(nom):
            # Les indices d'orage : choix automatique d'abord, qui les a tous.
            for mod in (["best_match"] + tous) if multi else [None]:
                v = col(nom, mod, i)
                if v is not None:
                    return v
            return None

        resultat[datetime.fromisoformat(t)] = {
            "vitesse_kt": vit, "direction_deg": direc, "rafales_kt": raf,
            "modele_vent": source, "ecart_vent_kt": ecart,
            "code_meteo": indice("weather_code"),
            "cape": indice("cape"),
            "lifted_index": indice("lifted_index"),
            "proba_pluie": indice("precipitation_probability"),
            "temp_air": indice("temperature_2m"),
            "temp_ressentie": indice("apparent_temperature"),
        }
    return resultat


def soleil_calcule(lat, lon, jour) -> tuple:
    """Lever et coucher du soleil calculés (formules NOAA, à la minute près),
    en heure locale sans fuseau, comme les heures d'Open-Meteo."""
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
    lever = minuit + timedelta(minutes=720 - 4 * (lon + ha) - eq)
    coucher = minuit + timedelta(minutes=720 - 4 * (lon - ha) - eq)
    if _ZONE:
        lever, coucher = lever.astimezone(_ZONE), coucher.astimezone(_ZONE)
    return lever.replace(tzinfo=None), coucher.replace(tzinfo=None)


def recuperer_soleil(sp, heures: int) -> dict:
    """Lever et coucher du soleil. Open-Meteo d'abord ; s'il ne répond pas,
    le calcul astronomique suffit : il n'y a pas de quoi bloquer la prévision."""
    try:
        return _recuperer_soleil(sp, heures)
    except Exception as e:
        print(f"  soleil : Open-Meteo indisponible ({e}), heures calculées", file=sys.stderr)
        debut = maintenant().replace(tzinfo=None).date() - timedelta(days=1)
        return {(debut + timedelta(days=k)).isoformat():
                soleil_calcule(sp["point_spot"][0], sp["point_spot"][1], debut + timedelta(days=k))
                for k in range((heures + 23) // 24 + 3)}


def _recuperer_soleil(sp, heures: int) -> dict:
    donnees = _get_json(
        "https://api.open-meteo.com/v1/forecast",
        {"latitude": sp["point_spot"][0], "longitude": sp["point_spot"][1],
         "daily": "sunrise,sunset",
         "timezone": FUSEAU, "forecast_days": min(max(1, (heures + 23) // 24), 16)},
    )
    d = donnees["daily"]
    return {d["time"][i]: (datetime.fromisoformat(d["sunrise"][i]),
                           datetime.fromisoformat(d["sunset"][i]))
            for i in range(len(d["time"]))}


def _verifier_cle():
    if not CLE_MAREE:
        raise RuntimeError(
            "Clé api-maree.fr absente. Crée un compte gratuit sur "
            "https://api-maree.fr/ puis définis API_MAREE_KEY.")


# Les marées sont prévisibles des jours à l'avance : chaque calcul réussi
# garde ce qu'api-maree.fr a renvoyé dans ce fichier. Si le service tombe
# (ça arrive la nuit : délais dépassés, erreur 502), on reprend la copie au
# lieu de perdre toute la prévision.
CACHE_MAREE = Path(__file__).parent / "marees_cache.json"


def _cache_maree_lire() -> dict:
    try:
        return json.loads(CACHE_MAREE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _cache_maree_ecrire(site: str, cle: str, valeurs: dict) -> None:
    """valeurs : {instant ISO: donnée}. On fusionne et on oublie le passé."""
    cache = _cache_maree_lire()
    bloc = cache.setdefault(site, {}).setdefault(cle, {})
    bloc.update(valeurs)
    limite = (datetime.now() - timedelta(days=2)).isoformat()
    cache[site][cle] = {k: v for k, v in sorted(bloc.items()) if k >= limite}
    try:
        CACHE_MAREE.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")),
                               encoding="utf-8")
    except OSError:
        pass


def _cache_maree_couvre(site, cle, depuis, jusqu_a, marge_h=13):
    """Les données gardées, si elles couvrent la période demandée."""
    bloc = (_cache_maree_lire().get(site) or {}).get(cle) or {}
    if not bloc:
        return None
    cles = sorted(bloc)
    if cles[0] > (depuis + timedelta(hours=marge_h)).isoformat() or \
            cles[-1] < (jusqu_a - timedelta(hours=marge_h)).isoformat():
        return None
    return {k: v for k, v in bloc.items()
            if depuis.isoformat() <= k <= jusqu_a.isoformat()}


def _extrema_depuis_bloc(bloc) -> list[dict]:
    return sorted(({**v, "instant": datetime.fromisoformat(k)} for k, v in bloc.items()),
                  key=lambda e: e["instant"])


# Si api-maree.fr a déjà flanché pendant ce calcul, on ne le rappelle plus :
# chaque appel raté coûte trois essais et une minute d'attente.
_API_MAREE_EN_PANNE = None


def _api_maree(fonction, sp, depuis, jusqu_a):
    global _API_MAREE_EN_PANNE
    if _API_MAREE_EN_PANNE:
        raise RuntimeError(_API_MAREE_EN_PANNE)
    try:
        return fonction(sp, depuis, jusqu_a)
    except Exception as e:
        _API_MAREE_EN_PANNE = str(e)
        raise


def _constantes_maree(site):
    import maree_harmonique
    c = maree_harmonique.charger(site)
    if not c:
        raise RuntimeError(f"pas de constantes harmoniques pour {site} "
                           "(lancer maree_harmonique.py --ajuster)")
    return maree_harmonique, c


def recuperer_extrema_maree(sp, depuis: datetime, jusqu_a: datetime) -> list[dict]:
    """
    Pleines et basses mers. Ordre des recours :
      1. la copie préparée par la tâche « Marées » (marees_cache.json) ;
      2. api-maree.fr directement ;
      3. le calcul harmonique (maree_harmonique.py), sans réseau, valable
         des années : une dizaine de centimètres et quelques minutes d'écart.
    Le 3 ne peut pas tomber en panne : la prévision ne s'arrête plus pour
    une histoire de marée.
    """
    site = sp["site_maree"]
    garde = _cache_maree_couvre(site, "extrema", depuis, jusqu_a)
    if garde is not None:
        return _extrema_depuis_bloc(garde)
    try:
        return _api_maree(_recuperer_extrema_maree, sp, depuis, jusqu_a)
    except Exception as e:
        mh, c = _constantes_maree(site)
        print(f"  marée : api-maree.fr indisponible ({e}), pleines et basses mers "
              "calculées (constantes harmoniques)", file=sys.stderr)
        return [{**x, "calcule": True} for x in mh.extrema(c, depuis, jusqu_a)]


def recuperer_hauteurs_eau(sp, depuis: datetime, jusqu_a: datetime) -> dict:
    site = sp["site_maree"]
    garde = _cache_maree_couvre(site, "hauteurs", depuis, jusqu_a, marge_h=1)
    if garde is not None:
        return {datetime.fromisoformat(k): v for k, v in garde.items()}
    try:
        return _api_maree(_recuperer_hauteurs_eau, sp, depuis, jusqu_a)
    except Exception as e:
        mh, c = _constantes_maree(site)
        print(f"  hauteurs d'eau : api-maree.fr indisponible ({e}), courbe calculée "
              "(constantes harmoniques)", file=sys.stderr)
        return mh.hauteurs(c, depuis, jusqu_a)


def _recuperer_extrema_maree(sp, depuis: datetime, jusqu_a: datetime) -> list[dict]:
    _verifier_cle()
    donnees = _get_json("https://api-maree.fr/tide-extrema",
                        {"site": sp["site_maree"], "from": depuis.date().isoformat(),
                         "to": jusqu_a.date().isoformat(), "tz": FUSEAU,
                         "key": CLE_MAREE})
    extrema = []
    for jour in donnees["data"]:
        date_jour = datetime.fromisoformat(jour["date"]).date()
        for e in jour["extrema"]:
            heure, minute = (int(v) for v in e["time"].split(":"))
            extrema.append({
                "instant": datetime.combine(date_jour, datetime.min.time())
                           + timedelta(hours=heure, minutes=minute),
                "type": e["type"], "hauteur_m": e.get("height"),
                "coef": e.get("coef")})
    return sorted(extrema, key=lambda e: e["instant"])


def _recuperer_hauteurs_eau(sp, depuis: datetime, jusqu_a: datetime) -> dict:
    """Hauteur d'eau au pas de 30 min : il en faut deux par heure pour
    calculer proprement la dérivée dh/dt."""
    _verifier_cle()
    donnees = _get_json("https://api-maree.fr/water-levels",
                        {"site": sp["site_maree"],
                         "from": depuis.strftime("%Y-%m-%dT%H:%M"),
                         "to": jusqu_a.strftime("%Y-%m-%dT%H:%M"), "step": 30,
                         "tz": FUSEAU, "key": CLE_MAREE})
    return {datetime.fromisoformat(p["time"]).replace(tzinfo=None): p["height"]
            for p in donnees["data"]}


def position_dans_cycle(instant, extrema):
    """(heures depuis la pleine mer la plus proche, durée du demi-cycle)."""
    pm = [e for e in extrema if e["type"] == "PM"]
    bm = [e for e in extrema if e["type"] == "BM"]
    if not pm:
        return 0.0, 6.2
    pm_proche = min(pm, key=lambda e: abs((e["instant"] - instant).total_seconds()))
    delta_h = (instant - pm_proche["instant"]).total_seconds() / 3600.0
    if delta_h >= 0:
        voisines = [e for e in bm if e["instant"] > pm_proche["instant"]]
    else:
        voisines = [e for e in bm if e["instant"] < pm_proche["instant"]]
    if voisines:
        bm_v = min(voisines, key=lambda e: abs(
            (e["instant"] - pm_proche["instant"]).total_seconds()))
        demi = abs((bm_v["instant"] - pm_proche["instant"]).total_seconds() / 3600.0)
    else:
        demi = 6.2
    return delta_h, demi


def derivee_hauteur(instant, hauteurs) -> float:
    """dh/dt en m/h, par différence centrée sur les points à ±30 min."""
    avant = hauteurs.get(instant - timedelta(minutes=30))
    apres = hauteurs.get(instant + timedelta(minutes=30))
    if avant is not None and apres is not None:
        return apres - avant
    ici = hauteurs.get(instant)
    if ici is None:
        return 0.0
    if apres is not None:
        return (apres - ici) * 2
    if avant is not None:
        return (ici - avant) * 2
    return 0.0


def marnage_du_jour(cle_jour: str, extrema) -> float:
    """Écart entre la plus haute PM et la plus basse BM de la journée."""
    du_jour = [e for e in extrema if e["instant"].date().isoformat() == cle_jour
               and e["hauteur_m"] is not None]
    pm = [e["hauteur_m"] for e in du_jour if e["type"] == "PM"]
    bm = [e["hauteur_m"] for e in du_jour if e["type"] == "BM"]
    if not pm or not bm:
        return 0.0
    return round(max(pm) - min(bm), 2)


# ==========================================================================
# ASSEMBLAGE
# ==========================================================================

@dataclass
class Creneau:
    instant: datetime
    # houle
    hauteur_m: float
    tpeak_s: float
    dir_houle: float
    ecart_modeles_m: float | None
    houle_longue_m: float | None
    part_houle: float | None
    energie_kwm: float
    xi: float
    pente: float
    facteur_dir: float
    # vent
    vitesse_kt: float
    dir_vent: float
    rafales_kt: float
    cat_vent: str
    modele_vent: str
    ecart_vent_kt: float | None
    # marée
    heures_depuis_pm: float
    hauteur_eau_m: float | None
    niveau_maree: float
    dh_dt_m_h: float
    translation_m_min: float
    marnage_m: float
    rtr: float
    # courant, orage
    courant_kt: float | None
    courant_dir: float | None
    courant_effet: str
    cape: float | None
    lifted_index: float | None
    proba_pluie: float | None
    risque_orage: str
    # températures et équipement
    temp_eau: float | None
    temp_air: float | None
    temp_ressentie: float | None
    equipement: dict | None
    # confiance
    echeance_h: float
    fiabilite: float
    # notes surf
    note_houle: float
    note_position: float
    note_stabilite: float
    note_maree: float
    note_vent: float
    note_totale: float              # note surf, nom conservé pour le journal
    planches: list
    # notes wing
    note_wing: float
    wing_detail: dict
    aile_m2: float | None
    toilage: str
    # sessions de DUREE_SESSION_H heures commençant à cette heure
    session_surf: float | None = None
    session_wing: float | None = None
    # Wimereux : part de la note conservée quand la mer couvre la plage et
    # bat la digue (1 = aucun effet).
    facteur_digue: float = 1.0
    # Modèle de vagues retenu pour l'heure (MFWAM-FR, EWAM, MFWAM ou GWAM).
    modele_houle: str = "—"

    def ligne(self) -> str:
        def c(n):
            p = int(round(n))
            return "■" * p + "□" * (5 - p)
        return (
            f"{self.instant:%d/%m %Hh}  surf {self.note_totale:4.2f}  "
            f"wing {self.note_wing:4.2f}  |  "
            f"houle {c(self.note_houle)} ({self.hauteur_m:.2f}m "
            f"{self.tpeak_s:.1f}s {self.dir_houle:.0f}° {self.energie_kwm:.0f}kJ "
            f"xi{self.xi:.2f})  "
            f"marée {c(self.note_maree)} (PM{self.heures_depuis_pm:+.1f}h)  "
            f"vent {c(self.note_vent)} ({self.vitesse_kt:.0f}/{self.rafales_kt:.0f}kt "
            f"{self.dir_vent:.0f}° {self.cat_vent})  fiab {self.fiabilite:.2f}"
            + (f"  ORAGE {self.risque_orage}"
               if self.risque_orage in ("modéré", "élevé") else ""))


def calculer_sessions(creneaux) -> None:
    """
    Note de session : moyenne des DUREE_SESSION_H heures consécutives
    commençant à chaque créneau. Nulle si l'une d'elles est sous le véto
    orage, absente si la fenêtre sort du jour.
    """
    index = {c.instant: c for c in creneaux}
    for c in creneaux:
        fenetre = [index.get(c.instant + timedelta(hours=k))
                   for k in range(DUREE_SESSION_H)]
        if any(x is None for x in fenetre):
            continue
        if any(x.risque_orage == ORAGE_VETO for x in fenetre):
            c.session_surf = c.session_wing = 0.0
            continue
        c.session_surf = round(sum(x.note_totale for x in fenetre) / len(fenetre), 2)
        c.session_wing = round(sum(x.note_wing for x in fenetre) / len(fenetre), 2)


def construire_creneaux(sp, heures: int):
    houle = recuperer_houle(sp, heures)
    vent = recuperer_vent(sp, heures)
    soleil = recuperer_soleil(sp, heures)
    courant = recuperer_courant(sp, heures)

    instants = sorted(set(houle) & set(vent))
    if not instants:
        return [], [], []

    # Risque orageux calculé sur TOUTES les heures, y compris la nuit, puis
    # étendu aux heures voisines.
    risques = propager_orage({
        t: risque_orage(vent[t].get("code_meteo"), vent[t].get("cape"),
                        vent[t].get("lifted_index"))
        for t in instants})

    extrema = recuperer_extrema_maree(sp, instants[0] - timedelta(days=1),
                                      instants[-1] + timedelta(days=1))
    hauteurs = recuperer_hauteurs_eau(sp, instants[0] - timedelta(hours=1),
                                      instants[-1] + timedelta(hours=1))
    marnages = {}
    reference = maintenant().replace(tzinfo=None)
    passages = passages_digue(sp, extrema, hauteurs)

    creneaux = []
    for instant in instants:
        cle_jour = instant.date().isoformat()
        if cle_jour not in soleil:
            continue
        lever, coucher = soleil[cle_jour]
        if not (lever - timedelta(minutes=30) <= instant
                <= coucher + timedelta(minutes=30)):
            continue

        h, v = houle[instant], vent[instant]
        c = courant.get(instant, {})
        delta_pm, demi_cycle = position_dans_cycle(instant, extrema)

        if cle_jour not in marnages:
            marnages[cle_jour] = marnage_du_jour(cle_jour, extrema)
        marnage = marnages[cle_jour]

        # Niveau dans le marnage du jour : 0 à basse mer, 1 à pleine mer.
        eau = hauteurs.get(instant)
        du_jour = [e["hauteur_m"] for e in extrema
                   if e["instant"].date().isoformat() == cle_jour
                   and e["hauteur_m"] is not None]
        if eau is not None and du_jour and max(du_jour) > min(du_jour):
            niveau = _borne((eau - min(du_jour)) / (max(du_jour) - min(du_jour)))
        else:
            niveau = 0.5
        pente = pente_locale(sp, niveau)

        xi = iribarren(h["hauteur_m"], h["tpeak_s"], pente)
        part = part_houle_longue(h["hauteur_m"], h["houle_longue_m"])
        dh = derivee_hauteur(instant, hauteurs)
        trans = translation_m_min(dh, pente)
        orage = risques.get(instant, "nul")
        f_digue = facteur_digue(sp, eau, h["hauteur_m"])

        n_houle = score_houle(sp, h["hauteur_m"], h["tpeak_s"], h["direction_deg"],
                              xi=xi, part_houle=part)
        n_pos = score_position_maree(sp, delta_pm, demi_cycle)
        # Au jusant d'une pleine mer qui a couvert la plage : l'optimum est
        # le moment où la mer redescend sous la digue.
        pm_cycle = instant - timedelta(hours=delta_pm)
        passage = next((t for pm, t in passages.items()
                        if abs((pm - pm_cycle).total_seconds()) < 120), None)
        if delta_pm >= 0 and passage is not None:
            depuis = (instant - passage).total_seconds() / 3600.0
            # Plus d'une heure avant le passage, la mer est à la digue : on
            # garde la note de position habituelle, c'est la digue qui pénalise.
            if depuis >= -1.0:
                n_pos = score_position_digue(depuis)
        n_stab = score_stabilite(trans)
        n_maree = score_maree(n_pos, n_stab)
        n_vent = score_vent(sp, v["vitesse_kt"], v["direction_deg"], v["rafales_kt"])
        n_wing, detail_wing = score_wing(sp, v["vitesse_kt"], v["rafales_kt"],
                                         v["direction_deg"], niveau,
                                         h["hauteur_m"], orage)
        aile, toilage = aile_conseillee(v["vitesse_kt"], v["rafales_kt"])
        libelle_courant, _ = effet_courant(c.get("vitesse_kt"),
                                           c.get("direction_deg"),
                                           h["direction_deg"] or 0)
        echeance = (instant - reference).total_seconds() / 3600.0

        creneaux.append(Creneau(
            instant=instant,
            hauteur_m=round(h["hauteur_m"] or 0.0, 2),
            tpeak_s=round(h["tpeak_s"] or 0.0, 1),
            dir_houle=round(h["direction_deg"] or 0.0),
            ecart_modeles_m=h["ecart_modeles_m"],
            houle_longue_m=(round(h["houle_longue_m"], 2)
                            if h["houle_longue_m"] is not None else None),
            part_houle=part,
            energie_kwm=energie_houle(h["hauteur_m"], h["tpeak_s"]),
            xi=xi, pente=round(pente, 4),
            facteur_dir=facteur_direction(sp, h["direction_deg"]),
            vitesse_kt=round(v["vitesse_kt"] or 0.0, 1),
            dir_vent=round(v["direction_deg"] or 0.0),
            rafales_kt=round(v["rafales_kt"] or 0.0, 1),
            cat_vent=categorie_vent(sp, v["direction_deg"] or 0.0),
            modele_vent=v.get("modele_vent", "—"),
            ecart_vent_kt=v.get("ecart_vent_kt"),
            heures_depuis_pm=round(delta_pm, 2),
            hauteur_eau_m=round(eau, 2) if eau is not None else None,
            niveau_maree=round(niveau, 2),
            dh_dt_m_h=round(dh, 2), translation_m_min=trans,
            marnage_m=marnage, rtr=rapport_rtr(marnage, h["hauteur_m"]),
            courant_kt=c.get("vitesse_kt"), courant_dir=c.get("direction_deg"),
            courant_effet=libelle_courant,
            cape=v.get("cape"), lifted_index=v.get("lifted_index"),
            proba_pluie=v.get("proba_pluie"), risque_orage=orage,
            temp_eau=(round(c["temp_eau"], 1) if c.get("temp_eau") is not None else None),
            temp_air=(round(v["temp_air"], 1) if v.get("temp_air") is not None else None),
            temp_ressentie=(round(v["temp_ressentie"], 1)
                            if v.get("temp_ressentie") is not None else None),
            equipement=equipement(c.get("temp_eau"), v.get("temp_ressentie"),
                                  v["vitesse_kt"]),
            echeance_h=round(echeance, 1),
            fiabilite=fiabilite(echeance, v.get("ecart_vent_kt"), h["ecart_modeles_m"]),
            note_houle=n_houle, note_position=n_pos, note_stabilite=n_stab,
            note_maree=n_maree, note_vent=n_vent,
            note_totale=round(note_surf(n_houle, n_maree, n_vent, orage, h["hauteur_m"])
                              * f_digue, 2),
            planches=planches_conseillees(h["hauteur_m"], h["tpeak_s"]),
            note_wing=n_wing, wing_detail=detail_wing,
            aile_m2=aile, toilage=toilage,
            facteur_digue=f_digue,
            modele_houle=h.get("modele_houle", "—"),
        ))

    calculer_sessions(creneaux)
    return creneaux, extrema, resumer_journees(creneaux, extrema, soleil)


def _direction_moyenne(directions) -> float:
    if not directions:
        return 0.0
    x = sum(math.cos(math.radians(d)) for d in directions)
    y = sum(math.sin(math.radians(d)) for d in directions)
    return math.degrees(math.atan2(y, x)) % 360


def resume_temperatures(j) -> dict:
    """
    Températures du jour et équipement prudent : l'eau la plus froide, l'air
    ressenti le plus froid et le vent le plus fort de la journée, pour ne pas
    se retrouver sous-équipé en fin de session.
    """
    eaux = [c.temp_eau for c in j if c.temp_eau is not None]
    airs = [c.temp_air for c in j if c.temp_air is not None]
    ressentis = [c.temp_ressentie for c in j if c.temp_ressentie is not None]
    if not eaux:
        return {"temp_eau": None, "temp_air": None, "equipement": None,
                "equipement_texte": ""}
    eq = equipement(min(eaux), min(ressentis) if ressentis else None,
                    max(c.vitesse_kt for c in j))
    return {
        "temp_eau": round(sum(eaux) / len(eaux), 1),
        "temp_air": [round(min(airs)), round(max(airs))] if airs else None,
        "equipement": eq,
        "equipement_texte": texte_equipement(eq),
    }


def resumer_journees(creneaux, extrema, soleil) -> list[dict]:
    par_jour = {}
    for c in creneaux:
        par_jour.setdefault(c.instant.date().isoformat(), []).append(c)

    resumes = []
    for cle in sorted(par_jour):
        j = par_jour[cle]
        lever, coucher = soleil.get(cle, (None, None))

        def meilleure(attr_session, attr_heure):
            candidats = [c for c in j if getattr(c, attr_session) is not None]
            if candidats:
                m = max(candidats, key=lambda c: getattr(c, attr_session))
                return m, getattr(m, attr_session)
            m = max(j, key=lambda c: getattr(c, attr_heure))
            return m, getattr(m, attr_heure)

        m_surf, n_surf = meilleure("session_surf", "note_totale")
        m_wing, n_wing = meilleure("session_wing", "note_wing")
        resumes.append({
            "date": cle,
            "lever": lever.strftime("%H:%M") if lever else None,
            "coucher": coucher.strftime("%H:%M") if coucher else None,
            "marees": [{"heure": e["instant"].strftime("%H:%M"), "type": e["type"],
                        "hauteur_m": e["hauteur_m"], "coef": e["coef"]}
                       for e in extrema if e["instant"].date().isoformat() == cle],
            "marnage_m": j[0].marnage_m,
            "rtr": round(sum(c.rtr for c in j) / len(j), 1),
            "houle_m": [min(c.hauteur_m for c in j), max(c.hauteur_m for c in j)],
            "tpeak_s": [min(c.tpeak_s for c in j), max(c.tpeak_s for c in j)],
            "dir_houle": round(_direction_moyenne([c.dir_houle for c in j])),
            "energie_max_kwm": max(c.energie_kwm for c in j),
            "xi_max": max(c.xi for c in j),
            "fiabilite": round(sum(c.fiabilite for c in j) / len(j), 2),
            **resume_temperatures(j),
            "vent_kt": [min(c.vitesse_kt for c in j), max(c.vitesse_kt for c in j)],
            "rafales_max_kt": max(c.rafales_kt for c in j),
            "dir_vent": round(_direction_moyenne([c.dir_vent for c in j])),
            # Meilleure session de DUREE_SESSION_H heures, par discipline.
            "meilleure_heure": m_surf.instant.strftime("%H:%M"),
            "meilleure_note": n_surf,
            "meilleure_heure_wing": m_wing.instant.strftime("%H:%M"),
            "meilleure_note_wing": n_wing,
            "duree_session_h": DUREE_SESSION_H,
            "orage_max": max((c.risque_orage for c in j),
                             key=lambda n: NIVEAUX_ORAGE.index(n)),
            "heures_orage": [c.instant.strftime("%H:%M") for c in j
                             if c.risque_orage == "élevé"],
        })
    return resumes


def recuperer_bouee():
    """
    Dernière mesure de la bouée d'Ambleteuse, ou None si elle est muette :
    la bouée a ses interruptions (maintenance, mise à jour), l'outil doit
    continuer sans elle.
    """
    try:
        d = _get_json(BOUEE_AMBLETEUSE, {})["data"]
        # La bouée produit régulièrement des mesures parasites (période de 20 à
        # 26 s, hauteur gonflée), par paquets toutes les douze heures environ,
        # plutôt vers la basse mer : un artefact du mouillage, pas de la houle.
        # On prend la dernière mesure plausible ; si aucune ne l'est, rien.
        valides = [x for x in d["waves"]
                   if x.get("peakPeriod") is not None
                   and x["peakPeriod"] <= PERIODE_MAX_BOUEE_S]
        if not valides:
            print("Bouée d'Ambleteuse : dernière mesure écartée (période aberrante).",
                  file=sys.stderr)
            return None
        w = valides[-1]
        t = d.get("surfaceTemp") or []
        v = d.get("wind") or []
        instant = datetime.fromisoformat(w["timestamp"].replace("Z", "+00:00"))
        if _ZONE:
            instant = instant.astimezone(_ZONE)
        return {
            "instant": instant.isoformat(timespec="minutes"),
            "hauteur_m": w.get("significantWaveHeight"),
            "periode_pic_s": w.get("peakPeriod"),
            "periode_moy_s": w.get("meanPeriod"),
            "direction_pic": w.get("peakDirection"),
            "direction_moy": w.get("meanDirection"),
            "etalement": w.get("peakDirectionalSpread"),
            "temp_eau": t[-1].get("degrees") if t else None,
            # Vent estimé par la bouée à partir des vagues, en m/s : converti
            # en nœuds. Ce n'est pas un anémomètre.
            "vent_kt": round(v[-1]["speed"] * 1.944, 1) if v and v[-1].get("speed") is not None else None,
            "vent_dir": v[-1].get("direction") if v else None,
            "latitude": w.get("latitude"), "longitude": w.get("longitude"),
            "source": PAGE_BOUEE_AMBLETEUSE,
        }
    except Exception as e:
        print(f"Bouée d'Ambleteuse indisponible : {e}", file=sys.stderr)
        return None


def facteur_digue(sp, hauteur_eau_m, hauteur_houle_m) -> float:
    """
    Part de la note surf conservée quand la mer monte jusqu'à la digue.
    1 sous le seuil ; au-dessus, descend vers un plancher qui dépend de la
    taille de la houle : une petite houle se perd dans le ressac, une grosse
    casse plus au large et reste surfable.
    """
    d = sp.get("digue")
    if not d or hauteur_eau_m is None:
        return 1.0
    exces = hauteur_eau_m - d["seuil_m"]
    if exces <= 0:
        return 1.0
    hs = hauteur_houle_m or 0.0
    t = _borne((hs - d["h_petite"]) / (d["h_grosse"] - d["h_petite"]))
    plancher = d["plancher_petit"] + t * (d["plancher_gros"] - d["plancher_petit"])
    p = _borne(exces / d["transition_m"])
    return round(1.0 - p * (1.0 - plancher), 3)


def dans_secteur(direction, secteur) -> bool:
    if direction is None:
        return False
    a, b = secteur
    d = direction % 360
    return a <= d <= b if a <= b else (d >= a or d <= b)


def recuperer_hastings():
    """Dernière mesure de la bouée Hastings WaveNet (Cefas), ou None."""
    try:
        j = _get_json(HASTINGS_DIRECT, {})
        p = next(f["properties"] for f in j["features"]
                 if f["properties"].get("id") == "HASTINGSWN")
        r = p.get("results") or {}

        def val(cle):
            v = (r.get(cle) or {}).get("values") or [None]
            try:
                return float(v[0])
            except (TypeError, ValueError):
                return None

        # Horodatage en temps universel, sans fuseau dans la réponse.
        instant = datetime.fromisoformat(p["timestamp"][:19]).replace(tzinfo=timezone.utc)
        if _ZONE:
            instant = instant.astimezone(_ZONE)
        return {
            "nom": "Hastings",
            "instant": instant.isoformat(timespec="minutes"),
            "hauteur_m": val("Hm0"),
            "periode_pic_s": val("Tpeak"),
            "direction_pic": val("W_PDIR"),
            "temp_eau": val("TEMP"),
            "source": PAGE_HASTINGS,
        }
    except Exception as e:
        print(f"Bouée de Hastings indisponible : {e}", file=sys.stderr)
        return None


def noter_relais_hastings(hastings, creneaux_wimereux, sp) -> None:
    """
    Note surf de la mesure de Hastings transposée à Wimereux, seulement par
    houle de sud-ouest, là où les deux bouées mesurent à peu près la même
    chose. Ailleurs, pas de note : le relais ne vaut pas.
    """
    if not hastings or hastings.get("hauteur_m") is None:
        return
    if not dans_secteur(hastings.get("direction_pic"), SECTEUR_RELAIS_HASTINGS):
        return
    copie = dict(hastings, hauteur_m=hastings["hauteur_m"] * FACTEUR_HASTINGS_WIMEREUX)
    noter_mesure(copie, creneaux_wimereux, sp)
    for cle in ("note_mesuree", "note_prevue", "houle_mesuree"):
        if cle in copie:
            hastings[cle] = copie[cle]


def archiver_hastings(hastings) -> None:
    """Une ligne par heure dans observations/hastings.csv, pour la calibration."""
    if not hastings or hastings.get("hauteur_m") is None:
        return
    OBSERVATIONS_HASTINGS.parent.mkdir(parents=True, exist_ok=True)
    instant = hastings["instant"][:13]
    if OBSERVATIONS_HASTINGS.exists() and any(
            l.startswith(instant) for l in
            OBSERVATIONS_HASTINGS.read_text(encoding="utf-8").splitlines()):
        return
    nouveau = not OBSERVATIONS_HASTINGS.exists()
    with OBSERVATIONS_HASTINGS.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if nouveau:
            w.writerow(["instant", "hs", "tp", "dir", "eau"])
        w.writerow([instant] + ["" if hastings.get(k) is None else hastings[k]
                                for k in ("hauteur_m", "periode_pic_s",
                                          "direction_pic", "temp_eau")])


def noter_mesure(bouee, creneaux_wimereux, sp) -> None:
    """
    Note surf de la mesure réelle : la houle mesurée par la bouée remplace la
    houle prévue ; le vent, la marée et le risque d'orage restent ceux de
    l'heure en cours. On garde à côté la note que la prévision donnait pour
    cette même heure : l'écart entre les deux, c'est la surprise.
    Rien n'est ajouté la nuit, faute de créneau à comparer.
    """
    if not bouee or bouee.get("hauteur_m") is None or bouee.get("periode_pic_s") is None:
        return
    # L'heure de la mesure, ou à défaut l'heure suivante : la mesure arrive
    # souvent avec une demi-heure de retard, quand les créneaux passés ont
    # déjà été retirés.
    debut = datetime.fromisoformat(bouee["instant"]).replace(tzinfo=None, minute=0)
    heures = [(debut + timedelta(hours=k)).isoformat()[:13] for k in (0, 1)]
    c = next((x for h in heures for x in creneaux_wimereux
              if x.instant.isoformat()[:13] == h), None)
    if c is None:
        return
    hs, tp = bouee["hauteur_m"], bouee["periode_pic_s"]
    xi = iribarren(hs, tp, c.pente)
    houle = score_houle(sp, hs, tp, bouee.get("direction_pic"), xi=xi)
    bouee["note_mesuree"] = round(
        note_surf(houle, c.note_maree, c.note_vent, c.risque_orage, hs)
        * facteur_digue(sp, getattr(c, "hauteur_eau_m", None), hs), 2)
    bouee["note_prevue"] = c.note_totale
    bouee["houle_mesuree"] = houle


def archiver_observation(bouee, creneaux_wimereux) -> None:
    """
    Ajoute la mesure à observations/ambleteuse.csv, à côté de ce que le
    modèle prévoyait pour la même heure. Une ligne par heure de mesure : la
    même mesure relue au calcul suivant n'est pas dupliquée.
    """
    if not bouee:
        return
    OBSERVATIONS.parent.mkdir(parents=True, exist_ok=True)
    instant = bouee["instant"][:13]          # à l'heure près
    if OBSERVATIONS.exists() and any(l.startswith(instant) for l in
                                     OBSERVATIONS.read_text(encoding="utf-8").splitlines()):
        return
    prevu = next((c for c in creneaux_wimereux
                  if c.instant.isoformat()[:13] == instant), None)
    champs = ["instant", "hs_mesure", "tp_mesure", "tm_mesure", "dir_mesure",
              "etalement", "eau_mesure", "vent_estime_kt",
              "hs_prevu", "tp_prevu", "dir_prevu", "eau_prevue", "vent_prevu_kt"]
    ligne = [instant, bouee["hauteur_m"], bouee["periode_pic_s"], bouee["periode_moy_s"],
             bouee["direction_pic"], bouee["etalement"], bouee["temp_eau"], bouee["vent_kt"],
             prevu.hauteur_m if prevu else "", prevu.tpeak_s if prevu else "",
             prevu.dir_houle if prevu else "", prevu.temp_eau if prevu else "",
             prevu.vitesse_kt if prevu else ""]
    nouveau = not OBSERVATIONS.exists()
    with OBSERVATIONS.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if nouveau:
            w.writerow(champs)
        w.writerow(["" if x is None else x for x in ligne])


def exporter_json(resultats: dict, chemin: Path, erreurs: dict | None = None,
                  bouee: dict | None = None, hastings: dict | None = None) -> None:
    """
    Un seul fichier pour les deux spots. La page charge tout d'un coup et
    bascule de l'un à l'autre sans nouvelle requête.
    """
    chemin.parent.mkdir(parents=True, exist_ok=True)
    charge = {
        # Avec le décalage explicite : le navigateur sait alors le convertir.
        "genere_le": maintenant().isoformat(timespec="minutes"),
        "bouee_ambleteuse": bouee,
        "bouee_hastings": hastings,
        # Le quiver, pour que la page propose les mêmes planches au journal.
        "planches": PLANCHES,
        # Ordre fixe, celui de SPOTS. Un spot en échec reste présent avec sa
        # raison : mieux vaut « Calais indisponible, parce que… » qu'une
        # disparition silencieuse.
        "spots": [
            {
                "cle": cle,
                "nom": SPOTS[cle]["nom"],
                "bouee": SPOTS[cle]["bouee"],
                "site_maree": SPOTS[cle]["site_maree"],
                "pic_maree_h": SPOTS[cle]["pic_maree_h"],
                "seuil_digue_m": (SPOTS[cle].get("digue") or {}).get("seuil_m"),
                "trajet_min": SPOTS[cle].get("trajet_min", 0),
                "duree_session_h": DUREE_SESSION_H,
                "liens": SPOTS[cle].get("liens", {}),
                "erreur": (erreurs or {}).get(cle),
                "creneaux": [{**asdict(c), "instant": c.instant.isoformat()}
                             for c in resultats[cle]["creneaux"]]
                            if cle in resultats else [],
                "marees": [{**e, "instant": e["instant"].isoformat()}
                           for e in resultats[cle]["extrema"]]
                          if cle in resultats else [],
                "journees": resultats[cle]["journees"] if cle in resultats else [],
            }
            for cle in SPOTS
            if cle in resultats or cle in (erreurs or {})
        ],
    }
    chemin.write_text(json.dumps(charge, ensure_ascii=False), encoding="utf-8")


def ecrire_journal(cle_spot: str, creneaux, chemin: Path) -> None:
    """Journal CSV, avec une colonne spot et une note réelle à remplir."""
    nouveau = not chemin.exists()
    champs = ["spot"] + list(asdict(creneaux[0]).keys()) + ["note_reelle", "commentaire"]
    with chemin.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=champs)
        if nouveau:
            w.writeheader()
        for c in creneaux:
            ligne = asdict(c)
            ligne["spot"] = cle_spot
            ligne["instant"] = c.instant.isoformat()
            ligne["note_reelle"] = ""
            ligne["commentaire"] = ""
            w.writerow(ligne)


def afficher_console(cle_spot, creneaux, resumes, min_note):
    sp = SPOTS[cle_spot]
    aff = [c for c in creneaux if max(c.note_totale, c.note_wing) >= min_note]
    pic = sp["pic_maree_h"]
    quand = (f"PM{pic:+.1f}h" if pic else "à la pleine mer")
    print(f"\n{'=' * 78}")
    print(f"{sp['nom'].upper()} — {len(aff)} créneau(x) de jour "
          f"| bouée {sp['bouee']} | optimum {quand} "
          f"| houle {sp['direction_houle'][0]:.0f}-{sp['direction_houle'][1]:.0f}°"
          + (f" (sud {sp['palier_sud'][0]:.0f}° x{sp['palier_sud'][1]})" if sp.get('palier_sud') else ""))
    print("=" * 78)

    par_date = {r["date"]: r for r in resumes}
    jour = None
    for c in aff:
        if c.instant.date() != jour:
            jour = c.instant.date()
            r = par_date.get(jour.isoformat())
            print()
            if r:
                marees = "  ".join(
                    f"{m['type']} {m['heure']}"
                    + (f" (coef {m['coef']})" if m.get("coef") else "")
                    for m in r["marees"])
                print(f"  {date_fr(jour)} — jour {r['lever']}-{r['coucher']}"
                      f"  |  {marees}")
                print(f"  marnage {r['marnage_m']:.1f}m  RTR {r['rtr']}"
                      f"  |  houle {r['houle_m'][0]:.2f}-{r['houle_m'][1]:.2f}m "
                      f"{r['tpeak_s'][0]:.1f}-{r['tpeak_s'][1]:.1f}s "
                      f"{r['dir_houle']}° {r['energie_max_kwm']:.0f}kJ max"
                      f"  |  vent {r['vent_kt'][0]:.0f}-{r['vent_kt'][1]:.0f}kt"
                      f"  |  surf {r['meilleure_heure']} ({r['meilleure_note']})"
                      f"  wing {r['meilleure_heure_wing']} ({r['meilleure_note_wing']})")
                if r.get("orage_max") in ("modéré", "élevé"):
                    heures = ", ".join(r["heures_orage"]) or ""
                    print(f"  /!\\  RISQUE D'ORAGE {r['orage_max'].upper()}"
                          + (f" : {heures}" if heures else ""))
                print("  " + "-" * 76)
        print("  " + c.ligne())

    if aff:
        for disc, attr in (("surf", "session_surf"), ("wing", "session_wing")):
            sess = [c for c in aff if getattr(c, attr) is not None]
            if sess:
                b = max(sess, key=lambda c: getattr(c, attr))
                print(f"\n  Meilleure session {disc} : {date_fr(b.instant)} "
                      f"{b.instant:%Hh}-{(b.instant + timedelta(hours=DUREE_SESSION_H)):%Hh} "
                      f"({getattr(b, attr)}/5)")
    else:
        print("\n  Rien de notable sur la période.")


def main() -> int:
    p = argparse.ArgumentParser(
        description="Prévisions de surf à Wimereux et à Calais")
    p.add_argument("--heures", type=int, default=96)
    p.add_argument("--min-note", type=float, default=0.0)
    p.add_argument("--spot", choices=list(SPOTS), action="append",
                   help="limiter à un spot (répétable). Par défaut : tous.")
    p.add_argument("--json", type=Path)
    p.add_argument("--journal", type=Path)
    args = p.parse_args()

    cles = args.spot or list(SPOTS)
    resultats = {}
    erreurs = {}

    for cle in cles:
        try:
            creneaux, extrema, resumes = construire_creneaux(SPOTS[cle], args.heures)
        except Exception as erreur:
            import traceback
            print(f"[{SPOTS[cle]['nom']}] erreur de récupération : {erreur}",
                  file=sys.stderr)
            traceback.print_exc()          # le détail, pour le journal Actions
            erreurs[cle] = f"{type(erreur).__name__} : {erreur}"
            continue
        resultats[cle] = {"creneaux": creneaux, "extrema": extrema,
                          "journees": resumes}
        if args.journal and creneaux:
            ecrire_journal(cle, creneaux, args.journal)

    if not resultats:
        print("Aucun spot n'a pu être calculé.", file=sys.stderr)
        return 1

    if args.json:
        bouee = recuperer_bouee()
        hastings = recuperer_hastings()
        if "wimereux" in resultats:
            noter_mesure(bouee, resultats["wimereux"]["creneaux"], SPOTS["wimereux"])
            archiver_observation(bouee, resultats["wimereux"]["creneaux"])
            noter_relais_hastings(hastings, resultats["wimereux"]["creneaux"],
                                  SPOTS["wimereux"])
        archiver_hastings(hastings)
        exporter_json(resultats, args.json, erreurs, bouee, hastings)
        total = sum(len(r["creneaux"]) for r in resultats.values())
        print(f"{total} créneaux sur {len(resultats)} spot(s) "
              f"écrits dans {args.json}")
        return 0

    for cle, r in resultats.items():
        afficher_console(cle, r["creneaux"], r["journees"], args.min_note)

    # Lequel des deux vaut le déplacement ?
    if len(resultats) > 1:
        print(f"\n{'=' * 78}")
        for disc, attr in (("surf", "session_surf"), ("wing", "session_wing")):
            lignes = []
            for cle, r in resultats.items():
                sess = [c for c in r["creneaux"] if getattr(c, attr) is not None]
                if sess:
                    b = max(sess, key=lambda c: getattr(c, attr))
                    lignes.append((getattr(b, attr), SPOTS[cle]["nom"], b.instant))
            for note, nom, quand in sorted(lignes, reverse=True):
                print(f"  {disc:5s} {nom:10s} {note:4.2f}/5  {date_fr(quand)} à {quand:%Hh}")
        print()

    return 0


if __name__ == "__main__":
    sys.exit(main())
