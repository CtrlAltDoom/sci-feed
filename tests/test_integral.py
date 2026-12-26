"""Lecture du texte intégral (veille/texte_integral.py) : XML d'essai au format JATS, sans réseau ni IA."""
import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

from veille import core, notifications, pipeline, resume_ia, site, texte_integral as ti

BY = ('<license><license-p>Distributed under the <ext-link xlink:href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</ext-link>. '
      'The Public Domain Dedication waiver (http://creativecommons.org/publicdomain/zero/1.0/) applies to the data.</license-p></license>')
REMPLIR = "Participants completed weekly sessions with a trained therapist and kept a symptom diary at home. " * 12
TITRE = "Group gut-directed hypnotherapy for irritable bowel syndrome: a randomized trial"


def jats(licence=BY, doi="10.1/essai", limites="A limitation is the lack of blinding of participants.", titre=TITRE):
    return f"""<?xml version="1.0"?>
<!DOCTYPE article PUBLIC "-//NLM//DTD JATS v1.4//EN" "JATS-archivearticle1-4-mathml3.dtd">
<article xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:mml="http://www.w3.org/1998/Math/MathML"><front><article-meta>
<article-id pub-id-type="doi">{doi}</article-id><title-group><article-title>{titre}</article-title></title-group>
<permissions>{licence}</permissions>
<funding-group><funding-statement>This work was supported by grant 1234 from the National Gut Fund.</funding-statement></funding-group>
</article-meta></front><body>
<sec sec-type="intro"><title>Introduction</title><p>Prior work is abundant.</p></sec>
<sec><title>Materials and Methods</title><sec><title>Outcomes</title><p>The primary outcome, registered before enrolment (NCT01234567), was the
 IBS-SSS score at 12&nbsp;weeks.<xref ref-type="bibr" rid="b1"><sup>17</sup></xref> Controls received group education.</p></sec><p>{REMPLIR}</p></sec>
<sec sec-type="results"><title>Results</title><p>Of 120 randomized adults, 14 of 60 dropped out in the hypnotherapy group and 6 of 60 in the control group.</p>
<p>Mean IBS-SSS difference was −52.3 points (95% CI −80.1 to −24.5; p = 2 × 10<sup>−3</sup>)<xref ref-type="bibr" rid="b2">[4]</xref>.</p><p>{REMPLIR}</p>
<table-wrap><label>Table 2</label><caption><p>Responders</p></caption><table><thead><tr><th rowspan="2">Outcome</th><th colspan="2">Group</th></tr>
<tr><th>Hypnosis</th><th>Education</th></tr></thead><tbody><tr><td>Responders at 12 weeks</td><td>31 (52%)</td><td>16 (27%)</td></tr></tbody></table>
<table-wrap-foot><p>Intention to treat.</p></table-wrap-foot></table-wrap></sec>
<sec><title>Discussion</title><p>Our findings agree with others.</p><p>{limites}</p></sec></body>
<back><fn-group><fn fn-type="COI-statement"><p>AB declares consulting fees from GutCo.</p></fn></fn-group>
<ref-list><ref><mixed-citation>Smith 1999 secret reference</mixed-citation></ref></ref-list></back></article>""".encode()


BONS = [
    {"cle": "effet", "texte": "Score IBS-SSS plus bas de 52,3 points (IC 95 % 24,5 à 80,1).",
     "citation": "Mean IBS-SSS difference was -52.3 points (95% CI -80.1 to -24.5"},
    {"cle": "perdus", "texte": "14 abandons sur 60 sous hypnose, 6 sur 60 dans le groupe témoin.",
     "citation": "14 of 60 dropped out in the hypnotherapy group and 6 of 60 in the control group"},
    {"cle": "nouveau", "texte": "52 % de répondeurs contre 27 %.", "citation": "Responders at 12 weeks | 31 (52%) | 16 (27%)"},
]


