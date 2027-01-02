"""Outils communs : configuration, HTTP, modèle d'article, dédoublonnage, filtrage."""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import logging
import os
import re
import time
import unicodedata
from pathlib import Path

import requests
import yaml

log = logging.getLogger("veille")
RACINE = Path(__file__).resolve().parent.parent

DESIGNS_FORTS = ["randomized", "randomised", "controlled trial", "meta-analysis",
                 "meta-analyses", "meta-analytic", "systematic review", "umbrella review",
                 "practice guideline", "practice guidelines", "consensus statement", "position statement"]


# ---------------------------------------------------------------- configuration
def charger_config(chemin: str | Path | None = None) -> dict:
    chemin = Path(chemin) if chemin else RACINE / "config.yaml"
    with open(chemin, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    # e-mail de contact hors du dépôt public : variable d'environnement prioritaire
    if os.environ.get("CONTACT_EMAIL"):
        cfg["contact_email"] = os.environ["CONTACT_EMAIL"]
    cfg.setdefault("collecte", {})
    cfg.setdefault("sources", {})
    cfg.setdefault("ia", {})
    for th in cfg.get("themes", []) + cfg.setdefault("etiquettes", []):
        groupes = [list(g) for g in th.get("groupes", []) if g]
        if th.get("designs_forts_seulement"):
            groupes.append(DESIGNS_FORTS)
        th["_groupes"] = groupes
        th["_groupes_titre"] = [list(g) for g in th.get("titre", []) if g]
    return cfg


def aujourd_hui() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


# ---------------------------------------------------------------- HTTP
class Http:
    """Session HTTP polie, avec reprises automatiques."""

    def __init__(self, email: str = ""):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = (
            f"VeilleScientifique/1.0 (open-source; mailto:{email or 'anonyme@example.com'})")

    def get(self, url, params=None, tentatives=3, timeout=40, **kw):
        derniere = None
        for i in range(tentatives):
            try:
                r = self.s.get(url, params=params, timeout=timeout, **kw)
                if r.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
                r.raise_for_status()
                return r
            except requests.RequestException as e:
                derniere = e
                if i < tentatives - 1:
                    time.sleep(3 * (i + 1))
        raise derniere


# ---------------------------------------------------------------- texte
# de vraies balises seulement (<i>, </jats:p>, <a href="…">) : « P <.001 … >50 % » est du texte
_TAG = re.compile(r"<!--.*?-->|</?[a-zA-Z][\w:.-]*(?:\s+[^<>=]+=[^<>]*)?\s*/?>", re.S)


def nettoyer(texte: str | None) -> str:
    if not texte:
        return ""
    texte = html.unescape(_TAG.sub(" ", str(texte)))
    return re.sub(r"\s+", " ", texte).strip()


def url_sure(url: str | None) -> str:
    """Adresse http(s) seulement : un flux ne doit pas pouvoir glisser un lien « javascript: »."""
    url = str(url or "").strip()
    return url if re.match(r"https?://", url, re.I) else ""


def titre_normalise(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", t)[:150]


def doi_propre(doi: str | None) -> str:
    if not doi:
        return ""
    doi = str(doi).strip().lower()
    doi = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", doi)
    return doi if doi.startswith("10.") else ""


# ---------------------------------------------------------------- filtrage par mots-clés
def _motif(terme: str) -> re.Pattern:
    # espaces et tirets interchangeables : "gut-brain" = "gut brain" = "gut–brain"
    # astérisque final = troncature : "alexithymi*" = alexithymia, alexithymic…
    terme = terme.lower().strip()
    tronque = terme.endswith("*")
    morceaux = [re.escape(m) for m in re.split(r"[\s\-‐–]+", terme.rstrip("*")) if m]
    t = r"[\s\-‐–]*".join(morceaux)
    fin = "" if tronque else r"(?![a-z0-9])"
    return re.compile(rf"(?<![a-z0-9]){t}{fin}")


_cache_motifs: dict[str, tuple[list[str], re.Pattern]] = {}


def contient(texte: str, terme: str) -> bool:
    if terme not in _cache_motifs:
        morceaux = [m for m in re.split(r"[\s\-‐–]+", terme.lower().strip().rstrip("*")) if m]
        _cache_motifs[terme] = morceaux, _motif(terme)
    morceaux, motif = _cache_motifs[terme]
    for m in morceaux:            # chaque mot doit être là tel quel : ce test évite presque toutes les
        if m not in texte:        # recherches par motif, 100 fois plus lentes (site construit 5 fois plus vite)
            return False
    return bool(motif.search(texte))


def themes_correspondants(article: dict, themes: list[dict]) -> list[str]:
    """Thèmes (ou étiquettes) dont chaque groupe a au moins un terme dans l'article.
    Options (étiquettes) :
      titre_seulement: true => `groupes` cherchés uniquement dans le titre
      sauf: [termes]        => annule la correspondance de `groupes` si l'un est présent
      titre: [[...]]        => groupes cherchés dans le titre, qui suffisent seuls (et ignorent `sauf`)"""
    titre = (article.get("titre") or "").lower()
    texte = (f"{titre} {article.get('resume', '')} "
             f"{' '.join(article.get('mots_cles') or [])}").lower()
    tous = lambda groupes, cible: bool(groupes) and all(any(contient(cible, t) for t in g) for g in groupes)
    ids = []
    for th in themes:
        ok = tous(th["_groupes"], titre if th.get("titre_seulement") else texte)
        if ok and th.get("sauf") and any(contient(texte, t) for t in th["sauf"]):
            ok = False
        if not ok and th.get("_groupes_titre"):
            ok = tous(th["_groupes_titre"], titre)
        if ok:
            ids.append(th["id"])
    return ids


def interet(article: dict, cfg: dict, etiquettes: list[str] | None = None) -> float:
    """Intérêt d'un article pour le lecteur, d'après SES mots-clés (section `interet` de config.yaml) :
    points par thème prioritaire, par étiquette, malus pour les études animales."""
    reg = cfg.get("interet") or {}
    poids = reg.get("themes")
    if poids is None:   # ancien réglage
        poids = {t: 2 for t in (cfg.get("ia") or {}).get("themes_prioritaires", [])}
    if etiquettes is None:
        etiquettes = themes_correspondants(article, cfg.get("etiquettes", []))
    score = sum(poids.get(t, 0) for t in article.get("themes", []))
    # plafond : un texte bavard qui coche toutes les étiquettes ne doit pas tout écraser
    n_etiq = min(len([e for e in etiquettes if e != "animal"]), reg.get("etiquettes_max", 3))
    score += reg.get("etiquette", 1) * n_etiq
    if "animal" in etiquettes:
        score += reg.get("animal", -3)
    return score


def bonus_serieux(article: dict, info_revue: dict | None, cfg: dict) -> float:
    """Sérieux de la source : notoriété de la revue (niveau 1 à 3), malus preprint / source inconnue."""
    reg = (cfg.get("interet") or {}).get("serieux") or {}
    if article.get("preprint"):
        return reg.get("preprint", -1)
    if article.get("essai_registre"):
        return 0
    niv = (info_revue or {}).get("niveau") or 0
    return {3: reg.get("revue_reference", 1), 2: reg.get("revue_etablie", 0.5),
            1: reg.get("revue_peu_citee", 0)}.get(niv, reg.get("inconnue", -0.5))


def est_exclu(article: dict, exclure: list[str]) -> bool:
    titre = (article.get("titre") or "").lower()
    return any(contient(titre, t) for t in exclure or [])


# ---------------------------------------------------------------- article
def nouvel_article(**champs) -> dict:
    a = {
        "id": "", "titre": "", "resume": "", "auteurs": [], "revue": "", "date": "",
        "doi": "", "pmid": "", "pmcid": "", "nct": "", "url": "", "url_libre": "",
        "types": [], "preprint": False, "retracte": False, "essai_registre": False,
        "sources": [], "themes": [], "ajoute_le": aujourd_hui().isoformat(), "fiche": None,
    }
    a.update({k: v for k, v in champs.items() if v not in (None, "")})
    a["doi"] = doi_propre(a["doi"])
    a["titre"] = nettoyer(a["titre"]).rstrip(".")
    a["resume"] = nettoyer(a["resume"])
    a["auteurs"] = [nettoyer(x) for x in a["auteurs"] if x][:12]
    a["url"], a["url_libre"] = url_sure(a["url"]), url_sure(a["url_libre"])
    signaler(a)
    if not a["url"]:
        if a["doi"]:
            a["url"] = f"https://doi.org/{a['doi']}"
        elif a["pmid"]:
            a["url"] = f"https://pubmed.ncbi.nlm.nih.gov/{a['pmid']}/"
    return a


SERVEURS_PREPRINTS = re.compile(
    r"\b(biorxiv|medrxiv|arxiv|psyarxiv|research square|preprints\.org|ssrn|osf preprints|authorea)\b", re.I)
# Avis publiés à propos d'un autre article : ce ne sont pas des études.
_CORRECTION = re.compile(r"^\W*((author|publisher)('?s)? correction\b|corrections?\s*(:|to\b)|corrigend(um|a)\b|errat(um|a)\b)", re.I)
_RETRACTATION = re.compile(r"^\W*(retraction( note| notice)?\s*(:|of\b|to\b)|(notice|statement) of retraction\b|"
                           r"(editorial )?expression of concern\b)", re.I)
_RETRACTE = re.compile(r"^\W*(retracted( article)?\s*[:\])]|withdrawn\s*[:\])])", re.I)


def preprint_declare(a: dict) -> bool:
    """Preprint d'après son type (PubMed indexe aussi des preprints) ou son serveur."""
    revue = a.get("revue") or ""
    if SERVEURS_PREPRINTS.search(revue):
        return True
    if "pubmed" in (a.get("sources") or []) and revue:      # une vraie revue l'a publié depuis
        return False
    return "preprint" in {str(t).lower() for t in a.get("types") or []}


def avis(a: dict) -> str:
    """« correction », « rétractation » (avis sur un autre article), ou "" pour un vrai article."""
    types = {str(t).lower() for t in a.get("types") or []}
    titre = a.get("titre") or ""
    if types & {"retraction of publication", "expression of concern"} or _RETRACTATION.search(titre):
        return "rétractation"
    if "published erratum" in types or _CORRECTION.search(titre):
        return "correction"
    return ""


def signaler(a: dict) -> dict:
    """Signalements déductibles de l'article lui-même : preprint, article rétracté."""
    a["preprint"] = bool(a.get("preprint")) or preprint_declare(a)
    a["retracte"] = bool(a.get("retracte")) or bool(_RETRACTE.search(a.get("titre") or ""))
    return a


def empreinte(texte: str | None) -> str:
    """Signature courte d'un abstract : dit si une fiche IA a été écrite sur une version périmée."""
    return hashlib.sha1(re.sub(r"\W+", "", texte or "").lower().encode("utf-8")).hexdigest()[:8]


def cles(a: dict) -> list[str]:
    k = []
    if a.get("doi"):
        k.append("doi:" + a["doi"])
    if a.get("pmid"):
        k.append("pmid:" + str(a["pmid"]))
    if a.get("nct"):
        k.append("nct:" + a["nct"])
    tn = titre_normalise(a.get("titre", ""))
    if len(tn) > 25:
        k.append("t:" + tn)
    if not k and a.get("url"):          # dernier recours (titre court, sans identifiant) : l'adresse
        k.append("u:" + a["url"])
    return k


def fusionner(dest: dict, src: dict) -> dict:
    """Complète `dest` avec les informations de `src` sans rien perdre."""
    # version publiée : indexée par PubMed sans être un preprint (PubMed indexe aussi des preprints)
    publie = any("pubmed" in (x.get("sources") or []) and not preprint_declare(x) for x in (dest, src))
    preprint = any(x.get("preprint") or preprint_declare(x) for x in (dest, src))
    if publie and SERVEURS_PREPRINTS.search(dest.get("revue") or "") and src.get("revue"):
        dest["revue"] = src["revue"]
    for champ in ("doi", "pmid", "pmcid", "nct", "revue", "date", "url_libre", "revue_oa"):
        if not dest.get(champ) and src.get(champ):
            dest[champ] = src[champ]
    if len(src.get("resume", "")) > len(dest.get("resume", "")) + 40:
        fiche = dest.get("fiche")
        if fiche and fiche.get("verdict") and dest.get("resume"):
            fiche.setdefault("abstract", empreinte(dest["resume"]))   # fiche écrite sur l'ancien abstract
        dest["resume"] = src["resume"]
    if len(src.get("auteurs", [])) > len(dest.get("auteurs", [])):
        dest["auteurs"] = src["auteurs"]
    if "pubmed.ncbi" in src.get("url", "") and not dest.get("url"):
        dest["url"] = src["url"]
    for liste in ("types", "sources", "themes"):
        dest[liste] = sorted(set(dest.get(liste, [])) | set(src.get(liste, [])))
    dest["retracte"] = dest.get("retracte") or src.get("retracte", False)
    dest["preprint"] = preprint and not publie
    if publie:
        dest["types"] = [t for t in dest["types"] if str(t).lower() != "preprint"]
    if not dest.get("fiche") and src.get("fiche"):
        dest["fiche"] = src["fiche"]
    return dest


class Base:
    """Ensemble d'articles dédoublonnés (DOI, PMID, NCT ou titre)."""

    def __init__(self, articles: list[dict] | None = None):
        self.articles: list[dict] = []
        self.index: dict[str, dict] = {}
        for a in articles or []:
            self.ajouter(a)

    def ajouter(self, a: dict) -> bool:
        """Retourne True si l'article est nouveau."""
        existant = next((self.index[k] for k in cles(a) if k in self.index), None)
        if existant:
            fusionner(existant, a)
            for k in cles(existant):
                self.index[k] = existant
            return False
        if not a.get("id"):
            a["id"] = (cles(a) or ["x:" + str(len(self.articles))])[0]
        self.articles.append(a)
        for k in cles(a):
            self.index[k] = a
        return True
