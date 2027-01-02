"""Ligne de commande.

    python -m veille tout        # collecte + fiches IA + site (ce que fait GitHub chaque jour, puis audio --jour)
    python -m veille collecter   # seulement la collecte
    python -m veille resumer     # seulement les fiches IA
    python -m veille audio       # seulement les MP3 des fiches (edge-tts, dossier audio/)
    python -m veille audio --jour  # idem, plus l'audio du jour (chaque nuit, après « tout »)
    python -m veille site        # seulement le site (dossier site/)
    python -m veille suivi       # essais et preprints publiés depuis ? (chaque semaine, workflow à part)
    python -m veille notifier    # notifications du matin (ntfy) ; --essai : affiche sans envoyer
    python -m veille tester-ia   # vérifie que chaque fournisseur IA répond (OpenRouter, Gemini, Mistral)
    python -m veille deja_collecte  # affiche fait=oui / fait=non (collecte du jour déjà faite ?)
    python -m veille reste_rattrapage  # affiche reste=N (articles sans fiche IA ; 0 si ia.rattrapage.auto: false)
"""
import argparse
import json
import logging
import os
import re
import sys

from .core import charger_config


def garde_proprietaire(cfg: dict):
    """Une copie de la veille de quelqu'un d'autre (modèle, fork) ne tourne pas avec ses thèmes et sa
    base : il faut d'abord lancer « Démarrer ma veille » (.github/workflows/demarrer.yml)."""
    proprio = str(cfg.get("proprietaire") or "").strip().lower()
    ici = os.environ.get("GITHUB_REPOSITORY_OWNER", "").strip().lower()
    if proprio and ici and proprio != ici:
        logging.getLogger("veille").error(
            "Cette veille est encore celle de %s (thèmes et articles compris). Lancez d'abord, dans l'onglet "
            "Actions de votre dépôt, « Démarrer ma veille » : elle repart à vide, à votre nom.", cfg["proprietaire"])
        sys.exit(2)


def profil_depuis_l_appli(cfg: dict):
    """Profil du lecteur pour l'IA : config.yaml, sinon celui écrit dans l'appli (coffre privé)."""
    ia = cfg.setdefault("ia", {})
    if str(ia.get("profil_lecteur") or "").strip():
        return
    from . import notifications
    profil = ""
    if notifications.etat_configure():
        etat = notifications.etat_appli() or {}
        reg = etat.get("reglages") if isinstance(etat, dict) else None
        profil = str((reg or {}).get("profil") or "").strip()[:600]
    ia["profil_lecteur"] = profil or "lecteur scientifique (clinicien ou chercheur)."


def notifs_depuis_l_appli(cfg: dict, reg: dict):
    """Rubrique « Notifications » de l'appli : combien d'études le matin, résumé de la semaine, bilan du mois.
    Une valeur absente ou inattendue laisse le choix de config.yaml."""
    n = cfg.setdefault("notifications", {})
    nombre = str(reg.get("notif_nombre") or "")
    if nombre == "0":                          # aucune : l'audio du jour, lui, garde son nombre d'articles
        n["quotidiennes"] = False
    elif re.fullmatch(r"[1-9]|1[0-5]", nombre):
        n["nombre"], n["quotidiennes"] = int(nombre), True
    if reg.get("notif_groupe") in ("oui", "non"):
        n["format"] = "resume" if reg["notif_groupe"] == "oui" else "par_article"
    jour = str(reg.get("bilan_semaine") or "")
    if jour == "non":
        n["hebdo"] = dict(n.get("hebdo") or {}, actif=False)
    elif re.fullmatch(r"[0-6]", jour):
        n["hebdo"] = dict(n.get("hebdo") or {}, actif=True, jour=int(jour))
    if reg.get("bilan_mois") in ("oui", "non"):
        n["mensuel"] = dict(n.get("mensuel") or {}, actif=reg["bilan_mois"] == "oui")


def reglages_depuis_l_appli(cfg: dict):
    """Réglages faits dans l'appli (rangés dans le coffre privé) : ordre des services IA, et canal ntfy. Plus
    récent que le secret NTFY_TOPIC, ce canal le remplace ; jamais écrit dans le journal, public, des tâches GitHub."""
    from . import notifications
    if not notifications.etat_configure():
        return
    etat = notifications.etat_appli()
    reg = etat.get("reglages") if isinstance(etat, dict) else None
    reg = reg if isinstance(reg, dict) else {}
    ordre = [x for x in str(reg.get("ia_ordre") or "").split(",") if x]
    ia = cfg.get("ia") or {}
    try:                                       # « Autre service » : adresse et modèle dans l'appli, clé en secret
        autre = json.loads(reg.get("ia_autre") or "{}")
        url, modele = str(autre.get("url") or "").strip(), str(autre.get("modele") or "").strip()
    except (ValueError, TypeError, AttributeError):
        url = modele = ""
    if ia.get("fournisseurs") and modele and re.fullmatch(r"https://[\w.-]+(:\d+)?(/[\w./-]*)?", url):
        ia["fournisseurs"] = ia["fournisseurs"] + [{"nom": "Autre service", "base_url": url.removesuffix("/chat/completions"),
                                                    "cle_env": "AUTRE_API_KEY", "modeles": [modele]}]
    if ordre and ia.get("fournisseurs"):       # les services que l'appli ne connaît pas restent à la suite
        rang = lambda f: ordre.index(c) if (c := (f or {}).get("cle_env", "LLM_API_KEY")) in ordre else len(ordre)
        ia["fournisseurs"] = sorted(ia["fournisseurs"], key=rang)
    if reg.get("preprints") == "non":          # « Masquer les études pas encore relues » : notifications aussi
        cfg.setdefault("notifications", {})["sans_preprints"] = True
    notifs_depuis_l_appli(cfg, reg)
    canal = str(reg.get("canal") or "")
    if re.fullmatch(r"[A-Za-z0-9_-]{16,64}", canal):
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::add-mask::{canal}", flush=True)
        os.environ["NTFY_TOPIC"] = canal


