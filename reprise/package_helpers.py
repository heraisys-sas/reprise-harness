"""Build the relocatable helper payload; no runtime or user state is copied."""
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
from package_runtime import metadata, metadata_from_manifest
from yaml_contract import YAML_FILES, yaml_hashes

ASSETS = ('apple_expert.py', 'apple_pilot.py', 'apple_pilot_service.py', 'apple_pilot_transport.py', 'orchestrator_memory.py', 'orchestrator_memory_service.py', 'project_registry.py', 'project_commands.py', 'project_workflow.py', 'project_kanban.py', 'persona_routing.py', 'rankings_commands.py', 'project_recall.py', 'pilotage.py', 'pilotage_tools.py', 'pilotage_config.py', 'claude_session_store.py', 'claude_session_observer.py', 'websocket_transport.py', 'cdp_targets.py', 'cdp_targets.json', 'delegation_limits.py', 'claude_desktop_apply.py', 'claude_quota_log.py', 'claude_quota_banner.py', 'claude_cdp_pipe.py', 'managed_update.py', 'VERSION', 'ironclaw.py', 'install-ux-review.py', 'ironclaw_ssh.py', 'ironclaw_tasks.py', 'ironclaw_connection.py', 'scheduler_service.py', 'harness_integration.py', 'asi1-orchestrator-effort.cjs', 'asi1-prune-last-resort.cjs', 'app_paths.py', 'state_install.py', 'state_setup.py', 'ux_review_setup.py', 'claude_desktop.py', 'claude_desktop_cli.py', 'claude_desktop_quick.py', 'claude_desktop_rpc.py', 'claude_inbox.py', 'claude_expert.py', 'claude_worker.py', 'dsh_expert.py', 'dsh_tools.py', 'claude_quota.py', 'claude_code_quota.py', 'claude_mcp.py', 'desktop_task_store.py', 'metaai_taskstore.py', 'claude_integration.py', 'claude_code_integration.py', 'codex_expert.py', 'expert_mcp.py', 'patch_check.py', 'codex_rpc.py', 'connection.py', 'backend_registry.py', 'routing_events.py', 'external_rankings.py', 'openrouter_adapter.py', 'artificial_analysis_adapter.py', 'dashboard.html', 'dashboard.py', 'delegation_store.py', 'delegation_notifications.py', 'delegation_collect.py', 'delegation_reconcile.py', 'desktop_app_probe.py', 'desktop_job_probe.py', 'desktop_mode.py', 'detect.py', 'engine_events.py', 'engines.py', 'harness-events.cjs', 'harness-output-resume.cjs', 'install-expertise.py', 'install-quick-entry.py', 'local_analysis.py', 'owner_route.py', 'presentation.py', 'private_search.py', 'thread_subject.py', 'prompt.example.txt', 'quota.py', 'quota_knowledge.py', 'reprise_health.py', 'reprise_logs.py', 'reprise', 'run_status.py', 'runtime.py', 'scheduler.py', 'task_archive.py', 'ux_review_probe.py', 'vault.py', 'verdict-schema.json')

