"""Suivi dans le temps : essai enregistré -> publication, preprint -> article publié.

Une fois par semaine (workflow à part, .github/workflows/suivi.yml), les essais de ClinicalTrials.gov
et les preprints de la base sont revérifiés auprès de services gratuits :
  - essais : numéro NCT cité dans PubMed, Europe PMC ou un abstract de la base, et références
    « résultats » déclarées par le registre ;
  - preprints : relation entre DOI (Crossref, Europe PMC, bioRxiv/medRxiv, OpenAlex), jamais la seule
    ressemblance des titres.
Les liens sont gardés dans data/suivi.json, que ce module est seul à écrire : aucun conflit possible
avec la collecte, qui réécrit data/articles/. Le site les affiche des deux côtés (sur l'essai ou le
preprint, et sur l'article publié s'il est dans la base).
Tout est facultatif : un service en panne est ignoré, l'article sera revu la semaine suivante.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote

from . import pipeline
from .core import Http, aujourd_hui, doi_propre, log
from .sources import clinicaltrials, europepmc, pubmed

CROSSREF = "https://api.crossref.org/works"
OPENALEX = "https://api.openalex.org/works"
BIORXIV = "https://api.biorxiv.org/details/"
LOT = 50                               # identifiants par requête (adresses de longueur raisonnable)
MAX_LIENS = 3                          # par essai
NCT = re.compile(r"NCT\d{8}")
# serveurs de preprints : leurs articles sont suivis même si la base a perdu la marque « preprint »
SERVEURS_PREPRINT = ("10.1101/", "10.64898/", "10.21203/rs", "10.20944/preprints", "10.31234/", "10.31219/",
                     "10.2139/ssrn", "10.2196/preprints", "10.48550/arxiv", "10.22541/", "10.36227/", "10.26434/")
# avec les dépôts généralistes (Zenodo, figshare, OSF) : ces DOI ne sont jamais une « version publiée »
PREFIXES_NON_PUBLIES = SERVEURS_PREPRINT + ("10.5281/zenodo", "10.6084/", "10.17605/")
PREFIXES_BIORXIV = ("10.1101/", "10.64898/")
TYPES_PUBLIES = {"article", "review", "letter", "book-chapter"}     # OpenAlex : ni résumé de congrès, ni preprint
TERMINES = {"COMPLETED", "TERMINATED"}
# « protocol » désigne souvent un protocole de SOIN (« a brief hypnosis protocol for IBS: a randomised trial ») :
# il faut une tournure qui désigne le protocole de l'essai lui-même
PROTOCOLE = re.compile(
    r"\b(study|trial|rct|research)\b(\s*\([^)]*\))?\s+protocols?\b"                 # « study protocol »
    r"|(^|[:.?–—]\s+|\s-\s+)(an?\s+|the\s+)?protocol\b"                             # « … : protocol for… »
    r"|\bprotocol\s+(for|of)\s+(an?|the)\s+((?!(of|in|on|from|with)\b)[\w,()/-]+\s+){0,8}?(trial|study|rct)\b"
    r"|\b(design|rationale) and protocol\b|\bprotocol and (design|rationale)\b|\bstatistical analysis plan\b"
    r"|\brationale and (study )?design\b|\bdesign and rationale\b|\bstudy design\b", re.I)
FUTUR = re.compile(r"\bwill be (randomly|randomi[sz]ed|recruited|enrolled|assigned|allocated)\b", re.I)
ANNONCE = re.compile(r"\b(results?|findings|outcomes?|efficacy|effectiveness|effects?|randomi[sz]ed|trial)\b", re.I)
SYNTHESE = re.compile(r"\b(systematic review|scoping review|meta-?analys[ie]s|umbrella review)\b", re.I)
TYPES_ECARTES = {"review", "systematic review", "meta-analysis", "published erratum", "comment", "editorial",
                 "retraction of publication", "retraction notice", "news"}


class Epuise(Exception):
    """Nombre de requêtes ou durée du passage atteints : la suite la semaine prochaine."""


class Client:
    """Requêtes comptées et limitées dans le temps."""

    def __init__(self, http, max_requetes: int, duree_minutes: float):
        self.http, self.reste, self.n = http, max_requetes, 0
        self.fin = time.monotonic() + duree_minutes * 60

    def get(self, url, params=None):
        if self.reste <= 0 or time.monotonic() > self.fin:
            raise Epuise()
        self.reste -= 1
        self.n += 1
        time.sleep(0.4)                # NCBI : 3 requêtes par seconde au plus sans clé
        return self.http.get(url, params=params, tentatives=2, timeout=40)


# ---------------------------------------------------------------- fichier
def _fichier():
    return pipeline.DATA / "suivi.json"


def charger() -> dict:
    """{"maj": jour, "articles": {id: {"verifie", "liens", "fin", "declaree", "biorxiv"}}} ; vide si absent ou abîmé."""
    try:
        d = json.loads(_fichier().read_text(encoding="utf-8"))
        if isinstance(d.get("articles"), dict):
            return d
    except FileNotFoundError:
        pass
    except Exception as ex:
        log.warning("Suivi : fichier illisible, on repart de zéro (%s)", ex)
    return {"maj": "", "articles": {}}


def sauver(suivi: dict):
    pipeline.DATA.mkdir(exist_ok=True)
    # une ligne par article : différences lisibles et dépôt léger
    lignes = ",\n".join(f"{json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}"
                        for k, v in sorted(suivi["articles"].items()))
    _fichier().write_text(f'{{"maj": {json.dumps(suivi["maj"])}, "articles": {{\n{lignes}\n}}}}\n', encoding="utf-8")


# ---------------------------------------------------------------- outils
def _lots(liste: list, taille: int = LOT):
    return [liste[i:i + taille] for i in range(0, len(liste), taille)]


def _jour(texte: str | None) -> dt.date | None:
    """« 2026-04 » -> 1er avril ; None si illisible."""
    try:
        return dt.date.fromisoformat(((texte or "") + "-01-01")[:10] if len(texte or "") == 4
                                     else ((texte or "") + "-01")[:10])
    except ValueError:
        return None


def est_doi_preprint(doi: str) -> bool:
    return doi.startswith(PREFIXES_NON_PUBLIES)


def _est_preprint(a: dict) -> bool:
    # certains preprints sont aussi dans PubMed et perdent alors leur marque : le DOI, lui, ne trompe pas
    return bool(a.get("doi")) and not a.get("essai_registre") and (
        bool(a.get("preprint")) or a["doi"].startswith(SERVEURS_PREPRINT))


def _lien(genre: str, par: str, doi="", pmid="", revue="", date="", preprint=False) -> dict:
    l = {"genre": genre, "doi": doi, "pmid": str(pmid or ""), "revue": (revue or "")[:120], "date": date or "",
         "preprint": preprint, "par": par}
    return {k: v for k, v in l.items() if v}


def _meme(x: dict, y: dict) -> bool:
    return any(x.get(k) and x.get(k) == y.get(k) for k in ("doi", "pmid"))


# ---------------------------------------------------------------- essais enregistrés
def registre(client: Client, ncts: list[str]) -> dict[str, dict]:
    """Statut, dates et références « résultats » des essais, d'après ClinicalTrials.gov."""
    data = client.get(clinicaltrials.API, params={
        "filter.ids": ",".join(ncts), "pageSize": 100, "format": "json",
        "fields": "NCTId,OverallStatus,PrimaryCompletionDate,CompletionDate,StudyFirstPostDate,ReferencesModule"}).json()
    sortie = {}
    for e in data.get("studies", []):
        p = e.get("protocolSection", {})
        s = p.get("statusModule", {})
        fin = s.get("completionDateStruct") or {}
        termine = s.get("overallStatus") in TERMINES
        reel = termine and fin.get("type", "ACTUAL") == "ACTUAL"
        # une date prévue, même dépassée, ne prouve pas la fin du recueil (essai encore en recrutement) :
        # il faut une date constatée, ou un essai déclaré terminé
        principal = next((d["date"] for d in (s.get("primaryCompletionDateStruct") or {}, fin)
                          if d.get("date") and (termine or d.get("type") == "ACTUAL")), "")
        refs = [r for r in (p.get("referencesModule") or {}).get("references", [])
                if r.get("type") in ("RESULT", "DERIVED")]
        sortie[(p.get("identificationModule") or {}).get("nctId", "")] = {
            # une date de fin seulement prévue ne prouve pas que l'essai est terminé
            "fin": fin.get("date", "") if reel else "",
            "principal": principal,
            "inscrit": (s.get("studyFirstPostDateStruct") or {}).get("date", ""),
            "pmids": {str(r["pmid"]): r["type"] for r in refs if r.get("pmid")},
            "declaree": bool(refs),    # même sans PMID, ou référence que l'on écarte ensuite
        }
    return sortie


