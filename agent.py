#!/usr/bin/env python3
"""Agent poudreuse Magic Pass : où et quand trouver la meilleure neige.

Usage : python3 agent.py            (crée site/index.html et site/donnees.json)
Python 3.9 ou plus récent, aucune bibliothèque à installer, aucune clé, aucun abonnement.
Données : MétéoSuisse (CC BY), WSL/SLF (CC BY 4.0), swisstopo, magicpass.ch.
"""
import collections
import concurrent.futures
import datetime as dt
import html
import io
import json
import math
import os
import re
import shutil
import sys
import time
import unicodedata
import urllib.error
import urllib.request

import archive

try:
    from zoneinfo import ZoneInfo
    CH = ZoneInfo("Europe/Zurich")
except Exception:  # Windows sans base de fuseaux horaires
    CH = None

ICI = os.path.dirname(os.path.abspath(__file__))
UTC = dt.timezone.utc
STAC = "https://data.geo.admin.ch/api/stac/v1/collections/ch.meteoschweiz.ogd-local-forecasting/items"
POINTS = ("https://data.geo.admin.ch/ch.meteoschweiz.ogd-local-forecasting/"
          "ogd-local-forecasting_meta_point.csv")
IMIS = "https://measurement-api.slf.ch/public/api/imis/"
VALLEE = "https://measurement-api.slf.ch/public/api/study-plot/"  # mesures à la main, souvent près des villages
BULLETIN = "https://aws.slf.ch/api/bulletin/caaml/fr/geojson"
VOISINE = 300  # m : en dessous, la région voisine du bulletin est aussi montrée
MAGIC = "https://www.magicpass.ch/fr/stations/opening"
PARAMS = {"rre150h0": "pluie", "rka150p0": "jour50", "rreq10p0": "jour10", "rreq90p0": "jour90", "tre200h0": "temp", "treq10h0": "temp10", "treq90h0": "temp90",
          "zprfr0hs": "zero", "fu3010h1": "rafale", "sre000h0": "soleil", "nprolohs": "bas", "npromths": "moyens",
          "jp2000d0": "icone"}
# Le temps de la journée : textes des symboles de MétéoSuisse (table « Wetter-Icons inkl. Beschreibung », 2022).
CIEL = {1: "Ensoleillé", 2: "Assez ensoleillé, quelques passages nuageux", 3: "En partie ensoleillé, passages nuageux parfois denses",
        4: "Nuageux", 5: "Très nuageux", 6: "Éclaircies, averses isolées", 7: "Éclaircies, averses isolées de pluie et neige mêlées",
        8: "Éclaircies, giboulées de neige", 9: "Nuageux, quelques averses", 10: "Nuageux, quelques averses de pluie et neige mêlées",
        11: "Nuageux, quelques averses de neige", 12: "Éclaircies, faiblement orageux", 13: "Éclaircies, orageux",
        14: "Très nuageux, faibles pluies", 15: "Très nuageux, faibles chutes de pluie et neige mêlées",
        16: "Très nuageux, faibles chutes de neige", 17: "Très nuageux, pluies intermittentes",
        18: "Très nuageux, chutes intermittentes de pluie et neige mêlées", 19: "Très nuageux, chutes de neige intermittentes",
        20: "Très nuageux, pluie continue", 21: "Très nuageux, fréquentes chutes de pluie et neige mêlées",
        22: "Très nuageux, fortes chutes de neige", 23: "Très nuageux, faiblement orageux", 24: "Très nuageux, orageux",
        25: "Très nuageux, très orageux", 26: "Nuages élevés", 27: "Stratus", 28: "Brouillard",
        29: "Belles éclaircies, averses éparses", 30: "Belles éclaircies, giboulées de neige",
        31: "Belles éclaircies, giboulées de pluie et de neige mêlées", 32: "Éclaircies, quelques averses",
        33: "Rares éclaircies, fréquentes averses", 34: "Rares éclaircies, fréquentes averses de neige", 35: "Couvert et sec",
        36: "Partiellement ensoleillé, orageux", 37: "Partiellement ensoleillé, averses de neige orageuses",
        38: "Nuageux, averses orageuses", 39: "Nuageux, averses de neige orageuses", 40: "Très nuageux, faiblement orageux",
        41: "Nuageux, faiblement orageux", 42: "Très nuageux, averses de neige orageuses"}
# Mises à jour prévues, en heures UTC (les mêmes que dans .github/workflows/mise-a-jour.yml), à la minute 15.
MISES_A_JOUR = (7, 9, 12, 17, 20)
PAUSES = (5, 15, 40, 60)  # secondes d'attente entre deux essais quand une source ne répond pas
PATIENCE = 600  # secondes : passé ce temps, plus de nouvel essai, le prochain lancement automatique prend le relais
DEBUT = time.monotonic()
JOURS = 6
NOTES = dict(vent=15, froid=10, conservation=10, visibilite=15, fond=10)  # note maximale de chaque condition
PART = dict(vent=5, visibilite=10, froid=5, conservation=8, fond=7)  # points ajoutés ou retirés au plus
# Poids de la neige des dernières 24 h, de la veille et de l'avant-veille : (abîmée, bien conservée).
AGE = ((1, 1), (0.5, 1), (0.25, 0.75))
NEIGE_MAX = 80  # cm, une fois ces poids appliqués, qui donnent le maximum : la plus grosse chute d'un hiver normal (SLF)
COURBE = 0.7  # sous 1 : les premiers cm comptent plus que les derniers (20 cm = 38 % des points de neige)
DELAIS = 4  # jours d'avance suivis dans suivi.json
SEUILS = (5, 10, 20, 30)  # cm de neige en un jour, pour les probabilités
AZIMUT = dict(N=0, NE=45, E=90, SE=135, S=180, SW=225, W=270, NW=315)
DEGRES = {"low": 1, "moderate": 2, "considerable": 3, "high": 4, "very_high": 5}
PROBLEMES = {"new_snow": "neige fraîche", "wind_slab": "neige soufflée", "persistent_weak_layers": "neige ancienne",
             "wet_snow": "neige mouillée", "gliding_snow": "avalanches de glissement",
             "no_distinct_avalanche_problem": "pas de problème typique", "cornices": "corniches",
             "favourable_situation": "situation favorable"}


