"""Archive des prévisions et des mesures : un dossier par saison, un fichier CSV par mois (archive/2026-2027/2027-01.csv).

Une ligne = un endroit, un jour et une avance (prévision faite 1, 2, 3 ou 4 jours avant). Neige en cm, de 9 h la veille à 9 h.
Une case vide veut dire « inconnu », jamais zéro. Les fichiers s'ouvrent dans Excel ; les chiffres ont un point décimal.
L'archive ne change ni le score ni la page. Une panne ici ne bloque jamais la mise à jour du site.
"""
import csv
import datetime as dt
import json
import os
import sys
import time
import urllib.request

ICI = os.path.dirname(os.path.abspath(__file__))
DOSSIER = os.path.join(ICI, "archive")
AVANCES = (1, 2, 3, 4)
MODELES = {"ecmwf": "ecmwf_ifs", "meteofrance": "meteofrance_seamless", "dwd": "icon_seamless"}
CLES = ["date", "code", "station", "endroit", "jours_avance"]
MESURE = ["mesure", "mesure_min", "mesure_max"]  # moyenne, plus petite et plus grande des stations SLF utilisées
PREVU = ["prevu_site", "meteosuisse", "meteosuisse_bas", "meteosuisse_haut", "ecmwf", "meteofrance", "dwd",
         "chance_5cm", "chance_10cm", "chance_20cm", "chance_30cm"]
COLONNES = CLES + MESURE + PREVU


def fichier(jour):
    """Une saison va de septembre à août."""
    a = int(jour[:4]) - (int(jour[5:7]) < 9)
    return os.path.join(DOSSIER, f"{a}-{a + 1}", jour[:7] + ".csv")


def lire(chemin):
    if not os.path.exists(chemin):
        return {}
    with open(chemin, encoding="utf-8-sig", newline="") as f:
        return {(l["date"], l["code"], int(l["jours_avance"])): l for l in csv.DictReader(f, delimiter=";")}


