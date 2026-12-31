"""Configurer depuis le Pilotage : proposition sans écriture, application sur empreinte."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import pilotage_config as pc
import pilotage_tools
import project_workflow
from project_registry import ProjectRegistry


class ServiceTests(unittest.TestCase):
    def test_services(self):
        for request, service, operation in (('Relance le serveur ChatGPT', 'chatgpt-holder', 'restart'),
                                            ('Peux-tu redémarrer codexd ?', 'codexd', 'restart'),
                                            ('Arrête le service de compaction', 'checkpoint-completions', 'stop'),
                                            ('Démarre Quick Apply', 'claude-desktopd', 'start')):
            with self.subTest(request):
                found = pc.propose(None, 'p', request)
                self.assertEqual((found['kind'], found['service'], found['operation']), ('service', service, operation))
                self.assertIn(service, found['button'])

    def test_other_requests_configure_nothing(self):
        for request in ('Relance les tests', 'Relance la demande', 'Arrête de répondre en anglais', 'Pourquoi ChatGPT est arrêté ?',
                        'Relance ChatGPT et corrige le bug', 'Utilise Codex', 'Mets à jour la documentation', 'Bonjour'):
            with self.subTest(request):
                self.assertIsNone(pc.propose(None, 'p', request))


class RouteTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.registry = ProjectRegistry(Path(folder.name))
        self.addCleanup(self.registry.close)
        patch = mock.patch.object(self.registry, 'get', return_value={'id': 'p', 'name': 'Projet'})
        patch.start()
        self.addCleanup(patch.stop)

    def routes(self):
        return project_workflow.personas(self.registry)['relecteur']['routes']

    def test_proposal_writes_nothing_then_applies_once(self):
        request = 'Mets Codex par défaut pour les revues'
        found = pc.propose(self.registry, 'p', request)
        self.assertEqual(found['kind'], 'route')
        self.assertIn('Avant : Meta AI, puis ChatGPT', found['text'])
        self.assertIn('Après : Codex, puis Meta AI, puis ChatGPT', found['text'])
        self.assertEqual([r['harness'] for r in self.routes()], ['metaai', 'chatgpt'])
        self.assertIn('Codex est la première route', pc.apply(self.registry, 'p', request, found['sha256'])['text'])
        self.assertEqual([r['harness'] for r in self.routes()], ['codex', 'metaai', 'chatgpt'])
        with self.assertRaisesRegex(ValueError, 'a changé'):
            pc.apply(self.registry, 'p', request, found['sha256'])
        self.assertIn('déjà la première', pc.propose(self.registry, 'p', request)['text'])

    def test_a_routed_agent_gets_its_declared_model(self):
        found = pc.propose(self.registry, 'p', 'Utilise ASI1 pour la revue')
        self.assertEqual(found['body']['routes'][0], project_workflow.ASI1)

    def test_unknown_work_lists_the_choices(self):
        found = pc.propose(self.registry, 'p', 'Mets Codex pour le jardinage')
        self.assertEqual(found['kind'], 'message')
        self.assertIn('Revue', found['text'])
        self.assertNotIn('button', found)

    def test_step_not_held_by_an_agent(self):
        self.assertIn("n'est pas confiée", pc.propose(self.registry, 'p', 'Mets Codex pour la vérification')['text'])

    def test_configuring_is_never_a_delegation(self):
        for request in ('Mets Codex par défaut pour les revues', 'Relance le serveur ChatGPT'):
            self.assertIsNone(pilotage_tools.recipient(request))


if __name__ == '__main__':
    unittest.main()
