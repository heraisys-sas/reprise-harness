"""Outils du Pilotage : textes rendus, choix de la route, et aucun essai en boucle."""
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import operator_delegate
import pilotage_tools as pt


def node(ident, level, detail='détail', depends_on=(), group='routes'):
    return {'id': ident, 'group': group, 'name': ident.split(':')[1].title(), 'level': level, 'label': level,
            'detail': detail, 'depends_on': list(depends_on)}


class FakeContext:
    def __init__(self, request='', **answers):
        self.request, self.answers, self.calls = request, answers, []

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, *args))
            value = self.answers[name]
            if isinstance(value, Exception):
                raise value
            return value(*args) if callable(value) else value
        return call


NODES = [node('route:codex', 'blocked', 'codexd arrêté', ['codexd:x']), node('route:dsh', 'configured'),
         node('route:metaai', 'absent'), node('codexd:x', 'problem', 'socket muet', group='relays')]


class RenderTests(unittest.TestCase):
    def test_named_routes_prefers_the_precise_name(self):
        self.assertEqual(pt.named_routes('Essaie Claude Desktop'), ['claude-desktop'])
        self.assertEqual(pt.named_routes('Claude ou ASI1 ?'), ['claude-code', 'dsh'])
        self.assertEqual(pt.named_routes('une métaphore'), [])

    def test_routes_never_promises_an_answer(self):
        text = pt.routes(FakeContext(links=NODES))
        self.assertIn('**Dsh** : gratuit', text)
        self.assertIn('codexd arrêté', text)
        self.assertIn('Non installées : Metaai.', text)
        self.assertIn('ne prouve pas', text)

    def test_quotas_say_not_measured_instead_of_zero(self):
        values = {'codex-server': {'pools': [{'windows': [{'duration_minutes': 300, 'remaining_percent': 40, 'resets_at': None},
                                                          {'duration_minutes': 10080, 'remaining_percent': None}]}]},
                  'claude-code': {'pools': []}}
        text = pt.quotas(FakeContext(quota=values.__getitem__))
        self.assertIn('**Codex** : 5 heures : reste 40 % ; 7 jours : reste non mesuré', text)
        self.assertIn('**Claude Code** : non mesuré', text)

    def test_requests_list_only_unfinished(self):
        rows = [{'backend': 'dsh', 'state': 'running'}, {'backend': 'codex', 'state': 'recorded'}]
        text = pt.requests(FakeContext('où en est ma demande ?', requests=rows))
        self.assertIn('- dsh : en cours', text)
        self.assertIn('1 terminée parmi les 2 dernières', text)
        self.assertIn('Aucune demande en cours', pt.requests(FakeContext('et Codex ?', requests=rows)))

    def test_diagnostic_follows_the_dependency_of_the_named_route(self):
        text = pt.diagnostic(FakeContext('Pourquoi Codex ne répond pas ?', links=NODES))
        self.assertIn('codexd arrêté', text)
        self.assertIn('socket muet', text)
        self.assertNotIn('Dsh', text)
        self.assertNotIn('Metaai', pt.diagnostic(FakeContext('Tout va bien ?', links=NODES)))

    def test_verdict(self):
        verdict = {'status': 'failed', 'counts': {'tests': 9, 'failures': 1, 'errors': 1, 'skipped': 0},
                   'failed_tests': ['a.b'], 'partial': True, 'cached': True}
        context = FakeContext('lance les tests', verify={'status': 'finished', 'verdict': verdict})
        text = pt.tests(context)
        self.assertEqual(context.calls, [('verify', 'targeted')])
        self.assertIn('**Tests en échec** : 9 exécutés, 2 en échec, 0 sautés.', text)
        self.assertIn("rien n'a été relancé", text)
        full = FakeContext('lance tous les tests', verify={'status': 'running'})
        self.assertIn('continuent', pt.tests(full))
        self.assertEqual(full.calls, [('verify', 'full')])

    def test_old_quota_reading_gives_a_bound_and_no_past_reset(self):
        window = {'duration_minutes': 43200, 'used_percent_min': 60, 'resets_at': 1}
        self.assertEqual(pt._window(window), '30 jours : reste au plus 40 %')

    def test_unknown_memory_lets_the_question_continue(self):
        found = {'status': 'ok', 'facts': []}
        self.assertEqual(pt.run('memoire', FakeContext('x', memory=found)), {'status': 'none', 'tool': 'memoire'})

    def test_named_cause_is_an_answer(self):
        refused = operator_delegate.Refused('profil_requis', 'Aucune intégration')
        self.assertEqual(pt.run('demandes', FakeContext('x', requests=refused))['text'], 'Aucune intégration')
        self.assertIn('commande non déclarée', pt.run('tests', FakeContext('x', verify=ValueError('commande non déclarée')))['text'])