# ---------- outils ----------
def heure_ch(t):
    """UTC vers heure suisse (règle européenne si le système n'a pas les fuseaux)."""
    if CH:
        return t.astimezone(CH)
    def dernier_dimanche(mois):
        d = dt.datetime(t.year, mois, 31, 1, tzinfo=UTC)
        return d - dt.timedelta(days=(d.weekday() + 1) % 7)
    ete = dernier_dimanche(3) <= t < dernier_dimanche(10)
    return t.astimezone(dt.timezone(dt.timedelta(hours=2 if ete else 1)))


def ouvrir(url):
    """Télécharge tout le contenu. Source muette, en panne ou coupée en route : cinq essais, de plus en plus espacés."""
    for pause in PAUSES + (None,):
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers={"User-Agent": "agent-poudreuse/1.0"}), timeout=45) as r:
                return io.BytesIO(r.read())
        except Exception as e:
            print("essai raté :", url.split("?")[0], ":", e, file=sys.stderr)
            if pause is None or time.monotonic() - DEBUT > PATIENCE:
                raise
            time.sleep(pause)


def lire_json(url):
    with ouvrir(url) as r:
        return json.load(r)


def km(lat1, lon1, lat2, lon2):
    x = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    return 111.2 * math.hypot(lat2 - lat1, x)


def cle_nom(n):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFD", n.lower()))


def borne(x, a=0.0, b=1.0):
    return max(a, min(b, x))


def iso(s):
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


# ---------- physique simple de la neige ----------
def cm_par_mm(t):
    """Centimètres de neige par millimètre d'eau, selon la température de l'air."""
    if t >= 1.5:
        return 0.0
    if t >= 0:
        return 0.7 * (1.5 - t) / 1.5
    return min(1.5, 0.7 + 0.07 * -t)


def visibilite(soleil, bas, moyens, precip):
    """Visibilité estimée sur les pistes hautes, de 0 (jour blanc) à 1 (grand beau), pour une heure.

    Le soleil seul ne suffit pas : sous un voile de nuages élevés, on voit encore le relief.
    """
    if precip >= 0.3:
        return min(0.15 + 0.5 * soleil, 0.4)
    v = 0.55 + 0.45 * soleil
    if soleil < 0.3:  # sans soleil, les nuages bas et moyens touchent souvent les sommets
        v -= 0.4 * max(bas or 0, 0.6 * (moyens or 0))
    return borne(v)


def ensoleillement(aspect, heure, pente=30, lat=46.3, jour=1):
    """Part du soleil direct reçue par une pente (0 à 1), sans l'ombre des sommets voisins."""
    decl = math.radians(-23.44 * math.cos(2 * math.pi * (jour + 10) / 365))
    ha, la = math.radians(15 * (heure - 12.5)), math.radians(lat)
    sh = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    if sh <= 0.03:
        return 0.0
    ch = math.sqrt(1 - sh * sh)
    ca = borne((math.sin(decl) - sh * math.sin(la)) / (ch * math.cos(la)), -1, 1)
    az = math.acos(ca) if ha < 0 else 2 * math.pi - math.acos(ca)
    p = math.radians(pente)
    return max(0.0, sh * math.cos(p) + ch * math.sin(p) * math.cos(az - math.radians(AZIMUT[aspect])))


def soleil_mesure(t, reflechi):
    """Part de soleil (0 à 1) d'après la lumière renvoyée par la neige (W/m2), comparée à celle d'un ciel clair."""
    h = heure_ch(t - dt.timedelta(minutes=15))  # moyenne des 30 minutes précédentes
    sh = ensoleillement("S", h.hour + h.minute / 60, pente=0, jour=h.timetuple().tm_yday)
    if sh < 0.08:
        return 0.0
    clair = 0.8 * 1098 * sh * math.exp(-0.057 / sh)  # ciel clair (formule de Haurwitz), neige qui renvoie 80 %
    return borne((reflechi / clair - 0.35) / 0.45)


def quantile(q, bas, milieu, haut):
    """Pluie journalière au rang q (0 à 1), tracée entre les valeurs 10 %, centrale et 90 % de MétéoSuisse."""
    bas, haut = min(bas, milieu), max(haut, milieu)
    reperes = [(0, max(0.0, bas - (milieu - bas) * 0.5)), (0.1, bas), (0.5, milieu), (0.9, haut),
               (1, haut + (haut - milieu) * 0.7)]
    for (q1, v1), (q2, v2) in zip(reperes, reperes[1:]):
        if q <= q2:
            return v1 + (v2 - v1) * (q - q1) / (q2 - q1)
    return reperes[-1][1]


