"""Ce que l'abstract dit de la méthode, sans IA : rapporté, exclu par les auteurs, ou non rapporté.

Calculé à chaque génération du site (donc aussi pour les anciennes fiches) avec des motifs simples.
Aucun jugement de qualité : un abstract ne le permet pas. « Non rapporté » ne veut pas dire « absent » :
l'article complet peut le préciser, et l'appli le dit.
Seuls les éléments qui ont un sens pour le type d'étude sont renvoyés (pas d'aveugle pour une transversale)."""
from __future__ import annotations

import re
import unicodedata

ESSAI = ("tirage", "aveugle", "comparaison", "effectif", "preenregistrement")
# type d'étude -> éléments attendus : signalés aussi quand l'abstract n'en parle pas
ATTENDUS = {
    "essai randomisé": ESSAI, "essai non randomisé": ESSAI, "protocole": ESSAI,
    "expérimentale": ("tirage", "comparaison", "effectif"),
    "cohorte": ("effectif",), "cas-témoins": ("effectif",),       # comparaison : souvent implicite
    "transversale": ("effectif",), "qualitative": ("effectif",), "méthodes mixtes": ("effectif",),
    "validation psychométrique": ("effectif",),
    "méta-analyse": ("etudes", "preenregistrement"), "revue systématique": ("etudes", "preenregistrement"),
}
# type d'étude -> éléments signalés seulement quand l'abstract les rapporte
FACULTATIFS = {"cohorte": ("comparaison", "preenregistrement"), "cas-témoins": ("comparaison", "preenregistrement"),
               "expérimentale": ("aveugle", "preenregistrement"),
               **{t: ("preenregistrement",) for t in ("transversale", "qualitative",
                                                      "méthodes mixtes", "validation psychométrique")}}


def _re(*motifs: str) -> re.Pattern:
    return re.compile("|".join(motifs), re.I)


_REVUE = _re(r"\b(?:meta-?analy|systematic review|scoping review|umbrella review)\w*")
_OBSERVATION = _re(r"\b(?:cohort|observational|cross-sectional|longitudinal|qualitative|case-control|registry)\b")
_RETROSPECTIF = _re(r"\bretrospective(?:ly)?\b(?:[ ,-]+[\w-]+){0,2} (?:cohort|study|review|analysis|chart|data)\b")
_ANGLAIS = _re(r"\b(?:the|of|and|with|was|were)\b")


# --- tirage au sort
_TIRAGE = _re(r"\brandomi[sz](?:ed|ation|ing|e)\b", r"\brandom(?:ly)? (?:\w+ )?(?:assign|allocat|divid|distribut|receiv)\w*",
              r"\b(?:assigned|allocated|divided|distributed)\b[^.;]{0,40}\b(?:at random|randomly)\b",
              r"\brandom (?:assignment|allocation|order|number table)\b", r"\bRCT\b")
_TIRAGE_NON = _re(r"\bnon-? ?randomi[sz]ed\b", r"\bnon-? ?random(?:ly)? (?:assign|allocat)\w*", r"\bunrandomi[sz]ed\b",
                  r"\bnot (?:\w+ )?random(?:ly)? (?:assign|allocat|divid)\w*",
                  r"\b(?:not|without|lack of|absence of|no) (?:\w+ ){0,2}randomi[sz](?:ed|ation)\b", r"\bquasi-?experiment\w*",
                  r"\brather than (?:being )?randomi[sz]\w+")
# --- aveugle
_AVEUGLE = _re(r"\b(?:single|double|triple|quadruple|observer|assessor|rater|evaluator|investigator|participant|patient|"
               r"outcome|examiner|analyst)s?[ -](?:and[ -]\w+[ -])?(?:blind|mask)(?:ed|ing)?\b",
               r"\b(?:blinded|masked) (?:to|assess\w*|outcome|rat\w+|evaluat\w+|observ\w+|investigat\w+|review\w*|examin\w+|"
               r"analys\w+|trial|study|stud\w+|randomi\w+|placebo|sham|manner|fashion|pathologist\w*|reader\w*)",
               r"\b(?:were|was|are|be|remained|kept) (?:\w+ )?blinded\b", r"\bblinding\b", r"\bblindly\b",
               r"\b(?:assessors?|analysts?|raters?|participants|patients|investigators|clinicians) (?:were|was|are|will be) masked\b",
               r"\bblind(?:ed)? (?:[\w-]+ ){0,5}(?:assess|evaluat|rat|scor)\w*")
