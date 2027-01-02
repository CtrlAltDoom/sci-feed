/* Service worker : l'appli s'ouvre même hors connexion.
   Le réseau d'abord (toujours la dernière version), mais pas plus de 1,5 s : ensuite, on sert ce qu'on
   a déjà et le téléchargement continue derrière. Un réseau présent mais muet (métro, wifi d'hôtel)
   ne laisse donc plus l'écran vide. Le cache sert aussi si le site répond par une erreur. */
const VERSION = "veille-v34", DELAI = 1500;
// un cache par site (plusieurs SciFeed peuvent partager un domaine : compte.github.io/sci-feed/, /scifeed/…)
const DOSSIER = new URL(self.registration.scope).pathname;
const CACHE = VERSION + ":" + DOSSIER;
const COQUILLE = ["./", "index.html", "style.css", "app.js", "manifest.webmanifest", "logo.png", "icone-192.png", "favicon-64.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(COQUILLE)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil((async () => {
    // les articles déjà téléchargés passent dans le nouveau cache : sans cela, perdre le réseau juste après
    // une mise à jour de l'appli laissait l'écran vide
    const neuf = await caches.open(CACHE);
    // seulement les caches de ce site, et ceux d'avant la séparation par site (sans « : »)
    for (const k of (await caches.keys()).filter((x) => x !== CACHE && (x.endsWith(":" + DOSSIER) || !x.includes(":")))) {
      try {
        const vieux = await caches.open(k);
        for (const r of await vieux.keys()) {
          const chemin = new URL(r.url).pathname;
          if (chemin.startsWith(DOSSIER) && /\/(data|archive)\.json$|\/(recherche|dossiers)\//.test(chemin) && !(await neuf.match(r))) await neuf.put(r, await vieux.match(r));
        }
      } catch (err) { /* place insuffisante : tout sera téléchargé de nouveau */ }
      await caches.delete(k);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;   // GitHub, PubMed… : pas touchés
  // MP3 des fiches : lus par morceaux (requêtes Range) et volumineux, laissés au navigateur
  if (url.pathname.includes("/audio/") || e.request.headers.has("range")) return;
  const garde = caches.match(e.request, { ignoreSearch: true });
  let serviDuCache = false;
  const reseau = fetch(e.request, { cache: "no-cache" }).then(async (rep) => {
    if (!rep.ok) return rep;
    const copie = rep.clone(), ancien = await garde;
    await (await caches.open(CACHE)).put(e.request, copie);
    const marque = (r) => r && (r.headers.get("etag") || r.headers.get("last-modified"));
    if (serviDuCache && url.pathname.endsWith("/data.json") && marque(ancien) !== marque(rep)) {
      const page = e.clientId && await self.clients.get(e.clientId);
      if (page) page.postMessage("donnees-recentes");
    }
    return rep;
  });
  e.waitUntil(reseau.catch(() => { }));
  e.respondWith((async () => {
    const ancien = await garde;
    if (!ancien) return reseau;
    // une fois la page servie du cache, ses fichiers suivent sans attendre : rapides, et de la même version
    const delai = Date.now() < lentJusqua ? 0 : DELAI;
    const rep = await Promise.race([reseau.catch(() => null), new Promise((ok) => setTimeout(ok, delai, "lent"))]);
    if (rep === "lent") { serviDuCache = true; lentJusqua = Date.now() + 5000; return ancien; }
    return rep && rep.ok ? rep : ancien;
  })());
});
let lentJusqua = 0;
