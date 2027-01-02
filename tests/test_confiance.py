"""Fiabilité de la base, contrôle des fiches IA et choix des articles du jour (sans réseau)."""
import datetime as dt
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

from veille import controle, core, notifications, pipeline, resume_ia, selection, site

RACINE = Path(__file__).resolve().parent.parent
EXEMPLE = RACINE / "tests" / "config_exemple.yaml"   # thèmes d'exemple (le config.yaml du moteur est vide)
J = lambda n: (core.aujourd_hui() - dt.timedelta(days=n)).isoformat()


def art(titre, **kw):
    a = core.nouvel_article(titre=titre, **{"resume": "Background. " * 30, "revue": "Gut", "themes": ["sii"],
                                            "sources": ["pubmed"], **kw})
    a["id"] = "t:" + titre
    return a


def fiche(**kw):
    return {"verdict": "Un résultat", "type_etude": "essai randomisé", "niveau_preuve": 4, "pertinence": 4,
            "modele": "m", **kw}


class TestTexte(unittest.TestCase):
    def test_nettoyer_garde_les_inferieurs(self):
        self.assertEqual(core.nettoyer("Better (P <.001) with n >50 <i>and</i> <jats:p>more</jats:p>"),
                         "Better (P <.001) with n >50 and more")
        self.assertEqual(core.nettoyer('<a href="x">lien</a><br/> 3 &lt; 5'), "lien 3 < 5")

    def test_liens_http_seulement(self):
        a = core.nouvel_article(titre="Piégé", url="javascript:alert(1)", url_libre="data:text/html,x", doi="10.1/abc")
        self.assertEqual((a["url"], a["url_libre"]), ("https://doi.org/10.1/abc", ""))

    def test_avis_et_retractes(self):
        for titre in ("Correction to: Hypnosis for IBS", "Corrigendum: x", "Publisher Correction: y"):
            self.assertEqual(core.avis({"titre": titre}), "correction", titre)
        self.assertEqual(core.avis({"titre": "Retraction of: Gut study"}), "rétractation")
        self.assertEqual(core.avis({"titre": "Correction of vitamin D deficiency in IBS"}), "")
        self.assertTrue(art("RETRACTED: Gut study")["retracte"])
        self.assertFalse(art("Retraction speed of the external sphincter")["retracte"])


class TestPreprints(unittest.TestCase):
    def test_preprint_indexe_par_pubmed_reste_un_preprint(self):
        base = core.Base()
        base.ajouter(art("Gut feelings in anxious adults", doi="10.1101/1", revue="bioRxiv", types=["Preprint"]))
        base.ajouter(art("Gut feelings in anxious adults", doi="10.1101/1", revue="bioRxiv", sources=["openalex"], preprint=True))
        self.assertTrue(base.articles[0]["preprint"])

    def test_publie_ensuite_dans_une_revue(self):
        base = core.Base()
        base.ajouter(art("Gut feelings in anxious adults", doi="10.1101/1", revue="medRxiv", sources=["europepmc"],
                         types=["Preprint"], preprint=True))
        base.ajouter(art("Gut feelings in anxious adults", doi="10.1016/2", revue="Gastroenterology"))
        a, = base.articles
        self.assertEqual((a["preprint"], a["revue"], a["types"]), (False, "Gastroenterology", []))
        base.ajouter(art("Gut feelings in anxious adults", doi="10.1101/1", revue="medRxiv", sources=["europepmc"],
                         types=["Preprint"], preprint=True))        # l'ancienne version revient : rien ne change
        self.assertFalse(a["preprint"])


