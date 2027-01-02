"""Fiches de lecture IA via n'importe quelle API compatible OpenAI (OpenRouter, Gemini, Groq, Ollama…)."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time

import requests

from . import controle, revues, sante, texte_integral
from .core import aujourd_hui, bonus_serieux, empreinte, interet, log
from .pipeline import charger, sauvegarder

TYPES = ["méta-analyse", "revue systématique", "essai randomisé", "essai non randomisé",
         "cohorte", "cas-témoins", "transversale", "qualitative", "méthodes mixtes",
         "validation psychométrique", "revue narrative", "étude de cas", "protocole",
         "expérimentale", "autre"]
VERSION_CONSIGNES = 3      # notée dans chaque fiche : permet de comparer, et de refaire les anciennes si besoin
CRITERES = ["significatif", "non significatif"]        # sinon : non précisé (champ vide)
FAVORABLE = ["oui", "non", "indéterminé"]

CONSIGNES = """Tu es un assistant de veille scientifique rigoureux. Tu lis des abstracts et tu rédiges, en {langue}, une fiche ultra-synthétique pour un lecteur qui doit trier vite.

Lecteur : {profil}

Règles strictes :
- Utilise UNIQUEMENT ce que dit l'abstract. N'invente aucun chiffre ni aucune information. Si une information est absente : null (ou liste vide).
- Phrases très courtes, style télégraphique, vocabulaire clinique précis. Garde les chiffres clés (n, effet, IC, p) quand ils sont donnés.
- "niveau_preuve" (1 à 5) dépend du design ET de ce qu'on voit de la méthode : 5 = méta-analyse/revue systématique d'essais ou grand essai randomisé solide ; 4 = essai randomisé ; 3 = essai non randomisé, grande cohorte ; 2 = transversale, cas-témoins, petite étude ; 1 = étude de cas, avis, revue narrative, données préliminaires.
- Verdict et conclusions fidèles au design. Étude sans tirage au sort (transversale, cohorte, cas-témoins, avant-après sans groupe contrôle) : écris « est associé à », « va de pair avec », JAMAIS « réduit », « améliore », « aggrave », « provoque », « protège ».
- Si le critère principal n'est pas significatif, le verdict le dit d'abord (« pas de différence démontrée entre… »), même si les auteurs mettent en avant un résultat secondaire. Une analyse secondaire, un sous-groupe ou une comparaison avant-après dans un seul groupe est annoncé comme tel.
- "type_etude" = ce que CET article a fait, pas les études qu'il cite. Analyse secondaire des données d'un essai sans comparer les groupes tirés au sort : "transversale" ou "cohorte". Étude annoncée, pas encore réalisée (« we will… », « aims to ») : "protocole", niveau_preuve 1, resultats_cles vide.
- Modèle animal ou cellulaire : dis-le dans le verdict et dans titre_court (« chez la souris »).
- "limites" : cite en priorité celles que l'abstract reconnaît, puis petit effectif, absence de groupe contrôle ou d'aveugle, suivi court.
- "critere_principal" : résultat du critère de jugement principal, seulement si l'abstract le désigne : "significatif", "non significatif", sinon "non précisé".
- "conclusion_favorable" : la conclusion des auteurs est-elle plus favorable que ce résultat (critère principal non significatif, mais bénéfice affirmé) ? "oui", "non", ou "indéterminé" au moindre doute. Si "oui", "citation" = la phrase de l'abstract qui donne ce résultat, recopiée à l'identique en anglais, sans coupure ; sinon null.
- "pertinence" (1 à 5) : intérêt pour CE lecteur et sa pratique clinique. 5 = peut changer ce qu'il fait ou dit à ses patients ; 4 = au cœur de ses sujets ; 3 = sujet voisin, utile à connaître ; 2 = lien lointain ; 1 = hors sujet (autre spécialité, sigle identique mais autre sens). La plupart des articles sont entre 1 et 3.
- type_etude parmi : {types}.

