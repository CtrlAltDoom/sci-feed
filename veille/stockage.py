"""La base d'articles sur le disque, découpée par mois d'ajout : data/articles/AAAA-MM.json.

Un seul fichier (data/articles.json, ancien format) aurait fini par dépasser les 100 Mo que GitHub
accepte, et chaque passage le réécrivait en entier. Ici, seuls les mois qui changent sont réécrits.
Un mois de plus de TAILLE_MAX est coupé : AAAA-MM.json (le plus ancien), puis AAAA-MM-02.json…

Rien ne doit pouvoir se perdre :
- lecture : les deux formats, même présents ensemble (réunis) ; un fichier illisible arrête tout
  (BaseIllisible), car une base partielle enregistrée ensuite effacerait le reste ;
- écriture : tout est d'abord écrit à côté (*.nouveau) et relu, puis un journal dit quoi mettre en
  place. Coupure avant le journal : l'ancienne base est intacte. Coupure après : la mise en place
  est terminée à la lecture suivante. L'ancien fichier unique n'est retiré qu'à la toute fin ;
- deux workflows qui enregistrent en même temps : voir reunir(), appelé par .github/pousser-data.sh."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from .core import Base, cles, empreinte, fusionner, log, signaler

TAILLE_MAX = 20_000_000          # octets par fichier (GitHub avertit à 50 Mo et bloque à 100)
JOURNAL = "_en-cours.json"
TEXTES_COURTS = ("titre_court", "conclusion_simple")      # écrits aussi par les notifications
_NOM = re.compile(r"(\d{4}-\d{2}|sans-date)(-\d{2})?\.json")


class BaseIllisible(RuntimeError):
    """Un fichier de la base est abîmé : on s'arrête, on n'enregistre surtout pas ce qui reste."""


def dossier(fichier: Path) -> Path:
    return fichier.with_suffix("")       # data/articles.json -> data/articles/


def _ordre(a: dict) -> tuple:
    return a.get("ajoute_le") or "", a.get("date") or ""


def _lire_liste(chemin: Path) -> list[dict]:
    try:
        d = json.loads(chemin.read_bytes().decode("utf-8"))
        if not isinstance(d, list) or not all(isinstance(a, dict) for a in d):
            raise ValueError("ce n'est pas une liste d'articles")
        return d
    except (OSError, ValueError) as ex:
        raise BaseIllisible(f"{chemin} est illisible ({ex}). Rien n'a été enregistré : reprendre la dernière "
                            f"bonne version de ce fichier dans l'historique du dépôt.") from ex


def _ecrire_sur(chemin: Path, octets: bytes):
    """Écriture atomique : le fichier est l'ancien ou le nouveau, jamais un morceau."""
    tmp = chemin.with_name(chemin.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(octets)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, chemin)


def fichiers(fichier: Path) -> list[Path]:
    """Fichiers mensuels, du plus récent au plus ancien."""
    d = dossier(fichier)
    if not d.is_dir():
        return []
    return sorted((p for p in d.glob("*.json") if _NOM.fullmatch(p.name)), key=lambda p: p.stem, reverse=True)


