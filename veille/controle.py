"""Contrôle des fiches IA sans IA : ce qu'une règle simple peut vérifier de façon fiable.

Appliqué aux nouvelles fiches (resume_ia.py) et, à chaque génération du site, à toutes les anciennes :
  - consignes recopiées par l'IA (« 1 phrase (max 25 mots) : … ») : retirées ;
  - protocole (annoncé dans le titre) : jamais présenté comme une étude avec des résultats ;
  - niveau de preuve : plafonné selon le type d'étude, comme le demande la consigne ;
  - « conclusion plus favorable que les résultats » : signalée seulement si le critère principal est donné
    non significatif et si la citation fournie par l'IA est vraiment dans l'abstract ;
  - nombres de la fiche introuvables dans l'abstract : listés dans `a_verifier`, affichés dans l'appli.
Un nombre signalé n'est pas forcément faux : c'est une invitation à ouvrir l'abstract."""
from __future__ import annotations

import itertools
import re
import unicodedata

# ---------------------------------------------------------------- corrections sûres
_CONSIGNE = re.compile(r"^\W*(?:une|\d+(?:\s*à\s*\d+)?)\s+(?:phrases?|puces?)\b[^:]{0,80}:\s*", re.I)
_PROTOCOLE = re.compile(r"\b(?:study|trial) protocol\b|(?:^|[:;–—]\s*)(?:an? |the )?protocol (?:for|of)\b", re.I)
PREUVE_MAX = {"protocole": 1, "étude de cas": 1, "revue narrative": 2, "transversale": 2,
              "cas-témoins": 2, "cohorte": 3, "qualitative": 3}


def sans_consigne(texte):
    """« 1 phrase (max 25 mots) : Le résultat » → « Le résultat »."""
    if not isinstance(texte, str):
        return texte
    net, n = _CONSIGNE.subn("", texte)
    return net[:1].upper() + net[1:] if n else texte


def corriger(fiche: dict, article: dict) -> dict:
    """Copie de la fiche, corrigée de ce qui est sûr. Les essais des registres n'ont pas de fiche IA."""
    if not fiche or fiche.get("modele") == "registre":
        return fiche
    f = {k: [sans_consigne(x) for x in v] if isinstance(v, list) else sans_consigne(v) for k, v in fiche.items()}
    if f.get("verdict") and _PROTOCOLE.search(article.get("titre") or ""):
        f["type_etude"] = "protocole"
    plafond = PREUVE_MAX.get(f.get("type_etude"))
    if plafond and (f.get("niveau_preuve") or 0) > plafond:
        f["niveau_preuve"] = plafond
    f.pop("alerte_conclusion", None)
    if (f.get("conclusion_favorable") == "oui" and f.get("critere_principal") == "non significatif"
            and citation_presente(f.get("citation"), article.get("resume"))):
        f["alerte_conclusion"] = f["citation"]
    douteux = nombres_absents(f, article)
    if douteux:
        f["a_verifier"] = douteux[:4]
    else:
        f.pop("a_verifier", None)
    return f


# ---------------------------------------------------------------- citation de l'abstract
def _mots(texte) -> str:
    """Mots et nombres seuls, en minuscules : ponctuation, tirets, guillemets et espaces ne comptent pas."""
    t = unicodedata.normalize("NFKC", texte if isinstance(texte, str) else "").casefold()
    return " " + " ".join(re.findall(r"[^\W_]+", t)) + " "


def citation_presente(citation, resume) -> bool:
    """La citation (5 mots au moins) est-elle recopiée telle quelle de l'abstract ?"""
    c = _mots(citation)
    return len(c.split()) >= 5 and c in _mots(resume)