class IssuesTests(unittest.TestCase):
    def test_open_issues_and_pulls_are_counted_apart(self):
        rows = [{'number': n, 'title': f't{n}', 'html_url': f'https://x/{n}'} for n in range(1, 13)]
        rows[0]['labels'] = [{'name': 'agent:codex'}]
        pulls = [{'number': 20, 'title': 'pr', 'html_url': 'https://x/20', 'head': {'ref': 'claude/1-x'}},
                 {'number': 21, 'title': 'libre', 'html_url': 'https://x/21', 'head': {'ref': 'fix/y'}}]
        rows.append({'number': 20, 'title': 'pr', 'html_url': 'https://x/20', 'pull_request': {}})
        text = pt.issues(FakeContext('issues et PR ?', issues=('o/r', rows, pulls, False)))
        self.assertIn('**Issues ouvertes : 12**\n- [#1](https://x/1) t1 (codex)', text)
        self.assertIn('- et 2 autres', text)
        self.assertIn('**PR ouvertes : 2**\n- [#20](https://x/20) pr (claude)', text)
        free = pt.issues(FakeContext('lesquelles ne sont pas attribuées à un harness?', issues=('o/r', rows, pulls, False)))
        self.assertIn('**Issues ouvertes sans agent : 11**', free)
        self.assertIn('**PR ouvertes sans agent : 1**\n- [#21]', free)

    def test_only_the_named_kind_is_listed(self):
        rows = [{'number': 1, 'title': 'i', 'html_url': 'u'}]
        pulls = [{'number': 2, 'title': 'p', 'html_url': 'u', 'head': {'ref': 'claude-desktop/9-x'}}]
        text = pt.issues(FakeContext('conbien vois tu de PR?', issues=('o/r', rows, pulls, False)))
        self.assertTrue(text.startswith('**PR ouvertes : 1**\n- [#2](u) p (claude-desktop)'))
        self.assertNotIn('Issues ouvertes', text)

    def test_github_refusal_is_a_named_answer(self):
        import reprise_gh
        found = pt.run('issues', FakeContext('x', issues=reprise_gh.GhError('aucun jeton')))
        self.assertIn('aucun jeton', found['text'])


