"""Notifications du matin via ntfy (appli gratuite Android / iOS, https://ntfy.sh).

Chaque matin : les N articles récents choisis par veille/selection.py,
avec un titre court et une conclusion simple rédigés par l'IA, envoyés sur le canal ntfy du lecteur.
Le nom du canal est dans le secret GitHub NTFY_TOPIC (jamais dans le dépôt public).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from urllib.parse import quote

import requests

from . import pipeline, revues, texte_integral
from .core import aujourd_hui, avis, bonus_serieux, interet, log, themes_correspondants
from .resume_ia import ChaineLLM, _extraire_json


def _fichier():
    return pipeline.DATA / "notifications.json"


def _etat() -> dict:
    f = _fichier()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"envoyes": {}}


def _sauver_etat(etat: dict):
    limite = (aujourd_hui() - dt.timedelta(days=90)).isoformat()
    etat["envoyes"] = {k: v for k, v in etat.get("envoyes", {}).items() if v >= limite}
    pipeline.DATA.mkdir(exist_ok=True)
    _fichier().write_text(json.dumps(etat, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- déjà vus dans l'appli
def etat_configure() -> bool:
    """L'état de l'appli est-il lisible ? Coffre privé (DONNEES_TOKEN) ou, à défaut, ancien gist
    de synchronisation (SYNC_GIST_ID)."""
    from . import coffre
    return coffre.configure() or bool(os.environ.get("SYNC_GIST_ID", "").strip())


gist_configure = etat_configure     # ancien nom


def etat_appli() -> dict | None:
    """Lus, favoris, masqués… de l'appli (None si illisible).

    Lus dans le coffre privé (veille/coffre.py, secret DONNEES_TOKEN). Tant que l'appli n'y a rien
    écrit (passage depuis l'ancien gist en cours), ou sans coffre, on lit l'ancien gist de
    synchronisation : secret (non listé) mais lisible sans jeton par qui connaît son identifiant,
    d'où le secret GitHub SYNC_GIST_ID, jamais dans le dépôt public."""
    from . import coffre
    if coffre.configure():
        try:
            _, texte = coffre.lire(coffre.SYNCHRO)
        except coffre.Illisible as ex:
            log.warning("État de l'appli (coffre privé) illisible : %s", ex)
            return None
        if texte is not None:
            try:
                return json.loads(texte or "{}")
            except ValueError as ex:
                log.warning("État de l'appli (coffre privé) abîmé : %s", ex)
                return None
        if not os.environ.get("SYNC_GIST_ID", "").strip():
            log.warning("Coffre privé encore vide : connectez l'appli au coffre (Personnaliser > Synchronisation)")
            return None
        log.info("Coffre privé encore vide : lecture de l'ancien gist de synchronisation")
    return _etat_gist()


def _etat_gist() -> dict | None:
    gist = os.environ.get("SYNC_GIST_ID", "").strip().rsplit("/", 1)[-1]
    if not gist:
        return None
    en_tetes = {"Accept": "application/vnd.github+json"}
    jeton = os.environ.get("GITHUB_TOKEN")     # quota d'appels plus large que l'accès anonyme
    try:
        url = f"https://api.github.com/gists/{gist}"
        r = requests.get(url, headers=dict(en_tetes, Authorization=f"Bearer {jeton}") if jeton else en_tetes, timeout=30)
        if jeton and r.status_code in (401, 403, 404):
            r = requests.get(url, headers=en_tetes, timeout=30)
        r.raise_for_status()
        fichier = (r.json().get("files") or {}).get("veille-synchro.json") or {}
        contenu = fichier.get("content", "")
        if fichier.get("truncated") and fichier.get("raw_url"):
            contenu = requests.get(fichier["raw_url"], timeout=30).text
        return json.loads(contenu or "{}")
    except Exception as ex:
        log.warning("État de l'appli (gist) illisible : %s", ex)
        return None


def deja_vus_dans_l_appli() -> set[str]:
    """Articles lus, favoris ou masqués dans l'appli. Sans coffre ni gist, ou si GitHub
    ne répond pas, rien n'est exclu (on ne bloque jamais l'envoi)."""
    if not etat_configure():
        return set()
    etat = etat_appli()
    if etat is None:
        log.warning("Notifications : état de l'appli illisible, rien n'est exclu")
        return set()
    vus = {k for cat in ("lus", "favoris", "masques") for k, v in (etat.get(cat) or {}).items() if v}
    log.info("Notifications : %d articles déjà vus dans l'appli (lus, favoris ou masqués)", len(vus))
    return vus


# ---------------------------------------------------------------- sélection
def score(a: dict, cfg: dict, info_revue: dict | None, etiquettes: list[str], recence: bool = True) -> float:
    """Même calcul que le tri « Pour moi » du site (web/app.js, scorePourMoi).
    recence=False : intérêt seul, sans l'effet de l'ancienneté (résumé de la semaine)."""
    s = interet(a, cfg, etiquettes) + bonus_serieux(a, info_revue, cfg)
    f = a.get("fiche") or {}
    if f.get("pertinence"):
        s += f["pertinence"] - 3
    if not recence:
        return s
    ajout = dt.date.fromisoformat(a.get("ajoute_le") or aujourd_hui().isoformat())
    try:
        ref = dt.date.fromisoformat((a.get("date") or "")[:10])
    except ValueError:
        ref = ajout
    ref = max(min(ref, ajout), ajout - dt.timedelta(days=30))
    age = max(0, (aujourd_hui() - ref).days)
    return s - age / ((cfg.get("interet") or {}).get("jours_par_point", 2))


def selectionner(cfg: dict, base, deja: set[str]) -> list[tuple[dict, dict | None, list[str]]]:
    """Les articles du jour (veille/selection.py) : notification du matin et audio."""
    from . import selection
    return selection.choisir(cfg, base, deja)


def selection_de_la_nuit(cfg: dict, base, envoyes: set[str], jour: dt.date):
    """Les articles choisis la nuit pour l'audio du jour (data/selection-du-jour.json), s'ils sont
    de ce jour : la notification parle alors exactement des mêmes. None sinon (choix habituel)."""
    from . import audio
    ids = audio.selection_enregistree(jour)
    if not ids:
        return None
    par_id = {a["id"]: a for a in base.articles}
    infos = revues.charger()
    choix = []
    for i in ids:
        a = par_id.get(i)
        if a is None or i in envoyes or a.get("retracte"):
            continue
        choix.append((a, revues.resume(infos.get(a.get("revue_oa") or "")),
                      themes_correspondants(a, cfg.get("etiquettes", []))))
    if choix:
        log.info("Notifications : %d articles choisis cette nuit (les mêmes que l'audio du jour)", len(choix))
    return choix or None


def audio_du_jour_en_ligne(cfg: dict, jour: dt.date) -> str:
    """Adresse du MP3 du jour sur le site, s'il y est déjà ; "" sinon (pas d'action « Écouter »)."""
    site = adresse_site(cfg)
    if not site:
        return ""
    url = site.rstrip("/") + f"/audio/jour-{jour.isoformat()}.mp3"
    try:
        r = requests.head(url, timeout=15, allow_redirects=True)
        return url if r.status_code == 200 else ""
    except requests.RequestException:
        return ""


# ---------------------------------------------------------------- résumé de la semaine
def resume_semaine(cfg: dict, base, etat: dict, maintenant: dt.datetime, essai: bool = False,
                   livraison: dt.datetime | None = None) -> int:
    """Le jour choisi (dimanche par défaut) : les N articles les plus marquants des 7 derniers jours,
    en une seule notification, qui sonne à la même heure que celles du matin (livraison). Sans IA (titres courts et verdicts déjà rédigés) : rien de plus qui puisse casser."""
    n = cfg.get("notifications", {})
    h = n.get("hebdo") or {}
    maintenant = livraison or maintenant         # le jour qui compte est celui où elle sonne
    if not h.get("actif", True) or maintenant.weekday() != int(h.get("jour", 6)):
        return 0
    jour = maintenant.date().isoformat()
    if etat.get("dernier_hebdo") == jour and not essai:
        return 0
    masques: set[str] = set()
    if etat_configure():
        masques = {k for k, v in ((etat_appli() or {}).get("masques") or {}).items() if v}
    depuis = (aujourd_hui() - dt.timedelta(days=7)).isoformat()
    infos = revues.charger()
    exclure = set(n.get("exclure") or [])
    candidats = []
    for a in base.articles:
        if a.get("ajoute_le", "") < depuis or a.get("retracte") or avis(a) or a["id"] in masques \
                or (a.get("preprint") and n.get("sans_preprints")):
            continue
        e = themes_correspondants(a, cfg.get("etiquettes", []))
        if (set(a.get("themes", [])) | set(e)) & exclure:
            continue
        info = revues.resume(infos.get(a.get("revue_oa") or ""))
        candidats.append((score(a, cfg, info, e, recence=False), a))
    if not candidats:
        return 0
    candidats.sort(key=lambda x: x[0], reverse=True)
    lignes = []
    for i, (_, a) in enumerate(candidats[:int(h.get("nombre", 10))], 1):
        f = a.get("fiche") or {}
        ligne = f"{i}. {f.get('titre_court') or _couper(a.get('titre', ''), 80)}"
        phrase = f.get("conclusion_simple") or f.get("verdict")
        lignes.append(ligne + (f"\n   {_couper(phrase, 110)}" if phrase else ""))
    titre = f"SciFeed Prime : les {len(lignes)} articles de la semaine"
    corps = "\n".join(lignes)
    if essai:
        print(f"\n[{titre}]\n{corps}")
        return 1
    from . import bilans, sante
    clic = bilans.lien_liste(adresse_site(cfg), "semaine", [a for _, a in candidats[:len(lignes)]])
    if sante.envoyer_ntfy(cfg, titre, corps, int(h.get("priorite", 3)), ["calendar"], clic, livraison):
        etat["dernier_hebdo"] = jour
        _sauver_etat(etat)
        log.info("Résumé de la semaine envoyé (%d articles).", len(lignes))
        return 1
    return 0


# ---------------------------------------------------------------- textes courts (IA)
CONSIGNES = """Tu prépares des notifications de téléphone pour un {profil}
Pour chaque article, à partir de l'abstract UNIQUEMENT, rédige en français :
- "titre_court" : 50 caractères maximum. Le sujet et la population, clairement, sans jargon inutile ni sigle obscur.
- "conclusion_simple" : UNE phrase de 140 caractères maximum. Pas le résultat chiffré, mais ce que l'on peut en conclure
  en pratique, au vu des résultats ET des limites. Aucun chiffre. Nuance si l'étude est petite, préliminaire ou
  sans groupe contrôle (« à confirmer », « piste »). N'affirme jamais plus que l'abstract.
Réponds par un SEUL objet JSON : {{"items": [{{"id": "...", "titre_court": "...", "conclusion_simple": "..."}}]}}"""


def _couper(texte: str, maxi: int) -> str:
    texte = re.sub(r"\s+", " ", (texte or "")).strip()
    return texte if len(texte) <= maxi else texte[:maxi - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def textes_courts(cfg: dict, articles: list[dict], client=None) -> bool:
    """Complète fiche.titre_court / fiche.conclusion_simple des articles qui n'en ont pas (un seul appel)."""
    a_faire = [a for a in articles if len(a.get("resume", "")) >= 200
               and not ((a.get("fiche") or {}).get("conclusion_simple"))]
    if not a_faire:
        return False
    ia = cfg.get("ia", {})
    client = client or ChaineLLM(ia)
    if not client.cle and "localhost" not in client.url:
        return False
    par_id = {f"a{i}": a for i, a in enumerate(a_faire)}
    texte = "\n\n".join(f"### id: {k}\nTitre : {a['titre']}\nAbstract : {a['resume'][:3000]}" for k, a in par_id.items())
    systeme = CONSIGNES.format(profil=ia.get("profil_lecteur", "").strip())
    for essai in range(2):
        try:
            contenu, modele = client.completer(systeme, texte)
            items = _extraire_json(contenu).get("items", [])
            break
        except Exception as ex:
            log.warning("Notifications : textes courts en échec (%s)", ex)
            items = []
    for it in items:
        a = par_id.get(str(it.get("id", "")).strip())
        if a is None or not it.get("conclusion_simple"):
            continue
        a["fiche"] = a.get("fiche") or {}
        a["fiche"]["titre_court"] = _couper(it.get("titre_court", ""), 60)
        a["fiche"]["conclusion_simple"] = _couper(it.get("conclusion_simple", ""), 180)
    return bool(items)


# ---------------------------------------------------------------- mise en forme et envoi
def _points(n: int) -> str:
    return "●" * n + "○" * (3 - n) if n else ""


def lien_article(site: str, ident: str) -> str:
    """Adresse qui ouvre l'appli sur la carte de cet article, dépliée (suivreArticle dans web/app.js)."""
    return f"{site}#article={quote(ident, safe='')}"


def contenu(a: dict, info: dict | None, etiquettes: list[str]) -> tuple[str, str]:
    from .site import type_etude
    f = a.get("fiche") or {}
    titre = f.get("titre_court") or _couper(a.get("titre", ""), 80)
    if "animal" in etiquettes:
        titre = "🐁 " + titre
    phrase = f.get("conclusion_simple") or f.get("verdict") or ""
    et = type_etude(a)
    population = f.get("population") or ""
    if population.strip().lower() in ("null", "none", "non précisé", "n/a"):
        population = ""
    repere = " · ".join(x for x in [
        " · ".join([et["type"]] + et["details"][:2]).strip(" ·"),
        _couper(population, 40),
        f"{_couper(a.get('revue', ''), 40)} {_points((info or {}).get('niveau', 0))}".strip(),
        "preprint non relu" if a.get("preprint") else "",
        "lu en texte intégral" if texte_integral.valable(f, a) else "",
    ] if x)
    return titre, "\n".join(x for x in [phrase, repere] if x)


def adresse_site(cfg: dict) -> str:
    if cfg.get("site_url"):
        return cfg["site_url"]
    depot = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in depot:
        proprio, nom = depot.split("/", 1)
        return f"https://{proprio.lower()}.github.io/{nom}/"
    return ""


def envoyer(cfg: dict, messages: list[dict], a_partir_de: dt.datetime | None = None):
    """Envoie sur ntfy. a_partir_de : livraison programmée (ntfy garde les messages et les fait
    sonner à cette heure-là, jusqu'à 3 jours à l'avance sur ntfy.sh)."""
    n = cfg.get("notifications", {})
    serveur = n.get("serveur", "https://ntfy.sh").rstrip("/")
    canal = os.environ.get("NTFY_TOPIC", "")
    en_tetes = {"Authorization": f"Bearer {os.environ['NTFY_TOKEN']}"} if os.environ.get("NTFY_TOKEN") else {}
    priorite = int(n.get("priorite", 3))
    for m in messages:
        m = dict(m, topic=canal, priority=priorite)
        if a_partir_de is not None:
            m["delay"] = str(int(a_partir_de.timestamp()))
        r = requests.post(serveur, json=m, headers=en_tetes, timeout=30)
        r.raise_for_status()
        time.sleep(1)


def collecte_ce_matin(cfg: dict, maintenant: dt.datetime) -> bool:
    """La collecte du jour a-t-elle fini à temps pour les notifications de ce matin ?"""
    if not pipeline.collecte_du_jour_faite(cfg, maintenant):
        return False
    fin = dt.datetime.fromisoformat(pipeline._etat()["derniere_collecte"])
    if fin.tzinfo is None:
        fin = fin.replace(tzinfo=dt.timezone.utc)
    return fin.astimezone(maintenant.tzinfo).strftime("%H:%M") <= \
        cfg.get("notifications", {}).get("matin_jusqua", "09:00")


def moment_de_livraison(cfg: dict, maintenant: dt.datetime) -> dt.datetime | None:
    """Mode « programmer_a » : quand les notifications doivent sonner sur le téléphone.
    Les tâches GitHub partent souvent avec 10 à 20 h de retard : au lieu d'envoyer à l'heure où la
    tâche tourne, on confie les messages à ntfy, qui les fait sonner à l'heure choisie.
      - avant l'heure programmée (la nuit, ou 6 h 30) : ce matin à cette heure-là ;
      - le matin, entre cette heure et « matin_jusqua » (9 h) : tout de suite (None) ;
      - plus tard, si la collecte du jour a fini après 9 h (ou pas du tout) : demain matin ;
      - plus tard, collecte faite à temps ce matin mais rien d'envoyé : tout de suite jusqu'à midi
        (« rattraper_jusqua »), demain matin ensuite."""
    n = cfg.get("notifications", {})
    h, m = (int(x) for x in n["programmer_a"].split(":"))
    heure = maintenant.strftime("%H:%M")
    ce_matin = maintenant.replace(hour=h, minute=m, second=0, microsecond=0)
    if maintenant < ce_matin:
        return ce_matin
    if heure <= n.get("matin_jusqua", "09:00"):
        return None
    if collecte_ce_matin(cfg, maintenant) and heure <= n.get("rattraper_jusqua", "12:00"):
        return None
    demain = maintenant.date() + dt.timedelta(days=1)
    return dt.datetime.combine(demain, dt.time(h, m), tzinfo=maintenant.tzinfo)


def _point_dossiers(cfg: dict, base, etat: dict, jour: dt.date, livraison: dt.datetime | None, vus: set[str], essai: bool):
    """Point du lundi sur les dossiers de preuves : une notification au plus, à la même heure que les autres,
    envoyée après elles (si elle échoue, rien d'autre n'est perdu ; elle repartira le lundi suivant)."""
    try:
        from . import dossiers
        nouvel_etat = json.loads(json.dumps(etat))
        m = dossiers.point_du_lundi(cfg, base, nouvel_etat, jour, vus, essai)
        if not m:
            return
        ancre = m.pop("ancre")
        if essai:
            print(f"\n[{m['title']}]\n{m['message']}")
            return
        site = adresse_site(cfg)
        envoyer(cfg, [dict(m, tags=["card_index_dividers"], **({"click": site + ancre} if site else {}))], livraison)
        etat.update(nouvel_etat)
        _sauver_etat(etat)
        log.info("Point du lundi sur les dossiers : envoyé.")
    except Exception as ex:
        log.warning("Point du lundi sur les dossiers en échec : %s", ex)


def notifier(cfg: dict, essai: bool = False, forcer: bool = False, client=None,
             maintenant: dt.datetime | None = None) -> int:
    n = cfg.get("notifications", {})
    if not n.get("actif", True) and not forcer:
        return 0
    if not os.environ.get("NTFY_TOPIC") and not essai:
        log.warning("Notifications : pas de canal (secret NTFY_TOPIC) : rien envoyé.")
        return 0
    etat = _etat()
    # fenêtre horaire (les tâches GitHub partent en retard et ignorent l'heure d'été : on vérifie ici)
    if maintenant is None:
        try:
            from zoneinfo import ZoneInfo
            maintenant = dt.datetime.now(ZoneInfo(n.get("fuseau", "Europe/Paris")))
        except Exception:
            maintenant = dt.datetime.now()
    heure = maintenant.strftime("%H:%M")
    livraison = None            # None : tout de suite ; sinon heure programmée chez ntfy
    jour_envoi = maintenant.date()
    if n.get("programmer_a") and not (essai or forcer):
        livraison = moment_de_livraison(cfg, maintenant)
        if livraison is not None:
            jour_envoi = livraison.date()
        if (etat.get("dernier_envoi") or "") >= jour_envoi.isoformat():
            log.info("Notifications : celles du %s sont déjà envoyées ou programmées.", jour_envoi)
            return 0
        # collecte faite à temps et notifications du matin parties : la prochaine collecte est pour cette
        # nuit, on ne puise pas dans les restes du jour (sinon tout reste décalé d'un jour pour de bon)
        if jour_envoi > maintenant.date() and collecte_ce_matin(cfg, maintenant) \
                and etat.get("dernier_envoi") == maintenant.date().isoformat():
            log.info("Notifications : déjà envoyées ce matin, les suivantes après la collecte de cette nuit.")
            return 0
        if livraison is None:
            if not pipeline.collecte_du_jour_faite(cfg, maintenant) and heure < n.get("attendre_collecte_jusqua", "08:00"):
                log.info("Notifications : la collecte du jour n'est pas encore faite, on attend.")
                return 0
        elif jour_envoi > maintenant.date() and not pipeline.collecte_du_jour_faite(cfg, maintenant) \
                and heure < n.get("programmer_sans_collecte_des", "20:00"):
            log.info("Notifications de demain : on attend la collecte d'aujourd'hui pour les programmer.")
            return 0
    elif not (essai or forcer):
        if etat.get("dernier_envoi") == maintenant.date().isoformat():
            log.info("Notifications : déjà envoyées aujourd'hui.")
            return 0
        if not n.get("heure_min", "06:00") <= heure <= n.get("heure_max", "21:00"):
            log.info("Notifications : %s, hors de la plage %s-%s.", heure, n.get("heure_min", "06:00"), n.get("heure_max", "21:00"))
            return 0
        if not pipeline.collecte_du_jour_faite(cfg, maintenant) and heure < n.get("attendre_collecte_jusqua", "12:00"):
            log.info("Notifications : la collecte du jour n'est pas encore faite, on attend.")
            return 0

    base = pipeline.charger()
    try:
        resume_semaine(cfg, base, etat, maintenant, essai, livraison)
    except Exception as ex:           # le résumé de la semaine ne bloque jamais les notifications du jour
        log.warning("Résumé de la semaine en échec : %s", ex)
    try:
        from . import bilans
        bilans.du_mois(cfg, base, etat, maintenant, essai, livraison)
    except Exception as ex:
        log.warning("Bilan du mois en échec : %s", ex)
    vus = deja_vus_dans_l_appli() if n.get("ignorer_deja_vus", True) else set()
    if not n.get("quotidiennes", True):          # « Études du matin : aucune » : les résumés et les dossiers seulement
        _point_dossiers(cfg, base, etat, jour_envoi, livraison, vus, essai)
        if not essai:
            etat["dernier_envoi"] = jour_envoi.isoformat()
            _sauver_etat(etat)
        return 0
    exclus = set(etat.get("envoyes", {})) | vus
    choix = selection_de_la_nuit(cfg, base, set(etat.get("envoyes", {})), maintenant.date()) \
        or selectionner(cfg, base, exclus)
    if not choix:
        log.info("Notifications : aucun nouvel article à signaler.")
        _point_dossiers(cfg, base, etat, jour_envoi, livraison, vus, essai)
        return 0
    if textes_courts(cfg, [a for a, _, _ in choix], client):
        pipeline.sauvegarder(base)          # les textes courts servent aussi au site
    site = adresse_site(cfg)
    textes = [(a, *contenu(a, info, e)) for a, info, e in choix]
    # l'audio d'aujourd'hui parle des notifications d'aujourd'hui : pas de bouton sur celles de demain
    ecouter = audio_du_jour_en_ligne(cfg, maintenant.date()) if jour_envoi == maintenant.date() else ""
    action_audio = [{"action": "view", "label": "🎧 Écouter", "url": ecouter}] if ecouter else []

    if n.get("format", "par_article") == "resume":
        corps = "\n\n".join(f"{i}. {t}\n{m.splitlines()[0] if m else ''}" for i, (_, t, m) in enumerate(textes, 1))
        from .bilans import lien_liste
        messages = [{"title": f"SciFeed Prime : {len(textes)} article{'s' if len(textes) > 1 else ''} ce matin", "message": corps,
                     "click": lien_liste(site, "matin", [a for a, _, _ in textes]) or textes[0][0].get("url", ""), "tags": ["books"]}]
        if action_audio:
            messages[0]["actions"] = action_audio
    else:
        messages = []
        for a, t, m in reversed(textes):        # le plus pertinent arrive en dernier = en haut de la liste
            msg = {"title": t, "message": m, "click": lien_article(site, a["id"]) if site else a.get("url")}
            # toucher la notification : la fiche dans l'appli ; le bouton mène directement chez l'éditeur
            actions = ([{"action": "view", "label": "Lire l'article", "url": a["url"]}] if site and a.get("url") else []) + action_audio
            if actions:
                msg["actions"] = actions
            messages.append(msg)

    if essai:
        for m in messages:
            print(f"\n[{m['title']}]\n{m['message']}\n→ {m['click']}")
        _point_dossiers(cfg, base, etat, jour_envoi, livraison, vus, essai)
        return len(messages)
    envoyer(cfg, messages, livraison)
    for a, _, _ in choix:
        etat.setdefault("envoyes", {})[a["id"]] = jour_envoi.isoformat()
    etat["dernier_envoi"] = jour_envoi.isoformat()
    # liste envoyée ce jour-là : l'audio du jour en parle si la collecte arrive après les notifications
    etat["envoi_du_jour"] = {"jour": jour_envoi.isoformat(), "ids": [a["id"] for a, _, _ in choix]}
    _sauver_etat(etat)
    if livraison is not None:
        log.info("Notifications : %d programmée(s) pour le %s.", len(messages), livraison.strftime("%d/%m à %H:%M"))
    else:
        log.info("Notifications : %d envoyée(s).", len(messages))
    _point_dossiers(cfg, base, etat, jour_envoi, livraison, vus, essai)
    return len(messages)
