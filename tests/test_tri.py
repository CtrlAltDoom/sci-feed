"""Tri qui apprend (veille/gouts.py, bloc « goûts » de web/app.js, choix du matin) :
    python -m unittest tests.test_tri
Python et JavaScript donnent les mêmes résultats, prudence, coupure, rien d'écrit ni journalisé."""
import datetime as dt
import functools
import http.server
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from veille import audio, core, gouts, notifications, pipeline, selection, site
EXEMPLE = Path(__file__).resolve().parent / "config_exemple.yaml"   # thèmes d'exemple (le config.yaml du moteur est vide)

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

APP = Path(__file__).parent.parent / "web" / "app.js"
MOTS = ("hypnosis children pain brains sleep Émotions microbiota women schools trial patients self-compassion virtual "
        "reality anxiety œsophage status 2026 bowel").split()


def articles(n=200, graine=1):
    r = random.Random(graine)
    return [{"id": f"doi:{i}", "titre": " ".join(r.sample(MOTS, 5)), "themes": r.sample(["sii", "hypnose", "m_perso"], 1),
             "etiquettes": r.sample(["tcc", "corps", "stigma"], 1), "revue": r.choice(["Gut", "Pain & Médecine", ""]),
             "fiche": {"type_etude": r.choice(["essai randomisé", "autre", "cohorte"])},
             "ajoute_le": f"2026-01-{1 + i % 28:02d}"} for i in range(n)]


def etat_net(arts, n=30, reglages=None):
    """Aime ce qui parle d'hypnose dans le titre, écarte le reste."""
    oui = [a["id"] for a in arts if "hypnosis" in a["titre"]][:n]
    non = [a["id"] for a in arts if "hypnosis" not in a["titre"]][:n]
    return {"favoris": dict.fromkeys(oui, 1), "masques": dict.fromkeys(non, 1), "lus": {a["id"]: 1 for a in arts},
            "reglages": reglages or {}}


def apprendre(arts, etat):
    return gouts.depuis_etat(arts, etat, lambda a: a["etiquettes"])


