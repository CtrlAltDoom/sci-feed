"""Bilan du mois : une seule notification, au début du mois, avec ce que le mois écoulé a apporté de plus solide.

D'abord les recommandations et consensus officiels, puis les études au plus haut niveau de preuve.
Une étude d'un mois n'a presque pas de citations : on s'appuie sur ce qui se sait déjà, le type d'étude,
le niveau de preuve de la fiche, la revue et la place du sujet dans le titre. Aucun appel à l'IA ici :
les titres courts et les conclusions sont ceux des fiches déjà écrites.
Réglages : notifications.mensuel dans config.yaml, ou dans l'appli (reglages.bilan_mois)."""
from __future__ import annotations

import collections
import datetime as dt
import re
from urllib.parse import quote

from . import revues, selection
from .core import contient, log, themes_correspondants

POIDS = {"méta-analyse": 1.5, "revue systématique": 1.25, "essai randomisé": 1}      # preuves les plus fortes
GRANDES_REVUES = {"cohorte", "essai non randomisé"}      # admis seulement dans une revue de référence
ENVOI_JUSQU_AU = 5        # jour du mois : GitHub peut sauter un matin, le bilan part alors le suivant
OCTETS = 3500             # ntfy transforme en pièce jointe un message de plus de 4 096 octets

_TYPES_RECO = {"practice guideline", "guideline", "consensus statement", "consensus development conference",
               "consensus development conference, nih"}
_TYPES_NON = {"editorial", "letter", "comment", "news", "clinical trial protocol", "case-report"}
# PubMed ne range un article parmi les recommandations que des semaines après sa parution : le titre parle avant
_TITRE_RECO = re.compile(
    r"\b(?:clinical|practice|evidence-based|s[123]|joint|european|international|national|updated|20\d\d)\W+(?:\w+\W+){0,3}?guidelines?\b"
    r"|\bguidelines? (?:for|on|of|from|by)\b|\bconsensus (?:statements?|guidelines?|recommendations?|report|document)\b"
    r"|\b(?:expert|international|european|national|delphi) (?:\w+ ){0,2}?consensus\b|\bposition (?:statement|paper)\b"
    r"|\b(?:20\d\d|updated) (?:\w+ ){0,2}?recommendations\b|\brecommendations (?:of|from|by) the\b", re.I)
_TITRE_NON = re.compile(
    r"\b(?:protocol|adheren\w+|complian\w+|implement\w+|knowledge|awareness|apprais\w+|comment\w*|letter|editorial|review|"
    r"reporting|author guidelines|draft|concordance|uptake|survey|cross-sectional|trial|guideline-\w+|questionnaire|"
    r"interview items|criti\w+|quality of|according to|in light of|reflected in)\b", re.I)


def recommandation(a: dict) -> bool:
    """Recommandation ou consensus d'un groupe d'experts ou d'une société savante (et non un texte qui en parle)."""
    types = {str(t).lower() for t in a.get("types") or []}
    titre = a.get("titre") or ""
    if a.get("preprint") or a.get("essai_registre") or types & _TYPES_NON or re.search(r"\bprotocol\b", titre, re.I):
        return False
    return bool(types & _TYPES_RECO) or bool(_TITRE_RECO.search(titre) and not _TITRE_NON.search(titre))


def _themes_du_titre(a: dict, themes: list[dict]) -> bool:
    """Un thème de l'article est-il nommé dans son titre ? (sinon, il n'en parle souvent qu'en passant)"""
    from .core import DESIGNS_FORTS
    titre = (a.get("titre") or "").lower()
    for t in themes:
        if t["id"] in (a.get("themes") or []):
            groupes = [g for g in t.get("_groupes") or [] if g != DESIGNS_FORTS] + (t.get("_groupes_titre") or [])
            if any(contient(titre, mot) for g in groupes for mot in g):
                return True
    return False


def _masques() -> set[str]:
    from . import notifications
    etat = (notifications.etat_appli() or {}) if notifications.etat_configure() else {}
    return {k for k, v in (etat.get("masques") or {}).items() if v}


def _themes(cfg: dict) -> list[dict]:
    """Thèmes de config.yaml et thèmes ajoutés dans l'appli."""
    from . import notifications, sujets
    etat = notifications.etat_appli() if notifications.etat_configure() else None
    return list(cfg.get("themes", [])) + sujets.depuis_etat(etat, {t["id"] for t in cfg.get("themes", [])})


