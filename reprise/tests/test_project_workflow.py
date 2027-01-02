"""#416 : modèle déclaratif des projets (phases, personas, affectations, propositions sha256)."""
import copy
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backend_registry
import project_registry
import project_workflow as pw

SOURCE = Path(__file__).resolve().parents[1]


def git_repo(path):
    path.mkdir(parents=True)
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(path)], check=True)
    return path


class WorkflowTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.state = self.base / 'state'
        self.registry = project_registry.ProjectRegistry(self.state)
        self.addCleanup(self.registry.close)
        repo = git_repo(self.base / 'repo')
        self.project = self.registry.create('Atlas', repo, repo)['id']

    def body(self):
        return copy.deepcopy(pw.show(self.registry, self.project)['workflow'])


class DefaultsTests(WorkflowTestCase):
    def test_default_personas_use_known_backends_and_explicit_routed_routes(self):
        for persona_id, persona in pw.DEFAULT_PERSONAS.items():
            clean = pw.validate_persona(persona_id, copy.deepcopy(persona))
            for route in clean['routes']:
                self.assertIn(route['harness'], backend_registry.BACKENDS)
                if route['harness'] in backend_registry.ROUTED_BACKENDS:
                    self.assertTrue(route['provider'] and route['model'], persona_id)

    def test_unsaved_project_shows_defaults_and_marks_route_check_unevaluated(self):
        shown = pw.show(self.registry, self.project)
        self.assertEqual((shown['stored'], shown['version']), (False, 0))
        self.assertEqual(shown['warnings'], [])
        self.assertEqual(shown['unchecked'], ['route_non_prouvee'])
        cadrage = shown['effective']['cadrage']
        self.assertEqual(cadrage['steps']['planification']['persona'], 'orch-asi1')  # orchestrateur de la phase
        self.assertEqual(cadrage['steps']['verification']['persona'], pw.RUNNER)
        by_id = {s['id']: s for s in shown['workflow']['cycle_template']['steps']}
        self.assertEqual(by_id['specification']['execution_mode'], 'council')
        self.assertEqual(by_id['execution']['execution_mode'], 'lanes')
        self.assertEqual(by_id['revue']['execution_mode'], 'review_panel')
        self.assertIs(by_id['revue']['fresh_context'], True)
        self.assertEqual(by_id['revue']['max_cycles'], 3)
        self.assertEqual(by_id['integration']['ship_policy'], 'all_approve')
        self.assertEqual([r['harness'] for r in pw.DEFAULT_PERSONAS['relecteur']['routes']], ['metaai', 'chatgpt'])
        self.assertEqual(pw.default_ship_policy('stabilisation', by_id['revue']), 'all_approve')
        self.assertEqual(pw.default_ship_policy('mvp', by_id['revue']), 'no_blocker')
        self.assertEqual(pw.default_ship_policy('mvp', by_id['integration']), 'all_approve')
        self.assertEqual(pw.default_ship_policy('mvp', by_id['revue'], ('chemins_sensibles',)), 'all_approve')

    def test_cycle_template_optional_super_team_fields_validated(self):
        legacy = {'id': 'old', 'name': 'Ancien', 'steps': [{'id': 'dev', 'name': 'Dev', 'roles': ['worker']}]}
        self.assertEqual(pw.validate_cycle_template('old', legacy)['steps'],
                         [{'id': 'dev', 'name': 'Dev', 'roles': ['worker']}])
        for bad in (
            {'id': 'b', 'steps': [{'id': 'r', 'name': 'R', 'roles': ['relecteur'], 'execution_mode': 'invalid'}]},
            {'id': 'b', 'steps': [{'id': 'r', 'name': 'R', 'roles': ['relecteur'], 'execution_mode': 'review_panel', 'fresh_context': False}]},
            {'id': 'b', 'steps': [{'id': 'r', 'name': 'R', 'roles': ['relecteur'], 'ship_policy': 'yolo'}]},
            {'id': 'b', 'steps': [{'id': 'r', 'name': 'R', 'roles': ['relecteur'], 'max_cycles': 4}]},
            {'id': 'b', 'steps': [{'id': 'r', 'name': 'R', 'roles': ['relecteur'], 'max_cycles': True}]},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                pw.validate_cycle_template('b', bad)


class InheritanceTests(WorkflowTestCase):
    def test_phase_inherits_and_overrides_only_what_changes(self):
        body = self.body()
        body['phases'] = {'stabilisation': {'orchestrator': 'orch-claude', 'steps': {'execution': 'codex-impl'}}}
        workflow = pw.validate_workflow(body, pw.personas(self.registry))
        stab = pw.effective(workflow, 'stabilisation')
        mvp = pw.effective(workflow, 'mvp')
        self.assertEqual(stab['orchestrator'], {'persona': 'orch-claude', 'origin': 'phase'})
        self.assertEqual((stab['steps']['execution']['persona'], stab['steps']['execution']['origin']), ('codex-impl', 'phase'))
        self.assertEqual((stab['steps']['revue']['persona'], stab['steps']['revue']['origin']), ('relecteur', 'projet'))
        self.assertEqual(stab['steps']['integration']['persona'], 'orch-claude')  # suit l'orchestrateur de la phase
        self.assertEqual(mvp['orchestrator'], {'persona': 'orch-asi1', 'origin': 'projet'})

    def test_roles_are_derived_from_assigned_steps(self):
        workflow = pw.validate_workflow(self.body(), pw.personas(self.registry))
        roles = pw.roles_held(pw.effective(workflow, 'cadrage'))
        self.assertEqual(roles['orch-asi1'], ['integrateur', 'orchestrateur'])
        self.assertEqual(roles['masscode'], ['worker'])
        self.assertEqual(roles[pw.RUNNER], ['deterministe'])


class WarningTests(WorkflowTestCase):
    def codes(self, body, admissible=None):
        workflow = pw.validate_workflow(body, pw.personas(self.registry))
        return pw.warnings(workflow, pw.personas(self.registry), admissible)

    def test_each_warning_code(self):
        body = self.body()
        body['phases'] = {'mvp': {'orchestrator': None, 'steps': {'execution': 'relecteur', 'tracabilite': None}},
                          'stabilisation': {'steps': {'execution': 'orch-asi1'}}}
        body['phases']['prototype'] = {'steps': {'verification': 'masscode'}}  # l'auteur se vérifie lui-même
        found, unchecked = self.codes(body, admissible=lambda route: route['harness'] not in ('metaai', 'chatgpt'))
        got = {(item['code'], item.get('phase'), item.get('persona') or item.get('step')) for item in found}
        self.assertIn(('phase_sans_orchestrateur', 'mvp', None), got)
        self.assertIn(('etape_sans_persona', 'mvp', 'tracabilite'), got)
        self.assertIn(('sod_auteur_relecteur', 'mvp', 'relecteur'), got)
        self.assertIn(('sod_auteur_integrateur', 'stabilisation', 'orch-asi1'), got)
        self.assertIn(('sod_auteur_verificateur', 'prototype', 'masscode'), got)
        self.assertNotIn('cadrage', {phase for code, phase, _ in got if code.startswith('sod_')})
        self.assertIn(('route_non_prouvee', None, 'relecteur'), got)  # routes : metaai, chatgpt (#827)
        self.assertEqual(unchecked, [])
        self.assertTrue({item['code'] for item in found} <= set(pw.WARNING_CODES))

    def test_warnings_never_block_apply(self):
        body = self.body()
        body['base']['orchestrator'] = None
        proposal = pw.propose_workflow(self.registry, self.project, body)
        self.assertTrue(proposal['warnings'])
        pw.apply_workflow(self.registry, self.project, body, proposal['sha256'])
        self.assertEqual(pw.show(self.registry, self.project)['version'], 1)


class ProposalTests(WorkflowTestCase):
    def test_sha_is_stable_and_covers_warnings(self):
        body = self.body()
        first = pw.propose_workflow(self.registry, self.project, body)
        self.assertEqual(first['sha256'], pw.propose_workflow(self.registry, self.project, copy.deepcopy(body))['sha256'])
        body['phases'] = {'mvp': {'orchestrator': None}}
        changed = pw.propose_workflow(self.registry, self.project, body)
        self.assertNotEqual(first['sha256'], changed['sha256'])
        same_after = dict(changed, warnings=[])
        payload = {key: same_after[key] for key in ('project_id', 'base_version', 'after', 'warnings', 'unchecked')}
        self.assertNotEqual(pw.digest(payload), changed['sha256'])  # retirer les avertissements change le sceau

    def test_stale_or_mismatched_sha_is_refused_and_journal_keeps_warnings(self):
        body = self.body()
        proposal = pw.propose_workflow(self.registry, self.project, body)
        with self.assertRaises(ValueError):
            pw.apply_workflow(self.registry, self.project, body, '0' * 64)
        pw.apply_workflow(self.registry, self.project, body, proposal['sha256'])
        with self.assertRaises(ValueError):  # même sha après application : version de base périmée
            pw.apply_workflow(self.registry, self.project, body, proposal['sha256'])
        with self.assertRaises(ValueError):
            self.registry.apply_project_workflow(self.project, 0, proposal['after'], proposal['sha256'], [], [], None)
        journal = self.registry.workflow_journal()
        self.assertEqual((journal[0]['scope'], journal[0]['version'], journal[0]['unchecked']),
                         ('project', 1, ['route_non_prouvee']))

    def test_unknown_persona_or_step_is_refused(self):
        body = self.body()
        body['base']['steps']['execution'] = 'inconnu'
        with self.assertRaises(ValueError):
            pw.propose_workflow(self.registry, self.project, body)
        body = self.body()
        body['phases'] = {'mvp': {'steps': {'nope': 'masscode'}}}
        with self.assertRaises(ValueError):
            pw.propose_workflow(self.registry, self.project, body)


class CatalogTests(WorkflowTestCase):
    def test_project_keeps_its_copy_when_catalog_template_changes(self):
        body = self.body()
        proposal = pw.propose_workflow(self.registry, self.project, body)
        pw.apply_workflow(self.registry, self.project, body, proposal['sha256'])
        template = copy.deepcopy(pw.DEFAULT_PROJECT_TEMPLATE)
        template['phases'].append({'id': 'fin-de-vie', 'name': 'Fin de vie'})
        edit = pw.propose_catalog(self.registry, 'project_template', 'logiciel', template)
        pw.apply_catalog(self.registry, 'project_template', 'logiciel', template, edit['sha256'])
        self.assertEqual(pw.catalog(self.registry, 'project_template')['logiciel']['version'], 1)
        phases = [p['id'] for p in pw.show(self.registry, self.project)['workflow']['project_template']['phases']]
        self.assertNotIn('fin-de-vie', phases)

    def test_persona_validation_and_override(self):
        with self.assertRaises(ValueError):
            pw.validate_persona('x', {'name': 'X', 'routes': [{'harness': 'inexistant'}]})
        with self.assertRaises(ValueError):
            pw.validate_persona('x', {'name': 'X', 'routes': [{'harness': 'dsh'}]})  # route dsh sans provider/model
        persona = {'name': 'Chercheur local', 'routes': [{'harness': 'foundation-models'}], 'task_class': 'rapide'}
        proposal = pw.propose_catalog(self.registry, 'persona', 'chercheur', persona)
        self.assertEqual(proposal['unchecked'], ['route_non_prouvee'])
        pw.apply_catalog(self.registry, 'persona', 'chercheur', persona, proposal['sha256'])
        entry = pw.catalog(self.registry, 'persona')['chercheur']
        self.assertEqual((entry['origin'], entry['body']['routes'][0]['harness']), ('catalogue', 'foundation-models'))

    def test_super_team_to_workflow_maps_all_domains_and_applies(self):
        import super_team_model
        for domain, roles in super_team_model.DOMAIN_ROLES.items():
            for rid in roles:
                self.assertIn(rid, pw.DOMAIN_ROLE_MAP, f'{domain}:{rid}')
                self.assertIn(pw.DOMAIN_ROLE_MAP[rid], pw.ROLES)
            exported = pw.super_team_to_workflow(domain)
            cycle = exported['cycle_template']
            self.assertTrue(cycle['id'].startswith('st-'))
            self.assertTrue(all(step.get('domain_roles') for step in cycle['steps']))
            prop = pw.propose_catalog(self.registry, 'cycle_template', cycle['id'], cycle)
            pw.apply_catalog(self.registry, 'cycle_template', cycle['id'], cycle, prop['sha256'])
            body = self.body()
            body['cycle_template'] = cycle
            body['base']['steps'] = {}
            body['phases'] = {}
            if exported['project_template'] is not None:
                body['project_template'] = exported['project_template']
                body['current_phase'] = exported['project_template']['phases'][0]['id']
            wf_prop = pw.propose_workflow(self.registry, self.project, body)
            pw.apply_workflow(self.registry, self.project, body, wf_prop['sha256'])
            stored = pw.show(self.registry, self.project)['workflow']
            self.assertEqual(stored['cycle_template']['id'], cycle['id'])
        hybride = pw.super_team_to_workflow('hybride')
        self.assertEqual([p['id'] for p in hybride['project_template']['phases']],
                         ['produit', 'identite', 'administratif_facturation'])
        self.assertEqual(hybride['cycle_template']['steps'][0]['execution_mode'], 'review_panel')
        self.assertIs(hybride['cycle_template']['steps'][0]['fresh_context'], True)
        with self.assertRaises(ValueError):
            pw.validate_cycle_template('bad', {'id': 'bad', 'steps': [
                {'id': 'a', 'name': 'A', 'roles': ['worker'], 'domain_roles': ['']}]})


class StorageTests(unittest.TestCase):
    def test_migration_keeps_rows_and_read_only_before_migration_shows_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            state = base / 'state'
            repo = git_repo(base / 'repo')
            state.mkdir(mode=0o700)
            # Base au schéma antérieur (#327), sans les tables #416.
            with sqlite3.connect(state / 'projects.sqlite') as db:
                db.executescript('''
                    CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL,
                        root_path TEXT NOT NULL, source_repository TEXT NOT NULL, source_common_dir TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, verify_command TEXT);
                    CREATE TABLE project_paths (canonical_path TEXT PRIMARY KEY, project_id TEXT NOT NULL, kind TEXT NOT NULL);
                    CREATE TABLE project_workspaces (project_id TEXT NOT NULL, harness TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
                        common_dir TEXT NOT NULL, PRIMARY KEY(project_id, harness));''')
                db.execute("INSERT INTO projects(id,name,name_key,root_path,source_repository,source_common_dir) "
                           "VALUES('p1','Ancien','ancien',?,?,?)", (str(repo), str(repo), str(repo / '.git')))
            with project_registry.ProjectRegistry(state, read_only=True) as reader:
                shown = pw.show(reader, 'p1')
                self.assertEqual((shown['stored'], shown['version']), (False, 0))
                self.assertEqual(reader.workflow_journal(), [])
            with project_registry.ProjectRegistry(state) as registry:
                self.assertEqual([p['name'] for p in registry.list()], ['Ancien'])
                tables = {row[0] for row in registry.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertTrue({'workflow_catalog', 'project_workflows', 'workflow_journal'} <= tables)


class CliTests(unittest.TestCase):
    def test_packaged_commands_show_propose_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            repo = git_repo(base / 'repo')
            env = dict(os.environ, HOME=str(base / 'home'), REPRISE_STATE=str(base / 'state'))
            env.pop('PYTHONPATH', None)

            def cli(*args):
                done = subprocess.run([sys.executable, str(SOURCE / 'reprise'), *args], env=env, cwd=base,
                                      capture_output=True, text=True, timeout=30)
                return done.returncode, json.loads(done.stdout)

            code, created = cli('project-create', '--name', 'Atlas', '--root', str(repo), '--source', str(repo))
            self.assertEqual(code, 0, created)
            project = created['project']['id']
            code, shown = cli('project-workflow-show', '--project-id', project)
            body = json.dumps(shown['workflow'])
            code, proposed = cli('project-workflow-propose', '--project-id', project, '--body', body)
            self.assertEqual(code, 0, proposed)
            code, refused = cli('project-workflow-apply', '--project-id', project, '--body', body, '--sha256', 'f' * 64)
            self.assertEqual((code, refused['status']), (1, 'refused'))
            code, applied = cli('project-workflow-apply', '--project-id', project, '--body', body,
                                '--sha256', proposed['proposal']['sha256'])
            self.assertEqual(code, 0, applied)
            code, shown = cli('project-workflow-show', '--project-id', project)
            self.assertEqual((shown['stored'], shown['version']), (True, 1))
            code, personas = cli('catalog-list', '--kind', 'persona')
            self.assertIn('orch-asi1', personas['entries'])


if __name__ == '__main__':
    unittest.main()