class TestGouts(unittest.TestCase):
    def test_apprend_et_reste_plafonne(self):
        arts = articles()
        g = apprendre(arts, etat_net(arts))
        self.assertGreater(g["confiance"], 0.5)
        pts = {a["id"]: gouts.ajustement(g, gouts.traits(a, a["etiquettes"])) for a in arts}
        self.assertTrue(all(abs(v) <= gouts.PLAFOND for v in pts.values()))
        moy = lambda oui: [v for a in arts for v in [pts[a["id"]]] if ("hypnosis" in a["titre"]) == oui]
        self.assertGreater(sum(moy(True)) / len(moy(True)), sum(moy(False)) / len(moy(False)) + 0.5)

    def test_seuils_et_coupure(self):
        arts = articles()
        self.assertIsNone(apprendre(arts, etat_net(arts, 9)))
        self.assertIsNotNone(apprendre(arts, etat_net(arts, 10)))
        self.assertIsNone(apprendre(arts, etat_net(arts, reglages={"gouts": "non"})))
        self.assertIsNone(apprendre(arts, None))
        self.assertIsNone(apprendre(arts, {"lus": {a["id"]: 1 for a in arts}}))      # « lu » ne compte pas

    def test_choix_au_hasard_presque_toujours_sans_effet(self):
        actifs = 0
        for graine in range(20):
            arts = articles(graine=graine)
            r = random.Random(graine)
            tires = r.sample(arts, 60)
            etat = {"favoris": {a["id"]: 1 for a in tires[:30]}, "masques": {a["id"]: 1 for a in tires[30:]}}
            actifs += apprendre(arts, etat)["confiance"] > 0
        self.assertLessEqual(actifs, 3)

    @unittest.skipUnless(shutil.which("node"), "node absent")
    def test_memes_resultats_en_javascript(self):
        bloc = re.search(r"/\* <gouts> \*/(.*?)/\* </gouts> \*/", APP.read_text(encoding="utf-8"), re.S)[1]
        cas = [(a, etat_net(a, n)) for a, n in ((articles(), 30), (articles(graine=2), 12), (articles(900, 3), 350), (articles(), 5))]
        # des textes biscornus : accents, majuscules hors latin, apostrophes, champs absents
        cas[0][0][0].update(titre="L’Éveil İstanbul K-pain’s ﬁbro ΑΒΓ — analyses", revue=None, fiche=None)
        script = bloc + """
          const cas = JSON.parse(require("fs").readFileSync(0, "utf8"));
          console.log(JSON.stringify(cas.map(([arts, e]) => {
            const m = calculGouts.apprendre(arts, e.favoris, e.masques);
            return [m.confiance, arts.map((a) => calculGouts.traits(a)), arts.map((a) => calculGouts.ajustement(m, calculGouts.traits(a)))];
          })));"""
        r = subprocess.run(["node", "-e", script], input=json.dumps(cas), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        for (arts, etat), (confiance, traits, pts) in zip(cas, json.loads(r.stdout)):
            g = apprendre(arts, etat)
            self.assertAlmostEqual(confiance, g["confiance"] if g else 0, places=9)
            for a, t, p in zip(arts, traits, pts):
                self.assertEqual(t, gouts.traits(a, a["etiquettes"]))
                self.assertAlmostEqual(p, gouts.ajustement(g, t), places=9)


class TestMatin(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cfg = core.charger_config(EXEMPLE)
        self.cfg["interet"]["apprentissage_matin"] = True
        self.cfg["notifications"]["score_min"] = -9
        self.lire = mock.Mock()
        for p in (mock.patch.object(pipeline, "DATA", self.tmp), mock.patch.object(notifications, "etat_appli", self.lire),
                  mock.patch.dict("os.environ", {"SYNC_GIST_ID": "faux"})):
            p.start()
            self.addCleanup(p.stop)
        jour, vieux = core.aujourd_hui().isoformat(), (core.aujourd_hui() - dt.timedelta(days=60)).isoformat()
        sujets = ["Hypnotherapy", "Mindfulness", "Exercise", "Yoga", "Dietary counselling", "Biofeedback", "Acupuncture", "Probiotics"]
        lieux = ["Norway", "Chile", "Japan", "Kenya"]
        self.passe = [self.art(f"v{i}{s}", f"{s} for irritable bowel syndrome {lieux[i]} {'ab' * (i + 2)}", vieux)
                      for s in sujets for i in range(4)] + \
                     [self.art(f"w{i}", f"Hypnotherapy irritable bowel syndrome {'cd' * (i + 2)}", vieux) for i in range(12)]
        self.frais = [self.art(f"n{i}{s}", f"{s} for irritable bowel syndrome " + " ".join(c * 4 + s.lower()[::-1] for c in "pq"[i] + ("xyz" if i else "tuv")), jour)
                      for s in sujets for i in range(2)]
        aime = lambda a: "Hypno" in a["titre"]
        self.etat = {"favoris": {a["id"]: 1 for a in self.passe if aime(a)}, "masques": {a["id"]: 1 for a in self.passe if not aime(a)}}
        self.lire.return_value = self.etat

    @staticmethod
    def art(i, titre, jour):
        return {"id": i, "titre": titre, "themes": ["sii"], "ajoute_le": jour, "date": jour, "revue": "Gut", "resume": "",
                "fiche": {"verdict": "v", "pertinence": 4, "type_etude": "cohorte", "modele": "x"}}

    def choisir(self):
        self.base = core.Base(self.passe + self.frais)
        return [a["titre"] for a, _, _ in selection.choisir(self.cfg, self.base, set())]

    def test_coupe_par_defaut(self):
        self.assertFalse(core.charger_config(EXEMPLE)["interet"]["apprentissage_matin"])   # la liste du matin est publique
        del self.cfg["interet"]["apprentissage_matin"]
        self.choisir()
        self.lire.assert_not_called()

    def test_ajuste_garde_une_place_et_n_ecrit_rien(self):
        with self.assertNoLogs(level="DEBUG"):
            avec = self.choisir()
        self.assertEqual(sum("Hypno" in t for t in avec[:2]), 2, avec)
        self.assertEqual(len(avec), 5)
        self.assertNotIn("Hypno", avec[4])                                   # la 5e place reste hors habitudes
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.assertEqual({k for a in self.base.articles for k in a},         # rien d'ajouté aux articles, qui sont publiés
                         {"id", "titre", "themes", "ajoute_le", "date", "revue", "resume", "fiche"})

    def test_etat_abime_ou_coupe(self):
        self.cfg["interet"]["apprentissage_matin"] = False
        sans = self.choisir()
        self.cfg["interet"]["apprentissage_matin"] = True
        for etat in (None, {"favoris": 3, "masques": []}, dict(self.etat, reglages={"gouts": "non"})):
            self.lire.return_value = etat
            self.assertEqual(self.choisir(), sans)


class Silencieux(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipIf(sync_playwright is None, "Playwright non installé")
class TestAppli(unittest.TestCase):
    """Même liste, dans l'appli : ordre, explication, coupure, rien d'enregistré."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        jour = core.aujourd_hui()
        self.arts = articles()
        for i, a in enumerate(self.arts):         # une partie dans l'archive, chargée après coup
            a.pop("etiquettes")
            a.update(ajoute_le=(jour - dt.timedelta(days=5 if i % 2 else 45)).isoformat(), date="", url="https://exemple.org", resume="")
            a["themes"] = ["sii"]
        with mock.patch.object(site, "SORTIE", self.tmp / "site"), mock.patch.object(site, "ETAT", self.tmp / "etat.json"), \
                mock.patch.object(audio, "DOSSIER", self.tmp / "audio"):
            site.construire(core.charger_config(EXEMPLE), articles=self.arts)
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Silencieux, directory=str(self.tmp / "site")))
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (s.shutdown(), s.server_close()))
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        chemin = os.environ.get("PW_CHROMIUM")
        nav = pw.chromium.launch(**({"executable_path": chemin} if chemin else {}))
        self.addCleanup(nav.close)
        self.nav = nav
        self.page = nav.new_page(viewport={"width": 400, "height": 850})
        self.erreurs, self.envois = [], []
        self.page.on("pageerror", lambda e: self.erreurs.append(str(e)))
        self.page.on("request", lambda r: self.envois.append(r.url) if r.method != "GET" else None)
        self.url = f"http://127.0.0.1:{s.server_address[1]}/"

    def ouvrir(self, etat):
        self.page.goto(self.url + "favicon-64.png")      # hors de l'appli : elle réécrirait son propre état par-dessus
        self.page.evaluate("e => localStorage.setItem('veille-etat-v1', JSON.stringify({...e, triV: 2}))", etat)
        self.page.goto(self.url)
        self.page.wait_for_function("document.querySelector('#compteur').textContent.match(/^\\d+/)[0] > 120")

    def hypnose_en_tete(self):
        return sum("hypnosis" in t for t in self.page.locator(".carte .titre-btn").all_text_contents()[:20])

    def test_appli(self):
        p, etat = self.page, dict(etat_net(self.arts), vue="nonlus")
        etat["lus"] = dict(etat["favoris"])        # on regarde ce qui n'a pas encore été vu
        self.ouvrir(etat)
        avec = self.hypnose_en_tete()
        restants = [a for i, a in enumerate(self.arts) if i % 2 and "hypnosis" in a["titre"] and a["id"] not in etat["favoris"]]
        self.assertEqual(avec, min(20, len(restants)))        # tous les récents non vus ; l'ancienneté garde le dernier mot
        carte = p.locator(".carte", has_text="hypnosis").first
        carte.locator(".titre-btn").click()
        self.assertRegex(carte.locator(".gouts-raison").inner_text(), "remonte, car proche de tes favoris : « hypnosis »")
        self.assertNotIn("poids", p.evaluate("JSON.stringify(localStorage)"))
        p.click("#perso-ouvrir")
        p.click("#sec-gouts summary")
        self.assertIn("Actif, d'après 30 favoris et 30", p.inner_text("#gouts-etat"))
        p.uncheck("#gouts-actif")
        self.assertIn("Coupé", p.inner_text("#gouts-etat"))
        self.assertLess(self.hypnose_en_tete(), avec)
        self.assertEqual(p.locator(".gouts-raison").count(), 0)
        self.assertEqual(p.evaluate("JSON.parse(localStorage['veille-etat-v1']).reglages.gouts"), "non")
        self.ouvrir(etat_net(self.arts, 5))        # trop peu d'exemples
        self.assertEqual(p.locator(".gouts-raison").count(), 0)
        p.click("#perso-ouvrir")
        self.assertIn("5 favoris et 5", p.text_content("#gouts-etat"))
        self.assertEqual((self.erreurs, self.envois), ([], []))

    def test_archive_tardive_ne_deplace_pas_la_lecture(self):
        """La lecture a commencé quand l'archive et les goûts arrivent : la carte à l'écran ne bouge pas."""
        ctx, attente = self.nav.new_context(viewport={"width": 400, "height": 850}, service_workers="block"), []
        p = ctx.new_page()                                     # sans service worker : ses requêtes échappent à route()
        p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        p.goto(self.url)
        p.wait_for_selector(".carte")
        p.evaluate("e => localStorage.setItem('veille-etat-v1', JSON.stringify({...e, triV: 2}))", etat_net(self.arts))
        p.route("**/archive.json", lambda r: attente.append(r))
        p.reload()
        p.wait_for_selector(".carte")
        p.evaluate("document.querySelectorAll('.carte')[12].scrollIntoView()")
        ordre = "[...document.querySelectorAll('.carte')].map((c) => c.dataset.id)"
        haut = "(id) => Math.round(document.querySelector(`[data-id='${id}']`).getBoundingClientRect().top)"
        avant = p.evaluate(ordre)
        y = p.evaluate(haut, avant[12])
        for _ in range(100):
            if attente:
                break
            p.wait_for_timeout(100)
        attente[0].continue_()
        p.wait_for_function("document.querySelector('#compteur').textContent.match(/^\\d+/)[0] > 120")
        apres = p.evaluate(ordre)
        self.assertEqual(apres[:13], avant[:13])
        self.assertNotEqual(apres, avant)                      # la suite, elle, suit les goûts
        self.assertEqual(p.evaluate(haut, avant[12]), y)
        p.evaluate("scrollTo(0, 0)")
        for tri in ("recent", "pourmoi"):                      # nouveau tri demandé : plus rien de figé
            p.evaluate("(v) => { const s = document.getElementById('f-tri'); s.value = v; s.dispatchEvent(new Event('change')); }", tri)
        self.assertNotEqual(p.evaluate(ordre)[:13], avant[:13])
        self.assertEqual(self.erreurs, [])

    def test_reglages_venus_d_un_autre_appareil(self):
        """Nouvel appareil : les favoris importés servent aussitôt ; coupé ailleurs : l'effet cesse vraiment ici."""
        p = self.page
        self.ouvrir({})
        sans = p.locator(".carte").evaluate_all("(x) => x.map((c) => c.dataset.id)")
        def importer(reglages, date):
            e = etat_net(self.arts, reglages=reglages)
            horo = {f"{c}|{i}": 1 for c in ("favoris", "masques") for i in e[c]} | {"reglages|gouts": date}
            p.set_input_files("#perso-import", {"name": "s.json", "mimeType": "application/json",
                              "buffer": json.dumps(dict(e, format="veille-etat", lus={}, horo=horo)).encode()})
        p.click("#perso-ouvrir")
        importer({}, 1)
        p.wait_for_function("document.getElementById('gouts-resume').textContent === 'actif'")
        avec = p.locator(".carte").evaluate_all("(x) => x.map((c) => c.dataset.id)")
        self.assertGreater(p.locator(".gouts-raison").count(), 0)
        importer({"gouts": "non"}, 2)
        p.wait_for_function("document.getElementById('gouts-resume').textContent === 'coupé'")
        self.assertEqual(p.locator(".gouts-raison").count(), 0)
        self.assertNotEqual(p.locator(".carte").evaluate_all("(x) => x.map((c) => c.dataset.id)"), avec)
        self.assertNotEqual(avec, sans)
        self.assertEqual((self.erreurs, self.envois), ([], []))


if __name__ == "__main__":
    unittest.main()