Réponds par un SEUL objet JSON valide, sans texte autour, de la forme :
{{"fiches": [{{"id": "...", "verdict": "<ce que l'étude montre, en une phrase de 25 mots au plus>",
"type_etude": "...", "design": ["0 à 3 précisions de méthode en 1 à 3 mots, si l'abstract les donne : double aveugle, contre placebo, multicentrique, pilote, en cross-over, longitudinale…"],
"population": "effectif + qui, ou null", "intervention": "intervention/exposition et comparateur, ou null",
"resultats_cles": ["2 à 3 puces courtes"], "conclusion": "conclusion des auteurs en 1 phrase",
"limites": ["0 à 2 limites visibles"], "niveau_preuve": 1,
"critere_principal": "...", "conclusion_favorable": "...", "citation": null,
"pertinence": 1, "pertinence_raison": "max 15 mots", "mots_cles_fr": ["2 à 4 mots-clés"],
"titre_court": "titre en français, 50 caractères max, sujet et population, sans jargon",
"conclusion_simple": "<une phrase de 140 caractères au plus : ce qu'on peut en conclure en pratique au vu des résultats et des limites, sans chiffre, nuancée si l'étude est préliminaire>"}}]}}
Une fiche par article, avec le même "id". Remplace les textes entre < > : ne les recopie jamais."""


def _extraire_json(texte: str):
    texte = re.sub(r"^```(?:json)?|```$", "", texte.strip(), flags=re.M).strip()
    debut, fin = texte.find("{"), texte.rfind("}")
    if debut < 0 or fin < 0:
        raise ValueError("pas de JSON dans la réponse")
    return json.loads(texte[debut:fin + 1])


def _entier(v, lo=1, hi=5):
    try:
        return max(lo, min(hi, int(round(float(v)))))
    except (TypeError, ValueError):
        return None


VIDES = {"null", "none", "n/a", "na", "non précisé", "non precise", "non rapporté", "non rapporte",
         "non applicable", "inconnu", "unknown", "not reported", "-"}


def _texte_ia(v):
    """Texte nettoyé, ou None si vide ou si l'IA a écrit « null », « N/A », « non précisé »…"""
    if v is None:
        return None
    s = str(v).strip()
    if not s or " ".join(s.lower().split()) in VIDES:
        return None
    return s


def _liste(v, n=3):
    if isinstance(v, str):
        v = [v]
    return [s for s in (_texte_ia(x) for x in (v or [])) if s][:n]


def valider(f: dict, modele: str, article: dict | None = None) -> dict:
    """Fiche rendue par l'IA -> fiche enregistrée. Avec l'article : contrôles sans IA (controle.py)."""
    typ = str(f.get("type_etude") or "autre").lower().strip()
    critere = str(f.get("critere_principal") or "").lower().strip(" .")
    favorable = str(f.get("conclusion_favorable") or "").lower().strip(" .")
    fiche = {
        "verdict": _texte_ia(f.get("verdict")) or "",
        "type_etude": typ if typ in TYPES else "autre",
        "design": [d[:30] for d in _liste(f.get("design"), 3)],
        "population": _texte_ia(f.get("population")),
        "intervention": _texte_ia(f.get("intervention")),
        "resultats_cles": _liste(f.get("resultats_cles"), 3),
        "conclusion": _texte_ia(f.get("conclusion")),
        "limites": _liste(f.get("limites"), 2),
        "niveau_preuve": _entier(f.get("niveau_preuve")),
        "critere_principal": critere if critere in CRITERES else None,
        "conclusion_favorable": favorable if favorable in FAVORABLE else "indéterminé",
        "citation": (_texte_ia(f.get("citation")) or "")[:500] or None if favorable == "oui" else None,
        "pertinence": _entier(f.get("pertinence")),
        "pertinence_raison": _texte_ia(f.get("pertinence_raison")) or "",
        "mots_cles_fr": _liste(f.get("mots_cles_fr"), 4),
        "titre_court": (_texte_ia(f.get("titre_court")) or "")[:70] or None,
        "conclusion_simple": (_texte_ia(f.get("conclusion_simple")) or "")[:200] or None,
        "modele": modele, "date": aujourd_hui().isoformat(), "consignes": VERSION_CONSIGNES,
    }
    if article is not None:
        fiche = controle.corriger(fiche, article)
        fiche["abstract"] = empreinte(article.get("resume"))    # refaite si l'abstract change
    return fiche