def article(**kw):
    a = core.nouvel_article(titre=TITRE, resume="We randomized adults with IBS. " * 12, doi="10.1/essai", pmcid="PMC123",
                            revue="Gut", themes=["sii"], sources=["pubmed"])
    a["id"] = "doi:10.1/essai"
    a["fiche"] = {"verdict": "Un résultat", "type_etude": "essai randomisé", "pertinence": 4, "niveau_preuve": 4, "modele": "m"}
    a.update(kw)
    return a


class Reponse:
    def __init__(self, contenu=b"", donnees=None):
        self.contenu, self.donnees = contenu, donnees

    def iter_content(self, n):
        for i in range(0, len(self.contenu), n):
            yield self.contenu[i:i + n]

    def json(self):
        return self.donnees

    def close(self):
        pass


class FauxHttp:
    def __init__(self, xml=None, recherche=None):
        self.xml, self.recherche, self.urls = xml, recherche or [], []

    def get(self, url, **kw):
        self.urls.append(url)
        if url.endswith("/search"):
            return Reponse(donnees={"resultList": {"result": self.recherche}})
        if isinstance(self.xml, Exception):
            raise self.xml
        return Reponse(self.xml)


class FauxClient:
    cle, url = "x", "https://ia.exemple"

    def __init__(self, *reponses):
        self.reponses, self.questions = list(reponses), []

    def completer(self, systeme, question):
        self.questions.append(question)
        r = self.reponses.pop(0) if len(self.reponses) > 1 else self.reponses[0]
        if isinstance(r, Exception):
            raise r
        return (r if isinstance(r, str) else json.dumps({"points": r})), "modele-test"


class TestXml(unittest.TestCase):
    def test_entites_et_taille(self):
        bombe = b'<!DOCTYPE a [<!ENTITY x "ha"><!ENTITY y "&x;&x;&x;">]><article>&y;</article>'
        locale = b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><article>&x;</article>'
        for x in (bombe, locale, bombe.decode().encode("utf-16"), b"<a>" * 5000, b"<article><p></article>", b""):
            with self.assertRaises(ti.Refus):
                ti.lire_xml(x)
        with self.assertRaises(ti.Refus):
            ti.lire_xml(b"<a>" + b"<b/>" * 50 + b"</a>", noeuds_max=20)

    def test_telechargement_borne(self):
        with self.assertRaises(ti.Refus):
            ti.telecharger(FauxHttp(b"x" * 200_000), "PMC1", 100_000, time.time() + 60)
        with self.assertRaises(ti.Refus):
            ti.telecharger(FauxHttp(b""), "../PMC1", 100, time.time() + 60)

    def test_licences(self):
        lire = lambda l: ti.licence(ti.lire_xml(jats(l)))
        self.assertEqual(lire(BY), "by")                     # le CC0 des données n'est pas la licence du texte
        self.assertEqual(lire("<license><license-p>Creative Commons Attribution-NonCommercial-NoDerivatives 4.0</license-p></license>"), "by-nc-nd")
        self.assertEqual(lire("<license><license-p>under the CC BY-NC-SA license</license-p></license>"), "by-nc-sa")
        self.assertEqual(lire('<license xlink:href="http://creativecommons.org/publicdomain/zero/1.0/"/>'), "cc0")
        self.assertEqual(lire("<license><license-p>All rights reserved. Free to read.</license-p></license>"), "")
        self.assertEqual(lire(""), "")


class TestExtraction(unittest.TestCase):
    def test_sections(self):
        s = ti.extraire(ti.lire_xml(jats()))
        tout = "\n".join(p for v in s.values() for p in v)
        self.assertIn("score at 12 weeks. Controls", "\n".join(s["methodes"]))          # appel de référence retiré
        self.assertIn("2 × 10^−3).", "\n".join(s["resultats"]))
        self.assertIn("Outcome | Hypnosis | Education\nResponders at 12 weeks | 31 (52%) | 16 (27%)", s["tableaux"][0])
        self.assertIn("Intention to treat", s["tableaux"][0])
        self.assertEqual(s["limites"], ["A limitation is the lack of blinding of participants."])
        self.assertIn("grant 1234", " ".join(s["financement"]))
        self.assertIn("GutCo", " ".join(s["financement"]))
        self.assertNotIn("secret reference", tout)
        self.assertNotIn("Prior work", tout)

    def test_longueur_l_essentiel_d_abord(self):
        s = ti.extraire(ti.lire_xml(jats()), 2500)
        self.assertLess(sum(len(p) for v in s.values() for p in v), 2500)
        self.assertIn("primary outcome", " ".join(s["methodes"]))
        self.assertIn("95% CI", " ".join(s["resultats"]))

    def test_resume_de_congres_refuse(self):
        with self.assertRaises(ti.Refus):
            ti.extraire(ti.lire_xml(jats().replace(REMPLIR.encode(), b"")))