_AVEUGLE_NON = _re(r"\bun-?blinded\b", r"\bnon-?blinded\b", r"\bopen[- ]label(?:l?ed)?\b",
                   r"\b(?:not|without|lack of|absence of|no|neither) (?:\w+ ){0,3}(?:blind|mask)(?:ed|ing)\b")
# --- groupe de comparaison
_COMPARAISON = _re(
    r"\b(?:control|comparison|comparator|placebo|sham|waitlist|wait-list|waiting[- ]list|reference|usual[- ]care|"
    r"standard[- ]care|vehicle|saline)[ -](?:\w+ )?(?:groups?|arms?|conditions?|participants|subjects|cohorts?|"
    r"individuals|controls?|volunteers|animals|mice|rats)\b",
    r"\bhealthy (?:groups?|controls?|comparison)\b", r"\b(?:or|and|versus|vs\.?) (?:saline|vehicle|placebo|sham)\b",
    r"\b(?:placebo|sham|waitlist|wait-list|usual care|active)[- ]controlled\b", r"\bcontrolled (?:trial|study|before)\b",
    r"\b(?:versus|vs\.?|compared (?:with|to)|relative to|than) (?:an? |the |those )?(?:\w+[ -]){0,2}?"
    r"(?:placebo|sham|controls?|waitlist|waiting|usual care|treatment as usual|TAU|standard|vehicle|healthy|"
    r"treatment-as-usual|non-?\w+ group|comparison)\b",
    r"\b(?:assigned|allocated|divided|randomi[sz]ed) (?:in)?to (?:an? |the )?(?:\w+ )?controls?\b",
    r"\b(?:matched|healthy|non-clinical|community|neurotypical) (?:\w+ )?controls?\b", r"\bcontrols\b", r"\bcross-?over\b",
    r"\b(?:two|three|four|2|3|4|both|between|parallel)[- ](?:\w+[- ])?(?:groups?|arms?)\b",
    r"\b(?:placebo|sham) (?:tablet|capsule|stimulation|treatment|pill|acupuncture|control)\w*", r"\bRCT\b",
    r"\b(?:intervention|experimental|treatment) group\b", r"\bE?TAU\b", r"\b(?:treatment|care)[ -]as[ -]usual\b",
    r"\bbetween-?[ -]?(?:groups?|arms?)\b", r"\bgroup (?:×|x|by|\*) time\b", r"\btime (?:×|x|by|\*) group\b",
    r"\bcompar(?:ed|ing|ison) (?:with|to|between|of)\b[^.;]{0,60}\b(?:groups?|arms?|procedures?)\b", r"\brandomi[sz]ed controlled\b")
_COMPARAISON_NON = _re(r"\bsingle-?[ -]?(?:arm|group)\b", r"\bone-?[ -]?(?:arm|group)\b", r"\buncontrolled\b(?! (?:\w+ )?(?:eating|diabetes|asthma|hypertension|pain|symptoms?|worry))",
                       r"\b(?:no|without(?: an?)?|lack of(?: an?)?|absence of(?: an?)?|lacked an?) (?:\w+ ){0,2}"
                       r"(?:control|comparison|comparator)\b")
# --- effectif
_NOMBRE = (r"(?<!at least )(?!(?:19|20)\d\d\b)(?<![\d.,])(?:\d{1,3}(?:[, ]\d{3})+|\d+|(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
           r"(?:thir|four|fif|six|seven|eigh|nine)teen|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:-\w+)?)(?: hundred(?: and [\w-]+)?)?)"
           r"(?![ -]?(?:%|times|fold|years?|months?|weeks?|days?|hours?|min))")
_GENS = (r"(?:participants?|patients?|adults?|adolescents?|children|individuals?|subjects?|women|men|students?|people|"
         r"persons?|respondents?|volunteers?|outpatients?|inpatients?|youths?|controls?|veterans?|parents?|caregivers?|"
         r"families|dyads?|couples?|mothers?|nurses?|physicians?|clinicians?|professionals?|workers?|therapists?|"
         r"undergraduates?|females?|males?|rats|mice|dogs|cats|pigs|piglets|monkeys|animals|infants|cases|survivors|members|users|records|girls|boys|"
         r"employees|teachers|pairs|twins|interviewees|informants|residents)")