class ChooseTests(unittest.TestCase):
    def test_questions_answered_by_a_tool(self):
        for tool, questions in {
            'routes': ('Quels agents sont disponibles ?', 'Qui peut répondre gratuitement ?', 'Liste les routes actives'),
            'quotas': ('Il me reste combien sur Codex ?', 'Combien me reste-t-il sur Claude ?', 'Quels sont mes quotas ?', 'Quota Codex'),
            'demandes': ('Où en est ma demande à ASI1 ?', 'Quelles demandes sont en cours ?'),
            'diagnostic': ('Pourquoi DSH ne répond pas ?', 'ChatGPT ne marche plus', 'comment passer toutes les connexions vers le sagents au vert?', "Qu'est-ce qui est mal configuré ?"),
            'tests': ('Lance les tests du projet', 'Peux-tu relancer tous les tests ?', 'Exécute la suite complète de tests', 'lance les tests stp'),
            'essai': ('La route SSH marche ?', 'Essaie Codex', 'Teste la route ASI1', 'Est-ce que Claude Desktop répond ?', 'Vérifie si DSH fonctionne'),
            'memoire': ("Qu'avait-on décidé sur Morph ?", 'Qu’a-t-on choisi pour la compaction ?', 'Rappelle-moi la décision sur les quotas'),
            'issues': ("Nombre d'issues en cours", "Combien y a-t-il d'issues ouvertes ?", 'Liste les PR ouvertes', 'Quelles sont les issues et PR en attente ?', 'issues',
                       "combien d'issue y-a-til en cours?", 'conbien vois tu de PR?', 'lesquelles ne sont pas attribuées à un harness?'),
        }.items():
            for question in questions:
                with self.subTest(question):
                    self.assertEqual(pt.choose(question), tool)

    def test_work_and_conversation_are_left_to_the_models(self):
        for question in ('Écris un test pour la calculatrice', 'Traduis en anglais : lance les tests', 'Corrige le bug du bouton Arrêter',
                         'Fais relire ce projet par Codex', 'Lance les tests et corrige les erreurs', 'Teste le correctif avec Codex',
                         'Analyse les risques de la PR 811', "Quel est l'état des issues du projet ?", 'Bonjour', 'Ajoute un quota par agent',
                         "J'ai 1 250 € et je dépense 37,50 € par semaine, combien me reste-t-il ?", 'Pourquoi le bouton ne marche pas ?',
                         'Résume la PR 811', 'où en est ACP?', 'resous tout ce qui est en attente', 'crée une issue pour faire évoluer ces couleurs',
                         'Liste les causes des issues bloquées', 'Crée une issue', 'Ferme les issues ouvertes',
                         'Ne lance pas les tests', 'Comment lancer les tests ?', 'Explique pourquoi DSH ne répond pas', 'Lance les tests ' + 'x' * 200, ''):
            with self.subTest(question):
                self.assertIsNone(pt.choose(question))


class KindTests(unittest.TestCase):
    def test_kinds(self):
        for kind, questions in {
            'politesse': ('bonjour', "merci, c'est clair", 'Salut, ça va ?', 'bonne nuit, à demain'),
            'texte': ('reformule : le test est pas passé', 'corrige : les fichier son modifié', 'traduis en anglais : la branche est prête',
                      'reformule plus poliment : envoie-moi ça vite', 'Résume ce texte : un\ndeux\ntrois', 'Traduis : la PR du projet est prête'),
            'calcul': ('3 licences à 49 € avec 20 % de remise, ça fait combien ?', '240 € TTC, combien HT à 20 % ?', 'Un repas à 84 € pour 6, ça fait combien chacun ?'),
            'projet': ('conbien vois tu de PR?', 'à quoi sert Reprise ?', 'Résume le projet', 'La PR 811 et la 813 font combien de lignes ?'),
            None: ('où en est ACP?', 'corrige le bug du bouton Arrêter', 'resous tout ce qui est en attente', 'combien de tests sur 2 ou 3 fichiers ?',
                   'merci, lance les tests', "c'est quoi un worktree git ?", ''),
        }.items():
            for question in questions:
                with self.subTest(question):
                    self.assertEqual(pt.kind(question), kind)


class RecipientTests(unittest.TestCase):
    def test_named_agent_receives_the_request(self):
        for question, backend in (
                ('Fais relire ce projet par Codex', 'codex'), ('Envoie ça à Claude', 'claude-code'),
                ('Demande à ChatGPT de relire ce texte', 'chatgpt'), ('Délègue la revue de sécurité à Claude Desktop', 'claude-desktop'),
                ('Codex, relis ce module', 'codex'), ('Peux-tu demander à ASI1 pourquoi Codex est lent ?', 'dsh'),
                ('Analyse ce dépôt avec Codex', 'codex'), ("Pose la question à l'agent distant", 'remote-ssh')):
            with self.subTest(question):
                self.assertEqual(pt.recipient(question), backend)

    def test_a_mention_is_not_a_delegation(self):
        for question in ('Pourquoi Codex est lent ?', "J'ai un problème avec Codex", 'Où en est ma demande à ASI1 ?', 'Essaie Codex',
                         'Compare ASI1 et Codex', 'Bonjour', 'La réponse de Claude est fausse', 'Traduis ce message pour Claude'):
            with self.subTest(question):
                self.assertIsNone(pt.recipient(question))

    def test_resume(self):
        for question in ('Reprends la tâche coupée', 'relance la dernière demande interrompue', 'Continue la tâche stp'):
            self.assertTrue(pt.resumes(question), question)
        for question in ('Continue', 'Reprends le plan de la semaine', 'Relance le serveur ChatGPT'):
            self.assertFalse(pt.resumes(question), question)


