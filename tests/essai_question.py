"""Essai réel (branche d'essai seulement) : vraies réponses de PubMed et de Google, dans l'appli. N'affiche jamais la clé."""
import functools, http.server, json, os, threading, time
from playwright.sync_api import sync_playwright
from veille import core, site
from veille.pipeline import charger

QUESTIONS = ["L'hypnose aide-t-elle dans le syndrome de l'intestin irritable ?",
             "L'alexithymie est-elle liée à la sévérité des troubles digestifs fonctionnels ?",
             "L'autocompassion réduit-elle la honte chez les personnes ayant un TOC ?",
             "Quels mécanismes expliquent l'hypersensibilité viscérale ?",
             "La stimulation du nerf vague soigne-t-elle l'ARFID chez l'adulte ?"]
site.construire(dict(core.charger_config(), audio={"actif": False}), articles=charger().articles)
class S(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(S, directory="site"))
threading.Thread(target=s.serve_forever, daemon=True).start()
with sync_playwright() as pw:
    n = pw.chromium.launch(); p = n.new_page(viewport={"width": 400, "height": 850})
    suivi, debut = [], {}
    p.on("request", lambda r: debut.__setitem__(r, time.time()))
    def fin(r):
        if not r.url.startswith("http://127"):
            rep = r.response()
            suivi.append((r.url.split("?")[0].rsplit("/", 1)[-1], r.method, (json.loads(r.post_data or "{}")).get("model", "") if r.method == "POST" else "", rep.status if rep else 0, round(time.time() - debut[r], 1)))
    p.on("requestfinished", fin)
    p.on("requestfailed", lambda r: suivi.append(("ECHEC", r.url.split("?")[0], r.failure)))
    p.on("pageerror", lambda e: print("ERREUR", e))
    p.goto(f"http://127.0.0.1:{s.server_address[1]}/"); p.wait_for_selector(".carte"); p.wait_for_timeout(3000)
    p.click("#question-ouvrir"); p.fill("#question-cle", os.environ["GEMINI_API_KEY"].strip()); p.click("#question-cle-garder")
    for q, loin in [(q, l) for i, q in enumerate(QUESTIONS) for l in ((False, True) if i == 1 else (False,)) if i < 2]:
        suivi.clear(); t = time.time(); p.fill("#question-texte", q); p.click("[data-question-loin]" if loin else "#question-envoyer")
        vu = None
        while p.evaluate("document.getElementById('question-envoyer').disabled") and time.time() - t < 200:
            if vu is None and p.locator("#question-corps .dos-articles li").count(): vu = time.time() - t
            p.wait_for_timeout(100)
        print(f"\n======== {"PLUS LOIN " if loin else ""}{q}\nETUDES A {vu and round(vu, 1)} s, REPONSE A {time.time() - t:.1f} s ; {suivi}")
        print(p.inner_text("#question-corps")[:9000], flush=True)
        p.wait_for_timeout(15000)
    n.close()
