"""Tests du site dans un vrai navigateur (Chromium, via Playwright).

Lancés par GitHub à chaque changement de code, avant la publication. En local, ils sont sautés
si Playwright n'est pas installé :  pip install playwright  puis  python -m playwright install chromium
"""
import base64
import datetime as dt
import functools
import http.server
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from veille import audio, core, site
EXEMPLE = Path(__file__).resolve().parent / "config_exemple.yaml"   # thèmes d'exemple (le config.yaml du moteur est vide)

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover
    sync_playwright = None

J = lambda n: (core.aujourd_hui() - dt.timedelta(days=n)).isoformat()


def exemples(fr=False):
    """Quelques articles fictifs : récents et anciens, avec ou sans fiche IA."""
    def art(i, titre, themes, ajout, resume, fiche=None):
        a = core.nouvel_article(titre=titre, themes=themes, revue="Revue fictive", date=ajout, resume=resume,
                                auteurs=["Martin A", "Durand B"], url=f"https://exemple.org/{i}")
        a["id"], a["ajoute_le"], a["fiche"] = f"demo:{i}", ajout, fiche
        return a
    fiche = {"verdict": "L'hypnose digestive en groupe double le taux de répondeurs.", "type_etude": "essai randomisé",
             "population": "120 adultes SII", "resultats_cles": ["52 % vs 27 %"], "niveau_preuve": 4, "pertinence": 5}
    resume = "Background. We randomized adults with IBS. The word zygomorphique appears only here."
    fiche["integral"] = {"points": [{"cle": "effet", "texte": "Écart de 25 points <b>", "citation": "31 (52%) | 16 (27%)", "a_verifier": ["25"]}],
                         "licence": "by", "source": "https://europepmc.org/article/PMC/PMC1", "modele": "m", "date": J(0),
                         "pmcid": "", "abstract": core.empreinte(resume)}
    return [
        art(1, "Gut-directed hypnotherapy in IBS: a randomized trial", ["sii", "hypnose"], J(0),
            resume, fiche),
        art(2, "Alexithymia and interoception in functional dyspepsia", ["alexithymie"], J(1),
            "Cross-sectional study of interoceptive accuracy. " * 12),
        art(3, "Exposure therapy for ARFID: an older pilot study", ["arfid_toc"], J(60),
            "Pilot study of exposure-based therapy in avoidant restrictive food intake disorder.",
            {"titre_court": "Côlon irritable et anxiété à l'école", "conclusion_simple": "Piste à confirmer.", "modele": "m",
             "verdict": "Gain de 77 %", "type_etude": "transversale", "a_verifier": ["77"], "niveau_preuve": 2} if fr else None),
    ]


class Silencieux(http.server.SimpleHTTPRequestHandler):
    muet = threading.Event()           # réseau présent mais muet : le serveur accepte et ne répond pas

    def do_GET(self):
        while self.muet.is_set():
            time.sleep(0.05)
        super().do_GET()

    def log_message(self, *a):
        pass