class TrialTests(unittest.TestCase):
    """« Pas de test en boucle infinie » : un envoi par demande, relu s'il est récent, borné s'il échoue."""

    def setUp(self):
        self.registry, self.sent, self.fails = {}, [], False

        def delegate(root, grant, args):
            self.sent.append(args['request_key'])
            self.registry[args['request_key']] = {'state': 'failed', 'message': 'panne'} if self.fails else {'state': 'answered', 'text': 'OK'}
            return {'status': 'failed' if self.fails else 'finished', 'reason': 'panne' if self.fails else None}

        for name, value in (('delegate', delegate), ('answer', lambda root, grant, key: self.registry[key]),
                            ('receipt', lambda root, grant, key: {'status': 'finished' if key in self.registry else 'not_found'})):
            patch = mock.patch.object(operator_delegate, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        for name, value in (('links', staticmethod(lambda: NODES)), ('_grant', lambda context: {})):
            patch = mock.patch.object(pt.Context, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        clock = mock.patch.object(pt.time, 'time', return_value=6000.0)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def ask(self, request='essaie la route ASI1'):
        return pt.trial(pt.Context({'id': 'p', 'root_path': '/x'}, request, '/h', 'desktop'))

    def test_success_is_read_again_without_sending(self):
        self.assertIn('**Dsh répond**', self.ask())
        self.assertIn("rien n'a été renvoyé", self.ask())
        self.assertEqual(len(self.sent), 1)
        self.clock.return_value = 6000.0 + pt.TRIAL_WINDOW
        self.ask()
        self.assertEqual(len(self.sent), 2)

    def test_failure_is_never_retried_alone_and_is_bounded(self):
        self.fails = True
        self.assertIn('ne répond pas.** panne', self.ask())
        self.assertEqual(len(self.sent), 1)
        for _ in range(5):
            text = self.ask()
        self.assertEqual(len(self.sent), pt.TRIAL_LIMIT)
        self.assertIn('essais ont déjà échoué', text)

    def test_one_named_route_is_required(self):
        self.assertIn('Précisez', self.ask('essaie la route'))
        self.assertIn('une seule route', self.ask('essaie Codex et ASI1'))
        self.assertEqual(self.sent, [])


class CommandTests(unittest.TestCase):
    def test_unknown_project_and_empty_request_are_refused(self):
        registry = mock.MagicMock()
        registry.return_value.__enter__.return_value.get.return_value = None
        for body, cause in (({'request': 'x'}, 'projet inconnu'), ({'request': ' '}, 'demande vide'), ([], '')):
            out = io.StringIO()
            with mock.patch('project_registry.ProjectRegistry', registry), mock.patch('sys.stdin', io.StringIO(json.dumps(body))), \
                 mock.patch('pilotage_tools.state_directory', return_value=Path('/x')), \
                 mock.patch('operator_delegate.unwind_on_sigterm'), mock.patch('sys.stdout', out):
                self.assertEqual(pt.main(['pilotage-tool', '--tool', 'routes', '--project-id', 'p']), 2)
            self.assertIn(cause, json.loads(out.getvalue())['message'])

    def test_every_tool_has_a_progress_line_in_the_app(self):
        source = (ROOT / 'swift/Pilotage/PilotageModel.swift').read_text(encoding='utf-8')
        activities = source.split('toolActivities = [', 1)[1].split(']', 1)[0]
        self.assertTrue(all(f'"{tool}":' in activities for tool in pt.TOOLS))


if __name__ == '__main__':
    unittest.main()
