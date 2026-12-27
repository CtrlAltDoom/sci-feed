"""Dossiers de preuves (veille/dossiers.py), sans réseau. Le dossier de test est FICTIF (dossier_factice.json)."""
import copy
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

from veille import core, dossiers, notifications, pipeline, resume_ia, site

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover
    sync_playwright = None

FACTICE = Path(__file__).with_name("dossier_factice.json")
EXEMPLE = Path(__file__).with_name("config_exemple.yaml")   # thèmes d'exemple (le config.yaml du moteur est vide)
J = lambda n: (core.aujourd_hui() - dt.timedelta(days=n)).isoformat()
HYPNOSE = ("Gut-directed hypnotherapy was compared with usual care in adults with irritable bowel syndrome. Hypnotherapy did not "
           "improve adequate relief at three months compared with usual care. Patients with IBS were recruited in primary care. " * 2)


def art(i, titre="Hypnotherapy for irritable bowel syndrome: a randomized trial", resume=HYPNOSE, ajout=0, **kw):
    a = core.nouvel_article(titre=titre, resume=resume, doi=f"10.1234/{i}", date=J(ajout), **kw)
    a["id"], a["ajoute_le"] = f"doi:10.1234/{i}", J(ajout)
    return a


class IA:
    def __init__(self, *reponses):
        self.reponses, self.appels = list(reponses), []

    def completer(self, systeme, texte):
        self.appels.append(texte)
        r = self.reponses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r if isinstance(r, str) else json.dumps({"items": r}), "modele-test"


class HttpFaux:
    def __init__(self, repondre):
        self.repondre, self.appels = repondre, []

    def get(self, url, params=None, **kw):
        self.appels.append(params)
        return mock.Mock(json=lambda: self.repondre(params))