def _pubmed(client: Client, cfg: dict, pmids: list[str]) -> list[dict]:
    """Notices PubMed, avec les numéros NCT déclarés (banques de données) ou cités dans l'abstract."""
    notices = []
    for lot in _lots(pmids, 150):
        xml = client.get(pubmed.EUTILS + "efetch.fcgi", params=dict(
            pubmed._params_communs(cfg), db="pubmed", id=",".join(lot), retmode="xml")).content
        banques = {}
        for pa in ET.fromstring(xml).findall("PubmedArticle"):
            banques[pa.findtext("MedlineCitation/PMID")] = {
                n for x in pa.findall(".//DataBankList//AccessionNumber") for n in NCT.findall(x.text or "")}
        for a in pubmed.analyser(xml):
            a["_ncts"] = banques.get(a["pmid"], set()) | set(NCT.findall(f"{a['titre']} {a['resume']}"))
            notices.append(a)
    return notices


def _chercher_pubmed(client: Client, cfg: dict, ncts: list[str]) -> list[str]:
    data = client.get(pubmed.EUTILS + "esearch.fcgi", params=dict(
        pubmed._params_communs(cfg), db="pubmed", retmode="json", retmax=300,
        term=" OR ".join(f"{n}[si] OR {n}[tiab]" for n in ncts))).json()
    return data["esearchresult"].get("idlist", [])


