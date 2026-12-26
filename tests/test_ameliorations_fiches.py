"""Fiches critiques : méthode repérée sans IA, alerte sur la conclusion, fiches à refaire."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from veille import controle, core, methode, pipeline, resume_ia, site

LONG = " The outcome was measured at baseline and at the end of the study with a validated scale." * 3


def art(titre="A study", resume="", **kw):
    a = core.nouvel_article(titre=titre, resume=resume + LONG, themes=["sii"], **kw)
    a["ajoute_le"] = core.aujourd_hui().isoformat()
    return a


def etat(type_etude, resume, element, titre="A study"):
    r = methode.reperer(art(titre, resume), type_etude)
    return next((k for k, v in r.items() if element in v), None)


class TestMethode(unittest.TestCase):
    def test_rapporte(self):
        r = methode.reperer(art(resume="In this randomised, double-blind, placebo-controlled trial, 85 healthy adults took "
                                       "a probiotic. Registered at ClinicalTrials.gov (NCT07504952)."), "essai randomisé")
        self.assertEqual(r, {"oui": list(methode.ESSAI)})

    def test_negations(self):
        for texte, element in [
            ("A non-randomized study of 40 patients.", "tirage"), ("Patients were not randomly allocated. It was a quasi-experimental study.", "tirage"),
            ("Participants chose their group rather than being randomized.", "tirage"),
            ("This open-label trial enrolled 40 patients.", "aveugle"), ("Assessors were not blinded.", "aveugle"),
            ("Outcomes came from unblinded raters.", "aveugle"), ("A non-blinded trial was run.", "aveugle"),
            ("In a single-arm design, 40 patients were treated.", "comparaison"),
            ("Given the design without a control group, future randomized trials are needed.", "comparaison"),
            ("The trial was retrospectively registered (NCT07504952).", "preenregistrement"),
        ]:
            self.assertEqual(etat("essai non randomisé", texte, element), "non", texte)

    def test_autres_travaux_ignores(self):
        for texte in ("Larger double-blind randomized controlled trials are needed.", "Previous randomized trials were small.",
                      "Mendelian randomization was used."):
            for element in ("tirage", "aveugle", "comparaison"):
                self.assertEqual(etat("essai non randomisé", texte, element), "nr", texte)
        self.assertEqual(etat("revue systématique", "We searched MEDLINE and ClinicalTrials.gov.", "preenregistrement"), "nr")

    def test_personnes_inscrites_n_est_pas_un_protocole_enregistre(self):
        for texte in ("Adult patients with hypertension registered in the Hellenic Registry were classified.",
                      "We surveyed women aged 18-30 years registered with the Primary Health Care Corporation.",
                      "Images were co-registered with absorption maps.",
                      "Future studies should use preregistered longitudinal designs.",
                      "These findings require confirmation in prospectively registered, multicenter trials."):
            self.assertEqual(etat("essai randomisé", texte, "preenregistrement"), "nr", texte)
        for texte in ("We enrolled 40 patients and the trial was registered at the national registry.",
                      "Patients were randomized (NCT07504952).", "This study was preregistered."):
            self.assertEqual(etat("essai randomisé", texte, "preenregistrement"), "oui", texte)

    def test_seulement_ce_qui_a_un_sens(self):
        tous = lambda t, r="We studied 120 patients.": sum(methode.reperer(art(resume=r), t).values(), [])
        self.assertEqual(tous("transversale"), ["effectif"])
        self.assertEqual(tous("méta-analyse", "Twelve studies were included."), ["etudes", "preenregistrement"])
        self.assertEqual(tous("revue narrative"), [])
        self.assertEqual(methode.reperer(core.nouvel_article(titre="Court", resume="Too short."), "essai randomisé"), {})
        self.assertEqual(methode.reperer(art(essai_registre=True), "essai randomisé"), {})
        autre_langue = core.nouvel_article(titre="Étude", resume="Nous avons étudié cent patients dans un service. " * 9)
        self.assertEqual(methode.reperer(autre_langue, "transversale"), {})

    def test_nombres_qui_ne_sont_pas_un_effectif(self):
        for texte in ("Between 2016 and 2020 for patients seen here.", "Risk was 39 times higher for these individuals."):
            self.assertEqual(etat("transversale", texte, "effectif"), "nr", texte)


class TestAlerteConclusion(unittest.TestCase):
    RESUME = "The primary outcome did not differ between groups (85 vs. 77%, p = 0.16). The diet is a promising option."
    CITATION = "the primary outcome did not differ between groups (85 vs 77%; p=0.16)"

    def fiche(self, **kw):
        f = {"verdict": "Un résultat", "critere_principal": "Non significatif", "conclusion_favorable": "Oui",
             "citation": self.CITATION, **kw}
        return resume_ia.valider(f, "m", art(resume=self.RESUME))

    def test_citation_retrouvee(self):
        self.assertEqual(self.fiche()["alerte_conclusion"], self.CITATION)

    def test_rien_si_doute(self):
        for kw in ({"citation": "The primary outcome did not improve in either of the groups"}, {"citation": None},
                   {"citation": "did not differ"}, {"citation": ["liste"]}, {"conclusion_favorable": "indéterminé"},
                   {"conclusion_favorable": None}, {"critere_principal": "significatif"}, {"critere_principal": "non précisé"}):
            self.assertNotIn("alerte_conclusion", self.fiche(**kw), kw)

    def test_alerte_recalculee_si_l_abstract_change(self):
        f = self.fiche()
        self.assertNotIn("alerte_conclusion", controle.corriger(f, art(resume="Another text.")))

    def test_ancienne_fiche_lue_sans_erreur(self):
        ancienne = {"verdict": "Un résultat", "type_etude": "transversale", "qualite_methodo": "élevée", "modele": "m"}
        a = art(resume=self.RESUME, fiche=controle.corriger(ancienne, art(resume=self.RESUME)))
        self.assertNotIn("qualite_methodo", site.leger(a)["fiche"])
        self.assertNotIn("qualite_methodo", resume_ia.valider(ancienne, "m"))
        self.assertNotIn("qualite_methodo", resume_ia.CONSIGNES)


class FauxLLM:
    cle, url = "test", "http://test"

    def __init__(self, modele, verdict="Nouveau"):
        self.modele, self.verdict, self.vus, self.exclusions, self.exclus = modele, verdict, [], [], []

    def completer(self, systeme, utilisateur):
        lignes = utilisateur.splitlines()
        self.vus += [l[8:] for l in lignes if l.startswith("Titre : ")]
        self.exclusions.append(list(self.exclus))
        ids = [l.split(":", 1)[1].strip() for l in lignes if l.startswith("### id:")]
        return json.dumps({"fiches": [{"id": i, "verdict": self.verdict, "pertinence": 5} for i in ids]}), self.modele


class TestRefaire(unittest.TestCase):
    CFG = {"ia": {"articles_par_requete": 1, "pause_secondes": 0,
                  "refaire": {"modeles": ["faible"], "pertinence_min": 4, "max_par_passage": 2}}}

    def setUp(self):
        dossier = tempfile.TemporaryDirectory()
        self.addCleanup(dossier.cleanup)
        d = Path(dossier.name)
        for cible, nom, v in ((pipeline, "DATA", d), (pipeline, "FICHIER", d / "articles.json"), (resume_ia.sante, "noter", mock.Mock())):
            p = mock.patch.object(cible, nom, v)
            p.start()
            self.addCleanup(p.stop)
        vieille = lambda modele, p: {"verdict": "Ancien", "pertinence": p, "modele": modele}
        pipeline.sauvegarder(core.Base([
            art("Sans fiche"), art("Utile un", fiche=vieille("models/faible", 5)), art("Utile deux", fiche=vieille("faible", 4)),
            art("Utile trois", fiche=vieille("faible", 4)), art("Peu utile", fiche=vieille("faible", 3)),
            art("Bon modele", fiche=vieille("bon", 5))]))

    def passage(self, client, cfg=None):
        resume_ia.resumer(cfg or self.CFG, client)
        return client

    def test_apres_les_articles_sans_fiche_et_plafonne(self):
        c = self.passage(FauxLLM("bon"))
        self.assertEqual(c.vus[0], "Sans fiche")
        self.assertEqual(len(c.vus), 3)
        self.assertEqual(c.exclusions, [[], ["faible"], ["faible"]])
        self.assertEqual(len(self.passage(FauxLLM("bon")).vus), 1)
        self.assertEqual(self.passage(FauxLLM("bon")).vus, [])
        self.assertEqual(self.passage(FauxLLM("bon"), {"ia": {}}).vus, [])        # moteur partagé : sans réglage, rien

    def test_jamais_de_boucle(self):
        """Même modèle encore, ou réponse vide : une fiche n'est pas redemandée sans fin."""
        for modele, verdict in (("faible", "Nouveau"), ("bon", "")):
            self.setUp()
            passages = [len(self.passage(FauxLLM(modele, verdict)).vus) for _ in range(8)]
            sans_fiche = 0 if verdict else 1
            self.assertEqual(passages[-1], sans_fiche, (modele, verdict))
        restes = {a["titre"]: a["fiche"] for a in pipeline.charger().articles}
        self.assertEqual(restes["Utile un"]["verdict"], "Ancien")                 # jamais perdue

    def test_modele_exclu_ni_appele_ni_en_panne(self):
        ia = {"fournisseurs": [{"nom": "un", "base_url": "http://localhost/un", "modeles": ["faible"]},
                               {"nom": "deux", "base_url": "http://localhost/deux", "modeles": ["faible", "bon"]}], "secours_auto": False}
        appels = []

        def post(url, json=None, **kw):
            appels.append((url, json["model"]))
            return mock.Mock(status_code=200, json=lambda: {"choices": [{"message": {"content": "ok"}}]})
        c = resume_ia.ChaineLLM(ia)
        c.exclus = ["faible"]
        with mock.patch.object(resume_ia.requests, "post", post):
            self.assertEqual(c.completer("s", "u"), ("ok", "bon"))
        self.assertEqual(appels, [("http://localhost/deux/chat/completions", "bon")])
        self.assertFalse(c.clients[0].epuise)


if __name__ == "__main__":
    unittest.main()