def _texte(r) -> str:
    try:
        return str(getattr(r, "text", "") or "")[:3000]
    except Exception:
        return ""


def _attente_429(r, texte: str, essai: int) -> float:
    """Attente avant de réessayer après un 429 « par minute » : ce que demande le serveur
    (en-tête Retry-After, ou "retryDelay": "37s" chez Gemini), sinon 15 s puis 30 s ; 90 s au plus."""
    croissante = 15 * 2 ** essai
    demande = None
    try:
        demande = float((getattr(r, "headers", None) or {}).get("Retry-After"))
    except (TypeError, ValueError):
        m = re.search(r'retryDelay"?\s*:\s*"?(\d+(?:\.\d+)?)s', texte)
        demande = float(m.group(1)) + 1 if m else None
    return min(90.0, max(croissante, demande or 0))


class PlusDeModele(RuntimeError):
    """Plus aucun modèle ne répond. quota=True : quotas épuisés (inutile d'insister aujourd'hui) ;
    quota=False : panne ou refus (le service reviendra, on reprendra au prochain lancement)."""

    def __init__(self, message: str, quota: bool = False):
        super().__init__(message)
        self.quota = quota


def _poster(url: str, en_tetes: dict, corps: dict, delai: float):
    """POST avec une vraie durée maximale. Le délai de requests ne compte que le silence entre deux paquets :
    OpenRouter envoie des espaces pour garder la connexion ouverte, une réponse pouvait durer sans fin
    (27/12/2026 : 21 minutes pour cinq articles)."""
    fin = time.monotonic() + delai
    r = requests.post(url, headers=en_tetes, json=corps, timeout=delai, stream=True)
    if isinstance(r, requests.Response):
        morceaux = []
        try:
            for m in r.iter_content(1):          # octet par octet : jamais bloqué à attendre un gros paquet
                morceaux.append(m)
                if time.monotonic() > fin:
                    raise requests.ReadTimeout(f"réponse trop longue (plus de {delai:.0f} s)")
        finally:
            r.close()
        r._content = b"".join(morceaux)
    return r