def choisir(cfg: dict, base, debut: dt.date, fin: dt.date) -> tuple[list[dict], list[dict]]:
    """(recommandations, études) ajoutées à la veille entre ces deux dates comprises, les plus marquantes d'abord."""
    n = cfg.get("notifications") or {}
    m = n.get("mensuel") or {}
    total, maxi_reco = int(m.get("nombre", 8)), int(m.get("recommandations", 3))
    exclure, masques, themes = set(n.get("exclure") or []), _masques(), _themes(cfg)
    s = selection.Selecteur(cfg, base.articles, revues.charger())
    vieux = (debut - dt.timedelta(days=180)).isoformat()         # une première collecte remonte parfois des textes anciens
    recos, etudes = [], []
    for a in base.articles:
        if not debut.isoformat() <= (a.get("ajoute_le") or "") <= fin.isoformat() or a["id"] in masques \
                or a.get("preprint") or a.get("essai_registre") or not selection.recevable(a) \
                or (a.get("date") or "9")[:10] < vieux or not _themes_du_titre(a, themes):
            continue
        if (set(a.get("themes") or []) | set(themes_correspondants(a, cfg.get("etiquettes", [])))) & exclure:
            continue
        f, niveau = a.get("fiche") or {}, (s.info_revue(a) or {}).get("niveau", 0)
        interet, theme = s.sujet(a)
        points = 0.5 * interet + {3: 1.5, 2: 0.5}.get(niveau, 0)
        if f.get("pertinence"):
            points += 0.5 * (f["pertinence"] - s.biais.get(f.get("modele"), 0) - 3)
        if recommandation(a):
            if niveau < 2 and not {str(t).lower() for t in a.get("types") or []} & _TYPES_RECO:
                continue                     # ni revue établie, ni classement par PubMed : seul le titre l'affirme
            recos.append((points, theme, a))
            continue
        typ = f.get("type_etude")
        if not f.get("verdict") or not (typ in POIDS or typ in GRANDES_REVUES and niveau == 3) or not niveau:
            continue
        points += POIDS.get(typ, 0) + 0.5 * ((f.get("niveau_preuve") or 3) - 3)
        if re.search(r"\b(?:pilot|feasibility|protocol|secondary analysis)\b", a.get("titre") or "", re.I):
            points -= 1
        etudes.append((points, theme, a))
    choisies = _varier(recos, min(maxi_reco, total))
    return choisies, _varier(etudes, total - len(choisies))


def _varier(candidats: list, combien: int) -> list[dict]:
    """Les meilleurs, sans laisser un seul thème prendre toute la place ni garder deux fois le même travail."""
    choix, vus = [], collections.Counter()
    while candidats and len(choix) < combien:
        meilleur = max(candidats, key=lambda c: c[0] - 0.5 * vus[c[1]])
        vus[meilleur[1]] += 1
        choix.append(meilleur[2])
        candidats = [c for c in candidats if c is not meilleur
                     and not selection.proches(c[2].get("titre", ""), meilleur[2].get("titre", ""))]
    return choix


def lien_liste(site: str, quoi: str, articles: list[dict]) -> str:
    """Adresse qui ouvre l'appli sur ces articles-là seulement (suivreListe dans web/app.js)."""
    return f"{site}#{quoi}=" + ",".join(quote(a["id"], safe="") for a in articles) if site else ""


def _mois(n: int) -> str:
    return ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août",
            "septembre", "octobre", "novembre", "décembre"][n - 1]


def message(cfg: dict, recos: list[dict], etudes: list[dict], mois: int) -> tuple[str, str, list[dict]]:
    """(titre, texte, articles cités). S'il est trop long pour ntfy, les dernières études sont laissées de côté."""
    from .notifications import _couper
    recos, etudes = list(recos), list(etudes)
    while True:
        lignes, i = [], 0
        for entete, liste in (("Recommandations et consensus", recos), ("Études les plus solides", etudes)):
            if liste:
                lignes.append(("\n" if lignes else "") + entete)
            for a in liste:
                i += 1
                f = a.get("fiche") or {}
                lignes.append(f"{i}. {f.get('titre_court') or _couper(a.get('titre', ''), 80)}")
                phrase = f.get("conclusion_simple") or f.get("verdict")
                if phrase:
                    lignes.append(f"   {_couper(phrase, 160)}")
                type_ = f["type_etude"] if a in etudes and f.get("type_etude") else ""
                repere = " · ".join(x for x in (type_, _couper(a.get("revue", ""), 40)) if x)
                if repere:
                    lignes.append(f"   {repere}")
        texte = "\n".join(lignes)
        if len(texte.encode("utf-8")) <= OCTETS or len(recos) + len(etudes) <= 1:
            return f"SciFeed Prime : bilan du mois ({_mois(mois)})", texte, recos + etudes
        (etudes or recos).pop()


def du_mois(cfg: dict, base, etat: dict, maintenant: dt.datetime, essai: bool = False,
            livraison: dt.datetime | None = None) -> int:
    """Envoie le bilan du mois précédent, une fois, entre le 1er et le 5. Sonne à la même heure que celles du matin."""
    from . import notifications, sante
    m = (cfg.get("notifications") or {}).get("mensuel") or {}
    jour = (livraison or maintenant).date()                       # le jour qui compte est celui où il sonne
    if not m.get("actif", False) or jour.day > ENVOI_JUSQU_AU:
        return 0
    if etat.get("dernier_mensuel") == jour.isoformat()[:7] and not essai:
        return 0
    fin = jour.replace(day=1) - dt.timedelta(days=1)
    recos, etudes = choisir(cfg, base, fin.replace(day=1), fin)
    if not recos and not etudes:
        log.info("Bilan du mois : rien d'assez solide ce mois-ci.")
        return 0
    titre, corps, articles = message(cfg, recos, etudes, fin.month)
    if essai:
        print(f"\n[{titre}]\n{corps}")
        return 1
    clic = lien_liste(notifications.adresse_site(cfg), "mois", articles)
    if sante.envoyer_ntfy(cfg, titre, corps, int(m.get("priorite", 3)), ["spiral_calendar"], clic, livraison):
        etat["dernier_mensuel"] = jour.isoformat()[:7]
        notifications._sauver_etat(etat)
        log.info("Bilan du mois envoyé (%d recommandations, %d études).", len(recos), len(articles) - len(recos))
        return 1
    return 0