@unittest.skipIf(sync_playwright is None, "Playwright non installé (tests du site sautés)")
class TestSite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cfg = core.charger_config(EXEMPLE)
        cfg["site"] = {"jours_recents": 30, "details_par_fichier": 100}
        cfg["audio"] = {"actif": True}
        mp3 = cls.tmp / "audio"                         # un MP3 (factice) pour l'article ARFID seulement
        mp3.mkdir()
        (mp3 / "arfid.mp3").write_bytes(b"ID3" + b"\0" * 2000)
        jour = audio.jour_local(cfg).isoformat()         # et un audio du jour (factice)
        (mp3 / f"jour-{jour}.mp3").write_bytes(b"ID3" + b"\0" * 2000)
        (mp3 / "audio.json").write_text(json.dumps({
            "demo:3": {"fichier": "arfid.mp3", "jour": J(0), "empreinte": "x"},
            f"jour:{jour}": {"fichier": f"jour-{jour}.mp3", "jour": jour, "empreinte": "y", "octets": 2003,
                             "duree": 240, "titres": ["Hypnose et SII", "Alexithymie"]}}))
        with mock.patch.object(site, "SORTIE", cls.tmp / "site"), mock.patch.object(site, "ETAT", cls.tmp / "etat.json"), \
                mock.patch.object(audio, "DOSSIER", mp3):
            site.construire(cfg, articles=exemples())
        gestion = functools.partial(Silencieux, directory=str(cls.tmp / "site"))
        cls.serveur = http.server.ThreadingHTTPServer(("127.0.0.1", 0), gestion)
        threading.Thread(target=cls.serveur.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.serveur.server_address[1]}/"
        cls.pw = sync_playwright().start()
        chemin = os.environ.get("PW_CHROMIUM")          # navigateur déjà installé ailleurs (facultatif)
        cls.navigateur = cls.pw.chromium.launch(**({"executable_path": chemin} if chemin else {}))

    @classmethod
    def tearDownClass(cls):
        cls.navigateur.close()
        cls.pw.stop()
        cls.serveur.shutdown()
        cls.serveur.server_close()
        shutil.rmtree(cls.tmp)

    def setUp(self):
        self.ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850})
        self.page = self.ctx.new_page()
        self.erreurs = []
        self.page.on("pageerror", lambda e: self.erreurs.append(str(e)))
        self.page.goto(self.url)
        # premier affichage, puis archive (articles anciens) chargée juste après
        self.page.wait_for_function("document.querySelectorAll('.carte').length === 3")

    def tearDown(self):
        self.ctx.close()
        self.assertEqual(self.erreurs, [])

    def test_texte_integral_dans_la_carte_depliee(self):
        carte = self.page.locator(".carte[data-id='demo:1']")
        bloc = carte.locator(".integral")
        self.assertFalse(bloc.is_visible())                 # carte repliée : rien de plus
        carte.locator(".titre-btn").click()
        texte = bloc.inner_text()
        for attendu in ("Lu dans le texte intégral", "Écart de 25 points <b>", "chiffre à vérifier : 25", "perdus de vue", "CC BY"):
            self.assertIn(attendu, texte)
        bloc.locator("summary").click()                     # les citations s'ouvrent, sans être prises pour l'abstract
        self.page.wait_for_timeout(300)
        self.assertIn("31 (52%) | 16 (27%)", bloc.inner_text())
        self.assertNotIn("zygomorphique", bloc.inner_text())
        self.assertEqual(self.page.locator(".integral").count(), 1)

    def compteur(self):
        return self.page.text_content("#compteur")

    @staticmethod
    def deplier(carte):
        """Les cartes sont repliées par défaut : toucher le titre déplie la fiche."""
        carte.locator(".titre-btn").click()
        return carte

    def test_liste_et_details(self):
        p = self.page
        self.assertIn("3 articles", self.compteur())
        self.assertIn("double le taux", p.text_content("body"))                 # fiche IA affichée
        self.assertIn("Cross-sectional", p.text_content(".extrait"))            # extrait sans fiche
        carte = p.locator(".carte", has_text="Gut-directed")
        self.assertTrue(carte.locator(".verdict").is_hidden())                   # repliée : titre seulement
        self.assertTrue(carte.locator(".mini").is_visible())
        self.deplier(carte)
        self.assertTrue(carte.locator(".verdict").is_visible())                  # dépliée : fiche IA
        self.assertIn("↺ Non lu", carte.locator('button[data-act="lu"]').text_content())   # déplier = lu
        carte.locator("details:not(.phrases) > summary").click()                                         # abstract chargé à la demande
        carte.locator(".abstract").wait_for()
        self.assertIn("zygomorphique", carte.locator(".abstract").text_content())
        self.assertIn("Martin A", carte.locator("details:not(.phrases)").text_content())
        self.assertIn("↺ Non lu", carte.locator('button[data-act="lu"]').text_content())   # ouvert = lu

    def test_recherche_dans_les_abstracts(self):
        p = self.page
        self.assertTrue(p.locator("#recherche").is_hidden())                    # en-tête condensé : barre repliée
        p.click("#btn-recherche")
        p.fill("#recherche", "zygomorphique")                                    # mot présent seulement dans un abstract
        p.wait_for_function("document.getElementById('compteur').textContent.startsWith('1 article ')")
        self.assertIn("Gut-directed", p.text_content("#liste"))
        p.fill("#recherche", "")
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        p.fill("#recherche", "zygomorphique")
        p.wait_for_function("document.getElementById('compteur').textContent.startsWith('1 article ')")
        p.click("#btn-recherche")                                                # replier la barre efface la recherche
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        self.assertTrue(p.locator("#recherche").is_hidden())

    def test_index_de_recherche(self):
        """La recherche lit l'index (pas les abstracts), aussi hors connexion ; sans index, les abstracts."""
        p = self.page
        p.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== null")
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        demandes = []
        p.on("request", lambda r: demandes.append(r.url))
        p.click("#btn-recherche")
        attendre = lambda n: p.wait_for_function(f"document.getElementById('compteur').textContent.startsWith('{n} article') && "
                                                 "!document.getElementById('compteur').textContent.includes('dans les abstracts')")
        #   morceau de mot, auteur (début), équivalent en plusieurs mots, deux abstracts différents, mots trop éloignés
        for q, n in (("gomorphi", 1), ("duran", 3), ("trouble evitement alimentation zzz", 0), ("arfid", 1), ("avoidant restrictive", 1),
                     ("zygomorphique IBS", 1), ("zygomorphique interoceptive", 0)):
            p.fill("#recherche", q)
            attendre(n)
        self.assertTrue(any("/recherche/" in u for u in demandes))
        self.assertFalse(any("/details/" in u for u in demandes))
        p.wait_for_function("(m) => Promise.all(m.map((x) => caches.match(x))).then((r) => r.every(Boolean))",
                            arg=[u for u in demandes if "/recherche/" in u], polling=200)
        self.ctx.set_offline(True)
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        p.click("#btn-recherche")
        p.fill("#recherche", "zygomorphique")
        attendre(1)
        self.ctx.set_offline(False)

        autre = self.navigateur.new_context(service_workers="block")             # index absent : abstracts complets
        self.addCleanup(autre.close)
        q = autre.new_page()
        q.route("**/recherche/*", lambda r: r.fulfill(status=404))
        q.goto(self.url)
        q.wait_for_function("document.querySelectorAll('.carte').length === 3")
        q.click("#btn-recherche")
        q.fill("#recherche", "zygomorphique")
        q.wait_for_function("document.getElementById('compteur').textContent.startsWith('1 article ')")

    def test_hors_connexion_juste_apres_une_mise_a_jour(self):
        """Nouvelle version du service worker, puis plus de réseau avant la prochaine ouverture : les articles restent."""
        p, sw = self.page, self.tmp / "site" / "sw.js"
        def attendre(js):                     # (wait_for_function n'attend pas la réponse d'une promesse)
            fin = time.time() + 15
            while not p.evaluate(js):
                self.assertLess(time.time(), fin, js)
                p.wait_for_timeout(100)
        p.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== null")
        p.reload()
        attendre("Promise.all(['data.json', 'archive.json'].map((x) => caches.match(x))).then((r) => r.every(Boolean))")
        avant = sw.read_text(encoding="utf-8")
        self.addCleanup(sw.write_text, avant, encoding="utf-8")
        sw.write_text(avant.replace('VERSION = "veille-', 'VERSION = "essai-'), encoding="utf-8")
        p.evaluate("navigator.serviceWorker.getRegistration().then((r) => r.update()).then(() => 1)")
        attendre("caches.keys().then((k) => k.length === 1 && k[0].startsWith('essai-'))")
        Silencieux.muet.set()                 # serveur muet : la coupure vaut aussi pour le service worker tout neuf
        self.addCleanup(Silencieux.muet.clear)
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3", timeout=10000)
        Silencieux.muet.clear()

    def test_filtres_et_favoris(self):
        p = self.page
        self.assertTrue(p.locator("#themes").is_hidden())                       # puces et menus repliés
        p.click("#btn-filtres")
        p.click('#themes .chip[data-id="arfid_toc"]')
        p.wait_for_function("document.querySelectorAll('.carte').length === 1")
        self.assertIn("ARFID", p.text_content("#liste"))                         # article ancien (archive) filtrable
        p.locator('.carte .mini-fav').click()                                  # ☆ sur la carte repliée
        self.assertEqual(p.text_content("#nb-filtres"), "1")                    # filtre actif visible même replié
        p.click('#themes .chip[data-genre=""]')
        self.assertEqual(p.text_content("#nb-filtres"), "")
        p.click("#btn-filtres")
        self.assertTrue(p.locator("#themes").is_hidden())
        p.click("#btn-favoris")
        p.wait_for_function("document.querySelectorAll('.carte').length === 1")
        self.assertIn("ARFID", p.text_content("#liste"))
        self.assertEqual(p.text_content("#nb-favoris").strip(), "1")

    def test_ecouter(self):
        """Bouton « Écouter » : voix du navigateur simulée (lecture, pause, reprise, stop, abstract en anglais)."""
        p = self.page
        p.add_init_script("""
            window.__dit = [];
            const s = { _u: null, getVoices: () => [{ name: 'Google français', lang: 'fr-FR' }, { name: 'Google US English', lang: 'en-US' }],
              speak(u) { window.__dit.push([u.lang, u.text]); this._u = u;
                         setTimeout(() => { if (this._u === u) { this._u = null; u.onend && u.onend(); } }, 40); },
              cancel() { const u = this._u; this._u = null; if (u && u.onerror) u.onerror({ error: 'interrupted' }); } };
            Object.defineProperty(window, 'speechSynthesis', { value: s });
            window.SpeechSynthesisUtterance = function (t) { this.text = t; };""")
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        carte = self.deplier(p.locator(".carte", has_text="Gut-directed"))
        bouton, stop = carte.locator('button[data-act="ecouter"]'), carte.locator('button[data-act="stop"]')
        self.assertTrue(stop.is_hidden())
        bouton.click()
        self.assertIn("Pause", bouton.text_content())
        self.assertTrue(stop.is_visible())
        bouton.click()                                                            # pause
        self.assertIn("Reprendre", bouton.text_content())
        n = p.evaluate("__dit.length")
        p.wait_for_timeout(150)
        self.assertEqual(p.evaluate("__dit.length"), n)                           # silence pendant la pause
        bouton.click()                                                            # reprise jusqu'au bout
        p.wait_for_function("""() => document.querySelector('.carte[data-id="demo:1"] button[data-act="ecouter"]')
                                        .textContent.includes('Écouter')""")
        dit = " ".join(t for _, t in p.evaluate("__dit"))
        self.assertIn("double le taux", dit)
        self.assertIn("52 % vs 27 %", dit)
        self.assertTrue(stop.is_hidden())
        # sans fiche : l'abstract est chargé puis lu par une voix anglaise
        p.evaluate("__dit.length = 0")
        autre = self.deplier(p.locator(".carte", has_text="Alexithymia"))
        autre.locator('button[data-act="ecouter"]').click()
        p.wait_for_function("__dit.some(([l, t]) => l === 'en-US' && t.includes('interoceptive'))")
        autre.locator('button[data-act="stop"]').click()
        self.assertIn("Écouter", autre.locator('button[data-act="ecouter"]').text_content())

    def test_ecouter_mp3(self):
        """Fiche avec MP3 : un seul élément <audio> (lecture simulée), pas la voix du téléphone ; Stop l'arrête."""
        p = self.page
        p.add_init_script("""
            window.__dit = []; window.__joue = [];
            Object.defineProperty(window, 'speechSynthesis', { value: { getVoices: () => [], speak(u) { __dit.push(u.text); }, cancel() {} } });
            window.SpeechSynthesisUtterance = function (t) { this.text = t; };
            const P = HTMLMediaElement.prototype;
            Object.defineProperty(P, 'paused', { get() { return !this.__lit; } });
            P.play = function () { window.__lecteur = this; this.__lit = true; __joue.push(this.getAttribute('src')); this.dispatchEvent(new Event('play')); return Promise.resolve(); };
            P.pause = function () { if (!this.__lit) return; this.__lit = false; this.dispatchEvent(new Event('pause')); };
            P.load = function () {};""")
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        self.assertEqual(json.loads((self.tmp / "site" / "audio" / "audio.json").read_text())["demo:3"]["fichier"], "arfid.mp3")
        carte = self.deplier(p.locator(".carte", has_text="ARFID"))
        bouton, stop = carte.locator('button[data-act="ecouter"]'), carte.locator('button[data-act="stop"]')
        self.assertIn("🎧 Écouter", bouton.text_content())
        self.assertIn("🔊 Écouter", p.locator(".carte", has_text="Gut-directed").locator('button[data-act="ecouter"]').text_content())
        bouton.click()
        self.assertIn("Pause", bouton.text_content())
        self.assertEqual(p.evaluate("__joue"), ["audio/arfid.mp3"])
        self.assertEqual(p.evaluate("__dit"), [])                                 # pas de synthèse vocale
        self.assertEqual(p.evaluate("navigator.mediaSession.metadata && navigator.mediaSession.metadata.artist"), "SciFeed Prime")
        bouton.click()                                                            # pause, puis reprise
        self.assertIn("Reprendre", bouton.text_content())
        bouton.click()
        self.assertIn("Pause", bouton.text_content())
        stop.click()
        self.assertIn("🎧 Écouter", bouton.text_content())
        self.assertTrue(stop.is_hidden())
        self.assertEqual(p.evaluate("navigator.mediaSession.playbackState"), "none")
        self.assertEqual(p.evaluate("__lecteur.paused"), True)
        # pause depuis l'écran de verrouillage (le lecteur se met en pause tout seul), puis MP3 fini
        bouton.click()
        p.evaluate("__lecteur.pause()")
        self.assertIn("Reprendre", bouton.text_content())
        bouton.click()
        p.evaluate("__lecteur.__lit = false; __lecteur.dispatchEvent(new Event('ended'))")
        self.assertIn("🎧 Écouter", bouton.text_content())
        self.assertTrue(stop.is_hidden())
        self.assertEqual(p.evaluate("__joue.length"), 4)

    def test_audio_du_jour(self):
        """Bouton « Audio du jour » en haut de la liste : même lecteur (Pause / Reprendre / Stop), flux podcast listé."""
        p = self.page
        p.add_init_script("""
            window.__joue = [];
            const P = HTMLMediaElement.prototype;
            Object.defineProperty(P, 'paused', { get() { return !this.__lit; } });
            P.play = function () { this.__lit = true; __joue.push(this.getAttribute('src')); this.dispatchEvent(new Event('play')); return Promise.resolve(); };
            P.pause = function () { if (!this.__lit) return; this.__lit = false; this.dispatchEvent(new Event('pause')); };
            P.load = function () {};""")
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        bouton, stop = p.locator("#audio-jour"), p.locator("#audio-jour-stop")
        self.assertTrue(bouton.is_visible())
        self.assertIn("2 articles · 4 min", p.text_content("#audio-jour-info"))
        self.assertTrue(stop.is_hidden())
        bouton.click()
        self.assertIn("Pause", bouton.text_content())
        self.assertTrue(stop.is_visible())
        self.assertRegex(p.evaluate("__joue[0]"), r"^audio/jour-\d{4}-\d\d-\d\d\.mp3$")
        self.assertIn("veille du", p.evaluate("navigator.mediaSession.metadata.title"))
        bouton.click()
        self.assertIn("Reprendre", bouton.text_content())
        # une fiche avec MP3 prend la main : le bouton du jour revient à l'état de repos
        self.deplier(p.locator(".carte", has_text="ARFID")).locator('button[data-act="ecouter"]').click()
        self.assertIn("Audio du jour", bouton.text_content())
        self.assertEqual(p.evaluate("__joue[__joue.length - 1]"), "audio/arfid.mp3")
        bouton.click()
        stop.click()
        self.assertIn("🎧 Audio du jour", bouton.text_content())
        self.assertTrue(stop.is_hidden())
        self.assertIn("podcast.xml", p.inner_html("#liste-flux"))
        self.assertIn("<enclosure", (self.tmp / "site" / "podcast.xml").read_text(encoding="utf-8"))

    def test_nouveaux_et_chercher_une_version(self):
        p = self.page
        # première visite : rien n'est « nouveau » (tout le serait)
        self.assertEqual(p.locator(".badge.nouveau").count(), 0)
        self.assertTrue(p.locator("#voir-nouveaux").is_hidden())
        # visite précédente il y a deux jours, vue jusqu'aux articles d'hier
        p.evaluate("""j => { const e = JSON.parse(localStorage.getItem('veille-etat-v1'));
                             e.visite = { jour: j, avant: '', debut: 0 };
                             localStorage.setItem('veille-etat-v1', JSON.stringify(e)); }""", J(1))
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        self.assertEqual(p.locator(".badge.nouveau").count(), 1)
        self.assertIn("Gut-directed", p.locator(".carte", has=p.locator(".badge.nouveau")).text_content())
        self.assertEqual(p.text_content("#voir-nouveaux"), "1 nouveau depuis ta dernière visite")
        p.click("#voir-nouveaux")
        p.wait_for_function("document.querySelectorAll('.carte').length === 1")
        p.click("#voir-nouveaux")                                                # « Tout afficher »
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        # rouverte peu après : les mêmes restent « nouveaux » le temps de les lire
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        self.assertEqual(p.locator(".badge.nouveau").count(), 1)
        # lien Google Scholar, sur le titre de l'article
        lien = p.locator(".carte", has_text="Alexithymia").locator("a", has_text="Chercher une version")
        self.assertIn("scholar.google.com/scholar?q=Alexithymia%20and%20interoception", lien.get_attribute("href"))

    def test_ouvrir_un_article_depuis_une_notification(self):
        p, carte = self.page, lambda t: self.page.locator(".carte", has_text=t)
        place = lambda c: c.bounding_box()["y"] - p.locator(".entete").bounding_box()["height"]
        # appli fermée : article ancien (dans l'archive), alors qu'un filtre et la vue « non lus » le cachent
        p.evaluate("""() => document.querySelector('#themes [data-id="sii"]').click()""")
        p.wait_for_function("document.querySelectorAll('.carte').length === 1")
        p.goto("about:blank")
        p.goto(self.url + "#article=demo%3A3")
        vise = carte("ARFID")
        vise.locator(".extrait").wait_for()                                       # dépliée
        self.assertEqual(vise.locator(".titre-btn").get_attribute("aria-expanded"), "true")
        self.assertIn("↺ Non lu", vise.locator('button[data-act="lu"]').text_content())
        self.assertTrue(-5 <= place(vise) <= 60, place(vise))                      # juste sous l'en-tête
        self.assertEqual(p.evaluate("location.hash"), "")
        # appli déjà ouverte : seule l'adresse change
        p.set_viewport_size({"width": 400, "height": 300})
        p.evaluate("""() => document.querySelector('#themes [data-genre=""]').click()""")
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        p.evaluate("location.hash = '#article=demo%3A2'")
        carte("Alexithymia").locator(".extrait").wait_for()
        self.assertEqual(p.locator(".carte").count(), 3)                          # à sa place, les autres restent là
        carte("Alexithymia").locator('button[data-act="masquer"]').click()        # « Pas intéressé » la retire bien
        p.wait_for_function("document.querySelectorAll('.carte').length === 2")
        # article inconnu : on le dit, sans erreur ; adresse abîmée aussi
        for h in ("demo%3Aabsent", "%E0%A4%A"):
            p.evaluate("(h) => { location.hash = '#article=' + h; }", h)
            p.locator("#annonce", has_text="pas encore arrivé").wait_for()

    def test_choix_des_notifications_avec_d_anciennes_donnees(self):
        """Données gardées en mémoire, d'avant ce réglage : les choix s'affichent quand même."""
        p = self.page
        donnees = p.evaluate("fetch('data.json').then((r) => r.json())")
        donnees["meta"].pop("notifs_choix")
        p.route("**/data.json", lambda r: r.fulfill(json=donnees))
        p.reload(); p.wait_for_selector(".carte")
        p.click("#perso-ouvrir"); p.click("#sec-notifs summary")
        self.assertTrue(p.is_visible("#notifs-nombre"))
        self.assertEqual((p.input_value("#notifs-nombre"), p.input_value("#notifs-semaine")), ("5", "6"))

    def test_ouvrir_la_liste_d_un_bilan(self):
        """Toucher le bilan du mois : ses articles seulement, dans son ordre, sans les marquer comme lus."""
        p = self.page
        p.goto("about:blank")
        p.goto(self.url + "#mois=demo%3A3,demo%3A1,demo%3Aabsent")
        p.locator("#selection-nom").wait_for()                                      # attend aussi l'archive
        self.assertEqual(p.evaluate("[...document.querySelectorAll('.carte')].map((c) => c.dataset.id)"), ["demo:3", "demo:1"])
        self.assertEqual(p.inner_text("#selection-nom"), "Bilan du mois")
        self.assertIn("2 non lus", p.inner_text("#compteur"))
        p.click("#selection-fermer")
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        self.assertTrue(p.is_hidden("#retour-selection"))
        p.evaluate("location.hash = '#semaine=demo%3A2'")
        p.wait_for_function("document.querySelectorAll('.carte').length === 1")
        p.evaluate("location.hash = '#mois=demo%3Aabsent'")
        p.locator("#annonce", has_text="pas encore arrivés").wait_for()

    def test_partager_et_demander_a_l_ia(self):
        p = self.page
        # partage espionné (navigator.share) ; presse-papiers et ouverture de Gemini interceptés
        p.evaluate("""() => { window.__partage = null; window.__copie = null; window.__ouvert = null;
            navigator.share = (d) => { window.__partage = d; return Promise.resolve(); };
            navigator.clipboard.writeText = (t) => { window.__copie = t; return Promise.resolve(); };
            window.open = (u) => { window.__ouvert = u; return null; }; }""")
        carte = self.deplier(p.locator(".carte", has_text="Gut-directed"))
        carte.locator('button[data-act="partager"]').click()
        p.wait_for_function("window.__partage !== null")
        d = p.evaluate("window.__partage")
        self.assertEqual(d["title"], "Gut-directed hypnotherapy in IBS: a randomized trial")
        for morceau in ("Martin A, Durand B · Revue fictive", "Résumé IA : L'hypnose digestive", "• 52 % vs 27 %",
                        "https://exemple.org/1"):
            self.assertIn(morceau, d["text"])
        self.assertNotIn("zygomorphique", d["text"])                 # pas d'abstract dans le partage
        carte.locator('button[data-act="ia"]').click()
        p.wait_for_function("window.__ouvert !== null")
        self.assertEqual(p.evaluate("window.__ouvert"), "https://gemini.google.com/app")
        q = p.evaluate("window.__copie")
        self.assertIn("de façon critique", q)
        self.assertIn("zygomorphique", q)                            # l'abstract est joint à la question
        self.assertIn("Question copiée", p.text_content("#annonce"))
        # sans feuille de partage (ordinateur) : le texte est copié
        p.evaluate("() => { navigator.share = undefined; window.__copie = null; }")
        carte.locator('button[data-act="partager"]').click()
        p.wait_for_function("window.__copie !== null")
        self.assertIn("Article copié", p.text_content("#annonce"))

    def test_fond_ecran(self):
        """Photo choisie dans Personnaliser : gardée sur l'appareil, thème sombre forcé, cartes lisibles."""
        p = self.page
        clair = p.evaluate("getComputedStyle(document.body).color")
        p.click("#perso-ouvrir")
        p.click("#sec-apparence > summary")                                        # rubrique repliée
        p.click("#fond-ouvrir")                                                    # sous-menu
        png = Path(self.tmp) / "fond.png"
        if not png.exists():
            import base64
            png.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="))
        p.set_input_files("#fond-fichier", str(png))
        p.wait_for_function("document.documentElement.classList.contains('fond-actif')")
        self.assertIn("enregistrée", p.inner_text("#fond-message"))
        self.assertNotEqual(p.evaluate("getComputedStyle(document.body).color"), clair)    # thème sombre forcé
        self.assertIn("rgba", p.evaluate("getComputedStyle(document.querySelector('.carte')).backgroundColor"))
        p.fill("#fond-voile", "60")
        p.dispatch_event("#fond-voile", "input")
        p.reload()                                                                  # gardée après rechargement
        p.wait_for_function("document.documentElement.classList.contains('fond-actif')")
        self.assertEqual(p.evaluate("getComputedStyle(document.getElementById('fond-ecran')).getPropertyValue('--voile')").strip(), "0.60")
        self.assertNotIn("fond", json.dumps(p.evaluate("JSON.parse(localStorage.getItem('veille-etat-v1') || '{}')")))  # pas synchronisé
        self.assertTrue(p.evaluate("document.documentElement.classList.contains('verre')"))   # verre dépoli par défaut
        p.click("#perso-ouvrir")
        self.assertIn("Ma photo", p.inner_text("#apparence-resume"))              # visible rubrique repliée
        p.click("#sec-apparence > summary")
        p.click("#fond-ouvrir")
        p.click("[data-style='classique']")
        self.assertFalse(p.evaluate("document.documentElement.classList.contains('verre')"))
        p.click("[data-fond='bleu-nuit']")                                         # image fournie avec le site
        self.assertIn("fond-bleu-nuit.webp", p.evaluate("document.getElementById('fond-ecran').style.backgroundImage"))
        self.assertEqual(p.evaluate("fetch('fond-bleu-nuit.webp').then((r) => r.status)"), 200)
        p.click("[data-fond='aucun']")
        self.assertFalse(p.evaluate("document.documentElement.classList.contains('fond-actif')"))
        self.assertEqual(p.evaluate("getComputedStyle(document.body).color"), clair)
        self.assertEqual(self.erreurs, [])

    def test_reglages_repliables(self):
        """Réglages : rubriques repliées (vue d'ensemble), plus d'accès établissement / proxy."""
        p = self.page
        p.click("#perso-ouvrir")
        sections = p.locator("#perso details.perso-section")
        self.assertGreaterEqual(sections.count(), 4)
        self.assertEqual(p.locator("#perso details.perso-section[open]").count(), 0)
        self.assertTrue(p.locator("#sync-jeton").is_hidden())
        self.assertIn("non configurée", p.inner_text("#sync-resume"))
        self.assertIn("Aucun", p.inner_text("#apparence-resume"))
        p.click("#sec-sync > summary")
        self.assertTrue(p.locator("#sync-jeton").is_visible())
        self.assertEqual(p.locator("#acces-nom, #acces-domaine, #acces-prefixe").count(), 0)
        texte = p.inner_text("#perso")
        self.assertNotIn("OpenAthens", texte)
        self.assertNotIn("établissement", texte)
        p.keyboard.press("Escape")
        self.assertNotIn("établissement", p.inner_text("#liste"))

    def test_mes_sujets(self):
        """Ajouter un sujet depuis Filtres, le voir filtrer (abstracts compris), le modifier, le supprimer."""
        p = self.page
        p.click("#btn-filtres")
        p.click("#chips-bascule")                                                # Tout afficher
        p.click('[data-act="ajouter-sujet"]')
        p.fill("#sujet-nom", "Intéro")
        p.fill("#sujet-mots", "interoceptive accuracy, zygomorph*")              # 2e mot : seulement dans un abstract
        p.wait_for_function("/2 articles/.test(document.getElementById('sujet-apercu').textContent)")
        self.assertIn("seulement les articles déjà collectés", p.inner_text("#sujet-collecte"))   # pas de synchro ici
        p.click("#sujet-enregistrer")
        p.wait_for_function("document.querySelectorAll('.carte').length === 2")  # nouveau sujet sélectionné d'emblée
        puce = p.locator('#themes .chip[data-id="m_intero"]')
        self.assertEqual(puce.get_attribute("aria-pressed"), "true")
        self.assertIn("Intéro", p.locator(".carte .tags").first.text_content())   # étiquette sur les cartes
        garde = p.evaluate("JSON.parse(localStorage.getItem('veille-etat-v1'))")
        self.assertIn("m_intero", garde["sujets"])
        self.assertIn("zygomorph*", json.loads(garde["sujets"]["m_intero"])["mots"])
        # mode « Modifier » : masquer une puce de collecte, puis ouvrir et supprimer le sujet
        p.click('[data-act="gerer"]')
        p.click('#themes .chip[data-id="hypnose"]')
        self.assertIn("cachee", p.locator('#themes .chip[data-id="hypnose"]').get_attribute("class"))
        p.click('#themes .chip[data-id="hypnose"]')                              # remise
        self.assertNotIn("cachee", p.locator('#themes .chip[data-id="hypnose"]').get_attribute("class"))
        p.click('#themes .chip[data-id="m_intero"]')
        self.assertEqual(p.input_value("#sujet-mots"), "interoceptive accuracy, zygomorph*")
        p.click("#sujet-supprimer")
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        self.assertEqual(p.locator('#themes .chip[data-id="m_intero"]').count(), 0)
        # aussi depuis les réglages
        p.click("#perso-ouvrir")
        p.click("#sec-sujets > summary")
        p.click("#sujet-ajouter")
        p.fill("#sujet-nom", "ARFID bis")
        p.fill("#sujet-mots", "avoidant restrictive")
        p.click("#sujet-enregistrer")
        p.wait_for_function("document.getElementById('perso').open")             # retour aux réglages
        self.assertIn("ARFID bis", p.inner_text("#perso-puces"))
        self.assertIn("1 à moi", p.inner_text("#sujets-resume"))

    def test_coffre_prive(self):
        """Synchronisation par le coffre privé : l'ancien gist est recopié sans rien perdre, une clé
        « classique » est refusée, un conflit entre deux appareils est refusionné."""
        import base64
        p = self.page
        coffre = {"fichier": None, "sha": 0, "puts": [], "conflit": 1, "jetons": set()}
        gist = {"favoris": {"demo:3": 1}, "lus": {"demo:2": 1}, "horo": {"favoris|demo:3": 5, "lus|demo:2": 5}}
        def api(route):
            req, url = route.request, route.request.url
            coffre["jetons"].add(req.headers.get("authorization"))
            ok = lambda corps, statut=200: route.fulfill(status=statut, content_type="application/json", body=json.dumps(corps))
            if "/gists/abc" in url:
                return ok({"files": {"veille-synchro.json": {"content": json.dumps(gist)}}})
            if url.endswith("/repos/moi/sci-feed-donnees"):
                return ok({"private": True})
            if "/contents/veille-synchro.json" in url:
                if req.method == "GET":
                    if coffre["fichier"] is None:
                        return ok({"message": "Not Found"}, 404)
                    return ok({"sha": f"s{coffre['sha']}", "content": base64.b64encode(coffre["fichier"].encode()).decode()})
                corps = json.loads(req.post_data)
                if coffre["conflit"]:                  # un autre appareil a écrit entre-temps
                    coffre["conflit"] -= 1
                    coffre["fichier"], coffre["sha"] = json.dumps({"favoris": {"demo:1": 1}, "horo": {"favoris|demo:1": 7}}), 1
                    return ok({"message": "conflict"}, 409)
                self.assertEqual(corps.get("sha"), f"s{coffre['sha']}" if coffre["sha"] else None)
                coffre["fichier"] = base64.b64decode(corps["content"]).decode("utf-8")
                coffre["sha"] += 1
                coffre["puts"].append(corps["message"])
                return ok({"content": {"sha": f"s{coffre['sha']}"}})
            return ok({"message": "Not Found"}, 404)
        self.ctx.route("https://api.github.com/**", api)
        p.evaluate("localStorage.setItem('veille-sync-v1', JSON.stringify({jeton: 'ghp_ancienne', gist: 'abc'}))")
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        p.click("#perso-ouvrir")
        p.click("#sec-sync > summary")
        self.assertTrue(p.locator("#sync-ancien").is_visible())                 # appareil encore sur le gist
        self.assertTrue(p.locator("#sync-jeton").is_visible())
        self.assertIn("visibility=private", p.get_attribute("#coffre-creer", "href"))
        cle = p.get_attribute("#coffre-cle", "href")
        self.assertIn("expires_in=none", cle)
        self.assertIn("contents=write", cle)
        self.assertNotIn("gist", cle)
        # clé classique refusée (elle ouvrirait tout le compte)
        p.fill("#sync-jeton", "ghp_" + "a" * 36)
        p.fill("#sync-depot", "moi/sci-feed-donnees")
        p.click("#sync-connecter")
        self.assertIn("classique", p.inner_text("#sync-statut"))
        p.fill("#sync-jeton", "github_pat_" + "b" * 40)
        p.click("#sync-connecter")
        p.wait_for_function("/Coffre privé · synchronisé/.test(document.getElementById('sync-statut').textContent)")
        envoye = json.loads(coffre["fichier"])
        self.assertEqual(sorted(k for k, v in envoye["favoris"].items() if v), ["demo:1", "demo:3"])   # gist + autre appareil
        self.assertEqual(envoye["lus"].get("demo:2"), 1)
        self.assertEqual(coffre["puts"], ["Synchronisation de l'appli"])
        cfg = p.evaluate("JSON.parse(localStorage.getItem('veille-sync-v1'))")
        self.assertEqual(cfg["mode"], "coffre")
        self.assertNotIn("ancien", cfg)                                          # ancien gist oublié (resté sur GitHub)
        self.assertNotIn("ghp_ancienne", json.dumps(cfg))
        self.assertTrue(p.locator("#sync-ancien").is_hidden())
        self.assertIn("moi/sci-feed-donnees", p.inner_text("#sync-ou"))
        # rien de neuf : pas de commit inutile
        p.click("#sync-maintenant")
        p.wait_for_function("/synchronisé/.test(document.getElementById('sync-statut').textContent)")
        p.wait_for_timeout(300)
        self.assertEqual(len(coffre["puts"]), 1)
        self.assertNotIn("Bearer ghp_" + "a" * 36, coffre["jetons"])

    def test_accueil_nouvelle_veille(self):
        """Nouvelle veille (aucun thème dans config.yaml) : écran d'accueil, profil, thème, mot-clé de tri."""
        donnees = json.loads((self.tmp / "site" / "data.json").read_text(encoding="utf-8"))
        donnees["meta"]["themes"], donnees["meta"]["etiquettes"] = [], []
        ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850})
        ctx.route("**/data.json*", lambda r: r.fulfill(content_type="application/json", body=json.dumps(donnees)))
        p = ctx.new_page()
        p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        p.goto(self.url)
        p.wait_for_selector("#accueil[open]")
        self.assertTrue(p.locator("#accueil-fini").is_disabled())               # au moins un thème d'abord
        self.assertTrue(p.locator("#accueil-coffre").is_visible())
        p.fill("#accueil-profil", "Kinésithérapeute, douleur chronique")
        p.click("#accueil-ajouter-theme")
        self.assertEqual(p.inner_text("#sujet-titre"), "Nouveau thème de recherche")
        p.fill("#sujet-nom", "Hypnose")
        p.fill("#sujet-mots", "hypnotherap*, hypnosis")
        p.click("#sujet-enregistrer")
        p.wait_for_selector("#accueil[open]")                                   # retour à l'accueil
        self.assertIn("Hypnose", p.inner_text("#accueil-themes"))
        p.click("#accueil-ajouter-mot")
        self.assertEqual(p.inner_text("#sujet-titre"), "Nouveau mot-clé de tri")
        self.assertIn("ne cherche pas de nouveaux articles", p.inner_text("#sujet-collecte"))
        p.fill("#sujet-nom", "Essais")
        p.fill("#sujet-mots", "randomized")
        p.click("#sujet-enregistrer")
        p.wait_for_selector("#accueil[open]")
        self.assertIn("Essais", p.inner_text("#accueil-mots"))
        p.click("#accueil-fini")
        self.assertFalse(p.locator("#accueil").evaluate("d => d.open"))
        garde = p.evaluate("JSON.parse(localStorage.getItem('veille-etat-v1'))")
        self.assertEqual(sorted(garde["sujets"]), ["k_essais", "m_hypnose"])
        self.assertEqual(garde["reglages"]["profil"], "Kinésithérapeute, douleur chronique")
        # le mot-clé de tri filtre parmi les articles (titre « randomized trial ») et s'affiche sur la carte
        p.click("#btn-filtres")
        p.click("#chips-bascule")
        self.assertIn("mes mots-clés", p.inner_text("#themes").lower())
        p.click('#themes .chip[data-id="k_essais"]')
        p.wait_for_function("document.querySelectorAll('.carte').length === 1")
        self.assertIn("Essais", p.locator(".carte .tags").first.text_content())
        # le serveur ne collecte que les thèmes (m_…), jamais les mots-clés de tri (k_…)
        from veille import sujets
        self.assertEqual([t["id"] for t in sujets.depuis_etat(garde)], ["m_hypnose"])
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length >= 1")
        self.assertFalse(p.locator("#accueil").evaluate("d => d.open"))          # déjà configurée : plus d'accueil
        ctx.close()

    def test_installer_comme_une_application(self):
        """Android : installation directe, proposée une seule fois ; iPhone : les gestes ; déjà installée : plus rien."""
        def page(ua, avant=""):
            ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, service_workers="block", user_agent=ua)
            self.addCleanup(ctx.close)
            p = ctx.new_page()
            p.on("pageerror", lambda e: self.erreurs.append(str(e)))
            if avant:
                p.add_init_script(avant)
            p.goto(self.url); p.wait_for_selector(".carte")
            return p
        p = page("Mozilla/5.0 (Linux; Android 15) Chrome/140 Mobile")
        self.assertTrue(p.locator("#propose-appli").is_visible())
        p.evaluate("""() => { const e = new Event('beforeinstallprompt', { cancelable: true }); window.demandes = 0;
            e.prompt = async () => { window.demandes++; }; e.userChoice = Promise.resolve({ outcome: 'accepted' }); window.dispatchEvent(e); }""")
        p.click("#propose-oui")
        self.assertEqual(p.evaluate("window.demandes"), 1)
        p.evaluate("window.dispatchEvent(new Event('appinstalled'))")
        self.assertIn("installé", p.inner_text("#annonce"))
        p.reload(); p.wait_for_selector(".carte")
        self.assertTrue(p.locator("#propose-appli").is_hidden())
        p = page("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari/604.1")
        p.click("#propose-oui")
        self.assertTrue(p.locator("#appli-iphone").is_visible())
        self.assertFalse(p.locator("#appli-android").is_visible() or p.locator("#appli-direct").is_visible())

        p = page("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)", "Object.defineProperty(navigator, 'standalone', { value: true })")
        self.assertTrue(p.locator("#propose-appli").is_hidden())
        p.click("#perso-ouvrir")
        self.assertTrue(p.locator("#sec-appli").is_hidden())
        p = page("Mozilla/5.0 (Windows NT 10.0) Chrome/140")                     # ordinateur : dans les réglages seulement
        self.assertTrue(p.locator("#propose-appli").is_hidden())
        self.assertEqual(self.erreurs, [])

    def test_nouveautes_depuis_le_debut(self):
        """Point sur le rouage jusqu'à la première lecture ; chaque session se déplie, de la dernière à la toute première."""
        ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, service_workers="block")
        self.addCleanup(ctx.close)
        p = ctx.new_page()
        p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        p.goto(self.url)
        p.wait_for_selector("#perso-ouvrir.a-du-neuf")
        p.click("#perso-ouvrir"); p.click("#sec-histoire > summary")
        p.wait_for_selector("#perso-ouvrir:not(.a-du-neuf)", state="attached")
        sessions = p.locator(".histoire")
        self.assertEqual(p.locator(".histoire li:visible").count(), 0)
        sessions.last.locator("summary").click()
        self.assertIn("Première version", sessions.last.inner_text())
        dates = [s["date"] for s in json.loads((Path(__file__).parent.parent / "web" / "histoire.json").read_text(encoding="utf-8"))["sessions"]]
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertEqual(self.erreurs, [])

    def test_masquer_les_etudes_pas_encore_relues(self):
        """Étiquette claire ; réglage gardé : cache ces études partout, sauf favoris et choix explicite du type."""
        ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, service_workers="block")
        self.addCleanup(ctx.close)
        p = ctx.new_page()
        p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        donnees = json.loads((self.tmp / "site" / "data.json").read_text(encoding="utf-8"))
        ident = donnees["articles"][1]["id"]
        donnees["articles"][1]["preprint"] = True
        p.route("**/data.json*", lambda r: r.fulfill(json=donnees))
        p.goto(self.url); p.wait_for_selector(".carte")
        carte = p.locator(f".carte[data-id='{ident}']")
        self.assertIn("preprint · non relu", carte.locator(".badge.pp").text_content())
        p.click("#perso-ouvrir"); p.click("#sec-sources > summary")
        self.assertFalse(p.is_checked("#sans-preprints"))
        p.check("#sans-preprints")
        self.assertEqual(carte.count(), 0)
        p.reload(); p.wait_for_selector(".carte")
        self.assertEqual(carte.count(), 0)                                     # gardé d'une fois sur l'autre
        choisir = lambda v: p.evaluate("(v) => { const s = document.getElementById('f-type'); s.value = v; s.dispatchEvent(new Event('change')); }", v)
        choisir("preprint")
        self.assertEqual(carte.count(), 1)
        carte.locator("[data-act=fav]").first.click()
        choisir("")
        self.assertEqual(carte.count(), 1)                                     # un favori reste visible
        self.assertEqual(self.erreurs, [])

    def test_reglages_notifications_et_bases(self):
        """Réglages : canal ntfy gardé dans l'état partagé (lu par la veille), essai, et bases interrogées."""
        from veille import __main__ as principal, notifications
        ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, service_workers="block")
        self.addCleanup(ctx.close)
        p, envois, coffre = ctx.new_page(), [], {}
        p.on("pageerror", lambda e: self.erreurs.append(str(e)))
        ok = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*, authorization", "Access-Control-Allow-Methods": "*"}
        ctx.route("https://ntfy.sh/**", lambda r: (envois.append(json.loads(r.request.post_data)), r.fulfill(json={}, headers=ok)))
        def github(r):
            if r.request.method == "OPTIONS":
                return r.fulfill(status=204, headers=ok)
            if r.request.method == "PUT":
                coffre["c"] = json.loads(r.request.post_data)["content"]
                return r.fulfill(json={"content": {"sha": "s"}}, headers=ok)
            if "/contents/" in r.request.url:
                return r.fulfill(json={"sha": "s", "content": coffre["c"]}, headers=ok) if "c" in coffre else r.fulfill(status=404, json={}, headers=ok)
            r.fulfill(json={"private": True, "permissions": {"push": True}}, headers=ok)
        ctx.route("https://api.github.com/**", github)
        p.goto(self.url)
        p.wait_for_selector(".carte")
        p.click("#perso-ouvrir")
        p.click("#sec-sources summary")
        for nom in ("PubMed", "Europe PMC", "OpenAlex", "ClinicalTrials.gov"):
            self.assertIn(nom, p.inner_text("#sources-liste"))
        self.assertIn("HAL", p.inner_text("#sources-liste"))
        p.click("#sec-ia summary")                                               # clé IA : l'appli guide vers le secret GitHub
        self.assertTrue(p.locator("#ia-guide").is_hidden())
        p.click('[data-ia="MISTRAL_API_KEY"]')
        self.assertEqual(p.inner_text("#ia-secret"), "MISTRAL_API_KEY")
        self.assertIn("mistral.ai", p.get_attribute("#ia-obtenir", "href"))
        p.click('[data-ia="AUTRE_API_KEY"]')                                     # un service de plus, au choix
        p.fill("#ia-url", "https://api.exemple.com/v1"); p.fill("#ia-modele", "grand-modele"); p.press("#ia-modele", "Tab")
        self.assertIn("Service enregistré", p.inner_text("#ia-message"))
        premier = p.locator("#ia-liste b").nth(0).inner_text()
        while p.locator('[data-ia-monter="MISTRAL_API_KEY"]').count():           # Mistral passe en tête
            p.click('[data-ia-monter="MISTRAL_API_KEY"]')
        self.assertEqual(p.locator("#ia-liste b").all_inner_texts()[:2], ["Mistral", premier])
        p.click("#sec-notifs summary")
        self.assertTrue(p.locator("#notifs-sync").is_visible())                  # pas de coffre : rien à créer
        self.assertTrue(p.locator("#notifs-creer").is_disabled())
        p.click("#sec-sync summary")
        p.fill("#sync-jeton", "github_pat_" + "a" * 40); p.fill("#sync-depot", "moi/sci-feed-donnees")
        p.click("#sync-connecter")
        p.wait_for_function("!document.getElementById('notifs-creer').disabled")
        p.click("#notifs-creer")
        p.wait_for_function("/Canal enregistré/.test(document.getElementById('notifs-message').textContent)")
        canal = p.inner_text("#notifs-canal")
        self.assertRegex(canal, r"^veilleuse-[a-z2-9]{12}$")
        p.click("#notifs-essai")
        p.wait_for_function("/Envoyé/.test(document.getElementById('notifs-message').textContent)")
        self.assertEqual(envois[0]["topic"], canal)
        # ce qui est reçu : réglages de départ de la veille, puis choix gardés dans l'état partagé
        self.assertEqual(p.input_value("#notifs-nombre"), "5")
        self.assertEqual(p.input_value("#notifs-semaine"), "6")
        self.assertFalse(p.is_checked("#notifs-mois"))
        p.select_option("#notifs-nombre", "0"); self.assertTrue(p.is_disabled("#notifs-groupe"))
        p.select_option("#notifs-nombre", "3"); p.check("#notifs-groupe"); p.select_option("#notifs-semaine", "non"); p.check("#notifs-mois")
        reg = p.evaluate("JSON.parse(localStorage.getItem(Object.keys(localStorage).find((k) => k.startsWith('veille-etat')))).reglages")
        cfg = {"notifications": {"nombre": 5, "hebdo": {"actif": True, "jour": 6}}}
        principal.notifs_depuis_l_appli(cfg, reg)
        self.assertEqual(cfg["notifications"], {"nombre": 3, "quotidiennes": True, "format": "resume",
                                                "hebdo": {"actif": False, "jour": 6}, "mensuel": {"actif": True}})
        # article sans fiche : « cette nuit », ou « en cours » juste après l'installation ; sans clé IA, aucune promesse
        donnees = json.loads((self.tmp / "site" / "data.json").read_text(encoding="utf-8"))
        donnees["articles"] = [dict({k: v for k, v in a.items() if k != "fiche"}, resume="Background.") for a in donnees["articles"][:1]]
        p.route("**/data.json*", lambda r: r.fulfill(json=donnees))
        for ia, route, attendu in ((True, "", "prévue cette nuit"), (True, dt.datetime.now(dt.timezone.utc).isoformat(), "en cours de création"), (False, "", "aucune clé IA")):
            donnees["meta"].update(ia=ia, fiches_en_route=route)
            p.reload(); p.wait_for_selector(".carte")
            self.assertIn(attendu, p.locator(".carte p.attente").first.text_content())
        # la veille lit ce canal dans le coffre ; un nom abîmé est ignoré
        etat = json.loads(base64.b64decode(coffre["c"]))
        for e, attendu in ((etat, canal), ({"reglages": {"canal": "a b", "preprints": "non"}}, "ancien"), (None, "ancien")):
            with mock.patch.dict(os.environ, {"NTFY_TOPIC": "ancien", "GITHUB_ACTIONS": ""}), \
                    mock.patch.object(notifications, "etat_configure", lambda: True), mock.patch.object(notifications, "etat_appli", lambda: e):
                cfg = core.charger_config(EXEMPLE)
                avant = [f["cle_env"] for f in cfg["ia"]["fournisseurs"]]
                principal.reglages_depuis_l_appli(cfg)
                self.assertEqual(os.environ["NTFY_TOPIC"], attendu)
                self.assertEqual(bool(cfg["notifications"].get("sans_preprints")), bool(e) and e is not etat)
                apres = [f["cle_env"] for f in cfg["ia"]["fournisseurs"]]       # l'ordre des services IA choisi dans l'appli
                self.assertEqual(apres, ["MISTRAL_API_KEY"] + [c for c in avant if c != "MISTRAL_API_KEY"] + ["AUTRE_API_KEY"] if e is etat else avant)

    def test_carte_repliee_en_francais(self):
        """Carte repliée : titre français et conclusion ; dépliée : titre original et signalements."""
        ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, service_workers="block")
        self.addCleanup(ctx.close)
        p = ctx.new_page()
        p.route("**/data.json", lambda r: r.fulfill(json={"meta": {"themes": [{"id": "sii", "nom": "SII"}], "etiquettes": []}, "articles": [
            exemples(True)[2], exemples()[1]]}))
        p.goto(self.url)
        carte = p.locator(".carte").filter(has_text="Côlon irritable")
        self.assertEqual(carte.locator("h2").text_content(), "Côlon irritable et anxiété à l'école")
        self.assertTrue(carte.locator(".apercu").is_visible())
        self.assertTrue(carte.locator(".titre-vo").is_hidden())
        self.assertIn("chiffre à vérifier", carte.locator(".mini").text_content())
        self.deplier(carte)
        self.assertIn("Exposure therapy for ARFID", carte.locator(".titre-vo").inner_text())
        self.assertIn("un lien, pas une preuve de cause", carte.locator(".prudence").inner_text())
        self.assertIn("absent de l'abstract : 77", carte.locator(".prudence").inner_text())
        # recherche sans accents, et équivalents anglais / français
        p.click("#btn-recherche")
        for q, n in (("colon irritable", 1), ("IBS", 1), ("anxiete ecole", 1), ("dyspepsie", 1), ("dyspepsia alexithymie", 1), ("anx", 1), ("zebre", 0)):
            p.fill("#recherche", q)
            p.wait_for_function("(n) => document.getElementById('compteur').textContent.startsWith(n + ' article ')", arg=n)

    def test_methode_et_conclusion_a_verifier(self):
        """Méthode : faits rapportés ou non dans l'abstract ; alerte avec sa citation, échappée ; ancienne note muette."""
        ctx = self.navigateur.new_context(viewport={"width": 400, "height": 850}, service_workers="block")
        self.addCleanup(ctx.close)
        p = ctx.new_page()
        a = exemples()[0]
        a["methode"] = {"oui": ["tirage", "effectif"], "non": ["aveugle"], "nr": ["preenregistrement", "inconnu"]}
        a["fiche"].update(qualite_methodo="élevée", alerte_conclusion="No difference <b>was</b> found (p = 0.16)")
        p.route("**/data.json", lambda r: r.fulfill(json={"meta": {"themes": [{"id": "sii", "nom": "SII"}], "etiquettes": []}, "articles": [a]}))
        p.goto(self.url)
        carte = p.locator(".carte").first
        self.assertIn("conclusion à vérifier", carte.locator(".mini").text_content())
        self.deplier(carte)
        self.assertIn("No difference <b>was</b> found (p = 0.16)", carte.locator(".prudence").inner_text())
        texte = carte.locator(".methode").inner_text()
        self.assertIn("Rapporté dans l'abstract : tirage au sort, effectif", texte)
        self.assertIn("Précisé par les auteurs : pas d'aveugle", texte)
        self.assertIn("Non rapporté dans l'abstract : enregistrement du protocole (à chercher", texte)
        self.assertNotIn("élevée", carte.inner_text())
        if os.environ.get("CAPTURE"):
            p.screenshot(path=os.environ["CAPTURE"])

    def test_tout_lu_annuler(self):
        p = self.page
        self.deplier(p.locator(".carte", has_text="Alexithymia"))                  # un article lu avant
        p.click("#tout-lu")
        p.wait_for_function("document.getElementById('compteur').textContent.includes('0 non lu')")
        self.assertIn("2 articles marqués comme lus", p.inner_text("#annonce"))
        p.click("#annonce button")
        p.wait_for_function("document.getElementById('compteur').textContent.includes('2 non lus')")
        etat = p.evaluate("JSON.parse(localStorage.getItem('veille-etat-v1'))")
        self.assertEqual(list(etat["lus"]), ["demo:2"])
        self.assertEqual([k for k in etat["horo"] if k.startswith("lus|")], ["lus|demo:2"])

    def test_reseau_muet(self):
        """Réseau présent mais muet (métro) : l'appli s'ouvre avec ce qu'elle a, au lieu d'un écran vide."""
        p = self.page
        p.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== null")
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        p.wait_for_function("Promise.all(['data.json', 'app.js', './'].map((f) => caches.match(f))).then((l) => l.every(Boolean))", polling=200)
        Silencieux.muet.set()
        try:
            debut = time.monotonic()
            p.reload(wait_until="commit", timeout=8000)
            p.wait_for_function("document.querySelectorAll('.carte').length >= 2", timeout=8000)
            self.assertLess(time.monotonic() - debut, 5)
        finally:
            Silencieux.muet.clear()

    def test_hors_connexion(self):
        p = self.page
        p.wait_for_function("navigator.serviceWorker && navigator.serviceWorker.controller !== null")
        p.reload()                                                                 # 2e visite : tout passe par le cache
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        p.wait_for_function("caches.match('data.json').then(Boolean)", polling=200)
        self.ctx.set_offline(True)
        p.reload()
        p.wait_for_function("document.querySelectorAll('.carte').length === 3")
        carte = self.deplier(p.locator(".carte", has_text="Alexithymia"))         # abstract jamais ouvert : message clair
        carte.locator("details:not(.phrases) > summary").click()
        carte.locator(".charge-details", has_text="indisponible").wait_for()


if __name__ == "__main__":
    unittest.main()
