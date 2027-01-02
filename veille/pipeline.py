"""Orchestration : collecte -> dédoublonnage -> enrichissement -> sauvegarde."""
from __future__ import annotations

import datetime as dt
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor

from . import sante, stockage
from .core import RACINE, Base, Http, aujourd_hui, est_exclu, log, themes_correspondants
from .sources import clinicaltrials, europepmc, hal, openalex, pubmed, rss

DATA = RACINE / "data"
FICHIER = DATA / "articles.json"      # ancien format ; la base est dans data/articles/ (voir stockage.py)
ETAT = DATA / "etat.json"
SOURCES_API = {"pubmed": pubmed, "europepmc": europepmc, "openalex": openalex,
               "clinicaltrials": clinicaltrials, "hal": hal}
# OpenAlex (recherche avec racinisation) et ClinicalTrials.gov (recherche dans toute la fiche,
# y compris lieux et critères) renvoient beaucoup de bruit : leurs résultats sont refiltrés.
FILTRE_LOCAL = {"openalex", "clinicaltrials", "hal"}


def proteger_favoris(base: Base, etat: dict | None) -> set[str] | None:
    """Tient à jour la copie de secours des favoris et renvoie les identifiants à ne jamais effacer.

    `etat` : l'état de l'appli lu dans le coffre privé ou l'ancien gist (None si absent ou
    illisible). La copie est gardée dans le coffre privé (secret DONNEES_TOKEN) ou, à défaut, dans un
    gist secret à part (secret GIST_TOKEN), jamais dans le dépôt public (veille/favoris_secours.py). Un article y entre dès qu'il est favori, avec toute sa
    fiche ; il n'en sort que si l'appli dit explicitement qu'il a été retiré des favoris (retrait
    daté). Un état de l'appli vidé par accident (plus aucun favori) ne retire rien. Un favori de la
    copie absent de la base y est remis. Renvoie None si la copie existe mais est illisible : on
    n'efface alors rien."""
    from . import favoris_secours as secours
    repere, copie = None, {}
    if secours.configure():
        try:
            repere, copie = secours.lire()
        except secours.Illisible as ex:
            log.warning("Copie de secours des favoris illisible : %s", ex)
            sante.noter(favoris_erreur=str(ex)[:120])
            return None
    change = False
    favs: set[str] = set()
    if etat is not None:
        favs = {k for k, v in (etat.get("favoris") or {}).items() if v}
        retires = {h.split("|", 1)[1] for h in (etat.get("horo") or {}) if h.startswith("favoris|")} - favs
        if not favs and copie:
            log.warning("L'appli n'a plus aucun favori : la copie (%d) est gardée telle quelle", len(copie))
            retires = set()
        for k in retires & copie.keys():
            del copie[k]
            change = True
        for k in favs:
            a = next((x for x in base.articles if x.get("id") == k), None)
            if a is None:
                if k not in copie:
                    log.warning("Favori %s introuvable dans la base (déjà effacé ?)", k)
                continue
            if copie.get(k, {}).get("article") != a:
                copie[k] = {"depuis": copie.get(k, {}).get("depuis", aujourd_hui().isoformat()),
                            "article": json.loads(json.dumps(a))}
                change = True
    ids_base = {a.get("id") for a in base.articles}
    remis = 0
    for k, e in copie.items():
        if k not in ids_base and isinstance(e, dict) and e.get("article"):
            base.ajouter(json.loads(json.dumps(e["article"])))
            remis += 1
    if remis:
        log.warning("%d favoris absents de la base y ont été remis depuis la copie de secours", remis)
    if (change or secours.a_ecrire(repere)) and secours.configure():
        secours.ecrire(repere, copie)
    return set(copie) | favs


def purger(base: Base, limite: str) -> Base:
    """Efface les articles ajoutés avant `limite`, sauf les favoris de l'appli.

    Les favoris sont lus dans l'état de l'appli (coffre privé ou ancien gist) ET dans leur copie de
    secours (voir proteger_favoris). Au moindre doute, on n'efface rien ce jour-là : état de
    l'appli illisible, au contenu inattendu, ou sans aucun favori ; copie illisible."""
    from . import notifications   # import local : notifications dépend de pipeline
    etat = notifications.etat_appli() if notifications.etat_configure() else None
    if etat is not None and not isinstance(etat, dict):
        log.warning("État de l'appli (gist) inattendu : ignoré")
        etat = None
    proteges = proteger_favoris(base, etat)
    if not any(a.get("ajoute_le", "") < limite for a in base.articles):
        return base
    if proteges is None:
        log.warning("Purge des anciens articles reportée : copie de secours des favoris illisible")
        return base
    if notifications.etat_configure():
        if etat is None:
            log.warning("Purge des anciens articles reportée : favoris de l'appli illisibles")
            return base
        if not any(v for v in (etat.get("favoris") or {}).values()):
            log.warning("Purge des anciens articles reportée : l'appli n'a aucun favori (état vidé ?)")
            return base
    gardes = [a for a in base.articles if a.get("ajoute_le", "") >= limite or a["id"] in proteges]
    anciens_favoris = sum(1 for a in gardes if a.get("ajoute_le", "") < limite)
    log.info("Purge : %d anciens articles effacés, %d anciens favoris gardés",
             len(base.articles) - len(gardes), anciens_favoris)
    return Base(gardes)