def probabilites(s, point, prev, jour):
    """Neige fraîche des 24 h avant 9 h ce jour-là : chance d'atteindre chaque seuil, et répartition complète.

    200 scénarios : 40 quantités de précipitations fois 5 températures, tirées des fourchettes officielles.
    Ces fourchettes sont données par jour civil : chaque heure suit celle de son jour.
    """
    dz = (point["alt"] - s["alt"]) * 0.0065
    jours = {jour - dt.timedelta(days=1): [], jour: []}
    for t, h in sorted(prev.items()):
        fin = heure_ch(t) - dt.timedelta(hours=1)  # la valeur de 10 h couvre 9 h à 10 h
        if fin.date() in jours and "temp" in h and "pluie" in h:
            jours[fin.date()].append((fin.hour, h))
    fourchettes = {heure_ch(t).date(): h for t, h in prev.items() if "jour90" in h and "jour50" in h}
    parts = []
    for d, heures in jours.items():
        dedans = [h for k, h in heures if (k < 9) == (d == jour)]
        if len(dedans) < (9 if d == jour else 15) or d not in fourchettes:
            return None
        parts.append((sum(h["pluie"] for _, h in heures), len(heures), dedans, fourchettes[d]))
    cm = []
    for z in (-1.28, -0.52, 0, 0.52, 1.28):
        neiges = []
        for total, n, dedans, q in parts:
            ratio = 0
            for h in dedans:
                ecart = max(0, h.get("temp90", h["temp"]) - h.get("temp10", h["temp"])) / 2.56
                ratio += (h["pluie"] / total if total > 0 else 1 / n) * cm_par_mm(h["temp"] + dz + z * ecart)
            neiges.append((ratio, q))
        cm += [sum(r * quantile((k + 0.5) / 40, q.get("jour10", 0), q["jour50"], q["jour90"]) for r, q in neiges)
               for k in range(40)]
    cm.sort()
    n = len(cm)
    return dict(p=[round(100 * sum(v >= x for v in cm) / n) for x in SEUILS],
                q=[round(cm[int(n * r)], 1) for r in (0.1, 0.5, 0.9)],
                c=[round(cm[min(n - 1, n * k // 20)], 1) for k in range(21)])


# ---------- relances ----------
def deja_a_jour(maintenant):
    """Vrai si la page en ligne date d'après la dernière mise à jour prévue, avec toutes ses sources.

    Dans le doute (page illisible), faux : mieux vaut une mise à jour de trop.
    """
    depot = os.environ.get("GITHUB_REPOSITORY")
    if not depot:
        return False
    prevues = [dt.datetime.combine(maintenant.date() - dt.timedelta(days=k), dt.time(h, 15), tzinfo=UTC)
               for k in (0, 1) for h in MISES_A_JOUR]
    qui, nom = depot.split("/")
    try:
        d = lire_json(f"https://{qui.lower()}.github.io/{nom}/donnees.json?t={maintenant.timestamp():.0f}")
        return iso(d["genere"]) >= max(p for p in prevues if p <= maintenant) and not d["avertissements"]
    except Exception as e:
        print("page en ligne illisible :", e, file=sys.stderr)
        return False


# ---------- historique ----------
def charger_historique():
    """Historique des prévisions : repris de la page déjà publiée, ou du dernier lancement local."""
    depot = os.environ.get("GITHUB_REPOSITORY")
    try:
        if depot:
            qui, nom = depot.split("/")
            h = lire_json(f"https://{qui.lower()}.github.io/{nom}/historique.json")
        else:
            with open(os.path.join(ICI, "site", "historique.json"), encoding="utf8") as f:
                h = json.load(f)
        if h.get("version") == 2 and isinstance(h.get("runs"), list) and isinstance(h.get("secteurs"), dict):
            return h
    except Exception as e:
        print("historique : nouveau départ,", e, file=sys.stderr)
    return dict(version=2, runs=[], secteurs={})  # version 2 : neige de 9 h à 9 h


def completer_historique(h, run, proba, aujourdhui):
    """Ajoute la prévision actuelle et oublie les jours passés."""
    if run not in h["runs"]:
        h["runs"].append(run)
        i = len(h["runs"]) - 1
        for cle, jours in proba.items():
            for j, p in jours.items():
                if p:
                    h["secteurs"].setdefault(cle, {}).setdefault(j, []).append([i] + p["q"])
    for cle in list(h["secteurs"]):
        h["secteurs"][cle] = {j: v for j, v in h["secteurs"][cle].items() if j >= aujourdhui}
    utiles = sorted({p[0] for s in h["secteurs"].values() for v in s.values() for p in v})
    neuf = {a: b for b, a in enumerate(utiles)}
    return dict(version=2, runs=[h["runs"][i] for i in utiles],
                secteurs={c: {j: [[neuf[p[0]]] + p[1:] for p in v] for j, v in s.items()} for c, s in h["secteurs"].items()})


# ---------- suivi des erreurs ----------
def charger_suivi():
    """Prévisions passées et mesures de la saison, reprises de la page déjà publiée ou du dernier lancement local.

    Absent : nouveau départ. Toute autre panne arrête la mise à jour, sinon la publication effacerait la saison.
    """
    depot = os.environ.get("GITHUB_REPOSITORY")
    try:
        if depot:
            qui, nom = depot.split("/")
            return lire_json(f"https://{qui.lower()}.github.io/{nom}/suivi.json")
        with open(os.path.join(ICI, "site", "suivi.json"), encoding="utf8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {}
        raise


def completer_suivi(suivi, proba, mesures, aujourdhui):
    """Pour chaque secteur et chaque jour : [cm mesurés, cm prévus 1, 2, 3 et 4 jours avant] (neige en 24 h).

    La dernière prévision de la journée remplace les précédentes. Hors stations SLF à plus de 25 km.
    """
    for cle, jours in proba.items():
        if mesures[cle]["distance"] > 25:
            continue
        s = suivi.setdefault(cle, {})
        for j, p in jours.items():
            avance = (dt.date.fromisoformat(j) - aujourdhui).days
            if p and 1 <= avance <= DELAIS:
                s.setdefault(j, [None] * (DELAIS + 1))[avance] = p["q"][1]
        for j, v in mesures[cle]["neige"].items():
            if j in s and v is not None:
                s[j][0] = v
    limite = (aujourdhui - dt.timedelta(days=300)).isoformat()  # une saison
    return {c: {j: v for j, v in s.items() if j >= limite} for c, s in suivi.items()}


def bilan_suivi(suivi):
    """Erreur moyenne par délai, les jours où au moins 5 cm étaient prévus ou sont tombés."""
    out = []
    for a in range(1, DELAIS + 1):
        cas = [(j, v[a] - v[0]) for s in suivi.values() for j, v in s.items()
               if v[0] is not None and v[a] is not None and max(v[0], v[a]) >= 5]
        out.append(dict(avance=a, jours=len({j for j, _ in cas}), cas=len(cas),
                        erreur=round(sum(abs(e) for _, e in cas) / len(cas), 1) if cas else None,
                        biais=round(sum(e for _, e in cas) / len(cas), 1) if cas else None))
    return out


# ---------- collecte ----------
def charger_points():
    with ouvrir(POINTS) as r:
        lignes = r.read().decode("latin1").splitlines()
    cles = lignes[0].split(";")
    out = []
    for l in lignes[1:]:
        d = dict(zip(cles, l.split(";")))
        try:
            # Un numéro peut servir à deux points de types différents : seul le couple numéro et type est unique.
            out.append(dict(id=d["point_id"] + ";" + d["point_type_id"], type=d["point_type_id"], nom=d["point_name"],
                            alt=float(d["point_height_masl"]), lat=float(d["point_coordinates_wgs84_lat"]),
                            lon=float(d["point_coordinates_wgs84_lon"])))
        except ValueError:
            pass
    return out


def choisir_point(s, points):
    """Point MétéoSuisse de montagne le plus représentatif : proche, et d'altitude voisine."""
    c = [p for p in points if p["type"] in "13" and p["alt"] > 900]
    return min(c, key=lambda p: km(s["lat"], s["lon"], p["lat"], p["lon"]) + abs(p["alt"] - s["alt"]) / 60)


def charger_previsions(ids):
    """Dernière prévision complète, par point et par heure."""
    dernieres = {}
    for f in lire_json(STAC + "?limit=100")["features"]:
        for nom, a in f["assets"].items():
            m = re.match(r"vnut12\.lssw\.(\d{12})\.(\w+)\.csv$", nom)
            if m and m[2] in PARAMS:
                dernieres.setdefault(m[1], {})[m[2]] = a["href"]
    completes = [k for k, v in dernieres.items() if len(v) == len(PARAMS)]
    if not completes:
        raise RuntimeError("MétéoSuisse : aucune prévision complète")
    run = max(completes)
    prev = {i: collections.defaultdict(dict) for i in ids}
    def lire(couple):
        p, url = couple
        vus = []
        with ouvrir(url) as r:
            next(r)
            for l in r:
                num, genre, date, v = l.decode("latin1").rstrip().split(";")[:4]
                i = num + ";" + genre
                if i in prev and v not in ("", "-"):
                    t = dt.datetime.strptime(date, "%Y%m%d%H%M").replace(tzinfo=UTC)
                    vus.append((i, t, PARAMS[p], float(v)))
        return vus
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        for vus in ex.map(lire, dernieres[run].items()):
            for i, t, p, v in vus:
                prev[i][t][p] = v
    vides = [i for i, h in prev.items() if not h]
    if vides:
        raise RuntimeError("MétéoSuisse : pas de prévision pour les points " + ", ".join(vides))
    return dt.datetime.strptime(run, "%Y%m%d%H%M").replace(tzinfo=UTC), prev


def charger_mesures(secteurs):
    """Neige fraîche, hauteur de neige, vent et température mesurés autour de chaque secteur."""
    stations = {s["code"]: s for s in lire_json(IMIS + "stations")}
    neige = collections.defaultdict(dict)
    for m in lire_json(IMIS + "daily-snow?period_in_days=7"):
        neige[m["station_code"]][m["measure_date"][:10]] = m
    # Hauteur de neige au sol : réseau automatique (en altitude) et relevés manuels (près des villages).
    sols = [(stations[c], max(m.items())[1].get("HS")) for c, m in neige.items() if c in stations and stations[c]["type"] == "SNOW_FLAT"]
    try:
        vallee = {s["code"]: s for s in lire_json(VALLEE + "stations")}
        sols += [(vallee[m["station_code"]], m.get("HS")) for m in lire_json(VALLEE + "measurements") if m["station_code"] in vallee]
    except Exception as e:
        print("relevés de vallée :", e, file=sys.stderr)
    sols = [(st, h) for st, h in sols if h is not None]
    def sol(s, alt):
        """Hauteur de neige estimée à une altitude, avec les trois mesures les plus comparables (à moins de 25 km et 400 m)."""
        l = sorted((km(s["lat"], s["lon"], st["lat"], st["lon"]) + abs(st["elevation"] - alt) / 25, st["code"], h) for st, h in sols
                   if km(s["lat"], s["lon"], st["lat"], st["lon"]) < 25 and abs(st["elevation"] - alt) < 400)[:3]
        return round(sum(h / (3 + d) for d, _, h in l) / sum(1 / (3 + d) for d, _, h in l)) if l else None
    out, besoin = {}, set()
    for cle, s in secteurs.items():
        def poids(code):
            st = stations[code]
            return km(s["lat"], s["lon"], st["lat"], st["lon"]) + abs(st["elevation"] - s["alt"]) / 60
        plates = sorted((c for c in neige if c in stations and stations[c]["type"] == "SNOW_FLAT"), key=poids)[:3]
        plates = [c for c in plates if poids(c) < 30] or plates[:1]
        vents = sorted((c for c, st in stations.items() if st["type"] == "WIND"), key=poids)[:1]
        jours = collections.defaultdict(list)
        for c in plates:
            for j, m in neige[c].items():
                jours[j].append((1 / (3 + poids(c)), m.get("HN_1D"), m.get("HS")))
        def moyenne(l, i):
            v = [(p[0], p[i]) for p in l if p[i] is not None]
            return round(sum(a * b for a, b in v) / sum(a for a, _ in v), 1) if v else None
        out[cle] = dict(stations=[f'{stations[c]["label"]} ({stations[c]["elevation"]:.0f} m)' for c in plates],
                        distance=round(min(km(s["lat"], s["lon"], stations[c]["lat"], stations[c]["lon"]) for c in plates)),
                        neige={j: moyenne(l, 1) for j, l in jours.items()},
                        detail={j: [p[1] for p in l if p[1] is not None] for j, l in jours.items()},  # pour l'archive
                        hauteur=moyenne(jours[max(jours)], 2) if jours else None,
                        hauteur_bas=sol(s, s["bas"]), plate=plates[0], vent=vents[0])
        recente = sum(v or 0 for j, v in sorted(out[cle]["neige"].items())[-3:])
        haut = sol(s, s["alt"])  # à l'altitude du secteur ; sinon la mesure automatique la plus proche
        h = out[cle]["hauteur"] = out[cle]["hauteur"] if haut is None else haut
        out[cle]["fond"] = None if h is None else round(max(0, h - recente))  # neige tassée sous la fraîche
        besoin |= {plates[0], vents[0]}
    def serie(c):
        try:
            return [(iso(m["measure_date"]), m.get("TA_30MIN_MEAN"), m.get("VW_30MIN_MAX"), m.get("RSWR_30MIN_MEAN"))
                    for m in lire_json(IMIS + f"station/{c}/measurements?period_in_days=3")]
        except Exception as e:
            print("mesures", c, ":", e, file=sys.stderr)
            return []
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        series = dict(zip(sorted(besoin), ex.map(serie, sorted(besoin))))
    for cle, m in out.items():
        dz = (stations[m["plate"]]["elevation"] - secteurs[cle]["alt"]) * 0.0065
        m["temp"] = [(t, ta + dz) for t, ta, _, _ in series[m["plate"]] if ta is not None]
        m["rafales"] = [(t, v * 3.6) for t, _, v, _ in series[m["vent"]] if v is not None]
        m["soleil"] = [(t, soleil_mesure(t, r)) for t, _, _, r in series[m["plate"]] if r is not None]
    return out


def dans(pt, geom):
    x, y = pt
    polys = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
    for poly in polys:
        dedans = False
        for anneau in poly:
            for (x1, y1, *_), (x2, y2, *_) in zip(anneau, anneau[1:] + anneau[:1]):
                if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                    dedans = not dedans
        if dedans:
            return True
    return False


def distance_bord(pt, geom):
    """Distance en mètres entre un point et le bord d'une région."""
    ky = 111320
    kx = ky * math.cos(math.radians(pt[1]))
    mini = float("inf")
    for poly in geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]:
        for anneau in poly:
            p = [((x - pt[0]) * kx, (y - pt[1]) * ky) for x, y, *_ in anneau]
            for (ax, ay), (bx, by) in zip(p, p[1:]):
                dx, dy = bx - ax, by - ay
                n = dx * dx + dy * dy
                u = max(0, min(1, -(ax * dx + ay * dy) / n)) if n else 0
                mini = min(mini, math.hypot(ax + u * dx, ay + u * dy))
    return mini


def charger_bulletin(secteurs):
    feats = lire_json(BULLETIN)["features"]
    out = {}
    for cle, s in secteurs.items():
        f = next((f for f in feats if f.get("geometry") and dans((s["lon"], s["lat"]), f["geometry"])), None)
        # Région sans bulletin (Plateau) ou bulletin en cours de publication : inconnu ici, sans perdre les autres.
        if not f or not f["properties"].get("validTime"):
            out[cle] = None
            continue
        out[cle] = lire_danger(f["properties"])
        # Secteur à cheval ou presque : le bulletin de l'autre région compte aussi.
        voisines = []
        for g in feats:
            if g is f or not g.get("geometry") or not g["properties"].get("validTime"):
                continue
            m = distance_bord((s["lon"], s["lat"]), g["geometry"])
            if m <= VOISINE:
                v = lire_danger(g["properties"])
                voisines.append((m, dict(id=v["id"], nom=v["region"], degre=v["degre"], nuance=v["nuance"])))
        out[cle]["voisines"] = [v for _, v in sorted(voisines, key=lambda q: q[0])]
    return out


def lire_danger(b):
    notes = [n for n in b.get("dangerRatings", []) if n.get("mainValue") in DEGRES]
    pire = max(notes, key=lambda n: DEGRES[n["mainValue"]], default=None)
    sub = ""
    if pire:
        sub = (pire.get("customData", {}).get("CH", {}) or {}).get("subdivision", "")
    probl = []
    for p in b.get("avalancheProblems", []):
        z = p.get("elevation") or {}
        probl.append(dict(type=PROBLEMES.get(p.get("problemType"), p.get("problemType") or "problème non précisé"), orient=p.get("aspects", []),
                          min=z.get("lowerBound"), max=z.get("upperBound")))
    return dict(degre=DEGRES[pire["mainValue"]] if pire else None, nuance={"plus": "+", "minus": "-", "neutral": "="}.get(sub, ""),
                problemes=probl, publie=b.get("publicationTime"), debut=b["validTime"]["startTime"],
                fin=b["validTime"]["endTime"], region=(b.get("regions") or [{}])[0].get("name", ""),
                id=(b.get("regions") or [{}])[0].get("regionID", ""))


def cfg_magic():
    with open(os.path.join(ICI, "stations.json"), encoding="utf8") as f:
        return {cle_nom(s["magic"]) for s in json.load(f)["stations"]}


def charger_ouvertures():
    with ouvrir(MAGIC) as r:
        page = r.read().decode("utf8", "replace")
    out = {}
    for bloc in re.findall(r'<a href="/fr/stations/[^"]+" class="group grid.*?</a>', page, re.S):
        nom = html.unescape(re.search(r'aria-label="([^"]*)"', bloc)[1])
        etat = re.search(r'opening-state[^>]*>\s*([^<]+?)\s*<', bloc)
        titre = re.search(r"<title>\s*(.*?)\s*</title>", bloc, re.S)
        ratios = re.findall(r'text-(?:success|danger|warning)[^>]*>\s*([\d.,]+)\s*/\s*([\d.,]+)', bloc)
        dates = re.findall(r"\d\d\.\d\d\.\d{4}", bloc)
        num = lambda v: float(v.replace(",", "."))
        pietons = bool(titre and "piéton" in html.unescape(titre[1]).lower())
        out[cle_nom(nom)] = dict(ouvert=bool(etat and etat[1].lower().startswith("ouvert")) and not pietons,
                        texte=html.unescape(titre[1]) if titre else (etat[1] if etat else "inconnu"),
                        inst=[num(v) for v in ratios[0]] if ratios else None,
                        pistes=[num(v) for v in ratios[1]] if len(ratios) > 1 else None,
                        saison=dates[:2] if len(dates) >= 2 else None)
    for s in cfg_magic():
        if s not in out:
            print("magicpass.ch : nom introuvable", s, file=sys.stderr)
    if len(out) < 40:
        raise RuntimeError("magicpass.ch : page non reconnue")
    return out


# ---------- score ----------
def fusion_horaire(s, point, prev, mes, maintenant):
    """Série horaire du secteur : mesures pour le passé, prévision ensuite."""
    dz = (point["alt"] - s["alt"]) * 0.0065
    # Fourchette (quantiles 10 et 90 %) donnée par jour local, répartie sur les heures.
    parjour = {heure_ch(t).date(): h for t, h in prev.items() if "jour90" in h}
    out = {}
    for t, h in prev.items():
        if "temp" not in h or "pluie" not in h:
            continue
        temp = h["temp"] + dz
        r = cm_par_mm(temp)
        q = parjour.get(heure_ch(t).date(), {})
        m = q.get("jour50", 0)
        petit = h["pluie"] * min(1, q.get("jour10", m) / m) if m > 0.2 else 0
        grand = h["pluie"] * max(1, q.get("jour90", m) / m) if m > 0.2 else q.get("jour90", 0) / 24
        out[t] = dict(temp=temp, neige=h["pluie"] * r, bas10=petit * r, haut90=max(grand, h["pluie"]) * r, pluie=h["pluie"] if temp > 1 else 0,
                      rafale=h.get("rafale", 0), prevue=h.get("rafale"), soleil=h.get("soleil", 0) / 60,
                      vis=visibilite(h.get("soleil", 0) / 60, h.get("bas"), h.get("moyens"), h["pluie"]))
    # Passé : température, vent et soleil mesurés, moyennes sur l'heure.
    vus = collections.defaultdict(lambda: [[], [], []])
    for i, serie in enumerate((mes["temp"], mes["rafales"], mes["soleil"])):
        for t, v in serie:
            if t <= maintenant:
                vus[t.replace(minute=0, second=0, microsecond=0)][i].append(v)
    for t, (ts, vs, ss) in vus.items():
        h = out.setdefault(t, dict(temp=None, neige=0, bas10=0, haut90=0, pluie=0, rafale=0, prevue=None, soleil=0, vis=None))
        if ts:
            h["temp"] = sum(ts) / len(ts)
        if vs:
            h["rafale"] = max(vs)
        if ss:
            h["soleil"] = sum(ss) / len(ss)
    return {t: h for t, h in sorted(out.items()) if h["temp"] is not None}


def evaluer(s, serie, mes, jour, maintenant):
    """Score de poudreuse (0 à 100) d'un secteur pour un jour donné."""
    base = dt.datetime.combine(jour, dt.time(9), tzinfo=heure_ch(dt.datetime.combine(jour, dt.time(9), tzinfo=UTC)).tzinfo)
    matin = base.astimezone(UTC)
    # Neige tombée par tranche de 24 h avant 9 h : mesure SLF si elle existe, sinon prévision.
    mesure_max = max(mes["neige"], default="")
    tranches, basse, haute = [], 0, 0
    for k in range(3):
        d = (jour - dt.timedelta(days=k)).isoformat()
        fin = matin - dt.timedelta(hours=24 * k)
        if d <= mesure_max:
            v = b = h = mes["neige"].get(d) or 0.0
        else:
            hs = [x for t, x in serie.items() if fin - dt.timedelta(hours=24) < t <= fin]
            v, b, h = (sum(x[c] for x in hs) for c in ("neige", "bas10", "haut90"))
        tranches.append(v)
        basse, haute = basse + b, haute + h
    # Période d'observation : depuis la dernière chute notable.
    age = next((k for k, v in enumerate(tranches) if v >= 3), 2)
    debut = matin - dt.timedelta(hours=24 * (age + 1))
    midi = matin + dt.timedelta(hours=3)
    depuis = {t: h for t, h in serie.items() if debut < t <= midi}
    chute = [h for h in depuis.values() if h["neige"] > 0.1]
    froid = [h["temp"] for h in (chute or depuis.values())]
    tmoy = sum(froid) / len(froid) if froid else 0
    tendance = 0
    if len(froid) >= 6:
        n = len(froid) // 2
        tendance = sum(froid[n:]) / (len(froid) - n) - sum(froid[:n]) / n
    raf = sorted((h["rafale"] for h in depuis.values()), reverse=True)
    raf = raf[min(3, len(raf) - 1)] if raf else 0  # 4e plus forte heure : ignore un pic isolé
    souffle = borne((raf - 35) / 50)  # vent depuis la chute : 0 = poudreuse intacte, 1 = très soufflée
    degel = sum(1 for h in depuis.values() if h["temp"] > 0.5)
    pluie = sum(h["pluie"] for h in depuis.values())
    # Meilleure orientation parmi celles qui existent vraiment dans le secteur.
    def abime(a):
        return sum(h["soleil"] * ensoleillement(a, heure_ch(t).hour + 0.5, jour=jour.timetuple().tm_yday)
                   * borne((h["temp"] + 8) / 8, 0.15, 1.3) for t, h in depuis.items())
    presentes = [a for a, p in s["orient"].items() if p >= 10] or [max(s["orient"], key=s["orient"].get)]
    soleil = {a: abime(a) for a in presentes}
    mini = min(soleil.values())
    conseil = [a for a in presentes if soleil[a] <= mini + 0.3]
    ski = [h for t, h in serie.items() if matin < t <= matin + dt.timedelta(hours=7)]
    # Vent du jour de ski : rafales prévues de 9 h à 16 h, comme dans une météo.
    raf_jour = max((h["prevue"] for h in ski if h["prevue"] is not None), default=raf)
    vues = [h["vis"] for h in ski if h["vis"] is not None]
    vis = sum(vues) / len(vues) if vues else 0.5
    neige_ski = sum(h["neige"] for h in ski)
    # Meilleur créneau de 3 h : lumière, puis froid.
    creneaux = []
    for h0 in range(9, 14):
        hs = [h for t, h in serie.items() if matin + dt.timedelta(hours=h0 - 9) < t <= matin + dt.timedelta(hours=h0 - 6)]
        if hs:
            creneaux.append((sum(h["vis"] or 0 for h in hs) - 0.35 * max(0, max(h["temp"] for h in hs) + 1)
                             - h0 * 0.12 - max(h["prevue"] or 0 for h in hs) / 60, h0))
    h0 = max(creneaux)[1] if creneaux else 9
    fond = mes["fond"]
    notes = {
        "vent": borne((85 - raf_jour) / 50), "froid": borne((-tmoy + 0.5) / 7 - 0.06 * tendance),
        "conservation": borne(1 - mini / 5 - degel / 10 - pluie / 4 - souffle), "visibilite": vis,
        "fond": borne((fond or 0) / 100),
    }
    # Une donnée absente ne se devine pas : elle ne change pas le score (note du milieu) et la page le dit.
    manque = [k for k, absent in (("vent", all(h["prevue"] is None for h in ski)), ("visibilite", not vues), ("fond", fond is None)) if absent]
    pts = {k: NOTES[k] / 2 if k in manque else round(NOTES[k] * v) for k, v in notes.items()}
    # La neige donne jusqu'à 65 points. Celle des jours d'avant compte selon sa
    # conservation : hier de 50 à 100 %, avant-hier de 25 à 75 %. Chaque condition en ajoute ou en retire
    # au plus PART, dans la même proportion que la neige ; une condition moyenne vaut 0.
    # La page refait ce calcul avec la moyenne des prévisions (fonction recalcul).
    garde = pts["conservation"] / NOTES["conservation"]
    n = min(1, sum((a + (b - a) * garde) * v for (a, b), v in zip(AGE, tranches)) / NEIGE_MAX)
    n **= COURBE
    arrondi = lambda v: math.floor(v + 0.5)
    score = arrondi(65 * n) + sum(arrondi(n * PART[k] * (2 * pts[k] / NOTES[k] - 1)) for k in PART)
    ech = (jour - heure_ch(maintenant).date()).days
    ecart = haute - basse
    conf = "bonne" if ech <= 1 and ecart < 15 else "moyenne" if ech <= 3 and ecart < 35 else "faible"
    r = lambda x: round(x, 1)
    return dict(score=score, points=pts, fraiche24=r(tranches[0]),
                fraiche72=r(sum(tranches)), tranches=[r(v) for v in tranches], basse=round(basse), haute=round(haute), temp=round(tmoy), rafale=round(raf_jour), souffle=round(raf),
                mesure=jour.isoformat() <= mesure_max, vis=round(vis, 2), neige_journee=r(neige_ski), orient=conseil,
                creneau=f"{h0} h à {h0 + 3} h" if vues else None, manque=manque, confiance=conf)


def danger_du_jour(b, jour):
    """Le bulletin couvre-t-il la journée de ski ? Sinon il reste indiqué comme « dernier connu »."""
    if not b:
        return None
    ref = [dt.datetime.combine(jour, dt.time(h), tzinfo=UTC) for h in (9, 14)]
    return iso(b["debut"]) <= ref[1] and iso(b["fin"]) >= ref[0] + dt.timedelta(hours=2)


def principal():
    maintenant = dt.datetime.now(UTC)
    with open(os.path.join(ICI, "stations.json"), encoding="utf8") as f:
        cfg = json.load(f)
    secteurs = {f'{s["id"]}/{i}': x for s in cfg["stations"] for i, x in enumerate(s["secteurs"])}
    points = charger_points()
    pt = {c: choisir_point(s, points) for c, s in secteurs.items()}
    run, prev = charger_previsions({p["id"] for p in pt.values()})
    mesures = charger_mesures(secteurs)
    avertissements = []
    try:
        dangers = charger_bulletin(secteurs)
    except Exception as e:
        dangers = {}
        avertissements.append("Bulletin d'avalanche indisponible. Consulte-le sur slf.ch avant toute sortie.")
        print("bulletin :", e, file=sys.stderr)
    try:
        ouvertures = charger_ouvertures()
    except Exception as e:
        ouvertures = {}
        avertissements.append("Ouverture des stations indisponible. Vérifie sur magicpass.ch.")
        print("ouvertures :", e, file=sys.stderr)
    local = heure_ch(maintenant)
    # Dès 16 h 15, la page commence au lendemain. Avant, un jour de plus est préparé : elle passe seule au lendemain à cette heure-là.
    jours = [local.date() + dt.timedelta(days=k) for k in range(1 if (local.hour, local.minute) >= (16, 15) else 0, JOURS + 1)]
    proba = {c: {j.isoformat(): probabilites(s, pt[c], prev[pt[c]["id"]], j) for j in jours} for c, s in secteurs.items()}
    histo = completer_historique(charger_historique(), run.isoformat(), proba, local.date().isoformat())
    suivi = completer_suivi(charger_suivi(), proba, mesures, local.date())
    if archive.a_faire(maintenant):
        try:
            noms = {f'{s["id"]}/{i}': (s["nom"], x["nom"]) for s in cfg["stations"] for i, x in enumerate(s["secteurs"])}
            archive.completer(secteurs, noms, proba, mesures, suivi, local.date(), cm_par_mm)
        except Exception as e:
            print("archive :", e, file=sys.stderr)
    out = []
    for s in cfg["stations"]:
        o = ouvertures.get(cle_nom(s["magic"]))
        st = {k: s[k] for k in ("id", "nom", "region", "favori", "village", "arret", "voiture", "train", "lat", "lon", "webcam", "meteo")}
        st["ouverture"], st["secteurs"] = o, []
        for i, x in enumerate(s["secteurs"]):
            c = f'{s["id"]}/{i}'
            ciel = {heure_ch(t).date(): CIEL.get(int(h["icone"])) for t, h in prev[pt[c]["id"]].items() if "icone" in h}
            serie = fusion_horaire(x, pt[c], prev[pt[c]["id"]], mesures[c], maintenant)
            d = dangers.get(c)
            st["secteurs"].append(dict(
                nom=x["nom"], alt=x["alt"], bas=x["bas"], lat=x["lat"], lon=x["lon"], e=x["e"], n=x["n"], orient=x["orient"], danger=d,
                point=f'{pt[c]["nom"]} ({pt[c]["alt"]:.0f} m)', mesures=mesures[c]["stations"],
                distance=mesures[c]["distance"], hauteur=mesures[c]["hauteur"], fond=mesures[c]["fond"], fond_bas=mesures[c]["hauteur_bas"],
                jours=[dict(evaluer(x, serie, mesures[c], j, maintenant), ciel=ciel.get(j), danger_valable=danger_du_jour(d, j),
                                 proba=proba[c][j.isoformat()]) for j in jours]))
        out.append(st)
    donnees = dict(genere=maintenant.isoformat(), prevision=run.isoformat(), jours=[j.isoformat() for j in jours],
                   departs=cfg["departs"], avertissements=avertissements, stations=out,
                   seuils=SEUILS, historique=histo, suivi=bilan_suivi(suivi))
    os.makedirs(os.path.join(ICI, "site"), exist_ok=True)
    # Fausses pubs : toute image du dossier dont le nom commence par « pub- ».
    donnees["pubs"] = sorted(n for n in os.listdir(ICI) if n.lower().startswith("pub-")
                             and n.lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")))
    for nom in donnees["pubs"]:
        shutil.copy(os.path.join(ICI, nom), os.path.join(ICI, "site", nom))
    texte = json.dumps(donnees, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(ICI, "site", "donnees.json"), "w", encoding="utf8") as f:
        f.write(texte)
    with open(os.path.join(ICI, "site", "historique.json"), "w", encoding="utf8") as f:
        json.dump(histo, f, separators=(",", ":"))
    with open(os.path.join(ICI, "site", "suivi.json"), "w", encoding="utf8") as f:
        json.dump(suivi, f, separators=(",", ":"))
    with open(os.path.join(ICI, "modele.html"), encoding="utf8") as f:
        page = f.read()
    with open(os.path.join(ICI, "site", "index.html"), "w", encoding="utf8") as f:
        f.write(page.replace("/*DONNEES*/null", texte.replace("<", "\\u003c")))
    try:
        archive.publier(os.path.join(ICI, "site"), secteurs, mesures, page)
    except Exception as e:
        print("statistiques :", e, file=sys.stderr)
    return donnees


if __name__ == "__main__":
    # Lancement programmé : rien à refaire si la dernière mise à jour prévue a réussi.
    if "--si-besoin" in sys.argv and deja_a_jour(dt.datetime.now(UTC)):
        print("Déjà à jour, rien à faire.")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf8") as f:
                f.write("a_jour=true\n")
        sys.exit()
    d = principal()
    for i, j in enumerate(d["jours"]):
        top = sorted(((x["jours"][i]["score"], s["nom"], x["nom"], x["jours"][i]["fraiche72"], (x["danger"] or {}).get("degre"))
                      for s in d["stations"] for x in s["secteurs"]), key=lambda t: -t[0])[:3]
        print(j, " | ".join(f"{a} {b}, {c} ({f} cm sur 72 h, danger {g})" for a, b, c, f, g in top))
    # Espace vidéo caché : la page et, une fois réglé, le lien chiffré de la playlist.
    for nom in ("rides.html", "rides.txt", "icone.png"):
        if os.path.exists(os.path.join(ICI, nom)):
            shutil.copy(os.path.join(ICI, nom), os.path.join(ICI, "site", nom))
    # Raccourci sur le téléphone : nom, icône et couleurs.
    with open(os.path.join(ICI, "site", "manifest.webmanifest"), "w", encoding="utf8") as f:
        json.dump({"name": "Deepsnow", "short_name": "Deepsnow", "lang": "fr", "start_url": "./", "scope": "./",
                   "display": "standalone", "background_color": "#0b0b0c", "theme_color": "#0b0b0c",
                   "icons": [{"src": "icone.png", "sizes": "512x512", "type": "image/png", "purpose": p}
                             for p in ("any", "maskable")]}, f)
    print("Page créée : site/index.html")
