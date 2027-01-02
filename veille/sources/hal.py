"""HAL : archive ouverte française (articles, thèses, mémoires). API libre, sans clé.

Mesuré en janvier 2027 : presque tous les articles de HAL sont déjà dans PubMed ou OpenAlex ; ce qu'il
apporte, ce sont surtout les thèses et les mémoires français, souvent absents ailleurs. On y dépose aussi
d'anciens travaux : seuls ceux de l'année écoulée, avec un résumé, sont gardés."""
from __future__ import annotations

import datetime as dt

from ..core import log, nouvel_article

API = "https://api.archives-ouvertes.fr/search/"
CHAMPS = ("halId_s,title_s,en_title_s,abstract_s,en_abstract_s,authFullName_s,doiId_s,docType_s,"
          "producedDate_s,journalTitle_s,uri_s,fileMain_s")
TYPES = {"ART": "", "THESE": "Thèse", "HDR": "Habilitation à diriger des recherches", "MEM": "Mémoire",
         "COUV": "Chapitre de livre", "UNDEFINED": "preprint"}


def _terme(t: str) -> str:
    # le joker « mot* » ne marche que sur un mot seul, sans guillemets
    t = t.replace('"', " ").strip()
    valeur = t if t.endswith("*") and t[:-1].isalnum() else f'"{t.rstrip("*")}"'
    return f"title_t:{valeur} OR abstract_t:{valeur}"


def requete(groupes):
    return " AND ".join("(" + " OR ".join(_terme(t) for t in g) + ")" for g in groupes)


def collecter(cfg, http, theme, depuis, jusqu_a):
    params = {"q": requete(theme["_groupes"]), "wt": "json", "fl": CHAMPS,
              "fq": [f"submittedDate_tdate:[{depuis.isoformat()}T00:00:00Z TO {jusqu_a.isoformat()}T23:59:59Z]",
                     f"docType_s:({' OR '.join(TYPES)})"],
              "sort": "submittedDate_tdate desc", "rows": cfg["collecte"].get("max_par_requete", 150)}
    data = http.get(API, params=params).json()
    if "response" not in data:                 # HAL répond « 200 » même à une requête refusée
        raise ValueError(f"HAL : {str(data.get('error') or data)[:150]}")
    articles = analyser(data["response"].get("docs", []), jusqu_a, bool(theme.get("titre_seulement")))
    log.info("  HAL [%s] : %d", theme["id"], len(articles))
    return articles


def _premier(v) -> str:
    return (v[0] if v else "") if isinstance(v, list) else (v or "")


def analyser(docs: list[dict], jour: dt.date, titre_anglais: bool = False) -> list[dict]:
    """titre_anglais : le thème ne regarde que le titre, avec des mots-clés anglais."""
    limite = (jour - dt.timedelta(days=365)).isoformat()
    sortie = []
    for d in docs:
        produit = d.get("producedDate_s") or ""                   # « 2026 », « 2026-11 » ou « 2026-11-05 »
        resume = _premier(d.get("en_abstract_s")) or _premier(d.get("abstract_s"))    # mots-clés en anglais
        if not resume or produit < limite[:len(produit)] or not produit:
            continue
        typ, auteurs = TYPES.get(d.get("docType_s"), ""), d.get("authFullName_s") or []
        sortie.append(nouvel_article(
            titre=(titre_anglais and _premier(d.get("en_title_s"))) or _premier(d.get("title_s")), resume=resume,
            auteurs=auteurs if isinstance(auteurs, list) else [auteurs],
            revue=_premier(d.get("journalTitle_s")) or ("HAL" + (f" ({typ.lower()})" if typ else "")),
            date=produit, doi=_premier(d.get("doiId_s")), url=d.get("uri_s", ""), url_libre=_premier(d.get("fileMain_s")),
            types=[typ] if typ else [], preprint=typ == "preprint", sources=["hal"]))
    return sortie