class Cas(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "dossiers").mkdir()
        self.d = json.loads(FACTICE.read_text(encoding="utf-8"))
        self.d["maj"] = J(20)
        self.ecrire(self.d)
        for p in (mock.patch.object(dossiers, "DOSSIER", self.tmp / "dossiers"), mock.patch.object(pipeline, "DATA", self.tmp / "data")):
            p.start()
            self.addCleanup(p.stop)

    def ecrire(self, d, nom="factice.json"):
        (self.tmp / "dossiers" / nom).write_text(json.dumps(d), encoding="utf-8")

    # ---- format
    def test_dossier_invalide_ignore_sans_bloquer(self):
        self.ecrire({"id": "../x"}, "a.json")
        (self.tmp / "dossiers" / "b.json").write_text("{pas du json", encoding="utf-8")
        self.ecrire([1], "c.json")
        with self.assertLogs("veille", "WARNING") as journal:
            lus = dossiers.lire()
        self.assertEqual([d["id"] for d in lus], ["exemple-fictif"])
        self.assertEqual(len(journal.output), 3)

    def test_erreurs_de_format(self):
        self.assertEqual(dossiers.erreurs(self.d), [])
        for chemin, valeur in [(("id",), "A b"), (("maj",), "hier"), (("etudes",), []), (("etudes", 0, "position"), "confirme"),
                               (("etudes", 0, "effectif"), "81"), (("etudes", 0, "effet", "bas"), 9), (("resume", 0, "etudes"), ["doi:absent"]),
                               (("resume", 0, "etudes"), []), (("suivi",), {"tous": ["hypno*"]}), (("etudes", 1, "id"), "doi:10.9999/fictif.1"),
                               (("etudes", 0), "x"), (("resume",), {"a": 1}), (("inconnues",), [3])]:
            d = copy.deepcopy(self.d)
            cible = d
            for c in chemin[:-1]:
                cible = cible[c]
            cible[chemin[-1]] = valeur
            self.assertTrue(dossiers.erreurs(d), chemin)

    def test_aucun_dossier_rien_ne_change(self):
        (self.tmp / "dossiers" / "factice.json").unlink()
        meta, a, ia = {}, art(1), IA()
        self.assertEqual(dossiers.ajouter_au_site([a], meta), [])
        self.assertEqual(meta, {})
        self.assertNotIn("dossiers", a)
        dossiers.proposer({}, core.Base([a]), ia)
        dossiers.suivre({}, HttpFaux(lambda p: self.fail("aucun appel attendu")))
        self.assertFalse((self.tmp / "data" / "dossiers.json").exists())

    # ---- rattachement
    def test_rattachement(self):
        r = lambda titre, resume="", **k: dossiers.rattacher(self.d, art(1, titre, resume, **k))
        self.assertEqual(r("Hypnotherapy for IBS"), "sujet")
        self.assertEqual(r("Hypnosis and the gut–brain axis"), "sujet")
        self.assertEqual(r("FODMAP diet in irritable bowel syndrome", "IBS care. Options include yoga or hypnotherapy."), "mention")
        self.assertEqual(r("Sedative-hypnotics use in irritable bowel syndrome", "Hypnotics and hypnotic drugs, sedatives/hypnotics in IBS."), "")
        self.assertEqual(r("Polysomnography hypnogram in irritable bowel syndrome"), "")
        self.assertEqual(r("Hypnosis for surgery", revue="Gut"), "")          # le nom de la revue ne compte pas

    def test_seulement_les_nouveaux_et_pas_les_etudes_du_dossier(self):
        connu = art(3)
        connu["doi"] = "10.9999/fictif.2"
        avis = art(4, "Correction: Hypnotherapy for irritable bowel syndrome")
        base = [art(1), art(2, ajout=40), connu, avis]
        self.assertEqual([a["id"] for a, _ in dossiers.rattaches(self.d, base)], ["doi:10.1234/1"])
        meta = {}
        (d,) = dossiers.ajouter_au_site(base, meta)
        self.assertNotIn("suivi", d)
        self.assertEqual(meta["dossiers"][0]["nouveaux"], ["doi:10.1234/1"])
        self.assertEqual([bool(a.get("dossiers")) for a in base], [True, False, True, False])   # étude du dossier : liée aussi

    # ---- position proposée par l'IA
    def position(self, a):
        return dossiers.pour_le_site([a])[0][0]["nouveaux"][0].get("ia", {}).get("position")

    def test_position_seulement_avec_citation_exacte(self):
        a, phrase = art(1), "Hypnotherapy did not improve adequate relief at three months compared with usual care."
        base = core.Base([a])
        self.assertIsNone(self.position(a))
        ia = IA([{"id": "a0", "position": "contredit", "citation": "Hypnotherapy was much worse than usual care."}],
                [{"id": "a0", "position": "Nuance", "citation": phrase}])
        dossiers.proposer({}, base, ia)
        self.assertIsNone(self.position(a))                       # citation introuvable : « à lire »
        dossiers.proposer({}, base, ia)
        self.assertEqual(self.position(a), "nuance")
        dossiers.proposer({}, base, ia)
        self.assertEqual(len(ia.appels), 2)                       # déjà jugé : plus de question
        for typ, attendu in (("essai randomisé", "nuance"), ("revue narrative", None), ("protocole", None)):
            self.assertEqual(self.position(dict(a, etude={"type": typ})), attendu)
        self.assertIsNone(self.position(dict(a, retracte=True)))

    def test_question_plafonnee_et_sans_casse(self):
        base = core.Base([art(i, f"Hypnotherapy for irritable bowel syndrome, trial number {i}") for i in range(9)])
        ia = IA("pas du json", "{}")
        self.assertEqual(dossiers.proposer({}, base, ia), 0)
        self.assertEqual(ia.appels[0].count("### id"), 5)
        dossiers.proposer({}, base, IA(resume_ia.PlusDeModele("aucun modèle", quota=True)))       # panne : essai non compté, rien ne casse
        mention = art(1, "FODMAP diet in irritable bowel syndrome", "IBS diet. " * 30 + "Hypnotherapy exists.")
        dossiers.proposer({}, core.Base([mention]), IA())
        dossiers.proposer({"dossiers": {"ia_max": 0}}, base, IA())

    # ---- citations des études clés
    OEUVRES = [{"id": "https://openalex.org/W1", "doi": "https://doi.org/10.9999/fictif.1"}, {"id": "https://openalex.org/W2", "doi": "https://doi.org/10.9999/fictif.2"}]

    @staticmethod
    def citant(i, titre, jour, cite="W1"):
        return {"id": f"https://openalex.org/W{i}", "doi": f"https://doi.org/10.5555/{i}", "display_name": titre, "publication_date": jour,
                "referenced_works": [f"https://openalex.org/{cite}", "https://openalex.org/W999"], "primary_location": {"source": {"display_name": "Revue"}}}

    def test_citations_une_fois_par_semaine(self):
        citants = [self.citant(10, "Hypnotherapy in irritable bowel syndrome", J(40)), self.citant(11, "Hypnosis for IBS, later", J(2), "W2"),
                   self.citant(12, "Diet and migraine", J(1))]
        http = HttpFaux(lambda p: {"results": self.OEUVRES if p["filter"].startswith("doi:") else citants})
        self.assertEqual(dossiers.suivre({}, http), 2)                 # celle d'avant le dossier est retenue sans être annoncée
        self.assertIn("cites:W1|W2,from_publication_date:" + J(80), http.appels[1]["filter"])
        self.assertEqual(dossiers.suivre({}, http), 0)
        self.assertEqual(len(http.appels), 2)                          # déjà vérifié cette semaine
        f = self.tmp / "data" / "dossiers.json"
        s = json.loads(f.read_text())
        s["citations"]["exemple-fictif"]["verifie"] = J(7)
        f.write_text(json.dumps(s))
        citants.append(self.citant(13, "Hypnosis in IBS, indexed late", J(30)))
        self.assertEqual(dossiers.suivre({}, http), 1)
        self.assertEqual(len(http.appels), 3)                          # études déjà identifiées : un seul appel
        (d,), _ = dossiers.pour_le_site([])
        self.assertEqual([(c["titre"], c["cite"]) for c in d["citations"]][-1], ("Diet and migraine", ["doi:10.9999/fictif.1"]))
        self.assertEqual({c["titre"] for c in d["citations"] if c["sujet"]}, {"Hypnosis for IBS, later", "Hypnosis in IBS, indexed late"})

    def test_openalex_en_panne_silence_et_nouvel_essai(self):
        def panne(p):
            raise OSError("HTTP 503")
        with self.assertNoLogs("veille", "WARNING"):
            self.assertEqual(dossiers.suivre({}, HttpFaux(panne)), 0)
        self.assertFalse((self.tmp / "data" / "dossiers.json").exists())
        self.assertEqual(dossiers.suivre({}, HttpFaux(lambda p: {"results": []})), 0)

    # ---- point du lundi
    LUNDI = dt.date(2030, 1, 7)

    def point(self, etat, jour=LUNDI, vus=(), arts=None):
        arts = [art(1)] if arts is None else arts
        for a in arts:
            a["ajoute_le"] = (jour - dt.timedelta(days=2)).isoformat()
        return dossiers.point_du_lundi({}, core.Base(arts), etat, jour, set(vus))

    def test_point_du_lundi(self):
        etat = {}
        self.assertIsNone(self.point(etat, self.LUNDI + dt.timedelta(days=1)))
        self.assertIsNone(self.point(etat, arts=[]))
        self.assertIsNone(self.point(etat, vus={"doi:10.1234/1"}))
        self.assertEqual(etat, {})
        m = self.point(etat)
        self.assertIn("1 article à lire", m["message"])
        self.assertEqual(m["ancre"], "#dossier=exemple-fictif")
        self.assertIsNone(self.point(etat))                                     # même lundi
        self.assertIsNone(self.point(etat, self.LUNDI + dt.timedelta(days=7)))   # déjà annoncé

    def envoyer(self, etat, maintenant, **kw):
        with mock.patch.object(notifications, "requests") as r, mock.patch.object(notifications.time, "sleep"), \
                mock.patch.dict("os.environ", {"NTFY_TOPIC": "canal-de-test", "NTFY_TOKEN": ""}), \
                mock.patch.object(pipeline, "charger", lambda: core.Base([art(1)])), \
                mock.patch.object(notifications, "_etat", lambda: etat), mock.patch.object(notifications, "_sauver_etat"), \
                mock.patch.object(notifications, "selectionner", lambda *a: []), mock.patch.object(notifications, "resume_semaine"), \
                mock.patch.object(pipeline, "collecte_du_jour_faite", lambda *a: True), mock.patch.object(notifications, "collecte_ce_matin", lambda *a: True):
            notifications.notifier({"site_url": "https://exemple.org/", "notifications": {"programmer_a": "07:30", "ignorer_deja_vus": False, **kw}},
                                   maintenant=maintenant)
            return [c.kwargs["json"] for c in r.post.call_args_list]

    def test_point_programme_une_seule_fois(self):
        tz = dt.timezone.utc
        lundi = core.aujourd_hui() + dt.timedelta(days=(7 - core.aujourd_hui().weekday()) % 7)
        nuit = dt.datetime.combine(lundi, dt.time(3, 0), tzinfo=tz)
        etat = {}
        (m,) = self.envoyer(etat, nuit)
        self.assertEqual(m["delay"], str(int(nuit.replace(hour=7, minute=30).timestamp())))      # sonne à l'heure choisie
        self.assertEqual(m["click"], "https://exemple.org/#dossier=exemple-fictif")
        self.assertEqual(self.envoyer(etat, nuit.replace(hour=4)), [])
        self.assertEqual(self.envoyer({}, nuit + dt.timedelta(days=1)), [])                        # mardi : silence


