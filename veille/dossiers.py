"""Dossiers de preuves vivants (dossiers/*.json) : ce qu'on sait d'une question, tenu à jour par la veille.

Un dossier est écrit et relu à part ; ce module ne modifie jamais son contenu. Il y ajoute, à la construction
du site, « nouveau dans ta veille » (articles rattachés par mots-clés) et les nouvelles citations de ses études
clés (OpenAlex, une fois par semaine). Un article rattaché est « à lire » ; une position (confirme, nuance,
contredit) n'est affichée que si l'IA l'appuie sur une phrase retrouvée mot pour mot dans l'abstract.
Aucun dossier : rien ne change. Dossier au format invalide : ignoré, avec un avertissement.

    python -m veille.dossiers        # vérifie les dossiers du dépôt et liste les erreurs
    python -m veille.dossiers chemin/vers/fichier.json"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from . import controle, pipeline
from .core import (RACINE, _motif, aujourd_hui, avis, contient, doi_propre, empreinte, log, nettoyer,
                   titre_normalise, url_sure)

DOSSIER = RACINE / "dossiers"
POSITIONS_ETUDE = ("en faveur", "pas de différence", "contre", "contexte")
POPULATIONS = ("adultes", "enfants", "mixte")
POSITIONS_IA = ("confirme", "nuance", "contredit")
# ce qui ne peut ni confirmer ni contredire : rien n'est proposé, même si l'IA a répondu
SANS_POSITION = {"protocole", "revue narrative", "étude de cas", "revue", "éditorial", "lettre", "commentaire",
                 "cas clinique", "essai enregistré", "correction", "rétractation"}


# ---------------------------------------------------------------- lecture et contrôle du format
def erreurs(d) -> list[str]:
    """Ce qui rend un dossier inutilisable ou trompeur (liste vide : format correct)."""
    if not isinstance(d, dict):
        return ["le fichier n'est pas un objet JSON"]
    e = []
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", str(d.get("id") or "")):      # sert de nom de fichier
        e.append("id : lettres minuscules, chiffres et tirets seulement")
    e += [f"{k} : texte manquant" for k in ("titre", "question") if not _texte(d.get(k))]
    try:
        dt.date.fromisoformat(str(d.get("maj")))
    except ValueError:
        e.append("maj : date AAAA-MM-JJ attendue")
    if not isinstance(d.get("relu_par") or "", str):
        e.append("relu_par : texte attendu")
    for k in ("resume", "etudes", "desaccords", "inconnues"):
        if not isinstance(d.get(k, []), list):
            e.append(f"{k} : liste attendue")
    if e:
        return e
    ids = set()
    for i, s in enumerate(d.get("etudes") or [], 1):
        nom = f"étude {i}"
        if not isinstance(s, dict) or not all(_texte(s.get(k)) for k in ("id", "ref", "titre")):
            e.append(f"{nom} : id, ref et titre sont obligatoires")
            continue
        nom += f" ({s['ref']})"
        if s["id"] in ids:
            e.append(f"{nom} : id en double")
        ids.add(s["id"])
        if s.get("position") not in POSITIONS_ETUDE:
            e.append(f"{nom} : position inconnue ({s.get('position')!r})")
        if s.get("population") not in POPULATIONS:
            e.append(f"{nom} : population inconnue ({s.get('population')!r})")
        if s.get("effectif") is not None and not _nombre(s["effectif"]):
            e.append(f"{nom} : effectif, nombre ou null attendu")
        f = s.get("effet")
        if f is not None and not isinstance(f, dict):
            e.append(f"{nom} : effet, objet ou null attendu")
        elif f:
            v = [f.get(k) for k in ("bas", "valeur", "haut")]
            if any(x is not None and not _nombre(x) for x in v):
                e.append(f"{nom} : effet, valeur, bas et haut sont des nombres ou null")
            elif None not in v and not v[0] <= v[1] <= v[2]:
                e.append(f"{nom} : la valeur de l'effet est hors de son intervalle")
    if not ids:
        e.append("aucune étude")
    for k in ("resume", "desaccords"):
        for i, p in enumerate(d.get(k) or [], 1):
            liste = p.get("etudes") if isinstance(p, dict) else None
            if not isinstance(p, dict) or not _texte(p.get("texte")) or not isinstance(liste, list) or not liste:
                e.append(f"{k} {i} : un texte et au moins une étude")
            elif [x for x in liste if x not in ids]:
                e.append(f"{k} {i} : étude absente du dossier ({', '.join(str(x) for x in liste if x not in ids)})")
    if any(not _texte(x) for x in d.get("inconnues") or []):
        e.append("inconnues : liste de textes attendue")
    tous = (d.get("suivi") or {}).get("tous") if isinstance(d.get("suivi") or {}, dict) else 0
    if tous is not None and not (isinstance(tous, list) and all(
            isinstance(g, list) and g and all(_texte(t) for t in g) for g in tous)):
        e.append("suivi.tous : liste de groupes de mots-clés attendue")
    return e


def _texte(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _nombre(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def lire(chemin: Path | None = None) -> list[dict]:
    """Dossiers valides, par titre. Un fichier illisible ou invalide est ignoré, jamais bloquant."""
    lus: dict[str, dict] = {}
    for f in sorted((chemin or DOSSIER).glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            pb = erreurs(d) or (["id déjà pris par un autre dossier"] if d["id"] in lus else [])
        except Exception as ex:
            d, pb = None, [str(ex)]
        if pb:
            log.warning("Dossier %s ignoré : %s", f.name, " ; ".join(pb[:5]))
        else:
            lus[d["id"]] = d
    return sorted(lus.values(), key=lambda d: d["titre"])


# ---------------------------------------------------------------- petit fichier de suivi
def _fichier() -> Path:
    return pipeline.DATA / "dossiers.json"        # lu à l'appel (les tests déplacent DATA)


def _suivi() -> dict:
    """{"avis": {dossier: {article: position proposée}}, "citations": {dossier: …}} ; vide si illisible."""
    try:
        s = json.loads(_fichier().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    s = s if isinstance(s, dict) else {}
    return {k: s[k] if isinstance(s.get(k), dict) else {} for k in ("avis", "citations")}


def _sauver(suivi: dict):
    pipeline.DATA.mkdir(exist_ok=True)
    _fichier().write_text(json.dumps(suivi, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- rattachement
# « hypno* » vise l'hypnose, pas les somnifères ni les anesthésiques (« sedative-hypnotics », « hypnotic drugs »)
_MEDICAMENT = re.compile(
    r"\bhypnotics\b|\b(?:sedatives?|anxiolytics?)(?:[\s/‐–-]+|\s+(?:and|or)\s+)hypnotic\b"
    r"|\b(?:non[\s-]?)?hypnotic[\s-]+(?:drugs?|agents?|medications?|medicines?|use|users?|doses?|prescriptions?)\b"
    r"|\bhypno(?:gram|zoite|genic)\w*")


def _texte_article(a: dict) -> str:
    # ni la revue (« Gut »), ni les mots-clés des bases : titre et abstract seulement
    return f"{a.get('titre') or ''}\n{a.get('resume') or ''}".lower()


def rattacher(d: dict, a: dict) -> str:
    """"" (hors dossier), "sujet", ou "mention" quand un des groupes n'est cité qu'une fois, dans l'abstract :
    souvent une revue sur autre chose, qui cite l'hypnose dans une énumération."""
    groupes = (d.get("suivi") or {}).get("tous") or []
    texte = _texte_article(a)
    net = _MEDICAMENT.sub(" ", texte) if "hypno" in texte else texte
    source = lambda t: net if t.lower().startswith("hypno") and t.endswith("*") else texte
    if not groupes or not all(any(contient(source(t), t) for t in g) for g in groupes):
        return ""
    for g in groupes:
        places = {m.start() for t in g for m in _motif(t).finditer(source(t))}
        if len(places) < 2 and not any(contient(source(t).split("\n")[0], t) for t in g):
            return "mention"
    return "sujet"


