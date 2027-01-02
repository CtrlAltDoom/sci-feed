"""Essai (branche d'essai) : OpenRouter depuis une page web. N'affiche jamais la clé."""
import json, os, re
import requests
from playwright.sync_api import sync_playwright
K = os.environ["LLM_API_KEY"].strip()
E = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
ids = requests.get(E + "esearch.fcgi", params={"db": "pubmed", "term": '"hypnotherapy"[tiab] AND "irritable bowel syndrome"[tiab] AND hasabstract', "retmax": 20, "retmode": "json", "sort": "relevance"}).json()["esearchresult"]["idlist"]
x = requests.get(E + "efetch.fcgi", params={"db": "pubmed", "id": ",".join(ids), "retmode": "xml"}).text
res = [re.sub(r"<[^>]+>", "", " ".join(re.findall(r"<AbstractText.*?</AbstractText>", a, re.S)))[:2200] for a in x.split("<PubmedArticle>")[1:]]
src = open("web/app.js", encoding="utf-8").read()
JS = """async ([cle, modele, sys, txt, format]) => { const t = performance.now(), c = new AbortController(); setTimeout(() => c.abort(), 60000);
 try { const r = await fetch("https://openrouter.ai/api/v1/chat/completions", { method: "POST", signal: c.signal, headers: { Authorization: "Bearer " + cle, "Content-Type": "application/json" },
  body: JSON.stringify(Object.assign({ model: modele, temperature: 0.1, reasoning: { effort: "low" }, messages: [{ role: "system", content: sys }, { role: "user", content: txt }] }, format ? { response_format: { type: "json_object" } } : {})) });
  return [r.status, Math.round(performance.now() - t) / 1000, await r.text()]; } catch (e) { return [0, Math.round(performance.now() - t) / 1000, String(e)]; } }"""
SYS = """Tu réponds en français à une question, seulement d'après les résumés d'études numérotés. Rends un SEUL objet JSON : {"phrases": [{"texte": "...", "etudes": [1, 4]}], "etudes": [{"n": 1, "reponse": "oui|peut-être|mitigé|non|autre question", "citation": "..."}]}
"phrases" : 2 à 4 phrases. "etudes" : TOUTES les études. "citation" : 6 à 20 mots du résumé, recopiés à l'identique en anglais, sans coupure."""
TXT = "QUESTION : L'hypnose aide-t-elle dans le SII ?\n\n" + "\n\n".join(f"### Étude {i+1}\n{r}" for i, r in enumerate(res))
mots = lambda t: " ".join(re.findall(r"\w+", t.lower()))
with sync_playwright() as pw:
    p = pw.chromium.launch().new_page(); p.goto("https://ctrlaltdoom.github.io/sci-feed/manifest.webmanifest")
    m = requests.get("https://openrouter.ai/api/v1/models").json()["data"]
    libres = [a for a in m if a["id"].endswith(":free") and a.get("context_length", 0) >= 30000]
    for a in libres: print("LIBRE", a["id"], a["context_length"], "json" if "response_format" in a.get("supported_parameters", []) else "")
    G, N, L = "google/gemma-4-31b-it:free", "nvidia/nemotron-3.5-lightning:free", "liquid/lfm-3-1.7b:free"
    COURT = ("Réponds par un objet JSON.", 'Rends {"phrases": [{"texte": "ok", "etudes": []}], "etudes": []}')
    for nom, mod, (sy, tx), f in [("court", "openrouter/free", COURT, True), ("court", L, COURT, False), ("court", G, COURT, False), ("court", N, COURT, False),
                                  ("long", G, (SYS, TXT), False), ("long", N, (SYS, TXT), False), ("long", "openrouter/free", (SYS, TXT), False)]:
        s, d, t = p.evaluate(JS.replace("60000", "110000"), [K, mod, sy, tx, f])
        try:
            j = json.loads(t); c = j["choices"][0]["message"]["content"]; o = json.loads(c[c.index("{"):c.rindex("}") + 1])
            e = [y for y in o["etudes"] if y.get("citation")]
            ok = sum(1 for y in e if mots(y["citation"]) in mots(res[int(y["n"]) - 1]))
            print("ESSAI", nom, mod, "->", j.get("model"), s, d, "s ; etudes", len(o["etudes"]), "citations exactes", ok, "/", len(e), "|", [y["texte"] for y in o["phrases"]][:2], flush=True)
        except Exception as ex:
            print("ESSAI", nom, mod, s, d, "s ECHEC", type(ex).__name__, t.strip()[:300].replace("\n", " "), flush=True)