ASSETS += ('yaml_contract.py', 'codex_config_update.py',)
ASSETS += ('identifiers.py',)  # Validation partagée des UUID canoniques.
ASSETS += ('review_worktree.py', 'review_snapshot.py')  # #675/#830 : diff, fichiers et snapshot assaini d'une revue.
ASSETS += ('autoclaw_expert.py',)  # #321 : route Reprise → AutoClaw v2 (zcode headless).
ASSETS += ('runtime_paths.py',)  # #323 : chemins des sockets des démons (~/.reprise/run), source unique.
ASSETS += ('desktop_patch.py',)  # #323 : importé par setup_check (patch ReClaude périmé) ; repatch depuis le bundle.
ASSETS += ('dsh_profile.py',)  # #380 : reprise dsh-profile-plan/apply/verify, importé par setup_check.
ASSETS += ('dsh-run-code-description.cjs',)  # Libellé run_code oublié par ASI1.
ASSETS += ('dsh_vm.py', 'dsh_relay.py')  # #313 : reprise dsh-vm, mission DSH en micro-VM.
ASSETS += ('autoclaw_app.py',)  # #779 : file de demandes lue par l'app AutoClaw.
ASSETS += ('remote_agent.py',)  # #770 : agent d'une autre machine, joint par SSH.
ASSETS += ('container_service.py',)  # #313 : service container démarré à l'ouverture de Reprise.
ASSETS += ('setup_check.py',)  # #322 : `reprise setup check`, état de premier déploiement en lecture seule.
ASSETS += ('siri_inbox_acl.py', 'siri_inbox_model.py', 'siri_inbox_store.py', 'siri_inbox_cli.py')
ASSETS += ('intent_status.py',)  # #314 L2 : résumés en lecture pour les App Intents.
ASSETS += ('request_rules.py', 'request_composer_cli.py')  # #314 L1 : règles d'aiguillage et dépôt du panneau « Parler à Reprise ».
ASSETS += ('mcp_transport.py', 'chatgpt_quick.py',)  # mcp_transport partagé (claude_mcp, codex_expert) ; facade dispatch ChatGPT #156.
ASSETS += ('codex_session_owners.py',)  # Issue #170: read-only multi-CODEX_HOME ownership census.
ASSETS += ('chatgpt_capture.py', 'chatgpt_cdp.py', 'chatgpt_holder.py', 'chatgpt_desktop_pipe.py',)  # #161/#658: CDP pipe split into 3 modules + facade.
ASSETS += ('registry_marker.py', 'registry_adopt.py')
ASSETS += ('approval_delegation.py',)  # #117: inert, operator-only scoped grant registry.
ASSETS += ('experts-manifest.json',)  # Déclarations experts #258, requises par expert_mcp.py.
ASSETS += ('vault_status.py',)  # Noninteractive existing-key verification for the privacy UI.
ASSETS += ('memory_admin.py', 'memory_store.py', 'memory_mcp.py', 'sqlite_wal_kit.py', 'reprise_gh_state.py')  # Memory store, MCP tools & Phase 3a WAL/GH consolidation (D07).
# #324 : serveur MCP mémoire (reprise_memory_mcp/adapter) retiré ; memory_integration
# ne fait plus que reconnaître les connecteurs hérités à retirer.
ASSETS += ('memory_integration.py', 'coordinator_jobs.py', 'coordinator_local.py', 'coordinator_candidate.py', 'coordinator_recall.py')
ASSETS += ('delegation_resume.py',)  # Lot C #239 : moteur de reprise observe-only des délégations (tick).
ASSETS += ('app_clones.py',)  # #255 : pilotage UI des clones d'app (clone-inspect/plan/apply/verify).
ASSETS += ('codex_thread_observer.py',)  # #245 : observation lecture seule des conversations Codex récentes.
ASSETS += ('metaai_reprise_build.py', 'metaai_reprise_client.py', 'metaai_ui_dispatch.py',
           'metaai_patch_dylib_path.py', 'metaai_reprise.m', 'metaai_sec_shim.m',
           'metaaid.py', 'metaai_bridge_watch.py')  # #564 lot 3 : metaaid supervisé par Reprise.app ; Redéploiement ReMetaAI via reprise metaai-integration-* (GUI) ; sources .m requises par compile_dylibs().
ASSETS += ('metaai_bundle.py',)  # #318 : paquet de revue Meta AI, importé par expert_mcp.
ASSETS += ('expert_schemas.py', 'expert_slots.py', 'expert_readonly.py', 'dsh_jobs.py')  # Modules extraits de expert_mcp.py.
ASSETS += ('expert_router.py',)  # #271 : importé par expert_mcp après chaque délégation.
# #325 : moteur de politique en mode ombre. policy/routing.dl est aplati en
# routing.dl dans le payload (payload plat) ; policy_engine.policy_path cherche les deux.
ASSETS += ('policy_engine.py', 'policy_facts.py', 'policy_shadow.py', 'policy_shadow_journal.py', 'route_confidence.py', 'rule_proposals.py',
           'policy/routing.dl')