def charger() -> Base:
    return stockage.charger(FICHIER)


def sauvegarder(base: Base, etat: dict | None = None):
    DATA.mkdir(exist_ok=True)
    stockage.sauvegarder(base, FICHIER)
    if etat is not None:
        ETAT.write_text(json.dumps(etat, ensure_ascii=False, indent=2), encoding="utf-8")


def _etat() -> dict:
    return json.loads(ETAT.read_text(encoding="utf-8")) if ETAT.exists() else {}


def collecte_du_jour_faite(cfg: dict, maintenant: dt.datetime | None = None) -> bool:
    """La collecte a-t-elle déjà tourné aujourd'hui (date du fuseau des notifications) ?"""
    try:
        from zoneinfo import ZoneInfo
        fuseau = ZoneInfo((cfg.get("notifications") or {}).get("fuseau", "Europe/Paris"))
        derniere = dt.datetime.fromisoformat(_etat().get("derniere_collecte") or "")
        if derniere.tzinfo is None:
            derniere = derniere.replace(tzinfo=dt.timezone.utc)
        maintenant = maintenant or dt.datetime.now(fuseau)
        if maintenant.tzinfo is None:
            maintenant = maintenant.replace(tzinfo=fuseau)
        return derniere.astimezone(fuseau).date() == maintenant.astimezone(fuseau).date()
    except Exception:
        return False


