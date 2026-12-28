# Playbook Ansible — déploiement et récupération Reprise (issue #225)

Outils orientés **opérateur humain** : utilisables même quand toute la chaîne AI
(experts, ponts, daemons) est enrayée. Aucune étape ne dépend d'un daemon AI vivant ;
tout passe par les opérations gérées du bundle (`inspect` → `plan` → `apply` → `verify`)
et les opérations launchd documentées, jamais par édition manuelle de fichiers managés.

## Installer une version

Depuis une copie du dépôt à la version voulue :

```sh
deploy/installer
```

Aucun paramètre. La commande construit l'app depuis cette copie, ferme Reprise, l'installe
avec ses intégrations (DSH, Claude, Codex, Antigravity, planificateur), la rouvre et vérifie.
Elle ne pose pas de question : l'ancienne app est sauvegardée et le reçu est indiqué à la fin.
Rouvrir ensuite DSH, Claude et Codex. À lancer depuis Terminal, pas depuis DSH : le build
Swift y échoue (constaté le 21/12/2026). (décision opérateur 23/12, #679)

**Mac neuf** : même commande. Ce qui n'est pas encore en place (planificateur, DSH, Claude, Claude Code,
Codex, Antigravity) est laissé de côté et annoncé ; l'app seule est posée si le registre Reprise n'existe
pas encore. Ensuite : créer ou importer l'état dans la fenêtre de Reprise, la quitter puis la rouvrir (elle
installe son planificateur), et brancher les outils voulus depuis l'onglet Intégrations. Les passages
suivants de `deploy/installer` mettent à jour tout ce qui a été branché. (décision opérateur 25/12, #679)

Pour refaire seulement la vérification finale, sans rien réinstaller : `deploy/verifier`.

L'archive Python épinglée est téléchargée une fois puis gardée dans `~/Library/Caches/Reprise`.
Pour lire le plan avant de l'accepter : `ansible-playbook deploy.yml --tags build,update`.

## Premier réflexe : le diagnostic

```sh
cd deploy/ansible
ansible-playbook deploy.yml --tags diag
```

Lecture seule. Sonde : bundle, planificateur (`scheduler-service-inspect` inclus),
daemon Quick Apply `claude-desktopd` (socket, lsof, père : enfant de Reprise ou détaché d'avant #564), codexd (présence), pont Meta AI
(metaaid launchd, connexion, TaskStore, inbox/outbox du `bridge_root`), intégrations
(`verify` claude/harness), journaux. Rapport markdown écrit sous
`~/Library/Application Support/Reprise/diag/diag-<horodatage>.md` — rien d'autre.

## Carte de secours : symptôme → tag

| Symptôme | Commande | Ce que ça fait | Référence |
|---|---|---|---|
| Tout semble cassé, on veut voir | `--tags diag` | état complet lecture seule + rapport | — |
| Le planificateur ne tick plus | `--tags services` | repointe le plist scheduler + kickstart | [SCHEDULER-SERVICE](../../docs/runbooks/SCHEDULER-SERVICE.md) |
| Quick Apply ne répond plus (socket orphelin) | `--tags services` | Reprise quitte proprement puis est rouverte : elle relance ses enfants (claude-desktopd, checkpoint-completions, codexd) ; contrôle que le daemon est son enfant (#564) | [MANAGED-UPDATE](../../docs/runbooks/MANAGED-UPDATE.md#services-enfants-de-reprise-après-apply) |
| Intégration claude/harness déréglée | `--tags integrations` | plan → apply → verify par API module | — |
| Le connecteur Desktop Commander manque dans Claude Desktop | `--tags desktop_commander` | vérifie qu’il démarre en micro-VM, sauvegarde la configuration, ajoute l’entrée | [CLAUDE-CONNECTOR](../../docs/integrations/claude/CLAUDE-CONNECTOR.md) |
| Le pont Meta AI ne répond plus | `--tags metaai` | répare modules/plist metaaid, recycle le daemon, vérifie qu'il tourne (pont fichiers, #277) | [METAI-INTEGRATION](../../docs/integrations/metaai/METAI-INTEGRATION.md) |
| Copie Meta AI patchée périmée après update de l'app | `--tags metaai-copy -e reprise_metaai_redeploy=true` | plan lu + confirmé à la volée, apply, verify | [METAI-QUICKINVOKE](../../docs/integrations/metaai/METAI-QUICKINVOKE.md) |
| Installer une nouvelle version | `deploy/installer` | build autonome puis managed_update, sans question | [RUNTIME-PACKAGING](../../docs/runbooks/RUNTIME-PACKAGING.md), [MANAGED-UPDATE](../../docs/runbooks/MANAGED-UPDATE.md) |

Double consentement sur toute écriture irréversible : variable dédiée (`reprise_auto_approve`,
`reprise_metaai_redeploy`) **et** confirmation à la volée (`pause`). `cleanup` n'est jamais
lancé par le playbook — décision humaine après lecture des nouveaux logs (le reçu liste
les seules sauvegardes supprimables).

## Rôles

| Tag | Rôle | Ce que ça fait |
|---|---|---|
| `diag` | `reprise_diag` | diagnostic lecture seule, rapport markdown horodaté |
| `build` | `reprise_build` | construit le bundle via `release_build.py`, sans l'ouvrir |
| `update` | `reprise_update` | `managed_update` plan/pause/apply/verify (reçu horodaté) ; ferme Reprise avant l'apply |
| `services` | `reprise_services` | repointe le LaunchAgent scheduler, ouvre ou relance Reprise.app (père de ses services, #564) |
| `integrations` | `reprise_integrations` | réapplique `claude`, `harness`, `claude-code` et `antigravity` via les outils propriétaires (supporte `--check`) |
| `desktop_commander` | `reprise_desktop_commander` | ajoute à Claude Desktop le connecteur Desktop Commander en micro-VM, après Reprise ([CLAUDE-CONNECTOR](../../docs/integrations/claude/CLAUDE-CONNECTOR.md)) |
| `metaai` | `reprise_metaai` | répare/recycle le pont Meta AI (modules, plist, `metaaid`) |
| `metaai-copy` | `reprise_metaai` | redéploie la copie patchée (consentement double) |
| `verify` | `reprise_verify` | preuve par `lsof` (daemon enfant de Reprise, runtime de l'app) + vérification API module des intégrations |

## Usage

```sh
cd deploy/ansible
ansible-playbook deploy.yml --tags diag                 # voir, ne rien changer
ansible-playbook deploy.yml --tags services             # recycler les services
ansible-playbook deploy.yml --skip-tags build,update    # tout le reste sans reconstruire
ansible-playbook deploy.yml                             # tout (build + update inclus)
```

## Invariants respectés

- Aucun fichier managé édité à la main : intégrations via API module, plist via PlistBuddy,
  planificateur par ses opérations gérées, pont Meta AI par `metaai-install.py` et ses CLI.
- Pont Meta AI par fichiers (#277) : ni port ni montage ; le rôle recycle `metaaid` et vérifie
  qu'il tourne. Une clé WebDAV résiduelle dans `connections/metaai.json` est signalée par le
  diagnostic (metaaid refuse de démarrer avec, #276).
- Aucun daemon lancé par le playbook : claude-desktopd, checkpoint-completions et codexd sont des enfants de Reprise.app (décision opérateur 16/12, #564) ; le playbook ouvre ou relance Reprise (Apple Event « quit » puis `open -g -b local.reprise.native`, jamais de kill). Un claude-desktopd détaché d'avant #564 est arrêté par jeton (`quick-apply-daemon-stop`).
- Socket orphelin Quick Apply : retiré par le daemon enfant de Reprise lui-même, verrou `flock` tenu et `connect()` refusé (#564, choix d'agent, à valider).
- Vérification par connexion/lsof, jamais par existence de fichier.
- `chatgpt` retiré des intégrations managées (#226) : `chatgpt_integration.py` n'existe plus ;
  le pont ChatGPT passe par le holder `chatgpt_desktop_pipe.py`.
- Rôles découplés pour réutilisation Orbstck.

## Limites connues

- `reprise_release_sha` vide → dernier build ; renseigné → sélectionne `builds/<sha>/Reprise.app` (échec explicite si absent).
- Le rôle `services` relance Reprise, donc aussi `codexd`, son enfant (#545) : les tours Codex en cours sont interrompus. Mettre `reprise_restart_app_services=false` pour seulement ouvrir Reprise si elle est fermée.
- Le pont Meta AI (`metaaid`) reste un LaunchAgent jusqu'au lot 3 de #564 ; le scheduler reste volontairement un LaunchAgent hors de Reprise.app, afin de pouvoir la réveiller (décision opérateur 20/12, #604).
- Pas encore de `check_mode` fin (`--check` partiellement supporté ; `diag` l'est).
- Le redéploiement de la copie Meta AI patchée exige Meta AI (originale) fermée et
  les outils de build présents ; le plan refuse sinon.
