"""Suivi essai -> publication et preprint -> article (veille/suivi.py), sans réseau."""
import datetime as dt
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from veille import audio, core, notifications, pipeline, sante, site, suivi

EXEMPLE = Path(__file__).with_name("config_exemple.yaml")   # thèmes d'exemple (le config.yaml du moteur est vide)

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover
    sync_playwright = None

AUJ = core.aujourd_hui()
J = lambda n: (AUJ - dt.timedelta(days=n)).isoformat()
P_CR, P_EPMC, P_OA, P_BIO = "10.21203/rs.3.rs-1/v1", "10.31234/osf.io/abcd", "10.20944/preprints1.v1", "10.64898/2026.1.1.1"


def article(id_, **champs):
    a = core.nouvel_article(**dict({"titre": f"Article de test numéro {id_}", "date": J(100)}, **champs))
    a["id"] = id_
    return a


def essai(nct, **champs):
    return article(f"nct:{nct}", nct=nct, essai_registre=True, revue="ClinicalTrials.gov",
                   url=f"https://clinicaltrials.gov/study/{nct}",
                   fiche={"verdict": "Nouvel essai enregistré (terminé) — pas encore de résultats.", "modele": "registre"},
                   **champs)


def etude(nct, fin, statut="COMPLETED", refs=(), type_="ACTUAL", inscrit=None):
    return {"protocolSection": {"identificationModule": {"nctId": nct}, "statusModule": {
        "overallStatus": statut, "completionDateStruct": {"date": fin, "type": type_},
        "primaryCompletionDateStruct": {"date": fin, "type": type_}, "studyFirstPostDateStruct": {"date": inscrit or J(2000)}},
        "referencesModule": {"references": [{"pmid": p, "type": t} for p, t in refs]}}}


def notice(pmid, titre, resume="", nct="", jour=None, types=()):
    an, mois, j = (jour or J(10)).split("-")
    banque = (f"<DataBankList><DataBank><DataBankName>ClinicalTrials.gov</DataBankName><AccessionNumberList>"
              f"<AccessionNumber>{nct}</AccessionNumber></AccessionNumberList></DataBank></DataBankList>") if nct else ""
    return (f"<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article><Journal><Title>Gut</Title></Journal>"
            f"<ArticleTitle>{titre}</ArticleTitle><Abstract><AbstractText>{resume}</AbstractText></Abstract>{banque}"
            f"<PublicationTypeList>{''.join(f'<PublicationType>{t}</PublicationType>' for t in types)}</PublicationTypeList>"
            f"<ArticleDate><Year>{an}</Year><Month>{mois}</Month><Day>{j}</Day></ArticleDate></Article></MedlineCitation>"
            f"<PubmedData><ArticleIdList><ArticleId IdType='doi'>10.1136/{pmid}</ArticleId></ArticleIdList></PubmedData></PubmedArticle>")


class Reponse:
    status_code = 200

    def __init__(self, data):
        self.data = data
        self.content = data.encode() if isinstance(data, str) else b""

    def json(self):
        return self.data

    def raise_for_status(self):
        pass