def _etudes_connues(d: dict) -> set[str]:
    """Identifiants (et titres) des études du dossier : les retrouver dans la veille n'est pas une nouveauté."""
    vus = set()
    for s in d["etudes"]:
        genre, _, val = s["id"].partition(":")
        vus.add("doi:" + doi_propre(val) if genre == "doi" else s["id"])
        vus.add("doi:" + doi_propre(s.get("url")))
        vus.add("t:" + titre_normalise(s["titre"]))
    return vus - {"doi:", "t:"}


def _cles(a: dict) -> set[str]:
    return {x for x in (a.get("doi") and "doi:" + doi_propre(a["doi"]), a.get("pmid") and f"pmid:{a['pmid']}",
                        a.get("titre") and "t:" + titre_normalise(a["titre"])) if x}


def rattaches(d: dict, articles: list[dict]) -> list[tuple[dict, str]]:
    """Articles nouveaux pour ce dossier : ajoutés depuis sa mise à jour, et pas déjà dedans. Récents d'abord."""
    connues = _etudes_connues(d)
    sortie = [(a, r) for a in articles if (a.get("ajoute_le") or "") >= d["maj"] and not avis(a)
              and (r := rattacher(d, a)) and not _cles(a) & connues]
    return sorted(sortie, key=lambda x: (x[0].get("ajoute_le") or "", x[0].get("date") or ""), reverse=True)