def _chercher_europepmc(client: Client, requete: str) -> list[dict]:
    data = client.get(europepmc.API, params={"query": requete, "format": "json", "resultType": "core",
                                             "pageSize": 100}).json()
    return data["resultList"].get("result", [])


def genre_publication(a: dict, essai: dict, ncts: set[str]) -> str:
    """Ce qu'est l'article par rapport à l'essai : "resultats", "protocole", "liee" (cite l'essai sans
    qu'on puisse affirmer que ce sont ses résultats) ou "" (à ignorer). On ne parle de résultats que si
    l'article ne concerne que cet essai et qu'il est paru après la fin constatée du recueil principal."""
    types = {t.lower() for t in a.get("types") or []}
    titre, resume = a.get("titre", ""), a.get("resume", "")
    if types & TYPES_ECARTES or SYNTHESE.search(titre) or len(ncts) > 3:
        return ""                      # synthèse qui cite l'essai, erratum, commentaire…
    if (PROTOCOLE.search(titre) or "clinical trial protocol" in types or "ethics and dissemination" in resume.lower()
            or FUTUR.search(resume)):
        return "protocole"
    if re.search(r"\bprotocols?\b", titre, re.I) and not ANNONCE.search(titre):
        return "liee"                  # protocole d'essai ou de soin ? on n'affirme rien
    fin, paru = _jour(essai.get("principal")), _jour(a.get("date"))
    if len(ncts) > 1 or not fin or not paru or paru < fin:
        return "liee"
    return "resultats"


def _declare_plausible(a: dict, essai: dict) -> bool:
    """Référence « RESULT » sans numéro NCT dans la notice. Beaucoup de promoteurs y rangent leur
    bibliographie (base du 22/12/2026 : 33 références, aucune à retenir) : on ne garde que ce qui est paru
    après la fin du recueil ET après l'inscription, et qui ne cite pas un autre essai. Une référence écartée
    ici (essai inscrit après coup, par exemple) empêche quand même d'écrire « aucune publication trouvée »."""
    bornes = [_jour(essai.get("principal")), _jour(essai.get("inscrit"))]
    paru = _jour(a.get("date"))
    return not a["_ncts"] and bool(paru) and None not in bornes and paru >= max(bornes)


