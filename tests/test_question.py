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
ETUDES = {"1": ("Meta-Analysis", "Hypnotherapy improved symptoms in 54% of patients. " + REMPLISSAGE), "2": ("Randomized Controlled Trial", "Hypnotherapy may improve global symptoms of the bowel. " + REMPLISSAGE),
          "3": ("Randomized Controlled Trial", "There was no difference between the two groups. " + REMPLISSAGE), "4": ("Randomized Controlled Trial", "A study about something else entirely. " + REMPLISSAGE),
          "5": ("Retracted Publication", "Hypnotherapy cured every single patient in this trial. " + REMPLISSAGE)}
MOTS = {"concepts": [{"en": ["hypnotherapy"], "fr": ["hypnose"]}, {"en": ["IBS", 'irritable" OR cancer'], "fr": ["SII"]}], "intervention": True}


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

    def ia(self, route):
        if route.request.method == "OPTIONS":
            return route.fulfill(headers=CORS)
        envoi = route.request.post_data_json
        self.modeles.append(envoi["model"])
        if envoi["model"] in self.refus:
            return route.fulfill(status=self.refus[envoi["model"]], headers=CORS, body="{}")
        mots = "recherche dans PubMed" in envoi["messages"][0]["content"]
        if not mots:
            self.contenu = envoi["messages"][1]["content"]
        route.fulfill(headers=CORS, body=json.dumps({"choices": [{"message": {"content": json.dumps(self.mots if mots else self.reponse)}}]}))

    def demander(self):
        if self.p.is_visible("#question-cle"):
            self.p.fill("#question-cle", CLE)
            self.p.click("#question-cle-garder")
        self.p.fill("#question-texte", "L'hypnose aide-t-elle dans le SII ?")
        self.p.click("#question-envoyer")
        self.p.wait_for_selector("#question-envoyer:not([disabled])", state="attached")
        return self.p.inner_text("#question-corps")

    # la veille d'exemple donne une étude de plus (la 5e : hypnotherapy + IBS dans le titre)
    REPONSE = {"question": "L'hypnose aide-t-elle dans le SII ?", "phrases": [
        {"texte": "L'hypnose améliore 54 % des patients [1].", "etudes": [1]},
        {"texte": "Un essai parle de 99 % <b>.", "etudes": [2]},
        {"texte": "Phrase sans étude.", "etudes": []}, {"texte": "Phrase qui cite une étude inventée.", "etudes": [42]}],
        "etudes": [{"n": 1, "reponse": "oui", "citation": "Hypnotherapy improved symptoms in 54% of patients"},
                   {"n": 2, "reponse": "oui", "citation": "Hypnotherapy may improve global symptoms of the bowel"},
                   {"n": 3, "reponse": "non", "citation": "There was no difference between the two groups"},
                   {"n": 4, "reponse": "oui", "citation": "a sentence that is not in the abstract"}]}

    def test_reponse(self):
        self.reponse, p = self.REPONSE, self.p
        t = self.demander()
        self.assertIn("basée sur 3 études", t)
        self.assertEqual(p.locator(".question-phrase").count(), 2)                      # sans étude réelle : retirées
        self.assertNotIn("inventée", t)
        self.assertIn("chiffre à vérifier : 99", p.locator(".question-phrase").nth(1).inner_text())
        self.assertNotIn("chiffre", p.locator(".question-phrase").first.inner_text())
        self.assertIn("Peut-être 1", p.locator(".cons-niveau").nth(1).inner_text())     # « may » : jamais un oui tout court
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

    def test_pannes(self):
        self.reponse = self.REPONSE
        self.refus = {"gemini-3.5-flash-lite": 503, "gemini-3.6-flash": 429}
        self.assertIn("basée sur 3 études", self.demander())                            # modèle suivant
        self.refus = {m: 429 for m in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")}
        self.assertIn("limite gratuite", self.demander())
        self.refus = {m: 401 for m in self.refus}
        self.assertIn("refuse cette clé", self.demander())
        self.assertTrue(self.p.is_visible("#question-cle"))


if __name__ == "__main__":
    unittest.main()