class FauxServices:
    """ClinicalTrials.gov, PubMed, Europe PMC, Crossref, OpenAlex et bioRxiv simulés."""

    def __init__(self):
        self.demandes, self.pannes = [], set()
        self.etudes, self.notices = [], {}
        self.oa = {"doi": "https://doi.org/10.3390/oa1", "type": "article", "publication_date": J(5),
                   "authorships": [{"author": {"display_name": "Anne Martin"}}], "locations": [
                       {"landing_page_url": "https://doi.org/10.3390/oa1", "version": "publishedVersion",
                        "source": {"type": "journal", "display_name": "Nutrients"}},
                       {"landing_page_url": f"https://doi.org/{P_OA}", "version": "submittedVersion",
                        "source": {"type": "repository"}}]}

    def get(self, url, params=None, **kw):
        self.demandes.append(url)
        if any(p in url for p in self.pannes):
            raise core.requests.ConnectionError("hors ligne")
        if "clinicaltrials" in url:
            return Reponse({"studies": [e for e in self.etudes if e["protocolSection"]["identificationModule"]["nctId"]
                                        in params["filter.ids"]]})
        if "esearch" in url:
            return Reponse({"esearchresult": {"idlist": [p for p, x in self.notices.items() if "NCT" in x]}})
        if "efetch" in url:
            return Reponse("<PubmedArticleSet>" + "".join(self.notices[p] for p in params["id"].split(",")) + "</PubmedArticleSet>")
        if "crossref" in url:
            if "container-title" in params["select"]:
                return Reponse({"message": {"items": [{"DOI": "10.1186/cr1", "container-title": ["Trials"],
                                                       "published": {"date-parts": [[2026, 11, 3]]}}]}})
            return Reponse({"message": {"items": [
                {"DOI": P_CR, "relation": {"is-preprint-of": [{"id": "10.1186/CR1", "id-type": "doi"}]}},
                {"DOI": P_EPMC, "relation": {"is-version-of": [{"id": P_EPMC + "_v2"}]}}]}})
        if "europepmc" in url:
            q = params["query"]
            if "EXT_ID:777" in q:
                return Reponse({"resultList": {"result": [{"source": "MED", "pmid": "777", "doi": "10.1093/ep1", "title": "T",
                    "firstPublicationDate": J(8), "journalInfo": {"journal": {"title": "Neuroscience"}}}]}})
            return Reponse({"resultList": {"result": [{"source": "PPR", "doi": P_EPMC, "commentCorrectionList": {
                "commentCorrection": [{"type": "Preprint of", "source": "MED", "id": "777"}]}}] if P_EPMC in q else []}})
        if "openalex" in url:
            return Reponse({"results": [self.oa]})
        if "biorxiv" in url:
            return Reponse({"collection": [{"published": "NA"}, {"published": "10.1016/bio1"}]})
        raise AssertionError(url)