class ClientLLM:
    def __init__(self, ia: dict):
        self.url = ia.get("base_url", "https://openrouter.ai/api/v1").rstrip("/") + "/chat/completions"
        self.cle = os.environ.get(ia.get("cle_env", "LLM_API_KEY"), "")
        self.modeles = list(ia.get("modeles") or [])
        self.temperature = ia.get("temperature", 0.1)
        # les modèles gratuits sont souvent des modèles "qui réfléchissent" : réflexion courte = plus rapide
        self.effort = ia.get("effort_raisonnement", "low")
        self.reasoning_effort = ia.get("reasoning_effort")
        self.exclus: list[str] = []   # modèles à ne pas utiliser pour la question en cours
        self.morts: set[str] = set()  # modèles épuisés pour cette exécution
        self.morts_quota: set[str] = set()   # … dont ceux écartés pour cause de quota
        self.lents: set[str] = set()         # modèles qui n'ont pas répondu à temps : essayés en dernier
        # réponse en JSON strict (moins de fiches perdues sur un JSON mal formé), si le modèle l'accepte
        self.json_strict = ia.get("json_strict", True)
        self.sans_json: set[str] = set()     # modèles qui refusent response_format
        self.delai = ia.get("delai_requete_secondes", 240)   # réponse la plus longue acceptée
        self.echeance: float | None = None   # heure (time.time) au-delà de laquelle on n'attend plus
        # si tous les modèles configurés échouent (renommés, retirés…), on essaie quelques modèles
        # gratuits du moment, lus dans la liste publique d'OpenRouter
        self.secours_auto = ia.get("secours_auto", True) and "openrouter.ai" in self.url
        self.nb_secours = ia.get("secours_max", 3)
        self._secours_charges = False

    def _ajouter_secours(self) -> bool:
        if not self.secours_auto or self._secours_charges:
            return False
        self._secours_charges = True
        try:
            r = requests.get(self.url.rsplit("/chat/", 1)[0] + "/models", timeout=30)
            r.raise_for_status()
            gratuits = [m for m in r.json().get("data", [])
                        if str(m.get("id", "")).endswith(":free")
                        and (m.get("context_length") or 0) >= 32000
                        and "text" in str((m.get("architecture") or {}).get("output_modalities", ["text"]))]
        except Exception as ex:
            log.warning("IA : liste des modèles gratuits indisponible (%s)", ex)
            return False
        gratuits.sort(key=lambda m: m.get("context_length") or 0, reverse=True)
        nouveaux = [m["id"] for m in gratuits if m["id"] not in self.modeles][:self.nb_secours]
        if nouveaux:
            log.warning("IA : modèles configurés indisponibles, essai de secours : %s", ", ".join(nouveaux))
            self.modeles += nouveaux
        return bool(nouveaux)

    def completer(self, systeme: str, utilisateur: str) -> tuple[str, str]:
        try:
            return self._completer(systeme, utilisateur)
        except RuntimeError:
            if self._ajouter_secours():
                return self._completer(systeme, utilisateur)
            raise

    def _reste(self) -> float:
        return float("inf") if self.echeance is None else self.echeance - time.time()

    def _patienter(self, secondes: float):
        """Attente entre deux essais, jamais au-delà de l'échéance."""
        time.sleep(max(0.0, min(secondes, self._reste())))

    def _corps(self, m: str, systeme: str, utilisateur: str) -> dict:
        corps = {"model": m, "temperature": self.temperature,
                 "messages": [{"role": "system", "content": systeme},
                              {"role": "user", "content": utilisateur}]}
        if self.effort and "openrouter.ai" in self.url:
            corps["reasoning"] = {"effort": self.effort}
        elif self.reasoning_effort:          # Gemini (API compatible OpenAI) : "low", "none"…
            corps["reasoning_effort"] = self.reasoning_effort
        if self.json_strict and m not in self.sans_json:
            corps["response_format"] = {"type": "json_object"}   # JSON strict (Gemini, Mistral, OpenRouter…)
        return corps

    def _completer(self, systeme: str, utilisateur: str) -> tuple[str, str]:
        en_tetes = {"Content-Type": "application/json",
                    "HTTP-Referer": "https://github.com/", "X-Title": "Veille scientifique"}
        if self.cle:
            en_tetes["Authorization"] = f"Bearer {self.cle}"
        erreur, raisons = None, []
        modeles = [x for x in self.modeles if x not in self.morts and not _modele_dans(x, self.exclus)]
        modeles.sort(key=lambda x: x in self.lents)      # tri stable : l'ordre de config.yaml est gardé
        for m in modeles:
            essai, raison = 0, "panne"
            while essai < 3:
                if self._reste() < 10:       # des essais en série ne doivent pas bloquer toute la veille
                    raise PlusDeModele(f"aucun modèle disponible (temps imparti écoulé ; {erreur or 'aucun essai'})")
                corps = self._corps(m, systeme, utilisateur)
                try:
                    r = _poster(self.url, en_tetes, corps, min(self.delai, self._reste()))
                except (requests.Timeout, requests.ConnectionError) as ex:
                    # panne réseau ou délai dépassé : comme un 5xx, on réessaie en patientant
                    erreur = ex
                    if isinstance(ex, requests.ReadTimeout):
                        # modèle saturé : l'attendre trois fois mangerait tout le temps donné à l'IA
                        # (26/12/2026 : 15 fiches sur 117). S'il y en a un autre, on y passe tout de suite.
                        self.lents.add(m)
                        if m != modeles[-1]:
                            log.info("IA : %s ne répond pas à temps, modèle suivant", m)
                            break
                        if essai >= 1:       # seul modèle : un second essai, pas trois
                            break
                    if essai < 2:
                        self._patienter(15 * 2 ** essai)
                    essai += 1
                    continue
                code = r.status_code
                if code == 400 and "response_format" in corps:
                    # JSON strict refusé par ce modèle : repli silencieux, sans compter d'essai
                    self.sans_json.add(m)
                    continue
                if code == 429:
                    # limite par minute : on patiente de plus en plus longtemps (3 essais) ;
                    # limite du jour (Gemini : "PerDay") : inutile d'attendre, modèle suivant
                    texte = _texte(r)
                    par_jour = "perday" in texte.lower().replace("_", "").replace(" ", "")
                    erreur = f"{m} : quota {'du jour ' if par_jour else ''}atteint (429)"
                    if not par_jour and essai < 2:
                        self._patienter(_attente_429(r, texte, essai))
                        essai += 1
                        continue
                    self.morts.add(m)
                    self.morts_quota.add(m)
                    raison = "quota"
                    break
                if code >= 500:
                    # panne passagère du fournisseur (500, 502, 503, 504…) : attente croissante
                    erreur = f"{m} : service indisponible ({code})"
                    if essai < 2:
                        self._patienter(15 * 2 ** essai)
                    essai += 1
                    continue
                if code in (400, 401, 402, 403, 404):     # modèle inconnu, retiré, payant ; clé refusée
                    erreur = f"{m} : refusé ({code})"
                    self.morts.add(m)
                    raison = "refus"
                    break
                try:
                    r.raise_for_status()
                    data = r.json()
                    contenu = data["choices"][0]["message"]["content"] or ""
                    return contenu, data.get("model", m)
                except Exception as ex:                   # réponse inattendue : un second essai
                    erreur = ex
                    if essai == 0:
                        time.sleep(5)
                        essai += 1
                        continue
                    break
            raisons.append(raison)
        if not raisons:            # tous les modèles déjà écartés : par un quota, ou autre chose ?
            raisons = ["quota" if x in self.morts_quota else "autre" for x in self.morts] or ["autre"]
            erreur = erreur or "tous les modèles sont écartés"
        raise PlusDeModele(f"aucun modèle disponible ({erreur})", quota=all(x == "quota" for x in raisons))