_EFFECTIF = _re(r"\bn ?[=≈] ?\d", rf"\b{_NOMBRE} (?:[\w/'’()-]+,? (?:and )?){{0,6}}?{_GENS}\b(?!-|[ ](?:questions?|educat|information|forums?|resources?|interviews?))",
                rf"\b(?:sample|cohort|total|population)(?: size)? (?:of|was|comprised|included|consisted of) (?:\w+ )?{_NOMBRE}\b")
# --- préenregistrement
_PREENR = _re(r"\bpre-?regist(?:ered|ration|ry)\b", r"\bNCT ?\d{6,8}\b", r"\bISRCTN ?\d+", r"\bPROSPERO\b", r"\bCRD ?4?\d{6,}",
              r"\bACTRN ?\d+", r"\bChiCTR[\w-]*\d", r"\bDRKS ?\d+", r"\bIRCT ?\d*", r"\bCTRI/\d+", r"\bUMIN\d+", r"\bjRCT\w*\d",
              r"\bKCT ?\d+", r"\bNTR ?\d+", r"\bTCTR ?\d+", r"\bRBR-\w+", r"\bPACTR ?\d+", r"\bEudraCT\b", r"\bclinicaltrials\.gov\b",
              r"\btrial registration\b", r"\bOSF Registries\b", r"(?<!co-)\bregistered (?:with|at|in|on|under|prospectively|report)\b",
              r"\b(?:prospectively|retrospectively) registered\b", r"\bINPLASY\w*")
_PREENR_NON = _re(r"\bnot (?:\w+ )?(?:pre-?)?registered\b", r"\bretrospective(?:ly)? regist(?:ered|ration)\b")
# « patients registered in the national registry », « registered trials are needed » : pas ce protocole-ci
_INSCRITS = _re(rf"\b{_GENS}\b(?:(?!\b(?:trial|study|protocol|review|registration)\b)[^.;]){{0,100}}?\bregistered (?:with|at|in|on|under)\b",
                rf"\bregistered,? (?:[\w-]+,? ){{0,3}}(?:trials|studies|RCTs)\b")       # essais à faire, ou d'autres
_RECHERCHE = _re(r"\bsearch\w*\b", r"\bdatabases?\b", r"\b(?:MEDLINE|PubMed|Embase|Cochrane)\b")   # registre fouillé, pas inscription
# --- nombre d'études d'une revue
_ETUDES = _re(rf"\b{_NOMBRE} (?:[\w/'’()-]+,? (?:and )?){{0,5}}?(?:studies|trials|RCTs?|articles|papers|publications|reviews|"
              r"meta-analyses|cohorts|reports|datasets)\b", r"\b[nk] ?= ?\d")

_MOTIFS = {"tirage": (_TIRAGE, _TIRAGE_NON), "aveugle": (_AVEUGLE, _AVEUGLE_NON),
           "comparaison": (_COMPARAISON, _COMPARAISON_NON), "effectif": (_EFFECTIF, None),
           "preenregistrement": (_PREENR, _PREENR_NON), "etudes": (_ETUDES, None)}

# phrases qui parlent d'autres travaux (à faire, ou déjà publiés), pas de cette étude
_AILLEURS = _re(r"\b(?:future|further|larger|additional|subsequent|more|previous|prior|earlier|existing|well-designed)\b"
                r"[^.;]{0,60}\b(?:trials?|stud(?:y|ies)|research|RCTs?|work|investigations?)\b",
                r"\b(?:trials?|studies|RCTs?|research)\b[^.;]{0,40}\b(?:needed|warranted|required|necessary)\b",
                r"\bmendelian randomi[sz]ation\b")


# données reprises d'un essai : ses groupes ne sont pas forcément comparés ici
_REPRISE = _re(r"\b(?:arms?|data|dataset|subsample|subset|participants|patients) (?:of|from|in) (?:an? |the |our )?"
               r"(?:[\w-]+ ){0,3}?(?:randomi[sz]ed|controlled|RCT|clinical trial)\b(?: controlled)?")
