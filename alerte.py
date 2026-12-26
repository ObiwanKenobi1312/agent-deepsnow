#!/usr/bin/env python3
"""Alerte grosse peuf : ouvre une « issue » dans le dépôt, que GitHub envoie par mail à la personne propriétaire.

Usage (dans GitHub Actions, après agent.py) : python3 alerte.py [--essai]
Une seule alerte par épisode : rien de nouveau à moins de trois jours d'un jour déjà annoncé. Sans GITHUB_TOKEN, le texte est seulement affiché.
"""
import datetime as dt
import json
import os
import re
import sys
import urllib.request

ICI = os.path.dirname(os.path.abspath(__file__))
# Réglages : à partir de quand on parle de grosse peuf.
CM_24H, CM_72H, SCORE_MIN, JOURS_MAX, ECART = 50, 80, 65, 3, 3
JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]


def nom_jour(iso):
    j = dt.date.fromisoformat(iso)
    return f"{JOURS[j.weekday()]} {j.day}{'er' if j.day == 1 else ''} {MOIS[j.month - 1]}"


def spots(d, i):
    """Meilleur secteur de chaque station qui passe les seuils ce jour-là, le meilleur score d'abord."""
    out = []
    for s in d["stations"]:
        if s["ouverture"] and not s["ouverture"]["ouvert"]:
            continue
        x = max(s["secteurs"], key=lambda x: x["jours"][i]["score"])
        j = x["jours"][i]
        if j["score"] >= SCORE_MIN and (j["fraiche24"] >= CM_24H or j["fraiche72"] >= CM_72H):
            out.append((s, x, j))
    return sorted(out, key=lambda t: -t[2]["score"])


def message(d, i, liste, site):
    s, x, j = liste[0]
    jour = d["jours"][i]
    lignes = [f"**{nom_jour(jour).capitalize()}**, prévision de neige fraîche à 9 h du matin :", ""]
    for s2, x2, j2 in liste[:5]:
        g = x2["danger"]
        danger = (f"danger d'avalanche {g['degre']}" + ("" if j2["danger_valable"] else " au dernier bulletin")
                  if g and g.get("degre") else "danger d'avalanche inconnu")
        vis = "bonne" if j2["vis"] >= .7 else "moyenne" if j2["vis"] >= .4 else "mauvaise, jour blanc probable"
        lignes.append(f"- **{s2['nom']}**, {x2['nom']} ({x2['alt']} m) : {j2['fraiche24']:.0f} cm en 24 h, {j2['fraiche72']:.0f} cm en 72 h. "
                      f"Score {j2['score']}/100, rafales {j2['rafale']} km/h, visibilité {vis}, {danger}."
                      + ("" if s2["ouverture"] else " Ouverture à vérifier."))
    lignes += ["", f"[Voir le détail sur le site]({site})", "",
               "**Une grosse chute rend souvent les pentes dangereuses.** Lis le [bulletin du SLF](https://whiterisk.ch/fr/conditions) "
               "la veille après 17 h et le matin même, pars avec DVA, pelle, sonde et airbag, et décide sur place. "
               "Cette alerte ne dit rien de la stabilité de la neige.", "",
               f"Seuils : {CM_24H} cm en 24 h ou {CM_72H} cm en 72 h, avec un score d'au moins {SCORE_MIN}. La prévision peut encore changer.",
               f"<!-- peuf:{jour} -->"]
    quantite = f"{j['fraiche24']:.0f} cm en 24 h" if j["fraiche24"] >= CM_24H else f"{j['fraiche72']:.0f} cm en 72 h"
    return f"Grosse peuf {nom_jour(jour)} : {s['nom']}, {quantite}", "\n".join(lignes)


def api(chemin, corps=None):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    r = urllib.request.Request(f"{base}/repos/{os.environ['GITHUB_REPOSITORY']}/{chemin}",
                               data=json.dumps(corps).encode() if corps else None,
                               headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
                                        "Accept": "application/vnd.github+json", "User-Agent": "agent-deepsnow"})
    with urllib.request.urlopen(r, timeout=30) as f:
        return json.load(f)


def main():
    with open(os.path.join(ICI, "site", "donnees.json"), encoding="utf8") as f:
        d = json.load(f)
    depot = os.environ.get("GITHUB_REPOSITORY", "moi/agent-deepsnow")
    proprio, nom = depot.split("/")
    site = f"https://{proprio.lower()}.github.io/{nom}/"
    # Le meilleur jour d'abord : c'est lui qui annonce l'épisode.
    candidats = sorted(((l[0][2]["score"], i, l) for i in range(min(JOURS_MAX, len(d["jours"]))) if (l := spots(d, i))),
                       key=lambda t: (-t[0], t[1]))
    envois = [message(d, i, l, site) for _, i, l in candidats]
    if "--essai" in sys.argv:
        envois.append(("Essai de l'alerte peuf", f"Si tu lis ce mail, l'alerte fonctionne. Tu en recevras une quand il y aura au moins "
                       f"{CM_24H} cm en 24 h ou {CM_72H} cm en 72 h de prévus dans une station ouverte, jusqu'à {JOURS_MAX} jours avant.\n\n[Ouvrir le site]({site})"))
    if not envois:
        return print("Pas de grosse peuf en vue.")
    if not os.environ.get("GITHUB_TOKEN"):
        return print("\n\n".join("\n".join(e) for e in envois))
    corps_connus = "\n".join(x.get("body") or "" for x in api("issues?state=all&per_page=100"))
    annonces = [dt.date.fromisoformat(x) for x in re.findall(r"<!-- peuf:(\d{4}-\d\d-\d\d) -->", corps_connus)]
    for titre, corps in envois:
        m = re.search(r"<!-- peuf:(\S+) -->", corps)
        if m:
            jour = dt.date.fromisoformat(m[1])
            if any(abs((jour - a).days) < ECART for a in annonces):
                print("Déjà annoncé :", titre)
                continue
            annonces.append(jour)
        # La mention fait partir un mail qui contient tout le texte (une assignation n'envoie qu'une ligne vide).
        api("issues", dict(title=titre, body=f"{corps}\n\n@{proprio}"))
        print("Alerte envoyée :", titre)


if __name__ == "__main__":
    main()