class Muet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipIf(sync_playwright is None, "Playwright non installé (tests du site sautés)")
class TestEcran(unittest.TestCase):
    """L'écran « Dossiers » dans un vrai navigateur, à la largeur d'un téléphone."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        (cls.tmp / "dossiers").mkdir()
        (cls.tmp / "data").mkdir()
        d = dict(json.loads(FACTICE.read_text(encoding="utf-8")), maj=J(50))
        (cls.tmp / "dossiers" / "f.json").write_text(json.dumps(d), encoding="utf-8")
        phrase = "Hypnotherapy did not improve adequate relief at three months compared with usual care."
        arts = [art(1, themes=["sii"], ajout=45), art(2, "Alexithymia: a survey", "Cross-sectional survey. " * 20, themes=["alexithymie"]),
                art(3, "FODMAP diet in irritable bowel syndrome", "IBS diet. Options include hypnotherapy.", themes=["sii"])]
        (cls.tmp / "data" / "dossiers.json").write_text(json.dumps({
            "avis": {d["id"]: {arts[0]["id"]: {"abstract": core.empreinte(HYPNOSE), "position": "nuance", "citation": phrase, "modele": "m"}}},
            "citations": {d["id"]: {"verifie": J(1), "citations": [{"id": "W9", "titre": "Citing hypnosis study <i>", "date": J(3), "revue": "R", "doi": "",
                                                                    "url": "https://exemple.org/w9", "cite": ["doi:10.9999/fictif.1"], "sujet": True, "vu_le": J(1)}]}}}))
        with mock.patch.object(site, "SORTIE", cls.tmp / "site"), mock.patch.object(site, "ETAT", cls.tmp / "etat.json"), \
                mock.patch.object(dossiers, "DOSSIER", cls.tmp / "dossiers"), mock.patch.object(pipeline, "DATA", cls.tmp / "data"):
            site.construire(dict(core.charger_config(EXEMPLE), audio={"actif": False}), articles=arts)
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
        self.ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, permissions=["clipboard-read", "clipboard-write"])
        self.p, self.erreurs, self.demandes = self.ctx.new_page(), [], []
        self.p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        self.p.on("request", lambda r: self.demandes.append(r.url))
        self.p.goto(self.url)
        self.p.wait_for_function("document.querySelectorAll('.carte').length === 3")

    def tearDown(self):
        self.ctx.close()
        self.assertEqual(self.erreurs, [])

    def ouvrir(self):
        self.p.locator("#dossiers-acces").click()
        self.p.locator("#dos-etudes").wait_for()

    def test_dossier_complet_a_400_px(self):
        p = self.p
        self.assertEqual(p.text_content("#dossiers-acces"), "Dossier : Exemple FICTIF · 1 nouveau")
        self.assertFalse([u for u in self.demandes if "/dossiers/" in u])          # chargé seulement à l'ouverture
        self.ouvrir()
        texte = p.inner_text("#dossier")
        for t in ("pas encore relu par un humain", "deux études <b>.", "54 % contre 39 % · RR 1,4 [0,95 ; 2,1]", "nuance ce que dit le dossier (proposé par l'IA)",
                  "Citing hypnosis study <i>", "cite Alpha 2006", "1 article qui ne fait que citer le sujet"):
            self.assertIn(t, texte)
        self.assertLessEqual(p.evaluate("(() => { const d = document.getElementById('dossier'); return d.scrollWidth - d.clientWidth; })()"), 0)
        self.assertEqual(p.locator(".dos-foret").count(), 1)                          # RR seulement : ni OR ni DMS, seuls de leur mesure
        self.assertEqual(p.locator(".dos-foret g").count(), 3)
        p.locator("[data-qui='enfants']").click()
        self.assertEqual(p.locator("#dos-etudes tbody tr").count(), 2)                 # enfants + population mixte
        self.assertEqual(p.locator(".dos-foret").count(), 0)
        p.locator(".dos-renvoi", has_text="Alpha 2006").first.click()                    # étude cachée par le filtre : retrouvée
        self.assertTrue(p.locator("tr.vise details").get_attribute("open") is not None)
        p.select_option("#dos-tri", "effectif")
        self.assertIn("Charlie 2021", p.locator("#dos-etudes tbody tr").first.inner_text())
        p.locator("[data-dos='copier']").click()
        p.wait_for_function("document.querySelector(\"[data-dos='copier']\").textContent === 'Copié ✓'")
        copie = p.evaluate("navigator.clipboard.readText()")
        self.assertIn("RÉFÉRENCES", copie)
        self.assertIn("https://doi.org/10.9999/fictif.1", copie)
        self.assertIn("PMID 99999901", copie)

    def test_carte_et_dossier_se_renvoient_l_un_a_l_autre(self):
        p = self.p
        self.ouvrir()
        p.locator("[data-carte='doi:10.1234/1']").click()                              # article ancien, dans l'archive
        p.wait_for_function("document.querySelectorAll('.carte').length === 1")
        self.assertFalse(p.locator("#dossier").is_visible())
        p.locator(".dossier-lien .lien").wait_for()
        p.locator("#retour-dossier-lien").click()
        p.locator("#dos-etudes").wait_for()
        p.go_back()                                                                    # bouton « retour » du téléphone
        p.wait_for_function("!document.getElementById('dossier').open")
        self.assertEqual(p.locator(".carte").count(), 3)
        self.assertEqual(p.text_content("#dossiers-acces"), "Dossier : Exemple FICTIF")   # vu
        p.locator(".dossier-lien .lien:visible").first.click()
        p.locator("#dos-etudes").wait_for()
        p.locator("#dossier .perso-tete button").click()
        p.wait_for_function("!location.hash")

    def test_adresse_directe_impression_et_hors_connexion(self):
        p = self.p
        p.evaluate("navigator.serviceWorker.ready.then(() => 1)")
        p.goto("about:blank")
        p.goto(self.url + "#dossier=exemple-fictif")                                    # notification du lundi
        p.locator("#dos-etudes").wait_for()
        p.evaluate("window.print = () => { window.imprime = document.getElementById('impression').innerText; }; 0")
        p.locator("[data-dos='imprimer']").click()
        imprime = p.evaluate("window.imprime")
        self.assertIn("Références", imprime)
        self.assertNotIn("Trier par", imprime)
        p.evaluate("window.dispatchEvent(new Event('afterprint'))")
        self.assertEqual(p.locator("#impression").count(), 0)
        self.ctx.set_offline(True)
        p.goto("about:blank")
        p.goto(self.url + "#dossier=exemple-fictif")
        p.locator("#dos-etudes").wait_for()


if __name__ == "__main__":
    unittest.main()