def _local(url: str) -> bool:
    return "localhost" in url or "127.0.0.1" in url


class ChaineLLM:
    """Plusieurs fournisseurs essayés dans l'ordre (ia.fournisseurs). Quand l'un est épuisé (quota,
    clé refusée, panne) ou a utilisé sa part (max_requetes, duree_max_minutes), le suivant prend le
    relais. Un fournisseur sans clé est simplement ignoré : la chaîne ne casse jamais la veille."""

    def __init__(self, ia: dict):
        commun = {k: v for k, v in ia.items() if k != "fournisseurs"}
        self.clients: list[ClientLLM] = []
        for f in ia.get("fournisseurs") or [{}]:
            c = ClientLLM({**commun, **(f or {})})
            c.nom = (f or {}).get("nom") or c.url.split("/")[2]
            c.max_requetes = (f or {}).get("max_requetes")
            c.duree_max = ((f or {}).get("duree_max_minutes") or 0) * 60
            c.nb_requetes, c.duree, c.epuise = 0, 0.0, False
            # rythme par minute (quotas gratuits) : intervalle minimal entre deux requêtes
            rpm = (f or {}).get("requetes_par_minute") or 0
            c.intervalle, c.dernier_appel = (60.0 / rpm if rpm else 0.0), None
            if c.cle or _local(c.url):
                self.clients.append(c)
            else:
                log.info("IA : %s ignoré (secret %s absent)", c.nom, (f or {}).get("cle_env", "LLM_API_KEY"))
        self.cle = next((c.cle for c in self.clients if c.cle), "")
        self.exclus: list[str] = []              # modèles écartés pour la question en cours (fiches à refaire)
        self.echeance: float | None = None       # posée par resumer() : fin du temps donné à l'IA
        self.delai_appel = ia.get("delai_appel_minutes", 10) * 60    # une question, tous essais compris
        self.url = self.clients[0].url if self.clients else ""

    def _disponible(self, c: ClientLLM) -> bool:
        return not (c.epuise or (c.max_requetes and c.nb_requetes >= c.max_requetes)
                    or (c.duree_max and c.duree >= c.duree_max))

    def completer(self, systeme: str, utilisateur: str) -> tuple[str, str]:
        erreur = None
        for c in self.clients:
            if not self._disponible(c):
                continue
            if c.intervalle and c.dernier_appel is not None:
                reste = c.intervalle - (time.time() - c.dernier_appel)
                if reste > 0:
                    time.sleep(reste)
            c.exclus = self.exclus
            if c.modeles and all(_modele_dans(m, self.exclus) for m in c.modeles):
                continue                         # rien d'utilisable ici : ni appel compté, ni panne
            c.dernier_appel = time.time()
            c.nb_requetes += 1
            debut = time.time()
            limites = [debut + self.delai_appel]
            if self.echeance is not None:
                limites.append(self.echeance)
            if c.duree_max:                  # part de ce fournisseur, avec de quoi finir une réponse
                limites.append(debut + max(60, c.duree_max - c.duree))
            c.echeance = min(limites)
            try:
                return c.completer(systeme, utilisateur)
            except Exception as ex:   # RuntimeError attendu, mais rien ne doit casser la chaîne
                c.epuise = True
                c.panne = not getattr(ex, "quota", False)
                erreur = f"{c.nom} : {ex}"
                log.warning("IA : %s indisponible (%s), fournisseur suivant", c.nom, ex)
            finally:
                c.duree += time.time() - debut
        # quotas : tous les fournisseurs ont épuisé leur quota ou servi leur part (rien à faire avant
        # demain) ; sinon au moins un est en panne : on reprendra au prochain lancement
        quota = not any(getattr(c, "panne", False) for c in self.clients)
        raise PlusDeModele(f"aucun modèle disponible ({erreur or 'tous les fournisseurs ont servi leur part'})",
                           quota=quota)


