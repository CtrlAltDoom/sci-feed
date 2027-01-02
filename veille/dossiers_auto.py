"""Dossiers par thème, facultatifs : les études de référence d'un thème (ou de deux thèmes croisés), sans avis.

Choisis dans l'appli (réglages › Dossiers de preuves), éteints au départ. Une fois par semaine et par dossier,
PubMed est interrogé sans limite de date, et trois listes sont gardées : recommandations, synthèses, essais
avec tirage au sort. Le type vient de PubMed, le classement du nombre de citations par an (OpenAlex), et la
conclusion est celle des auteurs, recopiée telle quelle. L'IA ne fait que la traduire : une traduction qui
change un nombre ou perd une négation est refusée.
Consensus (juger) : si une question commune a un sens, l'IA range la conclusion de chaque synthèse et de chaque
essai (oui, peut-être, mitigé, non), phrase recopiée à l'appui ; l'appli ne fait que compter.

À ne pas confondre avec les dossiers écrits et relus à part (dossiers/*.json, veille/dossiers.py)."""
from __future__ import annotations

import datetime as dt
import json
import re
import time

from . import controle, methode, pipeline
from .core import aujourd_hui, avis, contient, doi_propre, empreinte, log, titre_normalise
from .sources import openalex, pubmed

MAX_DOSSIERS = 10
JOURS = 7                                       # entre deux recherches pour un même dossier
EXAMINES = 200                                  # articles lus au plus par type
# nature -> (types de publication PubMed, nombre gardé)
NATURES = {
    "recommandation": (("Practice Guideline", "Guideline"), 5),
    "synthese": (("Systematic Review", "Meta-Analysis"), 8),
    "essai": (("Randomized Controlled Trial",), 10),
}
TYPES = {"recommandation": {"Practice Guideline", "Guideline"},
         "synthese": {"Systematic Review", "Meta-Analysis", "Network Meta-Analysis"},
         "essai": {"Randomized Controlled Trial"}}
IDENT = re.compile(r"[a-z0-9_]{1,45}(?:\+[a-z0-9_]{1,45})?")


# ---------------------------------------------------------------- ce qui est demandé dans l'appli
def demandes(etat: dict | None, themes: list[dict]) -> list[dict]:
    """[{id, themes: [ids], noms: [noms]}] : un ou deux thèmes encore suivis ; le reste est ignoré."""
    try:
        choix = json.loads(((etat or {}).get("reglages") or {}).get("dossiers") or "[]")
    except (ValueError, TypeError, AttributeError):
        return []
    par_id, sortie = {t["id"]: t for t in themes}, {}
    for c in choix if isinstance(choix, list) else []:
        if not isinstance(c, str) or not IDENT.fullmatch(c):
            continue
        ids = sorted(set(c.split("+")))
        if all(i in par_id for i in ids):
            d = identifiant(ids)
            sortie.setdefault(d, {"id": d, "themes": ids, "noms": [par_id[i].get("nom") or i for i in ids]})
    return list(sortie.values())[:MAX_DOSSIERS]


def identifiant(ids: list[str]) -> str:
    """« m_hypnose », « sii » -> « auto-m-hypnose--sii » (adresse et nom de fichier ; même règle dans app.js)."""
    return "auto-" + "--".join(i.replace("_", "-") for i in sorted(ids))


# ---------------------------------------------------------------- fichier
def _fichier():
    return pipeline.DATA / "dossiers-auto.json"        # lu à l'appel (les tests déplacent DATA)


