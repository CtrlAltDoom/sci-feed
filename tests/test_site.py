"""Tests du site dans un vrai navigateur (Chromium, via Playwright).

Lancés par GitHub à chaque changement de code, avant la publication. En local, ils sont sautés
si Playwright n'est pas installé :  pip install playwright  puis  python -m playwright install chromium
"""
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

from veille import audio, core, site
EXEMPLE = Path(__file__).resolve().parent / "config_exemple.yaml"   # thèmes d'exemple (le config.yaml du moteur est vide)

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # pragma: no cover
    sync_playwright = None

J = lambda n: (core.aujourd_hui() - dt.timedelta(days=n)).isoformat()


def exemples():
    """Quelques articles fictifs : récents et anciens, avec ou sans fiche IA."""
    def art(i, titre, themes, ajout, resume, fiche=None):
        a = core.nouvel_article(titre=titre, themes=themes, revue="Revue fictive", date=ajout, resume=resume,
                                auteurs=["Martin A", "Durand B"], url=f"https://exemple.org/{i}")
        a["id"], a["ajoute_le"], a["fiche"] = f"demo:{i}", ajout, fiche
        return a
    fiche = {"verdict": "L'hypnose digestive en groupe double le taux de répondeurs.", "type_etude": "essai randomisé",
             "population": "120 adultes SII", "resultats_cles": ["52 % vs 27 %"], "niveau_preuve": 4, "pertinence": 5}
    return [
        art(1, "Gut-directed hypnotherapy in IBS: a randomized trial", ["sii", "hypnose"], J(0),
            "Background. We randomized adults with IBS. The word zygomorphique appears only here.", fiche),
        art(2, "Alexithymia and interoception in functional dyspepsia", ["alexithymie"], J(1),
            "Cross-sectional study of interoceptive accuracy. " * 12),
        art(3, "Exposure therapy for ARFID: an older pilot study", ["arfid_toc"], J(60),
            "Pilot study of exposure-based therapy in avoidant restrictive food intake disorder."),
    ]


class Silencieux(http.server.SimpleHTTPRequestHandler):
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
        carte.locator("summary").click()                                         # abstract chargé à la demande
        carte.locator(".abstract").wait_for()
        self.assertIn("zygomorphique", carte.locator(".abstract").text_content())
        self.assertIn("Martin A", carte.locator("details").text_content())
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
        self.assertEqual(p.evaluate("navigator.mediaSession.metadata && navigator.mediaSession.metadata.artist"), "SciFeed")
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
        p.fill("#accueil-profil", "Psychologue, douleur chronique")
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
        self.assertEqual(garde["reglages"]["profil"], "Psychologue, douleur chronique")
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
        carte.locator("summary").click()
        carte.locator(".charge-details", has_text="indisponible").wait_for()


if __name__ == "__main__":
    unittest.main()
