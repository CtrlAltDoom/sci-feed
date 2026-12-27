"""Réunion de la veille d'origine et du moteur : une veille neuve démarre à vide et enregistre sa première
base ; une veille d'avant le coffre privé (gists, clé ghp_) continue sans rien changer."""
import functools
import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import yaml

import test_hors_ligne as th     # faux GitHub (gists, coffre)
from veille import audio, core, favoris_secours, gouts, notifications, pipeline, selection, site, stockage

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

RACINE = Path(__file__).resolve().parent.parent
EXEMPLE = RACINE / "tests" / "config_exemple.yaml"
SANS_SECRET = {"DONNEES_TOKEN": "", "COFFRE": "", "SYNC_GIST_ID": "", "GIST_TOKEN": "", "GITHUB_REPOSITORY_OWNER": "moi"}


def art(i, jour):
    return dict(core.nouvel_article(titre=f"Étude numéro {i}", url=f"https://exemple.org/{i}", doi=f"10.1/{i}"),
                id=f"doi:10.1/{i}", ajoute_le=jour)


@unittest.skipIf(os.name == "nt" or not shutil.which("bash"), "bash absent")
class TestDemarrage(unittest.TestCase):
    """demarrer.yml puis première collecte, dans un dépôt neuf : copie du modèle, ou d'une veille déjà pleine."""
    def lancer(self, *cmd, ou, **env):
        r = subprocess.run(cmd, cwd=ou, capture_output=True, text=True, env=dict(
            os.environ, ATTENTE="0", GIT_CONFIG_GLOBAL="/dev/null", RUNNER_TEMP=str(self.tmp / "rt"), **env))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def test_depot_neuf(self):
        etapes = yaml.safe_load((RACINE / ".github/workflows/demarrer.yml").read_text(encoding="utf-8"))["jobs"]["demarrer"]["steps"]
        vider = next(e["run"] for e in etapes if e.get("name", "").startswith("Repartir à vide"))
        git = ("git", "-c", "user.name=t", "-c", "user.email=t@example.org")
        for deja_pleine in (False, True):
            with self.subTest(deja_pleine=deja_pleine):
                self.tmp = Path(tempfile.mkdtemp())
                self.addCleanup(shutil.rmtree, self.tmp)
                d = self.tmp / "depart"
                for x in ("veille", ".github", "modele"):
                    shutil.copytree(RACINE / x, d / x, ignore=shutil.ignore_patterns("__pycache__"))
                shutil.copy(RACINE / ".gitattributes", d)
                shutil.copy(EXEMPLE, d / "config.yaml")
                (d / "data").mkdir()
                (d / "data/.gitkeep").write_text("")
                (d / "data/revues.json").write_text("{}")
                if deja_pleine:
                    stockage.sauvegarder(core.Base([art(1, "2026-01-02"), art(2, "2026-02-02")]), d / "data/articles.json")
                    (d / "data/etat.json").write_text('{"derniere_collecte": "2026-02-02"}')
                for c in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-q", "-m", "départ")):
                    self.lancer(*git, *c, ou=d)
                self.lancer("git", "clone", "-q", "--bare", "depart", "origine.git", ou=self.tmp)
                origine = f"file://{self.tmp / 'origine.git'}"
                self.lancer("git", "clone", "-q", origine, "a", ou=self.tmp)
                self.lancer("bash", "-e", "-c", vider, ou=self.tmp / "a", GITHUB_REPOSITORY_OWNER="moi")
                self.lancer("git", "clone", "-q", origine, "b", ou=self.tmp)
                self.assertEqual(sorted(p.name for p in (self.tmp / "b/data").iterdir()), [".gitkeep", "revues.json"])
                cfg = core.charger_config(self.tmp / "b/config.yaml")
                self.assertEqual((cfg["proprietaire"], cfg["themes"]), ("moi", []))
                # collecte sans aucun thème encore : base vide, rien à enregistrer, rien ne casse
                f = {c: self.tmp / c / "data/articles.json" for c in "ab"}
                self.assertEqual(stockage.charger(f["b"]).articles, [])
                stockage.sauvegarder(stockage.charger(f["b"]), f["b"])
                self.assertIn("rien de nouveau", self.lancer("bash", ".github/pousser-data.sh", "vide", ou=self.tmp / "b"))
                # deux premières bases en même temps (collecte et notifications) : réunies
                for c, i in (("a", 10), ("b", 11)):
                    self.lancer("git", "pull", "-q", ou=self.tmp / c)
                for c, i in (("a", 10), ("b", 11)):
                    stockage.sauvegarder(core.Base([art(i, "2026-05-01")]), f[c])
                    self.lancer("bash", ".github/pousser-data.sh", "première base", ou=self.tmp / c)
                self.lancer("git", "clone", "-q", origine, "c", ou=self.tmp)
                self.assertEqual({a["id"] for a in stockage.charger(self.tmp / "c/data/articles.json").articles},
                                 {"doi:10.1/10", "doi:10.1/11"})