_BRAS = _re(r"\barm (?:of|from) (?:an? |the |our )?(?:[\w-]+ ){0,2}?(?:randomi[sz]ed|RCT)\b")
_PASSE = _re(r"\b(?:previous|prior|earlier|existing|most|many) (?:\w+ ){0,3}(?:stud|trial|research|work)")


def _phrases(texte: str) -> list[str]:
    t = re.sub(r"[‐‑‒–−]", "-", unicodedata.normalize("NFKC", texte or ""))
    return re.split(r"(?<=[.!?;])\s+(?=[A-Z0-9(])", re.sub(r"\s+", " ", t))


def etat(element: str, phrases: list[str]) -> str:
    """« oui » (rapporté), « non » (les auteurs disent que ce n'est pas le cas) ou « nr » (non rapporté)."""
    oui_re, non_re = _MOTIFS[element]
    vu_non = False
    if element == "preenregistrement":          # enregistré après coup : le numéro cité à côté ne compte pas
        phrases = [_INSCRITS.sub(" ", p) for p in phrases
                   if not (_RECHERCHE.search(p) and not re.search(r"\bregistered\b|\d{6}", p, re.I))
                   and not (_AILLEURS.search(p) and not re.search(r"\d{5}|\b(?:was|were|is) (?:\w+ )?(?:pre-?)?registered", p, re.I))]
        if any(non_re.search(p) for p in phrases):
            return "non"
    if element == "comparaison":               # « un seul bras », dit par les auteurs, l'emporte
        if etat("tirage", phrases) != "oui" and any(non_re.search(p) and not _PASSE.search(p) for p in phrases):
            return "non"
    reprise = {"comparaison": _REPRISE, "tirage": _BRAS}.get(element)
    for p in phrases:
        if reprise:
            p = reprise.sub(" ", p)
        if element in ("tirage", "aveugle", "comparaison") and _AILLEURS.search(p):
            continue
        if non_re:
            p, n = non_re.subn(" ", p)
            vu_non = vu_non or n > 0
        if oui_re.search(p):
            return "oui"
    return "non" if vu_non else "nr"


def reperer(a: dict, type_etude: str) -> dict[str, list[str]]:
    """{"oui": [...], "non": [...], "nr": [...]} pour les éléments qui ont un sens ; {} si rien à dire."""
    resume = a.get("resume") or ""
    if type_etude not in ATTENDUS or len(resume) < 200 or a.get("essai_registre"):
        return {}
    if len(_ANGLAIS.findall(resume)) < len(resume) / 100:      # motifs anglais : muet sur une autre langue
        return {}
    texte = f"{a.get('titre') or ''}. {resume}"
    phrases = _phrases(texte)
    if type_etude == "essai non randomisé" and _RETROSPECTIF.search(texte):
        type_etude = "cohorte"                       # dossiers relus après coup : ni tirage au sort ni aveugle
    attendus, facultatifs = ATTENDUS[type_etude], FACULTATIFS.get(type_etude, ())
    if type_etude == "protocole":                    # protocole de quoi ? l'aveugle n'a de sens que pour un essai
        if _REVUE.search(a.get("titre") or ""):
            attendus, facultatifs = ("preenregistrement",), ()
        elif not _TIRAGE.search(texte) and (_OBSERVATION.search(texte) or not re.search(r"\btrial\b", texte, re.I)):
            attendus, facultatifs = ("effectif", "preenregistrement"), ("comparaison",)
    sortie: dict[str, list[str]] = {}
    depot = "osf.io" in (a.get("doi") or "").lower()          # déposé sur OSF : le protocole y est enregistré
    for e in attendus:
        vu = "oui" if depot and type_etude == "protocole" and e == "preenregistrement" else etat(e, phrases)
        sortie.setdefault(vu, []).append(e)
    for e in facultatifs:
        if etat(e, phrases) == "oui":
            sortie.setdefault("oui", []).append(e)
    # « expérimentale » couvre aussi le calcul et la génétique : sans aucun repère, rien à signaler
    return {} if type_etude == "expérimentale" and "oui" not in sortie else sortie
