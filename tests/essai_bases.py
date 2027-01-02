import json
from playwright.sync_api import sync_playwright
U = {"europepmc": "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=hypnosis&format=json&resultType=core&pageSize=25",
 "openalex": "https://api.openalex.org/works?filter=title_and_abstract.search:%28%22hypnosis%22%20OR%20%22hypnotherapy%22%29%20AND%20%28%22irritable%20bowel%22%29,is_paratext:false&per-page=25&select=id,doi,display_name,publication_year,type,is_retracted",
 "hal": "https://api.archives-ouvertes.fr/search/?q=hypnose&wt=json&rows=10",
 "clinicaltrials": "https://clinicaltrials.gov/api/v2/studies?query.term=hypnosis%20AND%20IBS&pageSize=5&countTotal=true&format=json",
 "scholar": "https://api.semanticscholar.org/graph/v1/paper/search?query=hypnosis+IBS&limit=5", "crossref": "https://api.crossref.org/works?query=hypnosis&rows=1"}
with sync_playwright() as pw:
    n = pw.chromium.launch(); p = n.new_page()
    p.goto("https://ctrlaltdoom.github.io/sci-feed/manifest.webmanifest")
    for k, u in U.items():
        print("BASE", k, p.evaluate("async (u) => { const t = performance.now(); try { const r = await fetch(u); const x = await r.text(); return [r.status, x.length, Math.round(performance.now() - t), x.slice(0, 250)]; } catch (e) { return String(e); } }", u), flush=True)