def enrichir(http: Http, base: Base, maxi: int = 40):
    """Complète l'abstract (et le PMID) des articles qui n'en ont pas, via Europe PMC."""
    a_faire = [a for a in base.articles if a.get("doi") and len(a.get("resume", "")) < 200
               and not a.get("essai_registre")][:maxi]
    # Europe PMC répond parfois en 20 s par requête : on interroge les DOI par lots de 20
    for i in range(0, len(a_faire), 20):
        lot = {a["doi"]: a for a in a_faire[i:i + 20]}
        requete = " OR ".join(f'DOI:"{d}"' for d in lot)
        try:
            data = http.get(europepmc.API, params={"query": requete, "format": "json",
                                                   "resultType": "core", "pageSize": 100}).json()
            for t in europepmc.analyser(data.get("resultList", {}).get("result", [])):
                a = lot.get(t.get("doi"))
                if a:
                    t["sources"] = a["sources"]  # ne pas compter Europe PMC comme source de veille
                    base.ajouter(t)
        except Exception as ex:
            log.debug("enrichissement (lot %d) : %s", i // 20, ex)
        time.sleep(0.2)


def fenetre(cfg: dict, etat: dict, source: str, jour: dt.date) -> int:
    """Jours à remonter pour cette source. Après une panne (de GitHub ou de la source), on repart de
    son dernier passage réussi, avec la même marge que d'habitude : aucun jour n'est perdu."""
    c = cfg["collecte"]
    normal = c.get("jours_glissants", 4)
    if not etat.get("derniere_collecte"):
        return c.get("jours_initiaux", 21)
    connues = set(etat.get("sources_ok") or {})
    if source not in connues and set(SOURCES_API) - {source} <= connues:      # source ajoutée depuis : première recherche
        return max(normal, c.get("jours_initiaux", 21))
    derniere = (etat.get("sources_ok") or {}).get(source) or etat["derniere_collecte"]
    try:
        absence = (jour - dt.date.fromisoformat(derniere[:10])).days
    except ValueError:
        return normal
    return max(normal, min(absence + normal - 1, c.get("jours_rattrapage_max", 30)))


def collecter(cfg: dict) -> int:
    http = Http(cfg.get("contact_email", ""))
    base = charger()
    etat = _etat()
    jour = aujourd_hui()
    c = cfg["collecte"]
    normal = c.get("jours_glissants", 4)
    recul = max([fenetre(cfg, etat, s, jour) for s in SOURCES_API] or [normal])
    depuis = jour - dt.timedelta(days=recul)
    themes, etat_lecteur = cfg.get("themes", []), None
    from . import notifications, sujets   # import local : notifications dépend de pipeline
    if notifications.etat_configure():    # sujets ajoutés dans l'appli (coffre privé ou gist)
        etat_lecteur = notifications.etat_appli()
        themes = sujets.ajouter_aux_themes(cfg, etat_lecteur)
    log.info("Collecte depuis le %s (%d thèmes)", depuis, len(themes))

    # les bases répondent en même temps (chacune à son rythme, thème après thème) : bien plus rapide la première fois
    def chercher(nom: str, module) -> tuple[list[dict], int]:
        recul = fenetre(cfg, etat, nom, jour)
        if recul > normal:
            log.info("  %s : fenêtre élargie à %d jours", nom, recul)
        # fenêtre plus longue = plus de résultats : le plafond suit, sinon les plus anciens manquent
        reglages = dict(cfg, collecte=dict(c, max_par_requete=min(
            1000, c.get("max_par_requete", 150) * max(1, math.ceil(recul / max(1, normal))))))
        h, trouves, echecs = Http(cfg.get("contact_email", "")), [], 0
        for th in themes:
            try:
                lot = module.collecter(reglages, h, th, jour - dt.timedelta(days=recul), jour)
            except Exception as ex:  # une source en panne ne bloque jamais les autres
                log.warning("  %s [%s] en échec : %s", nom, th["id"], ex)
                sante.noter_source(nom, echec=True)
                echecs += 1
                continue
            sante.noter_source(nom, recus=len(lot))
            if nom in FILTRE_LOCAL or th.get("perso"):   # sujets de l'appli : mêmes règles que dans l'appli
                # recherche plein texte trop large côté serveur : on revérifie les mots-clés du thème
                lot = [a for a in lot if themes_correspondants(a, [th])]
                log.info("    %s [%s] après filtrage local : %d", nom, th["id"], len(lot))
            for a in lot:
                a["themes"] = sorted(set(a["themes"]) | {th["id"]})
            trouves += lot
        return trouves, echecs

    recus = []
    actives = {nom: module for nom, module in SOURCES_API.items() if cfg["sources"].get(nom, {}).get("actif", False)}
    with ThreadPoolExecutor(max_workers=max(1, len(actives))) as fils:
        resultats = {nom: fils.submit(chercher, nom, module) for nom, module in actives.items()}
    for nom, r in resultats.items():                 # toujours dans le même ordre
        lot, echecs = r.result()
        recus += lot
        if not echecs:
            etat.setdefault("sources_ok", {})[nom] = jour.isoformat()
        else:                       # premier échec : on retient d'où il faudra repartir
            etat.setdefault("sources_ok", {}).setdefault(nom, (etat.get("derniere_collecte") or "")[:10])
    if cfg["sources"].get("rss", {}).get("actif", False):
        recus += rss.collecter(cfg, http, themes, depuis)

    nouveaux = 0
    for a in recus:
        if est_exclu(a, c.get("exclure")):
            continue
        if not a.get("libre"):
            a["themes"] = sorted(set(a["themes"]) | set(themes_correspondants(a, themes)))
        nouveaux += base.ajouter(a)

    enrichir(http, base)
    from . import libre, revues   # import local : ces modules dépendent de pipeline
    try:
        revues.completer(cfg, http, base)
    except Exception as ex:       # facultatif : ne bloque jamais la veille
        log.warning("Infos revues en échec : %s", ex)
    try:
        libre.completer(cfg, http, base)
    except Exception as ex:
        log.warning("Textes intégraux libres (Unpaywall) en échec : %s", ex)
    from . import retractions
    retractes = []
    try:
        retractes = retractions.verifier(cfg, http, base)
        retractions.alerter(cfg, retractes)
    except Exception as ex:       # facultatif : ne bloque jamais la veille
        log.warning("Vérification des rétractations en échec : %s", ex)
        for a in retractes:       # alerte non partie : on la retentera demain
            a["retracte"] = False
    from . import dossiers
    dossiers.suivre(cfg, http)    # nouvelles citations des études clés, une fois par semaine ; jamais d'erreur
    if notifications.etat_configure():    # dossiers par thème choisis dans l'appli (facultatifs), une recherche par semaine
        from . import dossiers_auto
        dossiers_auto.construire(cfg, http, etat_lecteur, themes)
    sante.noter(nouveaux=nouveaux)
    base = purger(base, (jour - dt.timedelta(days=c.get("conserver_jours", 180))).isoformat())
    etat["derniere_collecte"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    sauvegarder(base, etat)
    log.info("Collecte terminée : %d nouveaux, %d au total", nouveaux, len(base.articles))
    return nouveaux
