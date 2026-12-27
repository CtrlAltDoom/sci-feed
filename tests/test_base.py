"""Base d'articles découpée par mois (veille/stockage.py) et enregistrements simultanés (.github/pousser-data.sh)."""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from veille import core, pipeline, recherche, stockage
EXEMPLE = Path(__file__).resolve().parent / "config_exemple.yaml"   # thèmes d'exemple (le config.yaml du moteur est vide)

RACINE = Path(__file__).resolve().parent.parent


def art(n, jour, **k):
    a = core.nouvel_article(titre=f"Interoception trial number {n} in adults", doi=f"10.1/{n}", resume=f"Abstract {n}. " * 20,
                            date=jour)
    a.update(id=f"doi:10.1/{n}", ajoute_le=jour, **k)
    return a


def exemples():
    return [art(1, "2026-03-02", fiche={"verdict": "v1"}), art(2, "2026-03-20"), art(3, "2026-04-01"), art(4, "2026-04-30"),
            art(5, "")]


par_id = lambda base: {a["id"]: a for a in base.articles}


class TestStockage(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.f = self.tmp / "articles.json"
        self.d = self.tmp / "articles"

    def ancien(self, arts):
        self.f.write_text(json.dumps(arts, ensure_ascii=False, indent=0), encoding="utf-8")

    def noms(self):
        return sorted(p.name for p in self.d.iterdir())

    def test_migration_puis_seuls_les_mois_modifies(self):
        self.ancien(exemples())
        avant = par_id(stockage.charger(self.f))
        stockage.sauvegarder(stockage.charger(self.f), self.f)
        self.assertFalse(self.f.exists())
        self.assertEqual(self.noms(), ["2026-03.json", "2026-04.json", "sans-date.json"])
        base = stockage.charger(self.f)
        self.assertEqual(par_id(base), avant)
        self.assertEqual([a["id"][-1] for a in base.articles], ["4", "3", "2", "1", "5"])     # même ordre qu'avant
        etat = lambda: {p.name: p.stat().st_mtime_ns for p in self.d.iterdir()}
        t = etat()
        stockage.sauvegarder(base, self.f)
        self.assertEqual(etat(), t)                                                           # rien de changé : rien d'écrit
        base.ajouter(art(6, "2026-04-30"))
        stockage.sauvegarder(base, self.f)
        self.assertEqual({k for k, v in etat().items() if v != t[k]}, {"2026-04.json"})
        stockage.sauvegarder(core.Base([a for a in base.articles if a["ajoute_le"] >= "2026-04"]), self.f)   # purge
        self.assertEqual(self.noms(), ["2026-04.json"])

    def test_mois_trop_gros(self):
        arts = [art(n, f"2026-05-{n:02d}") for n in range(1, 29)]
        with mock.patch.object(stockage, "TAILLE_MAX", 7_000):
            stockage.sauvegarder(core.Base(arts), self.f)
            noms = self.noms()
            self.assertGreater(len(noms), 2)
            self.assertTrue({"2026-05.json", "2026-05-02.json"} <= set(noms))
            self.assertTrue(all(p.stat().st_size <= 7_000 for p in self.d.iterdir()))
            base = stockage.charger(self.f)
            self.assertEqual([a["ajoute_le"] for a in base.articles], [f"2026-05-{n:02d}" for n in range(28, 0, -1)])
            premier = (self.d / "2026-05.json").stat().st_mtime_ns
            base.ajouter(art(99, "2026-05-31"))
            stockage.sauvegarder(base, self.f)
            self.assertEqual((self.d / "2026-05.json").stat().st_mtime_ns, premier)
        stockage.sauvegarder(stockage.charger(self.f), self.f)                                # réuni sans perte
        self.assertEqual(self.noms(), ["2026-05.json"])
        self.assertEqual(len(stockage.charger(self.f).articles), 29)

    def test_coupure_a_chaque_operation(self):
        """Coupure avant chaque écriture, renommage ou effacement : l'ancienne base ou la nouvelle, jamais moins."""
        class Coupure(BaseException):
            pass
        nouvelle = [a for a in exemples() if a["id"][-1] != "5"] + [art(7, "2026-05-01"), art(8, "2026-03-05")]
        nouvelle[1]["fiche"] = {"verdict": "neuve"}
        vus = set()
        for depart in ("ancien", "nouveau"):
            for n in range(100):
                shutil.rmtree(self.d, ignore_errors=True)
                self.f.unlink(missing_ok=True)
                self.ancien(exemples())
                if depart == "nouveau":
                    stockage.sauvegarder(stockage.charger(self.f), self.f)
                reste = [n]

                def compter(vraie):
                    def f(*a, **k):
                        if reste[0] == 0:
                            raise Coupure()
                        reste[0] -= 1
                        return vraie(*a, **k)
                    return f
                fini = False
                with mock.patch.object(stockage.os, "replace", compter(os.replace)), \
                     mock.patch.object(stockage.os, "fsync", compter(os.fsync)), \
                     mock.patch.object(Path, "unlink", compter(Path.unlink)):
                    try:
                        stockage.sauvegarder(core.Base(copy.deepcopy(nouvelle)), self.f)
                        fini = True
                    except Coupure:
                        pass
                lus = par_id(stockage.charger(self.f))
                attendus = [par_id(core.Base(copy.deepcopy(x))) for x in (exemples(), nouvelle)]
                self.assertIn(lus, attendus, (depart, n))
                vus.add((depart, attendus.index(lus)))
                stockage.sauvegarder(core.Base(copy.deepcopy(nouvelle)), self.f)              # et tout repart normalement
                self.assertEqual(par_id(stockage.charger(self.f)), attendus[1])
                self.assertFalse([x for x in self.noms() if not stockage._NOM.fullmatch(x)])
                if fini:
                    break
            self.assertTrue(fini)
        self.assertEqual(len(vus), 4)                                                         # coupures des deux côtés du journal

    def test_deux_formats_presents(self):
        """Un workflow parti avec l'ancien code a remis articles.json : ses ajouts et ses fiches comptent."""
        mensuels = exemples()
        mensuels[2].update(fiche={"verdict": "avant", "titre_court": "T"}, cle_inconnue="x")
        stockage.sauvegarder(core.Base(mensuels), self.f)
        vieux = exemples()[1:] + [art(9, "2026-04-30")]
        vieux[0]["fiche"] = {"verdict": "v2"}
        vieux[1].update(fiche={"verdict": "refaite"})
        self.ancien(vieux)
        for _ in range(2):
            lus = par_id(stockage.charger(self.f))
            self.assertEqual(set(lus), {f"doi:10.1/{n}" for n in (1, 2, 3, 4, 5, 9)})
            self.assertEqual((lus["doi:10.1/1"]["fiche"], lus["doi:10.1/2"]["fiche"]), ({"verdict": "v1"}, {"verdict": "v2"}))
            self.assertEqual((lus["doi:10.1/3"]["cle_inconnue"], lus["doi:10.1/3"]["fiche"]), ("x", {"verdict": "refaite", "titre_court": "T"}))
            stockage.sauvegarder(stockage.charger(self.f), self.f)
            self.assertFalse(self.f.exists())

    def test_fichier_corrompu(self):
        stockage.sauvegarder(core.Base(exemples()), self.f)
        bon = (self.d / "2026-03.json").read_bytes()
        for mauvais in (bon[:200], b"", b"{}", b"<<<<<<< HEAD\n" + bon, b"\xff" + bon):
            (self.d / "2026-03.json").write_bytes(mauvais)
            with self.assertRaisesRegex(stockage.BaseIllisible, "2026-03.json"):
                stockage.charger(self.f)
            for base in (core.Base([art(3, "2026-04-01")]), core.Base([art(8, "2026-03-05")])):   # ni effacé, ni écrasé
                with self.assertRaises(stockage.BaseIllisible):
                    stockage.sauvegarder(base, self.f)
            self.assertEqual((self.d / "2026-03.json").read_bytes(), mauvais)
            self.assertEqual(len(json.loads((self.d / "2026-04.json").read_text("utf-8"))), 2)
        with mock.patch.object(pipeline, "FICHIER", self.f), mock.patch.object(pipeline, "ETAT", self.tmp / "etat.json"), \
             mock.patch.object(pipeline, "DATA", self.tmp), self.assertRaises(stockage.BaseIllisible):
            pipeline.collecter(core.charger_config(EXEMPLE))                                         # avant toute requête

    def test_reunion_de_deux_versions_d_un_article(self):
        a, b = art(1, "2026-03-02", fiche={"verdict": "complète"}), art(1, "2026-03-02", fiche={"titre_court": "T", "conclusion_simple": "C"})
        for x, y in ((a, b), (b, a)):
            u = stockage.unir([copy.deepcopy(x)], [copy.deepcopy(y)]).articles
            self.assertEqual([z["fiche"] for z in u], [{"verdict": "complète", "titre_court": "T", "conclusion_simple": "C"}])
        c = art(1, "2026-03-02", fiche={"verdict": "autre", "a_verifier": ["77"]})
        self.assertEqual(stockage.unir([copy.deepcopy(a)], [c]).articles[0]["fiche"], {"verdict": "complète"})   # pas de mélange

    def test_reunion_garde_la_fiche_refaite(self):
        """Toutes les fiches récentes portent l'empreinte de leur abstract : ce n'est pas un signe de fiche périmée."""
        a = art(1, "2026-03-02")
        refaite = dict(a, fiche={"verdict": "refaite", "refaite": True, "abstract": core.empreinte(a["resume"]), "integral": {"points": [1]}})
        ancienne = dict(a, fiche={"verdict": "ancienne"})
        perimee = dict(a, fiche={"verdict": "périmée", "abstract": "00000000"})
        for x, y, attendu in ((refaite, ancienne, "refaite"), (refaite, perimee, "refaite"), (perimee, refaite, "refaite"),
                              (perimee, ancienne, "ancienne")):
            u = stockage.unir([copy.deepcopy(x)], [copy.deepcopy(y)]).articles[0]
            self.assertEqual(u["fiche"]["verdict"], attendu)
            self.assertEqual("integral" in u["fiche"], attendu == "refaite")

    def test_reunion_article_publie_pas_de_retour_en_preprint(self):
        publie = art(1, "2026-03-02", revue="Gut", sources=["pubmed"], types=["Journal Article"])
        avant = art(1, "2026-03-02", revue="medRxiv", sources=["europepmc"], types=["preprint"], preprint=True)
        for x, y in ((publie, avant), (avant, publie)):
            u = stockage.unir([copy.deepcopy(x)], [copy.deepcopy(y)]).articles[0]
            self.assertEqual((u["preprint"], u["types"], u["revue"]), (False, ["Journal Article"], "Gut"))

    def test_retour_a_l_ancien_format(self):
        stockage.sauvegarder(core.Base(exemples()), self.f)
        avant = stockage.charger(self.f).articles
        stockage.ancien_format(self.f)
        self.assertFalse(self.d.exists())
        self.assertEqual(json.loads(self.f.read_text("utf-8")), avant)       # ce que lisait l'ancien code
        stockage.sauvegarder(stockage.charger(self.f), self.f)               # et l'aller-retour ne perd rien
        self.assertEqual((stockage.charger(self.f).articles, self.f.exists()), (avant, False))


class TestIndexDeRecherche(unittest.TestCase):
    def test_index(self):
        def lire(liste):                 # même décodage que web/app.js
            i, n, sortie = -1, 0, []
            for c in liste:
                v = recherche.CHIFFRES.index(c)
                n = n * 32 + (v & 31)
                if v < 32:
                    i, n = i + n + 1, 0
                    sortie.append(i)
            return sortie
        for l in ([0], [31, 32], [5, 40, 1100, 40_000], list(range(50))):
            self.assertEqual(lire(recherche._liste(l)), l)
        exprs = recherche.expressions((RACINE / "web/app.js").read_text(encoding="utf-8"))
        self.assertIn("irritable bowel", exprs)
        self.assertNotIn("sii", exprs)
        a = dict(art(1, "2026-03-02"), resume="L’Œuvre : Gut–Brain, irritable", mots_cles=["bowel"], auteurs=["Pérez J"])
        x = recherche.index_par_mois([a, art(2, "2026-03-01"), art(3, "2026-04-01")], exprs)
        self.assertEqual(sorted(x), ["2026-03", "2026-04"])
        self.assertEqual(x["2026-03"]["ids"], ["doi:10.1/2", "doi:10.1/1"])
        listes = dict(zip(x["2026-03"]["mots"].split(), x["2026-03"]["listes"].split()))
        self.assertEqual([lire(listes[m]) for m in ("oeuvre", "brain", "perez", "abstract")], [[1], [1], [1], [0]])
        self.assertEqual([lire(x["2026-03"]["expressions"][e]) for e in ("gut brain", "irritable bowel", "brain gut")], [[1], [1], []])


@unittest.skipUnless(shutil.which("git") and shutil.which("bash"), "git et bash nécessaires")
class TestCourse(unittest.TestCase):
    """La collecte et les notifications enregistrent en même temps : deux clones, un dépôt nu, le vrai script."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(os.environ, HOME=str(self.tmp), GIT_CONFIG_NOSYSTEM="1", ATTENTE="0", PYTHONDONTWRITEBYTECODE="1",
                        PATH=f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}")
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "python").symlink_to(sys.executable)

    def git(self, ou, *a):
        r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *a], cwd=ou, env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def depot(self, ancien_format):
        for x in ("origine.git", "depart", "collecte", "notifs"):
            shutil.rmtree(self.tmp / x, ignore_errors=True)
        d = self.tmp / "depart"
        shutil.copytree(RACINE / "veille", d / "veille", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(RACINE / ".github", d / ".github")
        shutil.copy(RACINE / ".gitattributes", d)
        (d / "data").mkdir()
        if ancien_format:
            (d / "data/articles.json").write_text(json.dumps(exemples(), indent=0), encoding="utf-8")
        else:
            stockage.sauvegarder(core.Base(exemples()), d / "data/articles.json")
        (d / "data/notifications.json").write_text("{}", encoding="utf-8")
        self.git(d, "init", "-q", "-b", "main")
        self.git(d, "add", "-A")
        self.git(d, "commit", "-q", "-m", "départ")
        self.git(self.tmp, "clone", "-q", "--bare", "depart", "origine.git")
        for c in ("collecte", "notifs"):
            self.git(self.tmp, "clone", "-q", f"file://{self.tmp / 'origine.git'}", c)

    def pousser(self, clone, *a):
        env = dict(self.env, RUNNER_TEMP=str(self.tmp / f"tmp-{clone}"))
        r = subprocess.run(["bash", ".github/pousser-data.sh", *a], cwd=self.tmp / clone, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_course(self):
        for ancien_format in (True, False):
            for ordre in (("collecte", "notifs"), ("notifs", "collecte")):
                with self.subTest(ancien_format=ancien_format, ordre=ordre):
                    self.depot(ancien_format)
                    f = self.tmp / "collecte/data/articles.json"
                    base = stockage.charger(f)                       # collecte : deux articles et une fiche de plus
                    base.ajouter(art(10, "2026-04-30"))
                    base.ajouter(art(11, "2026-05-01"))
                    par_id(base)["doi:10.1/3"]["fiche"] = {"verdict": "nouvelle"}
                    stockage.sauvegarder(base, f)
                    f = self.tmp / "notifs/data/articles.json"
                    base = stockage.charger(f)                       # notifications : textes courts et liste des envois
                    for n in (2, 3):
                        par_id(base)[f"doi:10.1/{n}"]["fiche"] = {"titre_court": f"T{n}", "conclusion_simple": "C"}
                    stockage.sauvegarder(base, f)
                    (self.tmp / "notifs/data/notifications.json").write_text('{"envoyes": 1}', encoding="utf-8")
                    for c in ordre:
                        self.pousser(c, "essai", *(["data/notifications.json"] if c == "notifs" else []))
                    self.git(self.tmp / "depart", "fetch", "-q", str(self.tmp / "origine.git"), "main")
                    self.git(self.tmp / "depart", "reset", "-q", "--hard", "FETCH_HEAD")
                    lus = par_id(stockage.charger(self.tmp / "depart/data/articles.json"))
                    self.assertEqual(set(lus), {f"doi:10.1/{n}" for n in (1, 2, 3, 4, 5, 10, 11)})
                    self.assertEqual(lus["doi:10.1/1"]["fiche"], {"verdict": "v1"})
                    self.assertEqual(lus["doi:10.1/2"]["fiche"]["titre_court"], "T2")
                    self.assertEqual(lus["doi:10.1/3"]["fiche"], {"verdict": "nouvelle", "titre_court": "T3", "conclusion_simple": "C"})
                    self.assertEqual((self.tmp / "depart/data/notifications.json").read_text("utf-8"), '{"envoyes": 1}')
                    self.assertFalse((self.tmp / "depart/data/articles.json").exists())


if __name__ == "__main__":
    unittest.main()
