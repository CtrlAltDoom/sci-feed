# Installer SciFeed avec un assistant IA (Claude Code ou équivalent)

Ce fichier s'adresse à un **assistant IA capable de lancer des commandes** (Claude Code, par exemple),
à qui une personne a demandé : « Installe-moi SciFeed ». Il décrit l'installation complète d'une veille
SciFeed sur le compte GitHub **de cette personne**. Une personne seule peut suivre la même chose à la main
sur la page `installer.html` du site (https://ctrlaltdoom.github.io/scifeed/installer.html).

## Règles de sécurité (à respecter à chaque étape)

- **Ne jamais voir, afficher, écrire ni enregistrer une clé.** Les clés (IA, coffre) sont tapées ou collées
  par la personne elle-même dans une commande qu'elle lance, par exemple dans Claude Code avec le préfixe `!` :
  `! gh secret set GEMINI_API_KEY -R <compte>/sci-feed` (la commande demande la clé de façon masquée).
  Ne jamais mettre une clé dans un fichier, un commit, une variable affichée ou un message.
- Ne rien modifier dans le moteur `CtrlAltDoom/scifeed` ni dans la veille de son auteur `CtrlAltDoom/sci-feed`. Tout se passe sur le compte de la personne.
- Le dépôt de la veille est **public** (condition de la gratuité du site) : n'y écrire aucune donnée personnelle.
  Les données personnelles (favoris, lectures, thèmes) vont dans le **coffre privé** `sci-feed-donnees`.
- Expliquer chaque étape en une phrase simple avant de la lancer, en français, sans jargon.

## Étapes

1. **GitHub CLI.** Vérifier que `gh` est installé (`gh --version`) ; sinon, indiquer
   https://cli.github.com. Vérifier la connexion : `gh auth status`. Sinon, demander à la personne de lancer
   `! gh auth login` (navigateur, compte GitHub.com). Récupérer le nom du compte :
   `gh api user --jq .login` (noté `<compte>` ci-dessous).

2. **Créer la veille** (copie du modèle, publique) :
   `gh repo create sci-feed --public --template CtrlAltDoom/scifeed --description "Ma veille scientifique (SciFeed)"`
   puis attendre quelques secondes que les fichiers soient copiés (`gh api repos/<compte>/sci-feed/contents/config.yaml`
   doit répondre).

3. **Créer le coffre privé** :
   `gh repo create sci-feed-donnees --private --add-readme --description "SciFeed : coffre privé de l'appli (ne pas rendre public)"`.
   Vérifier `gh repo view <compte>/sci-feed-donnees --json visibility` → `PRIVATE`.

4. **Activer le site** (GitHub Pages, source « GitHub Actions ») :
   `gh api -X POST repos/<compte>/sci-feed/pages -f build_type=workflow`
   (si la réponse dit que le site existe déjà : `gh api -X PUT repos/<compte>/sci-feed/pages -f build_type=workflow`).

5. **Clé IA gratuite.** Demander à la personne de créer une clé sur https://aistudio.google.com/apikey
   (« Create API key »), puis de lancer elle-même :
   `! gh secret set GEMINI_API_KEY -R <compte>/sci-feed`
   Facultatif, en renfort : OpenRouter (`LLM_API_KEY`, https://openrouter.ai/keys) et Mistral (`MISTRAL_API_KEY`).

6. **Clé du coffre.** Demander à la personne d'ouvrir ce lien (tout est prérempli) :
   https://github.com/settings/personal-access-tokens/new?name=SciFeed%20coffre&description=Synchronisation%20de%20l%27appli%20SciFeed%20(coffre%20priv%C3%A9%20seulement)&expires_in=none&contents=write
   et de choisir, dans « Repository access », **Only select repositories** → `sci-feed-donnees`, puis
   « Generate token ». Elle garde la clé (`github_pat_…`) dans son gestionnaire de mots de passe : elle la
   collera aussi dans l'appli. Puis elle lance :
   `! gh secret set DONNEES_TOKEN -R <compte>/sci-feed`

7. **Facultatif.** Notifications du matin : appli ntfy (https://ntfy.sh), canal au nom difficile à deviner,
   `! gh secret set NTFY_TOPIC -R <compte>/sci-feed`. E-mail de contact pour PubMed / OpenAlex / Unpaywall :
   `! gh secret set CONTACT_EMAIL -R <compte>/sci-feed`.

8. **Mises à jour** : autoriser la tâche hebdomadaire « Mises à jour de SciFeed » à proposer les nouveautés du moteur
   sous forme de demande de fusion :
   `gh api -X PUT repos/<compte>/sci-feed/actions/permissions/workflow -f default_workflow_permissions=read -F can_approve_pull_request_reviews=true`

9. **Démarrer la veille** (remise à vide, au nom de la personne, puis première collecte) :
   `gh workflow run demarrer.yml -R <compte>/sci-feed -f confirmer=OUI`
   puis suivre : `gh run list -R <compte>/sci-feed --limit 3` et `gh run watch <id> -R <compte>/sci-feed`.
   La première collecte (« Veille quotidienne ») prend 5 à 15 minutes.

10. **Vérifier.** `gh secret list -R <compte>/sci-feed` (noms seulement, jamais les valeurs) doit montrer au moins
   `GEMINI_API_KEY` et `DONNEES_TOKEN`. Le site doit répondre : `https://<compte en minuscules>.github.io/sci-feed/`.

11. **Pour finir, dire à la personne** d'ouvrir son site : l'écran d'accueil lui demande ses **thèmes de
    recherche** (cherchés chaque nuit) et ses **mots-clés de tri** ; elle y connecte le coffre avec la clé de
    l'étape 6 (une fois par appareil). Sur le téléphone : « Installer l'application ». Les thèmes choisis
    sont collectés dès la nuit suivante.

## En cas de problème

- `gh repo create … --template` refusé : le modèle n'est peut-être pas encore marqué « Template repository ».
  Solution de repli : `gh repo fork CtrlAltDoom/scifeed --clone=false --fork-name sci-feed`, puis activer les
  Actions du fork (onglet Actions › « I understand my workflows… »).
- La « Veille quotidienne » échoue avec « Cette veille est encore celle de … » : l'étape 9 n'a pas été faite.
- Rien n'est collecté : aucun thème encore choisi dans l'appli, ou secret `DONNEES_TOKEN` absent.