# ---------------------------------------------------------------- position proposée par l'IA
CONSIGNES = """Tu compares de nouveaux articles à un dossier de preuves. Question du dossier : {question}
Ce que dit le dossier :
{resume}

Pour chaque article, à partir de son abstract UNIQUEMENT, dis ce que SES résultats font au dossier :
- "confirme" : ses résultats vont dans le même sens, sur la même question ;
- "nuance" : ils limitent ou précisent ce que dit le dossier (autre population, effet plus petit, non significatif, seulement sur certains critères) ;
- "contredit" : ils vont clairement en sens inverse ;
- "à lire" : autre question, pas de résultat, simple mention, ou le moindre doute.
"citation" : la phrase de l'abstract qui donne ce résultat, recopiée à l'identique, sans coupure ; null si "à lire".
Réponds par un SEUL objet JSON : {{"items": [{{"id": "...", "position": "...", "citation": "..."}}]}}"""


def proposer(cfg: dict, base, client) -> int:
    """Une seule question courte par passage IA, pour quelques articles nouveaux, et deux essais au plus par
    article. Sans réponse utilisable : « à lire ». Ne lève jamais d'erreur."""
    maxi = (cfg.get("dossiers") or {}).get("ia_max", 5)
    try:
        dossiers = lire() if maxi else []
        if not dossiers:
            return 0
        suivi = _suivi()
        for d in dossiers:
            notes = suivi["avis"].setdefault(d["id"], {})
            tous = rattaches(d, base.articles)
            for k in set(notes) - {a["id"] for a, _ in tous}:       # article purgé, ou dossier mis à jour depuis
                del notes[k]
            attente = [a for a, r in tous if r == "sujet" and len(a.get("resume") or "") >= 200
                       and not a.get("retracte") and not a.get("essai_registre") and _a_juger(notes.get(a["id"]), a)][:maxi]
            if attente:
                return _demander(d, attente, notes, suivi, client)
    except Exception as ex:
        log.warning("Dossiers : pas de position proposée (%s)", ex)
    return 0


def _a_juger(note: dict | None, a: dict) -> bool:
    return not note or note.get("abstract") != empreinte(a.get("resume")) or \
        (not note.get("position") and note.get("essais", 0) < 2)


def _demander(d: dict, articles: list[dict], notes: dict, suivi: dict, client) -> int:
    from .resume_ia import _extraire_json        # import local : resume_ia appelle ce module
    par_id = {f"a{i}": a for i, a in enumerate(articles)}
    systeme = CONSIGNES.format(question=d["question"], resume="\n".join("- " + p["texte"] for p in d.get("resume") or []))
    texte = "\n\n".join(f"### id: {k}\nTitre : {a['titre']}\nAbstract : {a['resume'][:4000]}" for k, a in par_id.items())
    items, modele, erreur = [], "", None
    try:
        contenu, modele = client.completer(systeme, texte)
        items = _extraire_json(contenu).get("items") or []
    except ValueError as ex:
        erreur = ex
    reponses = {str(i.get("id", "")).strip(): i for i in items if isinstance(i, dict)}
    n = 0
    for k, a in par_id.items():
        r, e = reponses.get(k) or {}, empreinte(a["resume"])
        ancien = notes.get(a["id"]) or {}
        note = {"abstract": e, "essais": (ancien.get("essais", 0) if ancien.get("abstract") == e else 0) + 1,
                "date": aujourd_hui().isoformat(), "modele": modele}
        position = str(r.get("position") or "").lower().strip(" .")
        if position in POSITIONS_IA and controle.citation_presente(r.get("citation"), a["resume"]):
            note.update(position=position, citation=str(r["citation"]).strip()[:500])
            n += 1
        elif position == "à lire":
            note["position"] = "à lire"
        notes[a["id"]] = note
    _sauver(suivi)
    log.info("Dossiers : %d article(s) comparé(s) à « %s », %d position(s) proposée(s)%s", len(articles), d["titre"], n,
             f" ({erreur})" if erreur else "")
    return n


