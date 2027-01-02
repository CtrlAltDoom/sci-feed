"""Choix des articles du jour (notification du matin et audio) : le tri « Pour moi » classe une liste
que l'on parcourt ; ici il n'y a que cinq places, chacune doit valoir le dérangement.

Par rapport au tri de l'appli :
  - on n'interrompt pas pour un avis de correction, un jeu de données ou un article sans fiche lue ;
  - la pertinence donnée par l'IA est recentrée par modèle (certains notent tout 4, d'autres tout 2) ;
  - le type d'étude compte (essai randomisé, synthèse), le dépôt sans relecture pénalise ;
  - un bon article reste candidat une semaine : un jour riche n'enterre pas ses 6e et 7e ;
  - deux articles sur le même thème s'éloignent : cinq places, plusieurs sujets ;
  - si interet.apprentissage_matin vaut true (faux par défaut) : favoris et « Pas intéressé » ajustent un peu
    le score (veille/gouts.py), et une place sur cinq est gardée pour un article hors des habitudes.
    Attention, la liste choisie est publique (selection-du-jour.json) : elle laisse alors deviner les goûts.
Réglages : notifications (fenetre_jours, nombre) et interet (points par thème) dans config.yaml."""
from __future__ import annotations

import collections
import datetime as dt
import re

from . import gouts, revues
from .core import aujourd_hui, avis, themes_correspondants

FORTES = {"essai randomisé", "méta-analyse", "revue systématique"}
SOLIDES = {"essai non randomisé", "cohorte", "qualitative", "méthodes mixtes", "validation psychométrique"}
FAIBLES = {"revue narrative", "étude de cas", "protocole", "autre"}
_DONNEES = re.compile(r"^\W*(?:supplement\w* (?:material|data|file)|dataset|data (?:from|set))\b|\bdataset of\b", re.I)
_DEPOT = re.compile(r"zenodo|figshare|open science framework|mendeley data|ebooks|university|scholar|data ?bank", re.I)
_ANIMAL = re.compile(r"\b(?:drosophila|shrews?|macaques?|monkeys?|C57BL|chronic unpredictable mild stress|c\. elegans|"
                     r"pigs?|broilers?|chickens?|rabbits?|hamsters?)\b", re.I)


def _mots(titre: str) -> set[str]:
    return set(re.findall(r"[a-zà-ÿ]{4,}", (titre or "").lower()))


def proches(t1: str, t2: str) -> bool:
    """Même travail publié deux fois (preprint et article, dépôt et revue)."""
    a, b = _mots(t1), _mots(t2)
    return bool(a and b) and len(a & b) / len(a | b) > 0.5


def biais_modeles(articles: list[dict]) -> tuple[float, dict[str, float]]:
    """Moyenne générale des pertinences, et écart habituel de chaque modèle à cette moyenne.
    Un modèle peu vu est ramené vers la moyenne (comme s'il avait 20 notes moyennes de plus)."""
    notes = collections.defaultdict(list)
    for a in articles:
        f = a.get("fiche") or {}
        if f.get("pertinence") and f.get("modele") not in (None, "registre"):
            notes[f["modele"]].append(f["pertinence"])
    toutes = [x for v in notes.values() for x in v]
    if not toutes:
        return 3.0, {}
    m = sum(toutes) / len(toutes)
    return m, {k: (sum(v) + 20 * m) / (len(v) + 20) - m for k, v in notes.items()}


def _nom_revue(nom: str | None) -> str:
    nom = re.sub(r"\s*[(:=].*$", "", nom or "").lower().replace("&", "and")
    return re.sub(r"[^a-z0-9]+", " ", nom).strip().removeprefix("the ")


class Selecteur:
    def __init__(self, cfg: dict, articles: list[dict], infos: dict):
        self.cfg, self.infos = cfg, infos
        self.par_nom = {_nom_revue(v.get("nom")): v for v in infos.values() if v.get("type") == "journal"}
        self.moyenne, self.biais = biais_modeles(articles)
        self.poids = (cfg.get("interet") or {}).get("themes") or {}

    def info_revue(self, a: dict) -> dict | None:
        """La revue par son identifiant OpenAlex, sinon par son nom exact."""
        return revues.resume(self.infos.get(a.get("revue_oa") or "")) \
            or revues.resume(self.par_nom.get(_nom_revue(a.get("revue"))))

    def sujet(self, a: dict) -> tuple[float, str]:
        """Points d'intérêt et thème principal. Un thème compte moitié moins s'il n'est pas dans le titre."""
        titre = {"titre": a.get("titre", ""), "resume": "", "mots_cles": []}
        dans_titre = set(themes_correspondants(titre, self.cfg.get("themes", [])))
        points = sorted(((self.poids.get(t, 1) * (1 if t in dans_titre or t.startswith("m_") else 0.5), t)
                         for t in a.get("themes", [])), reverse=True)
        if not points:
            return 0.0, ""
        total = sum(p * c for (p, _), c in zip(points, (1, 0.5, 0.25)))
        etiquettes = [e for e in themes_correspondants(titre, self.cfg.get("etiquettes", [])) if e != "animal"]
        return total + 0.5 * min(2, len(etiquettes)), points[0][1]

    def score(self, a: dict, info: dict | None, jour: dt.date) -> tuple[float, str]:
        f = a.get("fiche") or {}
        total, theme = self.sujet(a)
        pertinence = f["pertinence"] - self.biais.get(f.get("modele"), 0) if f.get("pertinence") else self.moyenne
        total += pertinence - 3
        niveau, typ = (info or {}).get("niveau", 0), f.get("type_etude")
        if a.get("essai_registre"):
            total -= 1
        elif typ in FORTES:
            total += 1
        elif typ in SOLIDES:
            total += 0.5
        elif typ in FAIBLES and not (niveau == 3 and typ == "revue narrative"):
            total -= 0.5
        if a.get("preprint"):
            total -= 0.5
        elif not niveau and (not a.get("revue") or _DEPOT.search(a["revue"])):
            total -= 1.5
        else:
            total += {3: 0.5, 2: 0.25}.get(niveau, 0)
        age = (jour - dt.date.fromisoformat(a.get("ajoute_le") or jour.isoformat())).days
        return total - 0.2 * max(0, age), theme


