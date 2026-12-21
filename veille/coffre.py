"""Coffre privé : un petit dépôt GitHub PRIVÉ qui garde les données personnelles de l'appli.

On y trouve :
  - veille-synchro.json : lus, favoris, masqués, sujets et réglages de l'appli (écrit par l'appli) ;
  - favoris-secours.json : copie complète des favoris (écrite chaque nuit par la veille).

Contrairement à un gist « secret » (seulement non listé, lisible par qui a son adresse), un dépôt
privé n'est lisible qu'avec un jeton de son propriétaire. Le jeton (secret DONNEES_TOKEN) est un
jeton « fine-grained » limité à ce seul dépôt, avec le seul droit « Contents : lecture et écriture » :
il n'ouvre rien d'autre du compte. Chaque écriture est un commit : l'historique du coffre sert de
sauvegarde (on peut revenir à n'importe quel jour passé).

Le dépôt est, par défaut, <propriétaire de la veille>/sci-feed-donnees ; la variable COFFRE
(« compte/nom ») permet d'en choisir un autre. Sans DONNEES_TOKEN, rien de tout cela n'est utilisé
et l'ancien fonctionnement par gists (SYNC_GIST_ID, GIST_TOKEN) reste valable.
"""
from __future__ import annotations

import base64
import os

import requests

from .core import log

API = "https://api.github.com"
NOM_PAR_DEFAUT = "sci-feed-donnees"
SYNCHRO = "veille-synchro.json"
SECOURS = "favoris-secours.json"


class Illisible(Exception):
    """Le coffre n'a pas pu être lu (réseau, jeton refusé, contenu abîmé) : ne rien effacer."""


def jeton() -> str:
    return os.environ.get("DONNEES_TOKEN", "").strip()


def configure() -> bool:
    return bool(jeton() and depot())


def depot() -> str:
    """« compte/nom » du coffre."""
    choisi = os.environ.get("COFFRE", "").strip().strip("/")
    if choisi:
        return choisi if "/" in choisi else f"{os.environ.get('GITHUB_REPOSITORY_OWNER', '').strip()}/{choisi}"
    proprio = os.environ.get("GITHUB_REPOSITORY_OWNER", "").strip() or \
        os.environ.get("GITHUB_REPOSITORY", "").split("/")[0].strip()
    return f"{proprio}/{NOM_PAR_DEFAUT}" if proprio else ""


def _en_tetes() -> dict:
    return {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {jeton()}",
            "X-GitHub-Api-Version": "2022-11-28"}


def lire(nom: str) -> tuple[str | None, str | None]:
    """(sha, texte) du fichier `nom`, ou (None, None) s'il n'existe pas encore.
    Lève Illisible si le coffre ne répond pas, si le jeton est refusé ou si le dépôt est introuvable."""
    url = f"{API}/repos/{depot()}/contents/{nom}"
    try:
        r = requests.get(url, headers=_en_tetes(), timeout=30)
        if r.status_code == 404:
            # fichier absent… ou dépôt introuvable / invisible pour ce jeton : on distingue les deux
            d = requests.get(f"{API}/repos/{depot()}", headers=_en_tetes(), timeout=30)
            if d.status_code == 200:
                return None, None
            raise Illisible(f"coffre {depot()} introuvable ou inaccessible avec DONNEES_TOKEN (HTTP {d.status_code})")
        r.raise_for_status()
        info = r.json()
        if info.get("content"):
            texte = base64.b64decode(info["content"]).decode("utf-8")
        else:   # fichier de plus de 1 Mo : contenu brut demandé à part
            brut = requests.get(url, headers=dict(_en_tetes(), Accept="application/vnd.github.raw+json"), timeout=60)
            brut.raise_for_status()
            texte = brut.content.decode("utf-8")
        return info.get("sha"), texte
    except Illisible:
        raise
    except Exception as ex:
        raise Illisible(str(ex)) from ex


def ecrire(nom: str, texte: str, sha: str | None, message: str) -> str | None:
    """Écrit le fichier (un commit dans le coffre). Renvoie le nouveau sha, ou None en cas d'échec
    (on retentera la nuit suivante)."""
    corps = {"message": message, "content": base64.b64encode(texte.encode("utf-8")).decode("ascii")}
    if sha:
        corps["sha"] = sha
    try:
        r = requests.put(f"{API}/repos/{depot()}/contents/{nom}", headers=_en_tetes(), json=corps, timeout=60)
        r.raise_for_status()
        return ((r.json() or {}).get("content") or {}).get("sha") or sha
    except Exception as ex:
        log.warning("Coffre privé : %s non enregistré : %s", nom, ex)
        return None