# ---------------------------------------------------------------- nouvelles citations des études clés (OpenAlex)
def suivre(cfg: dict, http) -> int:
    """Une fois par semaine et par dossier : qui cite ses études clés ? En cas d'erreur, silence : l'ancienne
    liste reste, et on réessaie au passage suivant. Renvoie le nombre de nouvelles citations."""
    reglages, n = cfg.get("dossiers") or {}, 0
    if not reglages.get("citations", True):
        return 0
    try:
        dossiers, suivi = lire(), _suivi()
    except Exception as ex:
        log.info("Dossiers : %s", ex)
        return 0
    limite = (aujourd_hui() - dt.timedelta(days=int(reglages.get("citations_jours", 7)))).isoformat()
    for d in dossiers:
        s = suivi["citations"].get(d["id"]) or {}
        cles = [e["id"] for e in d["etudes"] if e.get("cle")]
        if not cles or (s.get("verifie", "") > limite and set(cles) <= set(s.get("demandees") or [])):
            continue
        try:
            s, nouvelles = _citations(cfg, http, d, cles, s)
            suivi["citations"][d["id"]] = s
            _sauver(suivi)
        except Exception as ex:
            log.info("Dossiers : citations de « %s » non vérifiées (%s)", d["titre"], ex)
            continue
        n += nouvelles
        log.info("Dossiers : « %s », %d études clés suivies, %d nouvelle(s) citation(s)", d["titre"], len(s["oeuvres"]), nouvelles)
    return n


def _citations(cfg: dict, http, d: dict, cles: list[str], s: dict) -> tuple[dict, int]:
    from .sources import openalex
    from .revues import _params
    params = lambda **p: {k: v for k, v in _params(cfg, **p).items() if v != ""}      # pas de « mailto » vide
    oeuvres = {k: v for k, v in (s.get("oeuvres") or {}).items() if k in cles}       # id du dossier -> id OpenAlex
    court = lambda w: str(w or "").rstrip("/").rsplit("/", 1)[-1]
    for genre in ("doi", "pmid"):
        manque = {k.split(":", 1)[1].strip().lower(): k for k in cles if k.startswith(genre + ":") and k not in oeuvres}
        manque = {v: k for v, k in manque.items() if "," not in v and "|" not in v}   # interdits dans un filtre
        for i in range(0, len(manque), 50):
            lot = list(manque)[i:i + 50]
            data = http.get(openalex.API, params=params(filter=f"{genre}:" + "|".join(lot), select="id,doi,ids", **{"per-page": 100})).json()
            for w in data.get("results") or []:
                val = doi_propre(w.get("doi")) if genre == "doi" else court((w.get("ids") or {}).get("pmid"))
                if val in manque:
                    oeuvres[manque[val]] = court(w.get("id"))
    neuves = set(cles) - set(s.get("demandees") or [])        # études clés jamais interrogées
    # OpenAlex enregistre un article parfois des semaines après sa parution : on regarde un peu avant le dossier,
    # mais ce qui est déjà là la première fois est retenu sans être annoncé
    depuis = (dt.date.fromisoformat(d["maj"]) - dt.timedelta(days=60)).isoformat()
    vues = {c["id"]: c for c in s.get("citations") or []}
    inverse, connues, n = {v: k for k, v in oeuvres.items()}, _etudes_connues(d), 0
    ids = sorted(inverse)
    for i in range(0, len(ids), 50):
        data = http.get(openalex.API, params=params(
            filter=f"cites:{'|'.join(ids[i:i + 50])},from_publication_date:{depuis}", sort="publication_date:desc",
            select="id,doi,display_name,publication_date,type,primary_location,referenced_works,abstract_inverted_index",
            **{"per-page": 100})).json()
        for w in data.get("results") or []:
            ident = court(w.get("id"))
            a = {"titre": nettoyer(w.get("display_name")), "doi": doi_propre(w.get("doi")),
                 "resume": nettoyer(openalex.abstract_depuis_index(w.get("abstract_inverted_index")))}
            if not ident or not a["titre"] or _cles(a) & connues or avis(a):
                continue
            cite = [inverse[court(r)] for r in w.get("referenced_works") or [] if court(r) in inverse]
            if ident in vues:
                vues[ident]["cite"] = sorted(set(vues[ident].get("cite") or []) | set(cite))
                continue
            jour = w.get("publication_date") or ""
            source = ((w.get("primary_location") or {}).get("source") or {}).get("display_name") or ""
            vues[ident] = {"id": ident, "doi": a["doi"], "titre": a["titre"][:300], "revue": source, "date": jour,
                           "url": f"https://doi.org/{a['doi']}" if a["doi"] else f"https://openalex.org/{ident}",
                           "cite": cite, "sujet": rattacher(d, a) == "sujet", "vu_le": aujourd_hui().isoformat()}
            if jour < d["maj"] and neuves & set(cite or neuves):
                vues[ident]["avant"] = True
            else:
                n += 1
    liste = sorted(vues.values(), key=lambda c: (c["vu_le"], c["date"]), reverse=True)[:200]
    return {"verifie": aujourd_hui().isoformat(), "demandees": cles, "oeuvres": oeuvres, "citations": liste}, n