class TestAnciensGists(unittest.TestCase):
    """SYNC_GIST_ID et GIST_TOKEN seuls (secrets d'avant le coffre) : lus et écrits comme avant."""
    ETAT = {"favoris": {"a1": 1, "a2": 0}, "lus": {"a3": 1}, "masques": {}, "sujets": {"m_x": '{"nom":"X","mots":["xyz"]}'}}

    def test_sans_coffre(self):
        gh = th.FauxGitHub()
        gh.synchro = self.ETAT
        with mock.patch.dict("os.environ", dict(SANS_SECRET, SYNC_GIST_ID="abc", GIST_TOKEN="j")), \
                mock.patch.object(core.requests, "get", gh.get), mock.patch.object(core.requests, "patch", gh.patch), \
                mock.patch.object(core.requests, "post", gh.post), \
                mock.patch.object(core.requests, "put", side_effect=AssertionError("coffre écrit sans DONNEES_TOKEN")):
            self.assertEqual(notifications.etat_appli(), self.ETAT)
            self.assertEqual(notifications.deja_vus_dans_l_appli(), {"a1", "a3"})
            base = core.Base([dict(art(i, "2026-01-01"), id=f"a{i}") for i in range(4)])
            self.assertEqual([a["id"] for a in pipeline.purger(base, "2026-06-01").articles], ["a1"])
            self.assertEqual(favoris_secours.lire()[0]["ou"], "gist")
            self.assertEqual(list(favoris_secours.lire()[1]), ["a1"])
        with mock.patch.dict("os.environ", SANS_SECRET):
            self.assertFalse(notifications.etat_configure())

    def test_gouts_lus_dans_le_coffre(self):
        """Tri du matin qui apprend (option coupée par défaut) : même résultat par le coffre et par le gist."""
        cfg = core.charger_config(EXEMPLE)
        cfg["interet"]["apprentissage_matin"] = True
        arts = [dict(art(i, "2026-01-01"), id=f"a{i}", titre=("Hypnotherapy" if i % 2 else "Probiotics") + f" trial {'xyz'[i % 3] * 5}")
                for i in range(40)]
        etat = {"favoris": {f"a{i}": 1 for i in range(1, 40, 2)}, "masques": {f"a{i}": 1 for i in range(0, 40, 2)}}
        gh = th.FauxGitHub()
        gh.synchro = etat
        cf = th.FauxCoffre(gh)
        vus = []
        for env in ({"SYNC_GIST_ID": "abc"}, {"DONNEES_TOKEN": "t"}):
            if "DONNEES_TOKEN" in env:
                cf.fichiers["veille-synchro.json"] = (json.dumps(etat), "s1")
            with mock.patch.dict("os.environ", dict(SANS_SECRET, **env)), mock.patch.object(core.requests, "get", cf.get):
                vus.append(selection.gouts_du_lecteur(cfg, core.Base(arts)))
        self.assertGreater(vus[0]["confiance"], 0)
        self.assertEqual(vus[0], vus[1])
        self.assertGreater(gouts.ajustement(vus[1], ["m:hypnotherapy"]), 0)