ASSETS += ('filesystem_guards.py', 'integration_kit.py', 'sqlite_store_kit.py')  # Gardes filesystem, primitives d'intégration et helpers SQLite partagés.
ASSETS += ('secret_patterns.py',)  # #335 : motifs de secrets partagés (handoff_checkpoint, reprise_issue_save, reprise_verify).
ASSETS += ('handoff_checkpoint.py', 'handoff_readers.py', 'handoff_service.py', 'dsh-session-read.cjs')  # #335 : checkpoint de passage, lecteur DSH, outil MCP (importés par expert_mcp).
ASSETS += ('checkpoint_completions.py',)  # #335 lot 3 : pseudo-modèle de compaction DSH (importe handoff_checkpoint).
ASSETS += ('handoff_assistant_facts.py', 'handoff_prefilter.py', 'handoff_tool_facts.py', 'assistant-facts.schema.json', 'assistant-facts-pcc.schema.json', 'assistant-facts-local-narrow.schema.json')  # #335 lot 4 + #405 + #406 + #407 : faits côté assistant (AFM local, schéma étroit, PCC par le relais #334), pré-filtre v2 et repli déterministe tool/budget adaptatif, importé par checkpoint_completions.
ASSETS += ('handoff_turn_rank.py', 'turn-class.schema.json')  # #385 : classement local des tours opérateur (AFM), importé par handoff_checkpoint.
ASSETS += ('handoff_envelope.py',)  # #653 lot 1 : enveloppe de verbatim handoff entre étapes.
ASSETS += ('super_team_model.py',)  # #653 lot 2 : modèle multi-domaines, importé par project_workflow.
ASSETS += ('super_team_runner.py',)  # #653 lot 3 : préflight G1, review_panel et council (blind_vote).
ASSETS += ('super_team_lanes.py', 'super_team_ship.py')  # #653 lot 3 : couloirs parallèles et adaptateurs Ship.
ASSETS += ('super_team_cli.py', 'super_team_dispatch.py',)  # #653 / #886 : CLI et exécution parallèle `reprise super-team`.
ASSETS += ('managed_services.py', 'parent_guard.py')  # #564 : services enfants de Reprise.app (reprise service-run) et garde-fou d'orphelin kqueue.
ASSETS += ('service_supervisor.py', 'codex_daemon.py')  # #338 : supervision des services locaux (checkpoint-completions, relais), importé par reprise.
ASSETS += ('doc_provenance.py',)  # #336 : audit de provenance des .md, tableau « À trancher ».
ASSETS += ('fm_serve.py',)  # #600 : client et lanceur de fm serve (le relais #334 est archivé).
ASSETS += ('operator_presence.py',)  # #438 : confirmation de présence avant une écriture opérateur.
ASSETS += ('operator_delegate.py',)  # #441 : voie opérateur de reprise_delegate (CLI reprise delegate).
ASSETS += ('reprise_verify.py',)  # #327 : vérification déterministe, importée par expert_mcp et reprise_issue_save/finish.
ASSETS += ('antigravity_integration.py', 'antigravity_expert.py', 'antigravity_quota.py', 'agy_session.py', 'agy_continuation.py')  # #598 lot 2 : relance agy -r ; #341 : intégration gérée, routes et quotas Antigravity ↔ Reprise ; #552 : clé et réglages agy.
ASSETS += ('claude_code_continuation.py', 'next_wake.py')  # #575 : relance claude --resume (opt-in) et STATE/next-wake.json.
ASSETS += ('claude_direct_sessions.py',)  # #690 : sessions Claude Code hors Reprise (lecture seule)
ASSETS += ('release_cleanup.py',)  # Anciennes releases d'intégration, importé par managed_update et le tick.
ASSETS += ('leftovers.py',)  # #711 : processus restés après un tour, importé par dsh_expert et claude_worker.
ASSETS += ('delegation_report.py', 'delivery_signals.py', 'delegation_history.py')  # #700 : rapport ; #723 : livraisons ; #874 : historique délégations/revues (lecture seule)
ASSETS += ('codex_session_pool.py', 'expert_queue.py', 'delegation_stream.py')  # #781 : pool Codex, file FIFO bornée, streaming incrémental rédigé
ASSETS += ('links_status.py',)  # #538 : liaisons entre applications (lecture seule)
ASSETS += ('client_releases.py',)  # #865 : releases actives des clients MCP (lecture seule)
ASSETS += ('reprise_gh.py', 'reprise_gh_mcp.py', 'reprise_gh_actors.py', 'reprise_gh_pulls.py', 'reprise_gh_autoreview.py', 'reprise_gh_metaai.py', 'gh_integration.py', 'reprise_issue_work.py', 'reprise_issue_take.py', 'reprise_issue_save.py', 'reprise_issue_finish.py', 'reprise_issue_gc.py', 'reprise_issue_photo.py', 'reprise_issue_sweep.py', 'perimetre_guard.py')  # #299 L6 : nettoyage operateur (reprise work gc) ; L1 : registre de travail sur issue ; L3 : prise d'issue (worktree) ; L4 : enregistrement (garde de perimetre) ; L5 : fin (PR vers dev, passation) ; #270 : service gh audité, pont MCP stdio, jetons d'acteur (lot 2), PR/revue/fusion/CI (lot 3) ; #633 : revue croisée auto.
# Documentation durable embarquée dans le payload ; résolue depuis la racine du dépôt.
DOCS = (
    'docs/integrations/claude/CLAUDE-DESKTOP-APPLY.md',
    'docs/runbooks/MANAGED-UPDATE.md',
    'docs/runbooks/SCHEDULER-SERVICE.md',
    'docs/runbooks/QUOTA-LOCAL-ACCEPTANCE.md',
    'docs/templates/REPRISE-AGENTS.template.md',
    'docs/contracts/CODEX-EXECUTION-CONTRACT.md',
    'docs/contracts/APPROVALS-CONTRACT.md',
    'docs/templates/ASI1-ORCHESTRATOR.template.md',
    'docs/contracts/ASI1-ORCHESTRATION-CONTRACT.md',
    'docs/contracts/HANDOFF-CONTRACT.md',
    'docs/contracts/HANDOFF-CHECKPOINT-CONTRACT.md',
    'docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md',
    'docs/contracts/HARNESS-ROLES-CONTRACT.md',
    'docs/integrations/claude/CLAUDE-CONNECTOR.md',
    'docs/integrations/claude/CLAUDE-INTEGRATION.md',
    'docs/integrations/ironclaw/IRONCLAW-SSH.md',
    'docs/contracts/REMOTE-SSH.md',
    'docs/contracts/AUTOCLAW-APP.md',
    'docs/contracts/DELEGATION-PERSISTENCE.md',
    'docs/contracts/QUOTA-KNOWLEDGE.md',
    'docs/contracts/QUOTA-CONTINUATION-CONTRACT.md',
    'docs/contracts/HARNESS-SUPERVISION-ARCHITECTURE.md',
    'docs/integrations/harness/HARNESS-INTEGRATION.md',
    'docs/integrations/antigravity/ANTIGRAVITY-INTEGRATION.md',
    'docs/contracts/CLARIFICATION-CONTRACT.md',
    'docs/integrations/harness/reprise-delegation.md',
    'docs/contracts/ORCHESTRATOR-MEMORY-CONTRACT.md',
    'docs/contracts/APPLE-PILOT-CONTRACT.md',
    'docs/runbooks/MEMORY-ADMIN.md',
)

