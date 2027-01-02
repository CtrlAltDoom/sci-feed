"""« Poser une question aux études » dans un vrai navigateur ; PubMed et l'IA sont joués par le test."""
import functools
import http.server
import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from veille import core, site
from tests.test_site import EXEMPLE, J, Silencieux, exemples, sync_playwright

CLE = "AIza" + "x" * 35
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*"}


def article(pmid, type_, resume, titre=None):
    return f"""<PubmedArticle><MedlineCitation><PMID>{pmid}</PMID><Article><Journal><JournalIssue><PubDate><Year>2024</Year></PubDate></JournalIssue>
<ISOAbbreviation>Gut</ISOAbbreviation></Journal><ArticleTitle>{titre or f'Study {pmid}'}</ArticleTitle><Abstract><AbstractText Label="RESULTS">{resume}</AbstractText></Abstract>
<PublicationTypeList><PublicationType>{type_}</PublicationType></PublicationTypeList></Article></MedlineCitation>
<PubmedData><ArticleIdList><ArticleId IdType="doi">10.1/{pmid}</ArticleId></ArticleIdList></PubmedData></PubmedArticle>"""


REMPLISSAGE = "Adults were followed for twelve weeks in several centres and symptoms were recorded every day by all of them. " * 2
ETUDES = {"1": ("Meta-Analysis", "Hypnotherapy improved symptoms in 54% of patients. " + REMPLISSAGE), "2": ("Randomized Controlled Trial", "Hypnotherapy improved global symptoms of the bowel, although this may be due to chance. " + REMPLISSAGE),
          "3": ("Randomized Controlled Trial", "Patients may drop out early. There was no difference between the two groups. " + REMPLISSAGE), "4": ("Randomized Controlled Trial", "A study about something else entirely. " + REMPLISSAGE),
          "5": ("Retracted Publication", "Hypnotherapy cured every single patient in this trial. " + REMPLISSAGE)}
MOTS = {"concepts": [{"en": ["hypnotherapy"], "fr": ["hypnose"]}, {"en": ["IBS", 'irritable" OR cancer'], "fr": ["SII"]}], "intervention": True, "question": "L'hypnose aide-t-elle dans le SII ?"}
LONG = "Gut-directed hypnotherapy reduced abdominal pain compared with waiting list. " + REMPLISSAGE


