# Contrat — moteur de politique en mode ombre (#325)

Statut : **livré en ombre** (30/11/2026). Le moteur ne prend aucune décision : il
observe les décisions de routage réelles, calcule son propre verdict, compare et
journalise. Promotion en décision : hors de ce lot, après approbation opérateur.

## Composants

| Module | Rôle |
|---|---|
| `reprise/policy_engine.py` | Datalog stdlib du spike, durci : erreurs `PolicyError`, arité et sûreté des règles vérifiées au chargement, stratification vérifiée, bornes (faits, itérations, temps → `PolicyLimitExceeded`), arbre de preuve JSON (`proof_tree`). |
| `reprise/policy/routing.dl` | Règles R01–R14 et C01, sources en commentaires `%@` (reprises dans la preuve). Partie 1 : coordinateur (spike, parité testée). Partie 2 : admission de route, **politique cible**. Dans le bundle, le fichier est aplati en `routing.dl` (payload plat) ; `policy_path()` cherche les deux emplacements. |
| `reprise/policy_facts.py` | Faits en **lecture seule** (via `sqlite_wal_kit`, `query_only`) : `backend_registry`, `experts-manifest.json`, `expert.sqlite` (`route_admissibility`, `route_refusals`, `routing_events`, `delegation_requests` de `delegation_store` pour R09 — rapport seulement, aucun contexte de requête aux points de routage), `gh-state.sqlite` (`work_issues`, R14 ; ancien `gh-work.sqlite` importé puis conservé). Base ou table absente : faits `unknown`, jamais d'exception. `quota_observations` n'est pas lue (clés de route HMAC non joignables à un backend). |
| `reprise/policy_shadow.py` | Point d'entrée `observe()` : ne lève jamais, ne retourne rien ; journal, rejeu, rapport. |
| `reprise/route_confidence.py` | Fiabilité estimée par route (faits incertains). |
| `reprise/rule_proposals.py` | Proposeur hors circuit, registre des propositions, CLI `reprise policy`. |

## Politique cible encodée (décision opérateur du 30/11/2026)