class TestSuivi(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for p in (mock.patch.object(pipeline, "DATA", self.tmp),
                  mock.patch.object(pipeline, "FICHIER", self.tmp / "articles.json"),
                  mock.patch.object(pipeline, "ETAT", self.tmp / "etat.json"),
                  mock.patch.object(site, "ETAT", self.tmp / "etat.json"),
                  mock.patch.object(site, "SORTIE", self.tmp / "site"),
                  mock.patch.object(audio, "DOSSIER", self.tmp / "audio"),
                  mock.patch.dict("os.environ", {"SYNC_GIST_ID": "", "NTFY_TOPIC": "", "NTFY_TOKEN": ""}),
                  mock.patch("time.sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        self.cfg = core.charger_config(EXEMPLE)
        self.s = FauxServices()

    def passage(self, *articles):
        if articles:
            pipeline.sauvegarder(core.Base(list(articles)))
        n = suivi.suivre(self.cfg, self.s)
        return n, suivi.charger()["articles"]

    def vieillir(self, jours=7):
        d = suivi.charger()
        for e in d["articles"].values():
            if e.get("verifie"):
                e["verifie"] = J(jours)
        suivi.sauver(d)

    # ------------------------------------------------------------ essais
    def test_resultats_protocole_et_publication_liee(self):
        self.s.etudes = [etude("NCT00000001", J(400)), etude("NCT00000002", J(-300), "RECRUITING", type_="ESTIMATED")]
        self.s.notices = {
            "11": notice("11", "Hypnotherapy for IBS: a randomised trial", nct="NCT00000001"),
            "12": notice("12", "Hypnotherapy for IBS: study protocol", "NCT00000001", jour=J(900)),
            "13": notice("13", "Baseline features of the cohort", "Registered as NCT00000002."),
            "14": notice("14", "Hypnosis in IBS: a systematic review", "NCT00000001"),
            "15": notice("15", "Pooled data", "NCT00000001 NCT00000003 NCT00000004 NCT00000005"),
        }
        _, d = self.passage(essai("NCT00000001"), essai("NCT00000002"))
        self.assertEqual([(l["genre"], l["pmid"]) for l in d["nct:NCT00000001"]["liens"]], [("resultats", "11"), ("protocole", "12")])
        self.assertEqual([(l["genre"], l["pmid"]) for l in d["nct:NCT00000002"]["liens"]], [("liee", "13")])

    def test_references_du_registre(self):
        """BACKGROUND jamais ; RESULT seulement si paru après la fin de l'essai (bibliographie mal rangée)."""
        self.s.etudes = [etude("NCT00000001", J(400), refs=[("21", "BACKGROUND"), ("22", "RESULT"), ("23", "RESULT")])]
        self.s.notices = {"21": notice("21", "Fond récent"), "22": notice("22", "Fond ancien", jour=J(3000)),
                          "23": notice("23", "Résultats déclarés")}
        _, d = self.passage(essai("NCT00000001"))
        self.assertEqual([(l["pmid"], l["par"]) for l in d["nct:NCT00000001"]["liens"]], [("23", "registre")])

    def test_abstract_de_la_base(self):
        self.s.etudes = [etude("NCT00000001", J(400))]
        self.passage(essai("NCT00000001"), article("p", doi="10.1/p", resume="Trial NCT00000001.", revue="Gut", date=J(3)))
        l = suivi.charger()["articles"]["nct:NCT00000001"]["liens"][0]
        self.assertEqual((l["genre"], l["doi"], l["par"]), ("resultats", "10.1/p", "base"))

    def test_aucune_publication_trouvee(self):
        e = {"fin": J(365 * 3), "verifie": J(1)}
        self.assertIn("Aucune publication trouvée", suivi._rien_trouve(e, AUJ, 24)["l"])
        self.assertIsNone(suivi._rien_trouve(dict(e, fin=J(600)), AUJ, 24))             # moins de 24 mois
        self.assertIsNone(suivi._rien_trouve(dict(e, liens=[{"genre": "protocole"}]), AUJ, 24))
        self.assertIsNone(suivi._rien_trouve({"fin": e["fin"]}, AUJ, 24))               # recherche incomplète
        # une date de fin seulement prévue ne compte pas ; une source en panne non plus
        self.s.etudes = [etude("NCT00000001", J(1200), type_="ESTIMATED"), etude("NCT00000002", J(1200))]
        self.s.pannes = {"esearch"}
        _, d = self.passage(essai("NCT00000001"), essai("NCT00000002"))
        self.assertNotIn("nct:NCT00000001", d)
        self.assertNotIn("verifie", d["nct:NCT00000002"])

    def test_panne_du_registre_ne_declasse_pas(self):
        self.s.etudes = [etude("NCT00000001", J(400))]
        self.s.notices = {"11": notice("11", "Hypnotherapy for IBS", nct="NCT00000001")}
        self.passage(essai("NCT00000001"))
        for panne in ("clinicaltrials", "esearch"):
            self.vieillir()
            self.s.pannes = {panne}
            _, d = self.passage()
            self.assertEqual([l["genre"] for l in d["nct:NCT00000001"]["liens"]], ["resultats"], panne)
        # l'essai n'est plus dans la réponse du registre : on ne sait rien de plus, on ne change rien
        self.vieillir()
        self.s.pannes, self.s.etudes = set(), []
        self.assertEqual(self.passage()[1]["nct:NCT00000001"]["liens"][0]["genre"], "resultats")

    def test_date_prevue_depassee_ne_prouve_rien(self):
        article_ = {"11": notice("11", "Baseline characteristics of the first participants", nct="NCT00000001")}
        for statut, type_, genre in (("RECRUITING", "ESTIMATED", "liee"), ("SUSPENDED", "ESTIMATED", "liee"),
                                     ("ACTIVE_NOT_RECRUITING", "ACTUAL", "resultats"), ("COMPLETED", "ACTUAL", "resultats")):
            with self.subTest(statut=statut):
                (self.tmp / "suivi.json").unlink(missing_ok=True)
                self.s.etudes, self.s.notices = [etude("NCT00000001", J(60), statut, type_=type_)], article_
                _, d = self.passage(essai("NCT00000001"))
                self.assertEqual(d["nct:NCT00000001"]["liens"][0]["genre"], genre)

    def test_protocole_de_soin_ou_d_essai(self):
        e = {"principal": J(400)}
        for genre, titres in {
            "resultats": ["A brief hypnosis protocol for irritable bowel syndrome: a randomized controlled trial",
                          "Efficacy of the Manchester protocol in IBS: results of a randomised trial",
                          "Effect of a hypnosis protocol for the treatment of IBS in a randomised trial"],
            "protocole": ["Hypnotherapy for IBS: study protocol for a randomised controlled trial",
                          "Hypnotherapy for IBS: a randomised controlled trial (RCT) protocol",
                          "Hypnotherapy for IBS: protocol for a two-arm, parallel-group trial",
                          "Hypnotherapy for IBS - a protocol", "Protocol of a feasibility study of hypnosis",
                          "The HYPNO study: rationale and design", "HYPNO, a protocol for a double-blind randomized trial"],
            "liee": ["The Manchester hypnotherapy protocol"]}.items():
            for titre in titres:
                with self.subTest(titre=titre):
                    self.assertEqual(suivi.genre_publication({"titre": titre, "date": J(10)}, e, {"NCT00000001"}), genre)
        a = {"titre": "A hypnosis protocol for IBS: a randomised trial", "date": J(10),
             "resume": "Patients will be randomised to two groups."}
        self.assertEqual(suivi.genre_publication(a, e, {"NCT00000001"}), "protocole")       # l'abstract tranche

    def test_reference_declaree_ecartee_interdit_aucune_publication(self):
        """Essai inscrit après coup : résultats déclarés mais parus avant l'inscription, ou sans PMID."""
        self.s.notices = {"31": notice("31", "Hypnotherapy for IBS", jour=J(1000))}
        self.s.etudes = [etude("NCT00000001", J(1460), refs=[("31", "RESULT")], inscrit=J(100)),
                         etude("NCT00000002", J(1460), refs=[(None, "RESULT")], inscrit=J(100)),
                         etude("NCT00000003", J(1460), refs=[("31", "BACKGROUND")], inscrit=J(100))]
        _, d = self.passage(*(essai(f"NCT0000000{i}") for i in (1, 2, 3)))
        self.assertFalse(any(e.get("liens") for e in d.values()))
        self.assertEqual([bool(suivi._rien_trouve(d[f"nct:NCT0000000{i}"], AUJ, 24)) for i in (1, 2, 3)],
                         [False, False, True])

    # ------------------------------------------------------------ preprints
    def test_biorxiv_a_tour_de_role(self):
        self.cfg["suivi"]["biorxiv_max"] = 4
        lot = [article(f"b{i}", doi=f"10.1101/2026.{i}", preprint=True, date=J(200 - i)) for i in range(8)]
        appels, vrai = [], self.s.get

        def get(url, params=None, **kw):
            if "biorxiv" not in url:
                return vrai(url, params, **kw)
            appels.append(url.split("10.1101/")[1].split("/")[0])
            if url.count("2026.0/"):                                 # le plus ancien échoue toujours
                raise core.requests.ConnectionError("404")
            return Reponse({"collection": [{"published": "NA"}]})
        self.s.get = get
        self.passage(*lot)
        self.assertEqual(appels, [f"2026.{i}" for i in range(4)])    # l'échec n'arrête pas les suivants
        self.vieillir()
        self.passage()
        self.assertEqual(sorted(set(appels)), [f"2026.{i}" for i in range(8)])
        # service en panne : trois essais, puis on arrête
        self.vieillir()
        appels.clear()
        self.s.get = lambda url, params=None, **kw: (appels.append(url), vrai(url, params, **kw))[1]
        self.s.pannes = {"biorxiv"}
        self.passage()
        self.assertEqual(sum("biorxiv" in u for u in appels), 3)

    def preprints(self):
        return [article("cr", doi=P_CR, preprint=True), article("ep", doi=P_EPMC, preprint=True),
                article("oa", doi=P_OA, preprint=True, auteurs=["Martin A"], revue="Preprints.org"),
                article("bio", doi=P_BIO, revue="medRxiv")]          # marque « preprint » perdue : le DOI suffit

    def test_versions_publiees(self):
        n, d = self.passage(*self.preprints())
        l = {k: e["liens"][0] for k, e in d.items()}
        self.assertEqual(n, 4)
        self.assertEqual({k: (x["doi"], x["par"]) for k, x in l.items()}, {
            "cr": ("10.1186/cr1", "crossref"), "ep": ("10.1093/ep1", "europepmc"),
            "oa": ("10.3390/oa1", "openalex"), "bio": ("10.1016/bio1", "biorxiv")})
        self.assertEqual((l["cr"]["revue"], l["cr"]["date"]), ("Trials", "2026-11-03"))
        self.assertEqual(l["ep"]["revue"], "Neuroscience")
        # une fois trouvée, la version publiée n'est plus cherchée
        self.vieillir()
        self.s.demandes.clear()
        self.assertEqual(self.passage()[0], 0)
        self.assertEqual(self.s.demandes, [])

    def test_openalex_exige_un_auteur_commun_et_une_revue(self):
        a = article("oa", doi=P_OA, preprint=True, auteurs=["Durand B"])
        self.assertNotIn("liens", self.passage(a)[1]["oa"])          # titre semblable, autres auteurs
        self.s.oa["type"] = "conference-abstract"
        self.vieillir()
        self.assertNotIn("liens", self.passage(dict(a, auteurs=["Martin A"]))[1]["oa"])

    # ------------------------------------------------------------ rythme, pannes
    def test_hebdomadaire_et_pannes(self):
        self.s.pannes = {"http"}
        n, d = self.passage(*self.preprints(), essai("NCT00000001"))
        self.assertEqual(n, 0)                                       # tout est en panne : rien ne casse, rien d'affirmé
        self.assertEqual(d, {"bio": {"biorxiv": J(0)}})              # seule trace : le tour de rôle de bioRxiv
        self.s.pannes = {"crossref"}
        _, d = self.passage()
        self.assertEqual(sorted(k for k, e in d.items() if e.get("liens")), ["bio", "ep", "oa"])
        self.assertNotIn("cr", d)
        self.s.pannes = set()
        self.assertIn("liens", self.passage()[1]["cr"])
        self.s.demandes.clear()
        self.passage()                                               # tout est à jour : aucune requête
        self.assertEqual(self.s.demandes, [])

    def test_nombre_de_requetes_limite(self):
        self.cfg["suivi"]["max_requetes"] = 2
        self.passage(*self.preprints(), essai("NCT00000001"))
        self.assertEqual(len(self.s.demandes), 2)

    def test_coupure_et_purge(self):
        _, d = self.passage(*self.preprints())
        _, d = self.passage(self.preprints()[0])                     # les autres ont été purgés de la base
        self.assertEqual(list(d), ["cr"])
        self.cfg["suivi"]["actif"] = False
        self.s.demandes.clear()
        self.assertEqual(suivi.suivre(self.cfg, self.s), 0)
        self.assertEqual(self.s.demandes, [])

    # ------------------------------------------------------------ favoris
    def test_favori_publie_notifie_une_seule_fois(self):
        envois, panne = [], [True]

        def post(url, json=None, **kw):
            if panne[0]:
                raise core.requests.ConnectionError("ntfy")
            envois.append(json)
            return Reponse({})
        etat = {"favoris": {"cr": 1, "nct:NCT00000001": 1}}
        self.s.etudes = [etude("NCT00000001", J(400))]
        self.s.notices = {"12": notice("12", "Study protocol", "NCT00000001")}      # un protocole ne se signale pas
        with mock.patch.dict("os.environ", {"SYNC_GIST_ID": "abc", "NTFY_TOPIC": "canal-test",
                                            "GITHUB_REPOSITORY": "Moi/veille"}), \
                mock.patch.object(notifications, "etat_appli", lambda: etat), \
                mock.patch.object(sante.requests, "post", post):
            _, d = self.passage(*self.preprints(), essai("NCT00000001"))
            # ntfy en panne : à refaire. La marque est sur tous les liens : le fichier public ne révèle pas les favoris
            self.assertTrue(all(d[k]["liens"][0].get("a_signaler") for k in ("cr", "ep", "oa", "bio")))
            panne[0] = False
            _, d = self.passage()
            self.assertEqual(len(envois), 1)
            self.assertIn("un de tes favoris a été publié", envois[0]["title"])
            self.assertIn("Publié depuis : Trials", envois[0]["message"])
            self.assertEqual(envois[0]["click"], "https://moi.github.io/veille/#article=cr")     # la fiche dans SciFeed
            self.assertIn("https://doi.org/10.1186/cr1", envois[0]["message"])
            self.assertNotIn("a_signaler", json.dumps(d))
            self.vieillir()
            self.passage()
            self.assertEqual(len(envois), 1)

    def test_favori_reclasse_en_resultats_est_notifie(self):
        """Résultats vus d'abord pendant une panne du registre : la notification arrive au passage suivant."""
        envois = []
        self.s.etudes, self.s.pannes = [etude("NCT00000001", J(400))], {"clinicaltrials"}
        self.s.notices = {"11": notice("11", "Hypnotherapy for IBS", nct="NCT00000001")}
        with mock.patch.dict("os.environ", {"SYNC_GIST_ID": "abc", "NTFY_TOPIC": "canal-test"}), \
                mock.patch.object(notifications, "etat_appli", lambda: {"favoris": {"nct:NCT00000001": 1}}), \
                mock.patch.object(sante.requests, "post", lambda url, json=None, **kw: envois.append(json) or Reponse({})):
            _, d = self.passage(essai("NCT00000001"))
            self.assertEqual((d["nct:NCT00000001"]["liens"][0]["genre"], envois), ("liee", []))
            self.s.pannes = set()
            _, d = self.passage()
            self.assertEqual(d["nct:NCT00000001"]["liens"][0]["genre"], "resultats")
            self.assertEqual(len(envois), 1)
            self.assertIn("Résultats publiés", envois[0]["message"])
            # date corrigée dans le registre, puis rétablie : pas de seconde notification
            for fin, genre in ((J(2), "liee"), (J(400), "resultats")):
                self.vieillir()
                self.s.etudes = [etude("NCT00000001", fin)]
                self.assertEqual(self.passage()[1]["nct:NCT00000001"]["liens"][0]["genre"], genre)
            self.assertEqual(len(envois), 1)

    # ------------------------------------------------------------ site
    def test_site(self):
        self.s.etudes = [etude("NCT00000001", J(400)), etude("NCT00000009", J(1200))]
        self.s.notices = {"11": notice("11", "Hypnotherapy for IBS", nct="NCT00000001")}
        self.passage(*self.preprints(), essai("NCT00000001"), essai("NCT00000009"),
                     article("pub", doi="10.1186/cr1", titre="Version publiée dans la revue", date="2026-11-03"), article("seul"))
        site.construire(self.cfg)
        arts = {a["id"]: a for a in json.loads((self.tmp / "site" / "data.json").read_text(encoding="utf-8"))["articles"]}
        self.assertEqual(arts["cr"]["suivi"], [{"l": "Publié depuis", "x": "Trials, nov. 2026",
                                                "u": "https://doi.org/10.1186/cr1", "b": "publié depuis"}])
        self.assertEqual(arts["pub"]["suivi"][0]["l"], "Version preprint")           # lien retour
        e = arts["nct:NCT00000001"]
        self.assertEqual((e["suivi"][0]["l"], e["suivi"][0]["b"]), ("Résultats publiés", "résultats publiés"))
        self.assertNotIn("pas encore de résultats", e["fiche"]["verdict"])
        self.assertEqual(arts["nct:NCT00000009"]["suivi"][0]["l"], "Aucune publication trouvée")
        self.assertNotIn("suivi", arts["seul"])
        # la base n'est jamais modifiée, et sans fichier (ou abîmé) le site s'affiche comme avant
        self.assertIn("pas encore de résultats", {a["id"]: a for a in pipeline.charger().articles}["nct:NCT00000001"]["fiche"]["verdict"])
        (self.tmp / "suivi.json").write_text("{abîmé", encoding="utf-8")
        site.construire(self.cfg)
        self.assertNotIn('"suivi"', (self.tmp / "site" / "data.json").read_text(encoding="utf-8"))

    @unittest.skipIf(sync_playwright is None, "Playwright non installé (test du site sauté)")
    def test_affichage_dans_le_navigateur(self):
        self.s.etudes = [etude("NCT00000009", J(1200))]
        x = article("cr", doi=P_CR, preprint=True, titre="Preprint suivi")
        self.passage(x, essai("NCT00000009"), article("seul", titre="Article sans suivi"))
        d = suivi.charger()                                          # texte venu d'un service : toujours échappé
        d["articles"]["cr"]["liens"][0]["revue"] = "Gut <img src=x onerror=alert(1)>"
        suivi.sauver(d)
        site.construire(self.cfg, inline=True)
        with sync_playwright() as pw:
            chemin = os.environ.get("PW_CHROMIUM")
            nav = pw.chromium.launch(**({"executable_path": chemin} if chemin else {}))
            p = nav.new_page(viewport={"width": 400, "height": 850})
            p.goto((self.tmp / "site" / "index.html").as_uri())
            p.wait_for_function("document.querySelectorAll('.carte').length === 3")
            carte = p.locator(".carte", has_text="Preprint suivi")
            self.assertEqual(carte.locator(".badge.suivi").text_content(), "publié depuis")
            carte.locator(".titre-btn").click()
            self.assertIn("Publié depuis : Gut <img", carte.locator("p.suivi").text_content())
            self.assertEqual(carte.locator("p.suivi img").count(), 0)
            self.assertEqual(carte.locator("p.suivi a").get_attribute("href"), "https://doi.org/10.1186/cr1")
            essai_ = p.locator(".carte", has_text="nct:NCT00000009")
            self.assertIn("Aucune publication trouvée", essai_.locator("p.suivi").text_content())
            self.assertEqual(essai_.locator("p.suivi a").count(), 0)
            if os.environ.get("CAPTURE_SUIVI"):
                p.screenshot(path=os.environ["CAPTURE_SUIVI"])
            p.click("#btn-filtres")
            p.select_option("#f-type", "suivi")                      # filtre : seulement ce qui est publié depuis
            p.wait_for_function("document.querySelectorAll('.carte').length === 1")
            self.assertIn("Preprint suivi", p.text_content("#liste"))
            nav.close()


if __name__ == "__main__":
    unittest.main()
