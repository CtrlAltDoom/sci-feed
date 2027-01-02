# SciFeed : veille scientifique

> **Le moteur partagé de SciFeed est [CtrlAltDoom/scifeed](https://github.com/CtrlAltDoom/scifeed).** Il ne fait aucune veille
> lui-même : chacun en crée sa propre copie (« Use this template »), avec ses propres thèmes, et reçoit ensuite les nouveautés du moteur par une demande de
> fusion hebdomadaire, à accepter ou non. Installation : <https://ctrlaltdoom.github.io/scifeed/installer.html>

Agrégateur de publications scientifiques, gratuit et open source, avec une **fiche de lecture IA** sous chaque titre : le verdict en une phrase, le type d'étude, l'effectif, les résultats clés, le niveau de preuve, ce que l'abstract rapporte de la méthode et la pertinence pour votre pratique.

- **Sources** : PubMed, Europe PMC (dont les preprints medRxiv, bioRxiv et PsyArXiv), OpenAlex, ClinicalTrials.gov, ainsi que tous les flux RSS de revues ou de blogs que vous ajoutez.
- **Fonctionnement automatique** : chaque matin, GitHub collecte les nouveautés, rédige les fiches et publie votre page. Votre ordinateur n'a pas besoin d'être allumé.
- **Lecture** : une page web pensée pour le téléphone, avec des filtres (thème, type d'étude, niveau de preuve), la gestion des lus, des favoris et des articles masqués, ainsi qu'un export Zotero.
- **Flux RSS en sortie** : un flux global (`feed.xml`), un flux par thème et un par mot-clé, utilisables dans Feedly, Inoreader, etc.
- **Coût** : 0 €. Tout passe par des services gratuits.

> ⚠️ Les fiches sont générées par IA à partir des abstracts (et du texte intégral pour quelques articles, quand sa licence le permet). Elles servent à trier, pas à remplacer la lecture de l'article.

---

## Installation (environ 15 minutes, depuis un ordinateur)

**Pas à pas, avec des boutons qui ouvrent la bonne page déjà remplie :** <https://ctrlaltdoom.github.io/scifeed/installer.html>

**Avec un assistant IA** (Claude Code ou équivalent) : écrivez-lui « Installe-moi SciFeed en suivant
https://github.com/CtrlAltDoom/scifeed/blob/main/INSTALLER.md ». Il fait tout, et vous ne collez vous-même que vos clés.

En résumé :
1. **Créer sa veille** à partir du modèle (**Use this template**), en **Public** (condition de la gratuité du site).
2. **Activer le site** : Settings → Pages → Source : **GitHub Actions**.
3. **Clé IA gratuite** (Google AI Studio) dans le secret `GEMINI_API_KEY` (Settings → Secrets and variables → Actions).
4. **Coffre privé** : un dépôt **privé** `sci-feed-donnees`, et une clé « fine-grained » limitée à ce seul dépôt
   (droit *Contents : Read and write*, sans expiration) dans le secret `DONNEES_TOKEN`.
5. **Démarrer ma veille** (onglet Actions, écrire `OUI`) : la copie repart à vide, à votre nom, sans les thèmes ni les
   articles de la veille d'origine, puis la première collecte se lance.
6. **Recevoir les mises à jour** : Settings → Actions → General → cocher « Allow GitHub Actions to create and approve pull requests ».
   Chaque lundi, s'il y a du nouveau dans le moteur, une demande de fusion apparaît (onglet Pull requests) : « Merge » l'applique,
   sans toucher à `config.yaml` ni à `data/`.
7. **Ouvrir son site** (`https://VOTRE-PSEUDO.github.io/sci-feed/`) : l'écran d'accueil demande vos thèmes de recherche
   et vos mots-clés de tri, et vous y connectez le coffre. Sur le téléphone, **Installer l'application**.

Ensuite, tout se met à jour seul chaque matin.

---

## Personnaliser

Tout se règle dans **`config.yaml`**. Sur GitHub, ouvrez le fichier, cliquez sur le crayon, modifiez, puis faites **Commit**.

- **Thèmes** : chaque thème est une liste de groupes de mots-clés.
  `[[A, B], [C, D]]` signifie : (A ou B) **et** (C ou D), recherché dans le titre et l'abstract.
- **`designs_forts_seulement: true`** : ne garde que les essais randomisés, les méta-analyses et les revues systématiques. Utile pour les sujets très larges comme « anxiété ».
- **`exclure`** : mots qui écartent un article s'ils figurent dans le titre (par exemple « in vitro »).
- **Mots-clés** (`etiquettes`, appelés « Mots-clés » dans l'appli) : filtres de tri colorés, calculés sur les articles déjà collectés. Elles ne lancent aucune recherche et ne coûtent rien. Même syntaxe que les thèmes, avec en plus :
  - `"mot*"` : troncature (`alexithymi*` trouve alexithymia, alexithymic…) ;
  - `titre_seulement: true` : ne cherche que dans le titre (pour les mots présents dans presque tous les abstracts, comme anxiété) ;
  - `titre: [[...]]` : mots qui suffisent s'ils sont dans le titre ; `sauf: [...]` : mots qui annulent l'étiquette (voir l'exemple « Étude animale ») ;
  - `famille` : la couleur (`sujet` bleu, `approche` vert, `mecanisme` violet, `animal` rouge) ; `court` : le nom affiché sur la puce.
- **Intérêt** (`interet`) : vos priorités (points par thème, par étiquette, malus études animales, sérieux de la revue). Sert au tri « Pour moi » de la liste, qui combine récence et intérêt (`jours_par_point`), et à l'ordre de passage des fiches IA (articles du jour d'abord).
- **Tri qui apprend** : à partir de 10 favoris et 10 « Pas intéressé », l'appli ajuste un peu « Pour moi » (± 1,5 point), sur l'appareil, sans rien publier ; à couper dans Personnaliser. `interet.apprentissage_matin` (coupé) fait de même pour les 5 articles du matin, mais leur liste est publique et laisserait deviner vos goûts.
- **Revues** : type, domaine et notoriété de chaque revue viennent d'OpenAlex (citations sur 2 ans, h-index, volume annuel, DOAJ), gardés dans `data/revues.json`. C'est un repère sur la revue, pas un jugement sur l'article, et aucune IA n'intervient.
- **E-mail de contact** (demandé poliment par PubMed et OpenAlex) : mettez-le dans le secret `CONTACT_EMAIL` plutôt que dans `config.yaml`, pour qu'il ne soit pas public.

**Dans l'appli elle-même** (Filtres → Personnaliser), chaque lecteur peut, pour lui seul : donner un raccourci à chaque puce (« Anx »), masquer les puces qu'il n'utilise pas, et exporter/importer ses lus, favoris et réglages pour passer d'un appareil à l'autre.

**Ajouter ses propres sujets** (Filtres → Tout afficher → « ＋ Ajouter un sujet », ou Réglages → Sujets) : un nom et quelques mots-clés en anglais (`mot*` pour toutes les fins de mot). Le sujet filtre tout de suite les articles déjà collectés (titre, abstract, mots-clés). Si l'appareil est connecté au coffre privé (secret `DONNEES_TOKEN` aussi dans la veille), la collecte de la nuit cherche aussi ces mots-clés dans PubMed, Europe PMC, OpenAlex et ClinicalTrials.gov (`veille/sujets.py` ; 20 sujets et 25 mots-clés par sujet au plus). « ✎ Modifier les sujets » masque ou remet une puce, et modifie ou supprime un sujet.

**Ajouter ses propres mots-clés de tri** (Filtres → Tout afficher → « ＋ Ajouter un mot-clé ») : même principe, mais rien n'est cherché en plus : le mot-clé repère et filtre, parmi les articles de vos thèmes, ceux qui en parlent (ex. « Enfants : child*, adolescen*, pediatric »). Il reste dans l'appli et le coffre, jamais sur le site public.
- **Revues** : ajoutez une ligne `nom` + `url` dans `sources.rss.flux`. Pour trouver l'URL, cherchez l'icône RSS sur le site de la revue.
- **Flux non filtrés** (blogs, actualités) : utilisez `sources.rss.flux_libres`.
- **Profil du lecteur** : `ia.profil_lecteur` sert à noter la pertinence pour vous.

Une modification de `config.yaml` régénère la page tout de suite. Les nouveaux thèmes sont collectés au passage suivant, ou immédiatement si vous relancez à la main avec **Run workflow**.

## Notifications du matin (facultatif)

Chaque matin, les articles récents les plus pertinents pour vous arrivent sur le téléphone, avec un titre court et une conclusion en une phrase rédigés par l'IA. Gratuit, via l'appli **ntfy** (Android, iOS).

1. Choisissez un nom de canal difficile à deviner, par exemple `scifeed-` suivi d'une quinzaine de lettres et chiffres au hasard.
2. Ajoutez-le en secret GitHub sous le nom `NTFY_TOPIC`. Il reste ainsi hors du dépôt public.
3. Dans l'appli ntfy, appuyez sur **+** et abonnez-vous à ce même nom.
4. Pour tester tout de suite : **Actions → Notifications du matin → Run workflow**, en cochant « Envoyer maintenant ».

Réglages dans la section `notifications` de `config.yaml` : nombre, format (une notification par article ou un seul résumé), plage horaire, priorité, thèmes inclus ou exclus, niveau minimal de revue ou de preuve.

**Planning (heure de Paris)** : la collecte tourne la nuit, avec un créneau toutes les heures à partir de 1 h 23 en hiver (2 h 23 en été) jusqu'à 11 h 23 (12 h 23 en été) : le premier qui tourne la fait, les suivants s'arrêtent aussitôt, car GitHub part parfois avec des heures de retard (constaté jusqu'à 9 h). Les notifications partent une seule fois par jour, jamais avant 6 h : un essai toutes les 20 min de 6 h à 8 h 40 en hiver (9 h 40 en été), et aussi dès la fin de la collecte si elle finit après 6 h. Jusqu'à midi, elles attendent la collecte du jour ; en cas de problème, un filet horaire les envoie l'après-midi avec ce qu'il y a, jusqu'à 21 h au plus tard (`heure_min`, `attendre_collecte_jusqua`, `heure_max`).

**Réveil externe** (facultatif, plus ponctuel que GitHub) : sur [cron-job.org](https://cron-job.org) (gratuit), une tâche quotidienne vers 3 h qui envoie un `POST` à `https://api.github.com/repos/<vous>/<dépôt>/actions/workflows/veille.yml/dispatches`, avec l'en-tête `Authorization: Bearer <jeton GitHub à droits « Actions : écriture »>` et le corps `{"ref":"main","inputs":{"si_pas_fait":"true"}}`. Si la collecte du jour est déjà faite, rien ne se passe.

**Ne pas être notifié de ce qu'on a déjà vu** : avec le coffre privé (secret `DONNEES_TOKEN`), les articles lus, favoris ou masqués dans l'appli ne sont plus notifiés.

**Résumé de la semaine** : le dimanche matin, une notification de plus (sans bandeau) liste les 10 articles les plus marquants des 7 derniers jours. Réglages dans `notifications.hebdo`.

**Bilan du mois** (`notifications.mensuel`) : entre le 1er et le 5, une notification avec ce que le mois écoulé a apporté de plus solide, sur vos thèmes. D'abord les recommandations et consensus (classés ainsi par PubMed, ou reconnus à leur titre dans une revue établie), puis les synthèses, essais randomisés et grandes études de cohorte, choisis d'après le type d'étude, le niveau de preuve et la revue, car une étude d'un mois n'a presque pas de citations. Sans IA. Code : `veille/bilans.py`.

**Choisir dans l'appli** : réglages ⚙, « Notifications sur le téléphone » (avec le coffre privé). Nombre d'études du matin, de 0 à 10, regroupées ou non ; jour du résumé de la semaine ; bilan du mois. Ces choix passent avant `config.yaml`.

**Favoris jamais effacés** : la base efface les articles de plus de `conserver_jours` (180 jours), sauf vos favoris, lus dans le coffre privé (secret `DONNEES_TOKEN`). Chaque nuit, vos favoris, avec leur fiche complète, sont aussi recopiés dans le coffre (`favoris-secours.json`) : un favori disparu de la base y est remis, et l'historique du coffre garde toutes les versions passées. Au moindre doute (coffre injoignable, appli sans aucun favori), rien n'est effacé ce jour-là.

**Coffre privé** : un dépôt GitHub **privé** (par défaut `<vous>/sci-feed-donnees` ; autre nom possible avec la variable `COFFRE`), lisible seulement avec votre clé. La clé « fine-grained » n'ouvre que ce dépôt. Les anciennes installations par gists (`SYNC_GIST_ID`, `GIST_TOKEN`) fonctionnent toujours, sans rien changer : `SYNC_GIST_ID` est la fin de l'adresse du gist de synchronisation (`gist.github.com/…/IDENTIFIANT`), `GIST_TOKEN` une clé classique limitée au droit « gist », pour la copie de secours des favoris (gist secret à part), et `site.ancien_gist: true` dans `config.yaml` laisse l'appli accepter une clé « gist » (`ghp_…`). En connectant le coffre dans l'appli, le contenu du gist y est recopié automatiquement, et la collecte reprend l'ancienne copie de secours. Les gists peuvent ensuite être supprimés à la main.

**Favoris rétractés** : chaque jour, vos favoris sont revérifiés (OpenAlex, qui reprend la base Retraction Watch). Si l'un d'eux est rétracté, il est marqué « RÉTRACTÉ » dans l'appli et une notification vous prévient. Nécessite le coffre privé (secret `DONNEES_TOKEN`).

**Essais et preprints publiés depuis** : chaque dimanche, un workflow à part (« Suivi des publications ») cherche la publication des essais enregistrés (numéro NCT) et la version publiée des preprints (relation entre DOI). La fiche affiche alors « Résultats publiés : … » ou « Publié depuis : … », le filtre « Type » permet de les retrouver, et une notification vous prévient si c'est un favori. Réglages dans la section `suivi` de `config.yaml`.

**Alertes de santé** : sur le même canal, une notification « ⚠️ SciFeed » prévient si une source est en panne plusieurs jours de suite, si l'IA ne rédige plus de fiches, si plus aucun article n'arrive, si la tâche quotidienne n'a pas tourné ou a échoué. Une notification « ✅ » suit quand tout est réparé. Réglages dans la section `sante`.

## Dossiers de preuves (facultatif)

Un fichier `dossiers/<nom>.json` par question clinique : ce qu'on sait, les études, les désaccords, ce qu'on ne sait pas. L'appli affiche alors une ligne « Dossiers » au-dessus de la liste, avec un tableau des études, un graphique en forêt (seulement pour les études qui ont la même mesure d'effet) et de quoi copier ou imprimer le tout. Sans fichier, rien ne change. Vérifier un fichier avant de l'ajouter : `python -m veille.dossiers chemin/fichier.json` (un dossier au format invalide est ignoré).

La veille y ajoute, sans toucher au fichier (`veille/dossiers.py`, section `dossiers` de `config.yaml`) :
- les nouveaux articles qui contiennent les mots-clés de `suivi.tous` dans le titre ou l'abstract. Ils sont « à lire » ; l'IA peut proposer « confirme », « nuance » ou « contredit », affiché seulement si la phrase qu'elle cite est retrouvée dans l'abstract, et marqué « proposé par l'IA » ;
- une fois par semaine, les articles qui citent les études marquées `"cle": true` (OpenAlex) ;
- le lundi, une notification courte s'il y a du nouveau, rien sinon.

## Textes intégraux gratuits

**Lecture du texte intégral** (`veille/texte_integral.py`, section `texte_integral` de `config.yaml`) : les articles de la notification du matin, puis ceux de pertinence 5, sont lus en entier quand Europe PMC les propose en accès ouvert sous une licence Creative Commons qui le permet. La carte dépliée montre alors « Lu dans le texte intégral » : effet, critère principal, perdus de vue, financement… Chaque point s'appuie sur une phrase exacte de l'article, retrouvée sans IA, sinon il est retiré. Le texte lui-même n'est jamais enregistré.

Le lien « Texte libre » vient d'OpenAlex, de PubMed Central et d'Europe PMC, complétés chaque jour par **Unpaywall** (versions légales en accès ouvert : archives ouvertes, versions auteur, revues ouvertes). Unpaywall demande l'e-mail de contact (secret `CONTACT_EMAIL`). Les articles récents sans version libre sont revérifiés tous les 30 jours, car la version libre arrive souvent après la publication.

## Changer de fournisseur IA

Le code accepte n'importe quelle API « compatible OpenAI ». Il suffit de modifier `ia.base_url` et `ia.modeles`, puis de mettre la clé correspondante dans le secret `LLM_API_KEY`.

| Fournisseur | `base_url` | Remarque |
|---|---|---|
| OpenRouter (défaut) | `https://openrouter.ai/api/v1` | Modèles `:free` ou `openrouter/free`. 50 requêtes/jour, ou 1 000/jour après un achat unique de 10 $ de crédits. |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | Clé gratuite sur aistudio.google.com. Indiquez le nom de modèle affiché dans AI Studio. |
| Groq | `https://api.groq.com/openai/v1` | Offre gratuite avec des quotas quotidiens. |
| Ollama (local) | `http://localhost:11434/v1` | Uniquement si vous lancez l'outil sur votre propre PC. |

Plusieurs abstracts sont envoyés par requête (`articles_par_requete: 5`). Avec 50 requêtes par jour, on obtient jusqu'à environ 200 à 250 fiches quotidiennes. Les articles en surplus sont traités au passage suivant.

**Rattrapage automatique** : chaque après-midi à 14 h 17 (15 h 17 en été), tant qu'il reste des articles sans fiche, une tâche rédige des fiches pendant 40 min (sans collecte ni notification), puis s'arrête d'elle-même quand il n'y a plus de retard. Elle laisse à la collecte de la nuit les modèles Gemini à petit quota (`ia.rattrapage.modeles_reserves`), dont le quota ne se renouvelle qu'à 9 h ; si GitHub la lance après minuit, elle ne fait rien. Pour la couper : `ia.rattrapage.auto: false` dans `config.yaml`.

**Clés facultatives**, à ajouter aussi en secrets : `NCBI_API_KEY` (compte NCBI gratuit, rend PubMed plus rapide) et `OPENALEX_API_KEY`.

## Lancer en local (facultatif)

```bash
pip install -r requirements.txt
export LLM_API_KEY=...         # facultatif
python -m veille tout          # collecte + fiches + site (dossier site/)
python -m unittest discover tests   # tests hors-ligne
python -m tests.apercu         # aperçu de l'interface avec des exemples fictifs
```

## Architecture

```
config.yaml            ← tout le paramétrage
veille/
  sources/             ← un fichier par source (pubmed, europepmc, openalex, clinicaltrials, rss)
  core.py              ← mots-clés, dédoublonnage (DOI / PMID / titre), modèle d'article
  pipeline.py          ← collecte, fusion, enrichissement des abstracts manquants
  stockage.py          ← la base sur le disque (découpée par mois, écriture sans risque, réunion en cas de conflit)
  resume_ia.py         ← fiches de lecture IA (API compatible OpenAI, plusieurs modèles de secours)
  site.py              ← page web + flux RSS (data.json léger, archive.json, details/, recherche/ : voir ci-dessous)
web/                   ← interface (HTML/CSS/JS, sans dépendance)
data/articles/         ← la base, un fichier par mois d'ajout, versionnée par GitHub (historique gratuit)
.github/workflows/     ← l'automatisation quotidienne
```

**Fichiers du site** (pour une ouverture rapide sur téléphone) : `data.json` ne contient que les articles des 30 derniers jours, sans abstracts ni champs vides. `archive.json` (les plus anciens) se charge juste après l'affichage. Les abstracts et les auteurs sont rangés par paquets dans `details/` et se chargent à l'ouverture de « Détails », pour un sujet personnel ou pour l'export Zotero. La recherche, elle, lit `recherche/` : un index des mots des abstracts, trois fois plus léger. Réglages dans la section `site` de `config.yaml`.

**Tests** : `python -m unittest discover tests`. Les tests du site (`tests/test_site.py`) ouvrent l'appli dans un vrai navigateur ; ils sont sautés si Playwright n'est pas installé (`pip install playwright` puis `python -m playwright install chromium`). GitHub les lance à chaque changement de code et ne publie rien s'ils échouent.

Pour ajouter une source, créez `veille/sources/ma_source.py` avec une fonction `collecter(cfg, http, theme, depuis, jusqu_a)` qui renvoie des articles, puis déclarez-la dans `SOURCES_API` (fichier `pipeline.py`).

## Bon à savoir
- **Dépôt public** : vos mots-clés et la liste des articles sont visibles. Vos lus et favoris restent dans votre navigateur et ne sont jamais publiés.
- **Pas d'abstract** : certains flux RSS n'en fournissent pas. L'outil essaie alors de le récupérer via Europe PMC. À défaut, l'article est affiché sans fiche.
- **Partager l'outil** : chacun peut copier ce dépôt (**Fork** ou **Use this template**), y mettre ses propres thèmes et sa propre clé, et tout reste gratuit pour tout le monde.

Licence MIT.