- **R02** (verrouillée) : élection/repli automatique seulement si la classe est `free` ou `included` (un plan à coût fixe doit être utilisé au maximum), retour synchrone, backend configuré et sans veto. Jamais `paid` (à l'usage) ; `unknown` reste fail-closed. La classe est celle **mesurée** dans `route_admissibility` (absente = `unknown`), comme `routing_events.admissible` ; la déclaration du registre est exposée à part (`declared_billing`). Pour `dsh` et `autoclaw`, la classe se lit au niveau de la **route** (`route_billing(B, Route, Classe)`, source `backend_registry.ROUTE_BILLING`) : route automatique en automatique, route nommée à l'admission explicite ; une route sans facturation déclarée vaut `unknown`.
- **R03** (verrouillée) : `ironclaw` (`paid`) et `antigravity-cli` (`non_private`) ne sont jamais élus automatiquement (`NEVER_AUTO_BACKENDS`).
- **R04** (#310 décidé) : une route `paid`/`unknown` **nommée** explicitement est admise ; sa classe est journalisée (`named_billing`) et comptée à part dans le rapport. La règle de refus du spike n'est rejouée qu'avec `flag(r04)`, pour la parité.
- **R05**, **R13** (verrouillées) : `quota_blocked` observé et route distante non prouvée excluent l'élection automatique.
- **C01** : faits de fiabilité `reliable/unreliable/reliability_unknown` ; aucune règle de base ne refuse sur ce fait.

Divergences attendues : aucune. Le moteur et le routeur réel lisent la même facturation par route (`backend_registry.ROUTE_BILLING`, via `routing_events.billing_class`) : `policy_facts` émet `routed_backend/1`, `r_route/2` et `route_billing/3` (route automatique `AUTO_ROUTES` en automatique, route nommée à l'admission explicite) ; `dsh`/`autoclaw` ont `auto_route=True` dans le registre. Test matriciel : classes × `never_auto` × asynchrone × vetos, tous backends compris ; test dédié dsh/autoclaw (route `included` élue des deux côtés, `paid`/`unknown` refusée des deux côtés).

## Mode ombre

Points observés, une fois par décision réelle (jamais au preflight) :

| Point | Décision réelle | Comparaison |
|---|---|---|
| `explicit_admission` | `expert_mcp`, `routing_events.admissible(automatic=False)` ; mode `explicit` si l'appel nomme `backend`, `default` sinon | admis / refusé |
| `chain_candidates` | `expert_router.chain_candidates` | premier admissible de la chaîne |
| `substitute_for_target` | `expert_router.substitute_for_target` | admission du backend servi (le classement par prix n'est pas reproduit) |

Divergence : `stricter` (le moteur refuse ce que le réel admet), `looser` (l'inverse), `choice` (autre élu). **Le réel n'est jamais pris pour la vérité** : une divergence n'implique pas que la règle a tort.

Garanties : `try/except` total, import compris ; une erreur, un dépassement de délai (0,2 s) ou un module absent ne change jamais la décision ni les lignes `routing_events` (testé). Journal `policy-shadow.jsonl` dans l'état Reprise, 0600, 4 Mio puis rotation `.1` ; ni prompt, ni chemin, ni `thread_id` ; chaque entrée garde les faits propres à la décision pour le rejeu. Désactivation : `REPRISE_POLICY_SHADOW=0` (`off`, `false`, `no`).

## Faits incertains (route_confidence)

- Seule la **fiabilité** est estimée. La disponibilité connue (`quota_blocked` avec cause et échéance, vetos) n'est pas estimée.
- Beta(1, 1) + observations pondérées par 0,5^(âge/demi-vie). Demi-vie par défaut 24 h, **provisoire** : à caler sur les fenêtres réelles (5 h, hebdomadaire).
- n effectif < 5 → `unknown`. L'état compare la **borne basse** (quantile 10 %) au seuil, avec hystérésis : entrée `reliable` à 0,7, sortie sous 0,6 ; `uncertain` dans la bande sans état établi. Rejoué chronologiquement, sans état persistant.
- Correspondance `terminal_state` : succès `finished/completed/succeeded` ; échec `failed/error/timed_out/timeout/interrupted/needs_review/captured_incomplete/apple_process_failed` ; tout le reste ignoré (`dispatched`, statuts de disponibilité…).
- Fait `reliability(B, État, Succès, Essais, NEff, Dernière, Borne)` : la preuve expose les comptes bruts.

## Propositions de règles

- Proposeur statistique déterministe (`reprise policy proposals generate`) : seuil de fiabilité (route `unreliable` → règle candidate `r_refuse(unreliable_route, B)` en automatique) ; revue de divergences `stricter` répétées (≥ 3 sur 14 jours, sans règle exécutable).
- **Ombre automatique** : toute proposition munie d'une règle tourne en ombre dès sa création (statut `candidate`), évaluée isolément ; l'approbation ne sert qu'à une future promotion. Une règle approuvée reste en ombre dans ce lot.
- Statuts `candidate` → `approved` | `rejected` | `expired` (14 jours après la création, comme #324). Plafond : 20 candidates. Journal par proposition : `created`, `modified`, `approved`, `rejected`, `expired`, `reopened`, `renewed`.
- Refus mémorisé par empreinte : une proposition refusée ne revient que si ses preuves ont au moins doublé.
- Verrous : R02, R03, R05, R13 ne peuvent qu'être resserrées. Le proposeur ne génère aucun assouplissement ; `approve` refuse une proposition `looser` verrouillée ; une règle exécutable ne peut dériver que `r_refuse`. Élire automatiquement une route `included` n'est pas un assouplissement interdit (décision du 30/11). R04 est exclue de l'apprentissage.
- Empreinte : SHA-256 du JSON canonique `{kind, subject, params}` du gabarit (jamais de texte de journal). Stockage `policy-proposals.sqlite` (0600), distinct d'`expert.sqlite`.

## CLI et contrat JSON (contrat de la future UI, figé et testé)

`reprise policy [--state DIR] shadow-report [--json] [--days N]` · `proposals list [--json] [--status S]` · `proposals generate` · `proposals approve <empreinte>` · `proposals reject <empreinte>` (préfixe ≥ 8 caractères).

`shadow-report --json` (`schema: reprise.policy.shadow-report/v1`) : `generated_at`, `window_days`, `enabled`, `decides: false`, `summary` et `by_point` (`decisions`, `agreements`, `divergences`, `stricter`, `looser`, `choice`), `named_paid` (R04 à part, délégations qui NOMMENT le backend seulement : `admissions`, `by_class`, `rule`, `decision`, `excluded_from_proposals`), `errors`, `delegations_to_reconcile` (R09 : demandes `indeterminate`, `null` si illisible), `recent_divergences` (`ts`, `point`, `kind`, `backends`, `actual`, `engine`, `proof`), `candidates` (`fingerprint`, `evaluated`, `changed`, `stricter`, `looser`, `mixed`, `errors`).

`proposals list --json` (`schema: reprise.policy.proposals/v1`) : `generated_at`, `decides: false`, `limits` (`max_candidates`, `expiry_days`, `locked_rules`, `learning_excluded`), `proposals[]` : `fingerprint`, `kind`, `subject`, `status`, `shadow`, `effect` (`stricter|looser|threshold`), `locked`, `rule`, `params`, `evidence` (comptes bruts : `successes`, `trials`, `n_eff`, `last_seen`…), `evidence_trials`, `rejected_trials`, `created_at`, `updated_at`, `expires_at`, `impact` (rejeu des décisions journalisées des 14 derniers jours : `replayed`, `changed`, `stricter`, `looser`, `mixed`, `changes[]` avec `before`/`after`), `events[]`.

Arbre de preuve structuré : nœud `{fact, rule, text, source, negated, children, uncertain}` ; `uncertain` = `{state, successes, trials, n_eff, last_seen, lower}` pour un fait de fiabilité, sinon `null`.

## Pourquoi pas Hyperon (MeTTa) dans l'application

Même score que Datalog au spike (0 divergence sur 58 décisions), mais aucune wheel `hyperon` pour CPython 3.13 (runtime embarqué), dépendance native de 26 Mo, justification à porter à la main et erreurs sans numéro de ligne. Voir [REPORT.md](../../experiments/neurosymbolic/REPORT.md). Hyperon reste hors de l'application.

## Contrôles

`reprise setup check` affiche une ligne `policy-shadow` (charge et stratifie la politique, lit le drapeau ; aucune base ouverte). Tests : `test_policy_engine`, `test_policy_shadow`, `test_route_confidence`, `test_rule_proposals`, `test_policy_spike_parity` (rejeu du banc v2 et des cas adverses du spike, buts gold et AFM en cache : décisions et règles identiques).
