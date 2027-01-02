"""Dossiers par thème (veille/dossiers_auto.py) : facultatifs, sans avis, et sans effet quand personne n'en demande."""
import datetime as dt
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

from veille import core, dossiers, dossiers_auto as da, pipeline, site

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

EXEMPLE = Path(__file__).parent / "config_exemple.yaml"
J = lambda n: (core.aujourd_hui() - dt.timedelta(days=n)).isoformat()
HYPNOSE = {"id": "m_hypnose", "nom": "Hypnose", "_groupes": [["hypnosis", "hypnotherapy"]]}
DOULEUR = {"id": "m_douleur", "nom": "Douleur", "_groupes": [["pain", "chronic pain"]]}
CONCL = "CONCLUSIONS: Hypnosis was not superior to usual care at 3 months in this trial. FUNDING: None."


def etat(*choix):
    return {"reglages": {"dossiers": json.dumps(list(choix))}}


def brut(pmid, types, titre="Hypnosis for chronic pain: a randomized trial", resume="", jour=400, **kw):
    a = core.nouvel_article(titre=titre, resume=resume or f"METHODS: 120 adults were randomly assigned to hypnosis or usual care. {CONCL}",
                            pmid=str(pmid), doi=f"10.1/{pmid}", date=J(jour), types=types, **kw)
    return a


class Faux:
    """PubMed et OpenAlex simulés : {nature: [articles]}, et les citations par PMID."""
    def __init__(self, par_type, citations=None, panne=False, total=None):
        self.par_type, self.citations, self.panne, self.total, self.termes = par_type, citations or {}, panne, total, []

    def get(self, url, params=None, **kw):
        if self.panne:
            raise OSError("PubMed en panne")
        if "esearch" in url:
            self.termes.append(params)
            self.lot = next((v for k, v in self.par_type.items() if f'"{k}"[pt]' in params["term"]), [])
            n = self.total if self.total and "mindate" not in params else len(self.lot)
            return mock.Mock(json=lambda: {"esearchresult": {"idlist": [a["pmid"] for a in self.lot], "count": str(n)}})
        if "efetch" in url:
            return mock.Mock(content=self.lot)
        return mock.Mock(json=lambda: {"results": [{"ids": {"pmid": f"https://pubmed.ncbi.nlm.nih.gov/{p}"}, "cited_by_count": n}
                                                   for p, n in self.citations.items()]})