class TestFenetre(unittest.TestCase):
    cfg = {"collecte": {"jours_glissants": 4, "jours_initiaux": 21, "jours_rattrapage_max": 30}}

    def test_rien_n_est_perdu_apres_une_panne(self):
        jour = dt.date(2026, 12, 20)
        f = lambda etat, source="pubmed": pipeline.fenetre(self.cfg, etat, source, jour)
        self.assertEqual(f({}), 21)
        self.assertEqual(f({"derniere_collecte": "2026-12-19T03:00+00:00"}), 4)
        self.assertEqual(f({"derniere_collecte": "2026-12-10T03:00+00:00"}), 13)      # dix jours d'arrêt
        self.assertEqual(f({"derniere_collecte": "2026-01-10T03:00+00:00"}), 30)      # plafonné
        une_source = {"derniere_collecte": "2026-12-19T03:00+00:00", "sources_ok": {"openalex": "2026-12-12"}}
        self.assertEqual((f(une_source), f(une_source, "openalex")), (4, 11))         # une seule source en panne

    def test_le_site_connait_les_services_branches(self):
        """Chaque étape qui construit le site reçoit les mêmes repères, sinon l'appli dirait « aucune clé IA »."""
        w = yaml.safe_load((RACINE / ".github/workflows/veille.yml").read_text(encoding="utf-8"))
        etapes = [e for j in w["jobs"].values() for e in j["steps"] if "veille site" in e.get("run", "")]
        self.assertGreaterEqual(len(etapes), 2)
        for e in etapes:
            self.assertLessEqual({"GEMINI_API_KEY", "LLM_API_KEY", "MISTRAL_API_KEY", "AUTRE_API_KEY", "NTFY_TOPIC", "DONNEES_TOKEN", "COFFRE"}, set(e.get("env") or {}), e["name"])

    def test_le_workflow_repart_de_la_derniere_base(self):
        """Sans `ref: main`, un passage en file d'attente réécrit une base périmée (325 fiches perdues le 26/11)."""
        for nom in ("veille.yml", "notifications.yml"):
            w = yaml.safe_load((RACINE / ".github/workflows" / nom).read_text(encoding="utf-8"))
            for job in w["jobs"].values():
                for etape in job["steps"]:
                    if "actions/checkout" in etape.get("uses", ""):
                        self.assertEqual((etape.get("with") or {}).get("ref"), "main", nom)


