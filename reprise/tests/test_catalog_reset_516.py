"""#516 : retrait d'une entrée du catalogue (retour au défaut, suppression) et schéma d'édition."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import project_workflow as pw
from test_project_workflow import WorkflowTestCase

PERSONA = {'name': 'Testeur', 'specialty': 'essais', 'routes': [{'harness': 'codex'}]}


class ResetTests(WorkflowTestCase):
    def apply(self, kind, entry_id, body):
        proposal = pw.propose_catalog(self.registry, kind, entry_id, body)
        return pw.apply_catalog(self.registry, kind, entry_id, body, proposal['sha256'])

    def test_modified_default_returns_to_the_shipped_version(self):
        body = copy.deepcopy(pw.DEFAULT_PERSONAS['relecteur'])
        body['name'] = 'Relecteur modifié'
        self.apply('persona', 'relecteur', body)
        proposal = pw.propose_reset(self.registry, 'persona', 'relecteur')
        self.assertEqual(proposal['action'], 'retour_au_defaut')
        pw.apply_reset(self.registry, 'persona', 'relecteur', proposal['sha256'])
        entry = pw.catalog(self.registry, 'persona')['relecteur']
        self.assertEqual((entry['origin'], entry['body']['name']), ('défaut', 'Relecteur (Meta AI → ChatGPT)'))

    def test_added_persona_is_deleted_and_warns_when_still_assigned(self):
        self.apply('persona', 'testeur', dict(PERSONA))
        body = self.body()
        body['base']['steps']['revue'] = 'testeur'
        proposal = pw.propose_workflow(self.registry, self.project, body)
        pw.apply_workflow(self.registry, self.project, body, proposal['sha256'])
        reset = pw.propose_reset(self.registry, 'persona', 'testeur')
        self.assertEqual(reset['action'], 'suppression')
        self.assertEqual(reset['warnings'][0]['projects'], [self.project])
        pw.apply_reset(self.registry, 'persona', 'testeur', reset['sha256'])
        self.assertNotIn('testeur', pw.catalog(self.registry, 'persona'))
        self.assertEqual(self.registry.workflow_journal(1)[0]['warnings'][0]['code'], 'persona_encore_affecte')

    def test_untouched_default_and_stale_sha_are_refused(self):
        with self.assertRaises(ValueError):
            pw.propose_reset(self.registry, 'persona', 'relecteur')
        self.apply('persona', 'testeur', dict(PERSONA))
        stale = pw.propose_reset(self.registry, 'persona', 'testeur')['sha256']
        self.apply('persona', 'testeur', dict(PERSONA, name='Autre'))
        with self.assertRaises(ValueError):
            pw.apply_reset(self.registry, 'persona', 'testeur', stale)

    def test_schema_lists_closed_values(self):
        schema = pw.schema()
        self.assertIn('codex', schema['backends'])
        self.assertEqual(schema['roles'], list(pw.ROLES))
        self.assertEqual(schema['limits']['routes'], 10)
        self.assertEqual(set(schema['backend_labels']), set(schema['backends']))
        self.assertEqual(set(schema['role_labels']), set(schema['roles']))

    def test_usage_names_projects_for_templates_and_personas(self):
        self.assertEqual(pw.usage(self.registry, 'cycle_template'), {'logiciel': ['Atlas']})
        personas = pw.usage(self.registry, 'persona')
        self.assertEqual(personas['relecteur'], ['Atlas'])
        self.assertNotIn('@runner', personas)


if __name__ == '__main__':
    unittest.main()