class Silencieux(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@unittest.skipIf(sync_playwright is None, "Playwright non installé")
class TestAppliAncienGist(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        cfg = core.charger_config(EXEMPLE)
        cfg["site"]["ancien_gist"] = True
        jour = core.aujourd_hui().isoformat()
        with mock.patch.object(site, "SORTIE", self.tmp / "sci-feed"), mock.patch.object(site, "ETAT", self.tmp / "etat.json"), \
                mock.patch.object(audio, "DOSSIER", self.tmp / "audio"):
            site.construire(cfg, articles=[dict(art(i, jour), themes=["sii"]) for i in range(3)])
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Silencieux, directory=str(self.tmp)))
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.url = f"http://127.0.0.1:{s.server_address[1]}/sci-feed/"
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        nav = pw.chromium.launch(executable_path=os.environ.get("PW_CHROMIUM") or None)
        self.addCleanup(nav.close)
        self.ctx = nav.new_context(service_workers="block")

    def test_la_synchronisation_par_gist_continue(self):
        gist, envois, erreurs = {"favoris": {"doi:10.1/2": 1}, "horo": {"favoris|doi:10.1/2": 5}}, [], []

        def api(route):
            r = route.request
            assert "/repos/" not in r.url, "le coffre ne doit pas être touché"
            if r.method == "PATCH":
                envois.append(json.loads(json.loads(r.post_data)["files"]["veille-synchro.json"]["content"]))
            corps = {"id": "abc", "files": {"veille-synchro.json": {"content": json.dumps(gist)}}}
            route.fulfill(status=200, content_type="application/json", body=json.dumps([corps] if "/gists?" in r.url else corps))
        self.ctx.route("https://api.github.com/**", api)
        p = self.ctx.new_page()
        p.on("pageerror", lambda e: erreurs.append(str(e)))
        p.goto(self.url)
        p.wait_for_selector(".carte")
        ancien = {"lus": {"doi:10.1/0": 1}, "favoris": {"doi:10.1/1": 1}, "masques": {}, "alias": {"t:sii": "Côlon"},
                  "sujets": {"m_x": '{"nom":"Mon sujet","mots":["étude"],"titre":false}'},
                  "horo": {"lus|doi:10.1/0": 1, "favoris|doi:10.1/1": 1, "alias|t:sii": 1, "sujets|m_x": 1}}
        p.evaluate("([e, s]) => { localStorage.setItem('veille-etat-v1', e); localStorage.setItem('veille-sync-v1', s); }",
                   [json.dumps(ancien), json.dumps({"jeton": "ghp_ancienne", "gist": "abc"})])
        with p.expect_request(lambda r: r.method == "PATCH"):
            p.reload()
        p.wait_for_function("(JSON.parse(localStorage.getItem('veille-sync-v1')) || {}).derniere")
        garde = p.evaluate("JSON.parse(localStorage.getItem('veille-etat-v1'))")
        self.assertEqual(sorted(garde["favoris"]), ["doi:10.1/1", "doi:10.1/2"])       # local + gist
        for k in ("lus", "alias", "sujets"):
            self.assertEqual(garde[k], ancien[k])
        self.assertEqual(sorted(envois[-1]["favoris"]), ["doi:10.1/1", "doi:10.1/2"])
        self.assertFalse(p.locator("#accueil").evaluate("d => d.open"))
        p.click("#perso-ouvrir")
        p.click("#sec-sync > summary")
        self.assertTrue(p.locator("#sync-ancien").is_hidden())                         # pas de relance vers le coffre
        self.assertIn("continue de marcher", p.inner_text("#sync-gist"))
        # déconnexion puis nouvelle clé « gist » : acceptée comme avant
        p.click("#sync-deconnecter")
        p.fill("#sync-jeton", "ghp_" + "a" * 36)
        p.click("#sync-connecter")
        p.wait_for_function("/Ancien gist · synchronisé/.test(document.getElementById('sync-statut').textContent)")
        cfg = p.evaluate("JSON.parse(localStorage.getItem('veille-sync-v1'))")
        self.assertEqual((cfg["gist"], cfg.get("mode")), ("abc", None))
        self.assertEqual(erreurs, [])


if __name__ == "__main__":
    unittest.main()
