# Claude Code expertise backend

Implemented 18 October 2026; opt-in, disabled by default. This adds explicit expertise delegation, not automatic resumption of existing Claude/Cowork sessions.

## Contract

`reprise_delegate` accepts `backend: "claude-code"` with the same `kind`, `level`, `question` and optional `paths`. Standard requests use the CLI's `sonnet` alias with medium effort; deep requests use `opus` with high effort. A successful result must identify exactly one concrete model in `modelUsage`, matching the requested family. Reprise pins that concrete model for every follow-up. Aliases may change for new sessions; access and quota are not guaranteed.

`reprise_followup` requires the returned `thread_id` and explicit `backend`. Only successful sessions created through this project bridge may resume, with the same configured executable, model and effort. Codex compatibility tools remain unchanged. No arbitrary historical UUID, `--continue`, automatic retry or cross-provider fallback is used.

Claude receives only the question and explicitly requested UTF-8 file snapshots, at most 30 files and 200,000 bytes combined. Traversal, symlinks, nonregular files and oversized context are refused. A folder in `paths` stands for its git-tracked files; what does not fit is named in `review_source` (décision opérateur 23/12, #682). With `issue`, Reprise attaches the diff of the issue worktree and reads `paths` there; what does not fit is named instead of refused (décision opérateur 22/12, #675, see [DELEGATION-CHANNELS](../../contracts/DELEGATION-CHANNELS.md)). No global Reprise index or chat history is injected. CLI tools, inherited MCP servers, skills, customizations and Chrome integration are disabled through `--safe-mode --restricted --strict-mcp-config --mcp-config '{"mcpServers":{}}' --tools "" --permission-mode dontAsk --permission-prompts none --disable-slash-commands --no-chrome`. Managed policy still applies; this is not an OS sandbox or an override of administrator policies.

The exact child environment uses an allowlist, dropping API keys, provider/helper/runtime/IDE overrides. Cloud connectors, automatic updates/installations, fast mode, transport retries, model refusal fallback and nonessential traffic are disabled. One turn and 8,192 output tokens are requested. Each subprocess has bounded output (1 MiB stdout and stderr combined); inference has a 300-second deadline, with interrupted process groups terminated. An interruption may have consumed quota. A missing/malformed terminal result, denied permission, unsuccessful subtype, session mismatch or unexpected model cannot become a successful resumable route. Error details and credentials are not forwarded.

There is no local daily call cap. Active turns are serialized per backend (`expert_active_turns`), with persistent request identity, uncertain-attempt barriers and ancestry checks; see [the durable delegation contract](../../contracts/DELEGATION-PERSISTENCE.md). Legacy counters/options do not block admission. Claude quota remaining stays unknown.

## Implementation worker (#315)

`mode: "implementation"` with `issue: <n>` runs Claude Code as an agentic worker (`reprise/claude_worker.py`). Reprise first takes the issue for the dedicated gh actor `claude-code-worker` (`reprise_issue_take`), then starts the CLI in that worktree: `--restricted --strict-mcp-config --mcp-config <reprise-gh only> --tools Read,Glob,Grep,Edit,Write --allowedTools <same + reprise_issue_save, reprise_gh_read, reprise_gh_comment> --permission-mode dontAsk --permission-prompts none --disable-slash-commands --no-chrome --output-format stream-json`. There is no shell and no git: the worker records through `reprise_issue_save` (perimeter, secrets, fast-forward push); `finish` stays with the orchestrator. Never `--bare` (API-key only), `--settings` (invalid settings are silently ignored under `-p`), `--add-dir` or permission bypass.

Single gate: the stream-json `system/init` event must show `apiKeySource: "none"`, exactly `reprise-gh` connected, only the file tools (plus three tolerated read-only built-ins, `ListMcpResourcesTool`, `ReadMcpResourceTool`, `ToolSearch`, reported as `observed_mcp_builtins` when actually seen), `permissionMode: "dontAsk"`, the worktree as `cwd` and the pinned model family; otherwise the process group is killed (`blocked_isolation`). If the turn ends without an answer, the worktree created for it is removed unless it holds changes or commits (`worktree_removed`, `worktree_kept`); the next take or `reprise_followup` rebuilds it on the same branch (décision opérateur 26/12, #740). Budgets: standard Sonnet/medium 30 turns and 20 min, deep Opus/high 60 turns and 45 min (`CLAUDE_CODE_MAX_TURNS`; Opus refused at standard). The receipt carries session, turns, cost estimate, usage, models, changed files (git, not the model's claims) and the targeted tests (`tests/test_<module>.py`). Those tests execute worker-written code, so they run only in an Apple container (#313): `container run --rm --init --network none --cpus 2 --memory 2G --env HOME=/tmp --user <uid>:<gid> --read-only --tmpfs /tmp --mount type=bind,source=<worktree>,target=/work,readonly`, image `reprise-worker-tests` (Python and git), else `python:3.13-slim`, 300 s each, no token, keychain or host path. If the container service is absent or stopped, the receipt says `tests: not_run` and nothing runs on the host. The init `model` is stored in the route and the receipt (`effective_model`); `reprise_followup` resumes the same session in the same worktree while the issue is still taken and reports `model_changed` without refusing. A `flock` on `<worktree git-dir>/reprise-worker.lock` keeps one worker per worktree across bridges. Accepted risk (coordinator, 29/11): at most one request may precede the init gate, only after the free checks (native login, filtered environment, never `--bare`) have passed.

Probe of 29 November 2026 (Claude Code 2.1.332, API base URL and proxy on a closed local port, `--no-session-persistence`, total cost 0, `modelUsage: {}`): no init without a prompt; after the prompt, init precedes the first (refused) request, so the gate cannot exclude that the first request started; native login reports `apiKeySource: "none"`; `--safe-mode` drops `--mcp-config` servers (`mcp_servers: []`), hence the worker runs without it and relies on `--restricted` (user, project and local settings ignored). Without `--safe-mode`, CLAUDE.md files load; MCP connection without `--safe-mode` is proven only by the gate at the first real run.

With `return_mode: "receipt"`, the turn runs in a detached runner that holds the worktree lock: the call returns `admitted` after the free checks (worker token, native login) and the answer is read with `wait_result`; it survives the end of the MCP client. In `full` mode the bridge stays blocked until the end of the turn (choix d'agent, à valider).

Antigravity: its plugin can grant this mode (décision opérateur 24/12, #692) and does so by default with the claude-code route (choix d'agent, à valider); `reprise antigravity-integration-plan --no-claude-code-workspace-write` keeps expertise only, and that choice is preserved by later plans. The same worker token is required.

DSH, operator-only activation, never automatic: `reprise harness-integration-plan … --claude-code-workspace-write` (with the claude-code route) generates `--claude-code-workspace-write --claude-worker-token-file <state>/gh-tokens/claude-code-worker.token`; the token is issued by the operator (`reprise gh actors issue --actor claude-code-worker --harness claude-code-worker --out <that path>`).

Hardening after the independent audit (round 3):
- **Pinned git.** At take, `reprise_issue_take.pin_worktree` records the content and inode of `<worktree>/.git` (an absolute `gitdir:` outside the worktree whose back-reference points to it) (absolute or relative `gitdir:`, `worktree.useRelativePaths`) in `<admin dir>/reprise-pin.json`, before the issue becomes `taken` (a failed pin cancels the take). Every git call of the issue modules goes through the single helper `reprise_issue_take.run_git` (statically tested), including `reprise_issue_save`, `perimetre_guard` and the worker receipt: it re-checks the pin on each call, then runs with explicit `GIT_DIR`/`GIT_WORK_TREE`, `GIT_CONFIG_NOSYSTEM=1`, `-c core.fsmonitor=false -c core.hooksPath=/dev/null`; a change gives `blocked_worktree` and no git runs.
- **Launch refusal.** No tolerance for `claude-code-worker`, even for files present at take: a worktree with a root `.claude/settings*.json` that is not purely restrictive (strict JSON, read without following links, at most 64 KiB, exactly `{"permissions": {"deny": [strings of at most 512 chars]}}`), any other entry in `.claude/`, a nested `.claude/`, a tracked symlink or a symlink leaving the worktree is refused before the CLI starts (`blocked_worktree`). Billing (`--claude-included-quota-confirmed`) is checked before the take. The offline test uses a trapped settings fixture (SessionStart hook, `apiKeyHelper`, `ANTHROPIC_*`) on the fake binary: it proves the refusal, not how the real CLI would treat such a file.
- **Fail-closed gate.** Only `system` events may precede an accepted init; any other event, or an oversized line, before init kills the process group. The exposed tools must equal the five file tools plus the three `reprise-gh` tools (tolerated MCP built-ins aside); `reprise_gh_mcp --tools` filters both listing and calls, and the `claude-code-worker` actor is confined to reads under `/repos/<repo>/` and comments on its taken issue. The process group is killed on every exit path.
- `--disallowedTools` adds `Edit|Write(.git)`, `(**/.git/**)`, `(.claude/**)`: the `Tool(specifier)` syntax comes from `--help`; path-pattern enforcement by the real CLI is not verified (defence in depth only).
- Tests use `reprise-worker-tests:<recipe hash>`, built on this Mac from [`deploy/worker-tests/Containerfile`](../../../deploy/worker-tests/Containerfile). If it is absent, they use its base, `docker.io/library/python@sha256:168d3a5d…`, and the receipt carries a `note`: without git, tests that need it fail. Either image is looked up locally (`container image inspect`), with no implicit pull or build. The `.git` of a linked worktree points outside the mount, so git works in repositories created by the tests, not in `/work` itself. The worktree is read-only, so a test that writes `reprise/state` beside the code fails there; `--network none` is a network name accepted by `container run` (verified empirically). `writes` in `reprise_backends` reflects the effective grant; the receipt lists `untrusted` fields (`response`, test `tail`).

## Activation after account checks

**Activated on 30 November 2026** (operator go, DSH profile `desktop`, bundle built from `dev` 36aaf0a, release `5b7269c6…`):
- the plan was run with `--claude-program ~/.local/bin/claude` (absolute path required), `--claude-included-quota-confirmed` and `--claude-code-workspace-write`;
- `harness-integration-verify` reports `verified`, and the direct probe of `reprise_backends` shows `claude-code` with `configured: true`, `writes: true` and modes `expertise`/`implementation`;
- the quota confirmation stays declarative: Reprise cannot read the extra-usage setting.

Remaining operator steps:
- issue the worker token, which requires a terminal (`operator_requires_tty`);
- reload the DSH client so that it loads the new bridge.

Until the token exists, implementation mode is refused.

1. Sign in to Claude Code using its native subscription login (`claude auth login`, without `--console`) if desired. Do not copy credentials into Reprise.
2. In Claude Settings → Usage, disable paid usage credits/extra usage. Subscription authentication alone does **not** prove that paid overage is off. Reprise cannot verify this setting through the documented CLI.
3. Only after confirming both, add these arguments to the existing project-bound MCP command: `--claude-program /absolute/path/to/claude --claude-included-quota-confirmed`. The latter records an operator assertion, not a technical guarantee. Leave them absent until confirmed. No Desktop session needs to be interrupted for these preparations; tool discovery updates when its MCP process is reloaded.
4. Inspect `reprise_backends`, then make one small explicit request and follow-up. The backend inventory reports configuration only; authentication is checked again in the exact isolated child environment before each inference. Reprise accepts only `loggedIn: true`, `authMethod: "claude.ai"`, `apiProvider: "firstParty"`. API keys/helpers, ambiguous token auth and third-party routes are refused. No `--bare`, console login or silent billing fallback.

Unit tests cover terminal/session/model validation, billing/auth gates, context boundaries, environment filtering, deadlines/output caps, process descendants, backend ownership and persistent admission and recovery. Real subscription inference and model availability remain unvalidated until activation above.

Independent Astra/high review on 18 October used a focused context plus the adapter, bridge, tests and relevant dependencies. Two reproduced issues were corrected: padded questions now count their original length at both bridge and adapter boundaries, and MCP SIGTERM unwinds active subprocess cleanup before releasing the request lock. Regression tests reject oversized follow-ups before admission and terminate a real local fixture CLI on bridge shutdown. The review did not exercise authenticated Claude inference or establish the shutdown signal used by each MCP client.

Official references checked 18 October 2026: [CLI reference](https://code.claude.com/docs/en/cli-reference), [authentication](https://code.claude.com/docs/en/authentication), [environment variables](https://code.claude.com/docs/en/env-vars), [paid usage credits](https://support.claude.com/en/articles/12429409-manage-usage-credits-for-paid-claude-plans).

Desktop alternative investigated: a [real MCP initialization probe](../../../archive/docs-20261220/docs/integrations/claude/CLAUDE-MCP-PROBE.md) on Desktop 2.42304.0 did not advertise `sampling`; bundled protocol strings alone do not establish a working inference transport. A subsequent explicitly requested direct `sampling/createMessage` test received `-32601 Method not found`, confirming that method is unavailable on the tested connection.

A subsequent [one-job Desktop test](../../../archive/docs-20261220/docs/integrations/claude/CLAUDE-MCP-PROBE.md#single-job-round-trip-successful) succeeded through ordinary `get_task` / `submit_result` tools, with a visible chat trigger and tool approvals. This separate experimental return channel works without sampling; autonomous wake-up and a production queue remain unvalidated.

On 19 October, MCP Apps support was confirmed and a visible button round trip completed. However, `ui/message` only prefilled the Desktop composer with a warning; explicit Send was still required. See the [MCP Apps experiment](../../../archive/docs-20261220/docs/integrations/claude/CLAUDE-MCP-PROBE.md#mcp-apps-button-experiment--19-october-2026). This is a supervised Desktop path, not autonomous inference control.

A [Quick Entry trial](../../../archive/docs-20261220/docs/integrations/claude/CLAUDE-MCP-PROBE.md#quick-entry-trial--19-october-2026) on 2.42304.2 subsequently launched one turn with a single Return and returned its result by MCP in the existing test chat. The user opened Quick Entry; the destination was confirmed correct, while the necessity of the destination-menu click remains unproven. This is a supervised UI path, not a public inference API or validated unattended mode.


## Orientation actuelle — service Reprise unifié

La [cible multi-harness](../../contracts/HARNESS-SUPERVISION-ARCHITECTURE.md) regroupe dans le même service logique les outils de réception/retour et de délégation. Claude Desktop pourra recevoir une tâche et solliciter un autre harness avant de rendre son résultat. Priorité au parcours Desktop avec le compte disponible, même gratuit ; aucun repli API payant. Les prototypes restent séparés. Le CLI d’expertise restreint décrit ci-dessus conserve ses limitations : cette cible ne lui active pas implicitement des outils.

## Pause gratuite affichée — reprise native (#36)

Depuis 0.1.6, l’option **Continuer le chat après le reset gratuit** dans
Intégrations autorise la reprise automatique ; elle est activée par défaut et
reste subordonnée à la pause globale. CLI équivalente :
`reprise/reprise claude-quota-config --enabled true` ; inspection :
`reprise/reprise claude-quota-status`. Le scheduler installé doit pointer vers cette
release.

**Source et destination :** un événement `rate_limit` / `exceeded_limit` du journal renderer ReClaude peut être reconnu alors que la disponibilité `current_quota_status` reste `unknown` (compte/pool non attribuables, source périmée ou aucun contrôle courant). Ce sont deux dimensions distinctes. Un message de quota affiché dans **un autre Desktop** n'est pas une mesure de la conversation ciblée. Reprise doit conserver l'interruption correctement attribuée et chercher une continuation native **dans le même chat** à l'échéance ; il ne doit pas attendre indéfiniment qu'un compteur global devienne connu. La livraison réelle bout-en-bout de cette politique reste à valider dans #132 ; voir [contrat quota](../../contracts/QUOTA-CONTINUATION-CONTRACT.md) et [protocole local](../../runbooks/QUOTA-LOCAL-ACCEPTANCE.md).

## Canaux de reprise — fin de la voie Accessibilité (issue #96)

Le helper Accessibilité `ClaudeQuota` (`ClaudeQuota.swift`, binaire du même nom
dans le bundle) est retiré du projet. Depuis le lot #124, le canal actif est le
**dispatch natif QTi** (socket `~/.reprise/run/quick-entry.sock` tenu par
le daemon `claude-desktopd` ; l'injection ReClaude est client relais, #130 —
fusion du 10/11/2026, un seul socket ; emplacement #323). Un transport `accessibility` persisté dans
le scheduler n’est pas migré automatiquement : `run_native` échoue en fermeture
(`unknown_transport`, aucune soumission) tant que l’opérateur n’a pas choisi un
canal supporté. L’observation locale non AX par le journal du renderer
(`reprise claude-quota-status --observe-renderer-log`) reste disponible.

Traçabilité issue #96 : suppression du helper AX et de sa branche dans
`run_native` ; la garde `unknown_transport` est conservée et s’applique aussi au
transport `accessibility` persisté (aucune migration, aucun repli silencieux).

## Connecteur unifié livré (#31)

Voir [CLAUDE-CONNECTOR.md](CLAUDE-CONNECTOR.md) : installation native autonome,
réception/remise des tâches et délégation par un seul serveur MCP. Pour les
continuations, le planificateur passe par le dispatch natif QTi
(`quick_entry/submit` sur le socket ReClaude) — depuis la fusion #130, le
daemon `claude-desktopd` détient le socket et doit répondre au greeting Quick
Apply. `claude-desktopd` est un enfant de `Reprise.app` lancé à son ouverture (#564) ; un
socket orphelin ou de protocole inconnu exige une vérification, sans
remplacement automatique. Le relais de l’application liée reste un état
distinct du daemon prêt. Les verrous de lancement Reprise coordonnent les entrées
de la release courante, mais ne sont pas lus par d’anciens lanceurs. Le greeting
confirme uniquement le protocole Quick Apply : il n’identifie pas la release qui
sert le socket et ne prouve pas que le relais est chargé. Un socket existant
n’est jamais remplacé ni reconfiguré automatiquement, même s’il répond au greeting.

## Connecteur mémoire séparé — retiré (#324)

Depuis la décision #324 du 30/11/2026, `claude-integration-plan` n'accepte plus `--memory-access`, `--memory-project-id` ni `--memory-scope-id`, et n'écrit plus d'entrée `mcpServers.reprise-memory`.

Pour une installation antérieure :
- `claude-integration-inspect` renvoie `memory_connector_legacy`, et `memory_entry_unmanaged` pour une entrée personnalisée ;
- `claude-integration-verify` refuse l'installation tant que l'entrée ou la sélection mémoire du manifeste subsiste ;
- le plan suivant porte `retired_memory_connector`. Il retire l'entrée gérée (empreinte `memory_entry_sha256` du manifeste) ainsi que les clés `memory` et `memory_entry_sha256`, puis l'apply publie le résultat avec sauvegarde.

Une entrée `reprise-memory` non gérée ou personnalisée reste refusée, jamais supprimée en silence : l'opérateur la retire lui-même. Les entrées tierces sont conservées. Les faits stockés ne sont pas supprimés.

## Entrées du manifeste : ambiguïté refusée

Si la configuration réelle contient une entrée dont l'empreinte diverge du manifeste géré, l'installateur refuse d'installer ou de retirer sans écrire. Une migration gérée vers l'entrée gérée n'est possible que si l'empreinte de l'entrée historique correspond exactement au manifeste ; sauvegardes, contrôles de concurrence et plans existants sont conservés. Une entrée tierce distincte reste préservée tant que le connecteur géré est présent ; l'inspection expose les noms configuré et déclaré ainsi que leur concordance.

## Claude Code (CLI) : entrée MCP `reprise-harness` gérée (#295)

Module `claude_code_integration.py`, commandes `reprise claude-code-integration-inspect|plan|apply|verify`
et composant `claude-code` de `managed_update`. Distinct de l'intégration Desktop ci-dessus.

**Contrainte opérateur (28/11/2026)** : le fichier de configuration utilisateur de Claude Code
n'est jamais lu, parsé ni réécrit par Reprise. Lecture : `claude mcp get reprise-harness` ;
écriture : `claude mcp add-json reprise-harness '<json>' -s local` et
`claude mcp remove reprise-harness -s local`, une entrée à la fois. `claude mcp get` n'accepte
pas d'option `-s` (Claude Code 2.1.332 ; entrée absente : `No MCP server named "reprise-harness"`) : le module exige la ligne
`Scope: Local config (private to you in this project)` et refuse tout autre scope
(aucune entrée locale qui masquerait une entrée user/project).

- **Scope local** : les commandes s'exécutent avec `cwd = --workspace` et `HOME = --home` ;
  la clé projet du scope local est celle que le CLI dérive de ce cwd (à confirmer en conditions réelles
  pour un worktree).
- **Binaire** : `--claude-program` absolu ou résolution `PATH`, puis contrôle (fichier existant,
  exécutable, propriétaire, non modifiable par tous). Le chemin donné est conservé
  (`~/.local/bin/claude` suit les mises à jour du CLI).
- **Valeur souhaitée** : `<App Support>/Reprise/integration-releases/<identity>` (release immuable,
  pas un build purgeable), `expert_mcp.py --project-root --socket --desktop-socket`, plus
  `--metaai-config` seulement si `connections/metaai.json` existe (un chemin explicite absent
  arrêterait le serveur). Sans `--state`/`--chatgpt-state` (résolution App Support via
  `app_paths.bundled()` ; le plan refuse un état non standard), sans `--chatgpt-dispatch` (#282),
  sans `--tools` (tous les outils, `wait_result` compris).
- **Manifeste** : `~/Library/Application Support/Reprise/claude-code-integration/managed.json`
  (valeur souhaitée, origin `reprise-managed`, `updated_at`, release, programme, workspace).
- **Plan** : sans effet de bord hors `claude mcp get` (qui lance le contrôle de santé du CLI) ;
  empreinte sur la valeur observée normalisée (statut de santé exclu, variables d'environnement
  réduites à un condensat), le manifeste et la présence de la release. `apply` refuse un plan périmé.
- **Propriété** : une entrée locale non gérée ou modifiée n'est remplacée qu'avec `--adopt-existing`
  (consentement explicite ; la sortie `get` précédente est sauvegardée en 0600 pour restauration
  manuelle). Le retrait (`--action remove`) n'agit que sur la valeur gérée intacte ; une valeur
  modifiée par l'utilisateur est préservée (arbitrage #295). Si `add-json` échoue après `remove`,
  seule une valeur précédemment écrite par Reprise est ré-inscrite.
- **verify** : présence, scope, commande exécutable (ENOENT d'un build purgé → `command_missing`),
  statut `Connected`, concordance avec le manifeste, release intègre, sonde `tools/list` directe
  (`wait_result`, `reprise_delegate`…). En cas d'écart, renvoie `findings` et `next_step` ; `repair_plan`
  n'est prêt à appliquer que sans adoption (entrée gérée morte, release purgée, entrée absente) —
  sinon `repair_plan: null` et `requires_consent: adopt_existing`. `apply` renvoie `ok: false`
  (code 1) si `claude mcp get` ne confirme pas `Connected` après inscription. Contrôle consultatif du `project_root` (#288 point 4) : arbre propre et HEAD contenu
  dans `refs/remotes/origin` — relatif au dernier fetch, jamais de fetch ni de correction.

```sh
reprise claude-code-integration-verify --workspace CLAUDE_WORKSPACE
reprise claude-code-integration-plan --workspace CLAUDE_WORKSPACE [--project-root CLONE] [--adopt-existing] > plan.json
reprise claude-code-integration-apply < plan.json
```

À chaque déploiement, `managed_update plan --components app,claude-code` ré-inscrit l'entrée gérée
vers la release du nouveau bundle (jamais d'adoption implicite) ; `verify` du reçu exige `ok` du module.