def tester(cfg: dict) -> dict:
    """Petit appel à chaque fournisseur, séparément : dit lesquels répondent (aucune clé affichée)."""
    ia = cfg.get("ia", {})
    resultats = {}
    for f in ia.get("fournisseurs") or [{}]:
        chaine = ChaineLLM({**ia, "fournisseurs": [{**f, "max_requetes": 1}], "secours_auto": False,
                            "json_strict": False})   # réponse attendue : « OK », pas du JSON
        nom = f.get("nom") or "défaut"
        if not chaine.clients:
            resultats[nom] = f"ignoré (secret {f.get('cle_env', 'LLM_API_KEY')} absent)"
            continue
        debut = time.time()
        try:
            contenu, modele = chaine.completer("Réponds uniquement par le mot OK.", "Test de connexion.")
            resultats[nom] = f"OK : {modele} répond en {time.time() - debut:.0f} s ({contenu.strip()[:20]!r})"
        except Exception as ex:
            resultats[nom] = f"ÉCHEC : {ex}"
    for nom, r in resultats.items():
        log.info("Test IA, %s : %s", nom, r)
    return resultats


def priorite(a: dict, cfg: dict, infos_revues: dict | None = None) -> tuple:
    """Ordre de passage des fiches IA (le quota gratuit ne suffit pas pour tout résumer) :
    1. les articles des derniers jours d'abord (la veille du jour reste à jour) ;
    2. puis le plus pertinent : thèmes prioritaires, étiquettes, études animales en dernier ;
    3. puis le plus récent."""
    ia = cfg.get("ia", {})
    jours = ia.get("priorite_jours_recents", 3)
    recent = a.get("ajoute_le", "") >= (aujourd_hui() - dt.timedelta(days=jours)).isoformat()
    info = revues.resume((infos_revues or {}).get(a.get("revue_oa") or ""))
    return (recent, interet(a, cfg) + bonus_serieux(a, info, cfg), a.get("ajoute_le", ""), a.get("date", ""))