# ---------------------------------------------------------------- pour le site
def pour_le_site(articles: list[dict]) -> tuple[list[dict], dict[str, list[str]]]:
    """(dossiers complétés, {article: [dossiers]}). Articles : déjà enrichis par site.py (etude, url…)."""
    suivi, sortie, liens = _suivi(), [], {}
    par_cle = {k: a for a in articles for k in _cles(a)}
    for d in lire():
        notes = suivi["avis"].get(d["id"]) or {}
        connues = _etudes_connues(d)
        nouveaux, ids = [], set()
        for a, lien in rattaches(d, articles):
            ids.add(a["id"])
            typ = (a.get("etude") or {}).get("type") or ""
            n = {"id": a["id"], "titre": (a.get("fiche") or {}).get("titre_court") or a["titre"], "type": typ,
                 "revue": a.get("revue") or "", "date": a.get("date") or "", "ajoute_le": a["ajoute_le"],
                 "url": a.get("url") or "", "mention": lien == "mention", "preprint": bool(a.get("preprint")),
                 "retracte": bool(a.get("retracte"))}
            note = notes.get(a["id"]) or {}
            if (lien == "sujet" and note.get("position") in POSITIONS_IA and typ not in SANS_POSITION and not a.get("retracte")
                    and controle.citation_presente(note.get("citation"), a.get("resume"))):
                n["ia"] = {"position": note["position"], "citation": note["citation"], "modele": note.get("modele") or ""}
            nouveaux.append({k: v for k, v in n.items() if v})
        citations = []
        for c in (suivi["citations"].get(d["id"]) or {}).get("citations") or []:
            a = next((par_cle[k] for k in _cles(c) if k in par_cle), None)
            if c.get("avant") or (a and a["id"] in ids):
                continue                                    # déjà connue, ou déjà dans « nouveau dans ta veille »
            c = {k: c.get(k) for k in ("titre", "revue", "date", "cite", "sujet", "vu_le")} | {"url": url_sure(c.get("url"))}
            citations.append(dict(c, carte=a["id"]) if a else c)
        citations.sort(key=lambda c: (bool(c["sujet"]), c["vu_le"] or "", c["date"] or ""), reverse=True)
        d = {k: v for k, v in d.items() if k != "suivi"}
        d.update(etudes=[dict(s, url=url_sure(s.get("url"))) for s in d["etudes"]], nouveaux=nouveaux, citations=citations[:40],
                 citations_le=(suivi["citations"].get(d["id"]) or {}).get("verifie") or "")
        for a in articles:                                  # lien sur la carte : article rattaché, ou étude du dossier
            if a["id"] in ids or _cles(a) & connues:
                liens.setdefault(a["id"], []).append(d["id"])
        sortie.append(d)
    return sortie, liens


