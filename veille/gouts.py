"""Goûts appris : un petit ajustement du tri d'après les favoris (+) et les « Pas intéressé » (−).

Régression logistique régularisée sur les mots du titre, thèmes, étiquettes, type d'étude et revue : pas d'IA,
pas de dépendance. Le MÊME calcul est dans web/app.js (bloc « goûts ») ; tests/test_tri.py vérifie qu'ils
donnent les mêmes résultats : toute modification se fait des deux côtés.

CONFIDENTIALITÉ : favoris et masqués sont privés, le dépôt et le site sont publics. Rien de ce qui est calculé
ici ne doit être écrit sur disque ni dans les journaux. Ces fonctions ne font donc que renvoyer des valeurs.

Prudence :
  - rien sous MINIMUM favoris et MINIMUM masqués ;
  - les goûts appris sont d'abord testés sur des articles laissés de côté (5 paquets) : s'ils ne devinent pas
    mieux que le hasard, l'effet est nul ; il grandit avec leur fiabilité ;
  - l'ajustement ne dépasse jamais PLAFOND points (un thème déclaré en vaut 2).
« Lu » est ignoré : déplier une carte ou « Tout marquer comme lu » ne dit pas si l'article a plu."""
from __future__ import annotations

import math
import re
import unicodedata

MINIMUM = 10
MAXIMUM = 300          # par catégorie, les plus récents : calcul borné sur téléphone
PLAFOND = 1.5
TOURS, PAS, FREIN = 60, 4.0, 0.02
VIDES = set("""about across after against among analysis approach article assessment associated association based
before between case clinical cohort comparison controlled correction current data design during effect effectiveness
efficacy evaluation evidence factor findings following from group impact into literature meta method model more
multicenter narrative outcome over patient pilot protocol randomised randomized related relationship report research
result review role scoping study systematic than that their these this through toward trial under update using versus
what when which with within without year""".split())


def _normal(s) -> str:
    s = "".join(c for c in unicodedata.normalize("NFD", str(s or "")) if not "\u0300" <= c <= "\u036f")
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def traits(a: dict, etiquettes: list[str]) -> list[str]:
    """Ce que l'on sait de l'article : m:mot du titre, t:thème, e:étiquette, y:type d'étude, r:revue."""
    vus = {}
    for m in _normal(a.get("titre")).split(" "):
        if len(m) > 4 and m.endswith("s") and m[-2] not in "aiosu":
            m = m[:-1]                       # pluriel simple : « adults » = « adult »
        if len(m) >= 4 and not m.isdigit() and m not in VIDES:
            vus["m:" + m] = 1
    for t in a.get("themes") or []:
        if not t.startswith("m_"):           # sujets personnels : repérés autrement dans l'appli
            vus["t:" + t] = 1
    for e in etiquettes or []:
        vus["e:" + e] = 1
    typ = _normal((a.get("fiche") or {}).get("type_etude"))
    if typ and typ != "autre":
        vus["y:" + typ] = 1
    if _normal(a.get("revue")):
        vus["r:" + _normal(a.get("revue"))] = 1
    return list(vus)


def _entrainer(exemples: list[tuple[list[str], int]]) -> dict[str, float]:
    """Descente de gradient à nombre de tours fixe : mêmes données, mêmes poids. Chaque camp pèse autant."""
    n = [0, 0]
    freq = {}
    for tr, y in exemples:
        n[y] += 1
        for t in tr:
            freq[t] = freq.get(t, 0) + 1
    num = {}
    lignes = []
    for tr, y in exemples:
        idx = []
        for t in tr:
            if freq[t] > 1:                  # vu une seule fois : coïncidence
                num.setdefault(t, len(num))
                idx.append(num[t])
        lignes.append((idx, y, 1 / math.sqrt(len(idx) or 1), 0.5 / n[y]))
    w, biais = [0.0] * len(num), 0.0
    for _ in range(TOURS):
        g, gb = [0.0] * len(w), 0.0
        for idx, y, x, c in lignes:
            s = biais
            for i in idx:
                s += w[i] * x
            e = c * (1 / (1 + math.exp(-s)) - y)
            gb += e
            for i in idx:
                g[i] += e * x
        for i in range(len(w)):
            w[i] -= PAS * (g[i] + FREIN * w[i])
        biais -= PAS * gb
    return {t: w[i] for t, i in num.items()}


def _brut(w: dict[str, float], tr: list[str]) -> float:
    s = k = 0
    for t in tr:
        if t in w:
            s += w[t]
            k += 1
    return s / math.sqrt(k or 1)


def apprendre(articles: list[dict], favoris, masques, etiquettes_de) -> dict | None:
    """Goûts appris : {"poids": {trait: poids}, "confiance": 0 à 1}, ou None s'il n'y a pas assez d'exemples.
    etiquettes_de(article) donne ses étiquettes. Un article à la fois favori et masqué ne compte pas."""
    def pris(ids, pas_dans):
        choix = [a for a in articles if ids.get(a["id"]) and not pas_dans.get(a["id"])]
        choix.sort(key=lambda a: a["id"])
        choix.sort(key=lambda a: a.get("ajoute_le") or "", reverse=True)
        return choix[:MAXIMUM]
    plus, moins = pris(favoris, masques), pris(masques, favoris)
    if len(plus) < MINIMUM or len(moins) < MINIMUM:
        return None
    # un sur cinq de chaque camp dans chaque paquet
    ex = [(traits(a, etiquettes_de(a)), y, i % 5) for y, camp in ((1, plus), (0, moins)) for i, a in enumerate(camp)]
    justes = paires = 0
    for p in range(5):
        w = _entrainer([(tr, y) for tr, y, k in ex if k != p])
        notes = [(_brut(w, tr), y) for tr, y, k in ex if k == p]
        for s1, y1 in notes:
            for s0, y0 in notes:
                if y1 and not y0:
                    paires += 1
                    justes += 1 if s1 > s0 + 1e-9 else 0.5 if s1 > s0 - 1e-9 else 0
    # favori classé devant un masqué : 50 % = hasard ; il faut 60 % plus la marge d'erreur d'un petit échantillon
    seuil = 0.6 + 0.5 / math.sqrt(min(len(plus), len(moins)))
    confiance = max(0.0, min(1.0, (justes / paires - seuil) / 0.1))
    return {"poids": _entrainer([(tr, y) for tr, y, _ in ex]), "confiance": confiance}


def ajustement(gouts: dict | None, tr: list[str]) -> float:
    """Points ajoutés au score « Pour moi », entre -PLAFOND et +PLAFOND."""
    if not gouts or not gouts["confiance"]:
        return 0.0
    s = _brut(gouts["poids"], tr)
    return PLAFOND * gouts["confiance"] * s / (0.5 + abs(s))


def depuis_etat(articles: list[dict], etat: dict | None, etiquettes_de) -> dict | None:
    """Goûts d'après l'état de l'appli (notifications.etat_appli). None : pas d'état, coupé, ou trop peu d'exemples."""
    etat = etat or {}
    if (etat.get("reglages") or {}).get("gouts") == "non":
        return None
    return apprendre(articles, etat.get("favoris") or {}, etat.get("masques") or {}, etiquettes_de)
