# `docs/runbooks`

Procédures opérationnelles pour installer, construire, diagnostiquer et opérer Reprise et les agents.

## Contenu
| Runbook | Sujet |
| --- | --- |
| `AGENT-WORKFLOW.md` | Clones, worktrees, escalade, délégation, procédure de correction et protocole coordinateur. |
| `APP-CLONES.md` | Cycle `inspect / plan / apply / verify` des clones d'apps (ReChatGPT, ReClaude). |
| `BUILD-AND-CI.md` | Build autonome `Reprise.app` et chaîne CI légère. |
| `FIRST-DEPLOYMENT.md` | Premier déploiement Reprise et raccordement des harness (`reprise setup check`). |
| `FM-SERVE.md` | Service `fm serve` pour Private Cloud Compute (#600). |
| `MANAGED-UPDATE.md` | Installation et mise à jour locale gérée. |
| `MEMORY-ADMIN.md` | Administration explicite des scopes mémoire. |
| `PREREQUISITES.md` | Prérequis obligatoires, recommandés et facultatifs (macOS, Xcode, Python, Ansible, `container`, etc.). |
| `QUOTA-LOCAL-ACCEPTANCE.md` | Acceptation locale continuation après quota et propriété des sessions. |
| `QUOTA-RECOVERY-VALIDATION.md` | Validation terrain des reprises après quota. |
| `RUNTIME-PACKAGING.md` | Empaquetage du runtime Python embarqué épinglé. |
| `SCHEDULER-SERVICE.md` | Installation et supervision du planificateur launchd. |

## Pour les IA
- Point d'entrée opérationnel quotidien : `ORCHESTRATEUR.md` et `WORKER.md` à la racine du dépôt.