def main():
    p = argparse.ArgumentParser(prog="veille", description="Veille scientifique automatisée")
    p.add_argument("action", choices=["tout", "collecter", "resumer", "audio", "site", "notifier", "suivi", "tester-ia",
                                      "deja_collecte", "reste_rattrapage"], nargs="?", default="tout")
    p.add_argument("--essai", action="store_true", help="notifier : affiche les notifications sans les envoyer")
    p.add_argument("--forcer", action="store_true", help="notifier : envoie même hors de la plage horaire")
    p.add_argument("--config", default=None, help="chemin vers config.yaml")
    p.add_argument("--inline", action="store_true", help="site en un seul fichier HTML (aperçu hors-ligne)")
    p.add_argument("--rattrapage", action="store_true",
                   help="resumer : rattrapage des fiches IA, réglages ia.rattrapage de config.yaml")
    p.add_argument("--duree", type=int, default=None, help="resumer : durée maximale en minutes (rattrapage)")
    p.add_argument("--lots", type=int, default=None, help="resumer : nombre maximal de requêtes (rattrapage)")
    p.add_argument("--jour", action="store_true", help="audio : fait aussi l'audio du jour (5 articles de la notification)")
    p.add_argument("-v", "--verbeux", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbeux else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    cfg = charger_config(args.config)
    from . import pipeline, resume_ia, sante, site
    garde_proprietaire(cfg)
    if args.action in ("tout", "resumer", "notifier", "audio"):
        profil_depuis_l_appli(cfg)
    if args.action in ("tout", "notifier", "suivi", "site", "resumer", "audio"):
        reglages_depuis_l_appli(cfg)
    if args.rattrapage:                         # réglages ia.rattrapage (durée limitée : la file reste libre)
        resume_ia.reglages_rattrapage(cfg)
    if args.duree:
        cfg.setdefault("ia", {})["duree_max_minutes"] = args.duree
    if args.lots:
        cfg.setdefault("ia", {})["max_requetes_par_execution"] = args.lots

    if args.action == "deja_collecte":         # une seule ligne sur stdout, lue par le workflow
        print("fait=oui" if pipeline.collecte_du_jour_faite(cfg) else "fait=non")
        return
    if args.action == "reste_rattrapage":      # idem : reste=N, lu par le rattrapage automatique du soir
        print(f"reste={resume_ia.reste_rattrapage(cfg)}")
        return
    if args.action == "tout":
        sante.RELEVE = sante.Releve()          # relevé du passage, pour repérer les pannes qui durent
    if args.action in ("tout", "collecter"):
        pipeline.collecter(cfg)
    if args.action in ("tout", "resumer"):
        resume_ia.resumer(cfg)
    if args.action == "tout":
        sante.RELEVE.enregistrer()
        sante.verifier(cfg)
    if args.action == "tout":
        # les MP3 sont faits ensuite, dans une étape à part (python -m veille audio --jour) : une panne
        # ou une lenteur de la voix ne retarde jamais la collecte. On choisit ici seulement les
        # articles du jour (rapide), enregistrés avec la base pour la notification du matin.
        from . import audio
        choisis = audio.preparer_selection(cfg)
        # ces articles-là sont lus en entier quand leur licence le permet (quelques minutes au plus, jamais d'échec)
        from . import texte_integral
        texte_integral.completer(cfg, choisis)
    if args.action == "audio":
        from . import audio
        audio.generer(cfg)                    # n'échoue jamais : au pire, pas de MP3 aujourd'hui
        if args.jour:
            audio.generer_jour(cfg)           # audio du jour : les articles de la notification du matin
    if args.action in ("tout", "site"):
        site.construire(cfg, inline=args.inline)
    if args.action == "suivi":
        from . import suivi
        suivi.suivre(cfg)
    if args.action == "tester-ia":
        resume_ia.tester(cfg)
    if args.action == "notifier":
        from . import notifications
        notifications.notifier(cfg, essai=args.essai, forcer=args.forcer)
        if not args.essai:
            sante.verifier(cfg, avec_retard=True)   # la collecte du matin a-t-elle bien tourné ?


if __name__ == "__main__":
    main()
