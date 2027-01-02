"""Choix des notifications fait dans l'appli, liens des résumés, et bilan du mois (sans réseau)."""
import datetime as dt
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from veille import __main__ as principal
from veille import bilans, core, notifications, pipeline, sante

EXEMPLE = Path(__file__).resolve().parent / "config_exemple.yaml"


def art(i, titre, typ="", ajout="2026-12-10", revue_oa="S3", themes=("sii",), types=(), preuve=4, **champs):
    a = core.nouvel_article(titre=titre, themes=list(themes), revue="Revue", date=ajout, types=list(types), resume="x" * 300)
    a.update(id=f"doi:10.1/{i},b", ajoute_le=ajout, revue_oa=revue_oa, **champs)
    a["fiche"] = {"verdict": f"Verdict {i}.", "titre_court": f"Court {i}", "type_etude": typ, "niveau_preuve": preuve, "pertinence": 4} if typ else None
    return a


REVUES = {"S3": {"nom": "Grande", "type": "journal", "h_index": 300, "citations_2ans": 9},
          "S1": {"nom": "Petite", "type": "journal", "h_index": 5, "citations_2ans": 0.2}}


class TestBilans(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = core.charger_config(EXEMPLE)
        self.cfg["site_url"] = "https://exemple.org/v/"
        self.cfg["notifications"] = {"actif": True, "nombre": 5, "programmer_a": "07:00", "ignorer_deja_vus": False,
                                     "hebdo": {"actif": False}, "mensuel": {"actif": True}}
        self.envois = []
        env = {"NTFY_TOPIC": "canal", "DONNEES_TOKEN": "", "SYNC_GIST_ID": ""}
        class Reponse:
            status_code = 200
            raise_for_status = staticmethod(lambda: None)
        for p in (mock.patch.object(pipeline, "DATA", self.tmp), mock.patch.dict("os.environ", env),
                  mock.patch.object(bilans.revues, "charger", lambda: REVUES),
                  mock.patch.object(pipeline, "collecte_du_jour_faite", lambda *a: True),
                  mock.patch.object(notifications, "collecte_ce_matin", lambda *a: True),
                  mock.patch.object(notifications, "audio_du_jour_en_ligne", lambda *a: ""),
                  mock.patch.object(notifications, "textes_courts", lambda *a: False),
                  mock.patch.object(notifications.time, "sleep", lambda s: None),
                  mock.patch.object(sante.requests, "post", lambda url, json=None, **k: self.envois.append(json) or Reponse())):
            p.start()
            self.addCleanup(p.stop)
        self.base = core.Base([
            art(1, "Irritable bowel syndrome: a meta-analysis", "méta-analyse"),
            art(2, "A randomised trial in irritable bowel syndrome", "essai randomisé"),
            art(3, "ESGE position statement on irritable bowel syndrome", types=["Practice Guideline"]),
            art(4, "Adherence to guidelines for irritable bowel syndrome in a cohort", "cohorte", revue_oa="S1"),
            art(5, "Irritable bowel syndrome narrative review", "revue narrative"),
            art(6, "Irritable bowel syndrome preprint meta-analysis of everything", "méta-analyse", preprint=True),
            art(7, "Irritable bowel syndrome and sleep: systematic review", "revue systématique", ajout="2026-11-30"),
            art(8, "Trial of something else entirely, in passing", "essai randomisé"),
            art(9, "Irritable bowel syndrome, retracted systematic review of diets", "revue systématique", retracte=True),
        ])
        mock_charger = mock.patch.object(pipeline, "charger", lambda: self.base)
        mock_charger.start()
        self.addCleanup(mock_charger.stop)

    def notifier(self, jour, mois=1, heure=6):
        self.envois.clear()
        notifications.notifier(self.cfg, maintenant=dt.datetime(2027, mois, jour, heure, tzinfo=dt.timezone.utc))
        return [e for e in self.envois if "bilan du mois" in e["title"]]

    def test_recommandation(self):
        oui = ["[S1 Guideline of the German Society: Nutritional Management of DGBI]",
               "Management of depression in adults: 2026 clinical practice guidelines by the Society",
               "Diagnosis of dyspepsia - European Society (ESGE) Position Statement",
               "Expert consensus on perioperative management of chronic constipation (2026 edition)"]
        non = ["Protocol for the development of the 2026 clinical practice guideline for transition",
               "Real-world adherence to guidelines in acute colitis", "Goal consensus in psychotherapy",
               "Guideline-Informed Treatment for Personality Disorders", "Irritable bowel syndrome: new ideas",
               "Clinical practice guideline recommendations for depression: a systematic review",
               "Appraisal of the clinical practice guidelines on anxiety"]
        for t in oui:
            self.assertTrue(bilans.recommandation({"titre": t}), t)
        for t in non:
            self.assertFalse(bilans.recommandation({"titre": t}), t)
        self.assertFalse(bilans.recommandation({"titre": oui[1], "types": ["Editorial", "Practice Guideline"]}))
        self.assertFalse(bilans.recommandation({"titre": oui[1], "preprint": True}))

    def test_choix_du_mois(self):
        recos, etudes = bilans.choisir(self.cfg, self.base, dt.date(2026, 12, 1), dt.date(2026, 12, 31))
        self.assertEqual([a["id"] for a in recos], ["doi:10.1/3,b"])
        self.assertEqual([a["id"] for a in etudes], ["doi:10.1/1,b", "doi:10.1/2,b"])

    def test_envoi_une_fois_par_mois(self):
        [e] = self.notifier(2)
        self.assertEqual(e["title"], "SciFeed Prime : bilan du mois (décembre)")
        self.assertLess(e["message"].index("Recommandations"), e["message"].index("Études les plus solides"))
        self.assertIn("delay", e)                                       # sonne à 7 h, comme les autres
        self.assertEqual(e["click"], "https://exemple.org/v/#mois=doi%3A10.1%2F3%2Cb,doi%3A10.1%2F1%2Cb,doi%3A10.1%2F2%2Cb")
        self.assertEqual(self.notifier(3), [])
        self.assertEqual(self.notifier(20), [])
        (self.tmp / "notifications.json").unlink()
        self.assertEqual(self.notifier(6), [])                          # trop tard dans le mois
        self.cfg["notifications"]["mensuel"]["actif"] = False
        self.assertEqual(self.notifier(1), [])

    def test_panne_ntfy_le_bilan_repart_le_lendemain(self):
        with mock.patch.object(sante, "envoyer_ntfy", side_effect=OSError("panne")):
            self.assertEqual(self.notifier(1), [])
        self.assertEqual(len(self.notifier(2)), 1)

    def test_message_toujours_sous_la_limite(self):
        beaucoup = [art(i, f"Étude {i} " + "é" * 90, "méta-analyse") for i in range(40)]
        for a in beaucoup:
            a["fiche"]["verdict"] = "é" * 300
        _, texte, cites = bilans.message(self.cfg, [], beaucoup, 12)
        self.assertLessEqual(len(texte.encode()), bilans.OCTETS)
        self.assertEqual(texte.count("méta-analyse"), len(cites))

    def test_aucune_etude_du_matin(self):
        """0 par jour : plus rien le matin, mais les bilans arrivent, et l'audio garde son nombre d'articles."""
        principal.notifs_depuis_l_appli(self.cfg, {"notif_nombre": "0", "bilan_semaine": "4", "bilan_mois": "oui"})
        self.assertEqual(self.cfg["notifications"]["nombre"], 5)
        with mock.patch.object(notifications, "aujourd_hui", lambda: dt.date(2026, 12, 12)), \
                mock.patch.object(bilans.selection, "aujourd_hui", lambda: dt.date(2026, 12, 12)):
            self.assertEqual(len(self.notifier(1)), 1)                  # le 1er janvier 2027 est un vendredi
        self.assertEqual(len(self.envois), 2, [e["title"] for e in self.envois])
        self.assertIn("de la semaine", self.envois[0]["title"])
        self.assertIn("#semaine=", self.envois[0]["click"])
        self.notifier(4)
        self.assertEqual(self.envois, [])

    def test_choix_de_l_appli(self):
        n = self.cfg["notifications"]
        avant = json.loads(json.dumps(n))
        principal.notifs_depuis_l_appli(self.cfg, {})
        principal.notifs_depuis_l_appli(self.cfg, {"notif_nombre": "999", "bilan_semaine": "9", "bilan_mois": "x", "notif_groupe": "?"})
        self.assertEqual(n, avant)                                      # rien choisi, ou valeur abîmée : config.yaml
        principal.notifs_depuis_l_appli(self.cfg, {"notif_nombre": "2", "bilan_semaine": "non", "bilan_mois": "non", "notif_groupe": "oui"})
        self.assertEqual((n["nombre"], n["format"], n["hebdo"]["actif"], n["mensuel"]["actif"]), (2, "resume", False, False))

    def test_une_seule_notification_groupee(self):
        self.cfg["notifications"].update(format="resume", mensuel={"actif": False}, score_min=-99, nombre=2)
        with mock.patch.object(bilans.selection, "aujourd_hui", lambda: dt.date(2026, 12, 12)):
            self.notifier(1)
        [e] = self.envois
        self.assertEqual(e["title"], "SciFeed Prime : 2 articles ce matin")
        self.assertIn("#matin=doi%3A", e["click"])


if __name__ == "__main__":
    unittest.main()
