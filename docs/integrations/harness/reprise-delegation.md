---
name: reprise-delegation
description: Use configured Reprise MCP tools for bounded expertise, independent review and batch generation, with explicit permissions, durable receipts and useful clarification.
---


## Passation entre harness — règle commune

Pour un travail suivi sur GitHub : lire le dernier checkpoint de l’issue avant d’agir ; lier la branche avec `gh issue develop`. Utiliser un seul responsable `agent:<harness>` avec `work:active`. Avant de suspendre et proposer la reprise : pousser les commits autorisés, vérifier le SHA distant, publier un checkpoint (branche, commit, preuves, non publié, actions en vol/incertaines, prochaine action et validation), retirer son label `agent:*` et passer à `work:available`. Si une condition externe empêche de continuer, utiliser `work:blocked` et expliciter cette condition. Ne pas prendre le travail d’un responsable actif sans coordination. Pour reprendre, annoncer la prise en charge, poser son `agent:*` et `work:active`, puis relire l’issue pour détecter une revendication concurrente. Ces labels ne sont pas un verrou atomique ; une automatisation nécessite une réservation Reprise réconciliée. Voir [HANDOFF-CONTRACT.md](../../contracts/HANDOFF-CONTRACT.md). Cette règle est commune à tous les modèles, indépendamment du rôle coordinator.

## Implementation capability

Read [CODEX-EXECUTION-CONTRACT.md](../../contracts/CODEX-EXECUTION-CONTRACT.md). The default mode is expertise (read-only). Request `mode: "implementation"` only when `reprise_backends` lists it for Codex and the operator authorized this project. It applies edits and local checks under native workspace-write permissions. Follow-ups inherit their original mode; do not promote a review or treat workspace writes as permission to publish/deploy. Native approval requests remain explicit and are never auto-approved by this bridge.

## Harness roles and continuity

See [HARNESS-ROLES-CONTRACT.md](../../contracts/HARNESS-ROLES-CONTRACT.md) for the configurable supervisor/technical lead/worker roles, scheduled quota recovery without mandatory pre-measurement, useful session replacement without loops, and user-proposed session archiving. These are target requirements, not a claim that the current runtime implements them.

## Host-agent operating instructions

Read [REPRISE-AGENTS.template.md](../../templates/REPRISE-AGENTS.template.md) only when the operator explicitly selects `agent_role: coordinator` for the host model (for example to evaluate ASI1 in that role), or when preparing that optional profile. Its presence does not activate it for other agents. Apply this profile within existing operator permissions. The template is distributed beside this skill; adapt it to the harness instruction mechanism without replacing personal instructions. Systematic delegation is conditional on the coordinator/operator policy, not required of every capable model. Free fallback routes must be discovered and authorized, never assumed. When the coordinator profile is active and the host model of the session is ASI1, read [ASI1-ORCHESTRATOR.template.md](../../templates/ASI1-ORCHESTRATOR.template.md) as its operating complement: full-perimeter orchestration (subagents, Reprise delegation, model routing, goals, schedules, background jobs) with one bounded loop per batch. The same activation discipline applies: distribution is not activation, and the complement binds only the session whose operator selected both the coordinator role and this engine.

## Discover the installed integration

Managed installations expose this skill through a provider scoped to the selected Harness profile. Legacy installations may have a global copy; do not infer an active integration from that copy. Use the actual tools exposed by that profile. The names below describe the `reprise_experts` server convention, not a guarantee that every profile has loaded it. Nuance: a deployed managed profile is not necessarily regenerated after the rename — legacy profiles may still expose the `mcp__reprise_codex__*` prefix until the next installation/regeneration; both conventions refer to the same server. Configuration written, integration loaded, tools discovered and an exchange confirmed are distinct levels of evidence.