@unittest.skipIf(sync_playwright is None, "Playwright non installé (tests du site sautés)")
class TestQuestion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        with mock.patch.object(site, "SORTIE", cls.tmp / "site"), mock.patch.object(site, "ETAT", cls.tmp / "etat.json"):
            site.construire(dict(core.charger_config(EXEMPLE), audio={"actif": False}), articles=exemples())
        cls.serveur = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Silencieux, directory=str(cls.tmp / "site")))
        threading.Thread(target=cls.serveur.serve_forever, daemon=True).start()
        cls.pw = sync_playwright().start()
        chemin = os.environ.get("PW_CHROMIUM")
        cls.navigateur = cls.pw.chromium.launch(**({"executable_path": chemin} if chemin else {}))

    @classmethod
    def tearDownClass(cls):
        cls.navigateur.close()
        cls.pw.stop()
        cls.serveur.shutdown()
        cls.serveur.server_close()
        shutil.rmtree(cls.tmp)

    def setUp(self):
        self.ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, locale="fr-FR", service_workers="block")
        self.addCleanup(self.ctx.close)
        self.p, self.erreurs = self.ctx.new_page(), []
        self.p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        self.termes, self.modeles, self.contenu, self.ids = [], [], "", list(ETUDES)
        self.mots, self.reponse, self.refus = MOTS, {}, {}
        self.p.route("https://eutils.ncbi.nlm.nih.gov/**", self.pubmed)
        self.p.route("https://generativelanguage.googleapis.com/**", self.ia)
        self.autres, self.recues = {}, []
        for hote in ("www.ebi.ac.uk", "api.openalex.org", "api.archives-ouvertes.fr", "clinicaltrials.gov"):
            self.p.route(f"https://{hote}/**", self.base)
        self.p.goto(f"http://127.0.0.1:{self.serveur.server_address[1]}/")
        self.p.wait_for_selector(".carte")
        self.p.click("#question-ouvrir")

    def tearDown(self):
        self.assertEqual(self.erreurs, [])

    def pubmed(self, route):
        q = parse_qs(urlparse(route.request.url).query)
        if "esearch" in route.request.url:
            self.termes.append(q["term"][0])
            route.fulfill(headers=CORS, body=json.dumps({"esearchresult": {"idlist": self.ids}}))
        else:
            route.fulfill(headers=CORS, body="<PubmedArticleSet>" + "".join(article(i, *ETUDES[i]) for i in q["id"][0].split(",")) + "</PubmedArticleSet>")

    def base(self, route):
        hote = urlparse(route.request.url).hostname
        self.recues.append(hote)
        route.fulfill(status=200 if hote in self.autres else 500, headers=CORS, body=json.dumps(self.autres.get(hote, {})))

    def ia(self, route):
        if route.request.method == "OPTIONS":
            return route.fulfill(headers=CORS)
        envoi = route.request.post_data_json
        self.modeles.append(envoi["model"])
        if envoi["model"] in self.refus:
            return route.fulfill(status=self.refus[envoi["model"]], headers=CORS, body="{}")
        systeme = envoi["messages"][0]["content"]
        mots = "recherche dans PubMed" in systeme
        reponse = self.juger(envoi["messages"][1]["content"]) if "Tu ranges" in systeme else self.synthese if "synthèse critique" in systeme else self.reponse
        if not mots:
            self.contenu = envoi["messages"][1]["content"]
        route.fulfill(headers=CORS, body=json.dumps({"choices": [{"message": {"content": json.dumps(self.mots if mots else reponse)}}]}))

    @staticmethod
    def juger(contenu):
        """Joue l'IA qui range : les études sur l'hypnose disent oui, avec les premiers mots de leur résumé."""
        sortie = []
        for bloc in contenu.split("### Étude ")[1:]:
            resume = bloc.split("\n")[2].removeprefix("RESULTS: ")
            oui = "hypnotherapy" in resume.lower()
            sortie.append({"n": int(bloc.split()[0]), "reponse": "oui" if oui else "autre question", "citation": " ".join(resume.split()[:7]) if oui else ""})
        return {"etudes": sortie}

    def demander(self):
        if self.p.is_visible("#question-cle"):
            self.p.fill("#question-cle", CLE)
            self.p.click("#question-cle-garder")
        self.p.fill("#question-texte", "L'hypnose aide-t-elle dans le SII ?")
        self.p.click("#question-envoyer")
        self.p.wait_for_selector("#question-envoyer:not([disabled])", state="attached")
        return self.p.inner_text("#question-corps")

    # la veille d'exemple donne une étude de plus (la 5e : hypnotherapy + IBS dans le titre)
    REPONSE = {"phrases": [
        {"texte": "L'hypnose améliore 54 % des patients [études 1 ; 99].", "etudes": [1]},
        {"texte": "Un essai parle de 99 % <b>.", "etudes": [2]},
        {"texte": "Phrase sans étude.", "etudes": []}, {"texte": "Phrase qui cite une étude inventée.", "etudes": [42]}],
        "etudes": [{"n": 1, "reponse": "oui", "citation": "Hypnotherapy improved symptoms in 54% of patients"},
                   {"n": 2, "reponse": "oui", "citation": "Hypnotherapy improved global symptoms of the bowel"},
                   {"n": 3, "reponse": "non", "citation": "There was no difference between the two groups"},
                   {"n": 4, "reponse": "oui", "citation": "a sentence that is not in the abstract"}]}

    def test_reponse(self):
        self.reponse, p = self.REPONSE, self.p
        t = self.demander()
        self.assertIn("basée sur 3 études", t)
        self.assertEqual(p.locator(".question-phrase").count(), 2)                      # sans étude réelle : retirées
        self.assertNotIn("inventée", t)
        self.assertIn("Réfs : 1", " ".join(p.locator(".question-phrase").first.inner_text().split()))
        self.assertIn("chiffre à vérifier : 99", p.locator(".question-phrase").nth(1).inner_text())
        self.assertNotIn("chiffre", p.locator(".question-phrase").first.inner_text())
        self.assertIn("Peut-être 1", p.locator(".cons-niveau").nth(1).inner_text())     # réserve coupée par l'IA : phrase entière affichée, jamais un oui tout court
        self.assertIn("although this may be due to chance", t)
        self.assertNotIn("drop out early", t)                                           # la phrase d'avant n'est pas prise
        self.assertNotIn("cured every", self.contenu)                                   # article rétracté : pas lu
        self.assertIn("54%", self.contenu)
        self.assertTrue(all('"irritable OR cancer"[tiab]' in x for x in self.termes), self.termes)
        p.click(".question-phrase .dos-renvoi >> nth=0")
        p.wait_for_selector("#question-etude-1.vise")
        self.assertLessEqual(p.evaluate("document.getElementById('question').scrollWidth"), 400)
        if os.environ.get("CAPTURES"):
            p.evaluate("document.getElementById('question').scrollTop = 0"); p.screenshot(path=os.environ["CAPTURES"] + "/question.png")
        # la clé ne sort pas de l'appareil ; la question reste lisible plus tard, sans nouvel appel
        self.assertNotIn(CLE, p.evaluate("localStorage.getItem('veille-etat-v1') || ''"))
        n = len(self.modeles)
        p.reload(); p.wait_for_selector(".carte"); p.click("#question-ouvrir")
        p.click("#question-passees summary"); p.click("[data-question-passee]")
        self.assertIn("basée sur 3 études", p.inner_text("#question-corps"))
        self.assertEqual(len(self.modeles), n)
        p.click("#question-oublier")
        self.assertTrue(p.is_visible("#question-cle"))

    def test_pas_assez_d_etudes(self):
        self.reponse = dict(self.REPONSE, etudes=self.REPONSE["etudes"][:2])
        t = self.demander()
        self.assertIn("Pas assez d'études pour répondre", t)
        self.assertEqual(self.p.locator(".question-phrase, .cons-barre").count(), 0)

    def test_rien_trouve(self):
        self.ids, self.mots = [], {"concepts": [{"en": ["zygomorphic"], "fr": []}], "intervention": True}
        self.assertIn("Aucune étude trouvée", self.demander())
        self.assertEqual(len(self.modeles), 1)                                          # pas de réponse demandée à l'IA

    def test_question_ouverte(self):
        """« Quels… » : pas de oui ni de non, donc pas de barres, même si l'IA en propose."""
        self.mots, self.reponse = dict(MOTS, question="Quels mécanismes expliquent la douleur ?"), self.REPONSE
        self.assertIn("basée sur 3 études", self.demander())
        self.assertEqual(self.p.locator(".cons-barre").count(), 0)

    def test_chercher_plus_loin(self):
        self.reponse, p = self.REPONSE, self.p
        self.synthese = {"phrases": [{"texte": "L'hypnose réduit la douleur.", "etudes": [1, 2]}]}
        self.demander()
        self.assertEqual(self.recues, [])                                               # la réponse rapide n'interroge que PubMed
        self.autres = {
            "www.ebi.ac.uk": {"resultList": {"result": [
                {"id": "1", "source": "MED", "doi": "10.1/1", "title": "Study 1", "abstractText": LONG, "pubYear": "2024"},          # déjà dans PubMed
                {"id": "P9", "source": "PPR", "doi": "10.1/P9", "title": "A <i>systematic review</i> of hypnotherapy", "abstractText": "<h4>Results</h4>" + LONG, "pubYear": "2026"}]}},
            "api.openalex.org": {"results": [{"id": "https://openalex.org/W1", "doi": "https://doi.org/10.1/W1", "display_name": "Hypnotherapy practice guideline", "publication_year": 2023, "type": "article",
                "abstract_inverted_index": {"%s" % m: [i for i, x in enumerate(LONG.split()) if x == m] for m in LONG.split()}}]},
            "clinicaltrials.gov": {"studies": [{"protocolSection": {"identificationModule": {"nctId": "NCT01234567", "briefTitle": "Hypnosis trial to come"}}}]}}
        p.click("[data-question-loin]")
        p.wait_for_selector("text=Sans réponse")
        t = p.inner_text("#question-corps")
        self.assertIn("Sans réponse : HAL.", t)                                         # base en panne : signalée, sans bloquer
        self.assertIn("L'hypnose réduit la douleur.", t)
        self.assertEqual(t.count("Study 1"), 1)                                         # doublon fusionné
        titres = [x for x in p.locator("#question-corps h3").all_inner_texts()]
        self.assertLess(titres.index("Recommandations officielles"), titres.index("Méta-analyses et revues systématiques"))
        self.assertLess(titres.index("Méta-analyses et revues systématiques"), titres.index("Essais avec tirage au sort"))
        self.assertIn("pas encore relue", t)
        self.assertIn("Hypnosis trial to come", t)
        self.assertNotIn("cured every", self.contenu)
        self.assertIn("gemini-3.6-flash", self.modeles)
        self.assertEqual(p.locator("[data-question-loin]").count(), 0)
        if os.environ.get("CAPTURES"):
            p.screenshot(path=os.environ["CAPTURES"] + "/loin.png")

    def test_pannes(self):
        self.reponse = self.REPONSE
        self.refus = {"gemini-3.5-flash-lite": 503}
        self.assertIn("basée sur 3 études", self.demander())                            # modèle suivant
        self.refus = {m: 429 for m in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")}
        self.assertIn("limite gratuite", self.demander())
        self.refus = {m: 401 for m in self.refus}
        self.assertIn("refuse cette clé", self.demander())
        self.assertTrue(self.p.is_visible("#question-cle"))


if __name__ == "__main__":
    unittest.main()
