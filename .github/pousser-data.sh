#!/usr/bin/env bash
# Enregistre data/ dans le dépôt, même si un autre workflow a poussé entre-temps.
#   pousser-data.sh "message de commit" [fichier à imposer…]
# En cas de conflit (deux workflows ont modifié le même fichier), on repart de la version
# distante et on n'impose que les fichiers donnés (par défaut : tous ceux modifiés ici).
# La base d'articles, elle, n'est jamais choisie d'un seul côté : les deux versions sont réunies
# article par article (veille/stockage.py) ; pour un article modifié des deux côtés, la nôtre
# l'emporte, sauf si des fichiers à imposer sont donnés (notifications : la collecte l'emporte).
# 3 essais, avec une attente croissante.
set -u
message="$1"; shift
git config user.name "veille-bot"
git config user.email "veille-bot@users.noreply.github.com"
git add data/
git diff --cached --quiet && { echo "data/ : rien de nouveau"; exit 0; }
git commit -q -m "$message"

modifies=$(git diff --no-renames --name-only HEAD~1 HEAD -- data/)
if [ "$#" -gt 0 ]; then imposes="$*"; priorite=distante; else imposes=$modifies; priorite=ici; fi
imposes=$(printf '%s\n' $imposes | grep -v '^data/articles[./]')
garde="${RUNNER_TEMP:-/tmp}/data-a-garder"
rm -rf "$garde"
mkdir -p "$garde/base"
for f in $imposes; do
  [ -f "$f" ] && mkdir -p "$garde/$(dirname "$f")" && cp "$f" "$garde/$f"
done
base=non
if printf '%s\n' $modifies | grep -q '^data/articles[./]'; then
  base=oui
  [ -f data/articles.json ] && cp data/articles.json "$garde/base/"
  [ -d data/articles ] && cp -r data/articles "$garde/base/"
fi

for essai in 1 2 3; do
  if git pull --rebase -q; then
    git push -q && { echo "data/ enregistré (essai $essai)"; exit 0; }
    echo "push refusé (quelqu'un a poussé entre-temps), nouvel essai"
  else
    echo "conflit avec un autre enregistrement : version distante + nos fichiers ($imposes)"
    git rebase --abort
    git reset -q --hard origin/main
    for f in $imposes; do
      [ -f "$garde/$f" ] && mkdir -p "$(dirname "$f")" && cp "$garde/$f" "$f"
    done
    if [ "$base" = oui ] && ! python -m veille.stockage reunir "$garde/base/articles.json" "$priorite"; then
      echo "::error::les deux versions de la base n'ont pas pu être réunies : celle du dépôt est laissée intacte" >&2
      [ "$priorite" = ici ] && exit 1
      git checkout -q HEAD -- data/ && git clean -fdq data/     # notifications : retenir au moins ce qui est envoyé
      for f in $imposes; do [ -f "$garde/$f" ] && cp "$garde/$f" "$f"; done
    fi
    git add data/
    git diff --cached --quiet || git commit -q -m "$message"
  fi
  sleep $((essai * ${ATTENTE:-15}))
done
echo "data/ non enregistré après 3 essais" >&2
exit 1