def reglages_rattrapage(cfg: dict) -> dict:
    """Rattrapage manuel des fiches : durée et nombre de requêtes de la section ia.rattrapage
    (durée limitée, pour ne pas bloquer longtemps la file de la collecte du jour).
    modeles_reserves : modèles laissés à la collecte de la nuit (petits quotas quotidiens, qui ne se
    renouvellent qu'à 9 h à Paris pour Gemini) ; un fournisseur sans autre modèle est sauté."""
    ia = cfg.setdefault("ia", {})
    r = ia.get("rattrapage") or {}
    ia["duree_max_minutes"] = r.get("duree_max_minutes", 40)
    ia["max_requetes_par_execution"] = r.get("max_requetes", 600)
    reserves = set(r.get("modeles_reserves") or [])
    if reserves and ia.get("fournisseurs"):
        garde = []
        for f in ia["fournisseurs"]:
            modeles = [m for m in (f or {}).get("modeles") or ia.get("modeles") or [] if m not in reserves]
            if modeles:
                garde.append({**(f or {}), "modeles": modeles})
        ia["fournisseurs"] = garde
    return cfg


def a_rediger(a: dict) -> bool:
    """Fiche absente, incomplète (seulement les textes courts d'une notification), ou écrite sur un
    abstract qui a changé depuis (l'ancienne reste affichée en attendant la nouvelle)."""
    f = a.get("fiche") or {}
    return not f.get("verdict") or bool(f.get("abstract") and f["abstract"] != empreinte(a.get("resume")))


def en_attente(base) -> list:
    """Articles qui attendent leur fiche IA (abstract assez long, pas un flux non filtré)."""
    return [a for a in base.articles if a_rediger(a) and len(a.get("resume", "")) >= 200
            and not a.get("libre") and not a.get("essai_registre")]


def _modele_dans(modele: str, liste) -> bool:
    """« models/gemini-x » et « gemini-x » désignent le même modèle."""
    return any(str(modele or "").split("/")[-1] == str(m).split("/")[-1] for m in liste or [])


def a_refaire(base, cfg: dict) -> list:
    """Fiches utiles écrites par un modèle peu fiable (ia.refaire), à réécrire une fois quand il reste du
    quota. Une seule fois par fiche (« refaite »), et deux essais au plus : jamais de boucle."""
    r = (cfg.get("ia") or {}).get("refaire") or {}
    if not r.get("modeles") or not r.get("max_par_passage", 20):
        return []
    mini = r.get("pertinence_min", 4)
    return [a for a in base.articles if not a_rediger(a) and len(a.get("resume") or "") >= 200
            and not a.get("libre") and not a.get("essai_registre")
            and _modele_dans(a["fiche"].get("modele"), r["modeles"]) and (a["fiche"].get("pertinence") or 0) >= mini
            and not a["fiche"].get("refaite") and a["fiche"].get("essais_refaire", 0) < 2]


def _compter_essai(lot: list) -> None:
    """Pas de nouvelle fiche utilisable : l'ancienne est gardée, et l'essai est compté."""
    for a in lot:
        if not a["fiche"].get("refaite"):
            a["fiche"]["essais_refaire"] = a["fiche"].get("essais_refaire", 0) + 1


def reste_rattrapage(cfg: dict) -> int:
    """Nombre d'articles encore sans fiche, pour le rattrapage automatique du soir
    (0 si ia.rattrapage.auto est false ou si l'IA est désactivée : le rattrapage ne part pas)."""
    ia = cfg.get("ia", {})
    if not ia.get("actif", True) or not (ia.get("rattrapage") or {}).get("auto", False):
        return 0
    return len(en_attente(charger()))