def chercher_essais(client: Client, cfg: dict, essais: list[dict], base: list[dict]):
    """Pour chaque lot d'essais : (essais du lot, {nct: infos du registre}, {nct: liens}, tout a répondu ?)."""
    cites: dict[str, list[dict]] = {}
    for a in base:
        if not a.get("essai_registre"):
            for n in set(NCT.findall(f"{a.get('titre', '')} {a.get('resume', '')}")):
                cites.setdefault(n, []).append(a)
    for lot in _lots(essais):
        ncts = [a["nct"] for a in lot]
        infos, notices, complet = {}, [], True
        try:
            infos = registre(client, ncts)
        except Epuise:
            return
        except Exception as ex:
            complet = False
            log.info("Suivi : ClinicalTrials.gov ne répond pas (%s)", type(ex).__name__)
        try:
            pmids = set(_chercher_pubmed(client, cfg, ncts)) | {p for i in infos.values() for p in i["pmids"]}
            notices += [(a, "pubmed") for a in (_pubmed(client, cfg, sorted(pmids)) if pmids else [])]
        except Epuise:
            return
        except Exception as ex:
            complet = False
            log.info("Suivi : PubMed ne répond pas (%s)", type(ex).__name__)
        try:
            bruts = _chercher_europepmc(client, " OR ".join(f'ABSTRACT:"{n}"' for n in ncts))
            for a in europepmc.analyser(bruts):
                a["_ncts"] = set(NCT.findall(f"{a['titre']} {a['resume']}"))
                notices.append((a, "europepmc"))
        except Epuise:
            return
        except Exception as ex:
            complet = False
            log.info("Suivi : Europe PMC ne répond pas (%s)", type(ex).__name__)
        for n in ncts:
            notices += [(dict(a, _ncts=set(NCT.findall(f"{a.get('titre', '')} {a.get('resume', '')}"))), "base")
                        for a in cites.get(n, [])]
        liens: dict[str, list[dict]] = {}
        for n in ncts:
            essai = infos.get(n) or {}
            for a, par in notices:
                if n in a["_ncts"]:
                    genre = genre_publication(a, essai, a["_ncts"])
                elif a.get("pmid") in essai.get("pmids", {}) and _declare_plausible(a, essai):
                    genre, par = genre_publication(a, essai, {n}), "registre"
                else:
                    continue
                l = _lien(genre, par, a.get("doi", ""), a.get("pmid", ""), a.get("revue", ""), a.get("date", ""),
                          _est_preprint(a))
                if genre and (l.get("doi") or l.get("pmid")) and not any(_meme(l, x) for x in liens.get(n, [])):
                    liens.setdefault(n, []).append(l)
        yield lot, infos, liens, complet


# ---------------------------------------------------------------- preprints
def _crossref(client: Client, dois: list[str]) -> dict[str, dict]:
    data = client.get(CROSSREF, params={"filter": ",".join("doi:" + d for d in dois), "rows": len(dois),
                                        "select": "DOI,relation"}).json()
    sortie = {}
    for w in data["message"]["items"]:
        for r in (w.get("relation") or {}).get("is-preprint-of", []):
            cible = doi_propre(r.get("id"))
            if cible and not est_doi_preprint(cible):
                sortie.setdefault(doi_propre(w.get("DOI")), _lien("version", "crossref", cible))
    return sortie


def _europepmc(client: Client, dois: list[str]) -> dict[str, dict]:
    pmids = {}
    for r in _chercher_europepmc(client, " OR ".join(f'DOI:"{d}"' for d in dois)):
        for c in (r.get("commentCorrectionList") or {}).get("commentCorrection", []):
            if c.get("type") == "Preprint of" and c.get("source") == "MED" and c.get("id"):
                pmids[doi_propre(r.get("doi"))] = str(c["id"])
    return {d: _lien("version", "europepmc", pmid=p) for d, p in pmids.items()}