class Cas(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for p in (mock.patch.object(pipeline, "DATA", self.tmp / "data"), mock.patch.object(da.time, "sleep"),
                  mock.patch.object(da.pubmed, "analyser", lambda lot: [dict(a) for a in lot]),
                  mock.patch.object(dossiers, "DOSSIER", self.tmp / "aucun")):
            p.start()
            self.addCleanup(p.stop)

    def construire(self, http, e, themes=(HYPNOSE, DOULEUR)):
        return da.construire({}, http, e, list(themes))

    def test_eteint_au_depart(self):
        http = Faux({})
        for e in ({}, {"reglages": {}}, etat(), {"reglages": {"dossiers": "abîmé"}}, None):
            self.assertEqual(self.construire(http, e), 0)
        self.assertEqual(http.termes, [])
        self.assertFalse((self.tmp / "data" / "dossiers-auto.json").exists())
        meta = {}
        self.assertEqual(dossiers.ajouter_au_site([], meta), [])
        self.assertEqual(meta, {})

    def test_demandes(self):
        d = da.demandes(etat("m_hypnose", "m_hypnose+m_douleur", "m_douleur+m_hypnose", "m_inconnu", "../x", 3), [HYPNOSE, DOULEUR])
        self.assertEqual([x["id"] for x in d], ["auto-m-hypnose", "auto-m-douleur--m-hypnose"])

    def test_requete(self):
        self.assertEqual(da.requete([HYPNOSE], "essai"), '((hypnosis[ti] OR hypnotherapy[ti])) AND ("Randomized Controlled Trial"[pt])')
        croise = da.requete([DOULEUR, HYPNOSE], "synthese")
        self.assertIn('(pain[ti] OR "chronic pain"[ti])) AND ((hypnosis[tiab]', croise)
        self.assertIn('(pain[tiab] OR "chronic pain"[tiab])) AND ((hypnosis[ti]', croise)

    def test_tri_et_contenu(self):
        essais = [brut(i, ["Randomized Controlled Trial"], jour=400 + i) for i in range(1, 15)]
        essais += [brut(90, ["Randomized Controlled Trial"], titre="Hypnosis for pain: study protocol"),
                   brut(91, ["Randomized Controlled Trial"], titre="Yoga for sleep"),
                   brut(92, ["Randomized Controlled Trial"], retracte=True)]
        http = Faux({"Randomized Controlled Trial": essais, "Practice Guideline": [brut(50, ["Practice Guideline"], resume="Guideline text.")]}, {"14": 900})
        self.assertEqual(self.construire(http, etat("m_hypnose")), 1)
        d = da.charger()["auto-m-hypnose"]
        gardes = [e["pmid"] for e in d["listes"]["essai"]]
        self.assertEqual(len(gardes), 10)
        self.assertTrue({"1", "2", "14"} <= set(gardes))               # les plus récents, et le plus cité
        self.assertFalse({"90", "91", "92"} & set(gardes))             # protocole, hors sujet, rétracté
        e = d["listes"]["essai"][0]
        self.assertEqual(e["conclusion"], "Hypnosis was not superior to usual care at 3 months in this trial.")
        self.assertEqual(e["taille"], 120)
        self.assertNotIn("conclusion", d["listes"]["recommandation"][0])
        self.assertEqual(d["listes"]["synthese"], [])

    def test_theme_vaste_resserre_les_dates(self):
        http = Faux({"Randomized Controlled Trial": [brut(1, ["Randomized Controlled Trial"])]}, total=5000)
        self.construire(http, etat("m_hypnose"))
        self.assertEqual(da.charger()["auto-m-hypnose"]["totaux"]["essai"]["depuis"], core.aujourd_hui().year - 10)

    def test_une_fois_par_semaine_panne_et_retrait(self):
        bon = Faux({"Randomized Controlled Trial": [brut(1, ["Randomized Controlled Trial"])]})
        self.assertEqual(self.construire(bon, etat("m_hypnose")), 1)
        self.assertEqual(self.construire(bon, etat("m_hypnose")), 0)
        tout = da.charger()
        tout["auto-m-hypnose"]["maj"] = J(8)
        da._sauver(tout)
        self.assertEqual(self.construire(Faux({}, panne=True), etat("m_hypnose")), 0)
        self.assertEqual(len(da.charger()["auto-m-hypnose"]["listes"]["essai"]), 1)       # panne : l'ancien reste
        self.construire(bon, None)
        self.assertIn("auto-m-hypnose", da.charger())                                     # coffre illisible : rien ne change
        change = dict(HYPNOSE, _groupes=[["hypnosis"]])
        self.assertEqual(self.construire(bon, etat("m_hypnose"), [change]), 1)            # mots-clés changés : on refait
        self.construire(bon, etat())
        self.assertEqual(da.charger(), {})                                                # décoché : effacé

    def test_taille_seulement_si_sure(self):
        t = lambda r, n="essai", titre="T": da.taille({"titre": titre, "resume": r}, n)
        self.assertEqual(t("We randomised 1,234 patients to A or B."), 1234)
        self.assertIsNone(t("Of 80 eligible patients, 49 were randomized."))
        self.assertIsNone(t("872 women were randomized in EM-I.", titre="Two phase 3 trials"))
        self.assertEqual(t("Results: 26 RCTs involving many participants were included.", "synthese"), 26)
        self.assertIsNone(t("Of 676 studies screened, 7 were included.", "synthese"))

    def test_traduction_controlee(self):
        o = "Hypnosis was not superior to usual care at 3 months."
        self.assertTrue(da.fidele(o, "L'hypnose n'était pas supérieure aux soins habituels à 3 mois."))
        self.assertFalse(da.fidele(o, "L'hypnose était supérieure aux soins habituels à 3 mois."))
        self.assertFalse(da.fidele(o, "L'hypnose n'était pas supérieure aux soins habituels à 6 mois."))
        self.assertTrue(da.fidele("We included 1,158 patients (RR 0.5).", "Nous avons inclus 1 158 patients (RR 0,5)."))
        self.construire(Faux({"Randomized Controlled Trial": [brut(1, ["Randomized Controlled Trial"])]}), etat("m_hypnose"))
        faux = mock.Mock()
        faux.completer.return_value = (json.dumps({"items": [{"id": "c0", "traduction": "L'hypnose était très supérieure aux soins habituels."}]}), "m")
        self.assertEqual(da.traduire({}, faux), 0)
        self.assertNotIn("traduction", da.charger()["auto-m-hypnose"]["listes"]["essai"][0])
        faux.completer.return_value = (json.dumps({"items": [{"id": "c0", "traduction": "Dans cet essai, l'hypnose n'était pas supérieure aux soins habituels à 3 mois."}]}), "m")
        self.assertEqual(da.traduire({}, faux), 1)
        self.assertEqual(da.traduire({}, faux), 0)
        self.assertEqual(faux.completer.call_count, 2)
        self.assertIn("traduction", da.pour_le_site([])[0]["listes"]["essai"][0])

    def test_consensus(self):
        """Une réponse sans phrase recopiée est refusée, une réserve ne fait jamais un « oui », et pas de question = pas de consensus."""
        fiche = lambda i, c: {"pmid": str(i), "titre": f"Trial {i}", "conclusion": c}
        depart = lambda **k: da._sauver({"auto-a": dict({"id": "auto-a", "themes": ["a"], "noms": ["A"], "sujet": "x", "maj": J(1), "totaux": {}, "listes": {
            "recommandation": [fiche(9, "Hypnosis should be offered to all of them.")], "synthese": [fiche(1, "Hypnosis is effective for chronic pain in adults.")],
            "essai": [fiche(2, "Hypnosis may be effective for chronic pain in adults."), fiche(3, "Hypnosis was not better than usual care."),
                      fiche(4, "Costs were lower in the hypnosis group overall."), {"pmid": "5", "titre": "Sans conclusion"}]}}, **k)})
        rendre = lambda q, *r: mock.Mock(completer=mock.Mock(return_value=(json.dumps({"question": q, "items": [
            {"id": f"c{i}", "reponse": a, "citation": c} for i, a, c in r]}), "m")))
        lus = lambda: {e["pmid"]: e.get("avis") for l in da.charger()["auto-a"]["listes"].values() for e in l}
        depart()
        ia = rendre("L'hypnose réduit-elle la douleur ?", (0, "oui", "is effective for chronic pain in adults"), (1, "Oui", "may be effective for chronic pain in adults"),
                    (2, "oui", "was clearly better than usual care"), (3, "autre question", ""))
        self.assertEqual(da.juger({}, ia), 2)
        self.assertEqual(lus(), {"9": None, "1": "oui", "2": "peut-etre", "3": None, "4": "autre question", "5": None})
        ia2 = rendre("Une autre question ?", (0, "non", "was not better than usual care"))
        self.assertEqual(da.juger({}, ia2), 1)                                             # seule la réponse refusée est redemandée
        self.assertIn("L'hypnose réduit-elle la douleur ?", ia2.completer.call_args[0][0])
        self.assertEqual((da.charger()["auto-a"]["question"], lus()["3"]), ("L'hypnose réduit-elle la douleur ?", "non"))
        da.juger({}, ia2)
        self.assertEqual(ia2.completer.call_count, 1)
        site_ = da.pour_le_site([])[0]
        self.assertEqual(site_["question"], "L'hypnose réduit-elle la douleur ?")
        self.assertNotIn("essais_avis", site_["listes"]["essai"][0])
        depart()
        ia3 = rendre("")
        da.juger({}, ia3); da.juger({}, ia3)
        self.assertEqual((ia3.completer.call_count, da.pour_le_site([])[0]["question"]), (1, ""))
        depart()
        self.assertEqual(da.juger({}, mock.Mock(completer=mock.Mock(side_effect=RuntimeError("panne")))), 0)

    def test_consensus_garde_d_une_semaine_a_l_autre(self):
        http = Faux({"Randomized Controlled Trial": [brut(1, ["Randomized Controlled Trial"])]})
        self.construire(http, etat("m_hypnose"))
        tout = da.charger(); d = tout["auto-m-hypnose"]
        d.update(question="Marche-t-elle ?", question_langue="fr", maj=J(8)); d["listes"]["essai"][0].update(avis="non", preuve="p")
        da._sauver(tout)
        self.construire(http, etat("m_hypnose"))
        d = da.charger()["auto-m-hypnose"]
        self.assertEqual((d["question"], d["listes"]["essai"][0]["avis"]), ("Marche-t-elle ?", "non"))
        self.construire(http, etat("m_hypnose"), [dict(HYPNOSE, _groupes=[["hypnosis"]])])   # mots-clés changés : on repart de zéro
        d = da.charger()["auto-m-hypnose"]
        self.assertNotIn("question", d)
        self.assertNotIn("avis", d["listes"]["essai"][0])


class Muet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipIf(sync_playwright is None, "Playwright non installé (tests du site sautés)")
class TestEcran(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        (cls.tmp / "data").mkdir()
        essai = {"pmid": "1", "doi": "10.1/1", "titre": "Hypnosis <b>trial</b>", "revue": "Pain", "date": J(300), "taille": 120,
                 "conclusion": "Hypnosis was not superior.", "traduction": "L'hypnose n'était pas supérieure.", "methode": {"oui": ["tirage"], "non": ["aveugle"]}}
        (cls.tmp / "data" / "dossiers-auto.json").write_text(json.dumps({"auto-hypnose--sii": {
            "id": "auto-hypnose--sii", "themes": ["hypnose", "sii"], "noms": ["Hypnose", "SII"], "sujet": "x", "maj": J(1),
            "question": "L'hypnose améliore-t-elle le SII ?",
            "listes": {"recommandation": [], "synthese": [dict(essai, pmid=f"s{i}", titre=f"Review {i}", avis=a, preuve="Hypnosis was good") for i, a in enumerate(["oui", "oui", "oui", "peut-etre", "mitige", "autre question"])],
                       "essai": [dict(essai, avis="non", preuve="Hypnosis was not superior")]}, "totaux": {"essai": {"total": 40, "depuis": 2017}}}}))
        a = core.nouvel_article(titre="A new randomized trial of hypnosis", resume="IBS and hypnosis. " * 20, doi="10.1/9", date=J(2),
                                types=["Randomized Controlled Trial"], themes=["hypnose", "sii"])
        a["id"], a["ajoute_le"] = "doi:10.1/9", J(1)
        with mock.patch.object(site, "SORTIE", cls.tmp / "site"), mock.patch.object(site, "ETAT", cls.tmp / "etat.json"), \
                mock.patch.object(dossiers, "DOSSIER", cls.tmp / "aucun"), mock.patch.object(pipeline, "DATA", cls.tmp / "data"):
            site.construire(dict(core.charger_config(EXEMPLE), audio={"actif": False}), articles=[a])
        cls.serveur = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Muet, directory=str(cls.tmp / "site")))
        threading.Thread(target=cls.serveur.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.serveur.server_address[1]}/"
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
        self.ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, locale="fr-FR")
        self.addCleanup(self.ctx.close)
        self.p, self.erreurs = self.ctx.new_page(), []
        self.p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        self.p.goto(self.url)
        self.p.wait_for_selector(".carte")

    def capture(self, nom):
        if os.environ.get("CAPTURES"):
            self.p.screenshot(path=f"{os.environ['CAPTURES']}/{nom}.png")

    def test_lecture(self):
        p = self.p
        p.click("#dossiers-acces")
        p.wait_for_selector(".dos-concl")
        t = p.inner_text("#dossier-corps")
        for x in ("sans relecture.", "L'hypnose n'était pas supérieure.", "120 personnes", "tirage au sort", "depuis 2017", "Hypnosis <b>trial</b>", "A new randomized trial"):
            self.assertIn(x, t)
        self.assertEqual([x.split() for x in p.locator(".cons-niveau").first.locator("li").all_inner_texts()],
                         [["Oui", "60", "%", "(3)"], ["Peut-être", "20", "%", "(1)"], ["Mitigé", "20", "%", "(1)"], ["Non", "0", "%", "(0)"]])
        self.assertIn("Non 1", p.locator(".cons-niveau").nth(1).inner_text())              # une seule étude : pas de pourcentage
        self.assertNotIn("%", p.locator(".cons-niveau").nth(1).inner_text())
        self.assertEqual(p.locator("summary:has-text('Dans le consensus')").count(), 6)
        self.assertLessEqual(p.evaluate("document.getElementById('dossier').scrollWidth"), 400)
        self.capture("dossier")
        self.assertEqual(self.erreurs, [])

    def test_choix(self):
        p = self.p
        lu = lambda: p.evaluate("(Object.entries(localStorage).map(([k, v]) => { try { return JSON.parse(v).reglages } catch (e) { } }).find((r) => r) || {}).dossiers || ''")
        p.click("#perso-ouvrir")
        p.click("#sec-dossiers > summary")
        self.assertEqual(p.locator("#dossiers-themes input:checked").count(), 0)       # rien de coché au départ
        self.assertEqual(lu(), "")
        p.check("[data-dossier-theme='hypnose']")
        self.assertEqual(json.loads(lu()), ["hypnose"])
        p.select_option("#dossiers-a", "sii")
        p.select_option("#dossiers-b", "hypnose")
        p.click("#dossiers-ajouter")
        self.assertEqual(json.loads(lu()), ["hypnose", "hypnose+sii"])
        self.assertIn("prêt", p.inner_text("#dossiers-croises"))
        p.locator("#sec-dossiers").scroll_into_view_if_needed()
        self.capture("reglages")
        p.click("[data-dossier-retirer]")
        p.uncheck("[data-dossier-theme='hypnose']")
        self.assertEqual(lu(), "")
        self.assertEqual(self.erreurs, [])


if __name__ == "__main__":
    unittest.main()