class TestControle(unittest.TestCase):
    A = art("Hypnotherapy for irritable bowel syndrome", resume="We randomised one hundred and twenty-four adults (62 per "
            "group). Response was 52.4% vs 27.1% (P<.001; n=1,094 screened). " + "Methods were standard. " * 10)

    def test_nombres(self):
        absents = lambda t: controle.nombres_absents({"verdict": t}, self.A)
        self.assertEqual(absents("124 adultes, 52 % contre 27 % (p < 0,001), 1 094 évalués, 48 % de non-répondeurs"), [])
        self.assertEqual(absents("Réponse 68 % chez 124 adultes"), ["68"])

    def test_corrections_sures(self):
        f = controle.corriger(fiche(verdict="1 phrase (max 25 mots) : aide 124 adultes", design=["dans 1 centre"]), self.A)
        self.assertEqual((f["verdict"], f["design"], f.get("a_verifier")), ("Aide 124 adultes", ["dans 1 centre"], None))
        self.assertEqual(controle.corriger(fiche(verdict="Gain de 77 %"), self.A)["a_verifier"], ["77"])
        p = controle.corriger(fiche(), art("CBT for IBS: protocol for a randomised trial"))
        self.assertEqual((p["type_etude"], p["niveau_preuve"]), ("protocole", 1))
        self.assertEqual(controle.corriger(fiche(), art("The London protocol in manometry"))["type_etude"], "essai randomisé")
        self.assertEqual(controle.corriger(fiche(type_etude="transversale"), self.A)["niveau_preuve"], 2)
        registre = {"modele": "registre", "verdict": "Essai (50 prévus)"}
        self.assertIs(controle.corriger(registre, self.A), registre)

    def test_site_corrige_les_anciennes_fiches(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(site, "SORTIE", Path(d) / "site"), \
                mock.patch.object(pipeline, "DATA", Path(d)):
            a = dict(self.A, fiche=fiche(verdict="1 phrase (max 25 mots) : gain de 77 %", abstract="x"))
            site.construire(core.charger_config(EXEMPLE), articles=[a, art("Correction to: Gut study")])
            s = {x["titre"]: x for x in json.loads((Path(d) / "site/data.json").read_text(encoding="utf-8"))["articles"]}
        self.assertEqual(s[a["titre"]]["fiche"]["verdict"], "Gain de 77 %")
        self.assertEqual(s[a["titre"]]["fiche"]["a_verifier"], ["77"])
        self.assertNotIn("abstract", s[a["titre"]]["fiche"])
        self.assertEqual(s["Correction to: Gut study"]["avis"], "correction")


class TestFichesARefaire(unittest.TestCase):
    def test_fiche_incomplete_ou_abstract_change(self):
        partielle = art("Partielle", fiche={"titre_court": "Court", "conclusion_simple": "Texte"})
        bonne = art("Bonne")
        bonne["fiche"] = resume_ia.valider({"verdict": "Un résultat"}, "m", bonne)
        ancienne = art("Fiche ancienne sur un sujet digestif", fiche=fiche())
        base = core.Base([partielle, bonne, ancienne])
        self.assertEqual([a["titre"] for a in resume_ia.en_attente(base)], ["Partielle"])
        base.ajouter(art("Fiche ancienne sur un sujet digestif", resume="Real abstract with results. " * 30))
        self.assertEqual([a["titre"] for a in resume_ia.en_attente(base)],
                         ["Partielle", "Fiche ancienne sur un sujet digestif"])
        self.assertEqual(ancienne["fiche"]["verdict"], "Un résultat")                 # gardée en attendant

    def test_l_ia_ne_bloque_jamais_la_veille(self):
        """Tout expire : l'appel s'arrête à l'échéance, au lieu de durer jusqu'à 3 heures."""
        horloge = [1000.0]
        delais = []

        def post(url, timeout=None, **kw):
            delais.append(timeout)
            horloge[0] += timeout
            raise resume_ia.requests.Timeout("trop long")
        chaine = {"fournisseurs": [{"nom": n, "base_url": f"http://localhost/{n}", "modeles": ["a", "b", "c"]}
                                   for n in ("un", "deux")], "secours_auto": False}
        with mock.patch.object(resume_ia.requests, "post", post), \
                mock.patch.object(resume_ia.time, "time", lambda: horloge[0]), \
                mock.patch.object(resume_ia.time, "sleep", lambda s: horloge.__setitem__(0, horloge[0] + s)):
            c = resume_ia.ChaineLLM(chaine)
            c.echeance = 1000 + 30 * 60
            with self.assertRaises(resume_ia.PlusDeModele):
                c.completer("s", "u")
        self.assertLessEqual(horloge[0], 1000 + 30 * 60)
        self.assertLessEqual(max(delais), 240)


class TestSelection(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = core.charger_config(EXEMPLE)
        p = mock.patch.object(pipeline, "DATA", self.tmp)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp)

    def choisir(self, *articles, deja=()):
        return [a["titre"] for a, _, _ in selection.choisir(self.cfg, core.Base(list(articles)), set(deja))]

    def test_pas_de_remplissage(self):
        bon = art("Hypnotherapy for irritable bowel syndrome", fiche=fiche())
        self.assertEqual(self.choisir(
            bon,
            art("Correction to: irritable bowel syndrome trial", fiche=fiche()),
            art("Dataset of irritable bowel syndrome symptoms", fiche=fiche()),
            art("Irritable bowel syndrome in macaques", fiche=fiche()),
            art("Irritable bowel syndrome without summary"),
            art("Old irritable bowel syndrome paper", ajoute_le=J(9), fiche=fiche())), [bon["titre"]])

    def test_sans_aucune_fiche_on_choisit_quand_meme(self):
        self.assertEqual(self.choisir(art("Irritable bowel syndrome and stress")), ["Irritable bowel syndrome and stress"])

    def test_meme_travail_une_seule_fois(self):
        a = art("Hypnotherapy improves irritable bowel syndrome symptoms", doi="10.1/a", fiche=fiche())
        b = art("Hypnotherapy improves irritable bowel syndrome symptoms: preprint", doi="10.1/b", fiche=fiche())
        self.assertEqual(len(self.choisir(a, b)), 1)
        self.assertEqual(self.choisir(a, b, deja=[a["id"]]), [])

    def test_etudes_pas_encore_relues_ecartees_sur_demande(self):
        a = art("Irritable bowel syndrome and stress", fiche=fiche(), preprint=True)
        self.assertEqual(self.choisir(a), [a["titre"]])
        self.cfg["notifications"]["sans_preprints"] = True
        self.assertEqual(self.choisir(a), [])

    def test_plusieurs_themes(self):
        mots = ["alosetron", "bloating", "gluten", "sleep", "exercise", "stigma"]
        sii = [art(f"Irritable bowel syndrome {m}", fiche=fiche(pertinence=5)) for m in mots]
        hyp = art("Hypnosis training", themes=["hypnose"], fiche=fiche(pertinence=4))
        self.assertIn(hyp["titre"], self.choisir(*sii, hyp))

    def test_pertinence_recentree_par_modele(self):
        genereux = [art(f"Topic {i} {i * 7}", fiche=fiche(modele="genereux", pertinence=5)) for i in range(60)]
        severes = [art(f"Matter {i} {i * 7}", fiche=fiche(modele="severe", pertinence=2)) for i in range(60)]
        m, biais = selection.biais_modeles(genereux + severes)
        self.assertEqual(m, 3.5)
        self.assertGreater(biais["genereux"], 1)
        self.assertLess(biais["severe"], -1)


class TestHeureDeLivraison(unittest.TestCase):
    """Livraison à 7 h malgré les retards, sans décaler les articles d'un jour pour de bon."""

    def setUp(self):
        from zoneinfo import ZoneInfo
        self.paris = ZoneInfo("Europe/Paris")
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cfg = core.charger_config(EXEMPLE)
        self.cfg["notifications"].update(programmer_a="07:00", hebdo={"actif": False}, ignorer_deja_vus=False)
        for p in (mock.patch.object(pipeline, "DATA", self.tmp), mock.patch.object(pipeline, "FICHIER", self.tmp / "articles.json"),
                  mock.patch.object(pipeline, "ETAT", self.tmp / "etat.json"),
                  mock.patch.dict("os.environ", {"NTFY_TOPIC": "essai", "SYNC_GIST_ID": ""}),
                  mock.patch.object(notifications, "audio_du_jour_en_ligne", lambda *a: ""),
                  mock.patch.object(notifications.time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)
        self.jour = dt.datetime.now(self.paris).date()

    def h(self, heure, minute=0, jours=0):
        return dt.datetime.combine(self.jour + dt.timedelta(days=jours), dt.time(heure, minute), tzinfo=self.paris)

    def collecte(self, quand):
        (self.tmp / "etat.json").write_text(json.dumps({"derniere_collecte": quand.astimezone(dt.timezone.utc).isoformat()}))
        # un article neuf par collecte
        mots = ["alosetron", "bloating", "gluten", "sleep", "exercise", "stigma", "rumination", "diet"]
        self.n = getattr(self, "n", 0) + 1
        base = pipeline.charger()
        base.ajouter(art(f"{mots[self.n]} {mots[self.n - 1]} trial", fiche=fiche(conclusion_simple="x"), ajoute_le=J(0)))
        pipeline.sauvegarder(base)

    def notifier(self, quand):
        """Heure à laquelle les messages sonnent, ou None si rien ne part."""
        envois = []
        with mock.patch.object(notifications, "envoyer", lambda cfg, m, quand_=None: envois.append((m, quand_))):
            n = notifications.notifier(self.cfg, maintenant=quand)
        return (envois[0][1] or quand) if n else None

    def test_collecte_en_retard_puis_retour_a_la_normale(self):
        self.collecte(self.h(15))
        self.assertEqual(self.notifier(self.h(16)), self.h(7, jours=1))            # collecte l'après-midi : demain 7 h
        self.collecte(self.h(3, jours=1))
        self.assertIsNone(self.notifier(self.h(7, 40, jours=1)))                   # ce matin : déjà servi
        self.assertIsNone(self.notifier(self.h(16, jours=1)))                       # et pas les restes l'après-midi
        self.collecte(self.h(3, jours=2))
        self.assertEqual(self.notifier(self.h(6, 30, jours=2)), self.h(7, jours=2))  # de nouveau le jour même

    def test_jour_normal(self):
        self.collecte(self.h(3))
        self.assertEqual(self.notifier(self.h(4)), self.h(7))
        self.collecte(self.h(3))
        self.assertIsNone(self.notifier(self.h(14)))                               # pas les restes l'après-midi

    def test_collecte_a_temps_mais_tache_d_envoi_en_retard(self):
        self.collecte(self.h(5))
        self.assertEqual(self.notifier(self.h(10, 30)), self.h(10, 30))            # avant midi : tout de suite
        (self.tmp / "notifications.json").unlink()
        self.assertEqual(self.notifier(self.h(15)), self.h(7, jours=1))            # ensuite : demain matin


if __name__ == "__main__":
    unittest.main()