def _openalex(client: Client, cfg: dict, articles: list[dict]) -> dict[str, dict]:
    """OpenAlex regroupe les versions d'un même travail et donne à la fiche le DOI publié. Ce regroupement
    s'appuie en partie sur le titre : on exige donc en plus un auteur commun et une vraie revue."""
    params = {"filter": "doi:" + "|".join(a["doi"] for a in articles), "per-page": 100,
              "select": "doi,type,publication_date,locations,authorships"}
    if cfg.get("contact_email"):
        params["mailto"] = cfg["contact_email"]
    par_doi = {a["doi"]: a for a in articles}
    sortie = {}
    for w in client.get(OPENALEX, params=params).json().get("results", []):
        cible, lieux = doi_propre(w.get("doi")), w.get("locations") or []
        revue = next(((l.get("source") or {}).get("display_name") or "" for l in lieux
                      if doi_propre(l.get("landing_page_url")) == cible and l.get("version") == "publishedVersion"
                      and (l.get("source") or {}).get("type") in ("journal", "book series")), None)
        if not cible or revue is None or est_doi_preprint(cible) or w.get("type") not in TYPES_PUBLIES:
            continue
        noms = " ".join((x.get("author") or {}).get("display_name") or "" for x in w.get("authorships") or [])
        noms = set(re.findall(r"\w{3,}", noms.lower()))
        for l in lieux:
            a = par_doi.get(doi_propre(l.get("landing_page_url")))
            if a and a["doi"] != cible and noms & set(re.findall(r"\w{3,}", " ".join(a.get("auteurs") or []).lower())):
                sortie[a["doi"]] = _lien("version", "openalex", cible, revue=revue, date=w.get("publication_date", ""))
    return sortie


def _biorxiv(client: Client, a: dict) -> dict | None:
    serveur = "biorxiv" if "biorxiv" in (a.get("revue") or "").lower() else "medrxiv"
    versions = client.get(f"{BIORXIV}{serveur}/{a['doi']}/na/json").json().get("collection") or []
    cible = doi_propre(next((v.get("published") for v in reversed(versions) if v.get("published") not in (None, "", "NA")), ""))
    return _lien("version", "biorxiv", cible) if cible and not est_doi_preprint(cible) else None


def _completer_liens(client: Client, liens: list[dict], base: list[dict]):
    """Ajoute revue, date et DOI/PMID manquants : d'abord avec la base, puis Europe PMC (une requête par lot)."""
    connus = {}
    for a in base:
        for k in ("doi", "pmid"):
            if a.get(k):
                connus[k, str(a[k])] = a
    def remplir(l, a):
        for k in ("doi", "pmid", "revue", "date"):
            if a.get(k) and not l.get(k):
                l[k] = str(a[k])[:120]
    for l in liens:
        a = connus.get(("doi", l.get("doi"))) or connus.get(("pmid", l.get("pmid")))
        if a and not _est_preprint(a):
            remplir(l, a)
    manque = [l for l in liens if not l.get("revue") or not l.get("doi")]
    for lot in _lots(manque):
        requete = " OR ".join(f'DOI:"{l["doi"]}"' if l.get("doi") else f'(EXT_ID:{l["pmid"]} AND SRC:MED)' for l in lot)
        for a in europepmc.analyser(_chercher_europepmc(client, requete)):
            for l in lot:
                if _meme(l, a):
                    remplir(l, a)
    # articles tout récents, pas encore dans Europe PMC : Crossref connaît déjà la revue et la date
    for lot in _lots([l for l in manque if l.get("doi") and not l.get("revue")]):
        data = client.get(CROSSREF, params={"filter": ",".join("doi:" + l["doi"] for l in lot), "rows": len(lot),
                                            "select": "DOI,container-title,published"}).json()
        for w in data["message"]["items"]:
            morceaux = ((w.get("published") or {}).get("date-parts") or [[]])[0]
            a = {"doi": doi_propre(w.get("DOI")), "revue": next(iter(w.get("container-title") or []), ""),
                 "date": "-".join(f"{x:02d}" for x in morceaux if x)}
            for l in lot:
                if _meme(l, a):
                    remplir(l, a)


def chercher_preprints(client: Client, cfg: dict, preprints: list[dict]):
    """Pour chaque lot : (preprints du lot, {doi: lien}, tout a répondu ?). Le premier service qui connaît
    la version publiée l'emporte, du plus sûr au moins sûr."""
    for lot in _lots(preprints):
        dois = [a["doi"] for a in lot]
        trouves, complet = {}, True
        for nom, appel in (("Crossref", lambda: _crossref(client, dois)),
                           ("Europe PMC", lambda: _europepmc(client, dois)),
                           ("OpenAlex", lambda: _openalex(client, cfg, lot))):
            try:
                for d, l in appel().items():
                    if d in dois and l.get("doi") != d:
                        trouves.setdefault(d, l)
            except Epuise:
                return
            except Exception as ex:
                complet = False
                log.info("Suivi : %s ne répond pas (%s)", nom, type(ex).__name__)
        yield lot, trouves, complet