class TestControle(unittest.TestCase):
    def setUp(self):
        self.passages = [p for v in ti.extraire(ti.lire_xml(jats())).values() for p in v]

    def verifier(self, texte, citation, cle="effet"):
        return ti.valider([{"cle": cle, "texte": texte, "citation": citation}], self.passages)[0]

    def test_points_justes(self):
        points, retires = ti.valider(BONS, self.passages)
        self.assertEqual(([p["cle"] for p in points], retires), (["effet", "perdus", "nouveau"], 0))
        self.assertFalse(any("a_verifier" in p for p in points))

    def test_points_retires(self):
        c = BONS[0]["citation"]
        for texte, citation in [("Différence nette.", "The mean difference was very large in all groups"),    # inventée
                                ("Différence nette.", c.replace("-52.3", "52.3")),                           # signe
                                ("Différence nette.", c.replace("-24.5", "-24")),                            # nombre coupé
                                ("Différence nette.", "95% CI"),                                              # trop court
                                ("Différence nette.", None),
                                ("Différence de 87,7 points.", c)]:                                           # nombre inventé
            self.assertEqual(self.verifier(texte, citation), [], (texte, citation))
        self.assertEqual(self.verifier("Différence nette.", c, cle="autre"), [])
        self.assertEqual(ti.valider("n'importe quoi", self.passages), ([], 0))

    def test_citation_apres_un_nombre_et_somme_refusee(self):
        p = ["Recruited until June 1, 2025. The trial number is NCT06783894. 40 patients aged 5 to 9 were married."]
        lire = lambda texte, c: ti.valider([{"cle": "critere", "texte": texte, "citation": c}], p)[0]
        self.assertTrue(lire("Enregistré : NCT06783894.", "The trial number is NCT06783894"))
        self.assertTrue(lire("40 patients.", "40 patients aged 5 to 9 were married"))
        self.assertEqual(lire("Gain de 45 %.", "40 patients aged 5 to 9 were married"), [])      # 40 + 5 : pas une preuve

    def test_nombre_lu_ailleurs_signale(self):
        p = self.verifier("Baisse de 52,3 points avec 1234 participants.", BONS[0]["citation"])
        self.assertEqual(p[0]["a_verifier"], ["1234"])