def doc_asset(source, rel):
    """Documentation embarquée depuis un stage, un export partagé ou la racine du dépôt."""
    staged = source / rel
    if staged.is_file():
        return staged
    flat = source / rel.rsplit('/', 1)[-1]
    return flat if flat.is_file() else source.parent / rel


def package(source, app, *, trust_fresh_runtime=False):
    source, app = Path(source).resolve(), Path(app).resolve()
    resources = app / 'Contents/Resources'
    resources.mkdir(parents=True, exist_ok=True)
    # Only reviewed source asset classes; never copy state, sockets or credentials.
    files = [source / name for name in ASSETS] + [doc_asset(source, name) for name in DOCS]
    with tempfile.TemporaryDirectory(dir=resources) as temporary:
        payload = Path(temporary) / 'helpers'
        payload.mkdir()
        for item in files:
            shutil.copyfile(item, payload / item.name)
        vendor = source / 'vendor/yaml'
        yaml_source_hashes = yaml_hashes(source)
        if not yaml_source_hashes:
            raise ValueError('Répertoire YAML requis absent.')
        if vendor.parent.is_symlink() or vendor.is_symlink():
            raise ValueError('Répertoire YAML lié : packaging refusé.')
        if vendor.is_dir():
            target = payload / 'vendor/yaml'
            target.mkdir(parents=True)
            for name in YAML_FILES:
                item = vendor / name
                if item.is_symlink() or not item.is_file():
                    raise ValueError(f'Fichier YAML requis absent ou lien symbolique : {name}')
                shutil.copyfile(item, target / name)
        if yaml_hashes(payload, exact=True) != yaml_source_hashes:
            raise ValueError('Payload YAML modifié pendant la copie.')
        runtime_info = metadata_from_manifest(app) if trust_fresh_runtime else metadata(app)
        manifest = {'version': (source / 'VERSION').read_text().strip(),
                    'runtime': runtime_info,
                    'vendor_yaml': yaml_source_hashes,
                    'files': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
        (payload / 'payload-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
        destination = resources / 'helpers'
        if destination.exists():
            shutil.rmtree(destination)
        shutil.move(str(payload), destination)
    return destination


if __name__ == '__main__':
    trust_fresh = '--trust-fresh-runtime' in sys.argv[3:]
    package(sys.argv[1], sys.argv[2], trust_fresh_runtime=trust_fresh)