def resumer(cfg: dict, client=None) -> int:
    ia = cfg.get("ia", {})
    if not ia.get("actif", True):
        return 0
    client = client or ChaineLLM(ia)
    if not client.cle and not _local(client.url):
        log.warning("Aucune clé IA : fiches IA ignorées (les abstracts restent affichés).")
        sante.noter(fiches=0, attente=1, ia_erreur="pas de clé : secrets LLM_API_KEY / GEMINI_API_KEY / MISTRAL_API_KEY absents ou vides")
        return 0
    base = charger()
    attente = en_attente(base)
    infos_revues = revues.charger()
    attente.sort(key=lambda a: priorite(a, cfg, infos_revues), reverse=True)
    taille = max(1, ia.get("articles_par_requete", 5))
    lots = [attente[i:i + taille] for i in range(0, len(attente), taille)]
    # après les articles sans fiche seulement : l'ancienne fiche reste affichée en attendant
    reglage = ia.get("refaire") or {}
    refaire = sorted(a_refaire(base, cfg), key=lambda a: priorite(a, cfg, infos_revues), reverse=True)
    refaire = refaire[:reglage.get("max_par_passage", 20)]
    nb_nouveaux = len(lots)
    lots += [refaire[i:i + taille] for i in range(0, len(refaire), taille)]
    lots = lots[:ia.get("max_requetes_par_execution", 40)]
    systeme = CONSIGNES.format(langue="français", profil=ia.get("profil_lecteur", "").strip(),
                               types=", ".join(TYPES))
    faits = 0
    erreur = ""
    debut = time.time()
    duree_max = ia.get("duree_max_minutes", 25) * 60
    client.echeance = debut + duree_max + 120       # deux minutes pour finir la dernière réponse
    log.info("IA : %d articles en attente, %d fiches à refaire, %d lots prévus", len(attente), len(refaire), len(lots))
    from . import dossiers, dossiers_auto       # import local : dossiers se sert de ce module
    dossiers_auto.traduire(cfg, client)             # conclusions des dossiers par thème : une question au plus
    dossiers_auto.juger(cfg, client)                # consensus : une question par dossier, trois dossiers au plus
    dossiers.proposer(cfg, base, client)            # une question au plus, seulement s'il y a du nouveau dans un dossier
    for n, lot in enumerate(lots):
        if time.time() - debut > duree_max:
            log.info("IA : durée maximale atteinte, la suite au prochain lancement")
            break
        reprise = n >= nb_nouveaux
        if reprise:              # inutile de redemander aux modèles dont on refait les fiches
            client.exclus = list(reglage["modeles"]) + list(reglage.get("jamais_avec") or [])
        par_id = {f"a{i}": a for i, a in enumerate(lot)}
        texte = "\n\n".join(
            f"### id: {k}\nTitre : {a['titre']}\nRevue : {a.get('revue','')}\n"
            f"Types déclarés : {', '.join(a.get('types', [])) or 'non précisé'}\n"
            f"Abstract : {a['resume'][:4000]}" for k, a in par_id.items())
        try:
            try:
                contenu, modele = client.completer(systeme, texte)
                fiches = _extraire_json(contenu).get("fiches", [])
            except ValueError:
                # réponse vide ou mal formée (fréquent avec les modèles gratuits) : un second essai,
                # le routeur "openrouter/free" choisit souvent un autre modèle
                contenu, modele = client.completer(systeme, texte)
                fiches = _extraire_json(contenu).get("fiches", [])
        except Exception as ex:
            if reprise and "aucun modèle" in str(ex):     # facultatif : ce n'est pas une panne à signaler
                log.info("IA : plus de modèle disponible pour refaire d'anciennes fiches (%s)", ex)
                break
            log.warning("  lot %d : %s", n + 1, ex)
            if reprise:
                _compter_essai(lot)
                continue
            erreur = str(ex)
            if "aucun modèle" in str(ex):
                if getattr(ex, "quota", False):
                    log.info("IA : quotas du jour atteints, la suite au prochain lancement")
                else:
                    log.warning("IA : service IA indisponible, on reprendra au prochain lancement")
                break
            continue
        for f in fiches:
            a = par_id.get(str(f.get("id", "")).strip())
            if a is not None:
                fiche = valider(f, modele, a)
                if fiche["verdict"]:
                    if reprise:
                        fiche["refaite"] = True       # quel que soit le modèle qui a répondu
                    a["fiche"] = texte_integral.reprendre(a.get("fiche"), fiche, a)
                    faits += 1
        if reprise:
            _compter_essai(lot)
        sauvegarder(base)  # sauvegarde au fil de l'eau : rien n'est perdu si ça coupe
        time.sleep(ia.get("pause_secondes", 4))
    client.exclus = []
    log.info("IA : %d fiches rédigées", faits)
    sante.noter(fiches=faits, attente=len(attente), ia_erreur=erreur if not faits else "")
    return faits