# ---------------------------------------------------------------- passage hebdomadaire
def _a_revoir(a: dict, articles: dict, auj: dt.date, jours: int) -> bool:
    vu = _jour((articles.get(a["id"]) or {}).get("verifie"))
    return vu is None or (auj - vu).days >= jours


def _a_annoncer(l: dict) -> bool:
    return l["genre"] in ("resultats", "version") and not l.get("preprint")


def _reclasser(l: dict, genre: str):
    """Change le genre d'un lien connu. Devenu « résultats », il est à signaler comme un nouveau, mais une
    seule fois : un aller-retour (date corrigée deux fois dans le registre) ne notifie pas de nouveau."""
    avant = _a_annoncer(l)
    l["genre"] = genre
    if avant and not _a_annoncer(l):
        if not l.pop("a_signaler", None):
            l["signale"] = True
    elif _a_annoncer(l) and not avant and not l.pop("signale", None):
        l["a_signaler"] = True


def _ajouter(suivi: dict, a: dict, liens: list[dict], jour: str, reclasser: bool = True) -> int:
    """Range les nouveaux liens d'un article ; renvoie combien sont vraiment nouveaux. `reclasser` : faux si
    un service n'a pas répondu, le genre calculé est alors moins sûr que celui déjà enregistré."""
    e = suivi["articles"].setdefault(a["id"], {})
    connus, nouveaux = e.get("liens", []), []
    for l in liens:
        deja = next((x for x in connus if _meme(x, l)), None)
        if deja:
            deja.update({k: v for k, v in l.items() if not deja.get(k)})
            if reclasser and deja["genre"] != l["genre"]:
                _reclasser(deja, l["genre"])
            continue
        l = dict(l, trouve=jour)
        if _a_annoncer(l):
            l["a_signaler"] = True     # mis sur TOUS les nouveaux liens : ce fichier public ne dit rien des favoris
        connus.append(l)
        nouveaux.append(l)
    if connus:
        ordre = {"version": 0, "resultats": 0, "protocole": 1, "liee": 2}
        connus.sort(key=lambda l: (ordre.get(l["genre"], 3), bool(l.get("preprint")), l.get("date", "")))
        e["liens"] = connus[:MAX_LIENS]
    # au-delà de MAX_LIENS, un lien est retrouvé puis écarté chaque semaine : il ne compte pas
    return sum(any(l is x for x in e.get("liens", [])) for l in nouveaux)