def ecrire(chemin, lignes):
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    with open(chemin + ".tmp", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, COLONNES, delimiter=";", restval="", extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(lignes[k] for k in sorted(lignes))
    os.replace(chemin + ".tmp", chemin)


def telecharger(url):
    """Open-Meteo refuse parfois quand trop de programmes l'appellent en même temps : trois essais."""
    for pause in (20, 40, None):
        try:
            with urllib.request.urlopen(url, timeout=45) as r:
                return json.load(r)
        except Exception:
            if pause is None:
                raise
            time.sleep(pause)


def autres_modeles(secteurs, aujourdhui, cm_par_mm):
    """Neige prévue par les trois autres modèles, calculée comme dans la page (fonction parJour de modele.html)."""
    cles = list(secteurs)
    liste = lambda c: ",".join(str(secteurs[k][c]) for k in cles)
    jours = [aujourdhui + dt.timedelta(days=a) for a in AVANCES]
    url = ("https://api.open-meteo.com/v1/forecast?latitude=" + liste("lat") + "&longitude=" + liste("lon") + "&elevation=" + liste("alt")
           + "&hourly=precipitation,temperature_2m&timezone=Europe%2FZurich"
           + f"&start_date={aujourdhui}&end_date={jours[-1]}&models=")
    out = {}
    for nom, modele in MODELES.items():
        try:
            reponse = telecharger(url + modele)
            if len(reponse) != len(cles):
                raise ValueError("format")
            for c, q in zip(cles, reponse):
                h = q["hourly"]
                t, p, temp = h["time"], h["precipitation"], h["temperature_2m"]
                for j in jours:
                    debut, fin = f"{j - dt.timedelta(days=1)}T09:00", f"{j}T09:00"
                    n = s = 0
                    for i in range(1, len(t)):
                        ts = [x for x in temp[i - 1:i + 1] if x is not None]
                        if debut <= t[i - 1] < fin and p[i] is not None and ts:
                            n += 1
                            s += p[i] * cm_par_mm(sum(ts) / len(ts))
                    if n >= 23:
                        out.setdefault((j.isoformat(), c), {})[nom] = round(s, 1)
        except Exception as e:
            print("archive,", nom, ":", e, file=sys.stderr)
    return out


def completer(secteurs, noms, proba, mesures, suivi, aujourdhui, cm_par_mm):
    """Ajoute les prévisions du jour et les mesures du SLF. La dernière prévision de la journée remplace les précédentes."""
    mois = {}
    def ligne(j, c, a):
        m = mois.setdefault(fichier(j), None)
        if m is None:
            m = mois[fichier(j)] = lire(fichier(j))
        return m.setdefault((j, c, a), dict(date=j, code=c, station=noms[c][0], endroit=noms[c][1], jours_avance=a))
    # Jours déjà suivis : reprend suivi.json là où l'archive n'a rien (premier lancement, ou enregistrement raté).
    for c, jours in suivi.items():
        for j, v in jours.items():
            for a in AVANCES:
                if c in noms and v[a] is not None:
                    l = ligne(j, c, a)
                    for col, x in (("meteosuisse", v[a]), ("mesure", v[0])):
                        if x is not None and l.get(col) in (None, ""):
                            l[col] = x
    autres = autres_modeles(secteurs, aujourdhui, cm_par_mm)
    for c, jours in proba.items():
        if c not in suivi:  # aucune station SLF à moins de 25 km
            continue
        for a in AVANCES:
            j = (aujourdhui + dt.timedelta(days=a)).isoformat()
            p = jours.get(j)
            if not p:
                continue
            l = ligne(j, c, a)
            # Si un modèle ne répond pas ce soir, sa prévision du passage précédent, le même jour, est gardée.
            l.update(autres.get((j, c), {}), meteosuisse=p["q"][1], meteosuisse_bas=p["q"][0], meteosuisse_haut=p["q"][2],
                     **{f"chance_{s}cm": v for s, v in zip((5, 10, 20, 30), p["p"])})
            # Même moyenne que la page : MétéoSuisse compte double. Inconnue s'il manque un modèle.
            x = [float(l[m]) for m in MODELES if l.get(m) not in (None, "")]
            l["prevu_site"] = round((2 * p["q"][1] + sum(x)) / 5, 1) if len(x) == 3 else ""
        for j, v in mesures[c]["neige"].items():
            if v is None:
                continue
            d = mesures[c]["detail"][j]
            for a in AVANCES:
                if fichier(j) in mois or os.path.exists(fichier(j)):
                    ligne(j, c, a)
                    if len(mois[fichier(j)][(j, c, a)]) <= len(CLES):  # aucune prévision gardée pour ce jour-là
                        del mois[fichier(j)][(j, c, a)]
                    else:
                        mois[fichier(j)][(j, c, a)].update(mesure=v, mesure_min=min(d), mesure_max=max(d))
    for chemin, lignes in mois.items():
        if lignes:
            ecrire(chemin, lignes)
    print("archive :", ", ".join(f"{os.path.relpath(c, ICI)} ({len(l)} lignes)" for c, l in sorted(mois.items())))


def publier(site, secteurs, mesures, page):
    """Page statistiques : un fichier compact par saison, lu seulement quand on ouvre la page.

    Par endroit et par jour : [mesure, [MétéoSuisse 1 à 4 jours avant], [moyenne du site 1 à 4 jours avant]].
    """
    nombre = lambda v: None if v in (None, "") else float(v)
    saisons = []
    for saison in sorted(os.listdir(DOSSIER)) if os.path.isdir(DOSSIER) else []:
        endroits = {}
        for nom in sorted(os.listdir(os.path.join(DOSSIER, saison))):
            if not nom.endswith(".csv"):
                continue
            for (j, c, a), l in lire(os.path.join(DOSSIER, saison, nom)).items():
                e = endroits.setdefault(c, dict(k=c, n=l["station"], e=l["endroit"], a=secteurs.get(c, {}).get("alt"),
                                                m=mesures.get(c, {}).get("stations", []), j={}))
                v = e["j"].setdefault(j, [None, [None] * 4, [None] * 4])
                v[0] = nombre(l["mesure"])
                v[1][a - 1], v[2][a - 1] = nombre(l["meteosuisse"]), nombre(l["prevu_site"])
        if endroits:
            saisons.append(saison)
            with open(os.path.join(site, f"stats-{saison}.json"), "w", encoding="utf8") as f:
                json.dump(sorted(endroits.values(), key=lambda e: (e["n"], e["k"])), f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(ICI, "statistiques.html"), encoding="utf8") as f:
        t = f.read()
    polices = "\n".join(l for l in page.split("\n") if l.startswith("@font-face{font-family:BC"))
    with open(os.path.join(site, "statistiques.html"), "w", encoding="utf8") as f:
        f.write(t.replace("/*POLICES*/", polices).replace("/*SAISONS*/[]", json.dumps(saisons)))


def a_faire(maintenant):
    """Une écriture le soir suffit (18 h 15 et 21 h 15 en hiver). Au tout premier lancement : tout de suite."""
    return maintenant.hour >= 17 or not os.path.isdir(DOSSIER)