def _somme(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


def _terminer(fichier: Path):
    """Termine une mise en place interrompue (journal présent). Sans danger si on la refait."""
    d = dossier(fichier)
    journal = d / JOURNAL
    if not journal.exists():
        return
    try:
        j = json.loads(journal.read_text(encoding="utf-8"))
        poser, retirer, ancien = dict(j["poser"]), list(j["retirer"]), j["ancien"]
    except (OSError, ValueError, KeyError, TypeError) as ex:
        raise BaseIllisible(f"{journal} est illisible ({ex})") from ex
    for nom, somme in poser.items():     # tout vérifier avant de toucher à quoi que ce soit
        if somme not in (_somme(d / (nom + ".nouveau")), _somme(d / nom)):
            raise BaseIllisible(f"Enregistrement interrompu et incomplet : {d / nom} n'a pas le contenu attendu")
    for nom, somme in poser.items():
        if _somme(d / (nom + ".nouveau")) == somme:
            os.replace(d / (nom + ".nouveau"), d / nom)
    for nom in retirer:
        (d / nom).unlink(missing_ok=True)
    if ancien and _somme(fichier) == ancien:     # ancien format : seulement une fois les nouveaux en place
        fichier.unlink()
    journal.unlink()


def _completer(dest: dict, src: dict):
    """Deux versions du même article : `dest` l'emporte, `src` apporte tout ce qui lui manque."""
    fiche, autre = dest.get("fiche") or {}, src.get("fiche") or {}
    # écrite sur un abstract qui a changé depuis (toutes les fiches récentes portent l'empreinte du leur)
    perimee = lambda a: bool(a["fiche"].get("abstract")) and a["fiche"]["abstract"] != empreinte(a.get("resume"))
    if autre.get("verdict") and (not fiche.get("verdict") or (perimee(dest) and not perimee(src))):
        fiche = {**autre, **{k: fiche[k] for k in TEXTES_COURTS if fiche.get(k)}}
        if src.get("resume") and src["resume"] != dest.get("resume"):
            fiche.setdefault("abstract", empreinte(src["resume"]))
        dest["fiche"] = fiche
    elif fiche:                                                # deux fiches ne se mélangent pas
        fiche.update({k: autre[k] for k in TEXTES_COURTS if autre.get(k) and not fiche.get(k)})
    fusionner(dest, src)
    for k, v in src.items():
        # preprint, types : déjà décidés par fusionner() (un article publié ne redevient pas un preprint)
        if v and not dest.get(k) and k not in ("preprint", "types"):
            dest[k] = v


def unir(prioritaire: list[dict], autre: list[dict]) -> Base:
    """Tous les articles des deux listes ; pour un article commun, la première l'emporte."""
    base = Base(prioritaire)
    ids = {a.get("id"): a for a in base.articles}
    for a in autre:
        meme = ids.get(a.get("id")) or next((base.index[k] for k in cles(a) if k in base.index), None)
        if meme is None:
            base.ajouter(a)
            ids[a.get("id")] = a
        elif meme != a:
            _completer(meme, a)
            for k in cles(meme):
                base.index.setdefault(k, meme)
    return base


def charger(fichier: Path) -> Base:
    _terminer(fichier)
    mensuels = [a for p in fichiers(fichier) for a in _lire_liste(p)]
    ancien = _lire_liste(fichier) if fichier.exists() else []
    mensuels.sort(key=_ordre, reverse=True)
    for a in mensuels + ancien:
        signaler(a)
    if mensuels and ancien:
        # l'ancien fichier n'est revenu que si un workflow parti avec l'ancien code a enregistré après la
        # conversion : c'est lui le plus récent
        log.warning("Base : ancien et nouveau formats présents ensemble, les deux sont réunis")
        base = unir(ancien, mensuels)
        base.articles.sort(key=_ordre, reverse=True)
        return base
    return Base(mensuels or ancien)


def _texte(arts: list[dict]) -> bytes:
    return json.dumps(arts, ensure_ascii=False, indent=0).encode("utf-8")


def _decouper(articles: list[dict]) -> dict[str, bytes]:
    """Contenu de chaque fichier. Un mois trop gros est coupé en partant du plus ancien : les ajouts du
    jour ne touchent que le dernier morceau."""
    mois: dict[str, list[dict]] = {}
    for a in sorted(articles, key=_ordre, reverse=True):
        m = str(a.get("ajoute_le") or "")[:7]
        mois.setdefault(m if re.fullmatch(r"\d{4}-\d{2}", m) else "sans-date", []).append(a)
    sortie = {}
    for m, arts in mois.items():
        entier = _texte(arts)
        if len(entier) <= TAILLE_MAX:
            sortie[f"{m}.json"] = entier
            continue
        morceaux, taille = [[]], 0
        for a in reversed(arts):
            t = len(_texte([a]))
            if morceaux[-1] and taille + t > TAILLE_MAX:
                morceaux.append([])
                taille = 0
            morceaux[-1].append(a)
            taille += t
        for i, morceau in enumerate(morceaux, 1):
            sortie[f"{m}{'' if i == 1 else f'-{i:02d}'}.json"] = _texte(morceau[::-1])
    return sortie


def sauvegarder(base: Base, fichier: Path):
    _terminer(fichier)
    d = dossier(fichier)
    d.mkdir(parents=True, exist_ok=True)
    for reste in [*d.glob("*.nouveau"), *d.glob("*.tmp")]:     # coupure avant le journal : brouillons sans valeur
        reste.unlink()
    voulus = _decouper(base.articles)
    poser, retirer = {}, []
    for p in fichiers(fichier):
        if p.name not in voulus:
            _lire_liste(p)               # abîmé : on refuse de l'effacer (la base chargée était sans doute partielle)
            retirer.append(p.name)
    for nom, octets in voulus.items():
        p = d / nom
        if p.exists():
            if p.read_bytes() == octets:
                continue
            _lire_liste(p)
        _ecrire_sur(d / (nom + ".nouveau"), octets)
        if (d / (nom + ".nouveau")).read_bytes() != octets:
            raise OSError(f"{nom} : relecture différente de ce qui a été écrit")
        poser[nom] = hashlib.sha256(octets).hexdigest()
    if fichier.exists():
        _lire_liste(fichier)
    elif not poser and not retirer:
        return
    _ecrire_sur(d / JOURNAL, json.dumps({"poser": poser, "retirer": retirer, "ancien": _somme(fichier)}).encode("utf-8"))
    _terminer(fichier)


def reunir(fichier: Path, autre: Path, priorite_autre: bool):
    """Conflit entre deux workflows : réunit la base du dépôt et la copie `autre` (même disposition,
    fichier articles.json et/ou dossier articles/), au lieu de choisir l'une des deux."""
    ici, la = charger(fichier), charger(autre)
    a, b = (la, ici) if priorite_autre else (ici, la)
    base = unir(a.articles, b.articles)
    sauvegarder(base, fichier)
    log.info("Base réunie : %d articles (%d dans le dépôt, %d ici)", len(base.articles), len(ici.articles), len(la.articles))


def ancien_format(fichier: Path):
    """Avant un retour à l'ancien code, qui ne lit que data/articles.json et repartirait d'une base vide.
    Coupure en route : les deux formats sont présents, la lecture suivante les réunit."""
    base = charger(fichier)
    octets = _texte(sorted(base.articles, key=_ordre, reverse=True))
    if len(octets) > 95_000_000:
        raise OSError("la base dépasse 95 Mo : GitHub refuserait un fichier unique")
    if base.articles:
        _ecrire_sur(fichier, octets)
        if len(_lire_liste(fichier)) != len(base.articles):
            raise OSError(f"{fichier} : relecture différente de ce qui a été écrit")
        for p in fichiers(fichier):
            p.unlink()
        if dossier(fichier).is_dir() and not any(dossier(fichier).iterdir()):
            dossier(fichier).rmdir()
    log.info("Base remise en un seul fichier : %d articles", len(base.articles))


if __name__ == "__main__":     # python -m veille.stockage ancien-format, ou python -m veille.stockage reunir <copie/articles.json> ici|distante
    import logging
    import sys

    from .pipeline import FICHIER
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    if sys.argv[1:] == ["ancien-format"]:
        sys.exit(ancien_format(FICHIER))
    if len(sys.argv) != 4 or sys.argv[1] != "reunir" or sys.argv[3] not in ("ici", "distante"):
        sys.exit("usage : python -m veille.stockage reunir <copie/articles.json> ici|distante (ou : ancien-format)")
    reunir(FICHIER, Path(sys.argv[2]), priorite_autre=sys.argv[3] == "ici")