def suivre(cfg: dict, http=None) -> int:
    """Revérifie essais et preprints ; renvoie le nombre de nouveaux liens."""
    o = cfg.get("suivi") or {}
    if not o.get("actif", True):
        return 0
    base = pipeline.charger().articles
    if not base:
        return 0
    http = http or Http(cfg.get("contact_email", ""))
    auj = aujourd_hui()
    suivi = charger()
    ids = {a["id"] for a in base}
    suivi["articles"] = {k: v for k, v in suivi["articles"].items() if k in ids}     # articles purgés
    client = Client(http, o.get("max_requetes", 120), o.get("duree_max_minutes", 12))
    vu = lambda a: (suivi["articles"].get(a["id"]) or {}).get("verifie", "")         # jamais vus d'abord
    dus = sorted((a for a in base if _a_revoir(a, suivi["articles"], auj, o.get("revoir_jours", 6))), key=vu)
    essais = [a for a in dus if a.get("essai_registre") and a.get("nct")]
    # la version publiée d'un preprint ne change plus : une fois trouvée, on ne la cherche plus
    preprints = [a for a in dus if _est_preprint(a) and not (suivi["articles"].get(a["id"]) or {}).get("liens")]
    nouveaux = verifies = 0

    for lot, infos, liens, complet in chercher_essais(client, cfg, essais, base):
        for a in lot:
            nouveaux += _ajouter(suivi, a, liens.get(a["nct"], []), auj.isoformat(),
                                 reclasser=complet and a["nct"] in infos)
            e = suivi["articles"][a["id"]]
            if a["nct"] in infos:
                for k in ("fin", "declaree"):
                    e.pop(k, None)
                    if infos[a["nct"]][k]:
                        e[k] = infos[a["nct"]][k]
            if complet:                # sinon : revu la semaine prochaine, et on n'affirme rien
                e["verifie"] = auj.isoformat()
                verifies += 1

    trouves: dict[str, dict] = {}
    faits = []
    for lot, liens, complet in chercher_preprints(client, cfg, preprints):
        trouves.update(liens)
        faits += [(a, complet) for a in lot]
    # complément : une requête par preprint, à tour de rôle (jamais demandés d'abord, puis les moins récemment)
    demande = lambda a: (suivi["articles"].get(a["id"]) or {}).get("biorxiv", "")
    reste = [a for a, _ in faits if a["doi"].startswith(PREFIXES_BIORXIV) and a["doi"] not in trouves]
    echecs = 0
    for a in sorted(reste, key=lambda a: (demande(a), a.get("date", "")))[:o.get("biorxiv_max", 40)]:
        try:
            l = _biorxiv(client, a)
            echecs = 0
            if l:
                trouves[a["doi"]] = l
        except Epuise:
            break
        except Exception as ex:        # un preprint en échec ne bloque pas les suivants
            echecs += 1
            log.info("Suivi : bioRxiv/medRxiv, %s sans réponse (%s)", a["doi"], type(ex).__name__)
        # noté même en échec : sinon il reviendrait en tête chaque semaine
        suivi["articles"].setdefault(a["id"], {})["biorxiv"] = auj.isoformat()
        if echecs >= 3:                # service en panne : inutile d'insister
            break
    try:
        _completer_liens(client, list(trouves.values()), base)
    except Exception as ex:            # il manquera la revue ou la date, pas le lien
        log.info("Suivi : précisions sur les articles publiés incomplètes (%s)", type(ex).__name__)
    for a, complet in faits:
        nouveaux += _ajouter(suivi, a, [trouves[a["doi"]]] if a["doi"] in trouves else [], auj.isoformat())
        if complet:
            suivi["articles"][a["id"]]["verifie"] = auj.isoformat()
            verifies += 1

    suivi["articles"] = {k: v for k, v in suivi["articles"].items() if v}
    suivi["maj"] = auj.isoformat()
    sauver(suivi)                      # avant la notification : rien n'est perdu si ntfy ne répond pas
    log.info("Suivi : %d essais et %d preprints à revoir, %d vérifiés, %d nouveau(x) lien(s), %d requêtes",
             len(essais), len(preprints), verifies, nouveaux, client.n)
    try:
        signaler(cfg, suivi, base)
    except Exception as ex:            # liens toujours « à signaler » : on retentera la semaine prochaine
        log.warning("Suivi : notification non envoyée (%s)", type(ex).__name__)
    return nouveaux


# ---------------------------------------------------------------- favoris : une notification
def signaler(cfg: dict, suivi: dict, base: list[dict]) -> bool:
    """Une seule notification pour les favoris dont la publication vient d'être trouvée."""
    a_dire = {k: [l for l in e.get("liens", []) if l.get("a_signaler")] for k, e in suivi["articles"].items()}
    a_dire = {k: v for k, v in a_dire.items() if v}
    if not a_dire:
        return False
    from . import notifications, retractions, sante      # imports locaux : ces modules dépendent de pipeline
    favoris = retractions.favoris()
    if favoris is None and notifications.etat_configure():
        return False                   # favoris illisibles aujourd'hui : on retentera
    concernes = [(a, a_dire[a["id"]][0]) for a in base if a["id"] in a_dire and a["id"] in (favoris or set())]
    envoye = False
    if concernes:
        lignes = "\n".join(f"• {a.get('titre', '')[:140]}\n  {_libelle(l)} : {_precision(l)}\n  {_adresse(l)}".rstrip()
                           for a, l in concernes[:10])
        titre = ("📄 SciFeed Prime : un de tes favoris a été publié" if len(concernes) == 1
                 else f"📄 SciFeed Prime : {len(concernes)} de tes favoris ont été publiés")
        # toucher la notification : la fiche dans SciFeed, comme celles du matin ; l'adresse de l'éditeur est
        # dans le texte (le lien n'arrive sur la fiche qu'à la collecte suivante)
        site, (a, l) = notifications.adresse_site(cfg), concernes[0]
        clic = notifications.lien_article(site, a["id"]) if site else _adresse(l)
        envoye = bool(sante.envoyer_ntfy(cfg, titre, lignes, (cfg.get("suivi") or {}).get("priorite", 3),
                                         ["page_facing_up"], clic))
    for liens in a_dire.values():
        for l in liens:
            l.pop("a_signaler", None)
    sauver(suivi)
    return envoye


