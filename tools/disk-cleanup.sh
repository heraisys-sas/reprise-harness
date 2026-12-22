#!/bin/bash
# Nettoyage des caches reconstructibles — à exécuter par l'opérateur.
#
# Contexte (mesuré le 29/10/2026) : disque à 100 %, 386 Mi libres sur 228 Go.
# Cibles : caches d'updaters qui se re-téléchargent en boucle + anciennes
# versions d'extension VSCode, artefacts Reprise reconstructibles (builds de
# test des workspaces, backups app-before.app des mises à jour gérées).
# Aucun fichier utilisateur, aucune donnée d'app ; /Applications/Reprise.app
# installé n'est jamais ciblé.
#
# Usage :
#   bash tools/disk-cleanup.sh          # simulation (aucune suppression)
#   bash tools/disk-cleanup.sh --apply  # supprime réellement
#
# Nécessite un Terminal natif : la sandbox des agents refuse ces écritures (EPERM).

set -uo pipefail

APPLY=0
[[ "${1:-}" == "--apply" ]] && APPLY=1

TARGETS=(
  "$HOME/Library/Caches/com.microsoft.VSCode.ShipIt"
  "$HOME/Library/Caches/com.anthropic.claudefordesktop.ShipIt"
  "$HOME/Library/Caches/autoclaw-updater"
  "$HOME/Library/Caches/pip"
  "$HOME/Library/Caches/@deepseek-aidsh-desktop-updater"
)
# Anciennes versions de l'extension claude-code : on garde la plus récente.
EXT_DIR="$HOME/.vscode/extensions"
# bash 3.2 (macOS) : pas de mapfile, on collecte à la main.
if [[ -d "$EXT_DIR" ]]; then
  EXT_ALL=$(ls -d "$EXT_DIR"/anthropic.claude-code-* 2>/dev/null | sort -V)
  EXT_COUNT=$(printf '%s\n' "$EXT_ALL" | grep -c 'anthropic.claude-code-' || true)
  if [[ "$EXT_COUNT" -gt 1 ]]; then
    # toutes sauf la dernière (la plus récente)
    OLD_EXT=$(printf '%s\n' "$EXT_ALL" | head -n $((EXT_COUNT - 1)))
    while IFS= read -r candidate; do
      [[ -n "$candidate" ]] && TARGETS+=("$candidate")
    done <<< "$OLD_EXT"
  fi
fi

# Artefacts Reprise : les builds de release_build.py s'accumulent dans les
# clones des workspaces (tmp/, issues/) et finissent indexés par Spotlight,
# ce qui crée des doublons « Reprise » dans la recherche (~80 Mo chacun).
# Mesuré le 22/12/2026 : 32 builds ~2,5 Go. Binaires signés : la sandbox des
# agents refuse la suppression (EPERM), d'où le passage par un Terminal natif.
# Exclusions : .work-* (zone d'assemblage d'un build en cours) et tout bundle
# ouvert par un processus (lsof sur tout le bundle, helpers et runtime inclus)
# — un build ouvert par relaunch est un runtime vivant, pas un artefact.
# En cas d'échec de la détection elle-même, le bundle est conservé.
# (G3 : défaut prudent)
REPRISE_WS="$HOME/Projets/reprise-harness/workspaces"
if [[ -d "$REPRISE_WS" ]]; then
  while IFS= read -r app; do TARGETS+=("$app"); done < <(
    find "$REPRISE_WS" -path '*/reprise/builds/*' -name Reprise.app -type d \
      -not -path '*/reprise/builds/.work-*' 2>/dev/null | while IFS= read -r candidate; do
      # lsof -t +D couvre tout fichier sous le bundle (runtime, helpers,
      # binaires). Piège mesuré (fixture 22/12) : avec +D, lsof sort aussi en
      # code 1 quand il TROUVE des fichiers ouverts (autres fichiers fermés) —
      # la décision porte donc sur stdout (PIDs) ET le code, jamais le code seul.
      # Tout code >1 ou stderr → échec de détection → conservé (G3).
      out=$(lsof -t +D "$candidate" 2>&1)
      code=$?
      if [[ -n "$out" ]] || [[ $code -gt 1 ]]; then
        printf '  ignoré (bundle ouvert)  %s\n' "$candidate" >&2
        continue
      fi
      printf "%s\n" "$candidate"
    done
  )