Start with `mcp__reprise_experts__reprise_backends`. Read its returned `project_root` and configured capabilities before sending work. The bridge is bound to that project: do not infer the project from the skill alone or send another repository without explicitly reconfiguring the integration. Availability does not establish authentication, billing or remaining quota. Do not invent a backend, model identifier or tool absent from discovery. Model routing is an implementation choice; use the capabilities actually reported rather than treating example model names as a permanent policy.

## Bound the investment

Use `mcp__reprise_experts__reprise_delegate` only when it is exposed by the selected integration and the task benefits from another expert. Choose `kind` from `expertise` (a question or an analysis; Reprise adds no format, so ask for an algorithm, invariants or a contract when you need them), `review` (actionable findings with evidence), or `batch` (one coherent bounded generation task). Start with `level: "standard"` when sufficient; `deep` is for a concrete reasoning difficulty, sensitive review or documented unsuccessful approach. A missing fact is not, by itself, a reason to spend a more capable model's inference budget.

Give the objective, acceptance criteria, established facts, remaining uncertainties, project-relative paths and the smallest useful context. State explicit permissions and constraints, including whether changes or external calls are authorized. Do not forward secrets, full chat history, credentials or permissions from another harness. Break a large job into bounded lots; do not start parallel delegation cascades. Returned text or patches still require the requester to apply and verify them with deterministic tools. An expert's claim is not proof that a patch applies or tests pass.

## Clarify before repeating; escalate reasoning separately

These rules apply to every model, including inexpensive models. Ask the requester a targeted question when a determining fact is missing, interpretations conflict, or an attempt repeats without progress. State what is known, the blocking uncertainty, attempts and errors already observed, and the minimum answer needed. Useful open questions, challenges to the framing and alternatives are welcome. Group independent questions and continue independent work where possible.

The requester first checks its available information or performs a bounded deterministic check, then asks the user when a fact, preference or permission remains missing. Never invent an answer or treat elapsed time as permission. Clarification supplies missing facts; escalation changes author or reasoning capacity when the reasoning is outside the current model's reach. After two failures on one aspect, change approach or author instead of repeating the same attempt or the same question indefinitely. Do not let a lightweight model loop on an unsuitable task.

There is currently no automatic durable clarification protocol. In manual mode, return a clearly identified blocking question and the checkpoint needed to continue; the requester answers or asks the user. Where a supported session follow-up exists, continue with that answer and only the relevant changes. A question in returned text does not create a service-level waiting state. The target protocol in [CLARIFICATION-CONTRACT.md](../../contracts/CLARIFICATION-CONTRACT.md), including durable intermediate questions, deduplicated answers and suspension/resumption, is **not implemented**. Do not invent question/answer tools or claim these guarantees from this instruction alone. Session reuse may retain context; never promise a shared cache or savings inferred from latency.

## Recover receipts before continuing