# ---------------------------------------------------------------- affichage sur le site
MOIS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


def _mois_annee(date: str) -> str:
    d = _jour(date)
    if not d:
        return ""
    return str(d.year) if len(date) == 4 else f"{MOIS[d.month - 1]} {d.year}"


def _adresse(l: dict) -> str:
    if l.get("doi"):
        return "https://doi.org/" + quote(l["doi"], safe="/:;()._-")
    return f"https://pubmed.ncbi.nlm.nih.gov/{quote(l.get('pmid', ''))}/"


def _libelle(l: dict) -> str:
    if l["genre"] == "resultats" and l.get("preprint"):
        return "Résultats en preprint (non relu)"
    return {"version": "Publié depuis", "resultats": "Résultats publiés", "protocole": "Protocole publié"}.get(
        l["genre"], "Publication liée à l'essai")


def _precision(l: dict) -> str:
    return ", ".join(x for x in (l.get("revue"), _mois_annee(l.get("date", ""))) if x) or l.get("doi") or f"PMID {l.get('pmid')}"


def _rien_trouve(e: dict, auj: dt.date, mois: int) -> dict | None:
    """« Aucune publication trouvée » : seulement si l'essai est terminé depuis plus de `mois` mois et que
    la dernière recherche, complète, est récente, et si le registre n'en déclare aucune. On dit ce qu'on a cherché, jamais que rien n'existe."""
    fin, vu = _jour(e.get("fin")), _jour(e.get("verifie"))
    if e.get("liens") or e.get("declaree") or not fin or not vu or (auj - vu).days > 60:
        return None
    if (auj.year - fin.year) * 12 + auj.month - fin.month <= mois:
        return None
    return {"l": "Aucune publication trouvée", "x": f"essai terminé en {_mois_annee(e['fin'])}"}


def enrichir_pour_site(articles: list[dict], cfg: dict) -> None:
    """Ajoute à chaque article concerné `suivi` : [{l: libellé, x: précision, u: adresse, b: badge}].
    Rien n'est ajouté aux autres. `articles` : les copies préparées par site.py, jamais la base."""
    o = cfg.get("suivi") or {}
    if not o.get("actif", True):
        return
    try:
        suivi = charger()["articles"]
        if not suivi:
            return
        auj, mois = aujourd_hui(), o.get("sans_publication_mois", 24)
        par_cle = {(k, str(a[k])): a for a in articles for k in ("doi", "pmid") if a.get(k)}
        for a in articles:
            e = suivi.get(a["id"])
            if not e:
                continue
            for l in e.get("liens", []):
                ligne = {"l": _libelle(l), "x": _precision(l), "u": _adresse(l)}
                if l["genre"] in ("resultats", "version") and not l.get("preprint"):
                    ligne["b"] = "publié depuis" if l["genre"] == "version" else "résultats publiés"
                    f = a.get("fiche") or {}
                    if l["genre"] == "resultats" and f.get("modele") == "registre":     # fiche écrite à l'inscription
                        a["fiche"] = dict(f, verdict=(f.get("verdict") or "").replace(" — pas encore de résultats", ""))
                a.setdefault("suivi", []).append(ligne)
                # lien retour sur l'article publié, s'il est dans la base
                p = par_cle.get(("doi", l.get("doi"))) or par_cle.get(("pmid", l.get("pmid")))
                if p is not None and p is not a:
                    p.setdefault("suivi", []).append(
                        {"l": "Essai enregistré" if a.get("essai_registre") else "Version preprint",
                         "x": a.get("nct") or ", ".join(x for x in (a.get("revue"), _mois_annee(a.get("date", ""))) if x),
                         "u": a.get("url", "")})
            rien = _rien_trouve(e, auj, mois) if a.get("essai_registre") else None
            if rien:
                a.setdefault("suivi", []).append(rien)
    except Exception as ex:            # facultatif : le site se génère toujours
        log.warning("Suivi des publications non affiché : %s", ex)