def ajouter_au_site(articles: list[dict], meta: dict) -> list[dict]:
    """Complète meta et les articles ; renvoie les dossiers à écrire. Une erreur ici ne bloque jamais le site."""
    try:
        dossiers, liens = pour_le_site(articles)
    except Exception as ex:
        log.warning("Dossiers absents du site : %s", ex)
        dossiers, liens = [], {}
    try:                                    # dossiers par thème, choisis dans l'appli (facultatifs)
        from . import dossiers_auto
        dossiers = dossiers + dossiers_auto.pour_le_site(articles)
    except Exception as ex:
        log.warning("Dossiers par thème absents du site : %s", ex)
    if dossiers:
        meta["dossiers"] = [{"id": d["id"], "titre": d["titre"], "nouveaux": [n["id"] for n in d["nouveaux"] if not n.get("mention")]}
                            for d in dossiers]
        for a in articles:
            if a["id"] in liens:
                a["dossiers"] = liens[a["id"]]
    return dossiers


# ---------------------------------------------------------------- point du lundi
def point_du_lundi(cfg: dict, base, etat: dict, jour: dt.date, vus: set[str], essai: bool = False) -> dict | None:
    """Le message du lundi, s'il y a du nouveau dans un dossier (None sinon, et tous les autres jours).
    `jour` : celui où la notification sonnera. Les simples mentions et ce qui est déjà lu ne comptent pas.
    Retient dans `etat` ce qui est annoncé : à enregistrer seulement après l'envoi."""
    reglages = cfg.get("dossiers") or {}
    if not reglages.get("point_hebdo", True) or jour.weekday() != int(reglages.get("jour", 0)):
        return None
    if (etat.get("dernier_dossiers") or "") >= jour.isoformat() and not essai:
        return None
    deja = etat.get("dossiers_annonces") or {}
    depuis = (jour - dt.timedelta(days=15)).isoformat()       # un lundi manqué se rattrape le suivant
    suivi, lignes, annonces, touches = _suivi(), [], {}, []
    for d in lire():
        tous = rattaches(d, base.articles)
        arts = [a for a, r in tous if r == "sujet" and a["ajoute_le"] >= depuis
                and a["id"] not in vus and not a.get("retracte") and f"{d['id']}|{a['id']}" not in deja]
        cles_arts = {k for a, _ in tous for k in _cles(a)}       # un article déjà dans la veille n'est pas annoncé deux fois
        cits = [c for c in (suivi["citations"].get(d["id"]) or {}).get("citations") or []
                if c.get("sujet") and not c.get("avant") and c.get("vu_le", "") >= depuis
                and f"{d['id']}|{c['id']}" not in deja and not _cles(c) & cles_arts]
        if not arts and not cits:
            continue
        touches.append(d)
        annonces.update({f"{d['id']}|{x['id']}": jour.isoformat() for x in arts + cits})
        pl = lambda n: "s" if n > 1 else ""
        quoi = " et ".join(x for x in (
            arts and f"{len(arts)} article{pl(len(arts))} à lire",
            cits and f"{len(cits)} nouvelle{pl(len(cits))} citation{pl(len(cits))} d'études clés") if x)
        lignes.append(f"{d['titre']} : {quoi}")
        lignes += [f"• {_couper((a.get('fiche') or {}).get('titre_court') or a['titre'])}" for a in (arts + cits)[:2]]
    if not lignes:
        return None
    etat["dernier_dossiers"] = jour.isoformat()
    vieux = (jour - dt.timedelta(days=90)).isoformat()
    etat["dossiers_annonces"] = {k: v for k, v in {**deja, **annonces}.items() if v >= vieux}
    return {"title": f"Dossier « {touches[0]['titre']} » : du nouveau" if len(touches) == 1 else "Dossiers : du nouveau",
            "message": "\n".join(lignes), "ancre": f"#dossier={touches[0]['id']}" if len(touches) == 1 else "#dossiers"}


def _couper(t: str, maxi: int = 80) -> str:
    return t if len(t) <= maxi else t[:maxi - 1].rsplit(" ", 1)[0] + "…"


def verifier(chemins: list[str]) -> int:
    """Contrôle des fichiers avant de les ajouter au dépôt : une ligne par erreur."""
    n = 0
    for f in [Path(c) for c in chemins] or sorted(DOSSIER.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            pb = erreurs(d)
        except (OSError, ValueError) as ex:
            d, pb = {}, [str(ex)]
        print(f"{f.name} : " + (f"{len(pb)} erreur(s)" if pb else f"correct ({len(d['etudes'])} études)"))
        for p in pb:
            print("  -", p)
        n += len(pb)
    return n


if __name__ == "__main__":
    sys.exit(1 if verifier(sys.argv[1:]) else 0)
