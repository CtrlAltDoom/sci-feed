"""Index de recherche du site : quels mots (abstract, auteurs) sont dans quels articles, un fichier par mois.

Chercher dans les abstracts demandait de télécharger tous les abstracts. L'index inversé (chaque mot,
suivi de la liste de ses articles) pèse 3,3 fois moins et donne exactement les mêmes résultats, car
l'appli cherche des débuts ou des morceaux de mots. Les expressions de plusieurs mots (« gut brain »)
viennent seulement des équivalents de web/app.js : elles sont repérées ici, à la construction.

Format (web/app.js le relit) : ids ; mots, triés, séparés par des espaces ; listes, dans le même ordre ;
expressions {texte: liste}. Une liste = écarts entre numéros d'articles, en base 32 (voir _liste)."""
from __future__ import annotations

import re
import unicodedata

CHIFFRES = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz-_"


def normaliser(texte: str) -> str:
    """Même règle que `normaliser` dans web/app.js."""
    t = re.sub("[\u0300-\u036f]", "", unicodedata.normalize("NFD", texte)).lower().replace("œ", "oe")
    return re.sub(r"[^a-z0-9*]+", " ", t).strip()


def expressions(app_js: str) -> list[str]:
    """Expressions de plusieurs mots de la liste EQUIVALENTS de l'appli. (S'il en manquait une, l'appli
    s'en apercevrait et reviendrait au téléchargement des abstracts.)"""
    bloc = re.search(r"const EQUIVALENTS = \[(.*?)\n\s*\];", app_js, re.S)
    return sorted({e for e in re.findall(r'"([^"]+)"', bloc.group(1)) if " " in e}) if bloc else []


def _liste(numeros: list[int]) -> str:
    """Écarts entre numéros croissants. Chiffres 0 à 31 : le dernier du nombre ; 32 à 63 : il y a une suite."""
    sortie, avant = [], -1
    for n in numeros:
        ecart, avant = n - avant - 1, n
        s = CHIFFRES[ecart & 31]
        while ecart := ecart >> 5:
            s = CHIFFRES[32 | (ecart & 31)] + s
        sortie.append(s)
    return "".join(sortie)


def index_par_mois(articles: list[dict], exprs: list[str]) -> dict[str, dict]:
    mois: dict[str, list[dict]] = {}
    for a in articles:
        if a.get("resume") or a.get("auteurs"):
            mois.setdefault((a.get("ajoute_le") or "")[:7] or "sans-date", []).append(a)
    sortie = {}
    for m, liste in mois.items():
        liste.sort(key=lambda a: (a.get("ajoute_le") or "", a["id"]))
        mots: dict[str, list[int]] = {}
        trouvees: dict[str, list[int]] = {e: [] for e in exprs}
        for i, a in enumerate(liste):
            for mot in set(normaliser(" ".join([a.get("resume") or "", *(a.get("auteurs") or [])])).split()):
                mots.setdefault(mot, []).append(i)
            # même ordre des champs que dans l'appli : une expression peut être à cheval sur deux champs
            suite = normaliser(" ".join(str(x) for x in [
                a.get("resume") or "", *(a.get("mots_cles") or []), a.get("revue") or "", *(a.get("auteurs") or []),
                *((a.get("fiche") or {}).get("resultats_cles") or [])] if x))
            for e in exprs:
                if e in suite:
                    trouvees[e].append(i)
        ordre = sorted(mots)
        sortie[m] = {"ids": [a["id"] for a in liste], "mots": " ".join(ordre),
                     "listes": " ".join(_liste(mots[x]) for x in ordre),
                     "expressions": {e: _liste(n) for e, n in trouvees.items()}}
    return sortie