def charger() -> dict:
    try:
        s = json.loads(_fichier().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = {}
    return {k: v for k, v in s.items() if isinstance(v, dict)} if isinstance(s, dict) else {}


def _sauver(tout: dict):
    pipeline.DATA.mkdir(exist_ok=True)
    _fichier().write_text(json.dumps(tout, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- recherche
def _groupes(theme: dict) -> list[list[str]]:
    return theme.get("_groupes") or theme.get("groupes") or []


def requete(themes: list[dict], nature: str) -> str:
    """Un thème : ses mots dans le titre. Deux thèmes : l'un au moins dans le titre, l'autre dans le titre ou le résumé."""
    terme = lambda t, champ: f'"{t}"[{champ}]' if re.search(r"[ /-]", t) else f"{t}[{champ}]"
    dans = lambda th, champ: " AND ".join("(" + " OR ".join(terme(t, champ) for t in g) + ")" for g in _groupes(th))
    if len(themes) == 1:
        sujet = dans(themes[0], "ti")
    else:
        a, b = themes
        sujet = f"(({dans(a, 'ti')}) AND ({dans(b, 'tiab')})) OR (({dans(a, 'tiab')}) AND ({dans(b, 'ti')}))"
    return f"({sujet}) AND (" + " OR ".join(f'"{t}"[pt]' for t in NATURES[nature][0]) + ")"


def _dans_le_sujet(a: dict, themes: list[dict]) -> bool:
    """PubMed élargit parfois une expression qu'il ne connaît pas : on revérifie les mots-clés."""
    titre, tout = a["titre"].lower(), f"{a['titre']}\n{a.get('resume') or ''}".lower()
    ok = lambda th, texte: bool(_groupes(th)) and all(any(contient(texte, t.lower()) for t in g) for g in _groupes(th))
    return any(ok(th, titre) for th in themes) and all(ok(th, tout) for th in themes)


_PAS_UN_RESULTAT = re.compile(
    r"\bprotocol\b|\bstudy design\b|\bdesign and (?:rationale|method)|\brationale and design\b|\bstatistical analysis plan\b"
    r"|\bsecondary (?:\w+ )?analys[ei]s\b|\bpost[- ]?hoc\b|\bexploratory analys[ei]s\b|\bqualitative\b|\bexperiences of\b|\bexperiences among\b", re.I)


def nature(a: dict) -> str:
    """D'après PubMed seulement. Un essai dont on n'a que le protocole ou une analyse secondaire est écarté."""
    types = set(a.get("types") or [])
    n = next((k for k, v in TYPES.items() if types & v), "")
    if a.get("retracte") or avis(a) or types & {"Published Erratum", "Comment", "Preprint", "Retraction of Publication"}:
        return ""
    if n == "essai" and (_PAS_UN_RESULTAT.search(a["titre"]) or re.search(r"\bwill be (?:\w+ )?(?:randomi[sz]ed|recruited|enrolled|allocated)\b", a.get("resume") or "", re.I)):
        return ""
    if n == "synthese" and re.search(r"\bprotocol\b", a["titre"], re.I):
        return ""
    return n


def _chercher(cfg: dict, http, themes: list[dict], n: str) -> tuple[list[dict], int, int]:
    """(articles, nombre total sur PubMed, première année cherchée ou 0). Thème trop vaste : on resserre les dates."""
    commun = pubmed._params_communs(cfg)
    an, ids, total, depuis = aujourd_hui().year, [], 0, 0
    for recul in (0, 10, 5, 3):
        depuis = an - recul if recul else 0
        dates = {"datetype": "pdat", "mindate": str(depuis), "maxdate": str(an + 1)} if recul else {}
        r = http.get(pubmed.EUTILS + "esearch.fcgi", params=dict(
            commun, db="pubmed", term=requete(themes, n), retmax=EXAMINES, retmode="json", sort="relevance", **dates)).json()["esearchresult"]
        if "idlist" not in r:
            raise ValueError("réponse PubMed inattendue")
        ids, total = r["idlist"], int(r.get("count") or 0)
        time.sleep(0.4)
        if total <= EXAMINES:
            break
    articles = []
    for i in range(0, len(ids), 100):
        articles += pubmed.analyser(http.get(pubmed.EUTILS + "efetch.fcgi", params=dict(
            commun, db="pubmed", id=",".join(ids[i:i + 100]), retmode="xml")).content)
        time.sleep(0.4)
    return [a for a in articles if nature(a) == n and _dans_le_sujet(a, themes)], total, depuis


def _citations(cfg: dict, http, articles: list[dict]) -> dict[str, int]:
    """{pmid: nombre de citations}. OpenAlex muet : {} (l'ordre de PubMed reste)."""
    from .revues import _params
    pmids, sortie = [a["pmid"] for a in articles if a.get("pmid")], {}
    try:
        for i in range(0, len(pmids), 50):
            params = {k: v for k, v in _params(cfg, filter="pmid:" + "|".join(pmids[i:i + 50]),
                                               select="ids,cited_by_count", **{"per-page": 100}).items() if v != ""}
            for w in http.get(openalex.API, params=params).json().get("results") or []:
                pmid = str((w.get("ids") or {}).get("pmid") or "").rstrip("/").rsplit("/", 1)[-1]
                sortie[pmid] = int(w.get("cited_by_count") or 0)
    except Exception as ex:
        log.info("Dossiers par thème : citations indisponibles (%s)", ex)
        return {}
    return sortie


def _age(a: dict) -> float:
    try:
        return max(0.0, (aujourd_hui() - dt.date.fromisoformat(a.get("date") or "")).days / 365)
    except ValueError:
        return 20.0


def choisir(articles: list[dict], n: str, citations: dict[str, int]) -> list[dict]:
    """Recommandations : les plus récentes. Sinon les plus citées par an (un an au moins, pour ne pas
    favoriser un article de la semaine), et toujours les deux plus récentes. Affichées de la plus récente à la plus ancienne."""
    maxi = NATURES[n][1]
    recentes = sorted(articles, key=lambda a: a.get("date") or "", reverse=True)
    if n == "recommandation":
        return recentes[:maxi]
    gardees = {a["pmid"]: a for a in recentes[:2]}
    par_an = lambda a: citations.get(a["pmid"], 0) / max(1.0, _age(a))
    for a in sorted(articles, key=par_an, reverse=True):       # tri stable : à égalité, l'ordre de PubMed
        if len(gardees) >= maxi:
            break
        gardees.setdefault(a["pmid"], a)
    return sorted(gardees.values(), key=lambda a: a.get("date") or "", reverse=True)


# ---------------------------------------------------------------- ce qu'on recopie du résumé
_CONCLUSION = re.compile(r"(?:^|(?<=[.!?\])%]\s)|(?<=\s))(?:AUTHORS?['’]? )?(?:CONCLUSIONS?|Conclusions?|INTERPRETATION|Interpretation)"
                         r"(?: ?\(S\)|\(s\))?(?:(?: AND | and |/| & )[A-Za-z ]{3,40})?\s?:\s*")
# rubrique suivante (« FUNDING: », « TRIAL REGISTRATION: »…) : fin de la conclusion
_SUITE = re.compile(r"\s+(?:[A-Z][A-Z ,/&'’().-]{4,60}|(?:Trial |Clinical trial |Systematic review )?[Rr]egistration(?: number)?|Funding|Keywords)\s?:.*$", re.S)


def conclusion(resume: str | None) -> str:
    """La conclusion annoncée comme telle par les auteurs, mot pour mot ; "" si le résumé n'a pas cette rubrique."""
    trouvees = list(_CONCLUSION.finditer(resume or ""))
    if not trouvees:
        return ""
    texte = _SUITE.sub("", resume[trouvees[-1].end():]).strip()
    if len(texte) < 40:
        return ""
    if len(texte) > 900:                       # coupée à une fin de phrase, et signalée
        texte = re.sub(r"(?s)^(.{200,880}[.!?])\s.*$", r"\1", texte)[:900] + " […]"
    return texte


_N = r"(\d{1,3}(?:[, \u202f\u00a0]\d{3})+|\d{2,6})"
_GENS = r"(?:participants|patients|adults|adolescents|children|individuals|subjects|women|men|people|persons|students|volunteers|infants|veterans|outpatients)"
_TIRES = re.compile(rf"(?<![\d.,]){_N} (?:[\w-]+ ){{0,3}}?{_GENS}\b[^.,;:\d]{{0,60}}?\b(?:were|was|underwent)\b[^.,;:\d]{{0,20}}?\brandom\w*"
                    rf"|\brandomi[sz]ed (?:a total of )?{_N} (?:[\w-]+ ){{0,3}}?{_GENS}\b", re.I)
_REUNIES = re.compile(r"(?<![\d.,])(\d{1,4}) (?:[\w-]+ ){0,2}?(?:studies|trials|RCTs)\b(?!\s+screened)[^.,;:\d]{0,40}?\b(?:were|was) (?:finally |ultimately )?included"
                      r"|\b(?:included|identified) (?:a total of )?(\d{1,4}) (?:eligible |relevant |randomi[sz]ed |controlled |clinical )*(?:studies|trials|RCTs)\b", re.I)


# « two replicate phase 3 trials » : chaque nombre ne vaut que pour l'un d'eux
_PLUSIEURS = re.compile(r"\b(?:two|three|four|2|3|4) (?:[\w-]+,? ){0,7}?(?:trials|studies|RCTs|experiments)\b", re.I)


def taille(a: dict, n: str) -> int | None:
    """Personnes tirées au sort, ou études réunies. Plusieurs nombres possibles : rien, plutôt qu'un nombre faux."""
    motif = {"essai": _TIRES, "synthese": _REUNIES}.get(n)
    if not motif or (n == "essai" and _PLUSIEURS.search(f"{a['titre']}. {a.get('resume') or ''}")):
        return None
    vus = {int(re.sub(r"\D", "", next(g for g in m.groups() if g))) for m in motif.finditer(a.get("resume") or "")}
    return vus.pop() if len(vus) == 1 else None


def _fiche(a: dict, n: str) -> dict:
    sortie = {"pmid": a["pmid"], "doi": a.get("doi") or "", "titre": a["titre"][:400], "revue": a.get("revue") or "", "date": a.get("date") or "",
              "url_libre": a.get("url_libre") or "", "conclusion": conclusion(a.get("resume")), "taille": taille(a, n)}
    if n == "essai":
        vu = methode.reperer(a, "essai randomisé")
        sortie["methode"] = {k: vu[k] for k in ("oui", "non") if vu.get(k)}
    return {k: v for k, v in sortie.items() if v}


# ---------------------------------------------------------------- une fois par semaine
def construire(cfg: dict, http, etat: dict | None, themes: list[dict]) -> int:
    """Met à jour les dossiers demandés. État de l'appli illisible : rien ne change. Une recherche en échec
    garde l'ancienne version et sera retentée le lendemain. Ne lève jamais d'erreur."""
    if not isinstance(etat, dict):
        return 0
    try:
        voulus, anciens = demandes(etat, themes), charger()
        if not voulus and not anciens:
            return 0
        par_id = {t["id"]: t for t in themes}
        tout = {d["id"]: anciens[d["id"]] for d in voulus if d["id"] in anciens}      # un dossier retiré est effacé
        limite, faits = (aujourd_hui() - dt.timedelta(days=JOURS)).isoformat(), 0
        for d in voulus:
            ths = [par_id[i] for i in d["themes"]]
            sujet, vieux = empreinte(json.dumps([_groupes(t) for t in ths])), tout.get(d["id"])
            if vieux and vieux.get("sujet") == sujet and vieux.get("maj", "") > limite:
                vieux["noms"] = d["noms"]
                continue
            try:
                neuf = dict(d, sujet=sujet, maj=aujourd_hui().isoformat(), **_rechercher(cfg, http, ths, vieux))
                if vieux and vieux.get("sujet") == sujet:            # même sujet : question et réponses gardées
                    neuf.update({k: vieux[k] for k in ("question", "question_langue") if k in vieux})
                else:
                    _oublier_consensus(neuf)
                tout[d["id"]] = neuf
                faits += 1
            except Exception as ex:
                log.warning("Dossier par thème « %s » non mis à jour : %s", " × ".join(d["noms"]), ex)
        if tout != anciens or faits:
            _sauver(tout)
        if faits:
            log.info("Dossiers par thème : %d mis à jour", faits)
        return faits
    except Exception as ex:
        log.warning("Dossiers par thème en échec : %s", ex)
        return 0


def _rechercher(cfg: dict, http, themes: list[dict], vieux: dict | None) -> dict:
    traduits = {(e["pmid"], e.get("conclusion")): e for l in ((vieux or {}).get("listes") or {}).values() for e in l}
    listes, totaux = {}, {}
    for n in NATURES:
        articles, total, depuis = _chercher(cfg, http, themes, n)
        cites = _citations(cfg, http, articles) if n != "recommandation" and len(articles) > NATURES[n][1] else {}
        listes[n] = [_fiche(a, n) for a in choisir(articles, n, cites)]
        totaux[n] = {"total": total, "depuis": depuis}
        for e in listes[n]:                                  # traduction déjà faite : gardée
            avant = traduits.get((e["pmid"], e.get("conclusion"))) or {}
            e.update({k: avant[k] for k in ("traduction", "essais", *_JUGE) if k in avant})
    return {"listes": listes, "totaux": totaux}


# ---------------------------------------------------------------- traduction, et rien d'autre
CONSIGNES = """Tu traduis en français des conclusions d'articles scientifiques.
Traduis fidèlement, phrase par phrase : garde chaque réserve (may, might, uncertain), chaque négation et chaque nombre en chiffres.
N'ajoute rien, n'enlève rien, n'explique rien. Garde les sigles.
Réponds par un SEUL objet JSON : {"items": [{"id": "...", "traduction": "..."}]}"""
_NEGATION = re.compile(r"\b(?:not|no|nor|neither|cannot|without)\b|n't\b", re.I)
_NEGATION_FR = re.compile(r"\b(?:ne|pas|aucune?|non|sans|ni|jamais|rien)\b|\bn['’]", re.I)


def _nombres(t: str) -> set[str]:
    t = re.sub(r"(?<=\d)[, \u202f\u00a0](?=\d{3}(?!\d))", "", t)
    return {x.replace(",", ".") for x in re.findall(r"\d+(?:[.,]\d+)?", t)}


def fidele(original: str, traduction: str) -> bool:
    """Contrôle simple : mêmes nombres, négations gardées, longueur plausible."""
    return bool(0.5 < len(traduction) / max(1, len(original)) < 2.2 and _nombres(original) == _nombres(traduction)
                and (not _NEGATION.search(original) or _NEGATION_FR.search(traduction)))


def traduire(cfg: dict, client, maxi: int = 12) -> int:
    """Une question par passage IA, deux essais au plus par conclusion. Sans traduction : le texte original."""
    try:
        tout = charger()
        attente = [e for d in tout.values() for l in (d.get("listes") or {}).values() for e in l
                   if e.get("conclusion") and not e.get("traduction") and e.get("essais", 0) < 2][:maxi]
        if not attente:
            return 0
        from .resume_ia import _extraire_json        # import local : resume_ia appelle ce module
        par_id = {f"c{i}": e for i, e in enumerate(attente)}
        try:
            contenu, _ = client.completer(CONSIGNES, "\n\n".join(f"### id: {k}\n{e['conclusion']}" for k, e in par_id.items()))
            items = _extraire_json(contenu).get("items") or []
        except ValueError:
            items = []
        reponses, n = {str(i.get("id", "")).strip(): i.get("traduction") for i in items if isinstance(i, dict)}, 0
        for k, e in par_id.items():
            e["essais"] = e.get("essais", 0) + 1
            t = str(reponses.get(k) or "").strip()
            if fidele(e["conclusion"], t):
                e["traduction"] = t
                n += 1
        _sauver(tout)
        log.info("Dossiers par thème : %d conclusion(s) traduite(s) sur %d", n, len(attente))
        return n
    except Exception as ex:
        log.warning("Dossiers par thème : pas de traduction (%s)", ex)
        return 0


# ---------------------------------------------------------------- consensus : ranger chaque conclusion, rien calculer
AVIS = ("oui", "peut-etre", "mitige", "non")       # codes sans accent, traduits à l'affichage
_JUGE = ("avis", "preuve", "essais_avis")
CONSIGNES_CONSENSUS = """Tu ranges des conclusions d'articles scientifiques selon leur réponse à UNE question fermée.
Sujet du dossier : {sujet}.
{question}
Pour chaque conclusion, « reponse » est l'un de ces mots :
- "oui" : les auteurs concluent nettement que oui ;
- "peut-être" : oui, mais avec une réserve sur la solidité (may, might, promising, limited evidence, low certainty) ;
- "mitigé" : oui sur un critère, un moment ou un groupe, non sur un autre ;
- "non" : pas d'effet, pas de différence avec le groupe comparé, ou effet défavorable ;
- "autre question" : la conclusion ne répond pas à la question, ou tu hésites.
« citation » : les mots de la conclusion, recopiés tels quels en anglais, qui le montrent (5 mots au moins).
Ne te sers que du texte donné, jamais de ce que tu sais par ailleurs.
Réponds par un SEUL objet JSON : {{"question": "...", "items": [{{"id": "...", "reponse": "...", "citation": "..."}}]}}"""
_QUESTION_CONNUE = "Question, à recopier telle quelle : {q}"
_QUESTION_A_ECRIRE = """Écris d'abord cette question, en {langue}, courte, sans sigle inexpliqué, à laquelle on répond par oui ou par non : « X améliore-t-il Y ? ».
Elle doit porter sur le sujet du dossier, et la plupart des conclusions doivent y répondre. Formule-la pour que « oui » veuille dire que l'intervention étudiée marche.
Si le sujet est une maladie ou un domaine où des interventions différentes sont étudiées, aucune question commune n'a de sens : rends "question": "" et "items": []."""
# une réserve sur la solidité dans la phrase citée : jamais « oui » tout court
_RESERVE = re.compile(r"\b(?:may|might|could|possibl[ey]|potential(?:ly)?|promising|preliminary|uncertain|inconclusive|insufficient"
                      r"|(?:low|limited|weak|poor)[- ](?:\w+[- ])?(?:certainty|quality|evidence))\b", re.I)


def _oublier_consensus(d: dict):
    for k in ("question", "question_langue"):
        d.pop(k, None)
    for l in d["listes"].values():
        for e in l:
            for k in _JUGE:
                e.pop(k, None)


def juger(cfg: dict, client, maxi: int = 3) -> int:
    """Une question par dossier, `maxi` dossiers par passage, deux essais par conclusion. Une réponse sans phrase
    recopiée de la conclusion est refusée. Les recommandations ne comptent pas : ce ne sont pas des résultats."""
    faits = 0
    try:
        tout, passages = charger(), 0
        from .resume_ia import _extraire_json
        for d in tout.values():
            if d.get("question") == "":                       # pas de question commune : on n'insiste pas
                continue
            attente = [e for n in ("synthese", "essai") for e in d["listes"].get(n) or []
                       if e.get("conclusion") and not e.get("avis") and e.get("essais_avis", 0) < 2]
            if not attente or passages >= maxi:
                continue
            passages += 1
            par_id = {f"c{i}": e for i, e in enumerate(attente)}
            systeme = CONSIGNES_CONSENSUS.format(sujet=" × ".join(d["noms"]), question=_QUESTION_CONNUE.format(q=d["question"]) if d.get("question")
                                                 else _QUESTION_A_ECRIRE.format(langue="français"))
            try:
                contenu, _ = client.completer(systeme, "\n\n".join(f"### id: {k}\nTitre : {e['titre']}\n{e['conclusion']}" for k, e in par_id.items()))
                r = _extraire_json(contenu)
            except ValueError:
                r = {}
            for e in attente:
                e["essais_avis"] = e.get("essais_avis", 0) + 1
            if not isinstance(r, dict) or not isinstance(r.get("question"), str):
                continue
            q = r["question"].strip()
            if not d.get("question"):
                if q and not (q.endswith("?") and 10 <= len(q) <= 200):
                    continue
                d["question"], d["question_langue"] = q, "fr"
            if not d["question"]:
                continue
            for i in r.get("items") or []:
                e = par_id.get(str(i.get("id", "")).strip()) if isinstance(i, dict) else None
                avis_ = str(i.get("reponse") or "").strip(" .").lower().replace("ê", "e").replace("é", "e") if e else ""
                if avis_ == "autre question":
                    e["avis"] = avis_
                elif avis_ in AVIS and controle.citation_presente(i.get("citation"), e["conclusion"]):
                    e["preuve"] = str(i["citation"]).strip()[:400]
                    e["avis"] = "peut-etre" if avis_ == "oui" and _RESERVE.search(e["preuve"]) else avis_
                    faits += 1
        if passages:
            _sauver(tout)
            log.info("Consensus : %d conclusion(s) rangée(s)", faits)
    except Exception as ex:
        log.warning("Consensus non calculé (%s)", ex)
    return faits


# ---------------------------------------------------------------- pour le site
def pour_le_site(articles: list[dict]) -> list[dict]:
    """Dossiers prêts à afficher, avec les études fortes des 30 derniers jours venues de la veille."""
    limite, sortie = (aujourd_hui() - dt.timedelta(days=30)).isoformat(), []
    for d in charger().values():
        connus = {x for l in d["listes"].values() for e in l for x in (e["pmid"], doi_propre(e.get("doi")), titre_normalise(e["titre"])) if x}
        nouveaux = []
        for a in articles:
            if (a.get("ajoute_le") or "") < limite or not set(d["themes"]) <= set(a.get("themes") or []) or a.get("essai_registre"):
                continue
            n = nature(a)
            if not n or connus & {a.get("pmid"), doi_propre(a.get("doi")), titre_normalise(a["titre"])}:
                continue
            nouveaux.append({"id": a["id"], "titre": (a.get("fiche") or {}).get("titre_court") or a["titre"], "nature": n,
                             "revue": a.get("revue") or "", "date": a.get("date") or "", "ajoute_le": a["ajoute_le"]})
        nouveaux.sort(key=lambda x: (x["ajoute_le"], x["date"]), reverse=True)
        sans = ("essais", "essais_avis")
        listes = {n: [{k: v for k, v in e.items() if k not in sans} for e in l] for n, l in d["listes"].items()}
        sortie.append({"id": d["id"], "auto": True, "titre": " × ".join(d["noms"]), "themes": d["themes"], "maj": d["maj"],
                       "listes": listes, "totaux": d["totaux"], **({"question": d["question"]} if "question" in d else {}), "nouveaux": nouveaux[:15]})
    return sortie