fi

# Backups de mises à jour gérées : le canal préféré reste la suppression
# explicite par reçu (managed_update.py cleanup --receipt …, voir
# docs/runbooks/MANAGED-UPDATE.md). Ce script ne purge que les reliquats :
# le receipt.json de <updates>/<id>/ reste présent après nettoyage, le critère
# réel est receipt['status'] == 'cleaned' (reçu lu avec le python3 système ;
# reçu absent, illisible ou statut autre → backup conservé). Le plus récent
# est daté par l'horodatage de création du répertoire parent (%B), pas la
# mtime du bundle — un backup par copie préserve la date de l'ancienne app.
# Mesuré le 22/12/2026 : 30 backups ~2,5 Go, 105 reçus (22 cleaned).
UPDATES_DIR="$HOME/Library/Application Support/Reprise/maintenance/updates"
if [[ -d "$UPDATES_DIR" ]]; then
  # Deux passes : d'abord les candidats (reçu cleaned uniquement), puis la
  # conservation du plus récent parmi eux.
  CANDIDATES=()
  while IFS= read -r bak; do
    parent=$(dirname "$bak")
    status=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1])).get("status",""))' \
             "$parent/receipt.json" 2>/dev/null)
    if [[ "$status" != "cleaned" ]]; then
      printf '  conservé (reçu actif : %s)  %s\n' "${status:-absent/illisible}" "$bak" >&2
      continue
    fi
    CANDIDATES+=("$bak")
  done < <(find "$UPDATES_DIR" -name app-before.app -type d -mindepth 2 2>/dev/null)
  if [[ ${#CANDIDATES[@]:-0} -gt 1 ]]; then
    NEWEST=$(for bak in "${CANDIDATES[@]}"; do
              printf '%s %s\n' "$(stat -f %B "$(dirname "$bak")" 2>/dev/null || echo 0)" "$bak"
            done | sort -rn | head -1 | cut -d' ' -f2-)
    FILTERED=()
    for bak in "${CANDIDATES[@]}"; do
      if [[ "$bak" == "$NEWEST" ]]; then
        printf '  conservé (dernier backup)  %s\n' "$bak" >&2
      else
        FILTERED+=("$bak")
      fi
    done
    CANDIDATES=("${FILTERED[@]}")
  elif [[ ${#CANDIDATES[@]:-0} -eq 1 ]]; then
    printf '  conservé (dernier backup)  %s\n' "${CANDIDATES[0]}" >&2
    CANDIDATES=()
  fi
  for bak in ${CANDIDATES[@]+"${CANDIDATES[@]}"}; do TARGETS+=("$bak"); done
fi

free_mib() { df -m /System/Volumes/Data | awk 'NR==2 {print $4}'; }

BEFORE=$(free_mib)
echo "Espace libre avant : ${BEFORE} MiB"
echo

MODE=$([[ $APPLY -eq 1 ]] && echo "SUPPRESSION" || echo "SIMULATION")
echo "Mode : $MODE"
echo

REMOVED=0
for path in "${TARGETS[@]}"; do
  if [[ ! -e "$path" ]]; then
    printf '  absent    %s\n' "$path"
    continue
  fi
  size=$(du -sh "$path" 2>/dev/null | cut -f1)
  if [[ $APPLY -eq 1 ]]; then
    if rm -rf "$path" 2>/dev/null && [[ ! -e "$path" ]]; then
      printf '  supprimé  %-9s %s\n' "$size" "$path"
      REMOVED=$((REMOVED + 1))
    else
      printf '  ÉCHEC     %-9s %s\n' "$size" "$path"
    fi
  else
    printf '  à suppr.  %-9s %s\n' "$size" "$path"
  fi
done

echo
if [[ $APPLY -eq 1 ]]; then
  AFTER=$(free_mib)
  echo "Espace libre après : ${AFTER} MiB"
  echo "Gain mesuré        : $((AFTER - BEFORE)) MiB (${REMOVED} cible(s) supprimée(s))"
else
  echo "Simulation terminée — relancer avec --apply pour supprimer."
fi
echo
echo "Rappel : Réglages ▸ Général ▸ Stockage reste le seul canal pour ventiler"
echo "les ~90 Go de zones protégées (Mail, Photos, Messages, CloudStorage)."