# ---------------------------------------------------------------- nombres absents de l'abstract
_UNITES = {m: i for i, m in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
_DIZAINES = {m: 10 * i for i, m in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_AUTRES = {"twice": 2, "half": 50, "monthly": 1, "week": 7, "fortnight": 14,
           "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "sept": 7, "huit": 8, "neuf": 9, "dix": 10,
           "onze": 11, "douze": 12, "quinze": 15, "vingt": 20, "trente": 30, "cent": 100}
_NOMBRE = re.compile(r"(?<![\w.,])[-+]?(?:\d+(?:[.,]\d+)*|[.,]\d+)")
_ESPACE_MILLIERS = re.compile(r"(?<=\d) (?=\d{3}(?!\d))")


def _norme(t: str) -> str:
    """Même écriture partout : tirets d'intervalle, espaces insécables, unités collées aux chiffres."""
    t = unicodedata.normalize("NFKC", t or "").replace("−", "-").replace("·", ".").replace("’", "'")
    t = re.sub(r"(?<=\d)\s*[–—~]\s*(?=[\d.])|(?<=\d)-(?=[\d.])|(?<=[A-Za-z)])-(?=\d)", " à ", t)
    t = re.sub(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)|(?<=[=<>≤≥±×x*^/(\[])(?=[\d.,-])", " ", t)
    return re.sub(r"\s+", " ", t)


def _lire(ecrit: str) -> set[tuple[float, int]]:
    """Lectures possibles d'un nombre écrit (« 1,094 » = 1094 ou 1,094) : {(valeur, décimales)}."""
    ecrit = ecrit.lstrip("+-").rstrip(".,")
    lus = set()
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", ecrit):
        lus.add((float(re.sub(r"[.,]", "", ecrit)), 0))
    if ecrit.count(".") + ecrit.count(",") <= 1:
        p = ecrit.replace(",", ".")
        lus.add((float("0" + p if p.startswith(".") else p), len(p.split(".")[1]) if "." in p else 0))
    elif re.fullmatch(r"\d{1,3}(,\d{3})+\.\d+", ecrit):
        lus.add((float(ecrit.replace(",", "")), len(ecrit.split(".")[1])))
    return lus


def _lectures(texte: str) -> list[tuple[str, set]]:
    t = _norme(texte)
    return [(m.group(), _lire(m.group())) for v in {t, _ESPACE_MILLIERS.sub("", t)} for m in _NOMBRE.finditer(v)]


def _en_lettres(texte: str) -> set[float]:
    """Nombres écrits en toutes lettres : « one hundred and twenty-four » → 124."""
    mots, vus, i = re.findall(r"[a-zà-ÿ]+", unicodedata.normalize("NFKC", texte or "").lower()), set(), 0

    def petit(i):               # (valeur, position suivante) d'un nombre de 0 à 99, ou None
        if i < len(mots) and mots[i] in _DIZAINES:
            suite = _UNITES.get(mots[i + 1], 0) if i + 1 < len(mots) else 0
            return (_DIZAINES[mots[i]] + suite, i + 2) if 0 < suite < 10 else (_DIZAINES[mots[i]], i + 1)
        return (_UNITES[mots[i]], i + 1) if i < len(mots) and mots[i] in _UNITES else None

    while i < len(mots):
        n = petit(i)
        if n is None:
            if mots[i] in _AUTRES:
                vus.add(float(_AUTRES[mots[i]]))
            i += 1
            continue
        valeur, i = n
        if i < len(mots) and mots[i] == "hundred":
            valeur, i = valeur * 100, i + 1
            suite = petit(i + 1 if i < len(mots) and mots[i] == "and" else i)
            if suite:
                valeur, i = valeur + suite[0], suite[1]
        vus.add(float(valeur))
    return vus


def _connu(x: float, decimales: int, source: set[float], effectifs: list[float]) -> bool:
    """x est-il dans l'abstract, tel quel ou par un calcul simple (arrondi, %, somme d'effectifs…) ?"""
    pas = 0.5 * 10 ** -decimales + 1e-9
    for y in source:
        if any(abs(x - z) <= pas for z in (y, 100 * y, y / 100, 100 - y, 1000 * y, y / 1000, 1e6 * y)):
            return True
        if decimales == 0 and y != int(y) and int(y) == x:          # tronqué au lieu d'arrondi
            return True
    if decimales == 0:
        if any(a + b == x or abs(a - b) == x for a, b in itertools.combinations(effectifs, 2)):
            return True
        if len(effectifs) <= 25 and any(sum(c) == x for c in itertools.combinations(effectifs, 3)):
            return True
        if any(n * a == x for a in effectifs for n in (2, 3, 4)):
            return True
    return any(b and abs(x - 100 * a / b) <= max(pas, 0.05) for a in effectifs for b in effectifs if a < b)


def texte_fiche(f: dict) -> str:
    champs = [f.get(k) for k in ("titre_court", "verdict", "population", "intervention", "conclusion", "conclusion_simple")]
    return " | ".join(str(x) for x in champs + (f.get("resultats_cles") or []) + (f.get("limites") or []) if x)


def nombres_absents(fiche: dict, article: dict) -> list[str]:
    """Nombres écrits dans la fiche et introuvables dans le titre et l'abstract."""
    resume = article.get("resume") or ""
    ecrits: dict[str, set] = {}
    fiche_txt = texte_fiche(fiche)
    for ecrit, lus in _lectures(fiche_txt):
        ecrits.setdefault(ecrit, set()).update(lus)
    if not ecrits or len(resume) < 200:
        return []
    source_txt = f"{article.get('titre') or ''} {resume}"
    source = {x for _, lus in _lectures(source_txt) for x, _ in lus} | _en_lettres(source_txt)
    effectifs = sorted(x for x in source if x == int(x) and 1 < x < 1e7)[:60]
    source |= {float(x) for x in re.findall(r"\d+", unicodedata.normalize("NFKC", source_txt))}
    # 0 à 3, 95 et 100 : trop banals pour vouloir dire quelque chose
    inconnus = [e for e, lus in ecrits.items() if lus and not any(
        (d == 0 and (x < 4 or x in (95, 100))) or _connu(x, d, source, effectifs) for x, d in lus)]
    # « 1 094 » se lit aussi « 1 » et « 094 » : on ne garde que les nombres entiers du texte
    entier = _ESPACE_MILLIERS.sub("", _norme(fiche_txt))
    return [e for e in inconnus if re.search(r"(?<![\d.,])" + re.escape(e) + r"(?!\d)", entier)]