def recevable(a: dict) -> bool:
    return not (a.get("retracte") or avis(a) or _DONNEES.search(a.get("titre") or "")
                or _ANIMAL.search(a.get("titre") or ""))


def gouts_du_lecteur(cfg: dict, base) -> dict | None:
    """Goûts appris, en mémoire seulement : jamais écrits, jamais dans les journaux (dépôt public)."""
    from . import notifications
    if not (cfg.get("interet") or {}).get("apprentissage_matin", False) or not notifications.etat_configure():
        return None
    try:
        return gouts.depuis_etat(base.articles, notifications.etat_appli(),
                                 lambda a: themes_correspondants(a, cfg.get("etiquettes", [])))
    except Exception:                    # état abîmé : le choix se fait sans (et sans rien dire du contenu)
        return None


def choisir(cfg: dict, base, deja: set[str], jour: dt.date | None = None) -> list[tuple[dict, dict | None, list[str]]]:
    """Les articles du jour : [(article, infos de la revue, étiquettes)], du plus au moins intéressant."""
    n = cfg.get("notifications", {})
    jour = jour or aujourd_hui()
    depuis = (jour - dt.timedelta(days=n.get("fenetre_jours", 7))).isoformat()
    inclure, exclure = set(n.get("inclure") or []), set(n.get("exclure") or [])
    s = Selecteur(cfg, base.articles, revues.charger())
    deja_titres = [a.get("titre", "") for a in base.articles if a["id"] in deja and a.get("ajoute_le", "") >= depuis]
    appris = gouts_du_lecteur(cfg, base)
    ecart = {}                           # id -> points ajoutés par les goûts appris
    candidats = []
    for a in base.articles:
        if a["id"] in deja or a.get("ajoute_le", "") < depuis or not recevable(a) \
                or (a.get("preprint") and n.get("sans_preprints")):
            continue
        e = themes_correspondants(a, cfg.get("etiquettes", []))
        ids = set(a.get("themes", [])) | set(e)
        if inclure and not ids & inclure or ids & exclure:
            continue
        info = s.info_revue(a)
        if (info or {}).get("niveau", 0) < n.get("revue_min", 0) \
                or ((a.get("fiche") or {}).get("niveau_preuve") or 0) < n.get("preuve_min", 0) \
                or any(proches(a.get("titre", ""), t) for t in deja_titres):
            continue
        note, theme = s.score(a, info, jour)
        ecart[a["id"]] = gouts.ajustement(appris, gouts.traits(a, e)) if appris else 0
        candidats.append((note + ecart[a["id"]], theme, a, info, e))
    # avec une fiche IA d'abord ; sans aucune fiche (IA en panne), on choisit quand même
    candidats = [c for c in candidats if (c[2].get("fiche") or {}).get("verdict")] or candidats
    choix, vus = [], collections.Counter()
    while candidats and len(choix) < n.get("nombre", 5):
        note = lambda c: c[0] - 0.75 * vus[c[1]]
        parmi = candidats
        if len(choix) % 5 == 4 and any(ecart.values()):     # contre la bulle : la 5e place ignore les goûts appris
            hors = [c for c in candidats if ecart[c[2]["id"]] <= 0]
            if hors:
                parmi, note = hors, lambda c: c[0] - ecart[c[2]["id"]] - 0.75 * vus[c[1]]
        meilleur = max(parmi, key=note)
        if len(choix) >= 3 and note(meilleur) < n.get("score_min", 2):
            break                        # mieux vaut trois bons articles que cinq dont deux de remplissage
        vus[meilleur[1]] += 1
        choix.append(meilleur[2:])
        titre = meilleur[2].get("titre", "")
        candidats = [c for c in candidats if c is not meilleur and not proches(c[2].get("titre", ""), titre)]
    return choix