Persist a unique `request_key` locally before every inference call, including follow-ups and aliases; retain it after a lost reply. If you omit it, Reprise generates one and returns it with `request_key_generated: true`: save it at once, and after a lost reply find it with `reprise_requests` before resending (décision opérateur 23/12, #682). Supply `parent_request_key` for child delegations. Use `reprise_requests` to list recent project requests or retrieve one by key, and acknowledge a received receipt explicitly. Replaying a key does not start a new attempt. After a timeout, lost response or uncertain parent, inspect the durable receipt before any resend; do not choose a new key to bypass an uncertain-attempt barrier. See [DELEGATION-PERSISTENCE.md](../../contracts/DELEGATION-PERSISTENCE.md).

### Non-blocking execution via subagents (recommended)

Use Reprise delegation (`reprise_delegate` with `return_mode="receipt"`, then `wait_result`) as the primary path. When the host harness exposes background subagents (or equivalent async runners) and a delegation or its wait may take more than a few seconds — or exceed the MCP client's per-call timeout (180 s observed on Antigravity, 22/12/2026) — wrap the call and its `wait_result` loop in a dedicated subagent so the coordinator stays responsive and wakes on notification instead of polling.

- Skip the wrapper for quick read-only calls (`reprise_backends`, `reprise_requests`, `reprise_health`) or fast synchronous checks.
- Reuse the same subagent/session for close follow-ups when supported; parallelize only independent lots.
- Pass the `request_key`, baseline, scope and acceptance criteria explicitly, and request a compact factual return (status, receipt/SHA, checks, blockers).
- If the host has no subagent tool, stay on `return_mode="receipt"` and chain bounded `wait_result` slices (`<= 150 s` on clients with a 180 s timeout) without re-dispatching.


### Bounded receipt retrieval (receipt-json-v1)

Discover these optional parameters in the installed MCP schema before use.
Historical calls default to `full`, including the recent-request list; their
response format and explicit acknowledgement remain supported.

Persist `request_key` before calling any inference tool with `return_mode="receipt"`
(`reprise_delegate`, `reprise_followup`, `codex_review`, `codex_followup`).
Prefer compact receipts for delegation and continuations, then read only useful pages.
The complete result is persisted before the compact manifest is returned,
including on replay. `return_mode` defaults to `full`; a full-mode result above 48,000 characters is returned as its receipt manifest (`return_mode_effective="receipt"`, delegation `status`, no `response`), to be read with `view="page"`. A receipt manifest carries the delegation `status`, so `needs_review` is never shown as finished. `return_mode` is removed before
backend prevalidation, payload construction, identity and signature. Switching
modes never starts a second inference. Existing admission and uncertainty
barriers remain in force.

1. Read `reprise_requests(request_key=key, view="receipt")`. The manifest contains
   `status, request_key, state, attempt_id, phase, turn_completed,
   terminal_evidence, next_action, acknowledged, available, format,
   total_length, result_sha256`, without result content.
2. If available, retain the fingerprint and request `view="page", offset=0,
   max_chars=6000, result_sha256=fingerprint`. Each page adds
   `offset, text, returned_length, has_more, next_offset`. Follow `next_offset`
   with the same fingerprint until `has_more=false`; the terminal offset is null.
3. Concatenate fragments in order, verify total length and SHA-256, then decode
   JSON. Explicitly acknowledge through `view="receipt", acknowledge=true`
   afterwards. Only `state="recorded"` can be acknowledged; pages cannot
   acknowledge, and reads never acknowledge implicitly.

A result with `status` `blocked_owner` or `blocked_session` is `recorded`: no turn was
submitted, so an equivalent delegation may be requested again under a new `request_key`.
`running`, `awaiting_approval`, `needs_review`, `blocked_permission` and any exception
keep the attempt unacknowledged and block an equivalent redispatch; reconcile it without
redispatching. `interrupted` is terminal but `turn_completed` stays false: a confirmed stop
is not a finished deliverable. `turn_completed: true` only means the turn ended and its answer
was captured; read the answer to know whether the requested work was delivered.

### Detached turns and reconciliation

Four budgets are separate. `wait_seconds` bounds only this client's wait (default 30): when
it expires, `turn/interrupt` is **not** called, the native turn keeps running, and the
receipt stays `status="running"` with `phase="active"` and `next_action="reconcile"`. The
native `thread_id` and `turn_id` are persisted before the wait, so a reconnect, restart or
compaction observes the turn instead of resending it.
Budgets accepted per backend: `codex` all four; `claude-desktop` `wait_seconds` and
`stop_on_deadline`; `metaai` and `chatgpt` only `wait_seconds` (their admission is
asynchronous, so it is ignored: collect with `wait_result(request_key=..., wait_seconds=240)`,
re-entrant, never re-dispatch); every other backend none. Any other budget is refused before
admission with a typed error (#279): JSON-RPC `-32602`, `data.kind="budget_not_supported"`,
`data.backend`, `data.budgets` (refused) and `data.allowed`; resubmit without them. `inactivity_seconds` only produces a
diagnostic (`inactivity_observed`, `idle_seconds`, `events_observed`); it never stops the
turn. A new ChatGPT conversation for an already-polluted thread has no primitive yet (#373): the validated workaround is stopping the holder-owned app instance (never the operator ChatGPT or a non-holder ReChatGPT) so the holder relaunches it on a fresh `index.html` page at the next dispatch — do not confuse the ephemeral `probe` instance (terminated in its `finally`) with the persistent one. A receipt can be acknowledged only in `state="recorded"`; for any other state the refusal must name the state and the permitted action (#374). An externally-proven complete answer (sentinel + `response_complete: true`) must never be left `incertain` nor reconciled by hand: the registry itself must make such receipts terminal (#374) — manual reconciliation is prohibited by decision of the operator (07/12/2026). An interruption happens only through `reprise_reconcile(action="stop")` with an
explicit authorized `reason` (`user_stop`, `execution_deadline`, `budget`), journaled and
tested; `execution_seconds` plus `stop_on_deadline=true` is the in-call variant of that same
explicit path. A timeout is never proof of failure, stop or completion.

`reprise_reconcile(request_key=..., action="observe")` reads the native turn (loading the
thread with `thread/resume` when needed, without starting a turn) and reports one of
`active`, `awaiting_approval`, `finished`, `interrupted`, `owner_unavailable`. A late final
message is captured into the durable receipt, then `delegation_collect.py` can retrieve it.
When the native history or its final text is not restitutable, the result stays
`owner_unavailable` with `next_action="collect"`: no automatic retry, no new turn and no
manual SQLite edit. Approval requests are recorded as `awaiting_approval` with
`pending_request`; the bridge never approves on a human's behalf and never kills that turn
implicitly. `delegation_collect.py --observe` prints the same read-only manifest, and
`reprise_requests view="receipt"` carries `phase`, `turn_completed`, `terminal_evidence`
and `next_action`. There is no polling loop: reconcile is an explicit call.

`format="receipt-json-v1"` describes JSON of the entire persisted `result`
object: sorted keys, compact separators, `ensure_ascii=False`, no Unicode
normalization. Lengths and offsets count Unicode code points. SHA-256 hashes
the canonical UTF-8 bytes; supplied hexadecimal fingerprints are case-insensitive.
The consultation status does not replace the expertise status inside `result`.

Both compact views require `request_key`. Only `page` accepts `offset`
(nonnegative integer, default 0), `max_chars` (1..6000, default 6000) and
`result_sha256` (64 hex digits). Offset > 0 requires the fingerprint.
JSON integers such as 1.0 are accepted and normalized; booleans, fractional
values and unknown arguments are rejected.

Absent result: `available=false`, null length/fingerprint, no page fields.
Unknown key: `not_found`. Fingerprint mismatch: `result_changed`, no fragment.
Offset beyond the total: `invalid_offset`, no fragment. Offset equal to the
total: empty terminal page. Compact blocked delegations retain their blocking
status and point to an existing uncertain request when applicable.

Compact responses are limited to 7000 serialized code points, including
JSON-RPC envelope, MCP text-block escaping and metadata. Oversized fragments
are deterministically halved, reserialized and checked; returned lengths and
offsets describe the actual fragment. JSON-RPC ids must serialize to at most
256 code points for compact calls; larger ids are rejected before dispatch
(stdio error response uses a null id). Sizing reserves the maximum id and
acknowledgement overhead so neither changes page boundaries.

Fragments may split a grapheme or JSON token: decode only after assembly.
Cumulative pages consume context and remain subject to later compaction.
The historical list and other tools are outside the transport guarantee.
Retrieval cannot recover content already truncated by backend collection.
No transaction spans pages or inference; no SQLite migration, dependency,
backend fallback or automatic retry is introduced.

Use `mcp__reprise_experts__reprise_followup` only for an owned returned session, with its thread ID and explicit `backend` (`codex`, `claude-code`, `chatgpt`, `dsh`, or `autoclaw`). It retains the recorded model and effort. For the same subject or project, prefer continuing that session over opening a new one while the required competence level is unchanged: the expert keeps its prior exploration of the project and the stable instructions, which reliably saves turns, cost and latency; remote prefix-cache reuse itself is not guaranteed. Open a new session when the competence level changes, the subject diverges or the remote history has become unwieldy. Send the answer or changed facts rather than full history. Legacy bridges may also expose the Codex-specific `codex_followup` alias; use it only if actually discovered. Follow-ups are not a bidirectional Claude Desktop channel.

Respect `quota_blocked`, `budget_blocked`, `busy`, `running`, `awaiting_approval`, `interrupted`, `owner_unavailable`, `blocked_permission`, `needs_review`, `billing_unverified` and `blocked_auth`. No repeated polling, automatic retry, credential copying, authentication on the user's behalf or paid API fallback. A wait expiry is not a failure, a stop or a completion; it may already have consumed quota and truncated output is incomplete. Active turns are serialized per backend via `expert_active_turns` slots (manifest capacity). No backend has a local daily call cap: `--daily-limit` was removed (#276) and `expert_calls`/`quick_calls` counters are inert. Provider checks, including the current Codex 5% reserve, remain in force. Explicit user budgets remain separate from provider quotas.

## Backend and quota limits

Codex is the default backend. Explicit `claude-code` is auto-detected at standard paths (`PATH`, `~/.local/bin/claude`, Homebrew) and verified natively via `claude auth status --json` (env allowlist strips API keys, never auto-routed — Golden Rule 20/12). In expertise it has no tools: only the question and the evidence attached by Reprise are supplied. When `reprise_backends` lists `implementation` for `claude-code`, delegate code changes with `backend: "claude-code"`, `mode: "implementation"`, `issue: <n>` and `return_mode: "receipt"`, then chain `wait_result`: a turn can last 20 min (`standard`) or 45 min (`deep`), beyond the MCP client timeout. The worker edits files in the issue worktree and commits through Reprise; it has no shell. Prefer this route to launching `claude -p` yourself (choix d'agent, à valider). For any backend, pass `issue` to review the branch of `<workspace>/issues/<n>` (Reprise attaches its diff, uncommitted changes included) and `paths` for full files; do not paste a diff in the question. If that worktree does not exist (framing review, no code yet), Reprise creates it: never create it yourself, and never in another agent's workspace (décision opérateur 26/12, #740). Read `review_source` in the result for the version reviewed and anything left out (décision opérateur 22/12, #675). Its remaining quota is unknown. AutoClaw v2 (`zcode` headless, #321) and DSH (`reprise-dsh`, #320) are active backends; omitting `dsh_route`/`autoclaw_route` selects `AUTO_ROUTES` (`asi-cloud/asi1` free, `GLM-5.3` included) by default (operator decision 20/12). Offer another engine only after inspecting configured capabilities and billing; never claim a fallback occurred when no alternate adapter ran.

Explicit `backend: "claude-desktop"` uses the structured Quick Apply submission contract: bounded prompt, optional images/files (each under 30 MB) and optional UUID `chatId`; omission lets Desktop choose the active conversation. It dispatches a full turn (`dispatchOnQuickEntrySubmit`). Native overlay submission requires separately granted macOS permissions and a supervised driver; the bridge does not open or automate the UI. Persist `request_key` before submission; do not retry or fall back automatically.

Orchestrated round-trip (issue #102): when the caller persists a `request_key` and the bridge exposes its `desktop_tasks` store, one `reprise_delegate` call also admits the durable task before dispatch and collects the answer. The augmented prompt carries the `request_key` and instructs Claude to call back the MCP connector (`get_task`, then a validated `submit_result`). A successful dispatch yields `finished` with `admission_only: true`, `response: null` — an admission receipt, not an answer. The bridge may then run a bounded wait (`max_wait`, capped at 600 s) and, if a validated `submit_result` arrives, returns `response` with its SHA-256 fingerprint (`result_sha256`). Re-calling with the same `request_key` never dispatches twice: the one-attempt barrier returns the recorded answer or an explicit `admission_only` receipt. If no MCP return channel is available, the call fails before dispatch (`return_channel_unavailable`, `automatic_fallback: false`); no implicit second dispatch on ACK loss, wait expiry or restart. Do NOT bypass this route with direct pushes (`cdp/resume` over the quick-entry socket, manual prompt injection into the chat): those leave no durable receipt (`reprise_requests` returns `not_found`), defeat reconciliation and idempotence, and were the observed failure mode on 05/11. Claim attribution (`claim_key`/`attempt_id`) is required before declaring a dispatched task handled — arrival in the chat is not handling.

`reprise_quotas` is read-only quota knowledge, with an explicit engine, cached reads by default and optional metadata refresh. Source, opaque account/pool identity, freshness and unknown states are observations, not routing or admission decisions. Unknown is not zero. Claude quota observation is implemented via `claude_code_quota.py` (#15). See [QUOTA-KNOWLEDGE.md](../../contracts/QUOTA-KNOWLEDGE.md).

Requester circuit, versioned (issue #277): every Claude Desktop receipt carries a `circuit` field (`claude_desktop.CIRCUIT_DESKTOP`, version 1) and every Meta AI receipt carries `metaai_taskstore.CIRCUIT_DEMANDEUR` — a self-describing usage contract for the requesting harness. Its rules: the receipt is an ADMISSION, never an answer (`response=null`, `admission_only=true` are normal); `dispatch_ok=false` on Desktop is not a failure because the answer can still arrive through `submit_result`; poll `wait_result` with the SAME `request_key` until `finished` (a timeout resumes the wait, it does not re-dispatch); the final answer lives in `response`/`result.reponse` with its fingerprint/`confiance`; a retry is a NEW key with `retry_of` — on Desktop the one-attempt barrier blocks any second dispatch of the same key, on Meta AI re-calling `reprise_delegate` with the same key only replays the recorded receipt (nothing is re-dispatched). Tests of regression: `test_delegation_desktop_cycle.py::test_receipt_carries_versioned_requester_circuit` and `test_metaai_consignes.py::CircuitDemandeurTests`.

## Target service — not implemented

[HARNESS-SUPERVISION-ARCHITECTURE.md](../../contracts/HARNESS-SUPERVISION-ARCHITECTURE.md) targets one logical service for task receipt, result submission/retrieval and outward delegation. Existing expertise and task-return probes remain separate. The Claude Desktop MCP probe requires the client to invoke `get_task` and `submit_result`; only an accepted final `submit_result` is its result. Quick Apply admission does not prove this return path. Child requests retain lineage and bounded depth/concurrency/budget; no result channel or database transaction should remain held while awaiting inference. Restricted CLI expertise remains restricted. Preserve existing uncertainty barriers; do not present the target protocol as a delivered capability.

### Deliverable and timeout discipline

Give the expert the exact baseline, scope, acceptance checks and enough reads to resolve uncertainty. Request a Git-generated diff checked against a clean baseline, and require an explicit statement of checks actually run. After two failed applications, return diagnostics to the same expert conversation or change implementation method; do not repeatedly regenerate hunk headers. An expired client wait is not a stop: read the receipt, call `reprise_reconcile` and collect a late result instead of rewriting a database state. Only an explicitly authorized stop interrupts the native turn, and it records `turn_completed=false`. Preserve request identity and uncertainty until that reconciliation is evidenced.


### Deterministic local collection

For a complete patch or long answer, avoid manually copying model-visible pages.
The installed helper `delegation_collect.py` reads the configured local state in
read-only mode, checks every offset, total length and SHA-256, then creates a
new private file without inference or acknowledgement:

```sh
python3 /path/to/helpers/delegation_collect.py --state /path/to/state \
  --project-root /path/to/project --request-key saved-key \
  --field response --output /path/to/new-answer.txt
```

Use the runtime Python and paths of the selected integration. `--field result`
(the default) exports canonical JSON. A key does not grant access to another
project scope. Existing output files are never overwritten. Incomplete backend
captures are refused; pagination cannot reconstruct missing text. Native Harness
file-reading tools can still shorten their own display: collect or inspect bounded
ranges instead of treating that display as the full file.

### Précisions de validation #65 (0.1.14)

- La réconciliation initialise la connexion native avant observation. Un `turn_id` absent ou
  introuvable reste incertain : aucun dernier tour du thread n’est adopté par supposition.
- Les anciens reçus sans `delegation_turns` sont raccordés seulement si leur résultat conserve
  les deux identifiants et si `expert_threads` confirme la propriété dans la route configurée
  (projet et socket). Un ancien reçu sans cette preuve reste bloqué, sans SQL manuel ni rejeu.
- Une interruption RPC acceptée n’est pas un arrêt confirmé. Seul le statut natif
  `interrupted` du tour exact autorise le reçu terminal ; refus, perte d’ACK ou tour encore
  actif restent `needs_review`. La cause initiale d’un timeout reste conservée lorsque
  `input_changed` est ajouté ; la collecte tardive ne valide pas les entrées modifiées.
- Les empreintes des entrées explicites sont revérifiées lors de la collecte tardive en
  mode expertise. Les routes et le mode implementation sont persistés avant l’attente,
  y compris si le retour MCP est perdu. Modifier seulement les délais ne contourne pas
  la garde contre les tentatives équivalentes incertaines.
- Une attente d’approbation persistée reste visible tant que le natif ne fournit pas de
  preuve terminale ; l’absence de champ approval dans `thread/read` ne vaut pas accord.
- Aucun collecteur ni superviseur de budget autonome n’est ajouté. Une échéance autorisée
  doit tenir dans la fenêtre d’attente connectée et précéder le diagnostic d’inactivité,
  sinon l’admission est refusée. Une déconnexion ou une demande humaine peut interrompre
  cette surveillance : observer le reçu puis arrêter explicitement si nécessaire.
- Pendant l’attente connectée, le verrou existant protège l’appel actif : une réconciliation
  concurrente renvoie `busy`. Après détachement, l’observation et l’arrêt explicite deviennent
  disponibles ; aucune réservation par PID ne demeure après le retour normal.
- Les intégrations gérées avec délégation incluent désormais `reprise_reconcile` dans leur
  allowlist lors du prochain plan/apply. Les anciennes installations nécessitent cette
  migration explicite ; remplacer les fichiers de la release ne suffit pas. Aucun profil
  réel ni service n’est modifié par le lot.
- Les tests utilisent exclusivement des fixtures. L’essai long natif, la continuité réelle
  après fermeture du client et le déploiement restent à valider séparément par l’opérateur.

### Desktop response wait (issue #111)

Expose `wait_result` on `reprise_experts` through the integration allowlist.
Run `wait_result(request_key=saved_key, wait_seconds=600)` as a blocking
background job owned by the supervisor. Keep the key before starting the job;
do not spend a model turn waiting or repeatedly polling. Default and maximum
are 600 seconds; positive finite fractional seconds are accepted.

Only `request_key` and `wait_seconds` are used; any other argument is ignored and
named in `ignored_arguments` (décision opérateur 23/12, #682).

Results carry `backend="claude-desktop"`, `request_key`, `status` and `next_action`:
`finished` means a committed response (`state=recorded, completed=true, idle=false`,
canonical `result_sha256`, next action `get_result` on the Desktop connector);
`timeout` means pending (`completed=false, idle=true, waited_seconds`);
`not_found` is immediate, and `busy` means eight observers already occupy this
stdio connection. These are observation outcomes, not MCP errors.
Storage unavailability is a distinct explicit error.

For timeout/not_found/busy, `next_action="reconcile"` means: reread the delegation
receipt and Desktop `get_result` with the **same** key, then optionally start
another observer job. It never authorizes dispatch or a new key.
Native Codex `reprise_reconcile` is not compatible with this Desktop procedure.
`await_task` terminates at prompt handoff; `wait_result` terminates at the response
or deadline. Neither timeout nor cancellation stops Desktop inference.

Keyed `reprise_requests` reads now expose late Desktop responses over historical
`admission_only` receipts without changing them: `source=desktop_tasks`,
`delegation_receipt` provenance, and the full historical `delegation_admission`
in full view. Pages contain canonical JSON `{"answer": ...}` with the same hash
as Desktop `get_result`. Collect `answer` for this projection; acknowledge through
Desktop `get_result`. Unkeyed lists retain their historical delegation view.

Each observer owns one read-only SQLite connection and no delivery reservation.
Cancellation notifications and EOF release workers without changing task state.
The next managed integration plan grants this tool and a 630000 ms call timeout;
existing profiles require explicit plan/apply and client reload. Validate a real
long-lived background call independently; source/schema checks do not prove it.

## Reprise après réponse perdue (issue #22)

- `reprise_requests` sans `request_key` liste les 100 dernières demandes avec
  `thread_id` (tour natif, sinon résultat persisté) et `backend` : l'appelant
  choisit la session à poursuivre via `reprise_followup` sans autre lecture.
- Un tour `dsh` dure au plus 900 s (`execution_seconds` le réduit). Coupé, il rend
  `timed_out` avec `resumable: true`, `thread_id` et, s'il y en a, `partial_response` :
  poursuivre par `reprise_followup` avec ce `thread_id`, sans réconciliation
  (choix d'agent, à valider). Préférer `return_mode="receipt"` puis `wait_result` : en
  mode `full`, le pont reste occupé jusqu'à la fin du tour et le client MCP peut couper avant.
- Hors ce cas, `timed_out` ou une réponse perdue laissent la demande `indeterminate` ; la
  barrière d'ancêtre et de signature de `begin()` refuse alors toute demande
  équivalente jusqu'à réconciliation (`reprise_reconcile`, voir aussi
  `release_undispatched`, #265). C'est voulu : jamais de double exécution.
- Tactique validée le 23/10 : déléguer en **tranches bornées** (diff d'abord,
  aucune commande de vérification dans le même tour). Un lot complet a produit
  `timed_out` à réponse vide là où la même charge en tranches a abouti.

## Outils Reprise dans une session DSH lancée par Reprise (issue #754)

- À chaque tour, l'overlay `--patch` déclare le pont Reprise (`reprise_experts`) : DSH le lance hors du bac à
  sable de `bash`, et l'agent n'ouvre jamais l'état de Reprise. Le profil `reprise-dsh` n'est pas modifié ; s'il
  porte déjà l'intégration installée, rien n'est ajouté (choix d'agent, à valider).
- L'agent reçoit les outils et les backends du demandeur, pas davantage. Les tests déclarés du projet
  (`reprise_verify`) lui sont toujours ouverts. Une demande de l'opérateur ouvre tous les groupes du profil
  `desktop`, et GitHub en lecture seule (`reprise_gh`) si ce service est utilisé (choix d'agent, à valider).
- L'agent peut appeler toutes les routes du demandeur, y compris une autre session DSH (`backend="dsh"`). Chaque
  délégation compte pour un saut, trois au plus, et trois sessions DSH au plus tournent en même temps. Le choix
  automatique n'élit jamais un backend déjà dans la chaîne (décision opérateur 27/12, #767). La chaîne passe par
  `--call-chain`, au cas où le client MCP ne transmettrait pas l'environnement.
- En mode PTC, ces outils s'appellent depuis `run_code` (`tools.mcp__reprise_experts__…`), dont chaque programme
  est borné (300 s, voir `PTC_TIMEOUT_MS`). Pour une délégation longue : `return_mode="receipt"`, puis `wait_result`.