class TestChaine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for nom, valeur in (("DATA", self.tmp), ("FICHIER", self.tmp / "articles.json"), ("ETAT", self.tmp / "etat.json")):
            p = mock.patch.object(pipeline, nom, valeur)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp)

    def lancer(self, a, client, http=None, **reglages):
        pipeline.sauvegarder(core.Base([a]))
        n = ti.completer({"texte_integral": reglages}, [a], client=client, http=http or FauxHttp(jats()))
        return n, pipeline.charger().articles[0]

    def test_analyse_ajoutee_sans_le_texte(self):
        n, a = self.lancer(article(), FauxClient(BONS))
        i = a["fiche"]["integral"]
        self.assertEqual((n, len(i["points"]), i["licence"], i["modele"]), (1, 3, "by", "modele-test"))
        self.assertEqual(i["source"], "https://europepmc.org/article/PMC/PMC123")
        ecrits = list(pipeline.FICHIER.parent.rglob("*.json"))
        self.assertTrue(ecrits)
        self.assertFalse([p for p in ecrits if "symptom diary" in p.read_text(encoding="utf-8")])
        client = FauxClient(BONS)                           # déjà lu : aucune nouvelle question
        self.assertEqual((self.lancer(a, client)[0], client.questions), (0, []))

    def test_licence_fermee_jamais_envoyee(self):
        for lic in ("", BY.replace("licenses/by/", "licenses/by-nc-nd/")):
            client = FauxClient(BONS)
            n, a = self.lancer(article(), client, FauxHttp(jats(lic)))
            self.assertEqual((n, client.questions, "integral" in a["fiche"], a["integral_vu"]),
                             (0, [], False, core.aujourd_hui().isoformat()))

    def test_autre_article_refuse(self):
        client = FauxClient(BONS)
        self.lancer(article(), client, FauxHttp(jats(doi="10.1/autre", titre="Abstract Supplement: Public Health and Dementia")))
        self.assertEqual(client.questions, [])

    def test_erreurs_fiche_conservee(self):
        cas = [(FauxClient(BONS), FauxHttp(requests.ConnectionError("panne"))), (FauxClient(BONS), FauxHttp(b"<html>non")),
               (FauxClient("pas du json"), None), (FauxClient("[1]"), None), (FauxClient(BONS[:1]), None),
               (FauxClient(resume_ia.PlusDeModele("aucun modèle")), None), (FauxClient(KeyError("x")), None)]
        for client, http in cas:
            n, a = self.lancer(article(), client, http)
            self.assertEqual((n, a["fiche"]), (0, article()["fiche"]))

    def test_second_essai_et_limites(self):
        self.assertEqual(self.lancer(article(), FauxClient("oups", BONS))[0], 1)
        client = FauxClient(BONS)
        self.assertEqual((self.lancer(article(), client, duree_max_minutes=0)[0], client.questions), (0, []))
        self.assertEqual((self.lancer(article(), client, max_appels=0)[0], client.questions), (0, []))
        self.assertEqual((self.lancer(article(), client, actif=False)[0], client.questions), (0, []))

    def test_numero_pmc_retrouve(self):
        http = FauxHttp(jats(), [{"doi": "10.1/ESSAI", "pmcid": "PMC77", "isOpenAccess": "Y"}])
        n, a = self.lancer(article(pmcid=""), FauxClient(BONS), http)
        self.assertEqual((n, a["pmcid"]), (1, "PMC77"))

    def test_fiche_refaite_puis_article_change(self):
        _, a = self.lancer(article(), FauxClient(BONS))
        nouvelle = lambda: {"verdict": "Nouveau"}
        self.assertIn("integral", ti.reprendre(a["fiche"], nouvelle(), a))
        self.assertIn("lu en texte intégral", notifications.contenu(a, None, [])[1])
        self.assertNotIn("pmcid", site.leger(a)["fiche"]["integral"])
        for change in ({"resume": "Un autre abstract. " * 20}, {"pmcid": "PMC999"}):
            b = dict(a, **change)
            self.assertNotIn("integral", ti.reprendre(a["fiche"], nouvelle(), b))
            self.assertNotIn("integral", site.leger(b)["fiche"])
            self.assertNotIn("intégral", notifications.contenu(b, None, [])[1])

    def test_resumer_garde_l_analyse(self):
        _, a = self.lancer(article(), FauxClient(BONS))
        integral = a["fiche"].pop("integral")
        a["fiche"] = {"titre_court": "Hypnose et SII", "integral": integral}      # fiche incomplète : à refaire
        pipeline.sauvegarder(core.Base([a]))
        rendu = json.dumps({"fiches": [{"id": "a0", "verdict": "Refait", "type_etude": "essai randomisé"}]})
        with mock.patch.object(resume_ia.time, "sleep"):
            resume_ia.resumer({"ia": {}}, client=mock.Mock(cle="x", url="", completer=lambda s, q: (rendu, "m2")))
        f = pipeline.charger().articles[0]["fiche"]
        self.assertEqual((f["verdict"], f["integral"]), ("Refait", integral))


if __name__ == "__main__":
    unittest.main()
